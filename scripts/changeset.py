"""Read what a change touched since its merge base.

The ratchet checks compare each changed file with its version at the merge base,
so they need the same view of a change: which files were added, modified, renamed,
or deleted, and what each file looked like before and after.
"After" is the working tree, which is the staged content when pre-commit runs and
the pull request head in CI.
"""

from __future__ import annotations

import ast
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class Change:
    """One file in a change.

    Attributes:
        status: ``A`` (added), ``M`` (modified), ``R`` (renamed), or ``D`` (deleted).
        path: The path now, or the old path for a deleted file.
        old_path: The path at the merge base, or None for an added file.
    """

    status: str
    path: str
    old_path: str | None


def merge_base(base: str, root: Path = ROOT) -> str | None:
    """Return the merge base of ``base`` and HEAD, or None if ``base`` is missing."""
    proc = subprocess.run(
        ["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else None


def changes(base_sha: str, root: Path = ROOT) -> list[Change]:
    """Return the tracked files that differ between ``base_sha`` and the working tree.

    Renames are detected, so a moved file is one change with both paths.
    """
    out = subprocess.run(
        ["git", "diff", "--name-status", "-M", "-z", base_sha],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    fields = [f for f in out.split("\0") if f]
    result: list[Change] = []
    i = 0
    while i < len(fields):
        code = fields[i][0]
        if code in "RC":
            old, new = fields[i + 1], fields[i + 2]
            result.append(Change("R" if code == "R" else "A", new, old if code == "R" else None))
            i += 3
            continue
        path = fields[i + 1]
        if code == "A":
            result.append(Change("A", path, None))
        elif code == "D":
            result.append(Change("D", path, path))
        else:
            result.append(Change("M", path, path))
        i += 2
    return result


def read_at(sha: str, path: str, root: Path = ROOT) -> str | None:
    """Return a file's text at ``sha``, or None if it didn't exist there."""
    proc = subprocess.run(["git", "show", f"{sha}:{path}"], cwd=root, capture_output=True)
    return proc.stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None


def read_now(path: str, root: Path = ROOT) -> str | None:
    """Return a file's text in the working tree, or None if it doesn't exist."""
    target = root / path
    return target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None


class _DropImports(ast.NodeTransformer):
    def visit_Import(self, node: ast.Import) -> None:
        return None

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        return None


def is_import_only(before: str | None, after: str | None) -> bool:
    """Return True when two versions of a Python file differ only in import statements.

    A move updates the imports of every file that used the moved code; those files
    don't count as touched. Line numbers and formatting are ignored.
    """
    if before is None or after is None:
        return False
    try:
        old, new = ast.parse(before), ast.parse(after)
    except SyntaxError:
        return False
    return ast.dump(_DropImports().visit(old)) == ast.dump(_DropImports().visit(new))
