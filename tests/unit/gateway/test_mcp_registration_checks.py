"""Tests for the checks on a request to register an MCP server."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.gateway.mcp_registration import (
    name_or_transport_error,
    remote_url_error,
    secret_values_error,
    stdio_error,
)


class _Store:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, key: str) -> str | None:
        return self._values.get(key)


@pytest.fixture
def secret_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values: dict[str, str] = {}
    monkeypatch.setattr(
        "hachi.core.security._secret_store.create_default_secret_store",
        lambda *_a, **_k: _Store(values),
    )
    return values


def test_a_safe_name_and_known_transport_pass() -> None:
    assert name_or_transport_error("gmail-2_x", "sse") is None


@pytest.mark.parametrize("name", ["", "has space", "a;b", "a/b"])
def test_a_name_that_is_not_an_identifier_is_rejected(name: str) -> None:
    assert name_or_transport_error(name, "stdio") == (
        "name must be non-empty and contain only letters, digits, hyphens, underscores"
    )


def test_an_unknown_transport_is_rejected_with_the_known_ones() -> None:
    assert name_or_transport_error("ok", "ftp") == "transport must be one of: http, sse, stdio"


def test_a_stdio_server_with_an_allowed_launcher_and_args_passes() -> None:
    assert stdio_error("npx", "-y @scope/mcp") is None


def test_a_stdio_command_outside_the_launchers_is_rejected() -> None:
    assert stdio_error("bash", "-c x") == (
        "command must be one of: node, npx, python, python3, uv, uvx"
    )


def test_a_stdio_server_needs_args() -> None:
    assert stdio_error("npx", "") == "args is required for stdio transport"


@pytest.mark.parametrize(
    "args", ["a; rm", "a && b", "a || b", "a | b", "`x`", "$(x)", "${HOME}", "a > f"]
)
def test_stdio_args_with_shell_syntax_are_rejected(args: str) -> None:
    assert stdio_error("npx", args) == "args must not contain shell metacharacters"


@pytest.mark.parametrize("url", ["http://127.0.0.1:9000/sse", "https://mcp.example.com"])
def test_an_http_or_https_url_passes(url: str) -> None:
    assert remote_url_error(url, "sse") is None


@pytest.mark.parametrize("url", ["", "ftp://host", "localhost:8080"])
def test_a_missing_or_non_http_url_is_rejected(url: str) -> None:
    assert remote_url_error(url, "http") == (
        "url is required and must be an http/https URL for http transport"
    )


def test_plain_values_under_ordinary_keys_pass(secret_store: dict[str, str]) -> None:
    assert secret_values_error([("PATH", "/usr/bin"), ("x-trace", "1")]) is None


def test_a_raw_value_under_a_secret_looking_key_is_rejected(secret_store: dict[str, str]) -> None:
    assert secret_values_error([("API_KEY", "sk-live")]) == (
        "key 'API_KEY' looks like a secret; store the value via POST /runtime/secrets "
        "and reference it as secret:<name>"
    )


def test_a_reference_to_a_stored_credential_passes(secret_store: dict[str, str]) -> None:
    secret_store["cred:github"] = "token"
    assert secret_values_error([("Authorization", "secret:github")]) is None


def test_a_reference_to_a_missing_credential_is_rejected(secret_store: dict[str, str]) -> None:
    assert secret_values_error([("Authorization", "secret:github")]) == (
        "secret reference 'secret:github' has no matching credential. "
        "Store it via POST /runtime/secrets name='github'."
    )


def test_an_unreadable_secret_store_lets_a_reference_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("keyring locked")

    monkeypatch.setattr("hachi.core.security._secret_store.create_default_secret_store", broken)
    assert secret_values_error([("Authorization", "secret:github")]) is None
