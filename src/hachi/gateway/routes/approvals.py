"""The ``/approvals`` routes: list pending permission requests and resolve one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, params

from hachi.core.security import PermissionDecision, get_approval_registry
from hachi.gateway.schemas.approvals import ApprovalActionRequest

_APPROVALS_AVAILABLE = True


def build_approvals_router(protected_dependencies: Sequence[params.Depends]) -> APIRouter:
    """Build the approvals router, with its handlers bound to what create_gateway_app passes in."""
    # UC-PERM-006: Approvals inbox REST surface.
    # These endpoints expose the pending-permission queue so that the web
    # companion and other clients can approve/deny agent actions.
    # Both routes are protected by the same auth dependency as all other routes.
    approvals_router = APIRouter(
        prefix="/approvals", tags=["approvals"], dependencies=protected_dependencies
    )

    @approvals_router.get("")
    async def get_approvals() -> Any:
        """List all pending permission requests.

        Returns:
            A JSON object ``{"pending": [...]}`` with every unresolved request
            from the approval registry. Each entry includes ``expiresAt``, an
            ISO-8601 timestamp the frontend uses for its countdown timer.
        """
        if not _APPROVALS_AVAILABLE:
            raise HTTPException(
                status_code=503,
                detail="Approvals module is not available.",
            )
        import datetime as _dt

        # Annotate each pending request with a conservative expiresAt.
        # The real per-request timeout is tracked inside RegistryApprover; here
        # we use a 60 s window that covers the default approval timeout.  Forward-
        # compatible: if the registry ever adds expiresAt itself, we skip injection.
        _default_ttl_s = 60
        _now = _dt.datetime.now(_dt.UTC)
        _expires_at = (_now + _dt.timedelta(seconds=_default_ttl_s)).isoformat()
        pending = get_approval_registry().list_pending()
        for item in pending:
            if "expiresAt" not in item:
                item["expiresAt"] = _expires_at
        return {"pending": pending}

    @approvals_router.post("/{request_id}")
    async def post_approval_decision(
        request_id: str,
        payload: ApprovalActionRequest,
    ) -> Any:
        """Resolve a pending permission request.

        Args:
            request_id: The opaque ID from the pending-request list.
            payload: ``{"action": "approve"|"deny"|"allow_once", "rationale": "..."}``

        Returns:
            ``{"resolved": true}`` on success.

        Raises:
            404: When ``request_id`` is not found in the registry.
            422: When ``action`` is not a valid :class:`PermissionDecision` action.
        """
        if not _APPROVALS_AVAILABLE:
            raise HTTPException(
                status_code=503,
                detail="Approvals module is not available.",
            )
        valid_actions = {"approve", "deny", "allow_once"}
        if payload.action not in valid_actions:
            raise HTTPException(
                status_code=422,
                detail=f"action must be one of: {', '.join(sorted(valid_actions))}",
            )
        # The check above limits action to valid_actions, the PermissionDecision literals.
        action = cast(Literal["approve", "deny", "allow_once"], payload.action)
        decision = PermissionDecision(action=action, rationale=payload.rationale)
        resolved = get_approval_registry().resolve(request_id, decision)
        if not resolved:
            raise HTTPException(status_code=404, detail=f"Unknown request_id: {request_id}")
        return {"resolved": True}

    return approvals_router
