"""MemoryRecords: what the file backends keep outside the memory files.

The writes the memory guard blocked go here, in their own SQLite file next to
``sessions.db``. Nothing here is written to the ``.og`` memory files or their
search index, so blocked content can't be recalled, and the records survive a
rebuild of the index (ADR-0009).
"""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quarantine (
    id          TEXT PRIMARY KEY,
    content     TEXT NOT NULL,
    category    TEXT NOT NULL,
    threat_id   TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class QuarantinedWrite:
    """A write the memory guard blocked.

    Attributes:
        id: The record's id.
        content: The text that was refused, as it was written.
        category: What it would have been, such as ``preference`` or ``episode``.
        threat_id: The threat the guard found.
        created_at: When it was refused, as an ISO 8601 time.
    """

    id: str
    content: str
    category: str
    threat_id: str
    created_at: str


class MemoryRecords:
    """A SQLite store for the writes the memory guard blocked on the file backends."""

    def __init__(self, db_path: Path) -> None:
        """Open the store, creating the file and its tables if needed.

        Args:
            db_path: The SQLite file, such as ``HachiPaths.memory_records_db``.
        """
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def quarantine(self, content: str, category: str, threat_id: str) -> str:
        """Keep a write the memory guard blocked.

        Args:
            content: The text that was refused.
            category: What it would have been.
            threat_id: The threat the guard found.

        Returns:
            The record's id.
        """
        record_id = f"quarantine-{uuid.uuid4().hex[:16]}"
        created_at = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO quarantine (id, content, category, threat_id, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (record_id, content, category, threat_id, created_at),
            )
        return record_id

    def read_quarantine(self, limit: int) -> list[QuarantinedWrite]:
        """Return the blocked writes, newest first.

        Args:
            limit: The most records to return.

        Returns:
            The records.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, content, category, threat_id, created_at FROM quarantine"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [QuarantinedWrite(*row) for row in rows]
