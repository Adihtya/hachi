from datetime import datetime

import pytest

from hachi.core.qa_report import generate_qa_report
from hachi.core.qa_run_store import QARunStore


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
    text = path.read_text()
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
        text = path.read_text()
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
    original = first.read_text()
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        generate_qa_report(
            "report-run-1", output_dir=tmp_path, store=completed_store, generated_at=_FIXED
        )
    assert first.read_text() == original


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
