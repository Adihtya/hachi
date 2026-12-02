"""BB-113: Anthropic tool calls truncated by max_tokens must not execute."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hachi.core.llm import AnthropicClient, BaseLLMClient, LLMResponse, Message
from hachi.core.loop import ExecutionLoop, ToolRegistry
from hachi.core.sub_agent import SubAgentMemory


def _tool_use(id_: str, name: str, inp: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=inp)


def _msg(stop_reason: str, *blocks: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason, usage=None)


def test_max_tokens_marks_only_last_tool_use_as_parse_error() -> None:
    msg = _msg(
        "max_tokens",
        _tool_use("a", "first", {"x": 1}),
        _tool_use("b", "run_commands", {"commands": ["git add -A"]}),
    )
    resp = AnthropicClient._parse_message(msg)
    assert resp.tool_calls[0].parse_error is None
    assert resp.tool_calls[1].parse_error is not None
    assert "max_tokens" in resp.tool_calls[1].parse_error


def test_tool_use_stop_reason_has_no_parse_error() -> None:
    resp = AnthropicClient._parse_message(_msg("tool_use", _tool_use("a", "t", {})))
    assert resp.tool_calls[0].parse_error is None


def test_max_tokens_with_trailing_text_has_no_parse_error() -> None:
    msg = _msg(
        "max_tokens",
        _tool_use("a", "t", {}),
        SimpleNamespace(type="text", text="and then"),
    )
    resp = AnthropicClient._parse_message(msg)
    assert resp.tool_calls[0].parse_error is None


class _OneShot(BaseLLMClient):
    model = "fake"
    max_tokens = 4096

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        return self.responses.pop(0) if self.responses else LLMResponse(content="done")


def test_truncated_tool_call_is_never_executed_in_loop() -> None:
    executed: list[dict[str, Any]] = []
    reg = ToolRegistry()
    reg.register(
        {
            "name": "run_commands",
            "description": "d",
            "input_schema": {"type": "object", "properties": {}},
        },
        lambda **kw: executed.append(kw) or "ok",
    )
    msg = _msg(
        "max_tokens",
        _tool_use("x1", "run_commands", {"commands": ["git add -A", "git commit -m wip"]}),
    )
    client = _OneShot([AnthropicClient._parse_message(msg)])
    mem = SubAgentMemory()
    mem.add_message(Message(role="user", content="ship it"))
    loop = ExecutionLoop(client, reg, mem)
    loop.run()
    loop.shutdown()
    assert executed == []
    results = [m for m in mem.history if m.role == "user" and isinstance(m.content, list)]
    block = results[-1].content[0]
    assert block["tool_use_id"] == "x1"
    assert block.get("is_error") is True
