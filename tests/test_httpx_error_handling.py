"""How the httpx callers report HTTP errors: never with a secret from the URL.

httpx puts the request URL in ``HTTPStatusError``'s message, and Telegram's URL
holds the bot token, so these tests check the messages each caller shows or logs.
They also cover the response cap in ``probe_provider`` and the status the
``gateway-status`` command reports for an error response, and how a REST
integration answers a redirect.
"""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from hachi.channels.telegram import TelegramAdapter, TelegramError
from hachi.channels.telegram_commands import TelegramCommandRegistry
from hachi.cli.commands.schedule import _deliver_schedule_result
from hachi.cli.main import app
from hachi.gateway.provider_admin import probe_provider
from hachi.integrations.runtime import IntegrationRuntime
from hachi.og_engine.parser import OGNode

_TOKEN = "123456:SECRET-TOKEN-abc"
_REAL_CLIENT = httpx.Client


def _route(
    monkeypatch: pytest.MonkeyPatch, target: str, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    """Make *target*'s ``httpx.Client`` answer every request with *handler*."""

    def client(*args: Any, **kwargs: Any) -> httpx.Client:
        return _REAL_CLIENT(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(target, client)


def test_a_telegram_api_error_never_shows_the_bot_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _route(monkeypatch, "hachi.channels.telegram.httpx.Client", lambda _r: httpx.Response(401))

    with pytest.raises(TelegramError) as raised:
        TelegramAdapter(_TOKEN).poll_once()

    shown = "".join(traceback.format_exception(raised.value))
    assert "401" in str(raised.value)
    assert _TOKEN not in shown


def test_a_failed_command_sync_never_logs_the_bot_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _route(
        monkeypatch,
        "hachi.channels.telegram_commands.httpx.Client",
        lambda _r: httpx.Response(401),
    )
    registry = TelegramCommandRegistry(token=_TOKEN, skills_dir=tmp_path)

    with caplog.at_level(logging.WARNING, logger="hachi.channels.telegram_commands"):
        assert registry.ensure_command("check_mail")["created"] is True

    assert "Could not sync commands to Telegram" in caplog.text
    assert "401" in caplog.text
    assert _TOKEN not in caplog.text


class _Schedule:
    deliver_to = "webhook"
    name = "nightly"

    def __init__(self, url: str) -> None:
        self.webhook_url = url


def test_a_rejected_webhook_is_reported_without_its_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_path = "services/T000/SECRET-WEBHOOK-PATH"
    _route(monkeypatch, "httpx.Client", lambda _r: httpx.Response(500))

    _deliver_schedule_result(_Schedule(f"https://93.184.216.34/{secret_path}"), "done")

    out = capsys.readouterr().out
    assert "Webhook delivery failed" in out
    assert "HTTP Error 500" in out
    assert secret_path not in out


def test_the_provider_probe_reads_at_most_4_mb(monkeypatch: pytest.MonkeyPatch) -> None:
    chunk = b"x" * 65_536
    sent: list[int] = []

    def body() -> Iterator[bytes]:
        for _ in range(160):  # about 10 MB in all
            sent.append(len(chunk))
            yield chunk

    seen: list[int] = []
    monkeypatch.setattr(
        "hachi.gateway.provider_admin._parse_models",
        lambda _kind, raw: seen.append(len(raw)) or [],
    )
    _route(
        monkeypatch,
        "hachi.gateway.provider_admin.httpx.Client",
        lambda _r: httpx.Response(200, content=body()),
    )

    probe_provider({"kind": "ollama", "base_url": "http://127.0.0.1:11434"})

    assert seen == [4_000_000]
    assert sum(sent) < 4_000_000 + 2 * len(chunk)


def test_gateway_status_reports_an_error_response_as_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _route(monkeypatch, "httpx.Client", lambda _r: httpx.Response(503))

    result = CliRunner().invoke(app, ["gateway-status", "--json"])

    data = json.loads(result.output)
    assert data["status"] == "unreachable"
    assert data["error"] == "Service Unavailable"


def test_a_rest_integration_reports_a_redirect_instead_of_following_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Following it would send the integration's headers, which can hold an API key,
    # to whatever host the redirect names.
    _route(
        monkeypatch,
        "hachi.integrations.runtime.httpx.Client",
        lambda _r: httpx.Response(301, headers={"location": "https://elsewhere.example/x"}),
    )
    runtime = IntegrationRuntime()
    node = OGNode(
        name="demo", role="integration", config={"type": "http", "base_url": "https://api.example"}
    )
    assert runtime._setup_http(node) is True

    assert runtime._handlers["demo"]("GET", "v1/ping").startswith("HTTP Error 301:")
