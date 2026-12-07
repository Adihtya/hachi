"""The system routes: the service descriptor, health, readiness, capabilities, and models."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request, params
from fastapi.responses import FileResponse, JSONResponse

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.system import CapabilityToggleRequest, HealthResponse, ReadinessResponse


def _service_descriptor() -> dict[str, Any]:
    return {
        "service": "Hachi Gateway",
        "version": "1.0.0",
        "health": "/health",
        "readiness": "/readiness",
        "docs": "/docs",
    }


def build_system_router(
    control_plane: GatewayControlPlane,
    frontend_dist: Path | None,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
) -> APIRouter:
    """Build the system router from what create_gateway_app passes in."""
    system = APIRouter(tags=["system"])
    _add_status_routes(system, control_plane, frontend_dist)
    _add_capability_routes(system, control_plane, _require_auth, protected_dependencies)
    return system


def _add_status_routes(
    system: APIRouter, control_plane: GatewayControlPlane, frontend_dist: Path | None
) -> None:
    """Add the routes that describe the service and report its health and readiness."""

    @system.get("/status")
    async def get_status() -> Any:
        """Stable home for the service descriptor.

        "/" belongs to the web UI whenever a frontend is mounted, because the URL
        `hachi serve` prints is the web UI, and a browser there must not get raw JSON.
        """
        return _service_descriptor()

    @system.get("/")
    async def get_root() -> Any:
        # P-32: with a frontend mounted, "/" is the web UI. This route is
        # registered before the static mount, so it previously won the match and
        # every user following the printed "Web UI: http://…" URL got JSON.
        if frontend_dist is not None:
            _index = Path(frontend_dist) / "index.html"
            if _index.is_file():
                return FileResponse(str(_index))
        return _service_descriptor()

    @system.get("/health", response_model=HealthResponse)
    async def get_health() -> Any:
        return control_plane.health()

    @system.get("/readiness", response_model=ReadinessResponse)
    async def get_readiness() -> JSONResponse:
        readiness = control_plane.readiness()
        status = 200 if readiness["ready"] else 503
        return JSONResponse(status_code=status, content=readiness)


def _add_capability_routes(
    system: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
) -> None:
    """Add the routes that list the capabilities and models and turn a capability on or off."""

    @system.get("/capabilities", dependencies=protected_dependencies)
    async def get_capabilities() -> Any:
        return control_plane.capabilities()

    @system.get("/models", dependencies=protected_dependencies)
    async def get_models() -> Any:
        return control_plane.models()

    @system.put("/capabilities/{cap_id}/enabled")
    async def put_capability_enabled(
        cap_id: str,
        payload: CapabilityToggleRequest,
        _auth: None = Depends(_require_auth),
    ) -> Any:
        """Toggle a capability on/off and persist to global config."""
        return control_plane.set_capability_enabled(cap_id, payload.enabled)
