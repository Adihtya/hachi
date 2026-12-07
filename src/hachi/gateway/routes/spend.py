"""The ``/spend`` routes: per-turn spend for a session and the daily ledger."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Query, params

from hachi.gateway.control_plane import GatewayControlPlane


def build_spend_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the spend router, with its handlers bound to what create_gateway_app passes in."""
    spend_router = APIRouter(tags=["spend"], dependencies=protected_dependencies)

    @spend_router.get("/spend")
    async def get_spend(session_id: str | None = Query(default=None)) -> Any:
        """Return per-turn token/cost rows, compaction events, and model totals."""
        return control_plane.spend(session_id=session_id)

    @spend_router.get("/spend/daily")
    async def get_spend_daily() -> Any:
        """Return today's accumulated spend from the daily ledger plus configured caps."""
        return control_plane.spend_daily()

    return spend_router
