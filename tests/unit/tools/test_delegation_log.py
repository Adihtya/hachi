"""A delegated task is logged through the session's memory provider, on any backend."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from hachi.core.agent import ToolRegistry
from hachi.core.llm import LLMResponse, ToolCall
from hachi.core.memory import FTS5MemoryProvider, MemoryIndex, MemoryRecords, MemoryWriter
from hachi.tools.delegation_tools import register_delegation_tools


class _FinishingModel:
    """Stands in for the model: the sub-agent finishes on its first reply."""

    model = "fake-model"

    def generate(self, messages: Any, system_prompt: Any = None, tools: Any = None) -> LLMResponse:
        return LLMResponse(content="Sub-agent finished the task.")

    def generate_stream(self, **kwargs: Any) -> Iterator[str]:
        response = self.generate(**kwargs)
        yield from ()
        return response


def test_a_delegated_task_is_logged_in_the_memory_records(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    provider.attach_records(MemoryRecords(tmp_path / "records.db"))
    registry = ToolRegistry()
    register_delegation_tools(registry, memory=provider, sub_agent_llm=_FinishingModel())

    result = registry.execute(
        ToolCall(
            id="1",
            name="delegate_task",
            input={"role": "analyst", "task": "Run a quick analysis."},
        )
    )

    assert "Status: success" in str(result)
    [logged] = provider.search_delegations("recent delegation", 10)
    assert (logged.role, logged.status) == ("analyst", "success")
    assert logged.text.startswith("[analyst] [success] Run a quick analysis.")
