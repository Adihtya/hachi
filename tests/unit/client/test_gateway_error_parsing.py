"""Unit tests for GatewayClient HTTP error message extraction."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from hachi.client.gateway import GatewayClient, GatewayError


def _patch_transport(monkeypatch: pytest.MonkeyPatch, status_code: int, payload: object) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status_code=status_code, json=payload, request=request)
    )
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)


@pytest.mark.parametrize(
    ("method_call", "payload", "expected_text"),
    [
        (
            lambda gc: gc.get_config(),
            {"code": "not_found", "message": "Run 'r1' not found", "details": None},
            "Run 'r1' not found",
        ),
        (
            lambda gc: gc.add_memory_fact("core_memory", "x"),
            {"code": "validation_error", "message": "content cannot be empty", "details": None},
            "content cannot be empty",
        ),
        (
            lambda gc: gc.set_schedule_enabled("s1", True),
            {"detail": "Legacy detail fallback"},
            "Legacy detail fallback",
        ),
        (
            lambda gc: gc.delete_memory_fact("f1"),
            {"code": "not_found", "message": "Fact 'f1' not found", "details": None},
            "Fact 'f1' not found",
        ),
        (
            lambda gc: gc.delete_schedule("s1"),
            {"code": "not_found", "message": "Schedule 's1' not found", "details": None},
            "Schedule 's1' not found",
        ),
    ],
)
def test_gateway_client_surfaces_error_response_message(
    monkeypatch: pytest.MonkeyPatch,
    method_call: Callable[[GatewayClient], Any],
    payload: object,
    expected_text: str,
) -> None:
    """BB-176: GatewayError keeps the gateway's message (and falls back to detail)."""
    _patch_transport(monkeypatch, 404, payload)
    gc = GatewayClient("http://127.0.0.1:8787")
    with pytest.raises(GatewayError) as exc_info:
        method_call(gc)
    assert exc_info.value.status_code == 404
    assert expected_text in exc_info.value.message
