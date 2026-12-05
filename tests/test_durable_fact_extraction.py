"""Durable fact-extraction tests.

Verifies:
1. handle_extract_fact writes extracted facts to the memory files.
2. sync_turn with a job queue enqueues handler_name="extract_fact" (not func=).
3. The enqueued payload is JSON-serializable.
4. Without a queue, sync_turn extracts nothing.
5. handle_extract_fact returns a status and does not raise when the writer or the
   LLM client can't be resolved, or the model call fails.
6. A worker runs the queued job through the registry.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hachi.core.llm import LLMResponse, ToolCall
from hachi.core.memory import MemoryManager, MemoryWriter
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.jobs import InMemoryJobQueue, JobRegistry, JobWorker

TURN = "User: I'm a senior engineer and we use Python 3.11. Assistant: Noted."


class _ExtractingModel:
    """Stands in for the model: extracts the facts it was given."""

    model = "fake-model"

    def __init__(self, *facts: str) -> None:
        self._facts = facts

    def generate(self, **_kwargs: object) -> LLMResponse:
        nodes = [
            {"name": f"fact-{n}", "role": "fact", "dense": fact}
            for n, fact in enumerate(self._facts)
        ]
        return LLMResponse(
            tool_calls=[ToolCall(id="1", name="extract_memory_nodes", input={"nodes": nodes})]
        )


@pytest.fixture(autouse=True)
def _api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # extract_facts checks for a key before calling the model, which is stood in for here.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


def _written(memory_dir: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in memory_dir.rglob("*.og"))


def _manager(queue: InMemoryJobQueue | None, tmp_path: Path) -> MemoryManager:
    memory = MemoryManager(job_queue=queue)
    memory.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))
    return memory


def test_handle_extract_fact_writes_to_the_memory_files(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"

    result = handle_extract_fact(
        session_id="sess-1",
        text="My name is Alice and I'm working on the Hachi project.",
        _llm_client_factory=lambda: _ExtractingModel("The user's name is Alice."),
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=memory_dir),
    )

    assert result == "extracted_typed:1"
    assert "The user's name is Alice." in _written(memory_dir)


def test_handle_extract_fact_empty_text_skips(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"
    result = handle_extract_fact(
        text="",
        _llm_client_factory=lambda: _ExtractingModel("Unused."),
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=memory_dir),
    )
    assert result == "skipped:empty_text"
    assert not memory_dir.exists()


def test_sync_turn_enqueues_durable_handler_job(tmp_path: Path) -> None:
    """With a job queue, sync_turn must enqueue handler_name='extract_fact'."""
    queue = InMemoryJobQueue()
    _manager(queue, tmp_path).sync_turn(
        user_content="My name is Bob and I prefer Python.",
        assistant_content="Got it, Bob! I'll remember your Python preference.",
    )

    [job] = queue.get_pending(limit=10)
    assert job.handler_name == "extract_fact"
    assert job.func is None, "Durable jobs must NOT have a func= closure"


def test_sync_turn_payload_is_json_serializable(tmp_path: Path) -> None:
    queue = InMemoryJobQueue()
    _manager(queue, tmp_path).sync_turn(
        user_content="I work at OpenGigantic and I use uv for packaging.",
        assistant_content="Noted! uv for packaging at OpenGigantic.",
    )

    [job] = queue.get_pending(limit=10)
    data = json.loads(json.dumps(job.payload))
    assert isinstance(data["text"], str)
    assert "session_id" in data


def test_no_queue_extracts_nothing(tmp_path: Path) -> None:
    """Without a job queue, sync_turn logs a warning and writes nothing."""
    _manager(None, tmp_path).sync_turn(
        user_content="Some user message that is long enough to trigger.",
        assistant_content="Some assistant response that is also long enough.",
    )

    assert _written(tmp_path / "memory") == ""


def test_handle_extract_fact_no_writer_returns_skipped() -> None:
    result = handle_extract_fact(
        session_id="sess-x",
        text="Some meaningful conversation text that is long enough.",
        _llm_client_factory=lambda: _ExtractingModel("Unused."),
        _memory_writer_factory=lambda: None,
    )
    assert result == "skipped:no_writer"


def test_handle_extract_fact_no_llm_client_returns_skipped(tmp_path: Path) -> None:
    result = handle_extract_fact(
        session_id="sess-y",
        text="Some meaningful conversation text that is long enough.",
        _llm_client_factory=lambda: None,
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=tmp_path / "memory"),
    )
    assert result == "skipped:no_llm_client"


def test_handle_extract_fact_writer_factory_raises_returns_skipped() -> None:
    def _broken_writer() -> MemoryWriter:
        raise OSError("disk unavailable")

    result = handle_extract_fact(
        session_id="sess-z",
        text="Some meaningful conversation text that is long enough.",
        _llm_client_factory=lambda: _ExtractingModel("Unused."),
        _memory_writer_factory=_broken_writer,
    )
    assert result == "skipped:no_writer"


def test_handle_extract_fact_llm_exception_returns_a_status_not_raise(tmp_path: Path) -> None:
    class _BrokenLLM:
        model = "fake-model"

        def generate(self, **_kwargs: object) -> LLMResponse:
            raise ConnectionError("Network unreachable")

    result = handle_extract_fact(
        session_id="sess-w",
        text="Some meaningful conversation text that is long enough.",
        _llm_client_factory=_BrokenLLM,
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=tmp_path / "memory"),
    )

    assert result.startswith(("error", "skipped"))
    assert _written(tmp_path / "memory") == ""


def test_worker_dispatches_extract_fact_via_registry(tmp_path: Path) -> None:
    """Full cycle: sync_turn, then the queue, then a worker with a registry."""
    memory_dir = tmp_path / "memory"
    queue = InMemoryJobQueue()
    _manager(queue, tmp_path).sync_turn(user_content=TURN, assistant_content="Noted.")
    model = _ExtractingModel("The user is a senior engineer.", "The project uses Python 3.11.")

    def _handler(**kwargs: object) -> str:
        return handle_extract_fact(
            **kwargs,  # type: ignore[arg-type]
            _llm_client_factory=lambda: model,
            _memory_writer_factory=lambda: MemoryWriter(memory_dir=memory_dir),
        )

    registry = JobRegistry()
    registry.register("extract_fact", _handler)

    assert JobWorker(queue, registry=registry).execute_one()
    written = _written(memory_dir)
    assert "The user is a senior engineer." in written
    assert "The project uses Python 3.11." in written
