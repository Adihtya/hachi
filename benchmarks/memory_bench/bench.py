"""Load the memory corpus into a backend, run the queries, and score recall.

Each backend is built in a throwaway folder and loaded through the memory provider
protocol, the same `upsert` and `search` calls the agent uses. A query scores the
rank of the first expected fact in the top results. A result matches a fact when it
contains the fact's text, since backends decorate what they return (the Chroma vault
prefixes the category and the time it was recorded).
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hachi.core.memory_embeddings import MINILM_NAME, MiniLMEmbedder
from hachi.core.memory_provider import (
    ChromaMemoryProvider,
    FTS5MemoryProvider,
    MemoryProvider,
    SqliteMemoryProvider,
)
from hachi.core.paths import get_hachi_paths

CORPUS = Path(__file__).with_name("corpus.json")
TOP_K = 10
KINDS = ("keyword", "natural", "paraphrase")


@dataclass(frozen=True, slots=True)
class Query:
    """One benchmark query and the facts it should find."""

    id: str
    kind: str
    text: str
    expect: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Corpus:
    """The facts to store and the queries to ask."""

    facts: dict[str, str]
    queries: tuple[Query, ...]


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Where a query found its first expected fact (0 when it didn't)."""

    query: Query
    rank: int


def load_corpus(path: Path = CORPUS) -> Corpus:
    """Read the corpus file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    queries = tuple(
        Query(id=q["id"], kind=q["kind"], text=q["text"], expect=tuple(q["expect"]))
        for q in raw["queries"]
    )
    return Corpus(facts=dict(raw["facts"]), queries=queries)


# Backends


@contextmanager
def fts5_backend(root: Path, corpus: Corpus) -> Iterator[MemoryProvider]:
    """Keyword search over `.og` memory files, the fallback without the memory extra."""
    yield _on_memory_files(FTS5MemoryProvider(), root, corpus, "fts5_only")


@contextmanager
def sqlite_backend(root: Path, corpus: Corpus) -> Iterator[MemoryProvider]:
    """Vector and keyword search over `.og` memory files in one SQLite index (ADR-0009).

    The model files go in Hachi's cache folder, so they download once.
    """
    model = MiniLMEmbedder(get_hachi_paths().cache_dir / "models" / MINILM_NAME)
    provider = SqliteMemoryProvider(embedder=model, recall_distance_max=0.85)
    yield _on_memory_files(provider, root, corpus, "sqlite")


def _on_memory_files(
    provider: FTS5MemoryProvider, root: Path, corpus: Corpus, backend: str
) -> FTS5MemoryProvider:
    from hachi.core.memory_index import MemoryIndex
    from hachi.core.memory_writer import MemoryWriter

    index = MemoryIndex(memory_dir=root / "memory", db_path=root / "memory_index.db")
    provider.initialize(str(root))
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=root / "memory", graph_index=index))
    for fact in corpus.facts.values():
        provider.upsert(fact)
    index.refresh()
    _require(index.node_count, len(corpus.facts), backend)
    return provider


@contextmanager
def chroma_backend(root: Path, corpus: Corpus) -> Iterator[MemoryProvider]:
    """Semantic search on ChromaDB, the default with the memory extra."""
    provider = ChromaMemoryProvider()
    provider.initialize(brain_dir=str(root))
    for fact in corpus.facts.values():
        provider.upsert(fact)
    stored = provider.vault.get_recent_facts(limit=len(corpus.facts) + 1)
    _require(len(stored), len(corpus.facts), "chroma")
    try:
        yield provider
    finally:
        provider.vault.close()


@contextmanager
def hybrid_backend(root: Path, corpus: Corpus) -> Iterator[MemoryProvider]:
    """ChromaDB and the FTS5 index merged with reciprocal rank fusion (`memory.graph`)."""
    from hachi.core.memory_index import MemoryIndex
    from hachi.core.memory_writer import MemoryWriter

    index = MemoryIndex(memory_dir=root / "memory", db_path=root / "memory_index.db")
    writer = MemoryWriter(memory_dir=root / "memory", graph_index=index)
    with chroma_backend(root, corpus) as provider:
        for fact in corpus.facts.values():
            writer.write_fact(fact)
        index.refresh()
        _require(index.node_count, len(corpus.facts), "hybrid")
        provider.vault.attach_graph_index(index)
        yield provider


Backend = Callable[[Path, Corpus], Any]
BACKENDS: dict[str, Backend] = {
    "fts5_only": fts5_backend,
    "chroma": chroma_backend,
    "hybrid": hybrid_backend,
    "sqlite": sqlite_backend,
}


def _require(stored: int, expected: int, backend: str) -> None:
    if stored != expected:
        raise RuntimeError(f"{backend}: stored {stored} of {expected} facts; the load failed")


# Scoring


def rank_of(results: list[dict[str, Any]], query: Query, facts: dict[str, str]) -> int:
    """Return the 1-based rank of the first result that holds an expected fact, or 0."""
    wanted = [_normalize(facts[f]) for f in query.expect]
    for position, result in enumerate(results, start=1):
        content = _normalize(str(result.get("content", "")))
        if any(text in content for text in wanted):
            return position
    return 0


def _normalize(text: str) -> str:
    return " ".join(text.split()).lower()


def run(backend: str, corpus: Corpus | None = None) -> list[QueryResult]:
    """Load the corpus into a fresh backend and run every query."""
    corpus = corpus or load_corpus()
    # Chroma keeps its SQLite file open on Windows, so the folder may outlive the run.
    with (
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp,
        BACKENDS[backend](Path(tmp), corpus) as provider,
    ):
        return [
            QueryResult(q, rank_of(provider.search(q.text, top_k=TOP_K), q, corpus.facts))
            for q in corpus.queries
        ]


def score(results: list[QueryResult]) -> dict[str, float]:
    """Return recall at 1, 5, and 10, and the mean reciprocal rank."""
    if not results:
        return {"recall@1": 0.0, "recall@5": 0.0, "recall@10": 0.0, "mrr": 0.0}
    n = len(results)
    return {
        "recall@1": sum(1 for r in results if 0 < r.rank <= 1) / n,
        "recall@5": sum(1 for r in results if 0 < r.rank <= 5) / n,
        "recall@10": sum(1 for r in results if 0 < r.rank <= 10) / n,
        "mrr": sum(1 / r.rank for r in results if r.rank) / n,
    }


def report(results: list[QueryResult]) -> dict[str, Any]:
    """Score overall and per query kind, and list each query's rank."""
    return {
        "overall": score(results),
        "by_kind": {k: score([r for r in results if r.query.kind == k]) for k in KINDS},
        "ranks": {r.query.id: r.rank for r in results},
    }
