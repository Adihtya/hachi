"""Request models for the ``/skills`` routes."""

from __future__ import annotations

from pydantic import BaseModel


class SkillAddRequest(BaseModel):
    """Body for POST /skills/add (G1-T6)."""

    kennel_id: str
