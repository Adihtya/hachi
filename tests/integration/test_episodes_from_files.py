"""A session's episode, saved in the memory files at shutdown, reaches a later session.

Two sessions run with the keyword-only provider over real memory files and a real
session store, and a loop stand-in that records each turn's recalled context in
place of the model.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hachi.core.memory import FTS5MemoryProvider, MemoryIndex, MemoryManager, MemoryWriter
from hachi.core.session_store import SessionStore
from hachi.gateway.orchestrator import AgentSession


class _RecordingLoop:
    """Stands in for the model's loop and records each turn's recalled context."""

    def __init__(self, reply: str) -> None:
        self.base_system_prompt = "base"
        self.reply = reply
        self.recalled: list[str | None] = []

    def add_user_message(self, _text: str) -> None:
        return None

    def run(self, turn_context: Any) -> str:
        self.recalled.append(turn_context.recalled_context)
        return self.reply

    def shutdown(self, **_options: object) -> None:
        return None


def _session(tmp_path: Path, loop: _RecordingLoop) -> AgentSession:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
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
    session.set_session_store(SessionStore(db_path=str(tmp_path / "sessions.db")))
    return session


def test_the_next_session_recalls_what_the_last_one_did(tmp_path: Path) -> None:
    first = _session(tmp_path, _RecordingLoop("I rotated the staging database password."))
    first.chat("Please rotate the staging database password.")
    first.shutdown()

    loop = _RecordingLoop("ok")
    second = _session(tmp_path, loop)
    try:
        second.chat("When was the staging database password last rotated?")
    finally:
        second.shutdown()

    [recalled] = loop.recalled
    assert recalled is not None
    assert "User: Please rotate the staging database password." in recalled
    assert "Agent: I rotated the staging database password." in recalled
