"""Cockpit models for token and cost spend."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_MODEL_COLORS = ["#C2703D", "#3D7AC2", "#5BA86A", "#A85B9E", "#C2A23D"]


def _pick_color(index: int) -> str:
    return _MODEL_COLORS[index % len(_MODEL_COLORS)]


@dataclass(frozen=True, slots=True)
class SpendTurn:
    """Per-turn token/cost row."""

    n: int
    in_t: int  # TS: inT
    out: int
    cost: float

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SpendTurn:
        return cls(
            n=d.get("n") or 0,
            in_t=d.get("inT") or 0,
            out=d.get("out") or 0,
            cost=d.get("cost") or 0.0,
        )


@dataclass(frozen=True, slots=True)
class SpendTidy:
    """Compaction event row."""

    ts: str
    before: int
    after: int

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SpendTidy:
        return cls(
            ts=d.get("ts") or "",
            before=d.get("before") or 0,
            after=d.get("after") or 0,
        )


@dataclass(frozen=True, slots=True)
class SpendModel:
    """Per-model token/cost summary."""

    name: str
    tokens: int
    cost: float
    color: str

    @classmethod
    def from_api(cls, d: dict[str, Any], index: int = 0) -> SpendModel:
        raw_color = d.get("color") or ""
        return cls(
            name=d.get("name") or "unknown",
            tokens=d.get("tokens") or 0,
            cost=d.get("cost") or 0.0,
            color=raw_color.strip() if raw_color.strip() else _pick_color(index),
        )


@dataclass(frozen=True, slots=True)
class SpendSnapshot:
    """Full spend response (GET /spend)."""

    turns: tuple[SpendTurn, ...]
    tidies: tuple[SpendTidy, ...]
    models: tuple[SpendModel, ...]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SpendSnapshot:
        turns = tuple(SpendTurn.from_api(t) for t in (d.get("turns") or []))
        tidies = tuple(SpendTidy.from_api(t) for t in (d.get("tidies") or []))
        models = tuple(SpendModel.from_api(m, i) for i, m in enumerate(d.get("models") or []))
        return cls(turns=turns, tidies=tidies, models=models)
