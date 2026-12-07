"""Tests for scripts/verify_dist.py and the PyPI release workflow guardrails (BB-94)."""

from __future__ import annotations

import tarfile
import zipfile
from io import BytesIO
from pathlib import Path

from scripts.verify_dist import verify_dist_dir, verify_sdist, verify_wheel

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_fake_wheel(dest: Path, *, empty: bool = False, leak_anvaya: bool = False) -> Path:
    whl = dest / "hachi_og-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "hachi_og-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\nhachi = hachi.cli.main:app\n",
        )
        if not empty:
            zf.writestr("hachi/cli/main.py", "# main\n" + ("x" * 210_000))
            zf.writestr("hachi/cli/wizard/__init__.py", "# wizard\n")
            for i in range(105):
                zf.writestr(f"hachi/core/mod_{i}.py", f"# mod {i}\n")
            zf.writestr("hachi/default_skills/brain.og", "::meta\n")
            for i in range(25):
                zf.writestr(f"hachi/default_skills/skill_{i}.og", "::meta\n")
        if leak_anvaya:
            zf.writestr(".anvaya/scratch.txt", "secret")
    return whl


def _build_fake_sdist(dest: Path, *, empty: bool = False) -> Path:
    sdist = dest / "hachi_og-0.1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as tf:
        if not empty:
            for i in range(105):
                data = f"# mod {i}\n".encode()
                info = tarfile.TarInfo(f"hachi_og-0.1.0/src/hachi/mod_{i}.py")
                info.size = len(data)
                tf.addfile(info, BytesIO(data))
            for i in range(25):
                data = b"::meta\n"
                info = tarfile.TarInfo(f"hachi_og-0.1.0/src/hachi/default_skills/skill_{i}.og")
                info.size = len(data)
                tf.addfile(info, BytesIO(data))
    return sdist


def test_verify_wheel_rejects_empty_bb94_wheel(tmp_path: Path) -> None:
    whl = _build_fake_wheel(tmp_path, empty=True)
    errors = verify_wheel(whl)
    assert errors
    assert any("BB-94" in e or "small" in e for e in errors)


def test_verify_wheel_rejects_leaked_anvaya_scratch(tmp_path: Path) -> None:
    whl = _build_fake_wheel(tmp_path, empty=False, leak_anvaya=True)
    errors = verify_wheel(whl)
    assert any(".anvaya" in e for e in errors)


def test_verify_dist_dir_passes_for_healthy_artifacts(tmp_path: Path) -> None:
    _build_fake_wheel(tmp_path, empty=False)
    _build_fake_sdist(tmp_path, empty=False)
    assert verify_dist_dir(tmp_path) == []


def test_verify_sdist_rejects_missing_src(tmp_path: Path) -> None:
    sdist = _build_fake_sdist(tmp_path, empty=True)
    errors = verify_sdist(sdist)
    assert errors


def test_release_workflow_runs_verify_dist_and_smoke_test() -> None:
    text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "scripts/verify_dist.py" in text
    assert "hachi quickstart --help" in text
    assert "pypa/gh-action-pypi-publish" in text
