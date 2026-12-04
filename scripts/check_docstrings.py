#!/usr/bin/env python
"""Check the docstring layout of the Python files a change touches.

Usage:
    uv run python scripts/check_docstrings.py               # files changed since origin/main
    uv run python scripts/check_docstrings.py --base REF    # files changed since REF
    uv run python scripts/check_docstrings.py PATH [...]    # only these files

Docstrings follow the Google style (docs/style-guide.md). The check runs ruff's
pydocstyle rules with the Google convention on files under src/.
A file must pass as a whole once a change touches it, so the codebase converts one
file at a time instead of in one large change. A file whose only change is an import
line, such as a file updated for a moved module, doesn't count as touched.

Public classes and functions need a docstring. Methods, modules, packages, magic
methods, and __init__ don't, so the check doesn't push filler docstrings.

Exit status is 0 when clean or when nothing applies, 1 on findings, and 2 on errors.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path, PurePosixPath

# Run as `python scripts/check_docstrings.py`, the repo root isn't on sys.path yet.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.changeset import changes, is_import_only, merge_base, read_at, read_now  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
IGNORED = "D100,D102,D104,D105,D107"
RUFF_ARGS = [
    "check",
    "--select",
    "D",
    "--ignore",
    IGNORED,
    "--config",
    'lint.pydocstyle.convention = "google"',
    "--force-exclude",
]


def in_scope(path: str) -> bool:
    """Return True for Python files under src/."""
    p = PurePosixPath(path.replace("\\", "/"))
    return p.suffix == ".py" and p.parts[:1] == ("src",)


def changed_files(base: str, root: Path = ROOT) -> list[str] | None:
    """Return files changed since the merge base with ``base``, or None if it is missing."""
    merge_base = subprocess.run(
        ["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True
    )
    if merge_base.returncode != 0:
        return None
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=ACMR", merge_base.stdout.strip()],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [f for f in diff.stdout.splitlines() if f.strip()]


def touched(files: list[str], base: str, root: Path = ROOT) -> list[str]:
    """Drop files whose only change since the merge base with ``base`` is an import line."""
    sha = merge_base(base, root)
    if sha is None:
        return files
    old_paths = {c.path: c.old_path for c in changes(sha, root)}
    kept = []
    for f in files:
        if f not in old_paths:
            kept.append(f)  # unchanged, but named on the command line
            continue
        old = old_paths[f]
        before = read_at(sha, old, root) if old else None
        if not is_import_only(before, read_now(f, root)):
            kept.append(f)
    return kept


def run_ruff(files: list[str], root: Path = ROOT) -> int:
    """Run the docstring rules on ``files`` and return ruff's exit status."""
    proc = subprocess.run(["ruff", *RUFF_ARGS, *files], cwd=root)
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check docstring layout in changed files.")
    parser.add_argument("paths", nargs="*", help="files to check (default: changed files)")
    parser.add_argument("--base", default="origin/main", help="compare against this ref")
    args = parser.parse_args(argv)

    if args.paths:
        files = args.paths
    else:
        found = changed_files(args.base)
        if found is None:
            print(f"check_docstrings: can't find {args.base}; nothing to compare against.")
            return 0
        files = found
    files = [f for f in files if in_scope(f) and (ROOT / f).is_file()]
    files = touched([f.replace("\\", "/") for f in files], args.base)
    if not files:
        return 0
    try:
        return 1 if run_ruff(files) else 0
    except FileNotFoundError:
        print("check_docstrings: ruff isn't on PATH; run it through `uv run`.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
