"""Request models for the ``/config`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProviderRequest(BaseModel):
    """The model provider settings to apply or validate."""

    provider: dict[str, Any]


class ProviderUpsertRequest(BaseModel):
    """Body for POST /config/providers (add) and PUT /config/providers/{name} (update)."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None  # present for POST; absent for PUT (name in path)
    kind: str = "anthropic"
    model: str = ""
    base_url: str | None = None
    allowed_models: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    api_key: str | None = None


class RoutingUpdateRequest(BaseModel):
    """Body for PUT /config/routing."""

    model_config = ConfigDict(extra="ignore")

    default_model: str
    capabilities: dict[str, list[str]] = Field(default_factory=dict)


class PermissionsRequest(BaseModel):
    """The permission settings to apply."""

    permissions: dict[str, Any]


class MemoryRequest(BaseModel):
    """The memory settings to apply."""

    memory: dict[str, Any]


class LimitsRequest(BaseModel):
    """Body for PUT /config/limits (G1-T3)."""

    per_task_cap_usd: float | None = None
    daily_cap_usd: float | None = None


class AllowedFolderRequest(BaseModel):
    """Body for POST /config/permissions/folders (G1-T3)."""

    path: str


class AllowedCommandRequest(BaseModel):
    """Body for POST /config/permissions/commands (G1-T3)."""

    command: str
