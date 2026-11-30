"""Persistent storage for QA test-run history.

This store is separate from RunStateStore: agent execution state and software
test execution history have different lifecycles and schemas.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from numbers import Real
from pathlib import Path
from typing import Any

from hachi.core.migrations import apply_migrations

_STATUS_ALIASES = {
    "success": "passed",
    "failure": "failed",
    "errored": "error",
    "todo": "pending",
}
_VALID_STATUSES = {
    "passed",
    "failed",
    "skipped",
    "error",
    "xfailed",
    "xpassed",
    "flaky",
    "cancelled",
    "pending",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_runs (
    run_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    branch TEXT,
    commit_sha TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    duration_ms REAL,
    total INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    collected INTEGER NOT NULL DEFAULT 0,
    deselected INTEGER NOT NULL DEFAULT 0,
    executed INTEGER NOT NULL DEFAULT 0,
    xfailed INTEGER NOT NULL DEFAULT 0,
    xpassed INTEGER NOT NULL DEFAULT 0,
    other_outcomes INTEGER NOT NULL DEFAULT 0,
    collection_errors INTEGER NOT NULL DEFAULT 0,
    collection_duration_ms REAL,
    execution_duration_ms REAL,
    test_duration_sum_ms REAL,
    avg_test_duration_ms REAL,
    median_test_duration_ms REAL,
    p95_test_duration_ms REAL,
    min_test_duration_ms REAL,
    max_test_duration_ms REAL,
    process_cpu_time_ms REAL,
    peak_memory_bytes INTEGER,
    warning_count INTEGER NOT NULL DEFAULT 0,
    schema_version INTEGER NOT NULL DEFAULT 2,
    exit_code INTEGER,
    environment TEXT,
    is_baseline INTEGER NOT NULL DEFAULT 0 CHECK (is_baseline IN (0, 1)),
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_qa_runs_completed
    ON qa_runs(completed_at DESC);
CREATE INDEX IF NOT EXISTS idx_qa_runs_source_completed
    ON qa_runs(source, completed_at DESC);
CREATE TABLE IF NOT EXISTS qa_test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    test_id TEXT NOT NULL,
    category TEXT,
    file_path TEXT,
    test_name TEXT,
    status TEXT NOT NULL,
    duration_ms REAL,
    failure_message TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id) REFERENCES qa_runs(run_id) ON DELETE CASCADE,
    UNIQUE (run_id, test_id)
);
CREATE INDEX IF NOT EXISTS idx_qa_results_run_status
    ON qa_test_results(run_id, status);
CREATE INDEX IF NOT EXISTS idx_qa_results_category
    ON qa_test_results(category);
CREATE TABLE IF NOT EXISTS qa_test_phases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    test_id TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    phase TEXT NOT NULL CHECK (phase IN ('setup', 'call', 'teardown')),
    outcome TEXT NOT NULL,
    duration_ms REAL,
    failure_message TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id) REFERENCES qa_runs(run_id) ON DELETE CASCADE,
    UNIQUE (run_id, test_id, attempt, phase)
);
CREATE INDEX IF NOT EXISTS idx_qa_phases_run_test
    ON qa_test_phases(run_id, test_id);
CREATE TABLE IF NOT EXISTS qa_run_warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    category TEXT NOT NULL,
    message TEXT NOT NULL,
    filename TEXT,
    lineno INTEGER,
    test_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id) REFERENCES qa_runs(run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_qa_warnings_run
    ON qa_run_warnings(run_id);
CREATE TABLE IF NOT EXISTS qa_run_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    value_numeric REAL,
    value_text TEXT,
    unit TEXT,
    dimensions_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id) REFERENCES qa_runs(run_id) ON DELETE CASCADE,
    CHECK ((value_numeric IS NOT NULL) OR (value_text IS NOT NULL)),
    UNIQUE (run_id, metric_name, dimensions_json)
);
CREATE INDEX IF NOT EXISTS idx_qa_metrics_run_name
    ON qa_run_metrics(run_id, metric_name);
CREATE TABLE IF NOT EXISTS qa_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _default_db_path() -> Path:
    """Use repository-local storage; never write into Hachi user state."""
    configured = os.environ.get("HACHI_QA_METRICS_DB")
    if configured:
        return Path(configured).expanduser()
    return Path.cwd() / ".qa" / "qa_runs.db"


def _required_text(record: Mapping[str, Any], field_name: str) -> str:
    value = record.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _optional_text(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None")
    return value.strip()


def _json_object(value: Any, field_name: str) -> str:
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a mapping")
    try:
        return json.dumps(dict(value), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{field_name} must contain finite JSON-serializable values"
        ) from exc


def _timestamp_utc(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty ISO-8601 timestamp")
    raw = value.strip()
    try:
        parsed = datetime.fromisoformat(
            raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        )
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return (
        parsed.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _duration_ms(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{field_name} must be a non-negative finite number or None")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{field_name} must be a non-negative finite number or None")
    return result


def _non_negative_int(value: Any, field_name: str, *, default: int = 0) -> int:
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _exit_code(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("exit_code must be an integer or None")
    return value


def _normalize_status(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("status must be a non-empty string")
    status = value.strip().lower()
    status = _STATUS_ALIASES.get(status, status)
    if status not in _VALID_STATUSES:
        raise ValueError(f"unsupported test status: {value}")
    return status


def _validate_summary_counts(
    total: int,
    passed: int,
    failed: int,
    skipped: int,
    errors: int,
    xfailed: int = 0,
    xpassed: int = 0,
    other_outcomes: int = 0,
) -> None:
    """Validate terminal test outcomes; collection and deselection are separate.

    ``total`` counts terminal test outcomes. It excludes deselected items and
    collection errors. Xfail/xpass and other terminal states are accounted for
    explicitly so they are not misreported as ordinary skips or failures.
    """
    accounted = passed + failed + skipped + errors + xfailed + xpassed + other_outcomes
    if total != accounted:
        raise ValueError(
            "total must equal passed + failed + skipped + errors + xfailed + "
            "xpassed + other_outcomes"
        )


class QARunStore:
    """Thread-safe SQLite store for QA runs and individual test results.

    Retention keeps the newest ``retention_limit`` non-baseline completed runs,
    plus every pinned baseline. Incomplete runs are retained until completed.
    """

    _initialization_lock = threading.Lock()

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        retention_limit: int = 10,
    ) -> None:
        if isinstance(retention_limit, bool) or not isinstance(retention_limit, int):
            raise ValueError("retention_limit must be a positive integer")
        if retention_limit < 1:
            raise ValueError("retention_limit must be a positive integer")
        self._db_path = Path(db_path) if db_path is not None else _default_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._retention_limit = retention_limit
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            timeout=10,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        # WAL mode changes the database journal and can contend when several
        # workers open a brand-new store simultaneously. Serialize initialization
        # within this process and retry brief cross-process lock contention.
        with self._initialization_lock:
            for attempt in range(5):
                try:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or attempt == 4:
                        self._conn.close()
                        raise
                    time.sleep(0.05 * (2**attempt))
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            apply_migrations(
                self._conn,
                "qa_runs",
                [
                    ("collected", "INTEGER NOT NULL DEFAULT 0"),
                    ("deselected", "INTEGER NOT NULL DEFAULT 0"),
                    ("executed", "INTEGER NOT NULL DEFAULT 0"),
                    ("xfailed", "INTEGER NOT NULL DEFAULT 0"),
                    ("xpassed", "INTEGER NOT NULL DEFAULT 0"),
                    ("other_outcomes", "INTEGER NOT NULL DEFAULT 0"),
                    ("collection_errors", "INTEGER NOT NULL DEFAULT 0"),
                    ("collection_duration_ms", "REAL"),
                    ("execution_duration_ms", "REAL"),
                    ("test_duration_sum_ms", "REAL"),
                    ("avg_test_duration_ms", "REAL"),
                    ("median_test_duration_ms", "REAL"),
                    ("p95_test_duration_ms", "REAL"),
                    ("min_test_duration_ms", "REAL"),
                    ("max_test_duration_ms", "REAL"),
                    ("process_cpu_time_ms", "REAL"),
                    ("peak_memory_bytes", "INTEGER"),
                    ("warning_count", "INTEGER NOT NULL DEFAULT 0"),
                    ("schema_version", "INTEGER NOT NULL DEFAULT 2"),
                ],
            )
            self._conn.execute(
                "INSERT INTO qa_schema_meta(key, value) VALUES('schema_version', '2') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            self._conn.commit()

    @staticmethod
    def _prepare_results(
        run_id: str,
        test_results: Iterable[Mapping[str, Any]],
    ) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = []
        for result in test_results:
            if not isinstance(result, Mapping):
                raise ValueError("each test result must be a mapping")
            test_id = _required_text(result, "test_id")
            status = _normalize_status(result.get("status"))
            rows.append(
                (
                    run_id,
                    test_id,
                    _optional_text(result.get("category"), "category"),
                    _optional_text(result.get("file_path"), "file_path"),
                    _optional_text(result.get("test_name"), "test_name"),
                    status,
                    _duration_ms(result.get("duration_ms"), "result duration_ms"),
                    _optional_text(result.get("failure_message"), "failure_message"),
                    _json_object(result.get("metadata"), "result metadata"),
                )
            )
        return rows

    def _insert_results_locked(self, rows: list[tuple[Any, ...]]) -> None:
        self._conn.executemany(
            """INSERT INTO qa_test_results (
                run_id, test_id, category, file_path, test_name,
                status, duration_ms, failure_message, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    @staticmethod
    def _prepare_phases(
        run_id: str, phase_results: Iterable[Mapping[str, Any]]
    ) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = []
        for phase_result in phase_results:
            if not isinstance(phase_result, Mapping):
                raise ValueError("each phase result must be a mapping")
            phase = _required_text(phase_result, "phase").lower()
            if phase not in {"setup", "call", "teardown"}:
                raise ValueError(f"unsupported test phase: {phase}")
            attempt = _non_negative_int(phase_result.get("attempt", 1), "attempt")
            if attempt < 1:
                raise ValueError("attempt must be a positive integer")
            rows.append(
                (
                    run_id,
                    _required_text(phase_result, "test_id"),
                    attempt,
                    phase,
                    _normalize_status(phase_result.get("outcome")),
                    _duration_ms(phase_result.get("duration_ms"), "phase duration_ms"),
                    _optional_text(
                        phase_result.get("failure_message"), "failure_message"
                    ),
                    _json_object(phase_result.get("metadata"), "phase metadata"),
                )
            )
        return rows

    @staticmethod
    def _prepare_warnings(
        run_id: str, warnings: Iterable[Mapping[str, Any]]
    ) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = []
        for warning in warnings:
            if not isinstance(warning, Mapping):
                raise ValueError("each warning must be a mapping")
            lineno = warning.get("lineno")
            if lineno is not None:
                lineno = _non_negative_int(lineno, "warning lineno")
            rows.append(
                (
                    run_id,
                    _required_text(warning, "category"),
                    _required_text(warning, "message"),
                    _optional_text(warning.get("filename"), "filename"),
                    lineno,
                    _optional_text(warning.get("test_id"), "test_id"),
                    _json_object(warning.get("metadata"), "warning metadata"),
                )
            )
        return rows

    @staticmethod
    def _prepare_metrics(
        run_id: str, metrics: Iterable[Mapping[str, Any]]
    ) -> list[tuple[Any, ...]]:
        rows: list[tuple[Any, ...]] = []
        for metric in metrics:
            if not isinstance(metric, Mapping):
                raise ValueError("each run metric must be a mapping")
            name = _required_text(metric, "metric_name")
            value = metric.get("value")
            numeric: float | None = None
            text_value: str | None = None
            if isinstance(value, bool) or not isinstance(value, (Real, str)):
                raise ValueError("metric value must be a finite number or string")
            if isinstance(value, Real):
                numeric = float(value)
                if not math.isfinite(numeric):
                    raise ValueError("numeric metric values must be finite")
            else:
                text_value = value
            rows.append(
                (
                    run_id,
                    name,
                    numeric,
                    text_value,
                    _optional_text(metric.get("unit"), "unit"),
                    _json_object(metric.get("dimensions"), "metric dimensions"),
                )
            )
        return rows

    def _insert_auxiliary_locked(
        self,
        phase_rows: list[tuple[Any, ...]],
        warning_rows: list[tuple[Any, ...]],
        metric_rows: list[tuple[Any, ...]],
    ) -> None:
        self._conn.executemany(
            """INSERT INTO qa_test_phases (
                run_id, test_id, attempt, phase, outcome, duration_ms,
                failure_message, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            phase_rows,
        )
        self._conn.executemany(
            """INSERT INTO qa_run_warnings (
                run_id, category, message, filename, lineno, test_id, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            warning_rows,
        )
        self._conn.executemany(
            """INSERT INTO qa_run_metrics (
                run_id, metric_name, value_numeric, value_text, unit, dimensions_json
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            metric_rows,
        )

    @staticmethod
    def _extended_run_values(run: Mapping[str, Any]) -> tuple[Any, ...]:
        integer_fields = (
            "collected", "deselected", "executed", "xfailed", "xpassed",
            "other_outcomes", "collection_errors",
        )
        integers = tuple(
            _non_negative_int(run.get(field), field) for field in integer_fields
        )
        duration_fields = (
            "collection_duration_ms", "execution_duration_ms",
            "test_duration_sum_ms", "avg_test_duration_ms",
            "median_test_duration_ms", "p95_test_duration_ms",
            "min_test_duration_ms", "max_test_duration_ms",
            "process_cpu_time_ms",
        )
        durations = tuple(
            _duration_ms(run.get(field), field) for field in duration_fields
        )
        peak_memory = run.get("peak_memory_bytes")
        if peak_memory is not None:
            peak_memory = _non_negative_int(peak_memory, "peak_memory_bytes")
        warning_count = _non_negative_int(run.get("warning_count"), "warning_count")
        return (*integers, *durations, warning_count, peak_memory, 2)

    def record_run(
        self,
        run: Mapping[str, Any],
        test_results: Iterable[Mapping[str, Any]] = (),
        *,
        phase_results: Iterable[Mapping[str, Any]] = (),
        warnings: Iterable[Mapping[str, Any]] = (),
        metrics: Iterable[Mapping[str, Any]] = (),
    ) -> None:
        """Insert a run, test results and measurements atomically.

        Required fields are ``run_id``, ``source`` and ``started_at``.
        A run with ``completed_at=None`` is considered in progress. Duplicate
        run IDs raise sqlite3.IntegrityError and never overwrite history.
        """
        if not isinstance(run, Mapping):
            raise ValueError("run must be a mapping")
        warnings = list(warnings)
        run_values = dict(run)
        if "warning_count" not in run_values:
            run_values["warning_count"] = len(warnings)
        run_id = _required_text(run, "run_id")
        source = _required_text(run, "source")
        started_at = _timestamp_utc(run.get("started_at"), "started_at")
        completed_raw = run.get("completed_at")
        completed_at = (
            _timestamp_utc(completed_raw, "completed_at")
            if completed_raw is not None
            else None
        )
        if completed_at is not None and completed_at < started_at:
            raise ValueError("completed_at cannot be earlier than started_at")

        duration = _duration_ms(run.get("duration_ms"), "duration_ms")
        total = _non_negative_int(run.get("total"), "total")
        passed = _non_negative_int(run.get("passed"), "passed")
        failed = _non_negative_int(run.get("failed"), "failed")
        skipped = _non_negative_int(run.get("skipped"), "skipped")
        errors = _non_negative_int(run.get("errors"), "errors")
        xfailed = _non_negative_int(run.get("xfailed"), "xfailed")
        xpassed = _non_negative_int(run.get("xpassed"), "xpassed")
        other_outcomes = _non_negative_int(run.get("other_outcomes"), "other_outcomes")
        if completed_at is not None:
            _validate_summary_counts(
                total, passed, failed, skipped, errors, xfailed, xpassed, other_outcomes
            )
        collected = _non_negative_int(run.get("collected"), "collected")
        deselected = _non_negative_int(run.get("deselected"), "deselected")
        executed = _non_negative_int(run.get("executed"), "executed")
        if collected or deselected or executed:
            if deselected > collected:
                raise ValueError("deselected cannot exceed collected")
            if executed > collected - deselected:
                raise ValueError("executed cannot exceed selected tests")
            if total > executed:
                raise ValueError("terminal outcomes cannot exceed executed tests")

        baseline = run.get("is_baseline", False)
        if not isinstance(baseline, bool):
            raise ValueError("is_baseline must be a boolean")

        summary = (
            run_id,
            source,
            _optional_text(run.get("branch"), "branch"),
            _optional_text(run.get("commit_sha"), "commit_sha"),
            started_at,
            completed_at,
            duration,
            total,
            passed,
            failed,
            skipped,
            errors,
            *self._extended_run_values(run_values),
            _exit_code(run.get("exit_code")),
            _optional_text(run.get("environment"), "environment"),
            int(baseline),
            _json_object(run.get("metadata"), "metadata"),
        )
        result_rows = self._prepare_results(run_id, test_results)
        phase_rows = self._prepare_phases(run_id, phase_results)
        warning_rows = self._prepare_warnings(run_id, warnings)
        metric_rows = self._prepare_metrics(run_id, metrics)

        with self._lock:
            try:
                self._conn.execute(
                    """INSERT INTO qa_runs (
                        run_id, source, branch, commit_sha, started_at,
                        completed_at, duration_ms, total, passed, failed,
                        skipped, errors, collected, deselected, executed, xfailed,
                        xpassed, other_outcomes, collection_errors,
                        collection_duration_ms, execution_duration_ms,
                        test_duration_sum_ms, avg_test_duration_ms,
                        median_test_duration_ms, p95_test_duration_ms,
                        min_test_duration_ms, max_test_duration_ms,
                        process_cpu_time_ms, warning_count, peak_memory_bytes,
                        schema_version, exit_code, environment, is_baseline,
                        metadata_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )""",
                    summary,
                )
                self._insert_results_locked(result_rows)
                self._insert_auxiliary_locked(phase_rows, warning_rows, metric_rows)
                if completed_at is not None:
                    self._apply_retention_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def complete_run(
        self,
        run_id: str,
        *,
        completed_at: str,
        duration_ms: Real,
        total: int,
        passed: int,
        failed: int,
        skipped: int = 0,
        errors: int = 0,
        xfailed: int = 0,
        xpassed: int = 0,
        other_outcomes: int = 0,
        exit_code: int | None = None,
        test_results: Iterable[Mapping[str, Any]] = (),
        summary: Mapping[str, Any] | None = None,
        phase_results: Iterable[Mapping[str, Any]] = (),
        warnings: Iterable[Mapping[str, Any]] = (),
        metrics: Iterable[Mapping[str, Any]] = (),
    ) -> None:
        """Finalize an existing incomplete run and optionally persist results.

        A missing run raises KeyError. A completed run cannot be finalized
        again; this prevents accidental mutation of historical records.
        """
        run_id = _required_text({"run_id": run_id}, "run_id")
        completed = _timestamp_utc(completed_at, "completed_at")
        duration = _duration_ms(duration_ms, "duration_ms")
        assert duration is not None
        total_count = _non_negative_int(total, "total")
        passed_count = _non_negative_int(passed, "passed")
        failed_count = _non_negative_int(failed, "failed")
        skipped_count = _non_negative_int(skipped, "skipped")
        error_count = _non_negative_int(errors, "errors")
        xfailed_count = _non_negative_int(xfailed, "xfailed")
        xpassed_count = _non_negative_int(xpassed, "xpassed")
        other_count = _non_negative_int(other_outcomes, "other_outcomes")
        _validate_summary_counts(
            total_count, passed_count, failed_count, skipped_count, error_count,
            xfailed_count, xpassed_count, other_count,
        )
        code = _exit_code(exit_code)
        if summary is not None and not isinstance(summary, Mapping):
            raise ValueError("summary must be a mapping or None")
        warnings = list(warnings)
        summary_values_dict = dict(summary or {})
        if "warning_count" not in summary_values_dict:
            summary_values_dict["warning_count"] = len(warnings)
        summary_values = self._extended_run_values(summary_values_dict)
        collected = summary_values[0]
        deselected = summary_values[1]
        executed = summary_values[2]
        if collected or deselected or executed:
            if deselected > collected:
                raise ValueError("deselected cannot exceed collected")
            if executed > collected - deselected:
                raise ValueError("executed cannot exceed selected tests")
            if total_count > executed:
                raise ValueError("terminal outcomes cannot exceed executed tests")
        result_rows = self._prepare_results(run_id, test_results)
        phase_rows = self._prepare_phases(run_id, phase_results)
        warning_rows = self._prepare_warnings(run_id, warnings)
        metric_rows = self._prepare_metrics(run_id, metrics)

        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT started_at, completed_at FROM qa_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"QA run not found: {run_id}")
                if row["completed_at"] is not None:
                    raise ValueError(f"QA run is already completed: {run_id}")
                if completed < row["started_at"]:
                    raise ValueError("completed_at cannot be earlier than started_at")

                self._conn.execute(
                    """UPDATE qa_runs SET
                        completed_at = ?, duration_ms = ?, total = ?, passed = ?,
                        failed = ?, skipped = ?, errors = ?, xfailed = ?,
                        xpassed = ?, other_outcomes = ?, collected = ?,
                        deselected = ?, executed = ?, collection_errors = ?,
                        collection_duration_ms = ?, execution_duration_ms = ?,
                        test_duration_sum_ms = ?, avg_test_duration_ms = ?,
                        median_test_duration_ms = ?, p95_test_duration_ms = ?,
                        min_test_duration_ms = ?, max_test_duration_ms = ?,
                        process_cpu_time_ms = ?, warning_count = ?,
                        peak_memory_bytes = ?, schema_version = 2, exit_code = ?
                    WHERE run_id = ?""",
                    (
                        completed, duration, total_count, passed_count,
                        failed_count, skipped_count, error_count, xfailed_count,
                        xpassed_count, other_count,
                        *summary_values[:3], summary_values[6],
                        *summary_values[7:16], summary_values[16],
                        summary_values[17], code, run_id,
                    ),
                )
                self._insert_results_locked(result_rows)
                self._insert_auxiliary_locked(phase_rows, warning_rows, metric_rows)
                self._apply_retention_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _apply_retention_locked(self) -> None:
        """Keep the newest completed non-baselines plus all pinned baselines."""
        stale = self._conn.execute(
            """SELECT run_id FROM qa_runs
               WHERE completed_at IS NOT NULL AND is_baseline = 0
               ORDER BY completed_at DESC, rowid DESC
               LIMIT -1 OFFSET ?""",
            (self._retention_limit,),
        ).fetchall()
        if stale:
            self._conn.executemany(
                "DELETE FROM qa_runs WHERE run_id = ?",
                [(row["run_id"],) for row in stale],
            )

    def delete_runs(self, run_ids: Iterable[str]) -> set[str]:
        """Delete selected non-baseline runs and their dependent records atomically."""
        requested = set()
        for run_id in run_ids:
            if not isinstance(run_id, str) or not run_id.strip():
                raise ValueError("run_ids must contain non-empty strings")
            requested.add(run_id.strip())

        if not requested:
            return set()

        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                placeholders = ",".join("?" for _ in requested)
                rows = self._conn.execute(
                    f"SELECT run_id, is_baseline FROM qa_runs "
                    f"WHERE run_id IN ({placeholders})",
                    tuple(sorted(requested)),
                ).fetchall()

                deletable = [
                    row["run_id"] for row in rows
                    if not row["is_baseline"]
                ]
                if deletable:
                    self._conn.executemany(
                        "DELETE FROM qa_runs WHERE run_id = ?",
                        [(run_id,) for run_id in deletable],
                    )
                self._conn.commit()
                return set(deletable)
            except Exception:
                self._conn.rollback()
                raise

    def list_runs(
        self,
        *,
        limit: int = 100,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return pinned baselines plus the newest ``limit`` other completed runs.

        Pinned baselines are additional to ``limit`` and are never hidden by it.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        query = """
            SELECT * FROM qa_runs
            WHERE completed_at IS NOT NULL
              AND (
                  is_baseline = 1
                  OR run_id IN (
                      SELECT run_id FROM qa_runs
                      WHERE completed_at IS NOT NULL AND is_baseline = 0
                      {source_filter}
                      ORDER BY completed_at DESC, rowid DESC
                      LIMIT ?
                  )
              )
              {outer_source_filter}
            ORDER BY completed_at DESC, rowid DESC
        """
        source_filter = "AND source = ?" if source is not None else ""
        outer_source_filter = "AND source = ?" if source is not None else ""
        sql = query.format(
            source_filter=source_filter,
            outer_source_filter=outer_source_filter,
        )
        params: list[Any] = []
        if source is not None:
            params.append(source)
        params.append(limit)
        if source is not None:
            params.append(source)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM qa_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_test_results(
        self,
        run_id: str,
        *,
        status: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM qa_test_results WHERE run_id = ?"
        params: list[Any] = [run_id]
        if status is not None:
            query += " AND status = ?"
            params.append(_normalize_status(status))
        if category is not None:
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def pin_baseline(self, run_id: str) -> None:
        """Protect an existing run from retention cleanup."""
        with self._lock:
            try:
                cursor = self._conn.execute(
                    "UPDATE qa_runs SET is_baseline = 1 WHERE run_id = ?",
                    (run_id,),
                )
                if cursor.rowcount == 0:
                    raise KeyError(f"QA run not found: {run_id}")
                self._apply_retention_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def validate_run_results(self, run_id: str) -> dict[str, Any]:
        """Compare stored per-test outcomes with the run-level summary.

        This is intended for detailed collector runs. Aggregate-only historical
        runs can legitimately have no individual result rows; those return
        ``has_details=False`` rather than a misleading failed reconciliation.
        """
        with self._lock:
            run = self._conn.execute(
                "SELECT total, passed, failed, skipped, errors, xfailed, xpassed, "
                "other_outcomes FROM qa_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise KeyError(f"QA run not found: {run_id}")
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS count FROM qa_test_results "
                "WHERE run_id = ? GROUP BY status",
                (run_id,),
            ).fetchall()
        actual = {row["status"]: row["count"] for row in rows}
        status_groups = {
            "passed": actual.get("passed", 0),
            "failed": actual.get("failed", 0),
            "skipped": actual.get("skipped", 0),
            "errors": actual.get("error", 0),
            "xfailed": actual.get("xfailed", 0),
            "xpassed": actual.get("xpassed", 0),
            "other_outcomes": sum(
                count
                for status, count in actual.items()
                if status not in {
                    "passed", "failed", "skipped", "error", "xfailed", "xpassed"
                }
            ),
        }
        expected = {
            "total": run["total"],
            "passed": run["passed"],
            "failed": run["failed"],
            "skipped": run["skipped"],
            "errors": run["errors"],
            "xfailed": run["xfailed"],
            "xpassed": run["xpassed"],
            "other_outcomes": run["other_outcomes"],
        }
        has_details = bool(rows)
        matches = (
            has_details
            and sum(actual.values()) == expected["total"]
            and all(status_groups[key] == expected[key] for key in status_groups)
        )
        return {
            "run_id": run_id,
            "has_details": has_details,
            "matches": matches if has_details else None,
            "stored_result_count": sum(actual.values()),
            "summary_total": expected["total"],
            "result_counts": status_groups,
            "summary_counts": expected,
        }

    def list_test_phases(
        self, run_id: str, test_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM qa_test_phases WHERE run_id = ?"
        params: list[Any] = [run_id]
        if test_id is not None:
            query += " AND test_id = ?"
            params.append(test_id)
        query += " ORDER BY test_id, attempt, CASE phase " \
            "WHEN 'setup' THEN 1 WHEN 'call' THEN 2 ELSE 3 END"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def list_warnings(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM qa_run_warnings WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_metrics(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM qa_run_metrics WHERE run_id = ? ORDER BY metric_name, id",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> QARunStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
