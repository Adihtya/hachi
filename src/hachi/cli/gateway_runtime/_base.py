"""The core of the in-process gateway runtime: sessions, events, jobs, and schedules."""

from __future__ import annotations

import threading
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from hachi.core.config import (
    get_hachi_paths,
)
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import ConnectRequest, GatewayEvent, GatewayProtocolError
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs import ScheduleStore

if TYPE_CHECKING:
    from hachi.jobs import ResidentWorkerThread


#: The ResidentWorkerThread the runtime starts once an agent session boots.
#: ``_gateway_readiness_probe`` in ``cli/main.py`` reads it to check the worker is alive.
_GATEWAY_RESIDENT_WORKER: ResidentWorkerThread | None = None


def resident_worker() -> ResidentWorkerThread | None:
    """Return the resident worker the runtime started, or None before a session boots."""
    return _GATEWAY_RESIDENT_WORKER


#: The runtime the running gateway serves, so cold-start resume
#: (``hachi.core.runtime.resume``) can rehydrate a session in it.
_ACTIVE_RUNTIME: _RuntimeBase | None = None


def active_runtime() -> _RuntimeBase | None:
    """Return the runtime the running gateway serves, or None outside a gateway."""
    return _ACTIVE_RUNTIME


def set_active_runtime(runtime: _RuntimeBase | None) -> None:
    """Record the runtime the gateway serves, for cold-start resume.

    Args:
        runtime: The runtime the gateway just started serving, or None to clear it
            once that runtime has shut down.
    """
    global _ACTIVE_RUNTIME  # noqa: PLW0603
    _ACTIVE_RUNTIME = runtime


class _RuntimeBase:
    """The runtime's sessions, events, jobs, and schedules, shared by every mixin."""

    _MEMORY_GROUPS: frozenset[str] = frozenset({"core_memory", "user_profile", "agent_profile"})
    _CRED_PREFIX = "cred:"

    def __init__(self) -> None:
        self._agents: dict[str, AgentSession] = {}
        self._agents_lock = threading.Lock()
        # Per-session chat serialization.
        # Concurrent chat() calls for the SAME session race on shared agent state
        # and memory writes.  A per-session lock serializes them while leaving
        # DIFFERENT sessions fully concurrent.
        # _chat_locks is guarded by _agents_lock for creation/deletion.
        self._chat_locks: dict[str, threading.Lock] = {}
        # Set by _start_gateway_server so the first session boot resumes it.
        self._pending_resume_session_id: str | None = None
        # Authoring state: pending patches and revert snapshots, per instance.
        self._pending_proposals: dict[str, str] = {}
        self._revert_snapshots: dict[str, str] = {}
        self._authoring_lock = threading.Lock()

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        """Boot a fresh agent, optionally resuming a prior session's message history.

        Args:
            session_id: The new gateway session being created.
            resume_session_id: If set, the prior SessionStore session whose transcript
                to replay into the new agent's memory before the first turn.

        Returns:
            A booted :class:`AgentSession` ready to receive user input.
        """
        agent = boot_agent(resume_session_id=resume_session_id)
        # Expose the resident worker to the module-level readiness probe so it
        # can check worker liveness without coupling probe ↔ runtime instance.
        global _GATEWAY_RESIDENT_WORKER  # noqa: PLW0603
        worker = getattr(agent, "_resident_worker", None)
        if worker is not None:
            _GATEWAY_RESIDENT_WORKER = worker
        return agent

    def _get_agent(self, session_id: str) -> AgentSession:
        with self._agents_lock:
            agent = self._agents.get(session_id)
        if agent is None:
            raise GatewayProtocolError("Unknown session_id")
        return agent

    def register_connection(
        self,
        session_id: str,
        _req: ConnectRequest,
        resume_session_id: str | None = None,
    ) -> None:
        """Boot an agent for the new gateway session.

        Args:
            session_id: The new gateway session id.
            _req: The connect request envelope (unused beyond compat).
            resume_session_id: When set, replay this prior session's transcript into
                the new agent's memory so context carries over.
        """
        # Consume the pending resume id on the first connection (one-shot).
        if resume_session_id is None:
            with self._agents_lock:
                pending = self._pending_resume_session_id
                if pending and not self._agents:
                    self._pending_resume_session_id = None
                    resume_session_id = pending
        agent = self._boot_session_agent(session_id, resume_session_id=resume_session_id)
        replaced_agent: AgentSession | None = None
        with self._agents_lock:
            replaced_agent = self._agents.get(session_id)
            self._agents[session_id] = agent
            # Ensure a per-session chat lock exists (idempotent for re-registrations).
            if session_id not in self._chat_locks:
                self._chat_locks[session_id] = threading.Lock()

        if replaced_agent is not None:
            try:
                replaced_agent.shutdown()
            except Exception:
                pass

    def close_connection(self, session_id: str) -> None:
        with self._agents_lock:
            agent = self._agents.pop(session_id, None)
            # Drop the per-session chat lock to avoid an unbounded leak.
            self._chat_locks.pop(session_id, None)
        if agent is not None:
            try:
                agent.shutdown()
            except Exception:
                pass

    def rehydrate_session(self, session_id: str) -> AgentSession | None:
        """Boot a fresh session that replays *session_id*'s transcript (cold-start resume).

        Called by :func:`~hachi.core.runtime.resume._do_resume` when the live-session
        map has no entry for *session_id* (gateway restarted).  Boots a fresh
        :class:`AgentSession` with ``resume_session_id=session_id`` so the prior
        SQLite transcript is replayed into the new agent's memory before the first
        turn. This is the same path a normal session resume takes at connect time.

        The new session is registered under the SAME *session_id* so that subsequent
        resume_run calls (and any concurrent gateway requests) find it in the map.

        Returns:
            The freshly booted and registered :class:`AgentSession`, or ``None``
            when boot fails (error is logged; caller should fallback to HonestResumeError).
        """
        try:
            agent = self._boot_session_agent(session_id, resume_session_id=session_id)
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "rehydrate_session: failed to boot agent for session %r",
                session_id,
                exc_info=True,
            )
            return None
        with self._agents_lock:
            self._agents[session_id] = agent
            if session_id not in self._chat_locks:
                self._chat_locks[session_id] = threading.Lock()
        return agent

    def _reload_agents(self) -> None:
        """Reboot cached session agents so provider/credential changes apply live.

        Provider config (model, base URL) and the resolved API key are baked into
        the LLM client at agent boot, so a running session keeps using whatever it
        started with. After a config mutation we rebuild each cached agent in
        place (re-reading the freshly written config and process env) and retire
        the old one. No-op when no sessions are connected (e.g. the standalone
        gateway started without ``--runtime``).
        """
        with self._agents_lock:
            session_ids = list(self._agents.keys())
        for session_id in session_ids:
            try:
                fresh = self._boot_session_agent(session_id)
            except Exception:
                continue  # keep the existing agent if a reboot fails
            with self._agents_lock:
                old = self._agents.get(session_id)
                self._agents[session_id] = fresh
            if old is not None and old is not fresh:
                try:
                    old.shutdown()
                except Exception:
                    pass

    def chat(self, session_id: str, prompt: str) -> str:
        """Send *prompt* to the session's agent and return the reply.

        Concurrent calls for the **same** session are serialized via a per-session
        lock so agent state and memory writes are never interleaved.  Calls for
        **different** sessions proceed concurrently (each session has its own lock).
        """
        agent = self._get_agent(session_id)
        with self._agents_lock:
            session_lock = self._chat_locks.get(session_id)
        if session_lock is None:
            # Defensive: the lock was never created (e.g. the agent was registered
            # through a path that doesn't create one). Run without serialization
            # rather than raising.
            return agent.chat(prompt)
        with session_lock:
            return agent.chat(prompt)

    def interrupt_session(self, session_id: str) -> dict[str, Any]:
        """Signal the live session's execution loop to stop at its next iteration.

        Sets the ``threading.Event`` inside ``ExecutionLoop`` so the loop exits
        cleanly at the top of the next iteration (after the current LLM chunk / tool call
        finishes).  Thread-safe; safe to call even when no turn is in progress.

        Args:
            session_id: The gateway session to interrupt.

        Returns:
            ``{"interrupted": True}`` when the signal was delivered;
            ``{"interrupted": False}`` when the session is not found.
        """
        with self._agents_lock:
            agent = self._agents.get(session_id)
        if agent is None:
            return {"interrupted": False}
        try:
            agent.loop.cancel()
            return {"interrupted": True}
        except Exception:
            return {"interrupted": False}

    def read_events(self, session_id: str, after: int, limit: int) -> list[GatewayEvent]:
        snapshots = self._get_agent(session_id).snapshot_events_since(after, limit)
        return [
            GatewayEvent(
                sequence=snap.sequence,
                event_type=snap.name,
                payload=snap.payload,
                time=snap.timestamp,
            )
            for snap in snapshots
        ]

    def session_state(self, session_id: str) -> dict[str, Any]:
        return asdict(self._get_agent(session_id).snapshot_session_state())

    def recent_sessions(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return [dict(item) for item in agent.query_recent_sessions(limit=limit)]
        # BB-13: no agent has booted yet (e.g. a fresh server start, before the
        # first message). Read persisted sessions straight from the SessionStore
        # so the conversation dropdown isn't empty on boot. The agent path and
        # this path both delegate to SessionStore.get_recent_sessions, so the
        # returned shape is identical. Returning [] here would hide every prior
        # conversation until a turn ran.
        store = SessionStore(db_path=str(get_hachi_paths().sessions_db))
        try:
            return [dict(item) for item in store.get_recent_sessions(limit=limit)]
        finally:
            store.shutdown()

    def session_messages(self, session_id: str, limit: int = 500) -> list[dict[str, Any]]:
        """Return the stored transcript for a session, live or past. Used by resume."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return [dict(item) for item in agent.query_session_messages(session_id, limit=limit)]
        # BB-34: no agent booted yet (cold gateway start before the first turn).
        # Mirror the BB-13 fallback used by recent_sessions(): read directly from
        # the durable SessionStore so past-session histories load on the picker.
        store = SessionStore(db_path=str(get_hachi_paths().sessions_db))
        try:
            return [dict(item) for item in store.get_session_messages(session_id, limit=limit)]
        finally:
            store.shutdown()

    def delete_session_record(self, session_id: str) -> bool:
        """Permanently delete a persisted session from the store. True if it existed."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return False
        return bool(agent.delete_session(session_id))

    def runtime_events(self, session_id: str | None, limit: int) -> list[dict[str, Any]]:
        if session_id:
            agent = self._get_agent(session_id)
            events = agent.snapshot_runtime_events(limit=limit)
            return [asdict(event) for event in events]

        all_events: list[dict[str, Any]] = []
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            all_events.extend(asdict(event) for event in agent.snapshot_runtime_events(limit=limit))
        all_events.sort(key=lambda item: str(item.get("timestamp", "")))
        return all_events[-limit:]

    def mcp_inventory(self) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"server_count": 0, "total_tool_count": 0, "servers": []}
        return asdict(agent.snapshot_mcp_inventory())

    def active_jobs(self) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(job) for job in agent.snapshot_active_jobs()]

    def failed_jobs(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(job) for job in agent.snapshot_failed_jobs(limit=limit)]

    def permission_audit(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(item) for item in agent.snapshot_permission_audit(limit=limit)]

    def subagent_reports(self, query: str, top_k: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        reports = agent.query_subagent_reports(query=query, top_k=top_k)
        return [asdict(item) for item in reports]

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return agent.snapshot_schedules()
        # No active session: read from disk so GET /schedules works before
        # the user opens the chat (or after a gateway restart with no live session).
        return [s.to_dict() for s in ScheduleStore(get_hachi_paths().schedules_file).load()]

    def cancel_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.cancel_schedule(schedule_id)
        return {"ok": ok, "schedule_id": schedule_id}

    def toggle_schedule(self, schedule_id: str, enabled: bool) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.toggle_schedule_enabled(schedule_id, enabled=enabled)
        return {"ok": ok, "schedule_id": schedule_id, "enabled": enabled}

    def run_schedule_now(self, schedule_id: str) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.run_schedule_now(schedule_id)
        return {"ok": ok, "schedule_id": schedule_id}

    def shutdown(self) -> None:
        with self._agents_lock:
            agents = list(self._agents.values())
            self._agents.clear()
        for agent in agents:
            try:
                agent.shutdown()
            except Exception:
                pass
