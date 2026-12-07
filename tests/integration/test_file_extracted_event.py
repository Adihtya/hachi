"""A file uploaded in a session is extracted, and the session's bus hears about it.

Each test boots a real session from a real ``settings.toml`` in Hachi folders of its
own.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

import hachi.core.config._loader
import hachi.core.config._paths
import hachi.core.memory._backends
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.config import HachiPaths
from hachi.core.events import FILE_EXTRACTED, RuntimeEvent
from hachi.core.storage import FileMetaStore, FilePipeline, LocalStorageProvider, NoOpScanner
from hachi.gateway.orchestrator import boot_agent
from hachi.gateway.shared_services import ProcessSharedServices


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HachiPaths:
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
    paths.global_config_toml.write_text('[memory]\nbackend = "fts5_only"\n', encoding="utf-8")
    return paths


def test_an_extracted_file_is_announced_on_the_session_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-158: file.extracted went to a new bus with no subscribers."""
    paths = _configure(tmp_path, monkeypatch)
    session = boot_agent()
    try:
        shared = ProcessSharedServices.instance()
        assert shared is not None
        bus = shared.event_bus
        assert bus is not None
        heard: list[RuntimeEvent] = []
        bus.subscribe(FILE_EXTRACTED, heard.append, mode="sync", name="test-file-extracted")
        pipeline = FilePipeline(
            meta_store=FileMetaStore(paths.files_db),
            storage=LocalStorageProvider(paths.blobs_dir),
            scanner=NoOpScanner(),
            event_bus=bus,
        )

        meta = pipeline.ingest(
            "notes.txt", "text/plain", io.BytesIO(b"Deploys go out on Thursdays.")
        )
    finally:
        session.shutdown()

    assert [event.payload["file_id"] for event in heard] == [meta.file_id]
