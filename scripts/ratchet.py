"""The shared pieces of the ratchet checks: findings, file versions, and counts.

`scripts/check_standard.py` and `scripts/biome.py` compare each changed file with its
version at the merge base. They report in the same shape and compare counts the same
way, so findings can move with code between changed files.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from scripts.changeset import Change


@dataclass(frozen=True, slots=True)
class Finding:
    """One way a change breaks the ratchet."""

    path: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.rule}: {self.message}"


@dataclass(frozen=True, slots=True)
class Version:
    """A changed file before and after the change (None where it doesn't exist)."""

    change: Change
    before: str | None
    after: str | None


def source_lines(text: str) -> list[str]:
    """Split ``text`` into lines the way Python numbers them.

    ``str.splitlines`` also splits on form feeds and other separators that Python
    source doesn't treat as line ends, which would shift line numbers.
    """
    lines = re.split(r"\r\n|\r|\n", text)
    return lines[:-1] if lines and lines[-1] == "" else lines


def count_lines(text: str) -> int:
    """Return the number of lines in ``text``."""
    return len(source_lines(text))


def compare_counts(
    pairs: list[tuple[str, Counter[str], Counter[str]]],
    rule: str,
    describe: Callable[[str, int], str],
) -> list[Finding]:
    """Report counts that grew, letting findings move between the changed files.

    Args:
        pairs: For each changed file, its path and its counts before and after.
        rule: The rule id to report findings under.
        describe: Builds the message from a counted key and how many were added.

    Returns:
        One finding per file and key whose count grew beyond what moved there.
    """
    moved: Counter[str] = Counter()
    for _, before, after in pairs:
        moved.update({k: before[k] - after[k] for k in before if before[k] > after[k]})
    findings = []
    for path, before, after in pairs:
        for key in sorted(after):
            extra = after[key] - before[key]
            if extra <= 0:
                continue
            offset = min(extra, moved[key])
            moved[key] -= offset
            extra -= offset
            if extra > 0:
                findings.append(Finding(path, rule, describe(key, extra)))
    return findings
