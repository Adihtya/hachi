"""Request models for the ``/memory`` routes."""

from __future__ import annotations

from pydantic import BaseModel


class MemoryFactAddRequest(BaseModel):
    """Body for POST /memory/facts."""

    group: str  # "core_memory" | "user_profile" | "agent_profile"
    text: str
