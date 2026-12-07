"""Tests for the session event stream."""

from __future__ import annotations

import asyncio
from typing import Any, cast

from fastapi import Request

from hachi.gateway.control_plane import GatewayControlPlane, GatewayProtocolError
from hachi.gateway.session_stream import StreamWindow, session_event_stream


class _Plane:
    """Replays a script of event batches; an exception in the script is raised instead."""

    def __init__(self, script: list[Any]) -> None:
        self._script = script
        self.calls: list[Any] = []

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        self.calls.append(("read", after))
        step = self._script.pop(0) if self._script else []
        if isinstance(step, Exception):
            raise step
        return {"events": step}

    def interrupt(self, session_id: str) -> dict[str, Any]:
        self.calls.append(("interrupt", session_id))
        return {}


class _Request:
    def __init__(self, disconnected: bool) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def _stream(
    plane: _Plane, *, disconnected: bool = False, after: int = 0, idle: int = 1
) -> list[str]:
    window = StreamWindow(after=after, poll_interval=0.0, max_idle_cycles=idle)

    async def collect() -> list[str]:
        stream = session_event_stream(
            cast(GatewayControlPlane, plane),
            cast(Request, _Request(disconnected)),
            "sess-1",
            window,
        )
        return [chunk async for chunk in stream]

    return asyncio.run(collect())


def _event(sequence: int) -> dict[str, Any]:
    return {"sequence": sequence, "event_type": "text.stream.delta", "payload": {}}


def test_events_are_sent_with_their_ids_and_the_cursor_follows_them() -> None:
    plane = _Plane([[_event(3), _event(4)], [_event(6)]])

    chunks = _stream(plane, after=2)

    assert chunks[0] == ": connected\n\n"
    assert [c.split("\n")[0] for c in chunks[1:4]] == ["id: 3", "id: 4", "id: 6"]
    assert [call for call in plane.calls if call[0] == "read"][:3] == [
        ("read", 2),
        ("read", 4),
        ("read", 6),
    ]


def test_an_idle_session_gets_keepalives_until_the_idle_limit() -> None:
    chunks = _stream(_Plane([]), idle=3)

    assert chunks == [": connected\n\n", ": keepalive\n\n", ": keepalive\n\n"]


def test_a_session_closed_mid_stream_ends_with_a_closed_event() -> None:
    chunks = _stream(_Plane([[_event(1)], GatewayProtocolError("closed")]))

    assert chunks[-1] == "event: closed\ndata: {}\n\n"


def test_a_disconnected_client_interrupts_the_turn_without_reading() -> None:
    plane = _Plane([[_event(1)]])

    chunks = _stream(plane, disconnected=True)

    assert chunks == [": connected\n\n"]
    assert plane.calls == [("interrupt", "sess-1")]
