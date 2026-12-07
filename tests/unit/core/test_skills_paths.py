"""The skills package finds the skills and packs that ship inside the hachi package."""

import importlib.resources
from pathlib import Path

import pytest

from hachi.core.skills._bundled_packs import _bundled_packs_root
from hachi.core.skills._skill_packs import _default_skills_root

HACHI = Path(__file__).resolve().parents[3] / "src" / "hachi"


def test_default_skills_root_is_the_bundled_default_skills_folder() -> None:
    root = _default_skills_root()

    assert root.resolve() == (HACHI / "default_skills").resolve()
    assert (root / "manifest.json").is_file()


def test_bundled_packs_root_falls_back_to_the_packs_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(package: str) -> Path:
        raise ModuleNotFoundError(package)

    monkeypatch.setattr(importlib.resources, "files", unavailable)

    assert _bundled_packs_root().resolve() == (HACHI / "packs").resolve()
