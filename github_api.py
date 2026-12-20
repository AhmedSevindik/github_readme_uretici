"""Small GitHub REST client with bounded reads and explicit writes."""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

API = "https://api.github.com"
SHA = re.compile(r"[0-9a-f]{40}")
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
MAX_README_BYTES = 256 * 1024
MAX_SOURCE_BYTES = 64 * 1024
MAX_FILES = 12
SNIPPET_CHARS = 2000

MANIFESTS = {
    "requirements.txt", "pyproject.toml", "setup.py", "package.json",
    "pubspec.yaml", "cargo.toml", "go.mod", "pom.xml", "build.gradle",
    "build.gradle.kts", "cmakelists.txt", "dockerfile", "compose.yaml",
    "docker-compose.yml", "makefile",
}
SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".dart", ".java", ".kt", ".cpp",
    ".cc", ".c", ".h", ".hpp", ".go", ".rs", ".cs", ".swift", ".rb", ".ino",
}
IGNORED = {
    ".git", ".github", ".idea", ".vscode", ".venv", "venv", "node_modules",
    "vendor", "build", "dist", ".dart_tool", "__pycache__", "coverage",
    "secrets", "credentials", "private", "generated",
}
SECRET_PATH = re.compile(r"(^\.env(?:\.|$)|secret|credential|token|password|private[_-]?key)", re.I)
SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-ant-|sk_live_|AKIA)[A-Za-z0-9_-]{10,}"
    r"|(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*['\"][^'\"]{8,}['\"]",
    re.I,
)


class ApiError(RuntimeError):
    """A safe, user-facing error without response bodies or credentials."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, *, method="GET", headers=None, payload=None, timeout=20, max_bytes=10 * 1024 * 1024):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers=headers or {}, method=method)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ApiError("API response exceeds the configured size limit.")
            result = json.loads(raw)
    except HTTPError as exc:
        raise ApiError(f"API request failed (HTTP {exc.code}). Check access, rate limits and ref.") from None
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise ApiError("API connection failed or returned invalid JSON.") from None
    if not isinstance(result, dict):
        raise ApiError("Unexpected API response format.")
    return result


def parse_repo(value: str) -> tuple[str, str]:
    value = value.strip()
    if "://" in value:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != "https" or parsed.netloc.lower() != "github.com"
                    or parsed.query or parsed.fragment):
                raise ValueError
            value = parsed.path.removeprefix("/").rstrip("/")
        except ValueError:
            raise ValueError("Use owner/repo or an HTTPS github.com repository URL.") from None
    value = value.removesuffix(".git")
    parts = value.split("/")
    if (len(parts) != 2 or not OWNER.fullmatch(parts[0])
            or not REPO.fullmatch(parts[1]) or parts[1] in {".", ".."}):
        raise ValueError("Use owner/repo or an HTTPS github.com repository URL.")
    return parts[0], parts[1]


def valid_sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def safe_path(path):
    if not isinstance(path, str) or not path or len(path) > 240:
        return False
    if any(ord(c) < 32 or c in "\x7f\x60<>" for c in path):
        return False
    parts = PurePosixPath(path).parts
    return bool(parts) and not any(
        part.lower() in IGNORED or SECRET_PATH.search(part) or part in {".", "..", "/"}
        for part in parts
    )


def select_files(entries, limit=MAX_FILES):
    candidates = []
    for entry in entries:
        path = entry.get("path")
        size = entry.get("size")
        if (entry.get("type") != "blob" or entry.get("mode") not in {"100644", "100755"}
                or not safe_path(path) or not valid_sha(entry.get("sha"))
                or not isinstance(size, int) or not 0 < size <= MAX_SOURCE_BYTES):
            continue
        name = PurePosixPath(path).name.lower()
        if name in MANIFESTS:
            rank = 0
        elif PurePosixPath(path).suffix.lower() in SOURCE_SUFFIXES:
            rank = 1 if name in {"main.py", "main.dart", "app.py", "main.ts", "index.ts", "main.cpp"} else 2
        else:
            continue
        candidates.append((rank, path.count("/"), path, entry))
    return [item[3] for item in sorted(candidates, key=lambda x: x[:3])[:limit]]


@dataclass(frozen=True)
class Snapshot:
    owner: str
    name: str
    default_branch: str
    ref: str
    commit_sha: str
    description: str
    language: str
    private: bool
    readme_sha: str | None
    entries: tuple[dict, ...]


class GitHubClient:
    def __init__(self, token="", transport=request_json):
        self.token = token
        self.transport = transport

    def _request(self, path, method="GET", payload=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "github-readme-generator",
            "Content-Type": "application/json",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return self.transport(API + path, method=method, headers=headers, payload=payload)

    def snapshot(self, repository, ref=None):
        owner, name = parse_repo(repository)
        root = f"/repos/{owner}/{name}"
        meta = self._request(root)
        default = meta.get("default_branch")
        if not isinstance(default, str) or not default or not isinstance(meta.get("private"), bool):
            raise ApiError("Repository metadata is incomplete.")
        ref = ref or default
        commit = self._request(f"{root}/commits/{quote(ref, safe='')}")
        try:
            commit_sha = commit["sha"]
            tree_sha = commit["commit"]["tree"]["sha"]
        except (KeyError, TypeError):
            raise ApiError("Commit metadata is incomplete.") from None
        if not valid_sha(commit_sha) or not valid_sha(tree_sha):
            raise ApiError("Commit metadata is invalid.")
        tree = self._request(f"{root}/git/trees/{tree_sha}?recursive=1")
        entries = tree.get("tree")
        if tree.get("truncated") is not False or not isinstance(entries, list):
            raise ApiError("Repository tree is incomplete; refusing to generate a partial README.")
        if any(not isinstance(entry, dict) for entry in entries):
            raise ApiError("Invalid repository tree.")
        readme = next((entry for entry in entries if entry.get("path") == "README.md"), None)
        if readme and (readme.get("type") != "blob" or readme.get("mode") not in {"100644", "100755"}
                       or not valid_sha(readme.get("sha"))):
            raise ApiError("README.md is not a regular file.")
        return Snapshot(
            owner, name, default, ref, commit_sha, str(meta.get("description") or ""),
            str(meta.get("language") or ""), meta["private"],
            readme["sha"] if readme else None, tuple(entries),
        )

    def snippets(self, snapshot):
        if snapshot.private:
            raise ValueError("Source transfer from private repositories is not supported.")
        root = f"/repos/{snapshot.owner}/{snapshot.name}"
        samples = {}
        for entry in select_files(snapshot.entries):
            blob = self._request(f"{root}/git/blobs/{entry['sha']}")
            if blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str):
                continue
            try:
                raw = base64.b64decode("".join(blob["content"].split()), validate=True)
                if len(raw) > MAX_SOURCE_BYTES:
                    continue
                text = raw.decode("utf-8")
            except (ValueError, UnicodeError, binascii.Error):
                continue
            if "\x00" in text or SECRET_TEXT.search(text):
                continue
            samples[entry["path"]] = text[:SNIPPET_CHARS]
        return samples

    def publish(self, repository, branch, expected, markdown):
        if not self.token:
            raise ValueError("GITHUB_TOKEN with repository Contents write access is required.")
        if not branch or not branch.strip():
            raise ValueError("An explicit branch is required.")
        if expected != "missing" and not valid_sha(expected):
            raise ValueError("Expected README SHA must be a 40-character SHA or 'missing'.")
        data = markdown.encode("utf-8")
        if not data.strip() or len(data) > MAX_README_BYTES:
            raise ValueError("README must be non-empty and at most 256 KiB.")
        owner, name = parse_repo(repository)
        root = f"/repos/{owner}/{name}"
        self._request(f"{root}/branches/{quote(branch, safe='')}")
        snapshot = self.snapshot(repository, branch)
        if expected != (snapshot.readme_sha or "missing"):
            raise ValueError("README changed since preview; regenerate and review before publishing.")
        payload = {
            "message": "docs: update README",
            "content": base64.b64encode(data).decode("ascii"),
            "branch": branch,
        }
        if snapshot.readme_sha:
            payload["sha"] = snapshot.readme_sha
        result = self._request(f"{root}/contents/README.md", "PUT", payload)
        commit = result.get("commit")
        commit_sha = commit.get("sha") if isinstance(commit, dict) else None
        if not valid_sha(commit_sha):
            raise ApiError("GitHub response did not confirm a commit; inspect the branch before retrying.")
        return commit_sha
