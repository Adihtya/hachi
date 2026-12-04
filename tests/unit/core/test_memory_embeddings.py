"""The local embedding model's download for the sqlite memory backend (ADR-0009)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core import memory_embeddings
from hachi.core.memory_embeddings import EmbeddingError, download_minilm


class _Response:
    """Stands in for an httpx streaming response, so no test reaches the network."""

    def __init__(self, body: bytes = b"", error: httpx.HTTPError | None = None) -> None:
        self._body = body
        self._error = error

    def __enter__(self) -> _Response:
        if self._error is not None:
            raise self._error
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self) -> Iterator[bytes]:
        yield self._body


def test_download_rejects_a_file_that_does_not_match_its_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        memory_embeddings.httpx, "stream", lambda *a, **k: _Response(b"not the model")
    )
    with pytest.raises(EmbeddingError, match="SHA-256"):
        download_minilm(tmp_path)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_download_reports_a_network_failure_as_an_embedding_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offline = httpx.ConnectError("no route to host")
    monkeypatch.setattr(memory_embeddings.httpx, "stream", lambda *a, **k: _Response(error=offline))
    with pytest.raises(EmbeddingError, match="no route to host"):
        download_minilm(tmp_path)
