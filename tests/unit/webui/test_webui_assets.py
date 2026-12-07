"""The web UI must be served from package data, not only from a source checkout.

BB-170: the published wheel carried no built frontend, and ``hachi serve`` looked
for the UI only in the source checkout and in the current working directory.
A ``uv tool install`` therefore printed "frontend/dist not found" and served the
gateway alone.

These tests lay out a wheel-like package (a ``hachi/webui`` directory holding the
Vite build) with no ``frontend/`` anywhere else on disk, and assert that the app
serves the SPA from it.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.webui import resolve_frontend_dist

SPA_MARKER = "<!--SPA-ROOT-MARKER-->"
ASSET_NAME = "index-B0a1C2d3.js"


def _write_web_ui(directory: Path) -> Path:
    """Write a minimal Vite build into *directory* and return it."""
    directory.mkdir(parents=True)
    index = f"<html><body>{SPA_MARKER}</body></html>"
    (directory / "index.html").write_text(index, encoding="utf-8")
    assets = directory / "assets"
    assets.mkdir()
    (assets / ASSET_NAME).write_text("console.log('hachi')", encoding="utf-8")
    return directory


def _empty_directory(parent: Path, name: str) -> Path:
    """Create and return an empty directory, standing in for a checkout or a shell."""
    directory = parent / name
    directory.mkdir()
    return directory


def _dist_without_index_html(directory: Path) -> Path:
    """Create a ``dist`` directory that holds no ``index.html`` and return it."""
    (directory / "assets").mkdir(parents=True)
    return directory


def test_an_installed_wheel_resolves_the_web_ui_from_package_data(tmp_path: Path) -> None:
    """BB-170: the bundled build wins when there is no checkout to fall back to."""
    site_packages = tmp_path / "site-packages" / "hachi" / "webui"
    bundled = _write_web_ui(site_packages / "dist")

    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=_empty_directory(tmp_path, "checkout"),
        working_directory=_empty_directory(tmp_path, "shell"),
    )

    assert resolved == bundled


def test_a_dist_without_index_html_falls_through_to_the_next_candidate(tmp_path: Path) -> None:
    """BB-170: a directory without ``index.html`` is not a build, so it never wins."""
    site_packages = tmp_path / "site-packages" / "hachi" / "webui"
    _dist_without_index_html(site_packages / "dist")
    checkout = _empty_directory(tmp_path, "checkout")
    built = _write_web_ui(checkout / "frontend" / "dist")

    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=checkout,
        working_directory=_empty_directory(tmp_path, "shell"),
    )

    assert resolved == built


def test_dist_directories_without_index_html_resolve_to_none(tmp_path: Path) -> None:
    """BB-170: a candidate can exist and still hold no web UI to mount."""
    site_packages = tmp_path / "site-packages" / "hachi" / "webui"
    _dist_without_index_html(site_packages / "dist")
    checkout = _empty_directory(tmp_path, "checkout")
    _dist_without_index_html(checkout / "frontend" / "dist")
    shell = _empty_directory(tmp_path, "shell")
    _dist_without_index_html(shell / "frontend" / "dist")

    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=checkout,
        working_directory=shell,
    )

    assert resolved is None


def test_a_checkout_without_a_bundle_still_serves_frontend_dist(tmp_path: Path) -> None:
    """A development checkout builds into ``frontend/dist`` and keeps working."""
    site_packages = _empty_directory(tmp_path, "webui")
    checkout = _empty_directory(tmp_path, "checkout")
    built = _write_web_ui(checkout / "frontend" / "dist")

    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=checkout,
        working_directory=_empty_directory(tmp_path, "shell"),
    )

    assert resolved == built


def test_the_working_directory_serves_a_build_next_to_the_caller(tmp_path: Path) -> None:
    """Running the command from a checkout that is not the installed one still works."""
    site_packages = _empty_directory(tmp_path, "webui")
    shell = _empty_directory(tmp_path, "shell")
    built = _write_web_ui(shell / "frontend" / "dist")

    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=_empty_directory(tmp_path, "checkout"),
        working_directory=shell,
    )

    assert resolved == built


def test_an_install_with_no_build_anywhere_resolves_to_none(tmp_path: Path) -> None:
    """Without a build the gateway starts on its own, as before."""
    resolved = resolve_frontend_dist(
        _empty_directory(tmp_path, "webui"),
        checkout_root=_empty_directory(tmp_path, "checkout"),
        working_directory=_empty_directory(tmp_path, "shell"),
    )

    assert resolved is None


def test_the_bundled_web_ui_serves_the_spa_shell(tmp_path: Path) -> None:
    """BB-170: ``GET /`` returns the SPA from package data with no ``frontend/`` on disk."""
    site_packages = tmp_path / "site-packages" / "hachi" / "webui"
    _write_web_ui(site_packages / "dist")
    resolved = resolve_frontend_dist(
        site_packages,
        checkout_root=_empty_directory(tmp_path, "checkout"),
        working_directory=_empty_directory(tmp_path, "shell"),
    )
    assert resolved is not None

    app = create_gateway_app(GatewayControlPlane(), frontend_dist=resolved)
    with TestClient(app, raise_server_exceptions=False) as client:
        root = client.get("/")
        asset = client.get(f"/assets/{ASSET_NAME}")

    assert root.status_code == 200
    assert SPA_MARKER in root.text
    assert asset.status_code == 200
    assert "console.log" in asset.text
