"""The ``/skills`` routes: the skill inventory, the kennel catalog, and installing from it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.skills import SkillAddRequest


def build_skills_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the skills router, with its handlers bound to what create_gateway_app passes in."""
    skills_router = APIRouter(tags=["skills"], dependencies=protected_dependencies)

    @skills_router.get("/skills")
    async def get_skills() -> Any:
        """Return the .og skill inventory list."""
        return control_plane.skills()

    # GET /skills/kennel (available skills to install)
    @skills_router.get("/skills/kennel")
    async def get_kennel() -> Any:
        """Return the available skills catalog (kennel) for browsing and installation."""
        return control_plane.kennel()

    # POST /skills/add (install a skill)
    @skills_router.post("/skills/add")
    async def post_skill_add(payload: SkillAddRequest) -> Any:
        """Install a skill from the kennel by id.

        Body: ``{"kennel_id": "..."}``
        """
        return control_plane.add_skill(payload.kennel_id)

    return skills_router
