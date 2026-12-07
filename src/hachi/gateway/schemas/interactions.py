"""Request and response models for the ``/interactions`` routes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class InteractionRecord(BaseModel):
    """One row from ``interaction_log``: the per-turn ground truth for evals.

    ``tool_calls`` and ``memory_hits`` are decoded JSON arrays (lists of strings).
    Numeric fields are optional because they may be NULL for older rows.
    """

    id: str
    session_id: str
    turn_id: str | None = None
    ts: str
    user_input: str | None = None
    agent_output: str | None = None
    tool_calls: list[str] = Field(default_factory=list)
    memory_hits: list[str] = Field(default_factory=list)
    model_used: str | None = None
    token_cost: float | None = None
    tokens: int | None = None
    rating: str | None = None
    notes: str | None = None


class InteractionListResponse(BaseModel):
    """Response for ``GET /interactions``."""

    interactions: list[InteractionRecord]


class RatingRequest(BaseModel):
    """Body for ``PUT /interactions/{interaction_id}/rating``."""

    rating: Literal["up", "down"]
    notes: str | None = None


class RatingResponse(BaseModel):
    """Response for ``PUT /interactions/{interaction_id}/rating``."""

    ok: bool
