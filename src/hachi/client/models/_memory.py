"""Cockpit models for memory facts, groups, and recall."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Fact:
    """Single memory fact."""

    id: str
    text: str
    source: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Fact:
        return cls(
            id=d.get("id") or "",
            text=d.get("text") or "",
            source=d.get("source") or "",
        )


@dataclass(frozen=True, slots=True)
class MemGroup:
    """Named group of memory facts (GET /memory → groups)."""

    id: str
    title: str
    facts: tuple[Fact, ...]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> MemGroup:
        return cls(
            id=d.get("id") or "",
            title=d.get("title") or "",
            facts=tuple(Fact.from_api(f) for f in (d.get("facts") or [])),
        )


@dataclass(frozen=True, slots=True)
class BlockedItem:
    """Blocked memory item."""

    id: str
    text: str
    reason: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> BlockedItem:
        return cls(
            id=d.get("id") or "",
            text=d.get("text") or "",
            reason=d.get("reason") or "",
        )


@dataclass(frozen=True, slots=True)
class ProposedChange:
    """Proposed memory change."""

    from_text: str  # renamed from 'from' (Python keyword)
    to_text: str

    @classmethod
    def from_api(cls, d: dict[str, Any] | None) -> ProposedChange | None:
        if not d:
            return None
        return cls(
            from_text=d.get("from") or "",
            to_text=d.get("to") or "",
        )


@dataclass(frozen=True, slots=True)
class MemorySnapshot:
    """Full memory response (GET /memory)."""

    groups: tuple[MemGroup, ...]
    blocked: tuple[BlockedItem, ...]
    proposed: ProposedChange | None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> MemorySnapshot:
        return cls(
            groups=tuple(MemGroup.from_api(g) for g in (d.get("groups") or [])),
            blocked=tuple(BlockedItem.from_api(b) for b in (d.get("blocked") or [])),
            proposed=ProposedChange.from_api(d.get("proposed")),
        )


@dataclass(frozen=True, slots=True)
class RecallHit:
    """Semantic recall hit (GET /memory/recall)."""

    fact: str
    score: str  # stringified float per TS contract
    src: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> RecallHit:
        raw_score = d.get("score")
        score = "" if raw_score is None else str(raw_score)
        return cls(
            fact=d.get("fact") or "",
            score=score,
            src=d.get("src") or "",
        )
