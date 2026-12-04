"""A booted session on the sqlite memory backend recalls a reworded fact (ADR-0009).

The session reads a real ``settings.toml`` from its own Hachi folders. Only the
embedding model is replaced, by fixed vectors.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

import hachi.core.config_loader
import hachi.core.memory_provider
import hachi.core.paths
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.memory_vectors import vector_search_supported
from hachi.core.memory_writer import MemoryWriter
from hachi.core.paths import HachiPaths
from hachi.core.testing import FixedEmbedder

pytestmark = pytest.mark.skipif(
    not vector_search_supported(),
    reason="needs sqlite-vec and a Python whose sqlite3 can load extensions",
)


FACT = "The user prefers Neovim as their code editor."
REWORDED = "Which program does the person change source files in?"


def _unit(*values: float) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HachiPaths:
    """Give the session Hachi folders of its own, with the sqlite backend configured."""
    isolated = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (
        hachi.core.paths,
        hachi.core.config_loader,
        hachi.core.memory_provider,
        hachi.gateway.orchestrator,
        hachi.gateway.workspace,
    ):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: isolated)
    isolated.config_dir.mkdir(parents=True)
    isolated.global_config_toml.write_text('[memory]\nbackend = "sqlite"\n', encoding="utf-8")
    return isolated


def test_booted_sqlite_session_recalls_a_reworded_fact(
    paths: HachiPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = FixedEmbedder(
        {FACT: _unit(1, 0, 0), REWORDED: _unit(0.95, 0.05, 0)}, default=_unit(0, 0, 1)
    )
    monkeypatch.setattr(hachi.core.memory_provider, "MiniLMEmbedder", lambda _model_dir: model)
    MemoryWriter(memory_dir=paths.memory_dir).write_fact(FACT)
    session = hachi.gateway.orchestrator.boot_agent()
    try:
        recalled = [snapshot.content for snapshot in session.query_memory_recall(REWORDED)]
        assert recalled[:1] == [FACT]
    finally:
        session.shutdown()
