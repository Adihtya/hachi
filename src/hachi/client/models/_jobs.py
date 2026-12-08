"""Cockpit models for jobs and scheduled routines."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from hachi.client.models._time_labels import _format_ts, _humanize_next_run, _humanize_schedule


@dataclass(frozen=True, slots=True)
class TaskRow:
    """Active or finished job (GET /jobs/active → Run, GET /jobs/failed → FailedTask)."""

    id: str  # gateway job_id
    title: str
    status: Literal["working", "on-watch", "done", "blocked"]
    progress: float
    spent: float
    budget: float
    meta: str
    when: str
    error: str  # populated for failed tasks

    @classmethod
    def from_active(cls, d: dict[str, Any]) -> TaskRow:
        status_map = {
            "running": "working",
            "active": "working",
            "waiting": "on-watch",
            "blocked": "blocked",
            "done": "done",
        }
        status: Literal["working", "on-watch", "done", "blocked"] = status_map.get(  # type: ignore[assignment]
            d.get("status") or "", "on-watch"
        )
        return cls(
            id=d.get("job_id") or "",
            title=d.get("label") or d.get("kind") or d.get("job_id") or "",
            status=status,
            progress=0.5 if status == "working" else (1.0 if status == "done" else 0.0),
            spent=0.0,
            budget=1.0,
            meta=d.get("kind") or "",
            when="running",
            error="",
        )

    @classmethod
    def from_failed(cls, d: dict[str, Any]) -> TaskRow:
        ts = d.get("timestamp")
        when = _format_ts(ts) if ts else "unknown"
        return cls(
            id=d.get("job_id") or "",
            title=d.get("label") or d.get("kind") or d.get("job_id") or "",
            status="blocked",
            progress=0.0,
            spent=0.0,
            budget=1.0,
            meta=d.get("kind") or "",
            when=when,
            error=d.get("error") or "Unknown error",
        )


@dataclass(frozen=True, slots=True)
class Routine:
    """Scheduled task (GET /schedules)."""

    id: str  # gateway schedule_id
    title: str
    schedule: str  # human-readable schedule string
    next: str  # human-readable next-run string
    cost: float
    paused: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Routine:
        return cls(
            id=d.get("schedule_id") or "",
            title=d.get("name") or d.get("task") or d.get("schedule_id") or "",
            schedule=_humanize_schedule(
                d.get("kind") or "",
                d.get("cron"),
                d.get("interval_seconds"),
            ),
            next=_humanize_next_run(d.get("next_run")),
            cost=0.0,
            paused=not bool(d.get("enabled", True)),
        )
