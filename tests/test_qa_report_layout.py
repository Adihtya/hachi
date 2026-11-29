from datetime import UTC, datetime

from hachi.core.qa_report import _render


def _run():
    return {
        "run_id": "run-123",
        "source": "pytest",
        "branch": "qa",
        "commit_sha": "abc123",
        "started_at": "2026-11-25T10:00:00+00:00",
        "completed_at": "2026-11-25T10:00:05+00:00",
        "duration_ms": 5000,
        "total": 3,
        "passed": 1,
        "failed": 1,
        "skipped": 1,
        "errors": 0,
        "collected": 3,
        "executed": 3,
        "deselected": 0,
        "warning_count": 0,
        "exit_code": 1,
        "xfailed": 0,
        "xpassed": 0,
        "other_outcomes": 0,
        "collection_duration_ms": 100,
        "execution_duration_ms": 4900,
        "test_duration_sum_ms": 4200,
        "avg_test_duration_ms": 1400,
        "median_test_duration_ms": 1200,
        "p95_test_duration_ms": 2500,
        "min_test_duration_ms": 100,
        "max_test_duration_ms": 2500,
        "process_cpu_time_ms": 3000,
        "peak_memory_bytes": 1024,
        "environment": "Linux",
        "metadata_json": "{}",
    }


def _results():
    return [
        {
            "test_id": "tests/api/test_login.py::test_login_ok",
            "file_path": "tests/api/test_login.py",
            "test_name": "test_login_ok",
            "category": "api",
            "status": "passed",
            "duration_ms": 1200,
            "failure_message": None,
        },
        {
            "test_id": "tests/api/test_login.py::test_login_invalid",
            "file_path": "tests/api/test_login.py",
            "test_name": "test_login_invalid",
            "category": "api",
            "status": "failed",
            "duration_ms": 2500,
            "failure_message": "<script>alert(1)</script> assertion failed",
        },
        {
            "test_id": "tests/ui/test_dashboard.py::test_dashboard_load",
            "file_path": "tests/ui/test_dashboard.py",
            "test_name": "test_dashboard_load",
            "category": "ui",
            "status": "skipped",
            "duration_ms": 100,
            "failure_message": None,
        },
    ]


def test_report_uses_summary_sections_and_folder_grouping():
    report = _render(
        _run(),
        _results(),
        [],
        [],
        [],
        "Full_QA",
        datetime(2026, 11, 25, tzinfo=UTC),
        {"matches": True, "stored_result_count": 3, "summary_total": 3},
    )

    assert "EXECUTION SUMMARY" in report
    assert "EXECUTION INSIGHTS" in report
    assert "SLOWEST TESTS" in report
    assert "TEST RESULTS" in report
    assert 'class="folder-group"' in report
    assert 'class="file-group"' in report
    assert "tests/api" in report
    assert "tests/ui" in report


def test_report_does_not_invent_failure_classification_or_severity():
    report = _render(
        _run(),
        _results(),
        [],
        [],
        [],
        "Full_QA",
        datetime(2026, 11, 25, tzinfo=UTC),
        {"matches": True, "stored_result_count": 3, "summary_total": 3},
    )

    assert "Failure categories and severity are not inferred" in report
    assert "REAL DEFECT SEVERITY" not in report


def test_report_escapes_untrusted_test_failure_content():
    report = _render(
        _run(),
        _results(),
        [],
        [],
        [],
        "Full_QA",
        datetime(2026, 11, 25, tzinfo=UTC),
        {"matches": True, "stored_result_count": 3, "summary_total": 3},
    )

    assert "<script>alert(1)</script>" not in report
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report


def test_report_exposes_search_status_and_expand_controls():
    report = _render(
        _run(),
        _results(),
        [],
        [],
        [],
        "Full_QA",
        datetime(2026, 11, 25, tzinfo=UTC),
        {"matches": True, "stored_result_count": 3, "summary_total": 3},
    )

    assert 'id="qa-search"' in report
    assert 'id="qa-status"' in report
    assert 'id="expand-all"' in report
    assert 'id="collapse-all"' in report
