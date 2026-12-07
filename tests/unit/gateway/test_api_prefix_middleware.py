"""Unit tests for ``ApiPrefixMiddleware``, the ``/api`` shim ``hachi serve`` mounts.

The web UI calls ``/api/<route>``; the gateway's routes have no prefix. These tests pin the
middleware's one job at the ASGI level, with no FastAPI app involved: strip ``/api`` before
routing, touch nothing else, and never add or replace an ``Authorization`` header.
The end-to-end behavior lives in ``tests/integration/test_serve_api_prefix.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from hachi.gateway.middleware.api_prefix import (
    API_PREFIXED_SCOPE_KEY,
    ApiPrefixMiddleware,
)

_LOCAL_HOST = "127.0.0.1:8787"


def _headers(**fields: str) -> list[tuple[bytes, bytes]]:
    """Build ASGI headers from keyword names, turning ``sec_fetch_site`` into its header."""
    return [(k.replace("_", "-").encode(), v.encode()) for k, v in fields.items()]


async def _receive() -> Message:
    return {"type": "http.request"}


async def _send(_message: Message) -> None:
    return None


def _call(
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    raw_path: bytes | None = None,
    scope_type: str = "http",
) -> dict[str, Any]:
    """Run the middleware once and return the scope the wrapped app received."""
    seen: dict[str, Any] = {}

    async def inner(scope: Scope, _receive: Receive, _send: Send) -> None:
        seen.update(scope)

    scope: Scope = {
        "type": scope_type,
        "path": path,
        "raw_path": raw_path if raw_path is not None else path.encode(),
        "headers": headers if headers is not None else _headers(host=_LOCAL_HOST),
    }
    asyncio.run(ApiPrefixMiddleware(inner)(scope, _receive, _send))
    assert seen, "the wrapped app was not called"
    return seen


def _authorization(seen: dict[str, Any]) -> list[bytes]:
    return [value for key, value in seen["headers"] if key == b"authorization"]


def test_the_prefix_is_stripped_before_routing() -> None:
    seen = _call("/api/sessions")
    assert seen["path"] == "/sessions"
    assert seen["raw_path"] == b"/sessions"
    assert seen[API_PREFIXED_SCOPE_KEY] is True


def test_a_nested_path_and_its_ids_survive() -> None:
    seen = _call("/api/sessions/abc-123/stream", raw_path=b"/api/sessions/abc-123/stream")
    assert seen["path"] == "/sessions/abc-123/stream"
    assert seen["raw_path"] == b"/sessions/abc-123/stream"


@pytest.mark.parametrize("path", ["/sessions", "/health", "/v1/chat/completions", "/apiary", "/"])
def test_paths_without_the_prefix_are_untouched(path: str) -> None:
    seen = _call(path)
    assert seen["path"] == path
    assert API_PREFIXED_SCOPE_KEY not in seen


@pytest.mark.parametrize("path", ["/api", "/api/"])
def test_a_bare_prefix_names_no_route(path: str) -> None:
    """``/api`` and ``/api/`` stay as they are, so the normal 404 answers them."""
    seen = _call(path)
    assert seen["path"] == path
    assert API_PREFIXED_SCOPE_KEY not in seen


def test_only_the_leading_prefix_is_removed() -> None:
    assert _call("/api/api/sessions")["path"] == "/api/sessions"


def test_a_percent_encoded_raw_path_is_dropped_instead_of_left_inconsistent() -> None:
    seen = _call("/api/sessions", raw_path=b"/%61pi/sessions")
    assert seen["path"] == "/sessions"
    assert "raw_path" not in seen


def test_the_original_scope_is_not_mutated() -> None:
    original: Scope = {
        "type": "http",
        "path": "/api/sessions",
        "raw_path": b"/api/sessions",
        "headers": _headers(host=_LOCAL_HOST),
    }
    snapshot = dict(original)

    async def inner(_scope: Scope, _receive: Receive, _send: Send) -> None:
        return None

    asyncio.run(ApiPrefixMiddleware(inner)(original, _receive, _send))
    assert dict(original) == snapshot


@pytest.mark.parametrize("scope_type", ["lifespan", "websocket"])
def test_non_http_scopes_pass_through(scope_type: str) -> None:
    seen = _call("/api/sessions", scope_type=scope_type)
    assert seen["path"] == "/api/sessions"
    assert API_PREFIXED_SCOPE_KEY not in seen


def test_an_authorization_header_is_never_added() -> None:
    """The gateway keeps enforcing its own bearer token on every route."""
    seen = _call("/api/sessions", headers=_headers(host=_LOCAL_HOST))
    assert _authorization(seen) == []
    assert seen["path"] == "/sessions"


def test_a_caller_supplied_authorization_header_is_preserved() -> None:
    headers = _headers(host=_LOCAL_HOST, authorization="Bearer caller-token")
    seen = _call("/api/sessions", headers=headers)
    assert _authorization(seen) == [b"Bearer caller-token"]


@pytest.mark.parametrize(
    "headers",
    [
        _headers(host=_LOCAL_HOST, origin="http://evil.example"),
        _headers(host=_LOCAL_HOST, origin="null"),
        _headers(host=_LOCAL_HOST, sec_fetch_site="cross-site"),
    ],
)
def test_headers_pass_through_unchanged(headers: list[tuple[bytes, bytes]]) -> None:
    """A page on another origin gains nothing from the prefix strip."""
    seen = _call("/api/sessions", headers=headers)
    assert seen["headers"] == headers
