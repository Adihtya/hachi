"""The ``/sessions`` routes: create, list, read, message, close, interrupt, and stream a session."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, params
from fastapi.responses import StreamingResponse

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.sessions import (
    AlwaysAllowRequest,
    SessionCloseResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionEventsResponse,
    SessionInterruptResponse,
    SessionMessageRequest,
    SessionMessageResponse,
)
from hachi.gateway.session_stream import StreamWindow, session_event_stream
from hachi.gateway.shared_services import resolve_session_store
from hachi.gateway.slash_commands import handle_slash_command

_log = logging.getLogger(__name__)


def _build_augmented_prompt(prompt: str, attachment_ids: list[str]) -> str:
    """Append file-attachment context blocks to *prompt* (graceful: errors skipped)."""
    if not attachment_ids:
        return prompt
    try:
        from hachi.core.config import get_hachi_paths
        from hachi.core.storage import FileMetaStore, LocalStorageProvider

        paths = get_hachi_paths()
        meta_store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)

        parts: list[str] = []
        for file_id in attachment_ids[:5]:  # cap at 5 attachments per turn
            try:
                meta = meta_store.get(file_id)
                if meta is None:
                    continue
                # Attachment blocks below are injected into the model's context.
                # prose: off
                if meta.media_type.startswith("image/"):
                    blob_path = str(paths.blobs_dir / file_id)
                    parts.append(
                        f"[Attached image: {meta.name}]\n"
                        f"(Use the view_image tool with path: {blob_path})"
                    )
                elif meta.extracted_text_ref:
                    try:
                        with storage.open(meta.extracted_text_ref) as f:
                            text = f.read(4096).decode("utf-8", errors="replace")
                        parts.append(f"[Attached file: {meta.name}]\n{text}")
                    except Exception:
                        parts.append(f"[Attached file: {meta.name} — extraction pending]")
                else:
                    parts.append(
                        f"[Attached file: {meta.name} ({meta.media_type})] — no extracted text yet"
                    )
                # prose: on
            except Exception:
                continue
        if not parts:
            return prompt
        return prompt.rstrip() + "\n\n" + "\n\n".join(parts)
    except Exception:
        return prompt


def build_sessions_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the sessions router from what create_gateway_app passes in."""
    sessions = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=protected_dependencies)
    _add_session_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_message_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_control_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_history_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    return sessions


def _add_session_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that create, list, and read sessions."""

    @sessions.post("", response_model=SessionCreateResponse)
    async def create_session(payload: SessionCreateRequest, request: Request) -> Any:
        # boot_agent runs MCP subprocess spawns, so move off the event loop so
        # SSE keepalives and health checks stay responsive during boot.
        caller_hash = _require_auth(request)
        result = await anyio.to_thread.run_sync(
            lambda: control_plane.create_session(
                client_id=payload.client_id,
                surface=payload.surface,
                capabilities=payload.capabilities,
                protocol_version=payload.protocol_version,
            )
        )
        # C1: stamp ownership immediately after creation so subsequent accesses
        # are gated.  When auth is disabled caller_hash is None, so skip stamping.
        if caller_hash is not None:
            control_plane.set_session_owner(result["session_id"], caller_hash)
        return result

    @sessions.get("")
    async def list_sessions(request: Request, limit: int = Query(default=10, ge=1, le=100)) -> Any:
        # C1: filter sessions so a caller only sees sessions they own.
        # Legacy sessions (NULL owner) are always returned for backward compat.
        caller_hash = _require_auth(request)
        # B5+B7a: offload the SQLite read (now 2 queries instead of 2N) off the
        # event loop; owner filtering runs inline after (in-memory O(1) dict lookups).
        all_sessions = await anyio.to_thread.run_sync(lambda: control_plane.recent_sessions(limit))
        if caller_hash is None:
            # No-auth mode: return everything.
            return all_sessions

        # Filter: include the session if the owner is NULL (legacy) or matches caller.
        def _owned(s: dict[str, Any]) -> bool:
            sid = s.get("session_id") or s.get("id") or ""
            if not sid:
                return True  # can't tell, so include it
            owner = control_plane.get_session_owner(sid)
            return owner is None or secrets.compare_digest(owner, caller_hash)

        if isinstance(all_sessions, list):
            return [s for s in all_sessions if _owned(s)]
        return all_sessions

    @sessions.get("/{session_id}")
    async def get_session(session_id: str, request: Request) -> Any:
        _check_session_ownership(session_id, _require_auth(request))
        return control_plane.session_state(session_id)


def _add_message_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the route that sends a message, or answers a slash command, in a session."""

    @sessions.post(
        "/{session_id}/messages",
        response_model=SessionMessageResponse,
        response_model_exclude_none=True,
    )
    def post_message(session_id: str, payload: SessionMessageRequest, request: Request) -> Any:
        _check_session_ownership(session_id, _require_auth(request))
        # Ingress idempotency: a duplicate POST (client retry, reconnect, or
        # double-click) carrying the same key replays the prior turn's
        # response instead of re-running the whole turn (no double spend, no duplicate
        # side effects). The header wins over the body field; an absent key disables it.
        idem_key = (request.headers.get("Idempotency-Key") or payload.idempotency_key or "").strip()
        store = resolve_session_store() if idem_key else None
        if store is not None:
            prior = store.get_idempotent_response(session_id, idem_key)
            if prior is not None:
                return prior
        # Intercept slash commands before the LLM.
        slash_result = handle_slash_command(control_plane, payload.prompt)
        if slash_result is not None:
            return slash_result
        augmented = _build_augmented_prompt(payload.prompt, payload.attachment_ids)
        result = control_plane.send_message(session_id=session_id, prompt=augmented)
        # Persist only on success (send_message raises on failure → left retryable).
        if store is not None:
            store.save_idempotent_response(session_id, idem_key, result)
        return result


def _add_control_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that close, interrupt, and clean up sessions."""

    @sessions.delete("/{session_id}", response_model=SessionCloseResponse)
    async def delete_session(session_id: str, request: Request) -> Any:
        _check_session_ownership(session_id, _require_auth(request))
        return control_plane.close_session(session_id)

    # POST /sessions/{session_id}/interrupt
    # Signals the live execution loop to stop at its next iteration boundary so that
    # a browser Stop button or SSE disconnect actually cancels the server-side turn
    # instead of only closing the coroutine while the worker thread keeps running.
    @sessions.post("/{session_id}/interrupt", response_model=SessionInterruptResponse)
    async def interrupt_session(session_id: str, request: Request) -> Any:
        """Cancel the in-progress turn for a live session.

        Delivers a cancellation signal to the session's ``ExecutionLoop`` via
        ``ExecutionLoop.cancel()`` (a thread-safe ``threading.Event``). The current
        LLM chunk and any in-progress tool call finish first; the loop exits cleanly
        at the top of the following iteration, preserving message-history integrity.

        Returns ``{"interrupted": true}`` when the signal was delivered to a live
        session, and ``{"interrupted": false}`` when the session is not live or no
        in-process runtime is attached. It never returns a 5xx.
        """
        _check_session_ownership(session_id, _require_auth(request))
        return control_plane.interrupt(session_id)

    # POST /sessions/cleanup-empty
    # Deletes session rows that have no messages (ghost sessions accumulated before
    # session rows were created lazily).  Requires auth; returns {"removed": <int>}.
    @sessions.post("/cleanup-empty")
    async def cleanup_empty_sessions() -> Any:
        """Delete all empty sessions (no messages) from the SQLite store.

        Safe to call at any time. Sessions that are still booting (in memory with
        no messages yet) are not affected, because they have no database row yet.

        Returns:
            ``{"removed": <count>}``, the number of rows deleted.
        """
        removed = 0
        try:
            from hachi.gateway.shared_services import ProcessSharedServices

            _shared = ProcessSharedServices.instance()
            if _shared is not None and hasattr(_shared, "session_store"):
                _store = _shared.session_store
                if _store is not None and hasattr(_store, "delete_empty_sessions"):
                    removed = _store.delete_empty_sessions()
            else:
                # Fallback: instantiate a fresh store (same DB file).
                from hachi.core.sessions import SessionStore

                _store = SessionStore()
                removed = _store.delete_empty_sessions()
        except Exception:
            _log.warning("cleanup_empty_sessions: failed to delete empty sessions", exc_info=True)
        return {"removed": removed}


def _add_history_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes for a session's messages, permissions, and events."""

    # GET /sessions/{session_id}/messages
    # Returns the durable transcript for a past (or live) session.  Sourced directly
    # from the SQLite SessionStore so it works even when the session is no longer active.
    # HTTP 404 when the session_id is unknown or has no persisted messages.
    @sessions.get("/{session_id}/messages")
    async def get_session_messages(
        session_id: str,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> Any:
        """Return the durable message transcript for *session_id*.

        Sourced from the SQLite ``messages`` table so it works for historical
        sessions that are no longer active.  Messages are returned in chronological
        order (oldest first).

        Returns::

            {
              "session_id": "<id>",
              "messages": [
                {"id": <int>, "role": "user"|"assistant"|"tool",
                 "content": "...", "tool_name": null|"...", "timestamp": "<iso>"},
                ...
              ]
            }

        HTTP 404 when *session_id* is unknown or has no persisted messages.
        """
        # B5: session_transcript hits SQLite, so offload to a thread so the event loop
        # stays free for SSE keepalives during a long message-history fetch.
        result = await anyio.to_thread.run_sync(
            lambda: control_plane.session_transcript(session_id=session_id, limit=limit)
        )
        if result is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id!r} not found")
        return result

    # POST /sessions/{session_id}/permissions/always-allow
    # The frontend posts to /sessions/current/permissions/always-allow, where "current" is a
    # sentinel that the server resolves to the most-recently-booted session (or ignores
    # ownership when running no-auth).  When the literal session_id exists in the connection
    # map the ownership check applies; for the "current" sentinel we skip it (no session to
    # own) and delegate resolution to the handler.
    @sessions.post("/{session_id}/permissions/always-allow")
    async def post_always_allow(
        session_id: str, payload: AlwaysAllowRequest, request: Request
    ) -> Any:
        """Persist a standing always-allow rule for the given request+action pair.

        The frontend sends ``session_id = "current"`` as a sentinel; the backend
        resolves it to the active session or persists the rule globally.

        Body: ``{"request": "<tool/path>", "action": "<operation>"}``
        """
        caller_hash = _require_auth(request)
        # Only enforce ownership for real (non-sentinel) session ids.
        if session_id != "current":
            _check_session_ownership(session_id, caller_hash)
        return control_plane.add_always_allow(session_id, payload.request, payload.action)

    @sessions.get("/{session_id}/events", response_model=SessionEventsResponse)
    async def get_session_events(
        session_id: str,
        request: Request,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Any:
        _check_session_ownership(session_id, _require_auth(request))
        # B5: thread the whole call. Historical sessions hit SQLite via
        # _synthesize_history_events; live sessions use an in-memory slice (minor
        # thread-hop overhead, acceptable since live callers use SSE not this endpoint).
        return await anyio.to_thread.run_sync(
            lambda: control_plane.read_session_events(
                session_id=session_id, after=after, limit=limit
            )
        )

    @sessions.get("/{session_id}/stream")
    async def stream_session_events(
        session_id: str,
        request: Request,
        after: int = Query(default=0, ge=0),
        poll_interval: float = Query(default=1.0, ge=0.0, le=10.0),
        max_idle_cycles: int = Query(default=30, ge=1, le=600),
    ) -> StreamingResponse:
        """Server-Sent Events stream of runtime events, used instead of client polling.

        Pushes events as they arrive, then closes after ``max_idle_cycles`` idle
        polls. An EventSource reconnects on its own, so closing idle streams is cheap.
        Clients resume with the last ``id`` they saw via the ``after`` query param.
        """
        # C1: ownership check before any streaming starts.
        _check_session_ownership(session_id, _require_auth(request))
        # Validate up front so unknown-session / unattached-stream surface as proper
        # HTTP errors instead of mid-stream failures.
        control_plane.read_session_events(session_id=session_id, after=after, limit=1)

        window = StreamWindow(
            after=after, poll_interval=poll_interval, max_idle_cycles=max_idle_cycles
        )
        return StreamingResponse(
            session_event_stream(control_plane, request, session_id, window),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )
