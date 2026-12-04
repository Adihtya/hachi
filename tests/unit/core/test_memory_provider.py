"""The sqlite memory backend's provider and how Hachi picks it (ADR-0009)."""

from __future__ import annotations

import math
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from typing import Any

import pytest

from hachi.core import memory_vectors
from hachi.core.memory_embeddings import EmbeddingError
from hachi.core.memory_index import MemoryIndex
from hachi.core.memory_provider import SqliteMemoryProvider, describe_backend, effective_backend
from hachi.core.memory_vectors import vector_search_supported
from hachi.core.memory_writer import MemoryWriter
from hachi.core.settings import MemorySettings
from hachi.core.testing import FixedEmbedder

EDITOR = "The user prefers Neovim as their code editor."
BILLING = "The billing service is deployed to AWS us-east-1."
REWORDED = "Which program does the person change source files in?"


needs_vector_search = pytest.mark.skipif(
    not vector_search_supported(),
    reason="needs sqlite-vec and a Python whose sqlite3 can load extensions",
)


def _unit(*values: float) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


def _embedder(**kwargs: Any) -> FixedEmbedder:
    """Vectors where the reworded question lands next to the editor fact."""
    vectors = {EDITOR: _unit(1, 0, 0), BILLING: _unit(0, 1, 0), REWORDED: _unit(0.95, 0.05, 0)}
    return FixedEmbedder(vectors, default=_unit(0, 0, 1), **kwargs)


def _provider(
    tmp_path: Path, embedder: FixedEmbedder, recall_distance_max: float | None = 0.85
) -> tuple[SqliteMemoryProvider, MemoryIndex]:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "memory_index.db")
    provider = SqliteMemoryProvider(embedder=embedder, recall_distance_max=recall_distance_max)
    provider.initialize(str(tmp_path))
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    return provider, index


@needs_vector_search
def test_finds_a_reworded_fact_that_keyword_search_misses(tmp_path: Path) -> None:
    provider, index = _provider(tmp_path, _embedder())
    provider.upsert(EDITOR)
    provider.upsert(BILLING)
    assert index.search(REWORDED) == []
    assert [r["content"] for r in provider.search(REWORDED, top_k=1)] == [EDITOR]


@needs_vector_search
def test_drops_distant_vectors_and_keeps_keyword_matches(tmp_path: Path) -> None:
    provider, _ = _provider(tmp_path, _embedder(), recall_distance_max=0.5)
    provider.upsert(EDITOR)
    provider.upsert(BILLING)
    assert [r["content"] for r in provider.search("billing", top_k=5)] == [BILLING]


@needs_vector_search
def test_embeds_facts_written_after_the_first_search(tmp_path: Path) -> None:
    embedder = _embedder()
    provider, _ = _provider(tmp_path, embedder)
    provider.upsert(BILLING)
    provider.search(REWORDED)
    provider.upsert(EDITOR)
    assert provider.search(REWORDED, top_k=1)[0]["content"] == EDITOR
    assert embedder.embedded.count(BILLING) == 1


@needs_vector_search
def test_a_failing_model_leaves_keyword_results_and_is_not_retried_at_once(
    tmp_path: Path,
) -> None:
    embedder = _embedder(error=EmbeddingError("no network"))
    provider, _ = _provider(tmp_path, embedder)
    provider.upsert(BILLING)
    assert [r["content"] for r in provider.search("billing service")] == [BILLING]
    assert [r["content"] for r in provider.search("billing service")] == [BILLING]
    assert embedder.calls == 1


@needs_vector_search
def test_sqlite_backend_is_used_when_its_packages_are_installed() -> None:
    assert effective_backend(MemorySettings(backend="sqlite")) == "sqlite"


def test_sqlite_backend_explains_a_python_without_extension_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stands in for a Python build whose sqlite3 module can't load extensions.
    monkeypatch.setattr(memory_vectors, "sqlite3", types.SimpleNamespace(Connection=object))
    settings = MemorySettings(backend="sqlite")
    assert effective_backend(settings) == "fts5_only"
    assert "can't load extensions" in describe_backend(settings)


def test_sqlite_backend_falls_back_to_keywords_without_its_packages() -> None:
    script = "import sys\nsys.modules['sqlite_vec'] = None\n" + textwrap.dedent(
        """
        from hachi.core.memory_provider import describe_backend, resolve_provider
        from hachi.core.settings import MemorySettings
        settings = MemorySettings(backend="sqlite")
        print(type(resolve_provider(settings)).__name__)
        print("doctor:", describe_backend(settings))
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert "FTS5MemoryProvider" in result.stdout
    assert "doctor: fts5_only (keyword only; for semantic memory run" in result.stdout
