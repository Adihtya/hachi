"""Which memory backend Hachi uses, and the factory that builds it.

- ``sqlite``, the default: keyword and vector search over the ``.og`` memory files, in one SQLite
  index, with packages from the ``memory`` extra. Without them, or when SQLite can't
  load extensions, Hachi uses ``fts5_only`` instead.
- ``fts5_only``: keyword search over the ``.og`` memory files.
- ``in_memory``: an in-process store for tests and throwaway sessions.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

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


# How to get semantic memory when its packages aren't installed (ADR-0009).
SEMANTIC_MEMORY_INSTALL = "pip install 'hachi-og[memory]'"


def _requested_backend(memory_settings: MemorySettings) -> str:
    backend = (memory_settings.backend or "sqlite").strip().lower()
    # Turning semantic memory off asks for keyword-only memory (BB-160).
    if backend == "sqlite" and not memory_settings.enable_semantic_memory:
        return "fts5_only"
    return backend


def effective_backend(memory_settings: MemorySettings) -> str:
    """Return the memory backend Hachi uses for these settings.

    The ``sqlite`` backend falls back to ``fts5_only`` (keyword search over the
    ``.og`` memory files) when its packages aren't installed, so an install without
    the ``memory`` extra still has memory, and when SQLite can't load extensions.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        ``sqlite``, ``fts5_only``, or ``in_memory``.
    """
    backend = _requested_backend(memory_settings)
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
    model_dir = get_hachi_paths().cache_dir / "models" / MINILM_NAME
    return _with_records(
        SqliteMemoryProvider(
            embedder=MiniLMEmbedder(model_dir),
            recall_distance_max=memory_settings.recall_distance_max,
        )
    )


def open_memory(memory_settings: MemorySettings) -> MemoryProvider:
    """Open the configured memory backend outside a session, ready to read and write.

    A backend over the memory files gets a freshly built keyword index and a
    writer, as at boot.

    Args:
        memory_settings: The ``memory`` section of the resolved config.

    Returns:
        The initialized provider.
    """
    provider = resolve_provider(memory_settings)
    paths = get_hachi_paths()
    provider.initialize(brain_dir=str(paths.data_dir))
    if provider.reads_memory_files:
        index = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
        index.refresh()
        provider.attach_memory_files(index, MemoryWriter(paths.memory_dir, graph_index=index))
    return provider


def _with_records(provider: FTS5MemoryProvider) -> FTS5MemoryProvider:
    """Attach the store in the state folder that keeps the writes the memory guard blocks."""
    provider.attach_records(MemoryRecords(get_hachi_paths().memory_records_db))
    return provider
