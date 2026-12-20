# GitHub README Generator

[![README CLI quality](https://github.com/AhmedSevindik/github_readme_uretici/actions/workflows/ci.yml/badge.svg)](https://github.com/AhmedSevindik/github_readme_uretici/actions/workflows/ci.yml)

A dependency-free Python CLI for generating **reviewable README drafts** from GitHub repositories. It defaults to a deterministic template and never writes to GitHub during generation. An optional Claude mode enriches a draft using public repository evidence.

## What it does

- Accepts an `owner/repo` identifier or HTTPS GitHub URL.
- Resolves the actual default branch, or an explicit branch, tag or commit, and inspects its immutable Git tree.
- Detects common manifests and source files, including Python, Flutter/Dart, JavaScript, TypeScript, C/C++ and Arduino.
- Generates English or Turkish Markdown without an AI key in template mode.
- Optionally uses Claude for AI drafts. Sharing selected public source excerpts requires an additional flag.
- Publishes a separately reviewed local draft only when the target branch and expected README blob SHA are supplied.
- Fails safely on incomplete repository trees, API errors and stale README versions.

## Quick start

Python 3.11 or newer. No third-party Python dependencies.

```sh
git clone https://github.com/AhmedSevindik/github_readme_uretici.git
cd github_readme_uretici
python main.py --help
python main.py generate AhmedSevindik/turkish_validators --output readme-preview.md
```

Omit `--output` to print Markdown to stdout. Local output files are created exclusively; an existing file will not be overwritten. The reported inspected ref, commit and README blob SHA are printed to stderr.

```sh
python main.py generate owner/repo --ref feature/docs --language tr
```

Template mode reads GitHub metadata and file paths, not the implementation contents. It intentionally identifies unverified behavior rather than guessing setup commands or claiming tests passed.

## Optional Claude mode

Set environment variables in your terminal or secret manager, not in source code:

| Variable | Purpose |
| --- | --- |
| `GITHUB_TOKEN` | Optional for reading public repositories; required for publishing, or private template previews |
| `ANTHROPIC_API_KEY` | Required only for Claude mode |
| `ANTHROPIC_MODEL` | An available model ID from your Anthropic account |

The tool reads process environment variables; it does not automatically load a `.env` file.

```sh
python main.py generate owner/repo --engine claude --output ai-draft.md
```

Claude mode sends metadata and selected file paths to Anthropic. To explicitly include source excerpts:

```sh
python main.py generate owner/repo --engine claude --include-source --output source-draft.md
```

The source option reads up to 12 allowlisted files, each at most 64 KiB, and sends at most 2,000 characters per file. It skips common sensitive paths, binaries, generated files and likely embedded secrets. These filters are not a guarantee against secret disclosure. Only use source sharing for public code you are authorized to send; Claude mode rejects private repositories. AI requests may incur provider charges. Always review the draft for mistakes and unsafe links before using it.

## Publish a reviewed README

Inspect the draft and the existing README first. The `generate` command prints the existing root README blob SHA (or `missing`), which serves as an optimistic concurrency check.

Use a repository-scoped fine-grained GitHub token with Contents write permission, preferably on a review branch you created. Publishing is a separate action; the tool does not create branches or pull requests.

```sh
python main.py publish owner/repo --branch feature/docs --expected-sha REPLACE_WITH_README_BLOB_SHA --file readme-preview.md
```

Use `--expected-sha missing` only when the preview explicitly reported that there was no root README. If the README changed after generation, publication is rejected. Existing branch protection and API permissions still apply.

## Architecture

```text
main.py              CLI, preview and explicit publish
github_api.py        GitHub REST transport, snapshot and guarded update
readme_uretici.py    Template renderer and optional Claude generation
test_readme_generator.py  Unit and CLI tests with fake API transport
```

## Quality checks

```sh
python -m unittest discover -v
python main.py --help
```

GitHub Actions runs the tests on Python 3.11, 3.12 and 3.13. Tests use locally mocked API responses and do not need credentials, network access or paid AI requests.

## Türkçe kullanım

```sh
python main.py generate AhmedSevindik/turkish_validators --language tr --output taslak.md
```

Taslak varsayılan olarak GitHub'a yazılmaz. Claude kullanmak isteğe bağlıdır; özel depoların içeriği Claude'a gönderilmez. Dosyayı kontrol ettikten sonra açıkça `publish` komutunu çalıştırabilirsiniz.

## Limitations

This is a CLI draft generator, not a full static analyzer. Large truncated trees are rejected rather than silently summarized. It does not execute repository code, verify installation instructions, automatically publish, infer a license, or promise factual AI output. Live Anthropic responses require your own account and configuration.
