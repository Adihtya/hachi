"""Process-level service singletons shared by every gateway session.

Rationale:
  The MCP subprocess servers, the memory provider, and the full .og skill index
  are read-mostly and fully shareable. Booting them per session would mean up
  to 100 MCP server sets per process at the 100-session cap.

Shared across all sessions (one per process):
  - SkillEngine: indexes all .og files; read-mostly, thread-safe counters.
  - MCPManager: manages MCP subprocess servers; sessions share the pool.
  - The memory provider over the memory/*.og files, with its embedding model.
  - MemoryIndex: FTS5 index over memory/*.og files.

Per-session only:
  - ExecutionLoop, MemoryManager, ConversationMemory, CostTracker, session state.

Usage::

    shared = ProcessSharedServices.get_or_create(config, brain_dir)
    # re-call with same config → returns the same instance (no re-init)
    same  = ProcessSharedServices.get_or_create(config, brain_dir)
    assert shared is same

    # A caller requesting a *different* memory backend gets its own instance,
    # keyed by a (brain_dir, memory_backend, memory_graph) fingerprint.
    other = ProcessSharedServices.get_or_create(alt_config, brain_dir)
    assert other is not shared
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hachi.core.config import MemorySettings
    from hachi.core.memory import MemoryIndex, MemoryProvider, MemoryWriter

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
# Keyed by config fingerprint so distinct configs get distinct instances.
_INSTANCES: dict[str, ProcessSharedServices] = {}


def _config_fingerprint(config: dict[str, Any], brain_dir: str) -> str:
    """Return a stable cache key for a (config, brain_dir) pair.

    Only the fields that affect *shared* service construction are included:
    ``memory.backend`` and ``brain_dir``.  All other
    per-session config keys are irrelevant to the singleton.
    """
    from hachi.core.config import MemorySettings

    memory = config.get("memory", {}) if isinstance(config.get("memory"), dict) else {}
    # The backend a config gets, so a config that names the default matches one that
    # leaves it out, and one that names another backend doesn't.
    backend = MemorySettings.model_validate(memory).backend
    raw = f"{brain_dir}|{backend}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _wire_memory_files(
    provider: MemoryProvider, graph_index: MemoryIndex | None, memory_writer: MemoryWriter | None
) -> MemoryProvider | None:
    """Give a provider that reads the memory files the shared index and writer.

    Returns:
        The provider sessions share, or None when they don't share one.
    """
    if graph_index is None or memory_writer is None:
        return None
    if not provider.reads_memory_files:
        return None
    provider.attach_memory_files(graph_index, memory_writer)
    return provider


@dataclass
class ProcessSharedServices:
    """Container for process-level singleton services.

    Obtain via ``ProcessSharedServices.get_or_create()``; never construct
    directly, to avoid bypassing the singleton guard.

    Instances are keyed by a fingerprint derived from ``brain_dir`` and the
    memory-backend fields of ``config``.  A caller that requests a different
    memory backend always gets a distinct instance, so it is never silently
    handed the wrong backend.

    Optional process-level services:
        event_bus:     Optional :class:`~hachi.core.events.EventBus`.  Set by
                       ``boot_agent`` when ``[events] bus_funnel=true``; used by
                       ``resume.py._get_process_bus()`` and the observability sink.
        wait_registry: Optional :class:`~hachi.core.runtime.waits.WaitConditionRegistry`.
                       Set by ``boot_agent`` when ``[jobs] durable_handlers=true``
                       so the scheduler sweep and wake endpoint share one registry.
    """

    skill_engine: Any  # SkillEngine
    mcp_manager: Any  # MCPManager
    graph_index: Any  # MemoryIndex | None
    memory_writer: Any  # MemoryWriter | None
    brain_dir: str
    # The provider over the memory files, which every session shares; None for
    # in_memory, which they don't.
    memory_provider: Any = field(default=None)  # FTS5MemoryProvider | None
    _fingerprint: str = field(default="", repr=False)
    initialized_at: float = field(default_factory=time.monotonic)
    # Process-level EventBus (None when bus_funnel flag is off).
    event_bus: Any = field(default=None)  # EventBus | None
    # Process-level WaitConditionRegistry (None when durable_handlers off).
    wait_registry: Any = field(default=None)  # WaitConditionRegistry | None
    # Hot-reload routing store (None until first session boots with routing).
    routing_store: Any = field(default=None)  # RoutingConfigStore | None
    # One Scheduler per process. A per-session Scheduler+ScheduleRunner pair over
    # the same schedules_file double-fires schedules and clobbers writes when two
    # sessions share a process.
    scheduler: Any = field(default=None)  # Scheduler | None
    scheduler_runner_started: bool = field(default=False)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def instance(cls) -> ProcessSharedServices | None:
        """Return the most-recently-created singleton, or ``None`` if none exists yet.

        Used by ``resume.py`` and other internal callers that need the process bus
        or wait registry without knowing which config fingerprint was used at boot.
        Returns the *first* (usually only) cached instance; multi-config processes
        are single-user/single-boot, so this is the correct one.
        """
        with _LOCK:
            if not _INSTANCES:
                return None
            # Return the most recently created instance (last insertion in dict order,
            # Python 3.7+ guaranteed).
            return next(reversed(_INSTANCES.values()))

    @classmethod
    def get_or_create(
        cls,
        config: dict[str, Any],
        brain_dir: str,
        *,
        force_reinit: bool = False,
    ) -> ProcessSharedServices:
        """Return the singleton for this (config, brain_dir) combination.

        Config fingerprint check:
          Instances are keyed by a fingerprint of ``(brain_dir, memory.backend)``.
          A caller requesting a different memory backend gets a
          distinct instance; it never silently inherits the first session's client.

        MCP health check:
          Before returning a cached instance the MCP manager is health-checked.
          If any server in the pool is dead the entire instance is torn down and
          re-initialized so sessions never inherit a broken pool.

        Args:
            config:       Full agent config dict (used for memory-backend selection).
            brain_dir:    Base data directory (platformdirs).
            force_reinit: If True, destroy the cached instance for this fingerprint
                          and create a fresh one.  Pass this in tests that need a
                          clean slate.
        """
        global _INSTANCES
        fp = _config_fingerprint(config, brain_dir)

        # Fast-path: check without the lock first (double-checked locking).
        if not force_reinit:
            existing = _INSTANCES.get(fp)
            if existing is not None:
                # Health-check before handing back a cached instance.
                if cls._mcp_pool_healthy(existing.mcp_manager):
                    return existing
                else:
                    logger.warning(
                        "ProcessSharedServices[%s]: MCP pool is unhealthy; "
                        "tearing down and re-initializing.",
                        fp,
                    )
                    force_reinit = True

        with _LOCK:
            # Re-check under the lock to avoid double-init races.
            if not force_reinit:
                existing = _INSTANCES.get(fp)
                if existing is not None:
                    if cls._mcp_pool_healthy(existing.mcp_manager):
                        return existing
                    logger.warning(
                        "ProcessSharedServices[%s]: MCP pool unhealthy under lock; "
                        "re-initializing.",
                        fp,
                    )

            new_instance = cls._init(config, brain_dir, fingerprint=fp)
            _INSTANCES[fp] = new_instance

        return new_instance

    @classmethod
    def _mcp_pool_healthy(cls, mcp_manager: Any) -> bool:
        """Return True if the MCP manager has no dead server connections.

        A dead pool is detected when at least one previously-started server is
        no longer alive.  An empty pool (no servers configured) is considered
        healthy because there is nothing to revive.
        """
        try:
            servers: dict[str, Any] = mcp_manager._servers
        except AttributeError:
            return True  # unknown manager type: assume healthy

        for server in servers.values():
            try:
                if not server.is_alive:
                    return False
            except Exception:
                return False  # unexpected error → treat as dead
        return True

    @classmethod
    def clear(cls) -> None:
        """Destroy all cached singletons (for testing only)."""
        global _INSTANCES
        with _LOCK:
            _INSTANCES.clear()

    @classmethod
    def clear_fingerprint(cls, config: dict[str, Any], brain_dir: str) -> None:
        """Destroy the singleton for a specific (config, brain_dir) pair (for testing only)."""
        global _INSTANCES
        fp = _config_fingerprint(config, brain_dir)
        with _LOCK:
            _INSTANCES.pop(fp, None)

    @classmethod
    def shutdown_all(cls) -> None:
        """Clear every cached singleton, as the test suite does when it ends."""
        global _INSTANCES
        with _LOCK:
            _INSTANCES.clear()

    def uptime_seconds(self) -> float:
        """How long (seconds) since this singleton was first created."""
        return time.monotonic() - self.initialized_at

    # ------------------------------------------------------------------
    # Private initialization
    # ------------------------------------------------------------------

    @classmethod
    def _init(
        cls, config: dict[str, Any], brain_dir: str, *, fingerprint: str = ""
    ) -> ProcessSharedServices:
        """One-time creation of all shared services."""
        from hachi.core.config import MemorySettings, get_hachi_paths
        from hachi.core.mcp import MCPManager
        from hachi.core.memory import resolve_provider
        from hachi.og_engine.engine import SkillEngine

        paths = get_hachi_paths()

        # --- SkillEngine (shared read-mostly index) ---
        skill_engine = SkillEngine(agent_role="orchestrator")
        default_skills_dir = Path(__file__).parent.parent / "default_skills"
        try:
            skill_engine.load_directory(paths.skills_dir)
        except OSError:
            logger.warning("ProcessSharedServices: workspace skill indexing failed", exc_info=True)
        try:
            if default_skills_dir.exists():
                skill_engine.load_directory(default_skills_dir)
        except OSError:
            logger.warning("ProcessSharedServices: default-skills indexing failed", exc_info=True)

        # --- MCPManager (shared MCP subprocess pool) ---
        mcp_manager = MCPManager()

        # --- The memory provider (shared by every session) ---
        _raw_memory = config.get("memory", {})
        _memory_settings = MemorySettings.model_validate(_raw_memory)
        _provider = resolve_provider(_memory_settings)
        _provider.initialize(brain_dir=brain_dir)

        # --- MemoryIndex / MemoryWriter over the memory files ---
        graph_index: Any = None
        memory_writer: Any = None
        # The keyword-only and sqlite backends search the memory files, so they need it.
        if _provider.reads_memory_files:
            try:
                from hachi.core.memory import MemoryIndex, MemoryWriter

                graph_index = MemoryIndex(
                    memory_dir=paths.memory_dir,
                    db_path=paths.memory_index_db,
                )
                graph_index.refresh()
                memory_writer = MemoryWriter(
                    memory_dir=paths.memory_dir,
                    graph_index=graph_index,
                )
                logger.info(
                    "ProcessSharedServices: MemoryIndex %d nodes; MemoryWriter ready",
                    graph_index.node_count,
                )
            except Exception:
                logger.debug("ProcessSharedServices: graph index init failed", exc_info=True)

        logger.info(
            "ProcessSharedServices[%s]: initialized (skills=%d, mcp=%s, graph=%s)",
            fingerprint or "default",
            len(skill_engine.get_all_nodes()),
            "ok",
            "ok" if graph_index else "none",
        )

        return cls(
            skill_engine=skill_engine,
            mcp_manager=mcp_manager,
            graph_index=graph_index,
            memory_writer=memory_writer,
            brain_dir=brain_dir,
            memory_provider=_wire_memory_files(_provider, graph_index, memory_writer),
            _fingerprint=fingerprint,
        )

    def session_memory(self, memory_settings: MemorySettings) -> MemoryProvider:
        """Return the memory provider a new session uses.

        Sessions share this process's provider over the memory files, so they share
        one embedding model. An ``in_memory`` store is each session's own.

        Args:
            memory_settings: The ``memory`` section of the session's config.

        Returns:
            The provider, initialized.
        """
        from hachi.core.memory import resolve_provider

        if self.memory_provider is not None:
            provider: MemoryProvider = self.memory_provider
            return provider
        provider = resolve_provider(memory_settings)
        provider.initialize(brain_dir=self.brain_dir)
        return provider


def resolve_session_store() -> Any:
    """Return the process-wide ``SessionStore`` (preferred) or a fresh fallback, else None.

    Durable ingress idempotency and the interactions routes read and write through it,
    so they use the same database as the rest of the gateway. Tests patch it to point
    at an isolated database.
    """
    try:
        shared = ProcessSharedServices.instance()
        store = getattr(shared, "session_store", None) if shared is not None else None
        if store is not None:
            return store
        from hachi.core.sessions import SessionStore

        return SessionStore()
    except Exception:  # pragma: no cover - store is best-effort; never break the turn
        return None
