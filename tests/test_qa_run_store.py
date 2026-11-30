from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from qa.metrics.run_store import QARunStore


def _run(
    run_id: str,
    *,
    completed_at: str | None = "2026-11-25T10:00:00Z",
    started_at: str = "2026-11-25T09:59:00Z",
):
    return {
        "run_id": run_id,
        "source": "pytest",
        "branch": "test-branch",
        "commit_sha": "abc123",
        "started_at": started_at,
        "completed_at": completed_at,
        "duration_ms": 60_000,
        "total": 2,
        "passed": 1,
        "failed": 1,
        "skipped": 0,
        "errors": 0,
        "exit_code": 1,
        "environment": "local",
    }


def test_record_and_read_run_with_results(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(
            _run("run-1"),
            [
                {
                    "test_id": "tests/test_api.py::test_ok",
                    "category": "api",
                    "file_path": "tests/test_api.py",
                    "test_name": "test_ok",
                    "status": "passed",
                    "duration_ms": 12.5,
                },
                {
                    "test_id": "tests/test_api.py::test_bad",
                    "category": "api",
                    "file_path": "tests/test_api.py",
                    "test_name": "test_bad",
                    "status": "failed",
                    "duration_ms": 8.0,
                    "failure_message": "assertion failed",
                },
            ],
        )
        run = store.get_run("run-1")
        assert run is not None and run["total"] == 2
        assert run["source"] == "pytest"
        assert len(store.list_runs()) == 1
        assert len(store.list_test_results("run-1")) == 2
        assert len(store.list_test_results("run-1", status="failed")) == 1
        assert len(store.list_test_results("run-1", category="api")) == 2


def test_duplicate_run_id_is_rejected_without_overwriting(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(_run("same-id"))
        changed = _run("same-id")
        changed["branch"] = "changed-branch"
        with pytest.raises(sqlite3.IntegrityError):
            store.record_run(changed)
        assert store.get_run("same-id")["total"] == 2


def test_run_and_results_are_rolled_back_together(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(sqlite3.IntegrityError):
            store.record_run(
                _run("atomic"),
                [
                    {"test_id": "duplicate", "status": "passed"},
                    {"test_id": "duplicate", "status": "failed"},
                ],
            )
        assert store.get_run("atomic") is None
        assert store.list_test_results("atomic") == []


def test_retention_keeps_latest_completed_runs_and_pinned_baseline(tmp_path):
    with QARunStore(tmp_path / "qa.db", retention_limit=2) as store:
        store.record_run({**_run("baseline"), "is_baseline": True})
        store.record_run(_run(
            "old", started_at="2026-11-20T09:59:00Z",
            completed_at="2026-11-20T10:00:00Z",
        ))
        store.record_run(_run(
            "newer", started_at="2026-11-24T09:59:00Z",
            completed_at="2026-11-24T10:00:00Z",
        ))
        store.record_run(_run(
            "newest", started_at="2026-11-25T09:59:00Z",
            completed_at="2026-11-25T10:00:00Z",
        ))
        retained = {run["run_id"] for run in store.list_runs(limit=10)}
        assert retained == {"baseline", "newer", "newest"}
        assert store.get_run("old") is None


def test_incomplete_runs_are_not_listed_as_completed(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(_run("running", completed_at=None))
        assert store.get_run("running") is not None
        assert store.list_runs() == []


def test_pin_baseline_protects_existing_run(tmp_path):
    with QARunStore(tmp_path / "qa.db", retention_limit=1) as store:
        store.record_run(_run(
            "to-pin", started_at="2026-11-20T09:59:00Z",
            completed_at="2026-11-20T10:00:00Z",
        ))
        store.pin_baseline("to-pin")
        store.record_run(_run("latest", completed_at="2026-11-25T10:00:00Z"))
        assert store.get_run("to-pin")["is_baseline"] == 1
        assert store.get_run("latest") is not None


def test_pin_missing_run_raises_key_error(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(KeyError):
            store.pin_baseline("missing")


def test_invalid_input_is_rejected(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(ValueError, match="run_id"):
            store.record_run({"source": "pytest", "started_at": "now"})
        with pytest.raises(ValueError, match="metadata"):
            store.record_run(
                {**_run("bad-metadata"), "metadata": ["not", "a", "mapping"]}
            )


def test_database_reopens_and_preserves_history(tmp_path):
    db_path = tmp_path / "qa.db"
    with QARunStore(db_path) as store:
        store.record_run(_run("persisted"))
    with QARunStore(db_path) as reopened:
        assert reopened.get_run("persisted") is not None


def test_timezone_offsets_are_normalized_and_sorted_chronologically(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(
            _run(
                "later",
                started_at="2026-11-25T09:00:00+00:00",
                completed_at="2026-11-25T13:00:00+02:00",
            )
        )
        store.record_run(
            _run(
                "earlier",
                started_at="2026-11-25T09:00:00+00:00",
                completed_at="2026-11-25T10:30:00+00:00",
            )
        )
        runs = store.list_runs()
        assert [run["run_id"] for run in runs] == ["later", "earlier"]
        assert runs[0]["completed_at"].endswith("Z")


def test_pinned_baselines_are_additional_to_list_limit(tmp_path):
    with QARunStore(tmp_path / "qa.db", retention_limit=3) as store:
        store.record_run({**_run("baseline-old"), "is_baseline": True})
        for index in range(4):
            store.record_run(
                _run(
                    f"run-{index}",
                    started_at=f"2026-11-25T09:00:0{index}+00:00",
                    completed_at=f"2026-11-25T10:00:0{index}+00:00",
                )
            )
        listed = store.list_runs(limit=2)
        ids = {run["run_id"] for run in listed}
        assert "baseline-old" in ids
        assert len(ids) == 3


def test_source_filter_keeps_only_matching_source_and_baselines(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run({**_run("baseline"), "is_baseline": True})
        store.record_run({**_run("vitest"), "source": "vitest"})
        store.record_run(_run("pytest"))
        assert {run["run_id"] for run in store.list_runs(source="pytest")} == {
            "baseline",
            "pytest",
        }


def test_complete_run_finalizes_incomplete_run(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(_run("in-progress", completed_at=None))
        store.complete_run(
            "in-progress",
            completed_at="2026-11-25T10:00:00+00:00",
            duration_ms=60_000,
            total=3,
            passed=2,
            failed=1,
            test_results=[{"test_id": "test-1", "status": "success"}],
        )
        run = store.get_run("in-progress")
        assert run is not None
        assert run["completed_at"] == "2026-11-25T10:00:00.000000Z"
        assert run["total"] == 3
        assert store.list_test_results("in-progress")[0]["status"] == "passed"


def test_complete_run_rejects_missing_or_already_completed_run(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(KeyError):
            store.complete_run(
                "missing",
                completed_at="2026-11-25T10:00:00Z",
                duration_ms=1,
                total=0,
                passed=0,
                failed=0,
            )
        store.record_run(_run("completed"))
        with pytest.raises(ValueError, match="already completed"):
            store.complete_run(
                "completed",
                completed_at="2026-11-25T10:00:00Z",
                duration_ms=1,
                total=0,
                passed=0,
                failed=0,
            )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total", -1),
        ("passed", 1.5),
        ("failed", True),
        ("duration_ms", -0.1),
        ("duration_ms", float("nan")),
        ("exit_code", 1.5),
        ("is_baseline", 1),
    ],
)
def test_invalid_numeric_and_boolean_fields_are_rejected(tmp_path, field, value):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run(f"invalid-{field}")
        run[field] = value
        with pytest.raises(ValueError):
            store.record_run(run)


def test_completed_summary_counts_must_reconcile(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run("bad-counts")
        run["total"] = 10
        with pytest.raises(ValueError, match="total must equal"):
            store.record_run(run)


def test_timestamps_must_be_timezone_aware_and_ordered(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(ValueError, match="timezone"):
            store.record_run(
                _run("naive", started_at="2026-11-25T09:00:00")
            )
        with pytest.raises(ValueError, match="earlier"):
            store.record_run(
                _run(
                    "reverse",
                    started_at="2026-11-25T11:00:00Z",
                    completed_at="2026-11-25T10:00:00Z",
                )
            )


def test_unknown_test_status_is_rejected(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(ValueError, match="unsupported test status"):
            store.record_run(
                _run("bad-status"),
                [{"test_id": "test-1", "status": "maybe"}],
            )


def test_concurrent_connections_can_record_distinct_runs(tmp_path):
    db_path = tmp_path / "concurrent.db"

    def write_one(index: int) -> None:
        with QARunStore(db_path, retention_limit=20) as store:
            store.record_run(
                _run(
                    f"parallel-{index}",
                    started_at=f"2026-11-25T09:00:{index:02d}+00:00",
                    completed_at=f"2026-11-25T10:00:{index:02d}+00:00",
                )
            )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write_one, range(12)))

    with QARunStore(db_path) as store:
        assert len(store.list_runs(limit=20)) == 12


def test_non_standard_json_numbers_are_rejected(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(ValueError, match="finite JSON"):
            store.record_run(
                {**_run("nan-metadata"), "metadata": {"score": float("nan")}}
            )


def test_foreign_key_cascades_when_run_is_deleted(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(
            _run("cascade"),
            [{"test_id": "test-1", "status": "passed"}],
        )
        with store._lock:
            store._conn.execute("DELETE FROM qa_runs WHERE run_id = ?", ("cascade",))
            store._conn.commit()
        assert store.list_test_results("cascade") == []


def test_timestamp_ordering_preserves_microsecond_precision(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(
            _run(
                "later",
                completed_at="2026-11-25T10:00:00.000900Z",
            )
        )
        store.record_run(
            _run(
                "earlier",
                completed_at="2026-11-25T10:00:00.000100Z",
            )
        )

        assert [run["run_id"] for run in store.list_runs()] == [
            "later",
            "earlier",
        ]


def test_extended_run_metrics_phases_warnings_and_metrics_are_persisted(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run("detailed")
        run.update(
            total=4,
            passed=1,
            failed=0,
            skipped=0,
            errors=0,
            xfailed=1,
            xpassed=1,
            other_outcomes=1,
            collected=6,
            deselected=1,
            executed=4,
            collection_errors=1,
            collection_duration_ms=125.5,
            execution_duration_ms=900.0,
            test_duration_sum_ms=700.0,
            avg_test_duration_ms=175.0,
            median_test_duration_ms=150.0,
            p95_test_duration_ms=300.0,
            min_test_duration_ms=50.0,
            max_test_duration_ms=300.0,
            process_cpu_time_ms=450.0,
            peak_memory_bytes=12_345_678,
            warning_count=1,
        )
        store.record_run(
            run,
            [
                {"test_id": "test-pass", "status": "passed", "duration_ms": 100},
                {"test_id": "test-xfail", "status": "xfailed", "duration_ms": 200},
                {"test_id": "test-xpass", "status": "xpassed", "duration_ms": 300},
                {"test_id": "test-other", "status": "cancelled", "duration_ms": 100},
            ],
            phase_results=[
                {
                    "test_id": "test-pass",
                    "attempt": 1,
                    "phase": "setup",
                    "outcome": "passed",
                    "duration_ms": 10.0,
                },
                {
                    "test_id": "test-pass",
                    "attempt": 1,
                    "phase": "call",
                    "outcome": "passed",
                    "duration_ms": 80.0,
                },
                {
                    "test_id": "test-pass",
                    "attempt": 1,
                    "phase": "teardown",
                    "outcome": "passed",
                    "duration_ms": 10.0,
                },
            ],
            warnings=[
                {
                    "category": "DeprecationWarning",
                    "message": "sample warning",
                    "filename": "tests/test_sample.py",
                    "lineno": 12,
                    "test_id": "test-pass",
                }
            ],
            metrics=[
                {"metric_name": "cpu_percent", "value": 42.5, "unit": "%"},
                {"metric_name": "worker_mode", "value": "sequential"},
            ],
        )

        saved = store.get_run("detailed")
        assert saved is not None
        assert saved["collected"] == 6
        assert saved["deselected"] == 1
        assert saved["executed"] == 4
        assert saved["xfailed"] == 1
        assert saved["xpassed"] == 1
        assert saved["collection_errors"] == 1
        assert saved["p95_test_duration_ms"] == 300.0
        assert saved["peak_memory_bytes"] == 12_345_678
        assert saved["schema_version"] == 2
        assert len(store.list_test_phases("detailed")) == 3
        assert store.list_warnings("detailed")[0]["category"] == "DeprecationWarning"
        assert len(store.list_metrics("detailed")) == 2


def test_complete_run_persists_extended_summary_and_auxiliary_records(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(_run("in-progress", completed_at=None))
        store.complete_run(
            "in-progress",
            completed_at="2026-11-25T10:00:00Z",
            duration_ms=1000.0,
            total=2,
            passed=1,
            failed=0,
            skipped=0,
            errors=0,
            xfailed=1,
            summary={"collected": 3, "deselected": 1, "executed": 2,
                     "collection_duration_ms": 25.0, "execution_duration_ms": 900.0},
            phase_results=[{"test_id": "test-1", "phase": "call",
                            "outcome": "passed", "duration_ms": 12.0}],
            warnings=[{"category": "RuntimeWarning", "message": "warning"}],
            metrics=[{"metric_name": "suite_mode", "value": "sequential"}],
        )
        saved = store.get_run("in-progress")
        assert saved is not None
        assert saved["xfailed"] == 1
        assert saved["collected"] == 3
        assert saved["collection_duration_ms"] == 25.0
        assert len(store.list_test_phases("in-progress")) == 1
        assert len(store.list_warnings("in-progress")) == 1
        assert len(store.list_metrics("in-progress")) == 1


def test_old_database_is_migrated_without_losing_run_history(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE qa_runs (
            run_id TEXT PRIMARY KEY, source TEXT NOT NULL, branch TEXT,
            commit_sha TEXT, started_at TEXT NOT NULL, completed_at TEXT,
            duration_ms REAL, total INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
            exit_code INTEGER, environment TEXT,
            is_baseline INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE qa_test_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
            test_id TEXT NOT NULL, category TEXT, file_path TEXT, test_name TEXT,
            status TEXT NOT NULL, duration_ms REAL, failure_message TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY (run_id) REFERENCES qa_runs(run_id) ON DELETE CASCADE,
            UNIQUE (run_id, test_id)
        );
        INSERT INTO qa_runs (
            run_id, source, started_at, completed_at, duration_ms,
            total, passed, failed, skipped, errors
        ) VALUES (
            'legacy-run', 'pytest', '2026-11-25T09:00:00.000000Z',
            '2026-11-25T09:01:00.000000Z', 60000, 1, 1, 0, 0, 0
        );
        """
    )
    conn.commit()
    conn.close()

    with QARunStore(db_path) as store:
        saved = store.get_run("legacy-run")
        assert saved is not None
        assert saved["passed"] == 1
        assert saved["collected"] == 0
        assert saved["schema_version"] == 2
        assert store._conn.execute(
            "SELECT value FROM qa_schema_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "2"


def test_summary_counts_account_for_xfail_and_xpass(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run("xfail-counts")
        run.update(total=3, passed=1, failed=0, skipped=0, errors=0,
                   xfailed=1, xpassed=1)
        store.record_run(run)
        saved = store.get_run("xfail-counts")
        assert saved is not None
        assert saved["total"] == 3
        assert saved["xfailed"] == 1
        assert saved["xpassed"] == 1



def test_warning_count_defaults_to_number_of_persisted_warnings(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run("warning-count")
        store.record_run(
            run,
            warnings=[
                {"category": "RuntimeWarning", "message": "first"},
                {"category": "DeprecationWarning", "message": "second"},
            ],
        )
        saved = store.get_run("warning-count")
        assert saved is not None
        assert saved["warning_count"] == 2
        assert len(store.list_warnings("warning-count")) == 2


def test_auxiliary_records_roll_back_with_run_on_duplicate_phase(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        with pytest.raises(sqlite3.IntegrityError):
            store.record_run(
                _run("atomic-aux"),
                phase_results=[
                    {"test_id": "test-1", "phase": "call", "outcome": "passed"},
                    {"test_id": "test-1", "phase": "call", "outcome": "failed"},
                ],
                warnings=[{"category": "RuntimeWarning", "message": "warning"}],
                metrics=[{"metric_name": "mode", "value": "sequential"}],
            )
        assert store.get_run("atomic-aux") is None
        assert store.list_test_phases("atomic-aux") == []
        assert store.list_warnings("atomic-aux") == []
        assert store.list_metrics("atomic-aux") == []


def test_validate_run_results_reconciles_terminal_outcomes(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        run = _run("reconcile")
        run.update(
            total=3,
            passed=1,
            failed=1,
            skipped=0,
            errors=0,
            xfailed=1,
            xpassed=0,
        )
        store.record_run(
            run,
            [
                {"test_id": "pass", "status": "passed"},
                {"test_id": "fail", "status": "failed"},
                {"test_id": "xfail", "status": "xfailed"},
            ],
        )
        result = store.validate_run_results("reconcile")
        assert result["has_details"] is True
        assert result["matches"] is True
        assert result["stored_result_count"] == 3


def test_validate_run_results_flags_summary_mismatch(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(
            _run("mismatch"),
            [{"test_id": "only-one", "status": "passed"}],
        )
        result = store.validate_run_results("mismatch")
        assert result["has_details"] is True
        assert result["matches"] is False


def test_validate_run_results_marks_aggregate_only_runs(tmp_path):
    with QARunStore(tmp_path / "qa.db") as store:
        store.record_run(_run("aggregate-only"))
        result = store.validate_run_results("aggregate-only")
        assert result["has_details"] is False
        assert result["matches"] is None
