"""Tests for the permissions-path editor (exact-token matching, not substring)."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console

from hachi.cli.commands import onboarding
from hachi.core.config import HachiPaths
from hachi.core.security import _permissions as permissions


def _write_perms(tmp_path: Path, value: str) -> Path:
    pfile = tmp_path / "device-permissions.og"
    pfile.write_text(f"allowed_paths={value}\n", encoding="utf-8")
    return pfile


def test_substring_path_is_not_falsely_deduped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(onboarding, "show_current_permissions", lambda _c: None)
    abc = tmp_path / "abc"
    ab = tmp_path / "ab"
    abc.mkdir()
    ab.mkdir()
    pfile = _write_perms(tmp_path, str(abc.resolve()))

    # 'ab' is a path-prefix substring of 'abc' but must still be added.
    onboarding._modify_permissions_path(pfile, "allowed_paths", str(ab), "add", Console())

    tokens = [
        t.strip()
        for t in pfile.read_text(encoding="utf-8").split("allowed_paths=", 1)[1].split(",")
    ]
    assert str(abc.resolve()) in tokens
    assert str(ab.resolve()) in tokens


def test_exact_duplicate_is_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(onboarding, "show_current_permissions", lambda _c: None)
    d = tmp_path / "d"
    d.mkdir()
    pfile = _write_perms(tmp_path, str(d.resolve()))

    onboarding._modify_permissions_path(pfile, "allowed_paths", str(d), "add", Console())
    content = pfile.read_text(encoding="utf-8")
    assert content.count(str(d.resolve())) == 1  # not duplicated


def _paths_under(tmp_path: Path, home: Path) -> HachiPaths:
    return HachiPaths(
        config_dir=home / "Library" / "Application Support" / "hachi",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )


def test_permissions_hint_names_the_file_the_gate_actually_reads(
    tmp_path: Path, monkeypatch
) -> None:
    """The hint used to hard-code ``~/.hachi/device-permissions.og``.

    The gate reads the platformdirs location instead (``~/Library/Application
    Support/hachi`` on macOS, ``~/.config/hachi`` on Linux), so the old hint
    pointed users at a file that does not exist and told them to edit it.
    """
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    paths = _paths_under(tmp_path, fake_home)
    monkeypatch.setattr(permissions, "get_hachi_paths", lambda: paths)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    # Path.expanduser() reads HOME on POSIX and USERPROFILE on Windows; conftest
    # redirects both for hermeticity, so point both at the fake home.
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    hint = permissions.permissions_hint()

    assert paths.permissions_file.name == "device-permissions.og"
    assert hint == f"~/{paths.permissions_file.relative_to(fake_home)}"
    assert Path(hint).expanduser() == paths.permissions_file, (
        f"hint points at {hint!r}, but the gate reads {paths.permissions_file}"
    )


def test_permissions_hint_is_absolute_when_the_file_lives_outside_home(
    tmp_path: Path, monkeypatch
) -> None:
    outside = tmp_path / "elsewhere" / "hachi"
    paths = HachiPaths(
        config_dir=outside,
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    monkeypatch.setattr(permissions, "get_hachi_paths", lambda: paths)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))

    assert permissions.permissions_hint() == str(paths.permissions_file)
