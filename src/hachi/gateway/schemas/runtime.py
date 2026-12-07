"""Request models for the runtime routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ScheduleToggleRequest(BaseModel):
    """Turn a schedule on or off."""

    enabled: bool


class SecretStoreRequest(BaseModel):
    """Body for POST /runtime/secrets."""

    name: str = Field(..., pattern=r"^[\w.\-]+$")
    value: str = Field(..., min_length=1)


class McpRegisterRequest(BaseModel):
    """Body for POST /runtime/mcp/register (G1-T5 / CONTRACT-MCP).

    Supports three transport kinds:
      - ``stdio`` (default): requires ``command`` + optional ``args`` / ``env_vars``.
      - ``sse``:             requires ``url`` + optional ``headers`` / ``env_vars``.
      - ``http``:            requires ``url`` + optional ``headers`` / ``env_vars``.
    """

    name: str
    transport: str = "stdio"
    # stdio fields
    command: str = ""
    args: str = ""
    env_vars: dict[str, str] = Field(default_factory=dict)
    # sse / http fields
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
