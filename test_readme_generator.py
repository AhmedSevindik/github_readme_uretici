import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from github_api import (
    ApiError, GitHubClient, MAX_FILES, NoRedirect, Snapshot, parse_repo, select_files,
)
from main import main
from readme_uretici import claude, template

COMMIT = "a" * 40
TREE = "b" * 40
README = "c" * 40
SOURCE = "d" * 40
NEW = "e" * 40


def entry(path, sha=SOURCE, size=100, mode="100644"):
    return {"path": path, "sha": sha, "size": size, "mode": mode, "type": "blob"}


class FakeGitHub:
    def __init__(self, *, readme=True, private=False, truncated=False):
        self.calls = []
        self.readme = readme
        self.private = private
        self.truncated = truncated
        self.source = b"print('hello')"

    def __call__(self, url, *, method, headers, payload):
        self.calls.append((url, method, headers, payload))
        if method == "PUT":
            return {"commit": {"sha": NEW}}
        if "/branches/" in url:
            return {"name": "feature/docs"}
        if "/commits/" in url:
            return {"sha": COMMIT, "commit": {"tree": {"sha": TREE}}}
        if "/git/trees/" in url:
            entries = [entry("pubspec.yaml"), entry("lib/main.dart")]
            if self.readme:
                entries.append(entry("README.md", README))
            return {"truncated": self.truncated, "tree": entries}
        if "/git/blobs/" in url:
            return {"encoding": "base64", "content": base64.b64encode(self.source).decode()}
        return {"default_branch": "master", "private": self.private,
                "description": "Example project", "language": "Dart"}


class RepoTests(unittest.TestCase):
    def test_valid_repo_formats(self):
        for value in ["owner/repo", "https://github.com/owner/repo/",
                      "https://github.com/owner/repo.git"]:
            self.assertEqual(parse_repo(value), ("owner", "repo"))

    def test_invalid_urls(self):
        for value in ["http://github.com/owner/repo", "https://evil.test/owner/repo",
                      "https://github.com.evil.test/owner/repo", "https://user@github.com/owner/repo",
                      "owner/..", "owner/repo/issues", "owner/repo?x=1",
                      "https://github.com/owner/repo#x", "owner/%2e%2e"]:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_repo(value)

    def test_reads_actual_default_branch_and_immutable_tree(self):
        fake = FakeGitHub()
        snapshot = GitHubClient(transport=fake).snapshot("owner/repo")
        self.assertEqual(snapshot.ref, "master")
        self.assertEqual(snapshot.readme_sha, README)
        self.assertTrue(any(url.endswith("/commits/master") for url, *_ in fake.calls))
        self.assertTrue(any(f"/git/trees/{TREE}" in url for url, *_ in fake.calls))
        self.assertTrue(all("Authorization" not in headers for _, _, headers, _ in fake.calls))
        self.assertTrue(all(method == "GET" for _, method, *_ in fake.calls))

    def test_ref_is_encoded(self):
        fake = FakeGitHub()
        GitHubClient(transport=fake).snapshot("owner/repo", "feature/docs")
        self.assertTrue(any(url.endswith("feature%2Fdocs") for url, *_ in fake.calls))

    def test_truncated_tree_fails(self):
        with self.assertRaisesRegex(ApiError, "incomplete"):
            GitHubClient(transport=FakeGitHub(truncated=True)).snapshot("owner/repo")

    def test_selection_prioritizes_manifests_and_dart_arduino(self):
        files = [entry("lib/main.dart"), entry("pubspec.yaml"), entry("sensor.ino"),
                 entry(".env"), entry("secrets/config.py"), entry("node_modules/pkg/index.js"),
                 entry("credential_store.py"), entry("binary.png"), entry("huge.py", size=100000),
                 entry("link.py", mode="120000")]
        self.assertEqual([x["path"] for x in select_files(files)],
                         ["pubspec.yaml", "lib/main.dart", "sensor.ino"])

    def test_selection_is_bounded(self):
        self.assertEqual(len(select_files([entry(f"file{i}.py") for i in range(100)])), MAX_FILES)

    def test_secret_content_is_skipped(self):
        fake = FakeGitHub()
        fake.source = b"api_key = 'secret123456789'"
        client = GitHubClient(transport=fake)
        self.assertEqual(client.snippets(client.snapshot("owner/repo")), {})

    def test_snippets_are_bounded(self):
        fake = FakeGitHub()
        fake.source = b"a" * 3000
        client = GitHubClient(transport=fake)
        snippets = client.snippets(client.snapshot("owner/repo"))
        self.assertTrue(snippets)
        self.assertTrue(all(len(text) == 2000 for text in snippets.values()))

    def test_private_source_is_not_read(self):
        fake = FakeGitHub(private=True)
        client = GitHubClient("test-token", fake)
        snap = client.snapshot("owner/repo")
        with self.assertRaises(ValueError):
            client.snippets(snap)
        self.assertFalse(any("/git/blobs/" in url for url, *_ in fake.calls))

    def test_publish_refuses_stale_readme(self):
        fake = FakeGitHub()
        client = GitHubClient("test-token", fake)
        with self.assertRaisesRegex(ValueError, "changed"):
            client.publish("owner/repo", "feature/docs", SOURCE, "# Draft")
        self.assertFalse(any(method == "PUT" for _, method, *_ in fake.calls))

    def test_publish_uses_exact_branch_and_blob_sha(self):
        fake = FakeGitHub()
        client = GitHubClient("test-token", fake)
        self.assertEqual(client.publish("owner/repo", "feature/docs", README, "# Draft"), NEW)
        url, method, headers, payload = fake.calls[-1]
        self.assertTrue(url.endswith("/contents/README.md"))
        self.assertEqual(method, "PUT")
        self.assertEqual(payload["branch"], "feature/docs")
        self.assertEqual(payload["sha"], README)
        self.assertEqual(base64.b64decode(payload["content"]), b"# Draft")
        self.assertEqual(headers["Authorization"], "Bearer test-token")

    def test_publish_create_does_not_send_sha(self):
        fake = FakeGitHub(readme=False)
        GitHubClient("test-token", fake).publish("owner/repo", "master", "missing", "# Draft")
        self.assertNotIn("sha", fake.calls[-1][3])

    def test_publish_requires_token_and_valid_expected_sha(self):
        for token, sha in [("", README), ("test-token", "bad")]:
            fake = FakeGitHub()
            with self.assertRaises(ValueError):
                GitHubClient(token, fake).publish("owner/repo", "master", sha, "# Draft")
            self.assertEqual(fake.calls, [])

    def test_redirect_not_followed(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.test"))


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = GitHubClient(transport=FakeGitHub()).snapshot("owner/repo")

    def test_template_english_and_turkish(self):
        for lang, heading in [("en", "Repository overview"), ("tr", "Depo bilgileri")]:
            result = template(self.snapshot, lang)
            self.assertIn(heading, result)
            self.assertIn("lib/main.dart", result)
            self.assertIn(COMMIT, result)
            self.assertNotIn("MIT License", result)

    def test_template_escapes_metadata(self):
        result = template(replace(self.snapshot, description="<img src=x>\n# fake"))
        self.assertNotIn("<img", result)
        self.assertIn("&lt;img", result)

    def test_claude_sends_bounded_evidence_with_explicit_model(self):
        def fake(url, **kwargs):
            self.assertEqual(url, "https://api.anthropic.com/v1/messages")
            payload = kwargs["payload"]
            self.assertEqual(payload["model"], "chosen-model")
            content = json.loads(payload["messages"][0]["content"])
            self.assertEqual(content["source_excerpts"], {})
            self.assertNotIn("test-token", json.dumps(payload))
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "# Draft"}]}
        self.assertEqual(claude(self.snapshot, key="test-token", model="chosen-model", transport=fake), "# Draft\n")

    def test_claude_blocks_private_repo_before_request(self):
        def fake(*args, **kwargs):
            self.fail("Private repository was sent.")
        with self.assertRaises(ValueError):
            claude(replace(self.snapshot, private=True), key="x", model="y", transport=fake)

    def test_claude_rejects_truncated_response(self):
        with self.assertRaises(ApiError):
            claude(self.snapshot, key="x", model="y", transport=lambda *a, **k: {
                "stop_reason": "max_tokens", "content": [{"type": "text", "text": "# Draft"}]
            })


class CliTests(unittest.TestCase):
    def run_generate(self, args, fake):
        output, error = io.StringIO(), io.StringIO()
        with patch("main.GitHubClient", return_value=GitHubClient(transport=fake)):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                code = main(args)
        return code, output.getvalue(), error.getvalue()

    def test_generate_does_not_write_to_github(self):
        fake = FakeGitHub()
        code, output, error = self.run_generate(["generate", "owner/repo"], fake)
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith("# repo"))
        self.assertIn(f"README blob SHA: {README}", error)
        self.assertTrue(all(method == "GET" for _, method, *_ in fake.calls))

    def test_generate_creates_new_file_not_overwrite(self):
        fake = FakeGitHub()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "draft.md"
            args = ["generate", "owner/repo", "--output", str(path)]
            self.assertEqual(self.run_generate(args, fake)[0], 0)
            original = path.read_text(encoding="utf-8")
            self.assertEqual(self.run_generate(args, fake)[0], 1)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_claude_requires_credentials_before_network(self):
        fake = FakeGitHub()
        with patch.dict(os.environ, {}, clear=True):
            code, _, error = self.run_generate(["generate", "owner/repo", "--engine", "claude"], fake)
        self.assertEqual(code, 1)
        self.assertIn("ANTHROPIC_API_KEY", error)
        self.assertEqual(fake.calls, [])

    def test_api_failure_returns_nonzero_without_output(self):
        def broken(*args, **kwargs):
            raise ApiError("Unavailable")
        with patch("main.GitHubClient", return_value=GitHubClient(transport=broken)):
            output, error = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                self.assertEqual(main(["generate", "owner/repo"]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Unavailable", error.getvalue())


if __name__ == "__main__":
    unittest.main()
