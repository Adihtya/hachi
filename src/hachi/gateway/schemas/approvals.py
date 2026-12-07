"""Request models for the ``/approvals`` routes."""

from __future__ import annotations

from pydantic import BaseModel


class ApprovalActionRequest(BaseModel):
    """Body for POST /approvals/{request_id} (UC-PERM-006)."""

    action: str  # "approve" | "deny" | "allow_once"
    rationale: str = ""
