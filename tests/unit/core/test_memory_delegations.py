"""The delegation log, in the memory records and in the ChromaDB vault."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.memory import (
    ChromaMemoryProvider,
    Delegation,
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryRecords,
    MemoryWriter,
)

FIX = Delegation(
    role="coder",
    task="Fix the login bug in auth.py.",
    status="success",
    summary="Patched the token check.",
    duration_seconds=12.5,
    iterations=4,
    tokens=900,
)
SUMMARIZE = Delegation(
    role="analyst", task="Summarize the error logs.", status="error", summary="Timed out."
)


def _provider(tmp_path: Path, *, records: bool = True) -> FTS5MemoryProvider:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    if records:
        provider.attach_records(MemoryRecords(tmp_path / "records.db"))
    return provider


def test_the_records_keep_delegations_newest_first_and_out_of_recall(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    assert provider.log_delegation(FIX)
    provider.log_delegation(SUMMARIZE)

    logged = provider.search_delegations("recent delegation", 10)
    assert [(d.role, d.status) for d in logged] == [("analyst", "error"), ("coder", "success")]
    coder = logged[1]
    assert coder.text == (
        "[coder] [success] Fix the login bug in auth.py.\nResult: Patched the token check."
    )
    assert (coder.duration_seconds, coder.iterations) == (12.5, 4)
    assert [d.role for d in provider.search_delegations("recent delegation", 1)] == ["analyst"]
    assert provider.search("login bug token check", 5) == []


def test_without_records_the_log_keeps_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path, records=False)

    assert provider.log_delegation(FIX) == ""
    assert provider.search_delegations("recent delegation", 10) == []


def test_the_vault_keeps_and_finds_delegations(tmp_path: Path) -> None:
    pytest.importorskip("chromadb")
    from hachi.core.memory import MemoryVault

    vault = MemoryVault(brain_dir=str(tmp_path))
    try:
        provider = ChromaMemoryProvider(vault=vault)
        entry_id = provider.log_delegation(FIX)

        [logged] = provider.search_delegations("login bug", 5)

        assert logged.id == entry_id
        assert (logged.role, logged.status) == ("coder", "success")
        assert logged.text.startswith("[coder] [success] Fix the login bug in auth.py.")
        assert (logged.duration_seconds, logged.iterations) == (12.5, 4)
    finally:
        vault.close()
