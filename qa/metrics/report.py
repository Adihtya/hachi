"""Standalone HTML reports for persisted Hachi QA runs."""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from qa.metrics.run_store import QARunStore

_REPORT_TYPE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        result = json.loads(value) if isinstance(value, str) else {}
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def _e(value: Any) -> str:
    return "N/A" if value is None or value == "" else html.escape(str(value), quote=True)


def _format_duration_ms(value: Any) -> str:
    """Format milliseconds as HH:MM:SS for report presentation."""
    if value is None:
        return "N/A"
    try:
        seconds = max(0, int(float(value) / 1000))
    except (TypeError, ValueError):
        return _e(value)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _fmt(value: Any, suffix: str = "") -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):,.2f}{suffix}"
    except (TypeError, ValueError):
        return _e(value)


def _time(value: Any) -> str:
    if not value:
        return "N/A"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return _e(parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"))
    except (TypeError, ValueError):
        return _e(value)


def _table(
    headers: list[str],
    rows: list[list[str]],
    empty: str,
    row_attributes: list[str] | None = None,
) -> str:
    th = "".join(f"<th>{_e(h)}</th>" for h in headers)
    if rows:
        body = "".join(
            f"<tr{row_attributes[index] if row_attributes and index < len(row_attributes) else ''}>"
            + "".join(f"<td>{cell}</td>" for cell in row)
            + "</tr>"
            for index, row in enumerate(rows)
        )
    else:
        body = f'<tr><td colspan="{len(headers)}" class="muted">{_e(empty)}</td></tr>'
    return (
        "<div class='table-scroll'><table><thead><tr>"
        f"{th}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _category_summary(results: list[dict[str, Any]]) -> list[list[str]]:
    """Aggregate persisted test outcomes by QA category."""
    statuses = (
        "passed",
        "failed",
        "error",
        "skipped",
        "xfailed",
        "xpassed",
        "flaky",
    )
    counts: dict[str, dict[str, int]] = {}

    for result in results:
        category = str(result.get("category") or "uncategorized")
        status = str(result.get("status") or "other").lower()

        if category not in counts:
            counts[category] = {
                "total": 0,
                **{name: 0 for name in statuses},
                "other": 0,
            }

        counts[category]["total"] += 1
        if status in statuses:
            counts[category][status] += 1
        else:
            counts[category]["other"] += 1

    rows: list[list[str]] = []
    for category, values in sorted(counts.items()):
        total = values["total"]
        pass_rate = values["passed"] / total * 100 if total else 0.0

        rows.append(
            [
                _e(category),
                str(total),
                str(values["passed"]),
                str(values["failed"]),
                str(values["error"]),
                str(values["skipped"]),
                str(values["xfailed"]),
                str(values["xpassed"]),
                str(values["flaky"]),
                str(values["other"]),
                f"{pass_rate:.1f}%",
            ]
        )

    return rows


def _category_distribution_html(results: list[dict[str, Any]]) -> str:
    """Render a compact horizontal distribution chart from persisted categories."""
    counts: dict[str, int] = {}
    for result in results:
        category = str(result.get("category") or "uncategorized")
        counts[category] = counts.get(category, 0) + 1

    if not counts:
        return '<p class="subnote">No categorized test results were persisted.</p>'

    maximum = max(counts.values())
    rows = []
    for category, count in sorted(counts.items(), key=lambda item: (-item[1], item[0].lower())):
        width = count / maximum * 100 if maximum else 0
        rows.append(
            '<div class="category-bar-row">'
            f'<span class="category-bar-label" title="{_e(category)}">{_e(category)}</span>'
            f'<div class="bar"><i style="width:{width:.2f}%"></i></div>'
            f"<b>{count:,}</b></div>"
        )
    return "".join(rows)


def _category_filter_options(results: list[dict[str, Any]]) -> str:
    categories = sorted(
        {str(result.get("category") or "uncategorized") for result in results},
        key=str.lower,
    )
    return "".join(
        f'<option value="{_e(category)}">{_e(category)}</option>' for category in categories
    )


def _grouped_results_html(results: list[dict[str, Any]]) -> tuple[str, int, int]:
    """Group results by their persisted parent folder, then source file."""
    folders: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for result in results:
        file_path = str(result.get("file_path") or "unknown")
        folder = str(Path(file_path).parent).replace("\\", "/")
        folders.setdefault(folder, {}).setdefault(file_path, []).append(result)

    rendered_folders: list[str] = []
    for folder, files in sorted(folders.items(), key=lambda item: item[0].lower()):
        folder_results = [row for rows in files.values() for row in rows]
        folder_counts: dict[str, int] = {}
        for row in folder_results:
            status = str(row.get("status") or "unknown").lower()
            folder_counts[status] = folder_counts.get(status, 0) + 1

        rendered_files: list[str] = []
        for file_path, rows in sorted(files.items(), key=lambda item: item[0].lower()):
            test_rows: list[list[str]] = []
            test_row_attributes: list[str] = []
            file_counts: dict[str, int] = {}
            for row in rows:
                status = str(row.get("status") or "unknown").lower()
                file_counts[status] = file_counts.get(status, 0) + 1
                failure = row.get("failure_message")
                category = str(row.get("category") or "uncategorized")
                test_name = str(row.get("test_name") or "")
                test_row_attributes.append(
                    " data-test-row"
                    f' data-status="{_e(status)}"'
                    f' data-category="{_e(category)}"'
                    f' data-search="{_e((test_name + " " + file_path).lower())}"'
                )
                test_rows.append(
                    [
                        f'<span class="status status-{_e(status)}">{_e(status.upper())}</span>',
                        _e(test_name),
                        _e(category),
                        _fmt(row.get("duration_ms"), " ms"),
                        f'<pre class="failure-text">{_e(failure)}</pre>' if failure else "-",
                    ]
                )

            file_failed = file_counts.get("failed", 0) + file_counts.get("error", 0)
            file_label = Path(file_path).name
            file_table = _table(
                ["Status", "Test", "Category", "Duration", "Failure detail"],
                test_rows,
                "No test results persisted for this file.",
                row_attributes=test_row_attributes,
            )
            search_text = " ".join(str(row.get("test_name") or "") for row in rows)
            rendered_files.append(
                f'<details class="file-group" '
                f'data-search="{_e((file_path + " " + search_text).lower())}">'
                '<summary class="file-summary">'
                f'<span class="file-title"><strong>{_e(file_label)}</strong>'
                f"<small>{_e(file_path)}</small></span>"
                '<span class="file-stats">'
                f"<span>{len(rows):,} tests</span>"
                f'<span class="good">{file_counts.get("passed", 0):,} passed</span>'
                f'<span class="bad">{file_failed:,} failed</span>'
                f'<span class="warn">{file_counts.get("skipped", 0):,} skipped</span>'
                "</span></summary>"
                f"{file_table}</details>"
            )

        folder_failed = folder_counts.get("failed", 0) + folder_counts.get("error", 0)
        rendered_folders.append(
            f'<details class="folder-group" data-search="{_e(folder.lower())}">'
            '<summary class="folder-summary">'
            f"<span><strong>{_e(folder)}</strong>"
            f"<small>{len(files):,} files · {len(folder_results):,} tests</small></span>"
            '<span class="file-stats">'
            f'<span class="good">{folder_counts.get("passed", 0):,} passed</span>'
            f'<span class="bad">{folder_failed:,} failed</span>'
            f'<span class="warn">{folder_counts.get("skipped", 0):,} skipped</span>'
            "</span></summary>"
            f'<div class="folder-files">{"".join(rendered_files)}</div></details>'
        )
    return "".join(rendered_folders), len(folders), len({r.get("file_path") for r in results})


def _render(
    run: dict[str, Any],
    results: list[dict[str, Any]],
    phases: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    metrics: list[dict[str, Any]],
    report_type: str,
    generated_at: datetime,
    reconciliation: dict[str, Any],
) -> str:
    metadata = _obj(run.get("metadata_json"))
    total = int(run.get("total") or 0)
    passed = int(run.get("passed") or 0)
    failed = int(run.get("failed") or 0)
    skipped = int(run.get("skipped") or 0)
    errors = int(run.get("errors") or 0)
    xfailed = int(run.get("xfailed") or 0)
    xpassed = int(run.get("xpassed") or 0)
    other = int(run.get("other_outcomes") or 0)
    failure_total = failed + errors
    ok = not (failure_total or run.get("exit_code") not in (0, None))
    status = "PASSED" if ok else "FAILED"
    status_class = "passed" if ok else "failed"
    recon = (
        "Matched"
        if reconciliation.get("matches") is True
        else "Mismatch"
        if reconciliation.get("matches") is False
        else "No per-test details"
    )

    def metric_card(label: str, value: Any, tone: str = "") -> str:
        return (
            f'<div class="card"><span>{_e(label)}</span>'
            f'<strong class="{tone}">{_e(value)}</strong></div>'
        )

    non_skipped = max(total - skipped, 0)
    all_results_rate = passed / total * 100 if total else None
    non_skipped_rate = passed / non_skipped * 100 if non_skipped else None

    cards = "".join(
        [
            metric_card("Total tests", f"{total:,}"),
            metric_card("Passed", f"{passed:,}", "green"),
            metric_card("Failed", f"{failed:,}", "red" if failed else "green"),
            metric_card("Errors", f"{errors:,}", "red" if errors else ""),
            metric_card("Skipped", f"{skipped:,}", "orange" if skipped else ""),
            metric_card("Warnings", f"{int(run.get('warning_count') or 0):,}"),
            metric_card(
                "Pass rate · all results",
                f"{all_results_rate:.1f}%" if all_results_rate is not None else "N/A",
            ),
            metric_card(
                "Pass rate · excluding skipped",
                f"{non_skipped_rate:.1f}%" if non_skipped_rate is not None else "N/A",
            ),
        ]
    )

    outcomes = [
        ("Passed", passed, "passed"),
        ("Failed", failed, "failed"),
        ("Errors", errors, "error"),
        ("Skipped", skipped, "skipped"),
        ("XFailed", xfailed, "xfailed"),
        ("XPassed", xpassed, "xpassed"),
        ("Other", other, "other"),
    ]
    outcome_rows = "".join(
        (
            f'<div class="outcome-row"><span>{label}</span>'
            f'<div class="bar"><i class="{css}" '
            f'style="width:{(count / total * 100) if total else 0:.2f}%"></i></div>'
            f"<b>{count:,}</b></div>"
        )
        for label, count, css in outcomes
        if count or label in {"Passed", "Failed", "Skipped"}
    )

    durations = []
    for row in results:
        try:
            if row.get("duration_ms") is not None:
                durations.append((float(row["duration_ms"]), row))
        except (TypeError, ValueError):
            continue
    slowest = sorted(durations, key=lambda item: item[0], reverse=True)[:10]
    slow_rows = [
        [
            str(index),
            _e(row.get("test_name")),
            _e(row.get("file_path")),
            _fmt(duration, " ms"),
            (
                f'<span class="status status-'
                f'{_e(str(row.get("status") or "unknown").lower())}">'
                f"{_e(str(row.get('status') or 'unknown').upper())}</span>"
            ),
        ]
        for index, (duration, row) in enumerate(slowest, 1)
    ]
    slow_table = _table(
        ["#", "Test", "File", "Duration", "Status"],
        slow_rows,
        "No per-test duration measurements were persisted.",
    )

    insight_cards = "".join(
        [
            metric_card("Total run duration", _format_duration_ms(run.get("duration_ms"))),
            metric_card("Average test duration", _fmt(run.get("avg_test_duration_ms"), " ms")),
            metric_card("P95 test duration", _fmt(run.get("p95_test_duration_ms"), " ms")),
            metric_card("Peak memory", _fmt(run.get("peak_memory_bytes"), " bytes")),
        ]
    )

    category_summary_html = _table(
        [
            "QA Category",
            "Total",
            "Passed",
            "Failed",
            "Errors",
            "Skipped",
            "XFailed",
            "XPassed",
            "Flaky",
            "Other",
            "Pass Rate",
        ],
        _category_summary(results),
        "No categorized test results were persisted.",
    )
    category_distribution_html = _category_distribution_html(results)
    category_filter_options = _category_filter_options(results)
    folder_html, folder_count, file_count = _grouped_results_html(results)
    failure_rows = [
        [
            _e(r.get("test_id")),
            _e(r.get("status")),
            _e(r.get("file_path")),
            f'<pre class="failure-text">{_e(r.get("failure_message"))}</pre>',
        ]
        for r in results
        if r.get("status") in {"failed", "error", "xpassed", "flaky"} or r.get("failure_message")
    ]
    phase_rows = [
        [
            _e(p.get("test_id")),
            _e(p.get("attempt")),
            _e(p.get("phase")),
            _e(p.get("outcome")),
            _fmt(p.get("duration_ms"), " ms"),
            (
                f'<pre class="failure-text">{_e(p.get("failure_message"))}</pre>'
                if p.get("failure_message")
                else "-"
            ),
        ]
        for p in phases
    ]
    warning_rows = [
        [
            _e(w.get("category")),
            _e(w.get("message")),
            _e(w.get("filename")),
            _e(w.get("lineno")),
            _e(w.get("test_id")),
        ]
        for w in warnings
    ]
    metric_rows = []
    for metric in metrics:
        value = metric.get("value_numeric")
        if value is None:
            value = metric.get("value_text")
        unit = metric.get("unit")
        dims = _obj(metric.get("dimensions_json"))
        metric_rows.append(
            [
                _e(metric.get("metric_name")),
                _e(value) + (f" {_e(unit)}" if unit else ""),
                f"<pre>{_e(json.dumps(dims, sort_keys=True))}</pre>",
            ]
        )

    git = metadata.get("git") if isinstance(metadata.get("git"), dict) else {}
    env_rows = [
        ["Platform", _e(run.get("environment"))],
        ["Python", _e(metadata.get("python_version"))],
        ["Pytest", _e(metadata.get("pytest_version"))],
        ["OS", _e(metadata.get("system"))],
        ["Architecture", _e(metadata.get("machine"))],
        ["CPU cores", _e(metadata.get("cpu_count"))],
        ["Git branch", _e(run.get("branch"))],
        ["Git commit", _e(run.get("commit_sha"))],
        ["Git dirty", _e(git.get("git_dirty"))],
        ["Changed files", _e(git.get("git_changed_file_count"))],
        ["uv.lock SHA256", _e(metadata.get("uv_lock_sha256"))],
        ["Pytest args", _e(metadata.get("pytest_args"))],
        ["Plugins", _e(metadata.get("plugins"))],
    ]
    timing_rows = [
        [
            label,
            _format_duration_ms(run.get(key)) if key == "duration_ms" else _fmt(run.get(key), unit),
        ]
        for label, key, unit in [
            ("Wall duration", "duration_ms", " ms"),
            ("Collection duration", "collection_duration_ms", " ms"),
            ("Execution duration", "execution_duration_ms", " ms"),
            ("Sum of test durations", "test_duration_sum_ms", " ms"),
            ("Median test duration", "median_test_duration_ms", " ms"),
            ("Minimum test duration", "min_test_duration_ms", " ms"),
            ("Maximum test duration", "max_test_duration_ms", " ms"),
            ("Process CPU time", "process_cpu_time_ms", " ms"),
            ("Peak memory", "peak_memory_bytes", " bytes"),
        ]
    ]
    meta_text = json.dumps(metadata, indent=2, sort_keys=True, default=str)
    generated_label = generated_at.strftime("%d-%m-%Y %H:%M:%S %Z")
    report_heading = _e(report_type.replace("_", " "))
    run_id = _e(run.get("run_id"))
    started = _time(run.get("started_at"))
    completed = _time(run.get("completed_at"))
    branch = _e(run.get("branch"))
    commit = _e(run.get("commit_sha"))
    summary_note = (
        f"Result reconciliation: {recon} · "
        f"Stored rows: {_e(reconciliation.get('stored_result_count'))} · "
        f"Summary total: {_e(reconciliation.get('summary_total'))}"
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hachi {report_heading} Test Report</title>
<style>
:root {{
 --text:#172033;--muted:#64748b;--border:#dbe3ec;--bg:#f4f7fb;
 --card:#fff;--green:#16a34a;--red:#ef2d2d;--orange:#d97706;
 --blue:#2563eb;--cyan:#0891b2;--purple:#7c3aed;
 --shadow:0 8px 26px rgba(15,23,42,.06)
}}
*{{box-sizing:border-box}}
body{{margin:0;
background:var(--bg);
color:var(--text);
font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;
font-size:14px;
line-height:1.5}}
.container{{max-width:1720px;margin:auto;padding:28px}}
.header,.section,.folder-group,.file-group{{background:var(--card);
border:1px solid var(--border);
border-radius:14px;
box-shadow:var(--shadow)}}
.header{{padding:26px}}
.eyebrow{{font-size:11px;
font-weight:800;
letter-spacing:1.3px;
color:var(--muted);
text-transform:uppercase}}
.header h1{{margin:6px 0;font-size:30px;line-height:1.2}}
.subtitle{{font-size:13px;color:var(--muted);overflow-wrap:anywhere}}
.header-meta{{display:grid;
grid-template-columns:repeat(4,minmax(0,1fr));
gap:10px;
margin-top:18px}}
.meta-card,.card{{border:1px solid var(--border);
border-radius:10px;
background:#fbfcfe;
padding:14px;
min-width:0}}
.meta-card span,.card span{{display:block;
color:var(--muted);
font-size:10px;
text-transform:uppercase;
font-weight:800;
letter-spacing:.4px}}
.meta-card strong{{display:block;margin-top:6px;font-size:13px;overflow-wrap:anywhere}}
.cards{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:18px}}
.card strong{{display:block;font-size:25px;margin-top:5px;overflow-wrap:anywhere}}
.green{{color:var(--green)}}.red{{color:var(--red)}}.orange{{color:var(--orange)}}
.pill{{display:inline-flex;padding:5px 10px;border-radius:999px;font-size:10px;font-weight:850}}
.pill.passed{{color:#15803d;background:#dcfce7}}.pill.failed{{color:#b91c1c;background:#fee2e2}}
.section{{padding:20px;margin-top:14px}}
.section h2{{margin:0 0 14px;font-size:16px;letter-spacing:.2px}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
.outcome-row{{display:grid;
grid-template-columns:90px 1fr 55px;
gap:10px;
align-items:center;
padding:7px 0;
font-size:12px}}
.category-bar-row{{display:grid;
grid-template-columns:minmax(120px,190px) 1fr 48px;
gap:10px;
align-items:center;
padding:5px 0;
font-size:11px}}
.category-bar-label{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.category-bar-row .bar{{height:10px}}
.category-bar-row .bar i{{background:var(--purple)}}
.category-bar-row b{{text-align:right;font-variant-numeric:tabular-nums}}
tr[hidden]{{display:none}}
.bar{{height:8px;background:#e9eef3;border-radius:99px;overflow:hidden}}
.bar i{{display:block;height:100%;background:var(--blue)}}
.bar i.passed{{background:var(--green)}}
.bar i.failed,.bar i.error,.bar i.xpassed{{background:var(--red)}}
.bar i.skipped,.bar i.xfailed{{background:var(--orange)}}
.toolbar{{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin-bottom:14px}}
.toolbar input,.toolbar select{{height:40px;
border:1px solid #cfd8e3;
border-radius:8px;
background:#fff;
padding:0 11px;
font-size:12px}}
.toolbar input{{min-width:min(360px,100%);flex:1}}
.button{{border:1px solid #cfd8e3;
border-radius:8px;
background:#fff;
color:#1e3a5f;
padding:9px 12px;
font-size:11px;
font-weight:800;
cursor:pointer}}
.button.primary{{background:#122b49;color:#fff;border-color:#122b49}}
.folder-group,.file-group{{margin:10px 0;overflow:hidden;box-shadow:none}}
.folder-summary,.file-summary{{display:flex;
justify-content:space-between;
align-items:center;
gap:14px;
cursor:pointer;
list-style:none;
padding:14px 16px;
background:#f8fafc;
border-bottom:1px solid var(--border)}}
.folder-summary::-webkit-details-marker,.file-summary::-webkit-details-marker{{display:none}}
.folder-summary strong,.file-summary strong{{font-size:13px}}
.folder-summary small,.file-summary small{{display:block;
color:var(--muted);
font-size:10px;
margin-top:3px;
overflow-wrap:anywhere}}
.folder-files{{padding:0 12px 10px}}
.file-group{{border-radius:9px}}
.file-summary{{background:#fff;padding:12px 14px}}
.file-stats{{display:flex;gap:8px 12px;flex-wrap:wrap;color:var(--muted);font-size:10px}}
.good{{color:#15803d;
font-weight:800}}.bad{{color:#b91c1c;
font-weight:800}}.warn{{color:#a16207;
font-weight:800}}
.status{{display:inline-flex;
padding:4px 7px;
border-radius:999px;
font-size:9px;
font-weight:850;
white-space:nowrap}}
.status-passed{{color:#15803d;
background:#dcfce7}}.status-failed,.status-error,.status-xpassed{{color:#b91c1c;
background:#fee2e2}}
.status-skipped,.status-xfailed{{color:#526173;
background:#eef2f7}}.status-unknown{{color:#475569;
background:#e2e8f0}}
.table-scroll{{overflow:auto}}
table{{width:100%;border-collapse:collapse}}
th,td{{padding:10px;
border-bottom:1px solid #e8edf3;
text-align:left;
vertical-align:top;
font-size:11px}}
th{{background:#f7f9fb;
color:var(--muted);
text-transform:uppercase;
font-size:9px;
letter-spacing:.45px;
white-space:nowrap}}
.failure-text{{margin:0;
white-space:pre-wrap;
word-break:break-word;
background:#0f172a;
color:#dbeafe;
padding:10px;
border-radius:7px;
max-height:260px;
overflow:auto;
font:10px/1.5 ui-monospace,monospace}}
details.technical{{border:1px solid var(--border);
border-radius:9px;
padding:12px;
margin-top:9px;
background:#fbfcfe}}
details.technical summary{{cursor:pointer;font-size:12px;font-weight:800;color:#334155}}
.subnote{{color:var(--muted);font-size:11px;margin:9px 0}}
footer{{text-align:center;color:var(--muted);font-size:11px;padding:18px}}
@media(max-width:1100px){{
 .cards{{grid-template-columns:repeat(4,minmax(0,1fr))}}
 .header-meta{{grid-template-columns:repeat(2,minmax(0,1fr))}}
}}
@media(max-width:650px){{
 .container{{padding:10px}}
 .header{{padding:17px}}
 .header h1{{font-size:24px}}
 .cards{{grid-template-columns:repeat(2,minmax(0,1fr))}}
 .grid2{{grid-template-columns:1fr}}
 .header-meta{{grid-template-columns:1fr}}
 .section{{padding:14px}}
}}
@media print{{
 body{{background:#fff}}
 .container{{max-width:none;padding:0}}
 .header,.section,.folder-group,.file-group{{box-shadow:none;break-inside:avoid}}
 .toolbar,.button{{display:none}}
 .folder-group,.file-group{{break-inside:auto}}
 details{{break-inside:avoid}}
}}
</style>
</head>
<body>
<main class="container">
<header class="header">
<div class="eyebrow">Hachi · Quality Engineering</div>
<h1>{report_heading} Test Report</h1>
<p class="subtitle"><span class="pill {status_class}">{status}</span>
&nbsp; Generated {_e(generated_label)} · Source {_e(run.get("source"))}</p>
<div class="header-meta">
<div class="meta-card"><span>Run ID</span><strong>{run_id}</strong></div>
<div class="meta-card"><span>Started</span><strong>{started}</strong></div>
<div class="meta-card"><span>Completed</span><strong>{completed}</strong></div>
<div class="meta-card"><span>Branch / Commit</span><strong>{branch}<br>{commit}</strong></div>
</div>
<div class="cards">{cards}</div>
</header>

<section class="section">
<h2>EXECUTION SUMMARY</h2>
<div class="grid2">
<div><h3>Outcome distribution</h3>{outcome_rows}</div>
<div class="quality-card"><strong>{failure_total:,}</strong><span>Failed and error outcomes</span>
<p class="subnote">{_e(summary_note)}</p>
<p class="subnote">
Collected: {_e(run.get("collected"))} · Executed: {_e(run.get("executed"))}
· Deselected: {_e(run.get("deselected"))} · Exit code: {_e(run.get("exit_code"))}
</p>
</div>
</div>
</section>

<section class="section">
<h2>QA CATEGORY SUMMARY</h2>
<p class="subnote">
Test outcomes grouped by the resolved QA category. M4 module classifications
are used when no explicit pytest category marker is present.
</p>
<div class="grid2">
<div><h3>Category distribution</h3>{category_distribution_html}</div>
<div><h3>Category totals</h3>{category_summary_html}</div>
</div>
</section>

<section class="section">
<h2>EXECUTION INSIGHTS</h2>
<div class="cards" style="grid-template-columns:repeat(4,minmax(0,1fr))">{insight_cards}</div>
<h3 class="details-section-title">SLOWEST TESTS</h3>
{slow_table}
</section>

<section class="section" id="test-results">
<h2>TEST RESULTS · {_e(f"{len(results):,}")} TESTS · GROUPED BY FOLDER</h2>
<div class="toolbar">
<input id="qa-search" type="search" placeholder="Search test, file or folder">
<select id="qa-status">
<option value="">All statuses</option>
<option value="passed">Passed</option>
<option value="failed">Failed</option>
<option value="error">Error</option>
<option value="skipped">Skipped</option>
<option value="xfailed">XFailed</option>
<option value="xpassed">XPassed</option>
<option value="flaky">Flaky</option>
</select>
<select id="qa-category">
<option value="">All QA categories</option>
{category_filter_options}
</select>
<button class="button" id="expand-all" type="button">Expand all</button>
<button class="button" id="collapse-all" type="button">Collapse all</button>
</div>
<p class="subnote" id="filter-note">
{folder_count} folders · {file_count} files · {len(results):,} test results.
Search, status and category filters operate on individual persisted test records.
</p>
{folder_html or '<p class="subnote">No individual test results were persisted.</p>'}
</section>

<section class="section">
<h2>FAILURE ANALYSIS</h2>
<p class="subnote">
Failure categories and severity are not inferred. This section shows the persisted
test outcome and diagnostic text only.
</p>
{
        _table(
            ["Test ID", "Status", "File", "Failure detail"],
            failure_rows,
            "No failed or error test records.",
        )
    }
</section>

<section class="section">
<h2>HISTORICAL QUALITY CONTEXT</h2>
<p class="subnote">
Historical comparison is unavailable in this report. The current report API reads
the selected run; it does not query prior runs. No trend or baseline values are fabricated.
</p>
</section>

<section class="section">
<h2>TECHNICAL DETAILS</h2>
<details class="technical">
<summary>Execution timing and resource measurements</summary>
{_table(["Metric", "Value"], timing_rows, "No timing measurements persisted.")}
</details>
<details class="technical">
<summary>Test phase details · {_e(f"{len(phases):,}")} records</summary>
{
        _table(
            ["Test ID", "Attempt", "Phase", "Outcome", "Duration", "Failure"],
            phase_rows,
            "No phase timing records.",
        )
    }
</details>
<details class="technical">
<summary>Warnings · {_e(f"{len(warnings):,}")}</summary>
{
        _table(
            ["Category", "Message", "Source file", "Line", "Test ID"],
            warning_rows,
            "No warnings were persisted.",
        )
    }
</details>
<details class="technical">
<summary>Additional metrics · {_e(f"{len(metrics):,}")}</summary>
{
        _table(
            ["Metric", "Value", "Dimensions"],
            metric_rows,
            "No additional metrics were persisted.",
        )
    }
</details>
<details class="technical">
<summary>Environment</summary>
{_table(["Property", "Value"], env_rows, "No environment metadata.")}
</details>
<details class="technical">
<summary>Persisted run metadata</summary>
<pre class="failure-text">{_e(meta_text)}</pre>
</details>
</section>
<footer>
Generated from Hachi QARunStore · Run ID {run_id}
· Result reconciliation: {_e(recon)}
</footer>
</main>
<script>
(() => {{
 const search = document.getElementById("qa-search");
 const status = document.getElementById("qa-status");
 const category = document.getElementById("qa-category");
 const folders = [...document.querySelectorAll(".folder-group")];
 const files = [...document.querySelectorAll(".file-group")];
 const apply = () => {{
   const query = (search?.value || "").trim().toLowerCase();
   const selectedStatus = status?.value || "";
   const selectedCategory = category?.value || "";
   let visibleTests = 0;
   let visibleFiles = 0;
   let visibleFolders = 0;

   for (const folder of folders) {{
     let folderHasVisibleFile = false;
     for (const file of folder.querySelectorAll(".file-group")) {{
       let fileVisibleRows = 0;
       for (const row of file.querySelectorAll("tr[data-test-row]")) {{
         const matchesText = !query || (row.dataset.search || "").includes(query) ||
           (folder.dataset.search || "").includes(query);
         const matchesStatus = !selectedStatus || row.dataset.status === selectedStatus;
         const matchesCategory = !selectedCategory || row.dataset.category === selectedCategory;
         const visible = matchesText && matchesStatus && matchesCategory;
         row.hidden = !visible;
         if (visible) fileVisibleRows += 1;
       }}
       const fileVisible = fileVisibleRows > 0;
       file.hidden = !fileVisible;
       if (fileVisible) {{
         folderHasVisibleFile = true;
         visibleFiles += 1;
         visibleTests += fileVisibleRows;
       }}
     }}
     folder.hidden = !folderHasVisibleFile;
     if (folderHasVisibleFile) visibleFolders += 1;
   }}

   const note = document.getElementById("filter-note");
   if (note) {{
     note.textContent = `${{visibleFolders}} folders · ` +
       `${{visibleFiles}} files · ` +
       `${{visibleTests.toLocaleString()}} visible test results.`;
   }}
 }};
 search?.addEventListener("input", apply);
 status?.addEventListener("change", apply);
 category?.addEventListener("change", apply);
 apply();
 document.getElementById("expand-all")?.addEventListener("click", () => {{
   folders.forEach(folder => {{ folder.open = true; }});
   files.forEach(file => {{ if (!file.hidden) file.open = true; }});
 }});
 document.getElementById("collapse-all")?.addEventListener("click", () => {{
   folders.forEach(folder => {{ folder.open = false; }});
   files.forEach(file => {{ file.open = false; }});
 }});
}})();
</script>
</body>
</html>"""


def generate_qa_report(
    run_id: str,
    *,
    report_type: str = "Full_QA",
    output_dir: str | Path | None = None,
    store: QARunStore | None = None,
    generated_at: datetime | None = None,
) -> Path:
    """Render one completed run. A supplied store remains caller-owned."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    if not isinstance(report_type, str) or not _REPORT_TYPE.fullmatch(report_type):
        raise ValueError("report_type must contain 1-40 letters, digits, '_' or '-'")
    owns_store = store is None
    qa_store = store or QARunStore()
    try:
        run = qa_store.get_run(run_id)
        if run is None:
            raise KeyError(f"QA run not found: {run_id}")
        if not run.get("completed_at"):
            raise ValueError(f"QA run is incomplete: {run_id}")
        results = qa_store.list_test_results(run_id)
        phases = qa_store.list_test_phases(run_id)
        warnings = qa_store.list_warnings(run_id)
        metrics = qa_store.list_metrics(run_id)
        reconciliation = qa_store.validate_run_results(run_id)
    finally:
        if owns_store:
            qa_store.close()
    timestamp = generated_at or datetime.now().astimezone()
    if timestamp.tzinfo is None:
        raise ValueError("generated_at must be timezone-aware")
    # Keep the caller's timezone so the name doesn't depend on the machine (BB-130).
    filename_time = timestamp.strftime("%d%m%Y_%H%M%S")
    filename = f"Hachi_{report_type}_Test_Report_{filename_time}.html"
    directory = Path(output_dir) if output_dir is not None else Path.cwd() / ".qa" / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / filename
    document = _render(
        run, results, phases, warnings, metrics, report_type, timestamp, reconciliation
    )
    try:
        with destination.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(document)
    except FileExistsError:
        raise FileExistsError(
            f"QA report already exists; refusing to overwrite: {destination}"
        ) from None
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return destination


_REPORT_RUN_ID = re.compile(
    r'<div class="meta-card">\s*<span>Run ID</span>\s*'
    r"<strong>(.*?)</strong>\s*</div>",
    re.DOTALL,
)


def _report_run_id(path: Path) -> str | None:
    """Read the persisted run ID from a generated QA report."""
    content = path.read_text(encoding="utf-8")
    match = _REPORT_RUN_ID.search(content)
    if match is None:
        return None
    value = html.unescape(match.group(1)).strip()
    return value or None


def retain_qa_reports(
    output_dir: str | Path,
    store: QARunStore,
    *,
    limit: int = 10,
) -> list[Path]:
    """Keep the newest reports and remove unreferenced non-baseline runs.

    Files are first moved into a temporary quarantine directory. If database
    cleanup fails, the files are restored and the exception is propagated.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")

    directory = Path(output_dir)
    if not directory.exists():
        return []

    reports = [path for path in directory.glob("Hachi_*_Test_Report_*.html") if path.is_file()]
    reports.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)

    stale = reports[limit:]
    if not stale:
        return []

    retained_ids = set()
    for report in reports[:limit]:
        run_id = _report_run_id(report)
        if run_id:
            retained_ids.add(run_id)

    stale_ids = set()
    for report in stale:
        run_id = _report_run_id(report)
        if run_id:
            stale_ids.add(run_id)

    # Unknown or malformed report identities are never used to delete DB rows.
    run_ids_to_delete = stale_ids - retained_ids

    quarantine = Path(
        tempfile.mkdtemp(
            prefix=".qa-report-retention-",
            dir=directory,
        )
    )
    moved: list[tuple[Path, Path]] = []

    try:
        for report in stale:
            destination = quarantine / report.name
            os.replace(report, destination)
            moved.append((destination, report))

        # The store protects pinned baselines and cascades dependent rows.
        store.delete_runs(run_ids_to_delete)

    except Exception:
        for quarantined, original in reversed(moved):
            if quarantined.exists():
                os.replace(quarantined, original)
        quarantine.rmdir()
        raise

    # Database cleanup committed. Remove quarantined report files permanently.
    removed = [original for _, original in moved]
    for quarantined, _ in moved:
        quarantined.unlink()
    quarantine.rmdir()

    return removed
