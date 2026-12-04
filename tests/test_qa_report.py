import os
from datetime import datetime, timedelta

import pytest

from qa.metrics.report import _report_run_id, generate_qa_report, retain_qa_reports
from qa.metrics.run_store import QARunStore


@pytest.fixture
def completed_store(tmp_path):
    store = QARunStore(tmp_path / "qa_runs.db")
    store.record_run(
        {
            "run_id": "report-run-1",
            "source": "pytest",
            "branch": "qa-branch",
            "commit_sha": "abc123",
            "started_at": "2026-11-25T10:00:00Z",
            "completed_at": "2026-11-25T10:00:10Z",
            "duration_ms": 10000,
            "total": 2,
            "passed": 1,
            "failed": 1,
            "environment": "Linux",
            "metadata": {"python_version": "3.14.4", "git": {"git_dirty": False}},
            "exit_code": 1,
        },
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
                "duration_ms": 18.5,
                "failure_message": "AssertionError: expected <200>",
            },
        ],
        phase_results=[
            {
                "test_id": "tests/test_api.py::test_bad",
                "attempt": 1,
                "phase": "call",
                "outcome": "failed",
                "duration_ms": 18.5,
                "failure_message": "AssertionError",
            }
        ],
        warnings=[
            {
                "category": "DeprecationWarning",
                "message": "sample warning",
                "filename": "tests/test_api.py",
                "lineno": 12,
            }
        ],
        metrics=[
            {
                "metric_name": "throughput",
                "value": 42.0,
                "unit": "requests/s",
                "dimensions": {"profile": "smoke"},
            }
        ],
    )
    yield store
    store.close()


_FIXED = datetime.fromisoformat("2026-11-25T20:30:15+05:30")


def test_report_contains_persisted_data_and_filename(tmp_path, completed_store):
    path = generate_qa_report(
        "report-run-1",
        report_type="API",
        output_dir=tmp_path,
        store=completed_store,
        generated_at=_FIXED,
    )
    assert path.name == "Hachi_API_Test_Report_25112026_203015.html"
    text = path.read_text(encoding="utf-8")
    for expected in (
        "report-run-1",
        "test_ok",
        "test_bad",
        "AssertionError",
        "sample warning",
        "throughput",
        "abc123",
        "Matched",
    ):
        assert expected in text


def test_report_escapes_untrusted_html(tmp_path, completed_store):
    completed_store.close()
    store = QARunStore(tmp_path / "qa_runs.db")
    store.record_run(
        {
            "run_id": "escape",
            "source": "pytest",
            "started_at": "2026-11-25T10:00:00Z",
            "completed_at": "2026-11-25T10:00:01Z",
            "duration_ms": 1000,
            "total": 1,
            "passed": 1,
            "failed": 0,
            "metadata": {"note": "<script>alert(1)</script>"},
        },
        [{"test_id": "x", "test_name": "<img src=x onerror=alert(1)>", "status": "passed"}],
    )
    try:
        path = generate_qa_report(
            "escape", output_dir=tmp_path / "out", store=store, generated_at=_FIXED
        )
        text = path.read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
        assert "&lt;img src=x onerror=alert(1)&gt;" in text
    finally:
        store.close()


def test_missing_and_incomplete_runs_are_rejected(tmp_path, completed_store):
    with pytest.raises(KeyError, match="not found"):
        generate_qa_report(
            "missing", output_dir=tmp_path, store=completed_store, generated_at=_FIXED
        )
    completed_store.record_run(
        {"run_id": "unfinished", "source": "pytest", "started_at": "2026-11-25T10:00:00Z"}
    )
    with pytest.raises(ValueError, match="incomplete"):
        generate_qa_report(
            "unfinished", output_dir=tmp_path, store=completed_store, generated_at=_FIXED
        )


def test_existing_report_is_never_overwritten(tmp_path, completed_store):
    first = generate_qa_report(
        "report-run-1", output_dir=tmp_path, store=completed_store, generated_at=_FIXED
    )
    original = first.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        generate_qa_report(
            "report-run-1", output_dir=tmp_path, store=completed_store, generated_at=_FIXED
        )
    assert first.read_text(encoding="utf-8") == original


def test_report_type_and_naive_datetime_are_rejected(tmp_path, completed_store):
    with pytest.raises(ValueError, match="report_type"):
        generate_qa_report(
            "report-run-1", report_type="../API", output_dir=tmp_path, store=completed_store
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        generate_qa_report(
            "report-run-1",
            output_dir=tmp_path,
            store=completed_store,
            generated_at=datetime(2026, 11, 25, 20, 30, 15),
        )


def test_report_retention_deletes_oldest_report_and_database_records(tmp_path):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()

    # Keep DB retention above the report limit so this test isolates
    # report-driven cleanup rather than automatic run-store retention.
    with QARunStore(tmp_path / "qa_runs.db", retention_limit=20) as store:
        run_ids = []

        for index in range(11):
            run_id = f"retention-run-{index:02d}"
            run_ids.append(run_id)

            started = _FIXED + timedelta(minutes=index)
            completed = started + timedelta(seconds=10)

            store.record_run(
                {
                    "run_id": run_id,
                    "source": "pytest",
                    "started_at": started.isoformat(),
                    "completed_at": completed.isoformat(),
                    "duration_ms": 10000,
                    "total": 1,
                    "passed": 1,
                    "failed": 0,
                    "environment": "test",
                },
                [
                    {
                        "test_id": f"{run_id}::test_sample",
                        "category": "retention",
                        "file_path": "tests/test_retention.py",
                        "test_name": "test_sample",
                        "status": "passed",
                        "duration_ms": 10,
                    }
                ],
                phase_results=[
                    {
                        "test_id": f"{run_id}::test_sample",
                        "attempt": 1,
                        "phase": "call",
                        "outcome": "passed",
                        "duration_ms": 10,
                    }
                ],
                warnings=[
                    {
                        "category": "TestWarning",
                        "message": f"warning for {run_id}",
                        "filename": "test_retention.py",
                        "lineno": 1,
                    }
                ],
                metrics=[
                    {
                        "metric_name": "test_metric",
                        "value": float(index),
                        "unit": "count",
                        "dimensions": {"run": run_id},
                    }
                ],
            )

            report = generate_qa_report(
                run_id,
                report_type="Full_QA",
                output_dir=reports_dir,
                store=store,
                generated_at=_FIXED + timedelta(seconds=index),
            )

            # Make ordering deterministic. The oldest report has the
            # smallest modification timestamp.
            timestamp_ns = (index + 1) * 1_000_000_000
            os.utime(report, ns=(timestamp_ns, timestamp_ns))

        assert len(list(reports_dir.glob("Hachi_*_Test_Report_*.html"))) == 11
        assert len(store.list_runs(limit=20)) == 11

        removed = retain_qa_reports(reports_dir, store, limit=10)

        remaining_reports = list(reports_dir.glob("Hachi_*_Test_Report_*.html"))

        assert len(removed) == 1
        assert len(remaining_reports) == 10
        assert removed[0].name.startswith("Hachi_Full_QA_Test_Report_")
        assert not removed[0].exists()

        oldest_run_id = run_ids[0]
        assert store.get_run(oldest_run_id) is None

        # Verify foreign-key cleanup across every dependent table.
        for table in (
            "qa_test_results",
            "qa_test_phases",
            "qa_run_warnings",
            "qa_run_metrics",
        ):
            count = store._conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE run_id = ?",
                (oldest_run_id,),
            ).fetchone()[0]
            assert count == 0, f"{table} still contains records for {oldest_run_id}"

        remaining_run_ids = {run["run_id"] for run in store.list_runs(limit=20)}
        assert remaining_run_ids == set(run_ids[1:])

        remaining_report_ids = {_report_run_id(report) for report in remaining_reports}
        assert remaining_report_ids == set(run_ids[1:])


def test_category_summary_aggregates_execution_outcomes():
    from qa.metrics.report import _category_summary

    results = [
        {"category": "API & Gateway", "status": "passed"},
        {"category": "API & Gateway", "status": "failed"},
        {"category": "API & Gateway", "status": "skipped"},
        {"category": "Security & Trust", "status": "passed"},
        {"category": "uncategorized", "status": "error"},
    ]

    assert _category_summary(results) == [
        ["API &amp; Gateway", "3", "1", "1", "0", "1", "0", "0", "0", "0", "33.3%"],
        ["Security &amp; Trust", "1", "1", "0", "0", "0", "0", "0", "0", "0", "100.0%"],
        ["uncategorized", "1", "0", "0", "1", "0", "0", "0", "0", "0", "0.0%"],
    ]


def test_report_uses_row_level_filters_and_category_distribution(tmp_path, completed_store):
    path = generate_qa_report(
        "report-run-1",
        output_dir=tmp_path,
        store=completed_store,
        generated_at=_FIXED,
    )
    text = path.read_text(encoding="utf-8")

    assert 'id="qa-category"' in text
    assert "All QA categories" in text
    assert "Category distribution" in text
    assert "data-test-row" in text
    assert 'data-status="passed"' in text
    assert 'data-status="failed"' in text
    assert '<option value="flaky">Flaky</option>' in text
    assert 'data-category="api"' in text
    assert "row.dataset.status === selectedStatus" in text
    assert "row.dataset.category === selectedCategory" in text
    assert "visibleTests.toLocaleString()" in text
    assert (
        "Search, status and category filters operate on individual persisted test records." in text
    )


def test_report_displays_pass_rate_denominators_explicitly(tmp_path):
    with QARunStore(tmp_path / "rate_runs.db") as store:
        store.record_run(
            {
                "run_id": "rate-run",
                "source": "pytest",
                "started_at": "2026-11-25T10:00:00Z",
                "completed_at": "2026-11-25T10:00:10Z",
                "duration_ms": 10000,
                "total": 4,
                "passed": 2,
                "failed": 1,
                "skipped": 1,
                "environment": "test",
                "exit_code": 1,
            },
            [
                {
                    "test_id": "a",
                    "file_path": "tests/test_rates.py",
                    "test_name": "test_a",
                    "category": "api",
                    "status": "passed",
                },
                {
                    "test_id": "b",
                    "file_path": "tests/test_rates.py",
                    "test_name": "test_b",
                    "category": "api",
                    "status": "passed",
                },
                {
                    "test_id": "c",
                    "file_path": "tests/test_rates.py",
                    "test_name": "test_c",
                    "category": "api",
                    "status": "failed",
                },
                {
                    "test_id": "d",
                    "file_path": "tests/test_rates.py",
                    "test_name": "test_d",
                    "category": "api",
                    "status": "skipped",
                },
            ],
        )
        path = generate_qa_report(
            "rate-run", output_dir=tmp_path / "out", store=store, generated_at=_FIXED
        )
        text = path.read_text(encoding="utf-8")

    assert "Pass rate · all results" in text
    assert "Pass rate · excluding skipped" in text
    assert "50.0%" in text
    assert "66.7%" in text
