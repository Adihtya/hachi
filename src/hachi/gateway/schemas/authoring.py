"""Request models for the ``/authoring`` routes."""

from __future__ import annotations

from pydantic import BaseModel


class AuthoringGenerateRequest(BaseModel):
    """Body for POST /authoring/targets/{name}/generate."""

    prompt: str


class AuthoringSourceSaveRequest(BaseModel):
    """Body for POST /authoring/targets/{name}/source (CONTRACT-AUTHORING-SAVE)."""

    content: str
