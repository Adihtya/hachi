"""MemoryIndex: the read side of memory, an FTS5 index over memory/*.og files.

Provides BM25-scored symbolic retrieval over the user's personal memory graph
(profile.og, agent.og, projects/*.og, people/*.og, journal/*.og). Results are
merged with existing Chroma semantic recall via Reciprocal Rank Fusion (RRF)
when ``memory.graph=true`` is set in config.

The index moves no data. Existing Chroma collections are unchanged; the
MemoryIndex only reads from ``memory/*.og`` files.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)

_FTS5_SCHEMA = """
CREATE TABLE IF NOT EXISTS mem_nodes (
    node_id     TEXT PRIMARY KEY,
    file_stem   TEXT NOT NULL,
    node_type   TEXT NOT NULL DEFAULT 'fact',
    name        TEXT NOT NULL,
    keywords    TEXT NOT NULL DEFAULT '',
    dense       TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mem_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5(
    node_id,
    text,
    tokenize='porter ascii'
);
"""


class MemoryIndex:
    """SQLite FTS5 index over the ``memory/`` OG graph files.

    Usage::

        idx = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
        idx.refresh()                          # scan & index all memory/*.og files
        results = idx.search("database migration", top_k=5)

    Results have the same shape as ``MemoryVault.semantic_search()`` so they can
    be merged by ``_rrf_merge``.
    """

    def __init__(
        self,
        memory_dir: Path,
        db_path: Path,
    ) -> None:
        self._memory_dir = memory_dir
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self._db_path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_FTS5_SCHEMA)

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    def refresh(self) -> int:
        """Re-scan the memory dir and rebuild the FTS5 index. Returns node count."""
        og_files = list(self._memory_dir.rglob("*.og"))
        if og_files:
            try:
                from hachi.og_engine.parser import parse_og_file
            except ImportError:
                logger.warning("MemoryIndex: og_engine parser not available; index is empty")
                return 0

        refreshed_at = datetime.now(UTC).isoformat()
        nodes: list[dict[str, str]] = []
        for og_file in og_files:
            rel = og_file.relative_to(self._memory_dir)
            file_stem = rel.stem  # e.g. "profile" from "profile.og"
            try:
                parsed = parse_og_file(str(og_file))
                written = _node_write_times(og_file.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.debug("MemoryIndex: skipping %s: %s", og_file, exc)
                continue

            for node in parsed.nodes:
                # The same id on every OS, so it reads as a URL path (BB-144).
                node_id = f"{rel.with_suffix('').as_posix()}:{node.name}"
                kw_text = " ".join(node.keywords)
                searchable = f"{node.name} {kw_text} {node.dense}".strip()
                nodes.append(
                    {
                        "node_id": node_id,
                        "file_stem": file_stem,
                        "node_type": node.role or "fact",
                        "name": node.name,
                        "keywords": kw_text,
                        "dense": node.dense or "",
                        "updated_at": written.get(node.name, refreshed_at),
                        "searchable": searchable,
                    }
                )

        with self._conn() as conn:
            conn.execute("DELETE FROM mem_fts")
            conn.execute("DELETE FROM mem_nodes")
            conn.execute(
                "INSERT OR REPLACE INTO mem_meta (key, value) VALUES ('refreshed_at', ?)",
                (refreshed_at,),
            )
            if nodes:
                conn.executemany(
                    "INSERT OR REPLACE INTO mem_nodes"
                    " (node_id, file_stem, node_type, name, keywords, dense, updated_at)"
                    " VALUES (:node_id, :file_stem, :node_type,"
                    " :name, :keywords, :dense, :updated_at)",
                    nodes,
                )
                conn.executemany(
                    "INSERT INTO mem_fts (node_id, text) VALUES (:node_id, :searchable)",
                    nodes,
                )

        logger.debug("MemoryIndex: indexed %d nodes from %d files", len(nodes), len(og_files))
        return len(nodes)

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        file_name: str | None = None,
        episodes: bool = False,
    ) -> list[dict[str, Any]]:
        """BM25-ranked search over memory nodes.

        Args:
            query: The text to search for.
            top_k: The most results to return.
            file_name: Only search one top-level memory file, such as ``profile``.
            episodes: Search only the session episodes; otherwise every node but them.

        Returns:
            Dicts compatible with ``MemoryVault.semantic_search()`` results:
            ``{id, content, raw_content, category, timestamp}``.
        """
        if not query.strip():
            return []

        safe_query = _match_expression(query)
        if not safe_query:
            return []

        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """
                    SELECT n.node_id, n.node_type, n.dense, n.name
                    FROM mem_fts AS f
                    JOIN mem_nodes n ON n.node_id = f.node_id
                    WHERE mem_fts MATCH ? AND (? IS NULL OR n.node_id LIKE ?)
                    AND (n.node_type = 'episode') = ?
                    ORDER BY bm25(mem_fts)
                    LIMIT ?
                    """,
                    (safe_query, file_name, f"{file_name}:%", episodes, top_k),
                ).fetchall()
        except sqlite3.OperationalError as exc:
            logger.debug("MemoryIndex search error (%s): %s", query, exc)
            return []

        return [_result(row) for row in rows]

    @property
    def db_path(self) -> Path:
        """The SQLite file that holds the index."""
        return self._db_path

    def read_refresh_time(self) -> str:
        """Return when the index was last rebuilt, or an empty string if it never was."""
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM mem_meta WHERE key = 'refreshed_at'").fetchone()
            return str(row[0]) if row else ""

    def read_file_nodes(self, file_name: str, limit: int) -> list[dict[str, str]]:
        """Return the newest nodes of one top-level memory file, such as ``profile``.

        Args:
            file_name: The file's name without ``.og``; files in subfolders don't match.
            limit: The most nodes to return.

        Returns:
            Nodes shaped like search results, newest first.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name FROM mem_nodes"
                " WHERE node_id LIKE ? ORDER BY updated_at DESC LIMIT ?",
                (f"{file_name}:%", limit),
            ).fetchall()
        return [_result(row) for row in rows]

    def read_recent_facts(self, limit: int) -> list[dict[str, str]]:
        """Return the newest fact and task nodes, outside the profile and agent files.

        Args:
            limit: The most nodes to return.

        Returns:
            Nodes shaped like search results, newest first.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name FROM mem_nodes"
                " WHERE node_type IN ('fact', 'task')"
                " AND node_id NOT LIKE 'profile:%' AND node_id NOT LIKE 'agent:%'"
                " ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_result(row) for row in rows]

    def count_facts(self) -> int:
        """Return how many fact and task nodes there are outside the profile and agent files."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM mem_nodes WHERE node_type IN ('fact', 'task')"
                " AND node_id NOT LIKE 'profile:%' AND node_id NOT LIKE 'agent:%'"
            ).fetchone()
        return int(row[0])

    def read_node_texts(self) -> dict[str, str]:
        """Return each node's text, the fact itself or else its name, by node id."""
        with self._conn() as conn:
            rows = conn.execute("SELECT node_id, dense, name FROM mem_nodes").fetchall()
        return {row["node_id"]: row["dense"] or row["name"] for row in rows}

    def read_episode_ids(self) -> set[str]:
        """Return the ids of the session episode nodes."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id FROM mem_nodes WHERE node_type = 'episode'"
            ).fetchall()
        return {row["node_id"] for row in rows}

    def read_nodes(self, node_ids: Sequence[str]) -> list[dict[str, str]]:
        """Return the nodes with these ids, shaped like search results and in the same order.

        Args:
            node_ids: The ids to look up; ids that aren't indexed are skipped.

        Returns:
            One result per indexed id.
        """
        if not node_ids:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name FROM mem_nodes"
                " WHERE node_id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(node_ids)),),
            ).fetchall()
        found = {row["node_id"]: _result(row) for row in rows}
        return [found[node_id] for node_id in node_ids if node_id in found]

    @property
    def node_count(self) -> int:
        """Number of indexed memory nodes."""
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM mem_nodes").fetchone()
            return int(row[0]) if row else 0


# Words too common to tell facts apart. A query made only of these finds nothing.
_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "should",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)
_WORD = re.compile(r"[A-Za-z0-9]+")


_NODE_HEADER = re.compile(r"^::node\[([^\]]+)\]", re.MULTILINE)
_UPDATED = re.compile(r"->\[:updated=([^\]]+)\]")


def _node_write_times(text: str) -> dict[str, str]:
    """Map each node in an ``.og`` file to the ``updated`` time MemoryWriter stamped on it.

    The ``.og`` parser keeps no edge attributes, so the times are read from the text.
    """
    headers = list(_NODE_HEADER.finditer(text))
    times: dict[str, str] = {}
    for header, following in zip(headers, [*headers[1:], None], strict=True):
        block = text[header.end() : following.start() if following else len(text)]
        updated = _UPDATED.search(block)
        if updated:
            times[header.group(1)] = updated.group(1).strip()
    return times


def _result(row: sqlite3.Row) -> dict[str, str]:
    """Shape an indexed node like a ``MemoryVault.semantic_search()`` result."""
    return {
        "id": row["node_id"],
        "content": row["dense"] or row["name"],
        "raw_content": row["dense"] or row["name"],
        "category": row["node_type"],
        "timestamp": "",
    }


def _match_expression(query: str) -> str:
    """Build an FTS5 MATCH expression that finds facts sharing any meaningful word.

    FTS5 treats words separated by spaces as AND, so a question would need every
    word, including "what" and "the", in one fact (BB-137). Quoting each remaining
    word and joining them with OR matches any of them, and BM25 ranks the facts that
    share more and rarer words first. The porter tokenizer stems both sides.

    Args:
        query: The text to search for.

    Returns:
        The MATCH expression, or an empty string when no meaningful word is left.
    """
    words = (w.lower() for w in _WORD.findall(_sanitize_fts5(query)))
    terms = [w for w in dict.fromkeys(words) if w not in _STOPWORDS]
    if not terms:
        return ""
    return "text : (" + " OR ".join(f'"{t}"' for t in terms) + ")"


def _sanitize_fts5(query: str) -> str:
    """Strip FTS5 operator characters that would cause a syntax error."""
    # Remove characters that break FTS5 MATCH syntax
    unsafe = set("\"'()*^~:")
    cleaned = "".join(c for c in query if c not in unsafe)
    # Collapse whitespace and strip
    return " ".join(cleaned.split())


# ---------------------------------------------------------------------------
# RRF merge utility
# ---------------------------------------------------------------------------

_RRF_K = 60


def rrf_merge(
    list_a: list[dict[str, Any]],
    list_b: list[dict[str, Any]],
    top_k: int,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion of two ranked result lists.

    Both lists contain dicts with an ``id`` field. The merged list keeps at most
    ``top_k`` results, ranked by combined RRF score (higher = more relevant).
    """
    scores: dict[str, float] = {}
    all_results: dict[str, dict[str, Any]] = {}

    for rank, item in enumerate(list_a):
        iid = item["id"]
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (_RRF_K + rank + 1)
        all_results[iid] = item

    for rank, item in enumerate(list_b):
        iid = item["id"]
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (_RRF_K + rank + 1)
        all_results.setdefault(iid, item)

    merged = sorted(all_results.values(), key=lambda r: scores[r["id"]], reverse=True)
    return merged[:top_k]
