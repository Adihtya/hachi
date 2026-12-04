"""Background jobs build the memory services the configured backend uses."""

from __future__ import annotations

from pathlib import Path

import pytest

import hachi.core.config_loader
import hachi.core.memory._vault
import hachi.core.paths
from hachi.core.paths import HachiPaths
from hachi.core.runtime.job_handlers import build_job_context


def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (hachi.core.paths, hachi.core.config_loader, hachi.core.memory._vault):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: paths)
    paths.config_dir.mkdir(parents=True)
    paths.global_config_toml.write_text(f'[memory]\nbackend = "{backend}"\n', encoding="utf-8")


@pytest.mark.parametrize("backend", ["sqlite", "fts5_only"])
def test_extraction_writes_only_the_memory_files_on_other_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """BB-141: extraction built a ChromaDB vault whatever backend was configured."""
    pytest.importorskip("chromadb")
    _configure(tmp_path, monkeypatch, backend)
    context = build_job_context({"typed": True})
    assert context.vault is None
    assert context.memory_writer is not None


def test_extraction_uses_the_vault_on_the_chroma_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("chromadb")
    _configure(tmp_path, monkeypatch, "chroma")
    context = build_job_context({"typed": True})
    try:
        assert context.vault is not None
    finally:
        context.vault.close()
