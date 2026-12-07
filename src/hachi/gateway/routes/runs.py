"""The ``/runs`` routes: list, read, wake, and delete durable runs."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, params

from hachi.gateway.control_plane import GatewayControlPlane


def build_runs_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the runs router, with its handlers bound to what create_gateway_app passes in."""
    runs_router = APIRouter(prefix="/runs", tags=["runs"], dependencies=protected_dependencies)

    def _check_run_ownership(run_session_id: str, caller_hash: str | None) -> None:
        """H6: apply the same owner filter that ``/sessions`` already enforces.

        A durable run belongs to whichever session created it. Reuse
        ``_check_session_ownership`` against ``run.session_id`` so a caller who
        doesn't own the run's session gets the identical 403 policy (NULL owner /
        no-auth mode = allowed, for backward compat with legacy/ownerless runs).
        """
        _check_session_ownership(run_session_id, caller_hash)

    _add_read_routes(runs_router, control_plane, _require_auth, _check_run_ownership)
    _add_control_routes(runs_router, _require_auth, _check_run_ownership)
    return runs_router


def _add_read_routes(
    runs_router: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_run_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that list runs and read one."""

    @runs_router.get("", summary="List recent durable runs")
    async def get_runs(request: Request, limit: int = Query(default=100, ge=1, le=500)) -> Any:
        """Return recent durable runs across all sessions the caller owns, newest first."""
        from hachi.core.runtime.state import RunStateView
        from hachi.core.runtime.store import RunStateStore

        caller_hash = _require_auth(request)
        store = RunStateStore()
        runs = store.list_all(limit=limit)
        if caller_hash is not None:
            runs = [
                r
                for r in runs
                if (owner := control_plane.get_session_owner(r.session_id)) is None
                or secrets.compare_digest(owner, caller_hash)
            ]
        return {"runs": [RunStateView.from_run_state(r).model_dump() for r in runs]}

    @runs_router.get("/{run_id}", summary="Get a durable run by ID")
    async def get_run(run_id: str, request: Request) -> Any:
        """Return a single RunState by run_id.  404 if not found."""
        from hachi.core.runtime.state import RunStateView
        from hachi.core.runtime.store import RunStateStore

        store = RunStateStore()
        run = store.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found")
        _check_run_ownership(run.session_id, _require_auth(request))
        return RunStateView.from_run_state(run).model_dump()


def _add_control_routes(
    runs_router: APIRouter,
    _require_auth: Callable[[Request], str | None],
    _check_run_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that wake a run and delete one."""

    @runs_router.post("/{run_id}/wake", summary="Wake a WAITING run")
    async def post_run_wake(
        run_id: str, request: Request, body: dict[str, Any] | None = None
    ) -> Any:
        """Wake a WAITING run by resolving its wait condition.

        The run transitions WAITING→RUNNING, and the resumed turn runs in a worker
        thread before the response returns. Durable dispatch through a job queue
        (ADR-0004) isn't built for this endpoint yet.

        Returns ``{"status": "waking", "run_id": "..."}``. If the run is not WAITING,
        returns 409.
        """
        from hachi.core.runtime.state import RunStatus
        from hachi.core.runtime.store import RunStateStore
        from hachi.core.runtime.waits import get_wait_registry

        body = body or {}
        result_payload: dict[str, Any] = body.get("result", {}) if isinstance(body, dict) else {}
        source: str = body.get("source", "webhook") if isinstance(body, dict) else "webhook"

        store = RunStateStore()
        run = store.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found")
        _check_run_ownership(run.session_id, _require_auth(request))
        if run.status != RunStatus.WAITING:
            raise HTTPException(
                status_code=409,
                detail=f"Run {run_id!r} is {run.status.value!r}, not 'waiting'",
            )

        # Resolve via WaitConditionRegistry (idempotent)
        registry = get_wait_registry()
        wake_key = run.wait.key if run.wait else run_id
        resolved_id = registry.resolve(wake_key, result_payload)

        if resolved_id is None and run.wait is not None:
            # Key not in registry (e.g., after restart): fall through to direct dispatch
            pass

        # The gateway has no process-level job queue, so the run resumes here (BB-134).
        from hachi.core.runtime.resume import resume_run

        try:
            await anyio.to_thread.run_sync(lambda: resume_run(run_id, result_payload))
        except Exception as resume_exc:
            raise HTTPException(
                status_code=503,
                detail=f"Resume failed: {resume_exc}",
            ) from resume_exc

        return {"status": "waking", "run_id": run_id, "source": source}

    @runs_router.delete("/{run_id}", summary="Cancel a durable run")
    async def delete_run(run_id: str, request: Request) -> Any:
        """Cancel a durable run (sets status to CANCELLED and disarms its wait).

        Idempotent: cancelling an already-terminal run returns 200 with the
        current status.
        """
        from hachi.core.events import now_iso
        from hachi.core.runtime.state import RunStatus
        from hachi.core.runtime.store import RunStateStore
        from hachi.core.runtime.waits import get_wait_registry

        store = RunStateStore()
        run = store.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found")
        _check_run_ownership(run.session_id, _require_auth(request))

        terminal = {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
        if run.status in terminal:
            return {
                "run_id": run_id,
                "status": run.status.value,
                "note": "already terminal",
            }

        get_wait_registry().disarm(run_id)
        run = run.model_copy(update={"status": RunStatus.CANCELLED, "updated_at": now_iso()})
        store.upsert(run)
        return {"run_id": run_id, "status": RunStatus.CANCELLED.value}
