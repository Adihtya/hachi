"""VectorStore keeps one sqlite-vec vector per memory node (ADR-0009)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from hachi.core.memory_vectors import VectorStore, vector_search_supported
from hachi.core.testing import FixedEmbedder

EDITOR = "The user prefers Neovim as their code editor."
BILLING = "The billing service is deployed to AWS us-east-1."
REWORDED = "Which program does the person change source files in?"


pytestmark = pytest.mark.skipif(
    not vector_search_supported(),
    reason="needs sqlite-vec and a Python whose sqlite3 can load extensions",
)


def _unit(*values: float) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


def _embedder(**kwargs: Any) -> FixedEmbedder:
    """Vectors where the reworded question lands next to the editor fact."""
    vectors = {EDITOR: _unit(1, 0, 0), BILLING: _unit(0, 1, 0), REWORDED: _unit(0.95, 0.05, 0)}
    return FixedEmbedder(vectors, default=_unit(0, 0, 1), **kwargs)


def test_sync_embeds_only_new_or_changed_text(tmp_path: Path) -> None:
    store = VectorStore(tmp_path / "index.db", _embedder())
    assert store.sync({"editor": EDITOR, "billing": BILLING}) == 2
    assert store.sync({"editor": EDITOR, "billing": BILLING}) == 0
    assert store.sync({"editor": REWORDED}) == 1
    assert [hit.node_id for hit in store.search(EDITOR, top_k=5)] == ["editor"]


def test_search_ranks_by_cosine_distance(tmp_path: Path) -> None:
    store = VectorStore(tmp_path / "index.db", _embedder())
    store.sync({"editor": EDITOR, "billing": BILLING})
    hits = store.search(EDITOR, top_k=2)
    assert [hit.node_id for hit in hits] == ["editor", "billing"]
    assert hits[0].distance == pytest.approx(0.0, abs=1e-6)
    assert hits[1].distance == pytest.approx(1.0, abs=1e-6)


def test_a_new_model_embeds_everything_again(tmp_path: Path) -> None:
    VectorStore(tmp_path / "index.db", _embedder()).sync({"editor": EDITOR})
    other = _embedder(name="other-model")
    assert VectorStore(tmp_path / "index.db", other).sync({"editor": EDITOR}) == 1


def test_two_stores_syncing_at_once_keep_one_vector_per_node(tmp_path: Path) -> None:
    db = tmp_path / "index.db"
    texts = {"editor": EDITOR, "billing": BILLING}
    # The second store syncs while the first is embedding, after the first has read
    # which nodes are stored and before it inserts them.
    first = VectorStore(
        db, _embedder(before_embed=lambda: VectorStore(db, _embedder()).sync(texts))
    )
    first.sync(texts)
    assert sorted(hit.node_id for hit in first.search(EDITOR, top_k=5)) == ["billing", "editor"]
    assert first.sync(texts) == 0
