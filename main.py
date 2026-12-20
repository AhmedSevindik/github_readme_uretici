"""Generate first; publish a separately reviewed file only on request."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from github_api import ApiError, GitHubClient, MAX_README_BYTES
from readme_uretici import claude, template


def parser():
    cli = argparse.ArgumentParser(description="Generate reviewable GitHub README drafts.")
    commands = cli.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate", help="Generate a draft without changing GitHub.")
    gen.add_argument("repository", help="owner/repo or HTTPS GitHub URL")
    gen.add_argument("--ref", help="Branch, tag or commit; defaults to repository default branch")
    gen.add_argument("--language", choices=("en", "tr"), default="en")
    gen.add_argument("--engine", choices=("template", "claude"), default="template")
    gen.add_argument("--include-source", action="store_true",
                     help="Explicitly send bounded public source excerpts to Claude")
    gen.add_argument("--output", type=Path, help="Create a new local file instead of writing to stdout")
    pub = commands.add_parser("publish", help="Publish an already reviewed local README.")
    pub.add_argument("repository")
    pub.add_argument("--branch", required=True)
    pub.add_argument("--expected-sha", required=True,
                     help="README blob SHA from the corresponding preview, or missing")
    pub.add_argument("--file", type=Path, required=True)
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        client = GitHubClient(os.environ.get("GITHUB_TOKEN", ""))
        if args.command == "generate":
            if args.include_source and args.engine != "claude":
                raise ValueError("--include-source requires --engine claude.")
            if args.output is not None and args.output.exists():
                raise ValueError("Output already exists; choose a new filename.")
            key = os.environ.get("ANTHROPIC_API_KEY", "")
            model = os.environ.get("ANTHROPIC_MODEL", "")
            if args.engine == "claude" and (not key or not model):
                raise ValueError("Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL for Claude mode.")
            snapshot = client.snapshot(args.repository, args.ref)
            if args.engine == "claude":
                if snapshot.private:
                    raise ValueError("Claude mode is limited to public repositories.")
                samples = client.snippets(snapshot) if args.include_source else None
                markdown = claude(snapshot, key=key, model=model,
                                  language=args.language, samples=samples)
            else:
                markdown = template(snapshot, args.language)
            if args.output:
                with args.output.open("x", encoding="utf-8", newline="\n") as file:
                    file.write(markdown)
                print(f"Draft saved: {args.output}", file=sys.stderr)
            else:
                print(markdown, end="")
            print(f"Inspected ref: {snapshot.ref}; commit: {snapshot.commit_sha}", file=sys.stderr)
            print(f"README blob SHA: {snapshot.readme_sha or 'missing'}", file=sys.stderr)
            print("Preview only. No GitHub files changed.", file=sys.stderr)
        else:
            if not args.file.is_file():
                raise ValueError("Choose a local README file.")
            with args.file.open("rb") as file:
                raw = file.read(MAX_README_BYTES + 1)
            if len(raw) > MAX_README_BYTES:
                raise ValueError("README must be at most 256 KiB.")
            commit = client.publish(args.repository, args.branch, args.expected_sha, raw.decode("utf-8"))
            print(f"README published to {args.branch}: commit {commit}")
        return 0
    except (ApiError, ValueError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
