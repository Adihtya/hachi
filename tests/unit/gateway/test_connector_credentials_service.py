"""Tests for checking and testing a connector's API-key credentials."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.responses import JSONResponse

from hachi.gateway.connector_credentials import (
    checked_apikey_fields,
    lookup_connector,
    probe_connector_credentials,
)


def _body(response: JSONResponse) -> dict[str, Any]:
    return json.loads(response.body)


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A keyring-free vault holding whatever the test puts in it."""
    tokens: dict[str, str] = {}
    fake = MagicMock()
    fake.get_token.side_effect = tokens.get
    monkeypatch.setattr(
        "hachi.core.security._credential_vault.CredentialVault", lambda *_a, **_k: fake
    )
    for name in ("TAVILY_API_KEY", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return tokens


def test_a_known_connector_is_returned() -> None:
    connector = lookup_connector("tavily")

    assert not isinstance(connector, JSONResponse)
    assert connector.id == "tavily"


def test_a_malformed_connector_id_is_a_400() -> None:
    response = lookup_connector("a.b")

    assert isinstance(response, JSONResponse)
    assert response.status_code == 400
    assert _body(response)["code"] == "invalid_connector_id"


def test_an_unknown_connector_is_a_404() -> None:
    response = lookup_connector("nonexistent")

    assert isinstance(response, JSONResponse)
    assert response.status_code == 404
    assert _body(response)["message"] == "Unknown connector: 'nonexistent'"


def _connector(connector_id: str) -> Any:
    connector = lookup_connector(connector_id)
    assert not isinstance(connector, JSONResponse)
    return connector


def test_declared_non_empty_fields_are_returned() -> None:
    fields = {"tavily_api_key": "tvly"}

    assert checked_apikey_fields(_connector("tavily"), "tavily", fields) is fields


@pytest.mark.parametrize(
    ("connector_id", "fields", "code"),
    [
        ("google", {"anything": "x"}, "wrong_auth_type"),
        ("tavily", ["tavily_api_key"], "invalid_payload"),
        ("tavily", {"other_key": "x"}, "unknown_field"),
        ("tavily", {"tavily_api_key": "   "}, "empty_value"),
        ("tavily", {"tavily_api_key": 5}, "empty_value"),
    ],
)
def test_fields_that_do_not_fit_the_connector_are_a_422(
    connector_id: str, fields: Any, code: str
) -> None:
    response = checked_apikey_fields(_connector(connector_id), connector_id, fields)

    assert isinstance(response, JSONResponse)
    assert response.status_code == 422
    assert _body(response)["code"] == code


def test_tavily_without_a_key_reports_it(vault: dict[str, str]) -> None:
    assert probe_connector_credentials("tavily") == {
        "ok": False,
        "message": "No Tavily API key stored.",
    }


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (200, {"ok": True, "message": "Tavily reachable. API key is valid."}),
        (401, {"ok": False, "message": "Tavily rejected the API key."}),
        (500, {"ok": False, "message": "Tavily returned HTTP 500."}),
    ],
)
def test_tavily_with_the_ui_saved_key_reports_the_probe(
    vault: dict[str, str], monkeypatch: pytest.MonkeyPatch, status: int, expected: dict[str, Any]
) -> None:
    vault["apikey.tavily.tavily_api_key"] = "tvly-saved"
    sent: dict[str, Any] = {}

    def post(url: str, **kwargs: Any) -> Any:
        sent.update(kwargs["json"])
        return MagicMock(status_code=status)

    monkeypatch.setattr("httpx.post", post)

    assert probe_connector_credentials("tavily") == expected
    assert sent["api_key"] == "tvly-saved"


def test_telegram_reports_the_bot_name(
    vault: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault["telegram_bot_token"] = "123:abc"
    reply = MagicMock(status_code=200)
    reply.json.return_value = {"ok": True, "result": {"username": "hachibot"}}
    monkeypatch.setattr("httpx.get", lambda *_a, **_k: reply)

    assert probe_connector_credentials("telegram") == {
        "ok": True,
        "message": "Telegram bot @hachibot reachable.",
    }


def test_a_failing_probe_reports_the_error_type_only(
    vault: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault["telegram_bot_token"] = "123:abc"

    def fail(*_a: Any, **_k: Any) -> Any:
        raise TimeoutError("123:abc timed out")

    monkeypatch.setattr("httpx.get", fail)

    assert probe_connector_credentials("telegram") == {
        "ok": False,
        "message": "Test failed: TimeoutError",
    }
