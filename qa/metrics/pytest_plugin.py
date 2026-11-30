"""Pytest plugin that persists test-run metrics through :class:`QARunStore`.

The collector intentionally supports sequential pytest execution only. The
project can add xdist aggregation after a trustworthy sequential baseline has
been captured.
"""

from __future__ import annotations

import hashlib
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import time
import uuid
import warnings
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from qa.metrics.report import generate_qa_report, retain_qa_reports
from qa.metrics.run_store import QARunStore

_SECRET_ARG = re.compile(r"(token|password|secret|api[-_]?key)(=|$)", re.IGNORECASE)
_SECRET_FLAGS = {
    "--token",
    "--password",
    "--secret",
    "--api-key",
    "--api_key",
}
_COLLECTOR: QAMetricsCollector | None = None


def _warning_record(
    warning_message: Any,
    when: str,
    nodeid: str | None,
) -> dict[str, Any]:
    warning = warning_message.message
    category = warning_message.category
    return {
        "category": getattr(category, "__name__", str(category)),
        "message": str(warning),
        "filename": getattr(warning_message, "filename", None),
        "lineno": getattr(warning_message, "lineno", None),
        "test_id": nodeid or None,
        "metadata": {"when": when},
    }


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _nearest_rank(values: list[float], percentile: float) -> float | None:
    """Return a nearest-rank percentile (1-based rank, no interpolation)."""
    if not values:
        return None
    if not 0 < percentile <= 1:
        raise ValueError("percentile must be greater than 0 and at most 1")
    ordered = sorted(values)
    rank = math.ceil(percentile * len(ordered))
    return ordered[rank - 1]


def _redact_args(args: tuple[str, ...] | list[str]) -> list[str]:
    """Keep invocation context without persisting common inline secrets."""
    redacted: list[str] = []
    redact_next = False
    for raw in args:
        arg = str(raw)
        if redact_next:
            redacted.append("[REDACTED]")
            redact_next = False
            continue
        if arg.lower() in _SECRET_FLAGS:
            redacted.append(arg)
            redact_next = True
            continue
        if _SECRET_ARG.search(arg) and "=" in arg:
            redacted.append(arg.split("=", 1)[0] + "=[REDACTED]")
            continue
        redacted.append(arg)
    return redacted


def _git_snapshot(root: Path) -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            completed = subprocess.run(
                ["git", *args],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return completed.stdout.strip()

    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    commit = git("rev-parse", "HEAD")
    status = git("status", "--porcelain")
    return {
        "branch": branch,
        "commit_sha": commit,
        "git_dirty": bool(status) if status is not None else None,
        "git_changed_file_count": (
            len(status.splitlines()) if status is not None else None
        ),
    }


def _peak_memory_bytes() -> int | None:
    """Return process peak RSS where the standard library exposes it."""
    try:
        import resource

        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, AttributeError, OSError, ValueError):
        return None
    if peak < 0:
        return None
    # Linux and the BSDs report KiB; macOS reports bytes.
    return peak if sys.platform == "darwin" else peak * 1024


def _category_for_item(item: Any) -> str:
    """Use an explicit QA category marker; never infer a category from names."""
    for marker in item.iter_markers():
        if marker.name not in {"qa_category", "category"}:
            continue
        value = marker.kwargs.get("name")
        if value is None and marker.args:
            value = marker.args[0]
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return "uncategorized"


def _phase_outcome(report: Any) -> str:
    if report.outcome == "skipped" and getattr(report, "wasxfail", None):
        return "xfailed"
    if report.outcome == "passed" and getattr(report, "wasxfail", None):
        return "xpassed"
    return report.outcome


def _final_test_status(reports: list[Any]) -> str:
    """Reduce all phase reports to one terminal status for a test attempt."""
    if any(report.when == "call" and report.outcome == "failed" for report in reports):
        return "failed"
    if any(
        report.when in {"setup", "teardown"} and report.outcome == "failed"
        for report in reports
    ):
        return "error"
    if any(_phase_outcome(report) == "xpassed" for report in reports):
        return "xpassed"
    if any(_phase_outcome(report) == "xfailed" for report in reports):
        return "xfailed"
    if any(report.outcome == "skipped" for report in reports):
        return "skipped"
    if any(report.when == "call" and report.outcome == "passed" for report in reports):
        return "passed"
    return "cancelled"


class QAMetricsCollector:
    """Collect one run summary and one result per pytest node ID."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.root = Path(str(config.rootpath))
        self.run_id = str(uuid.uuid4())
        self.store: QARunStore | None = None
        self.started_at: str | None = None
        self.started_monotonic: float | None = None
        self.started_cpu = 0.0
        self.collection_duration_ms: float | None = None
        self.collection_finished_monotonic: float | None = None
        self.first_test_started: float | None = None
        self.last_test_finished: float | None = None
        self.deselected_ids: set[str] = set()
        self.deselected_items: dict[str, Any] = {}
        self.collection_error_count = 0
        self.collection_errors: list[dict[str, str]] = []
        self.collection_skipped_count = 0
        self.items: dict[str, Any] = {}
        self.reports: dict[str, list[tuple[int, Any]]] = defaultdict(list)
        self.phase_attempts: dict[str, int] = defaultdict(lambda: 1)
        self.phase_seen: dict[str, set[str]] = defaultdict(set)
        self.warnings: list[dict[str, Any]] = []
        self.git = _git_snapshot(self.root)
        self.disabled_reason: str | None = None

    def pytest_sessionstart(self, session: Any) -> None:
        del session
        enabled = bool(getattr(self.config.option, "qa_metrics", False)) or (
            os.environ.get("HACHI_QA_METRICS") == "1"
        )
        if not enabled:
            self.disabled_reason = "opt-in not enabled"
            return
        if getattr(self.config.option, "collectonly", False):
            self.disabled_reason = "collection-only invocation"
            return

        workers = getattr(self.config.option, "numprocesses", None)
        if workers not in (None, 0, "0"):
            raise pytest.UsageError(
                "Hachi QA metrics aggregation does not support pytest-xdist yet. "
                "Run without -n or disable --qa-metrics."
            )

        self.started_at = _utc_now()
        self.started_monotonic = time.perf_counter()
        self.started_cpu = time.process_time()
        db_path = os.environ.get("HACHI_QA_METRICS_DB")
        try:
            self.store = QARunStore(db_path) if db_path else QARunStore()
            metadata = self._environment_metadata()
            self.store.record_run(
                {
                    "run_id": self.run_id,
                    "source": "pytest",
                    "branch": self.git["branch"],
                    "commit_sha": self.git["commit_sha"],
                    "started_at": self.started_at,
                    "completed_at": None,
                    "environment": platform.platform(),
                    "metadata": metadata,
                }
            )
        except Exception as exc:  # Metrics must not prevent the test suite running.
            self._write_diagnostic(f"could not start QA metrics collection: {exc}")
            if self.store is not None:
                self.store.close()
                self.store = None

    def pytest_collection_finish(self, session: Any) -> None:
        self.items = {item.nodeid: item for item in session.items}
        self.collection_finished_monotonic = time.perf_counter()
        if self.started_monotonic is not None:
            self.collection_duration_ms = (
                self.collection_finished_monotonic - self.started_monotonic
            ) * 1000

    def pytest_deselected(self, items: list[Any]) -> None:
        self.deselected_ids.update(item.nodeid for item in items)
        self.deselected_items.update({item.nodeid: item for item in items})

    def pytest_collectreport(self, report: Any) -> None:
        if report.failed:
            self.collection_error_count += 1
            self.collection_errors.append(
                {
                    "nodeid": str(getattr(report, "nodeid", "")),
                    "message": str(getattr(report, "longrepr", "collection failed")),
                }
            )
        elif report.skipped:
            self.collection_skipped_count += 1

    def pytest_runtest_logstart(self, nodeid: str, location: Any) -> None:
        del nodeid, location
        now = time.perf_counter()
        if self.first_test_started is None:
            self.first_test_started = now

    def pytest_runtest_logfinish(self, nodeid: str, location: Any) -> None:
        del nodeid, location
        self.last_test_finished = time.perf_counter()

    def pytest_runtest_logreport(self, report: Any) -> None:
        nodeid = report.nodeid
        phase = report.when
        if phase not in {"setup", "call", "teardown"}:
            return
        seen = self.phase_seen[nodeid]
        if (phase == "setup" and seen) or (phase == "call" and phase in seen):
            self.phase_attempts[nodeid] += 1
            seen.clear()
        attempt = self.phase_attempts[nodeid]
        seen.add(phase)
        self.reports[nodeid].append((attempt, report))

    def pytest_warning_recorded(
        self,
        warning_message: Any,
        when: str,
        nodeid: str | None,
        location: Any,
    ) -> None:
        del location
        self.warnings.append(_warning_record(warning_message, when, nodeid))

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        if self.store is None:
            return
        try:
            completed_monotonic = time.perf_counter()
            completed_at = _utc_now()
            if self.started_monotonic is None or self.started_at is None:
                raise RuntimeError("QA metrics session was not initialized")
            wall_duration_ms = (completed_monotonic - self.started_monotonic) * 1000
            collection_duration_ms = self.collection_duration_ms
            if collection_duration_ms is None:
                collection_duration_ms = wall_duration_ms if not self.reports else 0.0

            test_results: list[dict[str, Any]] = []
            phase_results: list[dict[str, Any]] = []
            durations: list[float] = []
            counts: dict[str, int] = defaultdict(int)
            category_counts: dict[str, int] = defaultdict(int)

            for nodeid, attempt_reports in self.reports.items():
                latest_attempt = max(attempt for attempt, _ in attempt_reports)
                latest_reports = [
                    report
                    for attempt, report in attempt_reports
                    if attempt == latest_attempt
                ]
                status = _final_test_status(latest_reports)
                attempt_count = max(attempt for attempt, _ in attempt_reports)
                if attempt_count > 1 and status == "passed":
                    status = "flaky"
                counts[status] += 1
                item = self.items.get(nodeid)
                category = (
                    _category_for_item(item) if item is not None else "uncategorized"
                )
                category_counts[category] += 1
                file_path = None
                test_name = nodeid.rsplit("::", 1)[-1]
                markers: list[str] = []
                if item is not None:
                    try:
                        file_path = str(Path(str(item.path)).relative_to(self.root))
                    except ValueError:
                        file_path = str(item.path)
                    test_name = item.name
                    markers = sorted({marker.name for marker in item.iter_markers()})

                total_test_duration = 0.0
                failure_messages: list[str] = []
                for attempt, report in attempt_reports:
                    duration_ms = max(0.0, float(report.duration) * 1000)
                    total_test_duration += duration_ms
                    phase_results.append(
                        {
                            "test_id": nodeid,
                            "attempt": attempt,
                            "phase": report.when,
                            "outcome": _phase_outcome(report),
                            "duration_ms": duration_ms,
                            "failure_message": getattr(report, "longreprtext", None)
                            if report.outcome == "failed"
                            else None,
                            "metadata": {
                                "wasxfail": getattr(report, "wasxfail", None),
                                "skip_reason": (
                                    str(getattr(report, "longreprtext", ""))
                                    if report.outcome == "skipped"
                                    else None
                                ),
                                "sections": [
                                    name for name, _ in getattr(report, "sections", [])
                                ],
                            },
                        }
                    )
                    if report.outcome == "failed":
                        failure = getattr(report, "longreprtext", None)
                        if failure:
                            failure_messages.append(str(failure))

                durations.append(total_test_duration)
                test_results.append(
                    {
                        "test_id": nodeid,
                        "category": category,
                        "file_path": file_path,
                        "test_name": test_name,
                        "status": status,
                        "duration_ms": total_test_duration,
                        "failure_message": "\n\n".join(failure_messages) or None,
                        "metadata": {
                            "attempt_count": attempt_count,
                            "markers": markers,
                        },
                    }
                )

            passed = counts["passed"]
            failed = counts["failed"]
            skipped = counts["skipped"]
            errors = counts["error"]
            xfailed = counts["xfailed"]
            xpassed = counts["xpassed"]
            other_outcomes = counts["cancelled"] + counts["pending"] + counts["flaky"]
            total = len(test_results)
            executed = len(self.reports)
            collected = len(self.items) + len(self.deselected_ids)
            execution_duration_ms = 0.0
            if self.first_test_started is not None:
                execution_end = self.last_test_finished or completed_monotonic
                execution_duration_ms = max(
                    0.0, (execution_end - self.first_test_started) * 1000
                )

            average = statistics.fmean(durations) if durations else None
            summary = {
                "collected": collected,
                "deselected": len(self.deselected_ids),
                "executed": executed,
                "collection_errors": self.collection_error_count,
                "collection_duration_ms": collection_duration_ms,
                "execution_duration_ms": execution_duration_ms,
                "test_duration_sum_ms": sum(durations),
                "avg_test_duration_ms": average,
                "median_test_duration_ms": (
                    statistics.median(durations) if durations else None
                ),
                "p95_test_duration_ms": _nearest_rank(durations, 0.95),
                "min_test_duration_ms": min(durations) if durations else None,
                "max_test_duration_ms": max(durations) if durations else None,
                "process_cpu_time_ms": max(
                    0.0, (time.process_time() - self.started_cpu) * 1000
                ),
                "peak_memory_bytes": _peak_memory_bytes(),
                "warning_count": len(self.warnings),
            }
            discovered_items = list(self.items.values()) + list(
                self.deselected_items.values()
            )
            discovered_files = {
                str(item.path)
                for item in discovered_items
                if getattr(item, "path", None) is not None
            }
            retried_test_count = sum(
                1 for result in test_results if result["metadata"]["attempt_count"] > 1
            )
            retry_attempt_count = sum(
                max(0, result["metadata"]["attempt_count"] - 1)
                for result in test_results
            )
            metrics = [
                {
                    "metric_name": "collection_skipped_count",
                    "value": self.collection_skipped_count,
                    "unit": "collection_reports",
                },
                {
                    "metric_name": "cpu_count",
                    "value": os.cpu_count() or 0,
                    "unit": "cores",
                },
                {
                    "metric_name": "test_file_count",
                    "value": len(discovered_files),
                    "unit": "files",
                },
                {
                    "metric_name": "retried_test_count",
                    "value": retried_test_count,
                    "unit": "tests",
                },
                {
                    "metric_name": "retry_attempt_count",
                    "value": retry_attempt_count,
                    "unit": "attempts",
                },
            ]
            metrics.extend(
                {
                    "metric_name": "test_count_by_category",
                    "value": count,
                    "unit": "tests",
                    "dimensions": {"category": category},
                }
                for category, count in sorted(category_counts.items())
            )
            metrics.extend(
                {
                    "metric_name": "collection_error",
                    "value": error["message"],
                    "unit": "text",
                    "dimensions": {
                        "nodeid": error["nodeid"],
                        "error_index": error_index,
                    },
                }
                for error_index, error in enumerate(self.collection_errors)
            )
            metrics.append(
                {
                    "metric_name": "git_dirty",
                    "value": str(self.git["git_dirty"]).lower(),
                    "unit": "boolean",
                }
            )

            self.store.complete_run(
                self.run_id,
                completed_at=completed_at,
                duration_ms=wall_duration_ms,
                total=total,
                passed=passed,
                failed=failed,
                skipped=skipped,
                errors=errors,
                xfailed=xfailed,
                xpassed=xpassed,
                other_outcomes=other_outcomes,
                exit_code=int(exitstatus),
                test_results=test_results,
                summary=summary,
                phase_results=phase_results,
                warnings=self.warnings,
                metrics=metrics,
            )

            try:
                generate_qa_report(
                    self.run_id,
                    report_type="Full_QA",
                    output_dir=self.root / "reports",
                    store=self.store,
                )
                retain_qa_reports(
                    self.root / "reports",
                    self.store,
                    limit=10,
                )
            except Exception as report_exc:
                self._write_diagnostic(
                    f"QA report generation failed for "
                    f"{self.run_id}: {report_exc}"
                )
        except Exception as exc:  # Do not turn a test result into a suite failure.
            self._write_diagnostic(
                f"could not finalize QA metrics run {self.run_id}: {exc}"
            )
        finally:
            self.store.close()
            self.store = None

    def _environment_metadata(self) -> dict[str, Any]:
        try:
            import pytest as pytest_package

            pytest_version = pytest_package.__version__
        except (ImportError, AttributeError):
            pytest_version = "unknown"
        invocation_args = tuple(getattr(self.config.invocation_params, "args", ()))
        plugin_names = sorted(
            str(name) for name, _plugin in self.config.pluginmanager.list_name_plugin()
        )
        lockfile = self.root / "uv.lock"
        lockfile_sha256 = None
        if lockfile.is_file():
            try:
                lockfile_sha256 = hashlib.sha256(lockfile.read_bytes()).hexdigest()
            except OSError:
                pass
        return {
            "collector_version": 1,
            "python_version": platform.python_version(),
            "pytest_version": pytest_version,
            "platform": platform.platform(),
            "system": platform.system(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "pytest_args": _redact_args(invocation_args),
            "pytest_config": str(self.config.inipath) if self.config.inipath else None,
            "uv_lock_sha256": lockfile_sha256,
            "cwd": os.getcwd(),
            "plugins": plugin_names,
            "git": self.git,
            "environment_flags": {
                "HACHI_DISABLE_DOTENV_AUTOLOAD": os.environ.get(
                    "HACHI_DISABLE_DOTENV_AUTOLOAD"
                )
            },
        }

    def _write_diagnostic(self, message: str) -> None:
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(f"[hachi-qa-metrics] {message}", red=True)
        else:
            warnings.warn(message, RuntimeWarning, stacklevel=2)


def pytest_addoption(parser: Any) -> None:
    """Expose explicit opt-in for repository-local QA metrics."""
    group = parser.getgroup("hachi")
    group.addoption(
        "--qa-metrics",
        action="store_true",
        default=False,
        help="persist this pytest run and generate a standalone QA report",
    )


def pytest_configure(config: Any) -> None:
    """Register the collector only when explicitly enabled."""
    global _COLLECTOR
    enabled = bool(getattr(config.option, "qa_metrics", False)) or (
        os.environ.get("HACHI_QA_METRICS") == "1"
    )
    if not enabled:
        return
    if config.pluginmanager.get_plugin("hachi-qa-metrics-collector") is not None:
        return
    collector = QAMetricsCollector(config)
    _COLLECTOR = collector
    # pytest_warning_recorded is a historic hook. Registering this plugin
    # replays warnings emitted before collector registration.
    config.pluginmanager.register(collector, "hachi-qa-metrics-collector")


def pytest_unconfigure(config: Any) -> None:
    """Reset module state so repeated pytest.main() calls remain isolated."""
    del config
    global _COLLECTOR
    _COLLECTOR = None
