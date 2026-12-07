"""The ``/setup`` routes: build a setup plan and apply it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.setup import SetupApplyRequest


def build_setup_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the setup router, with its handlers bound to what create_gateway_app passes in."""
    setup = APIRouter(prefix="/setup", tags=["setup"], dependencies=protected_dependencies)

    @setup.get("")
    async def get_setup() -> Any:
        return control_plane.setup_state()

    @setup.post("/apply")
    async def post_setup_apply(payload: SetupApplyRequest) -> Any:
        return control_plane.apply_setup(payload.model_dump(mode="python"))

    return setup
