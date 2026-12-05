"""Which memory backend Hachi uses, and the factory that builds it.

- ``chroma``: semantic search on ChromaDB, from the optional ``memory`` extra.
  Without chromadb installed, Hachi uses ``fts5_only`` instead (ADR-0009).
- ``sqlite``: keyword and vector search over the ``.og`` memory files, in one SQLite
  index, with packages from the ``memory`` extra. Without them, or when SQLite can't
  load extensions, Hachi uses ``fts5_only`` instead.
- ``fts5_only``: keyword search over the ``.og`` memory files.
- ``in_memory``: an in-process store for tests and throwaway sessions.
"""

from __future__ import annotations

import importlib.util
import logging
from typing import TYPE_CHECKING

from hachi.core.memory._chroma_provider import ChromaMemoryProvider
from hachi.core.memory._embeddings import MINILM_NAME, MiniLMEmbedder
from hachi.core.memory._file_providers import FTS5MemoryProvider, SqliteMemoryProvider
from hachi.core.memory._in_memory_provider import InMemoryProvider
from hachi.core.memory._index import MemoryIndex
from hachi.core.memory._records import MemoryRecords
from hachi.core.memory._vectors import (
    vector_packages_installed,
    vector_search_supported,
)
from hachi.core.memory._writer import MemoryWriter
from hachi.core.paths import get_hachi_paths

if TYPE_CHECKING:
    from hachi.core.memory._provider import MemoryProvider
    from hachi.core.settings import MemorySettings

logger = logging.getLogger(__name__)


# How to get semantic memory back when chromadb isn't installed (ADR-0009).
SEMANTIC_MEMORY_INSTALL = "pip install 'hachi-og[memory]'"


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
        return _with_records(FTS5MemoryProvider())
    if backend == "sqlite":
        model_dir = get_hachi_paths().cache_dir / "models" / MINILM_NAME
        return _with_records(
            SqliteMemoryProvider(
                embedder=MiniLMEmbedder(model_dir),
                recall_distance_max=memory_settings.recall_distance_max,
            )
        )
    # Default: ChromaDB-backed vault.
    return ChromaMemoryProvider()


def open_memory(memory_settings: MemorySettings) -> MemoryProvider:
    """Open the configured memory backend outside a session, ready to read and write.

    The vault gets the ``[memory]`` settings that tune its recall, and a backend over
    the memory files gets a freshly built keyword index and a writer, as at boot,
    after a ChromaDB vault on disk is copied to the files the first time.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        The initialized provider.
    """
    provider = resolve_provider(memory_settings)
    paths = get_hachi_paths()
    initialize_provider(provider, memory_settings, str(paths.data_dir))
    if isinstance(provider, FTS5MemoryProvider):
        from hachi.core.memory._exporter import copy_vault_at_start

        # Before the index is built from the memory files.
        copy_vault_at_start(provider, paths)
        index = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
        index.refresh()
        provider.attach_graph_index(index)
        provider.attach_memory_writer(MemoryWriter(paths.memory_dir, graph_index=index))
    return provider


def initialize_provider(
    provider: MemoryProvider, memory_settings: MemorySettings, brain_dir: str
) -> None:
    """Initialize a provider, giving the vault the ``[memory]`` settings that tune its recall.

    Args:
        provider: The provider ``resolve_provider`` returned.
        memory_settings: The ``memory`` section of the resolved config.
        brain_dir: Hachi's data folder.
    """
    if isinstance(provider, ChromaMemoryProvider):
        provider.initialize(
            brain_dir=brain_dir,
            recall_distance_max=memory_settings.recall_distance_max,
            core_memory_max_entries=memory_settings.core_memory_max_entries,
            decay_half_life_days=memory_settings.decay_half_life_days,
        )
    else:
        provider.initialize(brain_dir=brain_dir)


def _with_records(provider: FTS5MemoryProvider) -> FTS5MemoryProvider:
    """Attach the store in the state folder that keeps the writes the memory guard blocks."""
    provider.attach_records(MemoryRecords(get_hachi_paths().memory_records_db))
    return provider
