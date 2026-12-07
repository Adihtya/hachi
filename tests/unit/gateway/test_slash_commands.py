"""Tests for the gateway's slash command replies."""

from __future__ import annotations

from typing import Any, cast

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.slash_commands import handle_slash_command


class _Plane:
    def __init__(self, hits: Any = None) -> None:
        self._hits = hits
        self.queries: list[str] = []

    def memory_recall(self, query: str, top_k: int) -> Any:
        self.queries.append(query)
        if isinstance(self._hits, Exception):
            raise self._hits
        return self._hits


def _reply(prompt: str, plane: _Plane | None = None) -> str | None:
    result = handle_slash_command(cast(GatewayControlPlane, plane or _Plane()), prompt)
    return None if result is None else result["response"]


def test_a_prompt_without_a_leading_slash_goes_to_the_model() -> None:
    assert _reply("hello /help") is None


def test_the_command_word_ignores_case_and_surrounding_space() -> None:
    assert _reply("  /HELP  ") == _reply("/help")
    assert "/remember <fact>" in (_reply("/help") or "")


def test_an_unknown_command_points_to_help() -> None:
    assert _reply("/nope arg") == "Unknown command `/nope`. Try /help to see available commands."


def test_memory_recall_lists_the_content_of_each_hit() -> None:
    plane = _Plane([{"content": "likes tea"}, {"raw_content": "lives in Pune"}, {"content": ""}])

    reply = _reply("/memory  where  ", plane)

    assert plane.queries == ["where"]
    assert reply == "Memory results for “where”:\n- likes tea\n- lives in Pune"


def test_a_failed_recall_reads_as_no_memory() -> None:
    assert _reply("/memory tea", _Plane(RuntimeError("down"))) == "No memory found for “tea”."


def test_commands_that_need_an_argument_show_their_usage() -> None:
    assert (_reply("/memory") or "").startswith("Usage: `/memory <query>`")
    assert (_reply("/remember   ") or "").startswith("Usage: `/remember <fact>`")
