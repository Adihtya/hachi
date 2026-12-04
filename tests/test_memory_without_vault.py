"""Memory works on the keyword-only backend, which has no ChromaDB vault (BB-138).

Installs without the ``memory`` extra use the ``fts5_only`` backend (ADR-0009).
These tests use that backend directly, so they run whether or not chromadb is
installed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hachi.core.llm import LLMResponse, TokenUsage, ToolCall
from hachi.core.loop import ToolRegistry
from hachi.core.memory import MemoryManager
from hachi.core.memory_index import MemoryIndex
from hachi.core.memory_provider import FTS5MemoryProvider
from hachi.core.memory_writer import MemoryWriter
from hachi.core.paths import HachiPaths
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.jobs import InMemoryJobQueue
from hachi.tools.keyword_memory_tools import use_keyword_memory
from hachi.tools.memory_tools import register_memory_tools

_FACT = "The user prefers Neovim as their code editor."
_QUESTION = "What editor does the user prefer?"


class _NodeExtractingLLM:
    """Answers the typed extraction call with one memory node."""

    def generate(
        self, messages: Any, system_prompt: Any = None, tools: Any = None, **_: Any
    ) -> LLMResponse:
        node = {"name": "editor", "role": "preference", "dense": _FACT, "keywords": ["neovim"]}
        call = ToolCall(id="call-1", name="extract_memory_nodes", input={"nodes": [node]})
        return LLMResponse(content="", tool_calls=[call], usage=TokenUsage())


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HachiPaths:
    """Point Hachi at folders of its own, so no other test's memories are visible."""
    import hachi.core.paths
    import hachi.gateway.orchestrator

    isolated = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (hachi.core.paths, hachi.gateway.orchestrator):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: isolated)
    return isolated


def _keyword_provider(memory_dir: Path, db_path: Path) -> FTS5MemoryProvider:
    index = MemoryIndex(memory_dir=memory_dir, db_path=db_path)
    provider = FTS5MemoryProvider()
    provider.initialize(str(memory_dir.parent))
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    return provider


def _booted_keyword_session(monkeypatch: pytest.MonkeyPatch) -> Any:
    import hachi.gateway.orchestrator as orchestrator

    real_load_config = orchestrator.load_config

    def load_config() -> dict[str, Any]:
        config = dict(real_load_config())
        config["memory"] = {"backend": "fts5_only"}
        return config

    monkeypatch.setattr(orchestrator, "load_config", load_config)
    return orchestrator.boot_agent()


def test_keyword_backend_session_recalls_a_saved_fact(
    paths: HachiPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-138: recall read only the ChromaDB vault, so the keyword backend recalled nothing."""
    MemoryWriter(memory_dir=paths.memory_dir).write_fact(_FACT)
    session = _booted_keyword_session(monkeypatch)
    try:
        assert session.vault is None
        recalled = [snapshot.content for snapshot in session.query_memory_recall(_QUESTION)]
        assert any("Neovim" in content for content in recalled)
        prefetched = session._run_prefetch_job(_QUESTION, "turn-1")
        assert any("Neovim" in row["content"] for row in prefetched)
    finally:
        session.shutdown()


def test_memory_tools_save_and_search_without_a_vault(tmp_path: Path) -> None:
    provider = _keyword_provider(tmp_path / "memory", tmp_path / "index.db")
    registry = ToolRegistry()
    register_memory_tools(registry, None)
    use_keyword_memory(registry, provider)

    saved = registry.execute(
        ToolCall(id="1", name="core_save_memory", input={"facts": [{"content": _FACT}]})
    )
    assert "not available" not in str(saved)
    found = registry.execute(
        ToolCall(id="2", name="core_search_memory", input={"query": _QUESTION})
    )
    assert "Neovim" in str(found)


def test_turn_sync_without_a_vault_queues_typed_extraction() -> None:
    queue = InMemoryJobQueue()
    memory = MemoryManager(job_queue=queue)
    memory.set_memory_writer(object())
    memory.sync_turn(
        user_content="I switched to Neovim last week and I like it a lot.",
        assistant_content="Noted, you use Neovim as your editor now.",
    )
    pending = queue.get_pending(limit=10)
    assert [job.handler_name for job in pending] == ["extract_fact"]
    assert json.loads(json.dumps(pending[0].payload))["typed"] is True


def test_typed_extraction_without_a_vault_writes_memory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key")
    memory_dir = tmp_path / "memory"
    result = handle_extract_fact(
        session_id="session-1",
        text="I switched to Neovim last week and I like it a lot.",
        typed=True,
        _vault_factory=lambda: None,
        _llm_client_factory=_NodeExtractingLLM,
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=memory_dir),
    )
    assert result == "extracted_typed:1"
    written = "".join(p.read_text(encoding="utf-8") for p in memory_dir.rglob("*.og"))
    assert "Neovim" in written


def test_extracted_fact_is_searchable_without_a_restart(
    paths: HachiPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's MemoryWriter refreshes the shared keyword index, so recall sees the fact."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key")
    index = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
    index.refresh()
    result = handle_extract_fact(
        session_id="session-1",
        text="I switched to Neovim last week and I like it a lot.",
        typed=True,
        _vault_factory=lambda: None,
        _llm_client_factory=_NodeExtractingLLM,
    )
    assert result == "extracted_typed:1"
    assert any("Neovim" in row["content"] for row in index.search(_QUESTION))
