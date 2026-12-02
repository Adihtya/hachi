"""BB-114: a final answer cut off by the output-token limit must be flagged."""

from __future__ import annotations

import pytest

from hachi.core.llm import BaseLLMClient, LLMResponse, Message
from hachi.core.loop import ExecutionLoop, ToolRegistry
from hachi.core.sub_agent import SubAgentMemory

PARTIAL = "Here are the 5 steps: 1) back up 2) stop the serv"


class _Scripted(BaseLLMClient):
    model = "fake"
    max_tokens = 4096

    def __init__(self, response: LLMResponse) -> None:
        self.response = response

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        return self.response


def _run(stop_reason: str) -> tuple[str, SubAgentMemory]:
    mem = SubAgentMemory()
    mem.add_message(Message(role="user", content="steps?"))
    loop = ExecutionLoop(
        _Scripted(LLMResponse(content=PARTIAL, stop_reason=stop_reason)), ToolRegistry(), mem
    )
    out = loop.run()
    loop.shutdown()
    return out, mem


@pytest.mark.parametrize("reason", ["max_tokens", "length"])
def test_truncated_final_answer_is_flagged(reason: str) -> None:
    out, mem = _run(reason)
    assert out.startswith(PARTIAL)
    assert "[Response truncated" in out
    # The loop's stored assistant message stays the model's real output.
    assert mem.history[-1].content == [{"type": "text", "text": PARTIAL}]


def test_complete_final_answer_is_unchanged() -> None:
    out, _ = _run("end_turn")
    assert out == PARTIAL
