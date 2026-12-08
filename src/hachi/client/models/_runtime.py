"""Cockpit models for sub-agents, runtime events, tool calls, and gateway health."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from hachi.client.models._time_labels import _format_ts
from hachi.core.display import EMPTY_VALUE


@dataclass(frozen=True, slots=True)
class AgentRow:
    """Sub-agent report entry (GET /subagents/reports)."""

    role: str
    task: str
    status: Literal["working", "done", "pending"]
    outcome: str
    tokens: int

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> AgentRow:
        status_map: dict[str, Literal["working", "done", "pending"]] = {
            "running": "working",
            "active": "working",
            "working": "working",
            "completed": "done",
            "done": "done",
            "success": "done",
            "idle": "pending",
            "pending": "pending",
            "waiting": "pending",
        }
        return cls(
            role=d.get("role") or "agent",
            task=d.get("summary") or EMPTY_VALUE,
            status=status_map.get(d.get("status") or "", "pending"),
            outcome=d.get("summary") or d.get("status") or EMPTY_VALUE,
            tokens=0,
        )


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    """Runtime event adapted for the activity lens."""

    t: str
    type: str
    d: str
    lvl: Literal["ok", "info", "warn", "error", "muted"]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ActivityEvent:
        name = d.get("name") or ""
        payload = d.get("payload") or {}
        detail = (
            payload.get("text")
            or payload.get("summary")
            or payload.get("name")
            or payload.get("detail")
            or ""
        )
        if re.search(r"error|fail", name):
            lvl: Literal["ok", "info", "warn", "error", "muted"] = "error"
        elif re.search(r"warn", name):
            lvl = "warn"
        elif name.startswith("tool."):
            lvl = "info"
        else:
            lvl = "muted"
        return cls(
            t=_format_ts(d.get("timestamp")),
            type=name or "event",
            d=str(detail),
            lvl=lvl,
        )


@dataclass(frozen=True, slots=True)
class ToolCallRow:
    """Tool call derived from paired started/completed runtime events."""

    tool: str
    inp: str
    out: str
    dur: str
    ts: str


@dataclass(frozen=True, slots=True)
class HealthStatus:
    """Health response (GET /health)."""

    status: str
    service: str
    protocol_version: str
    time: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> HealthStatus:
        return cls(
            status=d.get("status") or "unknown",
            service=d.get("service") or "",
            protocol_version=d.get("protocol_version") or "",
            time=d.get("time") or "",
        )
