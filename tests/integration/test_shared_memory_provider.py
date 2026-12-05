"""Sessions in one process share the memory backend ProcessSharedServices opens.

Each test boots real sessions from a real ``settings.toml`` in Hachi folders of its own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import hachi.core.config_loader
import hachi.core.memory._backends
import hachi.core.memory._vault
import hachi.core.paths
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.paths import HachiPaths
from hachi.gateway.orchestrator import boot_agent


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: str) -> HachiPaths:
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (
        hachi.core.paths,
        hachi.core.config_loader,
        hachi.core.memory._backends,
        hachi.core.memory._vault,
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


def test_the_vault_gets_the_recall_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-154: the shared vault was built with the defaults, not the [memory] settings."""
    pytest.importorskip("chromadb")
    _configure(
        tmp_path,
        monkeypatch,
        'backend = "chroma"\nrecall_distance_max = 0.2\ncore_memory_max_entries = 7',
    )
    session = boot_agent()
    try:
        vault = session.vault
        assert vault is not None
        # The vault keeps the settings it was built with on these attributes.
        assert (vault._recall_distance_max, vault._core_memory_max_entries) == (0.2, 7)
    finally:
        session.shutdown()


def test_the_vault_with_the_graph_on_finds_facts_in_the_memory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("chromadb")
    from hachi.core.memory import MemoryWriter

    paths = _configure(tmp_path, monkeypatch, 'backend = "chroma"\ngraph = true')
    MemoryWriter(memory_dir=paths.memory_dir).write_fact("Deploys go out on Thursdays.")
    session = boot_agent()
    try:
        recalled = [s.content for s in session.query_memory_recall("deploys Thursdays")]
    finally:
        session.shutdown()

    assert recalled == ["Deploys go out on Thursdays."]
