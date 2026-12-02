"""BB-115: a workflow suspend must not misreport tool calls that really ran."""

from __future__ import annotations

import concurrent.futures
import threading
from typing import Any

from hachi.core.llm import BaseLLMClient, LLMResponse, Message, ToolCall
from hachi.core.loop import ExecutionLoop, SuspendWorkflow, ToolRegistry
from hachi.core.sub_agent import SubAgentMemory

NOT_EXECUTED = "[not executed: workflow suspended]"


class _Scripted(BaseLLMClient):
    model = "fake"
    max_tokens = 4096

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        return self.responses.pop(0) if self.responses else LLMResponse(content="done")


def _schema(name: str) -> dict[str, Any]:
    return {"name": name, "description": name, "input_schema": {"type": "object", "properties": {}}}


def _suspend(**_kw: Any) -> str:
    raise SuspendWorkflow("need approval", wait_kind="user")


def _loop(reg: ToolRegistry, names: list[str]) -> tuple[ExecutionLoop, SubAgentMemory]:
    calls = [ToolCall(id=f"t{i}", name=n, input={}) for i, n in enumerate(names)]
    client = _Scripted([LLMResponse(tool_calls=calls, stop_reason="tool_use")])
    mem = SubAgentMemory()
    mem.add_message(Message(role="user", content="go"))
    return ExecutionLoop(client, reg, mem), mem


def _results(mem: SubAgentMemory) -> list[dict[str, Any]]:
    return mem.history[-1].content


class _InlinePool:
    """Executor stub: names in ``run`` execute inline; the rest stay queued."""

    def __init__(self, run: set[str]) -> None:
        self.run = run

    def submit(self, fn, tool_call, *args):  # type: ignore[no-untyped-def]
        fut: concurrent.futures.Future = concurrent.futures.Future()
        if tool_call.name in self.run:
            fut.set_running_or_notify_cancel()
            fut.set_result(fn(tool_call, *args))
        return fut

    def shutdown(self, *a: Any, **k: Any) -> None:
        pass


def test_call_that_really_ran_is_reported_with_its_real_result_after_suspend() -> None:
    started = threading.Event()
    sent: list[str] = []
    reg = ToolRegistry()

    def wait_for_user(**kw: Any) -> str:
        started.wait(5)  # make sure send_email is already running
        raise SuspendWorkflow("need approval", wait_kind="user")

    def send_email(**kw: Any) -> str:
        started.set()
        sent.append("sent")
        return "email sent"

    reg.register(_schema("wait_for_user"), wait_for_user)
    reg.register(_schema("send_email"), send_email)
    loop, mem = _loop(reg, ["wait_for_user", "send_email"])
    out = loop.run()
    loop.shutdown()

    assert out == "[WORKFLOW SUSPENDED] need approval"
    assert loop.last_suspend is not None
    res = _results(mem)
    assert [r["tool_use_id"] for r in res] == ["t0", "t1"]
    assert sent == ["sent"]
    assert res[1]["content"] == "email sent"
    assert res[0]["content"] != NOT_EXECUTED


def test_call_that_never_started_is_reported_not_executed() -> None:
    ran: list[str] = []
    reg = ToolRegistry()
    reg.register(_schema("wait_for_user"), _suspend)
    reg.register(_schema("send_email"), lambda **kw: ran.append("x") or "sent")
    loop, mem = _loop(reg, ["wait_for_user", "send_email"])
    loop._tool_pool = _InlinePool({"wait_for_user"})  # type: ignore[assignment]
    out = loop.run()

    assert out == "[WORKFLOW SUSPENDED] need approval"
    res = _results(mem)
    assert [r["tool_use_id"] for r in res] == ["t0", "t1"]
    assert res[1]["content"] == NOT_EXECUTED
    assert ran == []


def test_second_suspend_keeps_first_and_ran_call_keeps_real_result() -> None:
    reg = ToolRegistry()

    def suspend_b(**kw: Any) -> str:
        raise SuspendWorkflow("second", wait_kind="user")

    reg.register(_schema("a"), _suspend)
    reg.register(_schema("b"), suspend_b)
    reg.register(_schema("c"), lambda **kw: "c-real")
    loop, mem = _loop(reg, ["a", "b", "c"])
    loop._tool_pool = _InlinePool({"a", "b", "c"})  # type: ignore[assignment]
    out = loop.run()

    assert out == "[WORKFLOW SUSPENDED] need approval"
    res = _results(mem)
    assert [r["tool_use_id"] for r in res] == ["t0", "t1", "t2"]
    assert res[2]["content"] == "c-real"


def test_queued_calls_behind_busy_workers_are_never_run() -> None:
    """Real pool: 3 workers held, so calls queued behind the suspender never start."""
    release = threading.Event()
    held_started = [threading.Event() for _ in range(3)]
    ran: list[str] = []
    reg = ToolRegistry()
    reg.register(_schema("wait_for_user"), _suspend)
    reg.register(_schema("late"), lambda **kw: ran.append("late") or "late-real")
    loop, mem = _loop(reg, ["wait_for_user", "late"])

    def hold(i: int) -> None:
        held_started[i].set()
        release.wait(5)

    for i in range(3):
        loop._tool_pool.submit(hold, i)
    for e in held_started:
        assert e.wait(5)
    out = loop.run()
    release.set()
    loop.shutdown()

    assert out == "[WORKFLOW SUSPENDED] need approval"
    res = _results(mem)
    # Invariant: a call is reported "not executed" iff its function never ran.
    assert (res[1]["content"] == NOT_EXECUTED) == (ran == [])
    if ran:
        assert res[1]["content"] == "late-real"
