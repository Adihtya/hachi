"""Tests that memory failures are reported loudly.

Verifies that memory write failures are never silently swallowed:
- A failing extraction job is dead-lettered and reaches the read model's failed jobs
- Enqueue failures log loudly (no thread fallback)
- No daemon thread is spawned when no queue is configured (warning emitted instead)
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

from hachi.core.memory import MemoryManager, MemoryWriter
from hachi.core.runtime_events import RuntimeEvent
from hachi.core.runtime_read_models import RuntimeReadModelStore
from hachi.jobs.queue import InMemoryJobQueue, JobRegistry, JobStatus, JobWorker

# Long enough to pass the len < 30 guard in sync_turn
_USER = "The user prefers Python over Ruby and uses dark mode consistently"
_ASSISTANT = "Understood, I will remember your preferences for future sessions"


def _make_manager_with_queue(tmp_path: Path) -> tuple[MemoryManager, InMemoryJobQueue]:
    queue = InMemoryJobQueue()
    mgr = MemoryManager(max_active_messages=50, job_queue=queue)
    mgr.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))
    return mgr, queue


def _broken_registry() -> JobRegistry:
    def broken_extraction(**_kwargs: object) -> str:
        raise RuntimeError("memory files unavailable: disk full")

    registry = JobRegistry()
    registry.register("extract_fact", broken_extraction)
    return registry


def test_broken_extraction_ends_dead_lettered(tmp_path: Path) -> None:
    """A failing extraction job ends in the dead-letter state, never silently dropped."""
    mgr, queue = _make_manager_with_queue(tmp_path)
    mgr.sync_turn(_USER, _ASSISTANT)

    pending = queue.get_pending(limit=1)
    assert pending, "sync_turn should have enqueued a fact_extraction job"

    # Force single-attempt failure
    pending[0].max_retries = 1

    worker = JobWorker(queue, registry=_broken_registry(), on_job_event=lambda name, payload: None)
    worker.execute_one()  # attempt 1 fails; max_retries=1, so the job is dead-lettered
    worker.execute_one()  # noop (nothing pending)

    job = queue.get_job(pending[0].job_id)
    assert job is not None
    assert (job.name, job.status) == ("fact_extraction", JobStatus.DEAD_LETTER)


def test_broken_extraction_routes_to_read_model(tmp_path: Path) -> None:
    """job.failed events from a failing extraction flow into failed_jobs()."""
    mgr, queue = _make_manager_with_queue(tmp_path)
    mgr.sync_turn(_USER, _ASSISTANT)

    pending = queue.get_pending(limit=1)
    assert pending
    pending[0].max_retries = 1

    read_models = RuntimeReadModelStore()

    def on_event(name: str, payload: dict) -> None:
        read_models.append_event(
            RuntimeEvent(name=name, payload=payload, timestamp="2026-01-01T00:00:00+00:00")
        )

    worker = JobWorker(queue, registry=_broken_registry(), on_job_event=on_event)
    worker.execute_one()
    worker.execute_one()

    failures = read_models.failed_jobs(limit=10)
    assert failures, "RuntimeReadModelStore must capture the job failure"
    assert any("extraction" in f.label or "fact" in f.label for f in failures)


def test_no_thread_spawned_when_no_queue(caplog, tmp_path: Path) -> None:
    """When no job queue is configured, sync_turn logs a warning and spawns no thread."""
    mgr = MemoryManager(max_active_messages=50)  # no job_queue
    mgr.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))

    before = threading.active_count()

    with caplog.at_level(logging.WARNING, logger="hachi.core.memory._session"):
        mgr.sync_turn(_USER, _ASSISTANT)

    time.sleep(0.05)  # let any accidental thread start
    after = threading.active_count()

    assert after <= before, "No daemon thread must be spawned when no queue is configured"
    warn_messages = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("job queue" in m.lower() or "queue" in m.lower() for m in warn_messages), (
        f"Expected a warning about missing job queue, got: {warn_messages}"
    )


def test_enqueue_failure_logs_error_not_thread(caplog, tmp_path: Path) -> None:
    """If enqueueing fails, an error is logged and there is no silent thread fallback."""
    queue = MagicMock()
    queue.enqueue.side_effect = RuntimeError("queue is full")

    mgr = MemoryManager(max_active_messages=50, job_queue=queue)
    mgr.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))

    before = threading.active_count()

    with caplog.at_level(logging.ERROR, logger="hachi.core.memory._session"):
        mgr.sync_turn(_USER, _ASSISTANT)

    time.sleep(0.05)
    after = threading.active_count()

    assert after <= before, "No daemon thread must be spawned on enqueue failure"
    error_messages = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("enqueue" in m.lower() or "fact extraction" in m.lower() for m in error_messages), (
        f"Expected an error log for enqueue failure, got: {error_messages}"
    )
