"""Searches of the memory files redact secrets, as the vault's searches do (BB-147)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from hachi.core.memory import (
    Delegation,
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryRecords,
    MemoryWriter,
    SqliteMemoryProvider,
    vector_search_supported,
)
from hachi.core.testing import FixedEmbedder

KEY = "sk-" + "a1B2" * 6
FACT = f"The staging deploy key is {KEY}."


def _attach(provider: FTS5MemoryProvider, tmp_path: Path) -> FTS5MemoryProvider:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    provider.attach_records(MemoryRecords(tmp_path / "records.db"))
    return provider


def test_keyword_searches_redact_secrets(tmp_path: Path) -> None:
    provider = _attach(FTS5MemoryProvider(), tmp_path)
    provider.upsert(FACT)
    provider.save_profile_fact("user", f"The user's personal key is {KEY}.", "preference")
    provider.save_episode("s1", f"Episode: 1 turn(s)\n- User: Set the staging deploy key {KEY}", "")
    provider.log_delegation(
        Delegation(
            role="coder",
            task=f"Rotate the staging deploy key {KEY}.",
            status="success",
            summary="Done.",
        )
    )

    searches = [
        provider.search("staging deploy key", 5),
        provider.search_profile("personal key", 5),
        provider.search_episodes("staging deploy key", 3),
    ]
    delegations = provider.search_delegations("recent delegation", 10)

    assert all(searches) and delegations
    texts = [
        r[field] for results in searches for r in results for field in ("content", "raw_content")
    ]
    texts += [d.text for d in delegations]
    assert all("[REDACTED_API_KEY]" in text and KEY not in text for text in texts)


@pytest.mark.skipif(
    not vector_search_supported(),
    reason="needs sqlite-vec and a Python whose sqlite3 can load extensions",
)
def test_vector_search_redacts_secrets(tmp_path: Path) -> None:
    question = "Which credential does the test environment use?"
    model = FixedEmbedder({FACT: _unit(1, 0), question: _unit(0.95, 0.05)}, default=_unit(0, 1))
    provider = _attach(SqliteMemoryProvider(embedder=model, recall_distance_max=0.5), tmp_path)
    provider.upsert(FACT)

    [found] = provider.search(question, 5)

    assert found["content"] == "The staging deploy key is [REDACTED_API_KEY]."
    assert KEY not in found["raw_content"]


def _unit(*values: float) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]
