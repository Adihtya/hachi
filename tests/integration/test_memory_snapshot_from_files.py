"""Each turn's prompt carries the profile from the memory files, without a vault (#292).

The session runs with the keyword-only provider over real memory files, and a loop
stand-in that records each turn's system prompt in place of the model.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hachi.core.memory import MemoryManager
from hachi.core.memory_index import MemoryIndex
from hachi.core.memory_provider import FTS5MemoryProvider
from hachi.core.memory_writer import MemoryNode, MemoryWriter
from hachi.gateway.orchestrator import AgentSession


class _RecordingLoop:
    """Stands in for the model's loop and records each turn's system prompt."""

    def __init__(self) -> None:
        self.base_system_prompt = "base"
        self.turn_prompts: list[str] = []

    def add_user_message(self, _text: str) -> None:
        return None

    def run(self, turn_context: Any) -> str:
        self.turn_prompts.append(turn_context.system_prompt)
        return "ok"


def test_profile_saved_mid_session_reaches_the_next_turn(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    writer = MemoryWriter(memory_dir=memory_dir, graph_index=index)
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(writer)

    loop = _RecordingLoop()
    session = AgentSession(
        loop=loop,
        skill_engine=SimpleNamespace(),
        memory=MemoryManager(),
        integrations=SimpleNamespace(shutdown=lambda: None),
        mcp_manager=SimpleNamespace(server_count=0, shutdown=lambda: None),
        permission_gate=SimpleNamespace(),
        model_name="test-model",
    )
    session.set_memory_provider(provider)

    session.chat("hello")
    writer.write_nodes(
        [MemoryNode(name="dark-mode", role="preference", dense="The user prefers dark mode.")]
    )
    session.chat("hello again")

    assert "LONG-TERM MEMORY" not in loop.turn_prompts[0]
    assert "## User Profile\n- [preference] The user prefers dark mode." in loop.turn_prompts[1]
