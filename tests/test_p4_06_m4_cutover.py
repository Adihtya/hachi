"""FTS5-only memory backend.

Tests:
  1. MemoryBackend literal accepts "fts5_only".
  2. resolve_provider("fts5_only") returns FTS5MemoryProvider.
  3. FTS5MemoryProvider.search() returns [] when no graph index attached.
  4. FTS5MemoryProvider.search() delegates to attached graph index.
  5. FTS5MemoryProvider.upsert() raises when it has no MemoryWriter (BB-140).
  6. FTS5MemoryProvider.delete() always returns False (not supported).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# 1. MemoryBackend literal accepts "fts5_only"
# ---------------------------------------------------------------------------


def test_memory_backend_literal_fts5_only() -> None:
    from hachi.core.settings import MemorySettings

    s = MemorySettings(backend="fts5_only")
    assert s.backend == "fts5_only"


# ---------------------------------------------------------------------------
# 2. resolve_provider("fts5_only") returns FTS5MemoryProvider
# ---------------------------------------------------------------------------


def test_resolve_provider_fts5_only() -> None:
    from hachi.core.memory import FTS5MemoryProvider, resolve_provider
    from hachi.core.settings import MemorySettings

    settings = MemorySettings(backend="fts5_only")
    provider = resolve_provider(settings)
    assert isinstance(provider, FTS5MemoryProvider)


# ---------------------------------------------------------------------------
# 3. FTS5MemoryProvider.search() returns [] when no index attached
# ---------------------------------------------------------------------------


def test_fts5_provider_search_no_index() -> None:
    from hachi.core.memory import FTS5MemoryProvider

    provider = FTS5MemoryProvider()
    provider.initialize(brain_dir="/tmp/fake")
    results = provider.search("billing task", top_k=5)
    assert results == []


# ---------------------------------------------------------------------------
# 4. FTS5MemoryProvider.search() delegates to attached graph index
# ---------------------------------------------------------------------------


def test_fts5_provider_search_delegates() -> None:
    from hachi.core.memory import FTS5MemoryProvider

    mock_index = MagicMock()
    mock_index.search.return_value = [
        {"id": "abc", "content": "billing task", "category": "task", "timestamp": ""}
    ]

    provider = FTS5MemoryProvider()
    provider.attach_graph_index(mock_index)
    results = provider.search("billing")

    mock_index.search.assert_called_once_with("billing", top_k=5, episodes=False)
    assert len(results) == 1
    assert results[0]["id"] == "abc"


# ---------------------------------------------------------------------------
# 5. FTS5MemoryProvider.upsert() raises when it has no writer
# ---------------------------------------------------------------------------


def test_fts5_provider_upsert_without_a_writer_raises() -> None:
    """BB-140: an id for an unwritten fact let callers report a save that didn't happen."""
    from hachi.core.memory import FTS5MemoryProvider, MemoryUnavailableError

    provider = FTS5MemoryProvider()
    with pytest.raises(MemoryUnavailableError):
        provider.upsert("billing migrate schema", category="task")


# ---------------------------------------------------------------------------
# 6. FTS5MemoryProvider.delete() always returns False
# ---------------------------------------------------------------------------


def test_fts5_provider_delete_returns_false() -> None:
    from hachi.core.memory import FTS5MemoryProvider

    provider = FTS5MemoryProvider()
    assert provider.delete("any-id") is False
