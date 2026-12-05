"""MemoryRecords: what the file backends keep outside the memory files.

The writes the memory guard blocked and the log of delegated tasks go here, in
their own SQLite file next to ``sessions.db``. Nothing here is written to the
``.og`` memory files or their search index, so blocked content can't be recalled,
and the records survive a rebuild of the index (ADR-0009).
"""

from __future__ import annotations

import sqlite3
import time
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

CREATE TABLE IF NOT EXISTS delegations (
    id                TEXT PRIMARY KEY,
    role              TEXT NOT NULL,
    task              TEXT NOT NULL,
    status            TEXT NOT NULL,
    summary           TEXT NOT NULL,
    duration_seconds  REAL NOT NULL,
    iterations        INTEGER NOT NULL,
    tokens            INTEGER NOT NULL,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""

# The longest task and result a logged delegation's text shows, as the vault stores it.
_TASK_SHOWN = 300
_RESULT_SHOWN = 500


def delegation_text(role: str, status: str, task: str, summary: str) -> str:
    """Return how a logged delegation reads: its role, status, task, and result."""
    return f"[{role}] [{status}] {task[:_TASK_SHOWN]}\nResult: {summary[:_RESULT_SHOWN]}"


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


@dataclass(frozen=True)
class Delegation:
    """A task a sub-agent ran, to log when it ends.

    Attributes:
        role: The sub-agent's role, such as ``coder``.
        task: The task it was given.
        status: How it ended: ``success``, ``error``, or ``timeout``.
        summary: The sub-agent's report.
        duration_seconds: How long it ran.
        iterations: How many model turns it took.
        tokens: About how many tokens it used.
    """

    role: str
    task: str
    status: str
    summary: str
    duration_seconds: float = 0.0
    iterations: int = 0
    tokens: int = 0


@dataclass(frozen=True)
class LoggedDelegation:
    """A delegation as the log returns it.

    Attributes:
        id: The log entry's id.
        role: The sub-agent's role.
        status: How it ended.
        text: Its role, status, task, and result, as :func:`delegation_text` writes them.
        duration_seconds: How long it ran.
        iterations: How many model turns it took.
    """

    id: str
    role: str
    status: str
    text: str
    duration_seconds: float
    iterations: int


class MemoryRecords:
    """A SQLite store for the blocked writes and the delegation log of the file backends."""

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
        self.import_quarantined(
            QuarantinedWrite(record_id, content, category, threat_id, created_at)
        )
        return record_id

    def import_quarantined(self, write: QuarantinedWrite) -> bool:
        """Keep a blocked write from another store, such as the vault, under its own id.

        Args:
            write: The blocked write, with its id and the time it was refused.

        Returns:
            True when it was added; False when a record with its id is already kept.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO quarantine (id, content, category, threat_id, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (write.id, write.content, write.category, write.threat_id, write.created_at),
            )
        return cursor.rowcount == 1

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

    def read_meta(self, key: str) -> str | None:
        """Return a value the store keeps about itself, such as when a vault was copied."""
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else None

    def write_meta(self, key: str, value: str) -> None:
        """Keep a value about the store, replacing the one under ``key``."""
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def claim(self, key: str, stale_after_seconds: float) -> bool:
        """Take a claim that only one process holds, such as the right to copy the vault.

        Args:
            key: The claim's name.
            stale_after_seconds: How long another process's claim holds before it's
                taken as abandoned.

        Returns:
            True when this process now holds the claim.
        """
        now = time.time()
        with self._connect() as conn:
            # Taking the write lock first makes the read and the write one step.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            if row is not None and now - float(row[0]) < stale_after_seconds:
                return False
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(now)))
        return True

    def release(self, key: str) -> None:
        """Give up a claim, so another process can take it."""
        with self._connect() as conn:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def count_quarantine(self) -> int:
        """Return how many blocked writes are kept."""
        return self._count("quarantine")

    def count_delegations(self) -> int:
        """Return how many delegations are logged."""
        return self._count("delegations")

    def _count(self, table: str) -> int:
        with self._connect() as conn:
            # The table name is one of this module's own, never input.
            row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
        return int(row[0])

    def log_delegation(self, delegation: Delegation) -> str:
        """Log a delegated task that ended.

        Args:
            delegation: The task and how it ended.

        Returns:
            The log entry's id.
        """
        entry_id = f"delegation-{uuid.uuid4().hex[:16]}"
        self.import_delegation(entry_id, delegation, datetime.now(UTC).isoformat())
        return entry_id

    def import_delegation(self, entry_id: str, delegation: Delegation, created_at: str) -> bool:
        """Log a delegation from another store, such as the vault, under its own id.

        Args:
            entry_id: The entry's id.
            delegation: The task and how it ended.
            created_at: When it was logged, as an ISO 8601 time.

        Returns:
            True when it was added; False when an entry with its id is already kept.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO delegations (id, role, task, status, summary,"
                " duration_seconds, iterations, tokens, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entry_id,
                    delegation.role,
                    delegation.task,
                    delegation.status,
                    delegation.summary,
                    delegation.duration_seconds,
                    delegation.iterations,
                    delegation.tokens,
                    created_at,
                ),
            )
        return cursor.rowcount == 1

    def read_delegations(self, limit: int) -> list[LoggedDelegation]:
        """Return the logged delegations, newest first.

        Args:
            limit: The most entries to return.

        Returns:
            The entries.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, task, status, summary, duration_seconds, iterations"
                " FROM delegations ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            LoggedDelegation(
                id=entry_id,
                role=role,
                status=status,
                text=delegation_text(role, status, task, summary),
                duration_seconds=duration,
                iterations=iterations,
            )
            for entry_id, role, task, status, summary, duration, iterations in rows
        ]
