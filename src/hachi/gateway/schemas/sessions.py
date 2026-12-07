"""Request and response models for the ``/sessions`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from hachi.gateway.control_plane import PROTOCOL_VERSION


class SessionCreateRequest(BaseModel):
    """Open a session for a client surface, such as the TUI or the web UI."""

    client_id: str
    surface: str
    protocol_version: str = PROTOCOL_VERSION
    capabilities: list[str] = Field(default_factory=list)


class SessionCreateResponse(BaseModel):
    """The new session's id and the capabilities the gateway offers."""

    accepted: bool
    session_id: str
    protocol_version: str
    server_capabilities: list[str]


class SessionMessageRequest(BaseModel):
    """A user message for a session, with optional attachments."""

    prompt: str
    attachment_ids: list[str] = []
    # Optional ingress idempotency token. When supplied (preferably via the
    # ``Idempotency-Key`` HTTP header, with this body field as a fallback), a duplicate
    # POST with the same key replays the prior turn's response instead of re-running the
    # turn (no double spend / duplicate side effects). The header takes precedence.
    idempotency_key: str | None = None


class SessionMessageResponse(BaseModel):
    """The agent's reply to a message."""

    response: str
    # Optional: the normal chat path returns the resolved session_id, but
    # synthetic slash-command replies (e.g. /model, /help) omit it. The client
    # already knows which session it posted to, so echoing it back (and risking a
    # literal "None") is noise. Excluded from the payload when None via the
    # route's response_model_exclude_none.
    session_id: str | None = None


class GatewayEventPayload(BaseModel):
    """One event from a session's event stream."""

    sequence: int
    event_type: str
    payload: dict[str, Any]
    time: str


class SessionEventsResponse(BaseModel):
    """A page of session events, with the sequence number to read from next."""

    session_id: str
    events: list[GatewayEventPayload]
    next_sequence: int


class SessionCloseResponse(BaseModel):
    """Whether the session closed."""

    session_id: str
    closed: bool


class SessionInterruptResponse(BaseModel):
    """Response for POST /sessions/{session_id}/interrupt."""

    interrupted: bool


class AlwaysAllowRequest(BaseModel):
    """Body for POST /sessions/{id}/permissions/always-allow (G1-T4)."""

    request: str
    action: str
