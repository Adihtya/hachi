from __future__ import annotations

from types import SimpleNamespace

import pytest

from qa.metrics.pytest_plugin import (
    QAMetricsCollector,
    _category_for_item,
    _final_test_status,
    _nearest_rank,
    _phase_outcome,
    _redact_args,
)


def _report(when: str, outcome: str, *, wasxfail: str | None = None):
    report = SimpleNamespace(when=when, outcome=outcome, duration=0.01)
    if wasxfail is not None:
        report.wasxfail = wasxfail
    return report


def test_nearest_rank_percentile_uses_documented_rank():
    assert _nearest_rank([9, 1, 5, 3, 7], 0.95) == 9
    assert _nearest_rank([9, 1, 5, 3, 7], 0.50) == 5
    assert _nearest_rank([], 0.95) is None


def test_nearest_rank_rejects_invalid_percentile():
    with pytest.raises(ValueError, match="percentile"):
        _nearest_rank([1], 0)


def test_redact_args_masks_inline_and_separate_secret_values():
    assert _redact_args(("-q", "--token", "abc123", "api_key=xyz")) == [
        "-q", "--token", "[REDACTED]", "api_key=[REDACTED]"
    ]


def test_category_requires_explicit_qa_category_marker():
    uncategorized = SimpleNamespace(iter_markers=lambda: [])
    explicit = SimpleNamespace(
        iter_markers=lambda: [
            SimpleNamespace(name="qa_category", args=("api",), kwargs={})
        ]
    )
    assert _category_for_item(uncategorized) == "uncategorized"
    assert _category_for_item(explicit) == "api"


def test_phase_outcome_recognizes_xfail_and_xpass():
    assert _phase_outcome(_report("call", "skipped", wasxfail="expected")) == "xfailed"
    assert _phase_outcome(_report("call", "passed", wasxfail="expected")) == "xpassed"


def test_final_status_prioritizes_call_failure():
    assert _final_test_status(
        [
            _report("setup", "passed"),
            _report("call", "failed"),
            _report("teardown", "failed"),
        ]
    ) == "failed"


def test_final_status_classifies_setup_and_teardown_failures_as_errors():
    assert _final_test_status([_report("setup", "failed")]) == "error"
    assert _final_test_status(
        [
            _report("setup", "passed"),
            _report("call", "passed"),
            _report("teardown", "failed"),
        ]
    ) == "error"


def test_final_status_handles_xfail_xpass_skip_and_pass():
    assert _final_test_status(
        [_report("setup", "passed"), _report("call", "skipped", wasxfail="x")]
    ) == "xfailed"
    assert _final_test_status(
        [_report("setup", "passed"), _report("call", "passed", wasxfail="x")]
    ) == "xpassed"
    assert _final_test_status(
        [_report("setup", "passed"), _report("call", "skipped")]
    ) == "skipped"
    assert _final_test_status(
        [_report("setup", "passed"), _report("call", "passed")]
    ) == "passed"
    assert _final_test_status([_report("setup", "passed")]) == "cancelled"


def test_collector_aggregates_phase_reports_and_retry_attempts(tmp_path, monkeypatch):
    class FakeStore:
        instance = None

        def __init__(self, *_args):
            self._db_path = tmp_path / "qa.db"
            self.recorded = None
            self.completed = None
            self.closed = False
            FakeStore.instance = self

        def record_run(self, run):
            self.recorded = run

        def complete_run(self, run_id, **kwargs):
            self.completed = (run_id, kwargs)

        def close(self):
            self.closed = True

    import qa.metrics.pytest_plugin as plugin_module

    monkeypatch.setattr(plugin_module, "QARunStore", FakeStore)

    generated_reports = []

    def fake_generate_report(run_id, **kwargs):
        generated_reports.append((run_id, kwargs))
        return tmp_path / "reports" / "sample.html"

    monkeypatch.setattr(
        plugin_module,
        "generate_qa_report",
        fake_generate_report,
    )
    config = SimpleNamespace(
        rootpath=tmp_path,
        option=SimpleNamespace(collectonly=False, numprocesses=None, qa_metrics=True),
        invocation_params=SimpleNamespace(args=("-q",)),
        inipath=None,
        pluginmanager=SimpleNamespace(
            list_name_plugin=lambda: [],
            get_plugin=lambda _name: None,
        ),
    )
    collector = QAMetricsCollector(config)
    collector.git = {"branch": "test", "commit_sha": "abc", "git_dirty": False}
    collector.pytest_sessionstart(SimpleNamespace())
    assert collector.store is not None

    item = SimpleNamespace(
        nodeid="tests/test_sample.py::test_one",
        name="test_one",
        path=tmp_path / "tests" / "test_sample.py",
        iter_markers=lambda: [],
    )
    collector.items = {item.nodeid: item}
    collector.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=item.nodeid, when="setup", outcome="passed", duration=0.001,
            sections=[],
        )
    )
    collector.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=item.nodeid, when="call", outcome="failed", duration=0.002,
            sections=[], longreprtext="assertion",
        )
    )
    collector.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=item.nodeid, when="teardown", outcome="passed", duration=0.001,
            sections=[],
        )
    )
    collector.pytest_sessionfinish(SimpleNamespace(items=[item]), 1)

    assert collector.store is None
    assert FakeStore.instance is not None
    assert FakeStore.instance.closed is True
    assert FakeStore.instance.recorded["source"] == "pytest"
    run_id, completed = FakeStore.instance.completed
    assert run_id == collector.run_id
    assert completed["total"] == 1
    assert completed["failed"] == 1
    assert completed["errors"] == 0
    assert len(completed["test_results"]) == 1
    assert completed["test_results"][0]["duration_ms"] == pytest.approx(4.0)
    assert len(completed["phase_results"]) == 3
    assert completed["summary"]["executed"] == 1

    assert len(generated_reports) == 1
    report_run_id, report_kwargs = generated_reports[0]
    assert report_run_id == collector.run_id
    assert report_kwargs["report_type"] == "Full_QA"
    assert report_kwargs["output_dir"] == tmp_path / "reports"
    assert report_kwargs["store"] is FakeStore.instance


def test_collector_records_warning_event_with_source_and_phase(tmp_path):
    collector = QAMetricsCollector(SimpleNamespace(rootpath=tmp_path))
    warning_message = SimpleNamespace(
        message=DeprecationWarning("early warning"),
        category=DeprecationWarning,
        filename="tests/conftest.py",
        lineno=12,
    )
    collector.pytest_warning_recorded(warning_message, "config", None, None)

    assert len(collector.warnings) == 1
    assert collector.warnings[0] == {
        "category": "DeprecationWarning",
        "message": "early warning",
        "filename": "tests/conftest.py",
        "lineno": 12,
        "test_id": None,
        "metadata": {"when": "config"},
    }



def test_pytest_configure_is_noop_without_explicit_opt_in(monkeypatch):
    import qa.metrics.pytest_plugin as plugin_module

    monkeypatch.setattr(plugin_module, "_COLLECTOR", None)
    config = SimpleNamespace(
        option=SimpleNamespace(qa_metrics=False),
        pluginmanager=SimpleNamespace(
            get_plugin=lambda _name: None,
            register=lambda *_args: (_ for _ in ()).throw(
                AssertionError("collector must not be registered")
            ),
        ),
    )
    monkeypatch.delenv("HACHI_QA_METRICS", raising=False)
    plugin_module.pytest_configure(config)
    assert plugin_module._COLLECTOR is None
