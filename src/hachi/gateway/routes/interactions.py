"""The ``/interactions`` routes: list the interactions in a session and rate one."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Sequence

from fastapi import APIRouter, HTTPException, Query, Request, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.interactions import (
    InteractionListResponse,
    InteractionRecord,
    RatingRequest,
    RatingResponse,
)
from hachi.gateway.shared_services import resolve_session_store


def build_interactions_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the interactions router from what create_gateway_app passes in."""
    interactions_router = APIRouter(
        prefix="/interactions",
        tags=["interactions"],
        dependencies=protected_dependencies,
    )
    _add_list_routes(interactions_router, control_plane, _require_auth, _check_session_ownership)
    _add_rating_routes(interactions_router, _require_auth, _check_session_ownership)
    return interactions_router


def _add_list_routes(
    interactions_router: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the route that lists the interactions in a session."""

    @interactions_router.get("", response_model=InteractionListResponse)
    async def get_interactions(
        request: Request,
        session_id: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> InteractionListResponse:
        """Return interaction_log rows newest-first, optionally scoped to one session.

        Ownership rules (mirrors ``list_sessions``):
        - If ``session_id`` is supplied: ownership-check that session before querying.
        - If not supplied: return rows across all sessions owned by the caller
          (legacy NULL-owner sessions included for back-compat); no-auth returns all.

        Args:
            request: The incoming request, which identifies the caller; rows are
                limited to the caller's sessions.
            session_id: Optional session filter.
            limit: Maximum rows to return (1–500; default 100).
        """
        caller_hash = _require_auth(request)
        store = resolve_session_store()
        if store is None:
            raise HTTPException(status_code=503, detail="session store unavailable")

        if session_id is not None:
            # Ownership-check before querying to avoid leaking row existence.
            _check_session_ownership(session_id, caller_hash)
            rows = store.get_interactions(session_id=session_id, limit=limit)
        else:
            # Pull all rows then filter to owned sessions.
            rows = store.get_interactions(session_id=None, limit=limit)
            if caller_hash is not None:

                def _owned_session(sid: str) -> bool:
                    owner = control_plane.get_session_owner(sid)
                    return owner is None or secrets.compare_digest(owner, caller_hash)

                rows = [r for r in rows if _owned_session(r.get("session_id") or "")]

        records = [InteractionRecord(**row) for row in rows]
        return InteractionListResponse(interactions=records)


def _add_rating_routes(
    interactions_router: APIRouter,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the route that rates an interaction."""

    @interactions_router.put("/{interaction_id}/rating", response_model=RatingResponse)
    async def put_interaction_rating(
        interaction_id: str,
        payload: RatingRequest,
        request: Request,
    ) -> RatingResponse:
        """Set the thumbs-up / thumbs-down rating (and optional notes) for a turn.

        Ownership check: looks up the row's ``session_id`` first, then verifies the
        caller owns that session before allowing the write.

        Returns 404 if ``interaction_id`` does not exist.
        """
        caller_hash = _require_auth(request)
        store = resolve_session_store()
        if store is None:
            raise HTTPException(status_code=503, detail="session store unavailable")

        # Look up the row to discover its session_id for the ownership check.
        existing = store.get_interactions(session_id=None, limit=10_000)
        row = next((r for r in existing if r.get("id") == interaction_id), None)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Interaction {interaction_id!r} not found")

        # Ownership-check the owning session before mutating.
        row_session_id: str = row.get("session_id") or ""
        if row_session_id:
            _check_session_ownership(row_session_id, caller_hash)

        updated = store.set_interaction_rating(
            interaction_id, rating=payload.rating, notes=payload.notes
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"Interaction {interaction_id!r} not found")
        return RatingResponse(ok=True)
