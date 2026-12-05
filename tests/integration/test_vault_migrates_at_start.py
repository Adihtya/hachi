"""A ChromaDB vault reaches the memory files the first time a file backend starts (ADR-0009).

The gateway boots a real session from a real ``settings.toml`` in Hachi folders of its
own, on ``fts5_only`` so it runs without the embedding model, with a vault already on
disk from before.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import hachi.cli.main
import hachi.core.config_loader
import hachi.core.memory._backends
import hachi.core.memory._vault
import hachi.core.paths
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.memory import MemoryRecords
from hachi.core.paths import HachiPaths
from hachi.gateway.fastapi_app import create_gateway_app

FACT = "The user prefers Neovim as their code editor."


def test_the_first_start_copies_the_vault_and_recall_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("chromadb")
    from hachi.core.memory import MemoryVault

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
        hachi.cli.main,
    ):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: paths)
    paths.config_dir.mkdir(parents=True)
    paths.global_config_toml.write_text('[memory]\nbackend = "fts5_only"\n', encoding="utf-8")
    # ChromaDB can't reopen a store in a process that closed it, so this vault stays
    # open while the session's start copies from it.
    vault = MemoryVault(brain_dir=str(paths.data_dir))
    try:
        vault.upsert_fact(FACT)
        runtime = hachi.cli.main._InProcessGatewayRuntime()
        app = create_gateway_app(hachi.cli.main._build_gateway_control_plane(runtime, runtime))
        with TestClient(app) as client:
            created = client.post(
                "/sessions",
                json={"client_id": "test", "surface": "test", "protocol_version": "1.0"},
            )
            assert created.status_code == 200, created.text
            client.headers["X-Test-Session"] = created.json()["session_id"]
            hits = client.get("/memory/recall", params={"query": "Neovim code editor"}).json()
            client.delete(f"/sessions/{created.json()['session_id']}")
    finally:
        vault.close()

    assert [hit["fact"] for hit in hits] == [FACT]
    assert MemoryRecords(paths.memory_records_db).read_meta("vault_migrated_at") is not None
