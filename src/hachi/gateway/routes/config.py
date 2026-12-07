"""The ``/config`` routes: provider, routing, permissions, limits, and memory settings."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.config import (
    AllowedCommandRequest,
    AllowedFolderRequest,
    LimitsRequest,
    MemoryRequest,
    PermissionsRequest,
    ProviderRequest,
    ProviderUpsertRequest,
    RoutingUpdateRequest,
)


def build_config_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the config router, with its handlers bound to what create_gateway_app passes in."""
    config = APIRouter(prefix="/config", tags=["config"], dependencies=protected_dependencies)
    _add_settings_routes(config, control_plane)
    _add_permission_list_routes(config, control_plane)
    _add_named_provider_routes(config, control_plane)
    _add_provider_check_routes(config, control_plane)
    _add_routing_routes(config, control_plane)
    return config


def _add_settings_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes for the whole config, the provider, permissions, memory, and limits."""

    @config.get("")
    async def get_config() -> Any:
        return control_plane.get_config()

    @config.put("/provider")
    async def put_provider(payload: ProviderRequest) -> Any:
        return control_plane.update_provider(payload.model_dump(mode="python"))

    @config.post("/provider/validate")
    async def post_provider_validate(payload: ProviderRequest) -> Any:
        return control_plane.validate_provider(payload.model_dump(mode="python"))

    @config.put("/permissions")
    async def put_permissions(payload: PermissionsRequest) -> Any:
        return control_plane.update_permissions(payload.model_dump(mode="python"))

    @config.put("/memory")
    async def put_memory(payload: MemoryRequest) -> Any:
        return control_plane.update_memory(payload.model_dump(mode="python"))

    # PUT /config/limits (spend caps)
    @config.put("/limits")
    async def put_limits(payload: LimitsRequest) -> Any:
        """Persist per-task and daily spend caps.

        Body: ``{"per_task_cap_usd": 1.0, "daily_cap_usd": 5.0}``
        """
        return control_plane.update_limits(payload.model_dump(mode="python"))


def _add_permission_list_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that add and remove allowed folders and commands."""

    # POST /config/permissions/folders (add allowed folder)
    @config.post("/permissions/folders")
    async def post_allowed_folder(payload: AllowedFolderRequest) -> Any:
        """Append a folder path to the allowed_paths list and persist to device-permissions.og."""
        return control_plane.add_allowed_folder(payload.path)

    # POST /config/permissions/commands (add allowed command)
    @config.post("/permissions/commands")
    async def post_allowed_command(payload: AllowedCommandRequest) -> Any:
        """Append a command to the allowed_commands list and persist to device-permissions.og."""
        return control_plane.add_allowed_command(payload.command)

    # DELETE /config/permissions/folders (remove allowed folder)
    @config.delete("/permissions/folders")
    async def delete_allowed_folder(payload: AllowedFolderRequest) -> Any:
        """Remove a folder path from the allowed_paths list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.remove_allowed_folder(payload.path)
        )

    # DELETE /config/permissions/commands (remove allowed command)
    @config.delete("/permissions/commands")
    async def delete_allowed_command(payload: AllowedCommandRequest) -> Any:
        """Remove a command from the allowed_commands list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.remove_allowed_command(payload.command)
        )


def _add_named_provider_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that list, add, update, and remove named providers."""

    @config.get("/providers")
    async def get_providers() -> Any:
        """Return all configured providers (secrets masked)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.list_providers())

    @config.post("/providers")
    async def post_provider(payload: ProviderUpsertRequest) -> Any:
        """Add a new named provider."""
        name = (payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        spec = payload.model_dump(mode="python", exclude={"name"}, exclude_none=True)
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_or_update_provider(name, spec)
        )

    @config.put("/providers/{name}")
    async def put_provider_named(name: str, payload: ProviderUpsertRequest) -> Any:
        """Update (or create) a named provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        spec = payload.model_dump(mode="python", exclude={"name"}, exclude_none=True)
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_or_update_provider(name, spec)
        )

    @config.delete("/providers/{name}")
    async def delete_provider(name: str) -> Any:
        """Remove a named provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        return await anyio.to_thread.run_sync(lambda: control_plane.remove_provider(name))


def _add_provider_check_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that test a named provider's connection and probe a new one."""

    @config.post("/providers/{name}/test-connection")
    async def post_provider_test(name: str) -> Any:
        """Best-effort connectivity test for a provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        return await anyio.to_thread.run_sync(lambda: control_plane.test_provider_connection(name))

    @config.post("/providers/probe")
    async def post_provider_probe(payload: ProviderUpsertRequest) -> Any:
        """Probe an unsaved provider spec: connectivity + available models.

        Returns ``{ok, detail, models}`` so the add/edit dialog can verify a key
        and populate a model picker before the provider is saved.
        """
        spec = payload.model_dump(mode="python", exclude_none=True)
        return await anyio.to_thread.run_sync(lambda: control_plane.probe_provider(spec))


def _add_routing_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes for model routing, its audit log, and the list of all models."""

    @config.get("/routing")
    async def get_routing() -> Any:
        """Return the capability routing matrix (synthesized when absent)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.get_routing())

    @config.put("/routing")
    async def put_routing(payload: RoutingUpdateRequest) -> Any:
        """Persist the capability routing matrix (hot reload, no restart)."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.set_routing(payload.default_model, payload.capabilities)
        )

    @config.post("/routing/validate")
    async def post_routing_validate(payload: RoutingUpdateRequest) -> Any:
        """Validate a routing config without persisting it.

        Returns ``{"ok": true, "issues": [], "warnings": []}`` on success or
        ``{"ok": false, "issues": [...], "warnings": [...]}`` on failure.
        Always returns HTTP 200; the ``ok`` field signals validity.
        """
        return await anyio.to_thread.run_sync(
            lambda: control_plane.validate_routing(payload.default_model, payload.capabilities)
        )

    @config.post("/routing/rollback")
    async def post_routing_rollback() -> Any:
        """Restore the last-known-good routing config."""
        return await anyio.to_thread.run_sync(lambda: control_plane.rollback_routing())

    @config.get("/routing/audit")
    async def get_routing_audit(limit: int = 50) -> Any:
        """Return recent routing-change audit records (newest first)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.get_routing_audit(limit=limit))

    @config.get("/models/all")
    async def get_models_all() -> Any:
        """Return model ids per configured provider."""
        return await anyio.to_thread.run_sync(lambda: control_plane.list_all_models())
