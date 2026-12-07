"""The runtime routes: events, MCP servers, secrets, jobs, audits, sub-agent reports, schedules."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Query, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.mcp_registration import (
    name_or_transport_error,
    remote_url_error,
    secret_values_error,
    stdio_error,
)
from hachi.gateway.schemas.runtime import (
    McpRegisterRequest,
    ScheduleToggleRequest,
    SecretStoreRequest,
)


def build_runtime_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the runtime router, with its handlers bound to what create_gateway_app passes in."""
    runtime_ops = APIRouter(tags=["runtime"], dependencies=protected_dependencies)
    _add_event_routes(runtime_ops, control_plane)
    _add_mcp_routes(runtime_ops, control_plane)
    _add_secret_routes(runtime_ops, control_plane)
    _add_report_routes(runtime_ops, control_plane)
    _add_schedule_routes(runtime_ops, control_plane)
    return runtime_ops


def _add_event_routes(runtime_ops: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the route that streams runtime events."""

    @runtime_ops.get("/runtime/events")
    async def get_runtime_events(
        session_id: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Any:
        return control_plane.runtime_events(session_id=session_id, limit=limit)


def _add_mcp_routes(runtime_ops: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that list, register, enable, disable, and remove MCP servers."""

    @runtime_ops.get("/runtime/mcp/inventory")
    async def get_mcp_inventory() -> Any:
        return control_plane.mcp_inventory()

    # CONTRACT-MCP: POST /runtime/mcp/register
    @runtime_ops.post("/runtime/mcp/register")
    async def post_mcp_register(payload: McpRegisterRequest) -> Any:
        """Register a new MCP server and bring it online without a gateway restart.

        Body (stdio transport):
            ``{"name": "...", "command": "npx", "args": "...", "env_vars": {}}``

        Body (sse / http transport):
            ``{"name": "...", "transport": "sse"|"http", "url": "https://...", "headers": {}}``
        """
        name = payload.name.strip()
        transport = payload.transport.strip().lower()
        error = (
            name_or_transport_error(name, transport)
            or (
                stdio_error(payload.command.strip(), payload.args.strip())
                if transport == "stdio"
                else remote_url_error(payload.url.strip(), transport)
            )
            or secret_values_error(list(payload.env_vars.items()) + list(payload.headers.items()))
        )
        if error is not None:
            raise HTTPException(status_code=422, detail=error)

        return control_plane.register_mcp_server(
            name=name,
            transport=transport,
            command=payload.command.strip(),
            args=payload.args.strip(),
            env_vars=dict(payload.env_vars),
            url=payload.url.strip(),
            headers=dict(payload.headers),
        )

    # CONTRACT-MCP: POST /runtime/mcp/{name}/enable
    @runtime_ops.post("/runtime/mcp/{name}/enable")
    async def post_mcp_enable(name: str) -> Any:
        """Enable the named MCP server (persists ``enabled=true`` to settings.toml).

        Returns ``{"ok": true}`` on success, HTTP 404 if the server is unknown.
        """
        return control_plane.set_mcp_enabled(name=name, enabled=True)

    # CONTRACT-MCP: POST /runtime/mcp/{name}/disable
    @runtime_ops.post("/runtime/mcp/{name}/disable")
    async def post_mcp_disable(name: str) -> Any:
        """Disable the named MCP server (persists ``enabled=false`` to settings.toml).

        Returns ``{"ok": true}`` on success, HTTP 404 if the server is unknown.
        """
        return control_plane.set_mcp_enabled(name=name, enabled=False)

    # CONTRACT-MCP: DELETE /runtime/mcp/{name}
    @runtime_ops.delete("/runtime/mcp/{name}")
    async def delete_mcp_server(name: str) -> Any:
        """Remove a registered MCP server from settings.toml.

        Returns ``{"ok": true}`` on success, HTTP 404 if the server is unknown.
        """
        return control_plane.delete_mcp_server(name=name)


def _add_secret_routes(runtime_ops: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that store, list, and delete runtime secrets."""

    @runtime_ops.post("/runtime/secrets")
    async def post_secret(payload: SecretStoreRequest) -> Any:
        """Store a user-managed credential as ``cred:<name>`` in the secret store."""
        return control_plane.store_secret(payload.name, payload.value)

    @runtime_ops.get("/runtime/secrets")
    async def get_secrets() -> Any:
        """List user-managed credential names (``cred:`` prefix stripped, values never returned)."""
        return control_plane.list_secret_names()

    @runtime_ops.delete("/runtime/secrets/{name}")
    async def delete_secret(name: str) -> Any:
        """Delete ``cred:<name>`` (idempotent; system keys are silently ignored)."""
        return control_plane.delete_secret(name)


def _add_report_routes(runtime_ops: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes for active and failed jobs, the permission audit, and sub-agent reports."""

    @runtime_ops.get("/jobs/active")
    async def get_active_jobs() -> Any:
        return control_plane.active_jobs()

    @runtime_ops.get("/jobs/failed")
    async def get_failed_jobs(limit: int = Query(default=20, ge=1, le=200)) -> Any:
        return control_plane.failed_jobs(limit)

    @runtime_ops.get("/permissions/audit")
    async def get_permission_audit(
        limit: int = Query(default=50, ge=1, le=500),
    ) -> Any:
        return control_plane.permission_audit(limit)

    @runtime_ops.get("/subagents/reports")
    async def get_subagent_reports(
        query: str = Query(default="recent delegation"),
        top_k: int = Query(default=10, ge=1, le=100),
    ) -> Any:
        return control_plane.subagent_reports(query=query, top_k=top_k)


def _add_schedule_routes(runtime_ops: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that list, delete, enable or disable, and run schedules."""

    @runtime_ops.get("/schedules")
    async def get_schedules() -> Any:
        return {"schedules": control_plane.list_schedules()}

    @runtime_ops.delete("/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str) -> Any:
        return control_plane.cancel_schedule(schedule_id)

    @runtime_ops.put("/schedules/{schedule_id}/enabled")
    async def put_schedule_enabled(schedule_id: str, payload: ScheduleToggleRequest) -> Any:
        return control_plane.toggle_schedule(schedule_id, payload.enabled)

    @runtime_ops.post("/schedules/{schedule_id}/run-now")
    async def post_schedule_run_now(schedule_id: str) -> Any:
        """Force-trigger a schedule immediately, regardless of its next-run time.

        Dispatches in the background (does not block on the agent turn); returns
        ``{"ok": true, "schedule_id": ...}`` once dispatch is confirmed, or
        ``{"ok": false, ...}`` if the schedule id is unknown or scheduling is
        unavailable (no active session).
        """
        return control_plane.run_schedule_now(schedule_id)
