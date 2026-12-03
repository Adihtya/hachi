"""Tests for scripts/check_pr.py, the pull request check."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import check_pr
from scripts.check_prose import load_rules

RULES = load_rules()
ROOT = Path(__file__).resolve().parents[1]

# prose: off
# Fixtures below break the rules on purpose.
EM = "\u2014"


def _event(
    title: str = "fix(gateway): reject empty tokens",
    body: str = "Empty tokens passed the check.\n\nCloses #12",
    labels: tuple[str, ...] = (),
    user_type: str = "User",
) -> dict[str, Any]:
    return {
        "pull_request": {
            "title": title,
            "body": body,
            "labels": [{"name": name} for name in labels],
            "user": {"type": user_type},
            "base": {"sha": "a"},
            "head": {"sha": "b"},
        }
    }


def _rules_for(event: dict[str, Any]) -> list[str]:
    return [f.rule for f in check_pr.check_pull_request(event, RULES)]


def test_good_pull_request_passes() -> None:
    assert _rules_for(_event()) == []


def test_title_must_follow_conventional_commits() -> None:
    assert _rules_for(_event(title="Fixed the gateway")) == ["commit-header"]


def test_description_follows_the_writing_rules() -> None:
    assert _rules_for(_event(body=f"A robust fix {EM} really.\n\nFixes #3")) == ["em-dash", "hype"]


def test_template_comments_are_ignored() -> None:
    body = f"<!-- Write a robust summary {EM} here. -->\nThe fix.\n\nResolves #4"
    assert _rules_for(_event(body=body)) == []


@pytest.mark.parametrize(
    "body", ["Closes #1", "fixes #22", "Resolved: #3", "Closes OpenGigantic/hachi#5"]
)
def test_closing_keywords(body: str) -> None:
    assert _rules_for(_event(body=body)) == []


@pytest.mark.parametrize("body", ["Related to #1", "See issue 4", "Closes #", ""])
def test_missing_issue_link_is_flagged(body: str) -> None:
    assert _rules_for(_event(body=body)) == ["linked-issue"]


def test_trivial_label_skips_the_issue_link() -> None:
    assert _rules_for(_event(body="Fix a typo.", labels=("trivial",))) == []


def test_bot_pull_requests_are_skipped() -> None:
    assert _rules_for(_event(title="Bump x from 1 to 2", body="", user_type="Bot")) == []


# prose: on


def test_commit_messages_in_the_range_are_checked(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    git("commit", "-q", "--allow-empty", "-m", "chore: start")
    base = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "feat: add a thing")
    git("commit", "-q", "--allow-empty", "-m", "Added another thing")
    head = git("rev-parse", "HEAD")

    findings = check_pr.check_commits(base, head, RULES, root=tmp_path)
    assert [f.rule for f in findings] == ["commit-header"]


def test_runs_as_a_script(tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps(_event()), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_pr.py"), str(event)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Pull request checks passed." in proc.stdout
