"""Cockpit model for a session summary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """Session summary (GET /sessions)."""

    id: str
    title: str
    turns: int
    model: str
    date: str
    active: bool

    @classmethod
    def from_api(cls, d: dict[str, Any], idx: int = 0) -> SessionInfo:
        active = not d.get("ended_at")
        date = "unknown"
        if started := d.get("started_at"):
            try:
                dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
                date = dt.strftime("%-d %b %Y")
            except Exception:
                date = started
        return cls(
            id=d.get("id") or str(idx),
            title=d.get("title") or "Unnamed session",
            turns=d.get("total_turns") or 0,
            model=d.get("model") or "unknown",
            date=date,
            active=active,
        )
