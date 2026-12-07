"""The ``/authoring`` routes: targets, proposals to generate and apply, revert, and source."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.authoring import AuthoringGenerateRequest, AuthoringSourceSaveRequest


def build_authoring_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the authoring router, with its handlers bound to what create_gateway_app passes in."""
    authoring_router = APIRouter(
        prefix="/authoring", tags=["authoring"], dependencies=protected_dependencies
    )

    @authoring_router.get("/targets")
    async def get_authoring_targets() -> Any:
        """List editable .og and config files in the workspace."""
        return control_plane.authoring_targets()

    @authoring_router.get("/targets/{name}")
    async def get_authoring_target(name: str) -> Any:
        """Return the source text for a single editable target."""
        return control_plane.authoring_target(name)

    @authoring_router.post("/targets/{name}/generate")
    async def post_authoring_generate(name: str, payload: AuthoringGenerateRequest) -> Any:
        """Generate a proposed patch for the named target via the LLM.

        Runs the blocking LLM call off the event loop via anyio.to_thread.run_sync.
        Returns a real unified diff (old vs proposed) and the proposed content.
        Pending content is stored server-side so /apply can write it without
        the client having to re-send the full body.

        Body: ``{"prompt": "describe the change you want"}``
        Response: ``{"diff": [["" | "add" | "del", "<line>"], ...]}``
        """
        prompt = payload.prompt.strip()
        if not prompt:
            raise HTTPException(status_code=422, detail="prompt is required")
        result = await anyio.to_thread.run_sync(
            lambda: control_plane.authoring_generate(name, prompt)
        )
        return result

    @authoring_router.post("/targets/{name}/apply")
    async def post_authoring_apply(name: str) -> Any:
        """Apply the pending patch to the target and trigger a skill-engine re-index."""
        return await anyio.to_thread.run_sync(lambda: control_plane.authoring_apply(name))

    @authoring_router.post("/targets/{name}/revert")
    async def post_authoring_revert(name: str) -> Any:
        """Revert the most recently applied patch for the target."""
        return await anyio.to_thread.run_sync(lambda: control_plane.authoring_revert(name))

    # CONTRACT-AUTHORING-SAVE: POST /authoring/targets/{name}/source
    @authoring_router.post("/targets/{name}/source")
    async def post_authoring_save_source(name: str, payload: AuthoringSourceSaveRequest) -> Any:
        """Persist manually edited .og content for the named target.

        Validates the target name (path-traversal guard), parses the content as a
        valid ObjectGraph for .og files (returns 4xx on parse failure without overwriting),
        and writes atomically.

        Body: ``{"content": "<full .og text>"}``
        Response: ``{"ok": true, "name": "<target-name>"}``
        """
        content = payload.content
        if not content.strip():
            raise HTTPException(status_code=422, detail="content cannot be empty")
        return await anyio.to_thread.run_sync(
            lambda: control_plane.authoring_save_source(name, content)
        )

    return authoring_router
