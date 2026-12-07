"""Request models for the ``/setup`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class SetupApplyRequest(BaseModel):
    """A setup plan to apply."""

    plan: dict[str, Any]
