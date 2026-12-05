"""Tests for the memory write-quality gate.

Trivial strings and short turns never reach fact extraction.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.llm import LLMResponse, ToolCall


class TestWriteQualityGate:
    """_is_substantive_fact and the turn gate keep trivial text out of memory."""

    def test_is_substantive_fact_rejects_short_strings(self) -> None:
        from hachi.core.memory._session import _is_substantive_fact

        assert not _is_substantive_fact("")
        assert not _is_substantive_fact("ok")
        assert not _is_substantive_fact("yes")
        assert not _is_substantive_fact("   ok   ")

    def test_is_substantive_fact_rejects_trivial_patterns(self) -> None:
        from hachi.core.memory._session import _is_substantive_fact

        for trivial in ("ok", "okay", "sure", "got it", "thanks", "done"):
            assert not _is_substantive_fact(trivial), f"Expected {trivial!r} to be rejected"

    def test_is_substantive_fact_accepts_real_facts(self) -> None:
        from hachi.core.memory._session import _is_substantive_fact

        assert _is_substantive_fact("User prefers TypeScript over JavaScript")
        assert _is_substantive_fact("Project root is /home/user/myapp")
        assert _is_substantive_fact("API base URL is https://api.example.com")

    def test_trivial_turn_produces_no_writes(self, tmp_path) -> None:
        """A very short exchange (< 30 chars) enqueues no fact extraction."""
        from hachi.core.memory import MemoryManager, MemoryWriter
        from hachi.jobs.queue import InMemoryJobQueue

        queue = InMemoryJobQueue()
        manager = MemoryManager(job_queue=queue)
        manager.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))

        manager.sync_turn("ok", "ok")

        assert queue.get_pending(limit=10) == []

    def test_substantive_turn_allows_writes(self, tmp_path) -> None:
        """A substantive turn passes the trivial-content gate and enqueues extraction."""
        from hachi.core.memory import MemoryManager, MemoryWriter
        from hachi.jobs.queue import InMemoryJobQueue

        queue = InMemoryJobQueue()
        manager = MemoryManager(job_queue=queue)
        manager.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))

        manager.sync_turn(
            "User mentioned they are building a FastAPI application with PostgreSQL.",
            "Understood. I will keep that in mind for all future suggestions.",
        )

        assert [job.handler_name for job in queue.get_pending(limit=10)] == ["extract_fact"]


def test_extraction_keeps_trivial_nodes_out_of_the_memory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-159: typed extraction wrote whatever the model returned, "ok" included."""
    from hachi.core.memory import MemoryWriter, extract_facts

    class _Model:
        model = "fake-model"

        def generate(self, **_kwargs: object) -> LLMResponse:
            nodes = [
                {"name": "ack", "role": "fact", "dense": "ok"},
                {"name": "editor", "role": "preference", "dense": "The user prefers Neovim."},
            ]
            call = ToolCall(id="1", name="extract_memory_nodes", input={"nodes": nodes})
            return LLMResponse(tool_calls=[call])

    # extract_facts checks for a key before calling the model, which is stood in for here.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    memory_dir = tmp_path / "memory"

    result = extract_facts(
        "User: I use Neovim now. Assistant: ok, noted.",
        llm_client=_Model(),
        memory_writer=MemoryWriter(memory_dir=memory_dir),
    )

    written = "".join(p.read_text(encoding="utf-8") for p in memory_dir.rglob("*.og"))
    assert result == "extracted_typed:1"
    assert "The user prefers Neovim." in written
    assert "ack" not in written
