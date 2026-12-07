"""The shared body of the gateway's error responses."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ErrorResponse(BaseModel):
    """The body of an error response: a stable code, a message, and optional details."""

    code: str
    message: str
    details: dict[str, Any] | None = None
