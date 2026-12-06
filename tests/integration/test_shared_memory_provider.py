"""Sessions in one process share the memory backend ProcessSharedServices opens.

Each test boots real sessions from a real ``settings.toml`` in Hachi folders of its own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import hachi.core.config._loader
import hachi.core.config._paths
import hachi.core.memory._backends
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.config import HachiPaths
from hachi.gateway.orchestrator import boot_agent


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: str) -> HachiPaths:
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (
        hachi.core.config._paths,
        hachi.core.config._loader,
        hachi.core.memory._backends,
        hachi.gateway.orchestrator,
        hachi.gateway.workspace,
    ):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: paths)
    paths.config_dir.mkdir(parents=True)
    paths.global_config_toml.write_text(f"[memory]\n{memory}\n", encoding="utf-8")
    return paths


def test_sessions_on_the_memory_files_share_one_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session loaded its own provider, and on sqlite its own embedding model."""
    _configure(tmp_path, monkeypatch, 'backend = "fts5_only"')
    first = boot_agent()
    second = boot_agent()
    try:
        assert first.memory_provider is not None
        assert first.memory_provider is second.memory_provider
    finally:
        first.shutdown()
        second.shutdown()


def test_in_memory_sessions_keep_their_own_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(tmp_path, monkeypatch, 'backend = "in_memory"')
    first = boot_agent()
    second = boot_agent()
    try:
        assert first.memory_provider is not second.memory_provider
    finally:
        first.shutdown()
        second.shutdown()
