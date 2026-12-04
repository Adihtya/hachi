"""The local MiniLM model gives the same vectors as ChromaDB's (ADR-0009).

This downloads both models, about 90 MB each, so it runs only when
``HACHI_TEST_DOWNLOADS=1``. The ``sqlite-vec`` CI job sets it on Linux, macOS,
and Windows.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hachi.core.memory_embeddings import MiniLMEmbedder

pytestmark = pytest.mark.skipif(
    os.environ.get("HACHI_TEST_DOWNLOADS") != "1",
    reason="downloads the embedding models; set HACHI_TEST_DOWNLOADS=1 to run it",
)


def test_minilm_gives_the_same_vectors_as_chromadb(tmp_path: Path) -> None:
    """Facts stored by the chroma backend compare directly with the sqlite backend's."""
    np = pytest.importorskip("numpy")
    functions = pytest.importorskip("chromadb.utils.embedding_functions")
    texts = [
        "The user prefers Neovim as their code editor.",
        "Which text tool does the user write software in?",
        "Deploys go out on Thursdays after the team sync.",
    ]
    ours = np.array(MiniLMEmbedder(tmp_path).embed(texts))
    chroma = np.array(functions.DefaultEmbeddingFunction()(texts))
    assert ours.shape == (3, 384)
    assert (ours * chroma).sum(axis=1).min() > 0.9999
