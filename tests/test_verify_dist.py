"""Tests for scripts/verify_dist.py and the PyPI release workflow guardrails.

Covers BB-94 (an empty wheel that still built) and BB-170 (a wheel that shipped
without the built web UI).
"""

from __future__ import annotations

import tarfile
import zipfile
from io import BytesIO
from pathlib import Path

from scripts.verify_dist import verify_dist_dir, verify_sdist, verify_wheel

REPO_ROOT = Path(__file__).resolve().parent.parent

HASHED_ASSET = "assets/index-B0a1C2d3.js"


def _build_fake_wheel(
    dest: Path,
    *,
    empty: bool = False,
    leak_anvaya: bool = False,
    webui: bool = True,
    asset_name: str = HASHED_ASSET,
) -> Path:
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
        if webui:
            zf.writestr("hachi/webui/__init__.py", "")
            zf.writestr("hachi/webui/dist/index.html", "<html></html>")
            zf.writestr(f"hachi/webui/dist/{asset_name}", "console.log('hachi')\n")
        if leak_anvaya:
            zf.writestr(".anvaya/scratch.txt", "secret")
    return whl


def _build_fake_sdist(
    dest: Path, *, empty: bool = False, webui: bool = True, asset_name: str = HASHED_ASSET
) -> Path:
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
        if webui:
            for name in ("frontend/dist/index.html", f"frontend/dist/{asset_name}"):
                data = b"<html></html>\n" if name.endswith(".html") else b"console.log('x')\n"
                info = tarfile.TarInfo(f"hachi_og-0.1.0/{name}")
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


def test_verify_wheel_rejects_a_wheel_without_the_web_ui(tmp_path: Path) -> None:
    """BB-170: publishing a wheel without the built UI serves the gateway alone."""
    whl = _build_fake_wheel(tmp_path, webui=False)
    errors = verify_wheel(whl)
    assert any("missing the built web UI" in e and "BB-170" in e for e in errors)


def test_verify_wheel_rejects_a_web_ui_without_a_hashed_asset(tmp_path: Path) -> None:
    """A build whose only asset has no content hash is not a Vite build."""
    whl = _build_fake_wheel(tmp_path, asset_name="assets/index.js")
    errors = verify_wheel(whl)
    assert any("no hashed asset" in e for e in errors)


def test_verify_wheel_accepts_the_bundled_web_ui(tmp_path: Path) -> None:
    whl = _build_fake_wheel(tmp_path)
    assert verify_wheel(whl) == []


def test_verify_sdist_rejects_a_missing_web_ui(tmp_path: Path) -> None:
    """The wheel built from the sdist takes the UI from it, so the sdist needs it too."""
    sdist = _build_fake_sdist(tmp_path, webui=False)
    errors = verify_sdist(sdist)
    assert any("missing the built web UI" in e and "frontend/dist" in e for e in errors)


def test_verify_sdist_rejects_a_web_ui_without_a_hashed_asset(tmp_path: Path) -> None:
    sdist = _build_fake_sdist(tmp_path, asset_name="assets/index.js")
    errors = verify_sdist(sdist)
    assert any("no hashed asset" in e for e in errors)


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


def test_release_workflow_builds_the_web_ui_before_packaging() -> None:
    """BB-170: the wheel can only bundle a web UI that the workflow built first."""
    text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    install = text.index("npm ci --prefix frontend")
    build = text.index("npm run build --prefix frontend")
    packaging = text.index("run: uv build")
    assert install < build < packaging
    assert "actions/setup-node" in text


def test_the_wheel_bundles_the_web_ui_from_frontend_dist() -> None:
    """BB-170: the Hatch build hook maps the frontend build into the package."""
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    hook = (REPO_ROOT / "hatch_build.py").read_text(encoding="utf-8")
    assert "[tool.hatch.build.hooks.custom]" in pyproject
    assert 'path = "hatch_build.py"' in pyproject
    assert "hachi/webui/dist" in hook
