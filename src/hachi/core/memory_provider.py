"""The memory provider interface, and the factory that picks a backend.

Every memory backend implements :class:`MemoryProvider`:

- ``chroma``: semantic search on ChromaDB, from the optional ``memory`` extra.
  Without chromadb installed, Hachi uses ``fts5_only`` instead (ADR-0009).
- ``sqlite``: keyword and vector search over the ``.og`` memory files, in one SQLite
  index, with packages from the ``memory`` extra. Without them, or when SQLite can't
  load extensions, Hachi uses ``fts5_only`` instead.
- ``fts5_only``: keyword search over the ``.og`` memory files.
- ``in_memory``: an in-process store for tests and throwaway sessions.

Lifecycle hooks:
    initialize()     Called once at boot.
    upsert()         Store a fact.
    search()         Retrieve facts for a query.
    delete()         Remove a fact.
    sync_turn()      Called after every completed turn (optional).
    on_session_end() Called at shutdown (optional).
    shutdown()       Clean up resources (optional).
"""

from __future__ import annotations

import importlib.util
import logging
import sqlite3
import threading
import time
import uuid
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError
from hachi.core.memory_embeddings import MINILM_NAME, EmbeddingError, MiniLMEmbedder
from hachi.core.memory_profiles import Profile, count_profile, profile_file, save_profile_fact
from hachi.core.memory_snapshot import file_snapshot, vault_snapshot
from hachi.core.memory_vectors import (
    VectorStore,
    vector_packages_installed,
    vector_search_supported,
)
from hachi.core.paths import get_hachi_paths

if TYPE_CHECKING:
    from hachi.core.providers import Embedder
    from hachi.core.settings import MemorySettings

logger = logging.getLogger(__name__)

# How to get semantic memory back when chromadb isn't installed (ADR-0009).
SEMANTIC_MEMORY_INSTALL = "pip install 'hachi-og[memory]'"


class MemoryUnavailableError(HachiError):
    """The memory backend can't store facts, for example because it isn't set up yet."""

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: What is missing.
        """
        super().__init__(detail, code="memory.unavailable")


class MemoryProvider(ABC):
    """Abstract memory backend interface.

    Subclass this to create custom memory backends. Only upsert, search,
    delete, and initialize are required. All lifecycle hooks have no-op
    defaults so backends only implement what they need.
    """

    @abstractmethod
    def initialize(self, brain_dir: str) -> None:
        """Initialize the backend storage.

        Args:
            brain_dir: The base directory for persistent storage.
        """

    @abstractmethod
    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Store an atomic fact. Returns the fact ID or an error string.

        Args:
            content: The fact text to persist.
            category: Organizational tag for filtering.

        Returns:
            The unique fact ID, or a 'BLOCKED:<reason>' string on rejection.
        """

    @abstractmethod
    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Semantic similarity search.

        Args:
            query: Natural language query to match against stored facts.
            top_k: Maximum number of results to return.

        Returns:
            Ranked list of fact dicts with id, content, category, timestamp, raw_content.
        """

    @abstractmethod
    def delete(self, fact_id: str) -> bool:
        """Remove a fact by ID.

        Args:
            fact_id: The unique identifier of the fact to remove.

        Returns:
            True if deletion succeeded.
        """

    def sync_turn(self, user_content: str, assistant_content: str) -> None:  # noqa: B027
        """Optional: called after every completed turn for background extraction."""

    def on_session_end(self, messages: list[Any]) -> None:  # noqa: B027
        """Optional: called at shutdown for end-of-session processing."""

    def shutdown(self) -> None:  # noqa: B027
        """Optional: release resources."""

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:  # noqa: ARG002 (a default; backends with profiles override it)
        """Save a fact to the user's or the agent's profile.

        Args:
            profile: ``user`` or ``agent``.
            content: The fact.
            category: Stored with the fact, such as ``preference``.

        Returns:
            The fact's id, ``BLOCKED:<threat>``, or ``LIMIT_REACHED`` when the profile
            is full.

        Raises:
            MemoryUnavailableError: When the backend keeps no profiles.
        """
        raise MemoryUnavailableError("this memory backend keeps no profiles")

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:  # noqa: ARG002
        """Search the user's profile; a backend without profiles finds nothing."""
        return []

    def count_profile(self, profile: Profile) -> int:
        """Return how many facts a profile holds; a backend without profiles holds none."""
        return 0

    def read_memory_snapshot(self) -> str:
        """Return the long-term memory block for the start of a turn.

        Backends that keep profiles return the user's profile, the agent's directives,
        and the newest facts, each under its heading (``memory_snapshot.py``).

        Returns:
            The block, or an empty string for a backend without profiles.
        """
        return ""


class ChromaMemoryProvider(MemoryProvider):
    """Default provider that wraps the existing MemoryVault.

    The vault-backed memory system works through this adapter unchanged.
    """

    def __init__(self, vault: Any = None) -> None:
        """Initialize with an optional pre-existing vault.

        Args:
            vault: An existing MemoryVault instance. If None, one will be
                   created during initialize().
        """
        self._vault: Any = vault

    @property
    def vault(self) -> Any:
        """Direct access to the underlying MemoryVault for tools that need it."""
        return self._vault

    def initialize(
        self,
        brain_dir: str,
        *,
        recall_distance_max: float | None = None,
        core_memory_max_entries: int | None = None,
        decay_half_life_days: float | None = None,
    ) -> None:
        """Create a MemoryVault if one wasn't provided at construction time.

        Args:
            brain_dir: Base directory for the ChromaDB persistent store.
            recall_distance_max: Optional cosine-distance ceiling for recall
                filtering (Issue 10). ``None`` keeps the MemoryVault default.
            core_memory_max_entries: Optional soft cap on the ``core_memory``
                collection (Issue 10). ``None`` keeps the MemoryVault default.
            decay_half_life_days: Optional recency-decay half-life in days.
                ``None`` disables decay (MemoryVault default). Only re-ranks
                relevance-gated recall; never applies to user_profile or
                get_recent_facts.
        """
        if self._vault is None:
            from hachi.core.memory_vault import MemoryVault

            _kwargs: dict[str, Any] = {"brain_dir": brain_dir}
            if recall_distance_max is not None:
                _kwargs["recall_distance_max"] = recall_distance_max
            if core_memory_max_entries is not None:
                _kwargs["core_memory_max_entries"] = core_memory_max_entries
            if decay_half_life_days is not None:
                _kwargs["decay_half_life_days"] = decay_half_life_days
            self._vault = MemoryVault(**_kwargs)

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Delegate to MemoryVault.upsert_fact()."""
        result: str = self._vault.upsert_fact(content, category)
        return result

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Delegate to MemoryVault.semantic_search()."""
        results: list[dict[str, Any]] = self._vault.semantic_search(query, top_k)
        return results

    def delete(self, fact_id: str) -> bool:
        """Delegate to MemoryVault.delete_fact()."""
        result: bool = self._vault.delete_fact(fact_id)
        return result

    def sync_turn(self, user_content: str, assistant_content: str) -> None:
        """Do nothing; MemoryManager.sync_turn() already handles this."""
        pass

    def shutdown(self) -> None:
        """ChromaDB PersistentClient handles its own cleanup."""
        pass

    def read_memory_snapshot(self) -> str:
        """Return the memory block from the vault's profiles and newest facts."""
        return vault_snapshot(self._vault)

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:
        """Save to the vault's ``user_profile`` or ``agent_profile`` collection."""
        if profile == "user":
            return str(self._vault.upsert_user_fact(content, category))
        return str(self._vault.upsert_agent_fact(content, category))

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Search the vault's ``user_profile`` collection."""
        results: list[dict[str, Any]] = self._vault.search_user_profile(query, top_k)
        return results

    def count_profile(self, profile: Profile) -> int:
        """Count a profile collection's facts."""
        if profile == "user":
            return int(self._vault.get_profile_stats()["entries"])
        return int(self._vault.agent_profile.count())


class InMemoryProvider(MemoryProvider):
    """Lightweight in-process memory provider with no external dependencies.

    Facts are stored in a plain list; search uses simple keyword overlap
    scoring. Data is NOT persisted across process restarts.

    Useful for:
    - Unit tests / CI (no ChromaDB process required)
    - Minimal deployments that don't need durable semantic memory
    - Rapid prototyping
    """

    def __init__(self) -> None:
        self._facts: list[dict[str, Any]] = []

    def initialize(self, brain_dir: str) -> None:
        """Do nothing; the in-memory provider needs no disk setup."""

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Store a fact; returns a new UUID as the fact ID."""
        fact_id = str(uuid.uuid4())
        self._facts.append(
            {
                "id": fact_id,
                "content": content,
                "raw_content": content,
                "category": category,
                "timestamp": "",
            }
        )
        return fact_id

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Keyword-overlap search (no embeddings); returns top_k results ranked by term hits."""
        query_terms = set(query.lower().split())
        if not query_terms:
            return []

        scored: list[tuple[int, dict[str, Any]]] = []
        for fact in self._facts:
            text_terms = set(fact["content"].lower().split())
            score = len(query_terms & text_terms)
            if score > 0:
                scored.append((score, fact))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [f for _, f in scored[:top_k]]

    def delete(self, fact_id: str) -> bool:
        """Remove a fact by ID."""
        before = len(self._facts)
        self._facts = [f for f in self._facts if f["id"] != fact_id]
        return len(self._facts) < before

    def shutdown(self) -> None:
        """Clear all in-memory facts."""
        self._facts.clear()


class FTS5MemoryProvider(MemoryProvider):
    """FTS5-only memory provider that needs no ChromaDB.

    Reads from ``.og`` memory files via a MemoryIndex (FTS5 + graph expansion).
    Writes new facts as ``.og`` nodes via MemoryWriter.  Chroma is never
    initialized, making this backend viable in offline / lightweight environments.

    Wired automatically when ``memory.backend = "fts5_only"`` in config.
    """

    def __init__(self) -> None:
        self._graph_index: Any = None
        self._memory_writer: Any = None
        self._brain_dir: str = ""

    def initialize(self, brain_dir: str) -> None:
        """Record brain_dir for lazy index/writer creation."""
        self._brain_dir = brain_dir

    def attach_graph_index(self, index: Any) -> None:
        """Bind the FTS5 MemoryIndex so search() can delegate to it."""
        self._graph_index = index

    def attach_memory_writer(self, writer: Any) -> None:
        """Bind the MemoryWriter so upsert() persists facts to .og files."""
        self._memory_writer = writer

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Write a fact as an .og node through the MemoryWriter.

        Args:
            content: The fact to save.
            category: Stored with the fact as a keyword.

        Returns:
            The fact's id in the index, such as ``core_memory:fact-1a2b3c``, which
            search results show and :meth:`delete` takes.

        Raises:
            MemoryUnavailableError: When no MemoryWriter is attached.
            OSError: When the memory file can't be written.
        """
        # A failed write is raised, never reported as a saved fact (BB-140).
        if self._memory_writer is None:
            raise MemoryUnavailableError("no memory writer is attached")
        name = self._memory_writer.write_fact(content, category=category)
        # write_fact writes core_memory.og; the id is the index's, so delete() takes it.
        return f"core_memory:{name}"

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """FTS5 similarity search via the attached MemoryIndex."""
        if self._graph_index is None:
            return []
        try:
            results: list[dict[str, Any]] = self._graph_index.search(query, top_k=top_k)
            return results
        except Exception:
            return []

    def delete(self, fact_id: str) -> bool:
        """Remove a fact, given its id in the index, from its memory file."""
        if self._memory_writer is None:
            return False
        return bool(self._memory_writer.remove_node(fact_id))

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:
        """Save to ``profile.og`` or ``agent.og``, with the vault's limit and guard."""
        if self._memory_writer is None or self._graph_index is None:
            raise MemoryUnavailableError("no memory writer is attached")
        return save_profile_fact(self._memory_writer, self._graph_index, profile, content, category)

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Search ``profile.og``."""
        if self._graph_index is None:
            return []
        results: list[dict[str, Any]] = self._graph_index.search(
            query, top_k, file_name=profile_file("user")
        )
        return results

    def count_profile(self, profile: Profile) -> int:
        """Count the facts in ``profile.og`` or ``agent.og``."""
        if self._graph_index is None:
            return 0
        return count_profile(self._graph_index, profile)

    def read_memory_snapshot(self) -> str:
        """Return the memory block from ``profile.og``, ``agent.og``, and the newest facts."""
        if self._graph_index is None:
            return ""
        return file_snapshot(self._graph_index)

    def shutdown(self) -> None:
        """No resources to release."""


class SqliteMemoryProvider(FTS5MemoryProvider):
    """Semantic memory on SQLite: vector and keyword search over the ``.og`` memory files.

    Vector results from ``sqlite-vec`` come first, closest first and within the
    distance cutoff. Keyword results from the FTS5 index in the same file fill the
    places left, so a fact that only keyword search finds appears when fewer vector
    results are close enough (ADR-0009). On the memory recall benchmark this order
    matches ChromaDB, while an equal-weight rank fusion ranked the right fact first
    less often for reworded questions.

    Facts are written to the ``.og`` files through the MemoryWriter, as on
    ``fts5_only``. The vectors follow the keyword index: after it refreshes, the next
    search embeds new or changed facts. When embedding or the vector index fails,
    search returns the keyword results and leaves vectors alone for five minutes.

    It extends the keyword provider so the gateway attaches the index and writer to
    it the same way. Wired automatically when ``memory.backend = "sqlite"`` in config.
    """

    _PAUSE_AFTER_FAILURE_SECONDS = 300.0

    def __init__(self, *, embedder: Embedder, recall_distance_max: float | None) -> None:
        """Create the provider.

        Args:
            embedder: The embedding model.
            recall_distance_max: Vector results farther than this cosine distance are
                dropped; None keeps them all. Keyword results are always kept.
        """
        super().__init__()
        self._embedder = embedder
        self._recall_distance_max = recall_distance_max
        self._vectors: VectorStore | None = None
        self._synced_at: str | None = None
        self._paused_until = 0.0
        self._lock = threading.Lock()

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Return the vector results for a query, then the keyword results they missed.

        Args:
            query: The text to search for.
            top_k: The most results to return.

        Returns:
            Ranked facts with id, content, category, timestamp, and raw_content.
        """
        keyword = super().search(query, top_k)
        semantic = self._vector_results(query, top_k)
        found = {result["id"] for result in semantic}
        return (semantic + [result for result in keyword if result["id"] not in found])[:top_k]

    def _vector_results(self, query: str, top_k: int) -> list[dict[str, str]]:
        index = self._graph_index
        if index is None or time.monotonic() < self._paused_until:
            return []
        try:
            with self._lock:
                if self._vectors is None:
                    self._vectors = VectorStore(index.db_path, self._embedder)
                refreshed_at = index.read_refresh_time()
                if refreshed_at != self._synced_at:
                    self._vectors.sync(index.read_node_texts())
                    self._synced_at = refreshed_at
                hits = self._vectors.search(query, top_k)
        except (EmbeddingError, sqlite3.Error):
            self._paused_until = time.monotonic() + self._PAUSE_AFTER_FAILURE_SECONDS
            logger.warning(
                "Vector memory search failed, so recall uses keyword search for %d minutes",
                self._PAUSE_AFTER_FAILURE_SECONDS // 60,
                exc_info=True,
            )
            return []
        limit = self._recall_distance_max
        results: list[dict[str, str]] = index.read_nodes(
            [hit.node_id for hit in hits if limit is None or hit.distance <= limit]
        )
        return results


def semantic_memory_available() -> bool:
    """Return True when chromadb, which the ``chroma`` backend needs, is installed.

    chromadb comes with the optional ``memory`` extra (ADR-0009).
    """
    return importlib.util.find_spec("chromadb") is not None


def _requested_backend(memory_settings: MemorySettings) -> str:
    return (memory_settings.backend or "chroma").strip().lower()


def effective_backend(memory_settings: MemorySettings) -> str:
    """Return the memory backend Hachi uses for these settings.

    The ``chroma`` and ``sqlite`` backends fall back to ``fts5_only`` (keyword search
    over the ``.og`` memory files) when their packages aren't installed, so an install
    without the ``memory`` extra still has memory. ``sqlite`` also falls back when
    SQLite can't load extensions.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        ``chroma``, ``sqlite``, ``fts5_only``, or ``in_memory``.
    """
    backend = _requested_backend(memory_settings)
    if backend == "chroma" and not semantic_memory_available():
        return "fts5_only"
    if backend == "sqlite" and not vector_search_supported():
        return "fts5_only"
    return backend


def _fallback_note(requested: str) -> str:
    """Say how to get semantic memory back after a backend fell back to keywords."""
    if requested == "sqlite" and vector_packages_installed():
        return (
            "this Python's sqlite3 module can't load extensions, which sqlite-vec needs;"
            " a Python installed by uv can"
        )
    return f"for semantic memory run: {SEMANTIC_MEMORY_INSTALL}"


def describe_backend(memory_settings: MemorySettings) -> str:
    """Describe the memory backend in use, for ``hachi doctor``.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        The backend name, with the reason and the fix when the requested one fell back.
    """
    backend = effective_backend(memory_settings)
    requested = _requested_backend(memory_settings)
    if backend != requested:
        return f"{backend} (keyword only; {_fallback_note(requested)})"
    return backend


def resolve_provider(memory_settings: MemorySettings) -> MemoryProvider:
    """Factory: return the correct MemoryProvider for the configured backend.

    Called once at orchestrator boot.  Keeps provider selection out of the
    orchestrator so backends can be swapped without touching boot logic.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        An *uninitialized* provider.  The caller must call ``initialize()``
        before the first ``upsert()`` / ``search()`` call.
    """
    backend = effective_backend(memory_settings)
    requested = _requested_backend(memory_settings)
    if backend != requested:
        logger.warning(
            "The %s memory backend isn't available, so Hachi is using keyword-only memory (%s).",
            requested,
            _fallback_note(requested),
        )
    if backend == "in_memory":
        return InMemoryProvider()
    if backend == "fts5_only":
        return FTS5MemoryProvider()
    if backend == "sqlite":
        model_dir = get_hachi_paths().cache_dir / "models" / MINILM_NAME
        return SqliteMemoryProvider(
            embedder=MiniLMEmbedder(model_dir),
            recall_distance_max=memory_settings.recall_distance_max,
        )
    # Default: ChromaDB-backed vault.
    return ChromaMemoryProvider()
