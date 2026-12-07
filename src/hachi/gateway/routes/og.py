"""The ``/og`` routes: the ObjectGraph node graph."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, params

from hachi.gateway.control_plane import GatewayControlPlane


def build_og_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the ``/og`` router, with its handlers bound to the gateway's control plane."""
    og_router = APIRouter(prefix="/og", tags=["og"], dependencies=protected_dependencies)

    @og_router.get("/graph")
    async def get_og_graph() -> Any:
        """Return the ObjectGraph node graph with per-pass token estimates."""
        return control_plane.og_graph()

    return og_router
