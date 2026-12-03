#!/usr/bin/env python
"""Check a pull request's title, description, commits, and linked issue.

CI runs this on every pull request (.github/workflows/pr.yml) with the event file
GitHub provides. You can run it on a saved event file too:

    python scripts/check_pr.py path/to/event.json [--commits]

The checks:

- The title follows Conventional Commits, like a commit header.
- The description follows the writing rules in docs/style-guide.md.
- The description links an issue with a closing keyword, such as `Closes #123`,
  unless the pull request has the `trivial` label.
- With --commits, every commit message in the pull request passes the same check
  as the commit-msg hook, because merge commits keep each commit on main.

Pull requests opened by bots are skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

# Run as `python scripts/check_pr.py`, the repo root isn't on sys.path yet.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.check_prose import ROOT, Finding, Rules, check_message, load_rules  # noqa: E402

TRIVIAL_LABEL = "trivial"
CLOSING_KEYWORD = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+(?:[\w.-]+/[\w.-]+)?#\d+\b",
    re.IGNORECASE,
)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def check_pull_request(event: dict[str, Any], rules: Rules) -> list[Finding]:
    """Check the title, description, and linked issue of the event's pull request."""
    pr = event["pull_request"]
    if (pr.get("user") or {}).get("type") == "Bot":
        return []
    title = pr.get("title") or ""
    body = HTML_COMMENT.sub("", pr.get("body") or "")
    labels = {label["name"] for label in pr.get("labels") or []}

    findings = [
        replace(f, path="title") for f in check_message(title, rules, label="title", commit=True)
    ]
    findings += check_message(body, rules, label="description", commit=False)
    if TRIVIAL_LABEL not in labels and not CLOSING_KEYWORD.search(body):
        findings.append(
            Finding(
                "description",
                1,
                "linked-issue",
                "link the issue with 'Closes #123', or ask a maintainer for the "
                f"'{TRIVIAL_LABEL}' label",
            )
        )
    return findings


def check_commits(base: str, head: str, rules: Rules, root: Path = ROOT) -> list[Finding]:
    """Check the message of every non-merge commit in base..head."""
    shas = subprocess.run(
        ["git", "rev-list", "--no-merges", f"{base}..{head}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    findings: list[Finding] = []
    for sha in shas:
        message = subprocess.run(
            ["git", "log", "-1", "--format=%B", sha],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
        findings += check_message(message, rules, label=f"commit {sha[:8]}", commit=True)
    return findings


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="Check a pull request.")
    parser.add_argument("event", nargs="?", default=os.environ.get("GITHUB_EVENT_PATH"))
    parser.add_argument("--commits", action="store_true", help="also check commit messages")
    args = parser.parse_args(argv)
    if not args.event:
        parser.error("pass the event file, or set GITHUB_EVENT_PATH")

    event = json.loads(Path(args.event).read_text(encoding="utf-8"))
    rules = load_rules()
    findings = check_pull_request(event, rules)
    pr = event["pull_request"]
    if args.commits and (pr.get("user") or {}).get("type") != "Bot":
        findings += check_commits(pr["base"]["sha"], pr["head"]["sha"], rules)

    for f in findings:
        print(f)
    if findings:
        print(f"\n{len(findings)} finding(s). See CONTRIBUTING.md and docs/style-guide.md.")
        return 1
    print("Pull request checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
