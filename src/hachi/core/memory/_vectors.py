"""The vector side of the SQLite memory index, on ``sqlite-vec`` (ADR-0009).

:class:`VectorStore` keeps one vector per memory node in the same SQLite file as the
keyword index in ``_index.py``. It mirrors the nodes it's given: it embeds new
or changed text, drops vectors for nodes that are gone, and embeds everything again
when the model changes. Like the keyword index, it can always be rebuilt from the
``.og`` memory files, so a model or layout change drops the old tables instead of
migrating them. Each vector is marked as a session episode or not, so a search finds
episodes and facts apart.

``sqlite-vec`` is a SQLite extension, so the Python build must allow loading
extensions; :func:`vector_search_supported` checks that.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping
    from pathlib import Path

    from hachi.core.providers import Embedder

_REQUIRED_MODULES = ("sqlite_vec", "onnxruntime", "tokenizers", "numpy")

# Changing the vector tables' columns needs a new layout, which rebuilds them.
_LAYOUT = 2


def vector_packages_installed() -> bool:
    """Return True when the ``sqlite`` backend's packages, from the ``memory`` extra, exist."""
    return all(importlib.util.find_spec(name) is not None for name in _REQUIRED_MODULES)


def vector_search_supported() -> bool:
    """Return True when the ``sqlite`` backend's packages are installed and SQLite loads extensions.

    Some Python builds, such as the python.org installer for macOS, are compiled
    without extension loading.
    """
    return vector_packages_installed() and hasattr(sqlite3.Connection, "enable_load_extension")


@dataclass(frozen=True)
class VectorHit:
    """A memory node that is near a query vector.

    Attributes:
        node_id: The node's id in the keyword index.
        distance: The cosine distance to the query, from 0 (same direction) to 2.
    """

    node_id: str
    distance: float


def _text_hash(text: str, *, episode: bool) -> str:
    kind = "episode" if episode else "node"
    return hashlib.sha256(f"{kind}:{text}".encode()).hexdigest()


class VectorStore:
    """One embedding per memory node, searchable by cosine distance."""

    def __init__(self, db_path: Path, embedder: Embedder) -> None:
        """Open the vector tables in ``db_path``, creating them if needed.

        Args:
            db_path: The SQLite file the keyword index also uses.
            embedder: The model that turns text into vectors.
        """
        self._db_path = db_path
        self._embedder = embedder
        self._create_tables()

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        import sqlite_vec

        conn = sqlite3.connect(str(self._db_path), timeout=10)
        try:
            # The stdlib takes the flag only as a positional argument.
            conn.enable_load_extension(True)  # noqa: FBT003
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)  # noqa: FBT003
            with conn:
                yield conn
        finally:
            conn.close()

    def _create_tables(self) -> None:
        dimensions = int(self._embedder.dimensions)
        model = f"{self._embedder.name}:{dimensions}:{_LAYOUT}"
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mem_vector_meta"
                " (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            row = conn.execute("SELECT value FROM mem_vector_meta WHERE key = 'model'").fetchone()
            if row is not None and row[0] != model:
                conn.execute("DROP TABLE IF EXISTS mem_vectors")
                conn.execute("DROP TABLE IF EXISTS mem_vector_nodes")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mem_vector_nodes ("
                " rowid INTEGER PRIMARY KEY, node_id TEXT NOT NULL UNIQUE, text_hash TEXT NOT NULL)"
            )
            # DDL takes no parameters; the vector length is formatted in as an int.
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS mem_vectors USING vec0("
                f" embedding float[{dimensions}] distance_metric=cosine, episode integer)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO mem_vector_meta (key, value) VALUES ('model', ?)", (model,)
            )

    def sync(self, texts: Mapping[str, str], episodes: Collection[str] = ()) -> int:
        """Make the stored vectors match ``texts``.

        Another session may sync the same file at the same time; a node it has
        already added is skipped.

        Args:
            texts: The text to embed for each node id.
            episodes: The ids in ``texts`` that are session episodes.

        Returns:
            How many texts were embedded.
        """
        import sqlite_vec

        wanted = {
            node_id: _text_hash(text, episode=node_id in episodes)
            for node_id, text in texts.items()
        }
        with self._connect() as conn:
            stored = {
                node_id: (rowid, digest)
                for rowid, node_id, digest in conn.execute(
                    "SELECT rowid, node_id, text_hash FROM mem_vector_nodes"
                )
            }
            stale = [(r,) for n, (r, d) in stored.items() if wanted.get(n) != d]
            conn.executemany("DELETE FROM mem_vectors WHERE rowid = ?", stale)
            conn.executemany("DELETE FROM mem_vector_nodes WHERE rowid = ?", stale)
        missing = [n for n, d in wanted.items() if stored.get(n, (None, None))[1] != d]
        if not missing:
            return 0
        vectors = self._embedder.embed([texts[node_id] for node_id in missing])
        with self._connect() as conn:
            for node_id, vector in zip(missing, vectors, strict=True):
                cursor = conn.execute(
                    "INSERT INTO mem_vector_nodes (node_id, text_hash) VALUES (?, ?)"
                    " ON CONFLICT (node_id) DO NOTHING",
                    (node_id, wanted[node_id]),
                )
                if cursor.rowcount:
                    conn.execute(
                        "INSERT INTO mem_vectors (rowid, embedding, episode) VALUES (?, ?, ?)",
                        (
                            cursor.lastrowid,
                            sqlite_vec.serialize_float32(vector),
                            int(node_id in episodes),
                        ),
                    )
        return len(missing)

    def search(self, query: str, top_k: int = 5, *, episodes: bool = False) -> list[VectorHit]:
        """Find the nodes nearest to ``query``.

        Args:
            query: The text to search for.
            top_k: The most results to return.
            episodes: Search only the session episodes; otherwise every node but them.

        Returns:
            The nearest nodes, closest first.
        """
        import sqlite_vec

        if not query.strip() or top_k <= 0:
            return []
        vector = self._embedder.embed([query])[0]
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT n.node_id, knn.distance FROM"
                " (SELECT rowid, distance FROM mem_vectors"
                " WHERE embedding MATCH ? AND k = ? AND episode = ?) AS knn"
                " JOIN mem_vector_nodes AS n ON n.rowid = knn.rowid ORDER BY knn.distance",
                (sqlite_vec.serialize_float32(vector), top_k, int(episodes)),
            ).fetchall()
        return [VectorHit(node_id=node_id, distance=float(distance)) for node_id, distance in rows]
