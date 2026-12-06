"""Tests for scripts/check_docstrings.py, the docstring layout check."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import check_docstrings as cd

GOOD = '''def add(x: int, y: int) -> int:
    """Return the sum of two numbers.

    Args:
        x: The first number.
        y: The second number.

    Returns:
        The sum.
    """
    return x + y
'''

BAD_LAYOUT = '''def add(x: int, y: int) -> int:
    """
    return the sum
    """
    return x + y
'''

MISSING = """def add(x: int, y: int) -> int:
    return x + y
"""

METHOD_ONLY = '''class Box:
    """A box."""

    def size(self) -> int:
        return 1
'''


def _write(root: Path, rel: str, text: str) -> str:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return rel


def test_only_python_files_under_src_are_in_scope() -> None:
    assert cd.in_scope("src/hachi/core/agent/_loop.py")
    assert cd.in_scope("src\\hachi\\core\\loop.py")
    assert not cd.in_scope("tests/test_loop.py")
    assert not cd.in_scope("scripts/preflight.py")
    assert not cd.in_scope("src/hachi/default_skills/coder.og")


def test_google_layout_passes(tmp_path: Path) -> None:
    assert cd.run_ruff([_write(tmp_path, "src/m.py", GOOD)], root=tmp_path) == 0


def test_bad_layout_fails(tmp_path: Path) -> None:
    assert cd.run_ruff([_write(tmp_path, "src/m.py", BAD_LAYOUT)], root=tmp_path) != 0


def test_public_function_needs_a_docstring(tmp_path: Path) -> None:
    assert cd.run_ruff([_write(tmp_path, "src/m.py", MISSING)], root=tmp_path) != 0


def test_methods_do_not_need_a_docstring(tmp_path: Path) -> None:
    assert cd.run_ruff([_write(tmp_path, "src/m.py", METHOD_ONLY)], root=tmp_path) == 0


def test_changed_files_come_from_the_merge_base(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    _write(tmp_path, "src/old.py", GOOD)
    git("add", ".")
    git("commit", "-q", "-m", "chore: start")
    git("switch", "-q", "-c", "feature")
    _write(tmp_path, "src/new.py", GOOD)
    _write(tmp_path, "docs/notes.md", "Notes.\n")

    assert sorted(cd.changed_files("main", root=tmp_path) or []) == []  # untracked files
    git("add", ".")
    assert sorted(cd.changed_files("main", root=tmp_path) or []) == ["docs/notes.md", "src/new.py"]


def test_missing_base_means_nothing_to_check(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert cd.changed_files("origin/main", root=tmp_path) is None


def test_explicit_files_are_checked_even_when_unchanged(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    _write(tmp_path, "src/m.py", BAD_LAYOUT)
    git("add", ".")
    git("commit", "-q", "-m", "chore: start")

    assert cd.touched(["src/m.py"], "main", root=tmp_path) == ["src/m.py"]
