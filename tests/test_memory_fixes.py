"""Tests for the memory write-quality gate.

Trivial strings and short turns never reach fact extraction.
"""

from __future__ import annotations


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
