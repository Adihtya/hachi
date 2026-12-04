"""Tests for scripts/changeset.py, which reads what a change touched since its merge base."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.changeset import Change, changes, is_import_only, merge_base, read_at, read_now


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_changes_report_added_modified_renamed_and_deleted_files(tmp_path: Path) -> None:
    _repo(tmp_path)
    body = "".join(f"def f{i}() -> int:\n    return {i}\n\n\n" for i in range(20))
    _write(tmp_path, "keep.py", "x = 1\n")
    _write(tmp_path, "old_name.py", body)
    _write(tmp_path, "gone.py", "y = 2\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "chore: start")
    base = merge_base("main", tmp_path)
    assert base is not None

    _write(tmp_path, "keep.py", "x = 2\n")
    _git(tmp_path, "mv", "old_name.py", "new_name.py")
    _git(tmp_path, "rm", "-q", "gone.py")
    _write(tmp_path, "added.py", "z = 3\n")
    _git(tmp_path, "add", ".")

    found = sorted(changes(base, tmp_path), key=lambda c: c.path)
    assert found == [
        Change("A", "added.py", None),
        Change("D", "gone.py", "gone.py"),
        Change("M", "keep.py", "keep.py"),
        Change("R", "new_name.py", "old_name.py"),
    ]
    assert read_at(base, "old_name.py", tmp_path) == body
    assert read_now("new_name.py", tmp_path) == body
    assert read_now("gone.py", tmp_path) is None


def test_missing_base_has_no_merge_base(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert merge_base("origin/main", tmp_path) is None


def test_import_changes_alone_are_import_only() -> None:
    before = "import os\nfrom a.b import c\n\n\ndef f() -> int:\n    return c(os.sep)\n"
    new_import = "import os\nfrom a.new_home import (\n    c,\n)\n"
    after = new_import + "\n\ndef f() -> int:\n    return c(os.sep)\n"
    assert is_import_only(before, after)


def test_code_changes_are_not_import_only() -> None:
    before = "import os\n\n\ndef f() -> str:\n    return os.sep\n"
    after = "import os\n\n\ndef f() -> str:\n    return os.linesep\n"
    assert not is_import_only(before, after)


def test_added_deleted_or_unparsable_files_are_not_import_only() -> None:
    assert not is_import_only(None, "x = 1\n")
    assert not is_import_only("x = 1\n", None)
    assert not is_import_only("def (:\n", "def (:\n")
