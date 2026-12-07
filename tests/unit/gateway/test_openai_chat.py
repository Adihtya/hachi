"""Tests for the OpenAI-compatible chat completion service."""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_chat import (
    ChatTurn,
    completion_body,
    stream_chat_turn,
    unrecognized_model_error,
)

TURN = ChatTurn(
    chat_id="chatcmpl-1", created=1700000000, model="hachi", prompt="hi", caller_hash=None
)


class _Plane:
    """Stands in for the agent: lists models, holds one session, and replays turn events."""

    def __init__(self, models: Any = None, events: list[dict[str, Any]] | None = None) -> None:
        self._models = models
        self._events = events or []
        self.calls: list[str] = []

    def list_all_models(self) -> Any:
        if isinstance(self._models, Exception):
            raise self._models
        return self._models

    def get_or_create_session(self, key: str, owner_token_hash: str | None = None) -> str:
        return "sess-1"

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        pool = [] if limit == 10000 else self._events
        return {"events": [e for e in pool if e["sequence"] > after]}

    def send_message(self, session_id: str, prompt: str) -> dict[str, Any]:
        self.calls.append(f"send:{prompt}")
        return {}

    def interrupt(self, session_id: str) -> dict[str, Any]:
        self.calls.append("interrupt")
        return {}


class _Request:
    def __init__(self, disconnected: bool) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def _plane(plane: _Plane) -> GatewayControlPlane:
    return cast(GatewayControlPlane, plane)


def _check(models: Any, requested: str) -> str | None:
    return asyncio.run(unrecognized_model_error(_plane(_Plane(models)), requested))


def test_a_listed_model_passes() -> None:
    assert _check({"anthropic": ["claude-x"]}, "claude-x") is None


def test_an_unlisted_model_is_reported() -> None:
    assert (
        _check({"anthropic": ["claude-x"]}, "gpt-x") == "model 'gpt-x' is not recognized or allowed"
    )


def test_the_check_fails_open_without_an_allowlist() -> None:
    assert _check({}, "anything") is None
    assert _check(RuntimeError("no handler"), "anything") is None


def test_a_completion_has_the_openai_shape() -> None:
    body = completion_body(TURN, "hello")

    assert body["object"] == "chat.completion"
    assert body["choices"] == [
        {"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}
    ]


def _stream(plane: _Plane, disconnected: bool) -> list[dict[str, Any] | str]:
    async def collect() -> list[str]:
        return [
            chunk
            async for chunk in stream_chat_turn(
                _plane(plane), cast(Any, _Request(disconnected)), TURN
            )
        ]

    chunks = asyncio.run(collect())
    return [
        json.loads(c.removeprefix("data: ")) if c != "data: [DONE]\n\n" else "[DONE]"
        for c in chunks
    ]


def test_a_stream_sends_the_role_then_each_delta_then_the_end() -> None:
    plane = _Plane(
        events=[
            {"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "Hel"}},
            {"sequence": 2, "event_type": "tool.call", "payload": {}},
            {"sequence": 3, "event_type": "text.stream.delta", "payload": {"text": ""}},
            {"sequence": 4, "event_type": "text.stream.delta", "payload": {"text": "lo"}},
        ]
    )

    chunks = _stream(plane, disconnected=False)

    deltas = [c["choices"][0]["delta"] for c in chunks if isinstance(c, dict)]
    assert deltas == [{"role": "assistant"}, {"content": "Hel"}, {"content": "lo"}, {}]
    assert chunks[-1] == "[DONE]"
    assert plane.calls == ["send:hi"]


def test_a_disconnected_client_interrupts_the_turn_and_ends_the_stream() -> None:
    plane = _Plane(
        events=[{"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "x"}}]
    )

    chunks = _stream(plane, disconnected=True)

    assert [c["choices"][0]["delta"] for c in chunks if isinstance(c, dict)] == [
        {"role": "assistant"}
    ]
    assert "interrupt" in plane.calls
