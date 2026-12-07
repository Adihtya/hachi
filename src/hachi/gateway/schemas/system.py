"""Request models for the system routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Liveness: the service is up, with its protocol version and the server time."""

    status: str
    service: str
    protocol_version: str
    time: str


class ReadinessResponse(BaseModel):
    """Readiness: whether the gateway can serve requests, and what blocks it if not."""

    status: str
    ready: bool
    blockers: list[str]
    checks: dict[str, str] = Field(default_factory=dict)
    active_connections: int
    time: str


class CapabilityToggleRequest(BaseModel):
    """Body for PUT /capabilities/{id}/enabled."""

    enabled: bool
