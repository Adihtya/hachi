"""Cockpit models for skills, the .og explorer, and authoring targets."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from hachi.client.models._time_labels import _humanize_last_used, _is_stale


@dataclass(frozen=True, slots=True)
class Skill:
    """Skill entry (GET /skills)."""

    id: str
    icon: str
    name: str
    desc: str
    uses: str
    last_used: str
    stale: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Skill:
        use_count = d.get("use_count") or 0
        return cls(
            id=d.get("name") or "unknown",
            icon="sparkles",
            name=d.get("name") or "unknown",
            desc=f"role: {d['role']}" if d.get("role") else "skill",
            uses=f"{use_count} times",
            last_used=_humanize_last_used(d.get("last_used")),
            stale=_is_stale(d.get("last_used")),
        )


@dataclass(frozen=True, slots=True)
class OgNode:
    """ObjectGraph node (GET /og/graph)."""

    id: str
    name: str
    kind: Literal["root", "skill", "leaf"]
    index: int
    dense: int
    full: int
    deps: tuple[str, ...]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> OgNode:
        valid_kinds = {"root", "skill", "leaf"}
        raw_kind = d.get("kind") or "skill"
        kind: Literal["root", "skill", "leaf"] = raw_kind if raw_kind in valid_kinds else "skill"  # type: ignore[assignment]
        return cls(
            id=d.get("id") or "",
            name=d.get("name") or "",
            kind=kind,
            index=d.get("index") or 0,
            dense=d.get("dense") or 0,
            full=d.get("full") or 0,
            deps=tuple(d.get("deps") or []),
        )


@dataclass(frozen=True, slots=True)
class AuthTarget:
    """Editable .og or config target (GET /authoring/targets)."""

    name: str
    path: str
    kind: Literal["brain", "skill", "config"]
    dirty: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> AuthTarget:
        kind_map = {"brain": "brain", "skill": "skill", "config": "config"}
        raw_kind = d.get("kind") or "skill"
        kind: Literal["brain", "skill", "config"] = kind_map.get(raw_kind, "skill")  # type: ignore[assignment]
        return cls(
            name=d.get("name") or "",
            path=d.get("path") or "",
            kind=kind,
            dirty=bool(d.get("dirty", False)),
        )


# DiffLine: ("" | "add" | "del", line_text)
DiffLine = tuple[Literal["", "add", "del"], str]


def source_to_diff_lines(source: str) -> list[DiffLine]:
    """Convert raw source text to neutral DiffLine list."""
    return [("", line) for line in source.split("\n")]
