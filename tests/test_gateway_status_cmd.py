"""Tests for `hachi gateway-status`.

Fully offline: httpx calls are mocked so no real HTTP connection is made.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
from typer.testing import CliRunner

from hachi.cli.main import app

runner = CliRunner()


class _FakeResponse:
    def __init__(self, status: int = 200, body: str = '{"status": "ok"}') -> None:
        self.status_code = status
        self.text = body


class _FakeClient:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self._error = kwargs.pop("_error", None)
        self._response = kwargs.pop("_response", _FakeResponse())

    def __enter__(self) -> _FakeClient:
        if self._error is not None:
            raise self._error
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
        return self._response


def _patch_ok(status: int = 200):
    resp = _FakeResponse(status=status)
    return patch("httpx.Client", lambda *a, **k: _FakeClient(_response=resp))


def _patch_connect_error():
    err = httpx.ConnectError("Connection refused")
    return patch("httpx.Client", lambda *a, **k: _FakeClient(_error=err))


class TestGatewayStatusReachable:
    def test_reachable_exits_0(self) -> None:
        with _patch_ok():
            result = runner.invoke(app, ["gateway-status"])
        assert result.exit_code == 0

    def test_reachable_shows_host_port(self) -> None:
        with _patch_ok():
            result = runner.invoke(app, ["gateway-status"])
        assert "127.0.0.1" in result.output
        assert "8787" in result.output

    def test_json_output_reachable(self) -> None:
        with _patch_ok():
            result = runner.invoke(app, ["gateway-status", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["status"] == "reachable"
        assert data["host"] == "127.0.0.1"
        assert data["port"] == 8787

    def test_json_includes_http_status(self) -> None:
        with _patch_ok(status=200):
            result = runner.invoke(app, ["gateway-status", "--json"])
        data = json.loads(result.output)
        assert data["http_status"] == 200

    def test_custom_host_port(self) -> None:
        with _patch_ok():
            result = runner.invoke(
                app, ["gateway-status", "--host", "0.0.0.0", "--port", "9999", "--json"]
            )
        data = json.loads(result.output)
        assert data["host"] == "0.0.0.0"
        assert data["port"] == 9999


class TestGatewayStatusUnreachable:
    def test_unreachable_exits_1(self) -> None:
        with _patch_connect_error():
            result = runner.invoke(app, ["gateway-status"])
        assert result.exit_code == 1

    def test_unreachable_json_has_status_unreachable(self) -> None:
        with _patch_connect_error():
            result = runner.invoke(app, ["gateway-status", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        assert data["status"] == "unreachable"
        assert "error" in data

    def test_unreachable_human_output_shows_start_hint(self) -> None:
        with _patch_connect_error():
            result = runner.invoke(app, ["gateway-status"])
        assert "hachi gateway" in result.output
