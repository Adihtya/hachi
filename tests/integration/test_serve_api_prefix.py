"""``hachi serve``: the bundled web UI reaches the gateway API through ``/api``.

The UI calls ``/api/<route>`` (``frontend/src/lib/data/client.ts`` defaults ``API_BASE`` to
``/api``). In dev, Vite strips the prefix; in Docker, nginx does. Under ``hachi serve`` the
gateway serves the SPA itself on the same port and has no ``/api`` routes, so every UI call
answered 404 (BB-174). ``ApiPrefixMiddleware`` plays the proxy's stripping role here.

The middleware supplies no token, so a request without one still answers 401. The ASGI-level
edge cases live in ``tests/unit/gateway/test_api_prefix_middleware.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

SPA_MARKER = "<!--SPA-ROOT-MARKER-->"
_TOKEN = "serve-ui-test-token"
_LOCAL_ORIGIN = "http://127.0.0.1:8787"


def _capabilities() -> list[dict[str, Any]]:
    """The payload ``GET /capabilities`` returns, which requires the bearer token."""
    return [
        {
            "id": "probe",
            "kind": "native_integration",
            "enabled": False,
            "configured": True,
            "auth_type": "oauth2",
            "connected": True,
            "status": "connected",
        }
    ]


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / "index.html").write_text(f"<html><body>{SPA_MARKER}</body></html>", "utf-8")
    return directory


def _is_spa(response: Any) -> bool:
    return SPA_MARKER in (response.text or "")


def _without_time(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop the field that changes between two requests."""
    return {key: value for key, value in payload.items() if key != "time"}


def _config() -> dict[str, Any]:
    """The settings document ``GET /config`` returns, which requires the bearer token."""
    return {"permissions": {"tier": "guided"}, "provider": {"kind": "anthropic"}}


@contextmanager
def _client(
    dist: Path | None,
    *,
    bind_host: str | None = "127.0.0.1",
    token: str | None = _TOKEN,
    base_url: str = _LOCAL_ORIGIN,
) -> Iterator[TestClient]:
    control_plane = GatewayControlPlane(get_capabilities=_capabilities, get_config=_config)
    app = create_gateway_app(
        control_plane, auth_token=token, bind_host=bind_host, frontend_dist=dist
    )
    with TestClient(app, base_url=base_url, raise_server_exceptions=False) as client:
        yield client


def test_a_prefixed_public_route_reaches_the_gateway(dist: Path) -> None:
    """``/api/health`` resolves to ``/health``, compared without the time field."""
    with _client(dist) as client:
        direct = client.get("/health")
        via_api = client.get("/api/health")
    assert via_api.status_code == 200
    assert not _is_spa(via_api)
    assert _without_time(via_api.json()) == _without_time(direct.json())
    assert via_api.json()["status"] == "ok"


def test_the_web_ui_reaches_a_protected_route_with_its_token(dist: Path) -> None:
    with _client(dist) as client:
        response = client.get("/api/config", headers={"Authorization": f"Bearer {_TOKEN}"})
        anonymous = client.get("/api/config")
    assert response.status_code == 200
    assert not _is_spa(response)
    assert anonymous.status_code == 401


def test_a_prefixed_protected_route_without_a_token_is_a_401(dist: Path) -> None:
    """The middleware never authenticates for the browser; the token check still applies."""
    with _client(dist) as client:
        anonymous = client.get("/api/capabilities")
        authorized = client.get("/api/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"})
    assert anonymous.status_code == 401
    assert not _is_spa(anonymous)
    assert authorized.status_code == 200
    assert authorized.json()[0]["id"] == "probe"


def test_explicit_credentials_are_never_replaced(dist: Path) -> None:
    with _client(dist) as client:
        response = client.get("/api/capabilities", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401


def test_unprefixed_protected_routes_still_require_the_token(dist: Path) -> None:
    """The shim works per request: a plain API client is unchanged."""
    with _client(dist) as client:
        assert client.get("/capabilities").status_code == 401
        ok = client.get("/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"})
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:5173"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_a_page_on_another_origin_cannot_borrow_a_token(
    dist: Path, headers: dict[str, str]
) -> None:
    with _client(dist) as client:
        response = client.get("/api/capabilities", headers=headers)
    assert response.status_code == 401


def test_a_dns_rebinding_host_cannot_borrow_a_token(dist: Path) -> None:
    with _client(dist, base_url="http://evil.example:8787") as client:
        response = client.get("/api/capabilities")
    assert response.status_code == 401


def test_a_non_loopback_bind_strips_the_prefix_and_asks_for_the_token(dist: Path) -> None:
    with _client(dist, bind_host="0.0.0.0") as client:  # noqa: S104 - a bind address, not a socket
        assert client.get("/api/capabilities").status_code == 401
        ok = client.get("/api/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"})
    assert ok.status_code == 200


def test_a_missing_route_under_the_prefix_is_a_404_not_the_spa(dist: Path) -> None:
    with _client(dist) as client:
        response = client.get("/api/definitely-not-a-route")
    assert response.status_code == 404
    assert not _is_spa(response)


def test_the_spa_still_loads_and_deep_links_still_fall_back(dist: Path) -> None:
    """Registering the middleware must not change how the UI itself is served."""
    with _client(dist) as client:
        root = client.get("/")
        deep_link = client.get("/conversation")
    assert root.status_code == 200
    assert _is_spa(root)
    assert deep_link.status_code == 200
    assert _is_spa(deep_link)


def test_no_auth_mode_still_strips_the_prefix(
    dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    with _client(dist, token=None) as client:
        assert client.get("/api/capabilities").status_code == 200


def test_without_a_frontend_the_prefix_is_not_special() -> None:
    """``hachi gateway`` mounts no UI, so it registers no ``/api`` shim."""
    with _client(None) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/health").status_code == 404
