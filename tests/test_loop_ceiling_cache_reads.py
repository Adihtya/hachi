"""BB-116: cache reads must not count toward the session token safety ceiling."""

from __future__ import annotations

from hachi.core.llm import CostTracker
from hachi.core.llm._client import BaseLLMClient, LLMResponse, TokenUsage
from hachi.core.loop import ExecutionLoop, ToolRegistry
from hachi.core.sub_agent import SubAgentMemory


class _Client(BaseLLMClient):
    model = "claude-haiku-4-5"
    max_tokens = 4096

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        return LLMResponse(content="ok", stop_reason="end_turn")


def _loop_after_cached_calls(n: int) -> ExecutionLoop:
    tracker = CostTracker()
    for _ in range(n):
        tracker.record(
            "claude-haiku-4-5",
            TokenUsage(input_tokens=800, output_tokens=400, cache_read_tokens=40_000),
            feature="chat",
        )
    return ExecutionLoop(
        _Client(),
        ToolRegistry(),
        SubAgentMemory(),
        cost_tracker=tracker,
        max_wall_seconds=0.0,
    )


def test_cache_reads_do_not_trip_the_safety_ceiling() -> None:
    # 60 calls x 40,800 total tokens each = 2.4M raw, but only 72K are fresh.
    loop = _loop_after_cached_calls(60)
    loop._turn_client = _Client()
    assert loop._safety_ceiling_exceeded() is None
    loop.shutdown()


def test_run_proceeds_after_many_cached_calls() -> None:
    loop = _loop_after_cached_calls(60)
    loop.add_user_message("hello")
    assert loop.run() == "ok"
    loop.shutdown()


def test_real_runaway_without_cache_still_trips_the_ceiling() -> None:
    tracker = CostTracker()
    tracker.record("claude-haiku-4-5", TokenUsage(input_tokens=2_000_000), feature="chat")
    loop = ExecutionLoop(
        _Client(), ToolRegistry(), SubAgentMemory(), cost_tracker=tracker, max_wall_seconds=0.0
    )
    loop._turn_client = _Client()
    assert loop._safety_ceiling_exceeded() is not None
    loop.shutdown()
