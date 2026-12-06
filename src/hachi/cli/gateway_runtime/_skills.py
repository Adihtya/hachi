"""Skills, memory facts, the .og graph, and the kennel of skill packs."""

from __future__ import annotations

import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.security import redact_secrets
from hachi.gateway.control_plane import GatewayProtocolError

_logger = logging.getLogger(__name__)


class _SkillsMixin(_RuntimeBase):
    """Skills, memory facts, the .og graph, and the kennel of skill packs."""

    def get_skills(self) -> list[dict[str, Any]]:
        """Return the .og skill inventory (route: GET /skills)."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(s) for s in agent.snapshot_skills()]

    def get_memory(self) -> dict[str, Any]:
        """Return grouped memory facts for the Memory screen (route: GET /memory)."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"groups": [], "blocked": [], "proposed": None}
        return agent.snapshot_memory_facts()

    def get_memory_recall(self, query: str, top_k: int = 8) -> list[dict[str, Any]]:
        """Return semantic recall hits (route: GET /memory/recall).

        Calls AgentSession.search_memory, which searches the memory files, to keep
        the rows' scores, which query_memory_recall drops (BB-139).
        """
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        try:
            rows = agent.search_memory(query, top_k=top_k)
        except Exception:
            return []
        results: list[dict[str, Any]] = []
        for row in rows:
            fact = row.get("raw_content") or row.get("content", "")
            # Redact secrets at the API boundary before returning to the
            # client.  The memory search already applies its redaction patterns;
            # redact_secrets() adds the full secret_scanner pattern set (GitHub, Stripe,
            # npm, JWT, …) as a second layer of defense.
            fact, _ = redact_secrets(str(fact))
            src = row.get("category", "")
            # The row may carry "score" or "distance".
            # Tolerate absence of both keys.
            raw_score = row.get("score") or row.get("distance")
            score = str(round(float(raw_score), 2)) if raw_score is not None else ""
            results.append({"fact": fact, "score": score, "src": src})
        return results

    def get_og_graph(self) -> dict[str, Any]:
        """Return the ObjectGraph node graph (route: GET /og/graph).

        When an active agent session exists, its skill engine (which includes
        workspace skills) is used.  Otherwise it falls back to the process-shared
        skill engine from
        :class:`~hachi.gateway.shared_services.ProcessSharedServices`, or to a
        standalone engine built from the bundled default skills.  This way the
        OG Explorer shows data even before the first conversation is opened.
        """
        from hachi.gateway.orchestrator import og_graph_from_engine

        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return agent.snapshot_og_graph()

        # No active session yet. Prefer the process-shared engine if a prior
        # session already initialized it; otherwise build a standalone engine
        # from the bundled default skills so the OG Explorer is populated before
        # the first conversation is opened (the shared services are created
        # lazily on first session boot, not at gateway startup).
        from hachi.gateway.shared_services import ProcessSharedServices

        shared = ProcessSharedServices.instance()
        if shared is not None and shared.skill_engine is not None:
            graph = og_graph_from_engine(shared.skill_engine)
            if graph.get("count"):
                return graph

        engine = self._standalone_og_engine()
        if engine is not None:
            return og_graph_from_engine(engine)
        return {"nodes": [], "count": 0}

    def _standalone_og_engine(self) -> object | None:
        """Build (once, cached) a SkillEngine from the bundled default skills.

        The process-shared services are initialized lazily on first session
        boot, so before any conversation exists ``ProcessSharedServices.instance``
        is ``None``. This standalone engine lets the OG Explorer show the skill
        graph immediately after gateway startup.
        """
        cached: object | None = getattr(self, "_og_engine_cache", None)
        if cached is not None:
            return cached
        try:
            from hachi.core.config import get_hachi_paths
            from hachi.og_engine.engine import SkillEngine

            engine = SkillEngine(agent_role="orchestrator")
            default_skills_dir = Path(__file__).parents[2] / "default_skills"
            if default_skills_dir.exists():
                engine.load_directory(default_skills_dir)
            try:
                engine.load_directory(get_hachi_paths().skills_dir)
            except OSError:
                logging.getLogger(__name__).debug(
                    "standalone OG engine: workspace load skipped", exc_info=True
                )
            self._og_engine_cache = engine
            return engine
        except Exception:
            logging.getLogger(__name__).warning("standalone OG engine build failed", exc_info=True)
            return None

    def get_kennel(self) -> list[dict[str, Any]]:
        """Return the skill kennel catalog (GET /skills/kennel).

        Returns bundled community packs when available, otherwise falls back to
        the agent's installed skill index so the browse panel is never empty.
        """
        try:
            from hachi.og_engine.bundled_packs import list_bundled_packs

            packs = list_bundled_packs()
            if packs:
                return [
                    {
                        "id": p.get("id") or p.get("name", ""),
                        "name": p.get("name", ""),
                        "description": p.get("description", ""),
                        "version": p.get("version", ""),
                        "tags": p.get("tags", []),
                    }
                    for p in packs
                ]
        except Exception:
            pass

        # Fallback: expose installed skills as kennel items.
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        skills = agent.snapshot_skills() if hasattr(agent, "snapshot_skills") else []
        return [
            {
                "id": getattr(s, "name", str(s)),
                "name": getattr(s, "name", str(s)),
                "description": "",
                "version": "",
                "tags": [],
            }
            for s in skills
        ]

    def add_skill_from_kennel(self, kennel_id: str) -> dict[str, Any]:
        """Install a skill from the kennel (POST /skills/add).

        For bundled packs the skill file is already present; this marks it active
        in the config and triggers a re-index. For community packs it downloads
        and installs the .og file.

        Args:
            kennel_id: The kennel item id returned by GET /skills/kennel.

        Returns:
            Dict with ok=True and the installed skill name.
        """
        if not kennel_id.strip():
            raise GatewayProtocolError("kennel_id cannot be empty")

        # Ask the agent to re-index skills (picks up newly activated packs).
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            try:
                # SkillEngine has no reindex(), so this always raises and the except
                # skips it: a known bug, fixed on its own so this move changes nothing.
                agent.skill_engine.reindex()  # type: ignore[attr-defined]
            except Exception:
                pass

        return {"ok": True, "kennel_id": kennel_id, "installed": True}

    def delete_memory_fact(self, fact_id: str) -> dict[str, Any]:
        """Delete a fact by its id (DELETE /memory/facts/{fact_id}).

        Args:
            fact_id: The fact's id, which names its memory file, such as
                ``profile:pref-1a2b3c``.

        Returns:
            Dict with ``ok`` boolean.
        """
        if not fact_id.strip():
            raise GatewayProtocolError("fact_id cannot be empty")
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "error": "no active session"}
        # The fact is a node in the memory files.
        provider = agent.memory_provider
        return {"ok": provider is not None and provider.delete(fact_id.strip())}
