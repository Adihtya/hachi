"""The ``[memory]`` settings load from a real ``settings.toml``."""

from __future__ import annotations

from pathlib import Path

import pytest

import hachi.core.config_loader
from hachi.core.config_loader import load_effective_config
from hachi.core.memory import (
    FTS5MemoryProvider,
    describe_backend,
    effective_backend,
    resolve_provider,
    vector_search_supported,
)
from hachi.core.paths import HachiPaths
from hachi.core.settings import MemorySettings


def test_a_settings_file_naming_the_removed_chroma_backend_loads_as_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-157: every command failed on a settings file that still said backend = "chroma"."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    monkeypatch.setattr(hachi.core.config_loader, "get_hachi_paths", lambda: paths)
    paths.config_dir.mkdir(parents=True)
    paths.global_config_toml.write_text(
        '[memory]\nbackend = "chroma"\ngraph = false\ncore_memory_max_entries = 1000\n',
        encoding="utf-8",
    )

    assert load_effective_config().memory.backend == "sqlite"


@pytest.mark.skipif(
    not vector_search_supported(),
    reason="needs sqlite-vec and a Python whose sqlite3 can load extensions",
)
def test_turning_semantic_memory_off_gives_keyword_only_memory() -> None:
    """BB-160: enable_semantic_memory = false changed nothing."""
    off = MemorySettings(backend="sqlite", enable_semantic_memory=False)

    assert effective_backend(off) == "fts5_only"
    assert describe_backend(off) == "fts5_only"
    assert type(resolve_provider(off)) is FTS5MemoryProvider
    assert effective_backend(MemorySettings(backend="sqlite")) == "sqlite"
