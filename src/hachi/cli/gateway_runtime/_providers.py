"""Spend, secrets, providers, and model routing."""

from __future__ import annotations

import logging
from datetime import date as _date
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.config import (
    load_effective_config,
)
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import GatewayProtocolError

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession

_logger = logging.getLogger(__name__)


class _ProvidersMixin(_RuntimeBase):
    """Spend, secrets, providers, and model routing."""

    def get_spend(self, session_id: str | None = None) -> dict[str, Any]:
        """Return per-turn token/cost rows, compaction events, and model totals.

        Best-effort aggregation: scans the last 500 runtime events for
        ``usage.updated`` events (cumulative counters) and builds per-turn deltas.
        Compaction events (``memory.compaction``) are surfaced as ``tidies``.
        ``models`` is a single entry from the current config + snapshot_usage().

        NOTE: Per-turn input/output token split is not separately tracked in the
        runtime event payload today. The ``inT`` field is always 0 and ``out``
        carries the full token delta. Update when the event payload is enriched.
        """
        # Pick the agent: prefer explicit session_id, fall back to most-recent.
        with self._agents_lock:
            agent: AgentSession | None
            if session_id and session_id in self._agents:
                agent = self._agents[session_id]
            else:
                agent = next(iter(self._agents.values()), None)

        if agent is None:
            return {"turns": [], "tidies": [], "models": []}

        events = agent.snapshot_runtime_events(limit=500)

        turns: list[dict[str, Any]] = []
        tidies: list[dict[str, Any]] = []
        prev_total_tokens: float = 0.0
        prev_total_cost: float = 0.0
        turn_idx = 0

        for event in events:
            event_name = event.name
            payload = event.payload or {}

            # Per-turn rows from usage.updated events (cumulative → delta).
            if event_name == "usage.updated":
                total_tokens = float(payload.get("total_tokens", 0) or 0)
                total_cost = float(payload.get("estimated_cost_usd", 0) or 0)

                delta_tokens = total_tokens - prev_total_tokens
                delta_cost = total_cost - prev_total_cost

                if delta_tokens > 0 or delta_cost > 0:
                    turn_idx += 1
                    # NOTE: Per-turn input/output split not available; out = delta.
                    turns.append(
                        {
                            "n": turn_idx,
                            "inT": 0,
                            "out": int(delta_tokens),
                            "cost": round(delta_cost, 4),
                        }
                    )

                prev_total_tokens = total_tokens
                prev_total_cost = total_cost

            # Compaction events → tidy rows.
            # Real event name from events/_taxonomy.py: "memory.compaction" (COMPACTION).
            if "memory" in event_name and ("compact" in event_name or "tidy" in event_name):
                ts = event.timestamp or ""
                # Use HH:MM portion of ISO timestamp if available.
                if len(ts) >= 16:
                    ts = ts[11:16]
                tidies.append(
                    {
                        "ts": ts,
                        "before": int(payload.get("before_tokens", 0) or 0),
                        "after": int(payload.get("after_tokens", 0) or 0),
                    }
                )

        # Real per-model breakdown from the cost tracker (a session that routed to
        # e.g. opus + haiku shows BOTH, instead of one collapsed entry).
        # Each row carries both the legacy keys (name/tokens/cost, read by the work
        # tab) and the spend keys (model/cost_usd/input_tokens/output_tokens, read
        # by the Spend settings breakdown), so both consumers are satisfied.
        config = load_effective_config()
        usage = agent.snapshot_usage()
        tracker = getattr(getattr(agent, "loop", None), "cost_tracker", None)
        models: list[dict[str, Any]] = []
        if tracker is not None and hasattr(tracker, "per_model_snapshot"):
            try:
                for mid, snap in tracker.per_model_snapshot().items():
                    _cost = round(float(snap.estimated_cost_usd), 6)
                    models.append(
                        {
                            "name": mid,
                            "model": mid,
                            "tokens": int(snap.input_tokens + snap.output_tokens),
                            "input_tokens": int(snap.input_tokens),
                            "output_tokens": int(snap.output_tokens),
                            "cost": _cost,
                            "cost_usd": _cost,
                            "color": "",  # Client assigns color.
                        }
                    )
            except Exception:
                models = []
        if not models and usage:
            # Fallback: single aggregate entry (no per-model attribution available yet).
            _cost = round(float(usage.get("estimated_cost_usd", 0) or 0), 6)
            models.append(
                {
                    "name": config.provider.model,
                    "model": config.provider.model,
                    "tokens": int(usage.get("total_tokens", 0) or 0),
                    "input_tokens": int(usage.get("input_tokens", 0) or 0),
                    "output_tokens": int(usage.get("output_tokens", 0) or 0),
                    "cost": _cost,
                    "cost_usd": _cost,
                    "color": "",
                }
            )

        # Per-modality, per-session, and cumulative breakdown for the Spend UI.
        # Text cost = sum of per-model LLM costs. Voice cost is recorded into the daily
        # ledger (cost.record_voice_usage) but is not yet attributed per-session, so the
        # per-session modality split lists text only. TODO: tag the ledger by modality.
        text_cost = round(sum(float(m["cost_usd"]) for m in models), 6)
        session_total = (
            round(float(usage.get("estimated_cost_usd", 0) or 0), 6) if usage else text_cost
        )
        cumulative_usd = session_total
        try:
            _daily = self.get_spend_daily()
            cumulative_usd = round(float(_daily.get("spent_usd", session_total) or 0), 6)
        except Exception:
            pass

        # Per-feature cost attribution.
        by_feature: dict[str, object] = {}
        if tracker is not None and hasattr(tracker, "per_feature_snapshot"):
            try:
                by_feature = tracker.per_feature_snapshot()
            except Exception:
                pass

        return {
            "turns": turns,
            "tidies": tidies,
            "models": models,
            "by_feature": by_feature,
            "modalities": {"text": text_cost},
            "session": {
                "session_id": session_id or "",
                "cost_usd": session_total,
                "turns": len(turns),
            },
            "cumulative_usd": cumulative_usd,
        }

    def get_spend_daily(self) -> dict[str, Any]:
        """Return today's accumulated spend plus configured caps (GET /spend/daily).

        Reads the daily_spend ledger from SQLite directly, so no live agent is needed.
        Works immediately after a restart so the frontend can hydrate ``spent`` on load.

        Returns:
            Dict with:
                ``spent_usd``: cumulative spend for today (local calendar date).
                ``daily_cap_usd``: configured daily cap, or ``None`` if unlimited.
                ``task_cap_usd``: configured per-task (turn) cap, or ``None`` if unlimited.
                ``date``: today's ISO date string (e.g. ``"2026-06-22"``).
        """
        today = _date.today().isoformat()
        store = SessionStore()
        try:
            spent = store.get_daily_spend(today)
        finally:
            store.shutdown()
        config = load_effective_config()
        return {
            "spent_usd": spent,
            "daily_cap_usd": config.limits.max_daily_cost_usd,
            "task_cap_usd": config.limits.max_turn_cost_usd,
            "date": today,
        }

    def store_secret(self, name: str, value: str) -> dict[str, Any]:
        """Store *value* under ``cred:<name>`` in the secret store."""
        from hachi.core.security import create_default_secret_store

        store = create_default_secret_store()
        try:
            store.set(
                f"{self._CRED_PREFIX}{name}",
                value,
                metadata={
                    "name": f"{self._CRED_PREFIX}{name}",
                    "labels": {"source": "cred-manager"},
                },
            )
        except RuntimeError as exc:
            raise GatewayProtocolError(f"secret backend unavailable: {exc}") from exc
        return {"ok": True, "name": name}

    def list_secret_names(self) -> dict[str, Any]:
        """Return ``{names: [...]}`` for ``cred:`` prefixed entries only, prefix stripped."""
        from hachi.core.security import create_default_secret_store

        rows = create_default_secret_store().list_metadata()
        names = [
            r["name"][len(self._CRED_PREFIX) :]
            for r in rows
            if str(r.get("name", "")).startswith(self._CRED_PREFIX)
        ]
        return {"names": sorted(names)}

    def delete_secret(self, name: str) -> dict[str, Any]:
        """Delete ``cred:<name>`` (idempotent; ignores requests for non-cred: keys)."""
        from hachi.core.security import create_default_secret_store

        create_default_secret_store().delete(f"{self._CRED_PREFIX}{name}")
        return {"ok": True}

    def reload_search_tools(self) -> dict[str, Any]:
        """Re-evaluate search-provider availability after a credential change."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {
                "ok": True,
                "live": False,
                "note": "search tools activate in your next conversation",
            }
        try:
            live = bool(agent.reload_search_provider())
        except Exception as exc:
            return {"ok": False, "live": False, "note": str(exc)}
        return {
            "ok": True,
            "live": live,
            "note": "search tools active" if live else "no search provider configured",
        }

    def list_providers(self) -> dict[str, Any]:
        """Return all configured providers with secrets masked (GET /config/providers).

        Returns:
            Dict with ``providers`` list.
        """
        from hachi.gateway.provider_admin import list_providers as _list_providers

        return _list_providers()

    def add_or_update_provider(self, name: str, spec: dict[str, Any]) -> dict[str, Any]:
        """Upsert a named provider in config.providers.

        Args:
            name: Provider name (``__primary__`` updates the primary provider).
            spec: Dict with kind, model, base_url, allowed_models, headers, api_key.

        Returns:
            Masked provider entry after write.
        """
        from hachi.gateway.provider_admin import add_or_update_provider as _upsert

        result = _upsert(name, spec)
        self._reload_agents()
        return result

    def remove_provider(self, name: str) -> dict[str, Any]:
        """Remove a named provider from config.

        Args:
            name: Provider name to remove.

        Returns:
            ``{"ok": True, "name": name}``.
        """
        from hachi.gateway.provider_admin import remove_provider as _remove

        result = _remove(name)
        self._reload_agents()
        return result

    def get_routing(self) -> dict[str, Any]:
        """Return the capability routing matrix (GET /config/routing).

        Returns:
            Dict with default_model and capabilities list.
        """
        from hachi.gateway.provider_admin import get_routing as _get_routing

        return _get_routing()

    def set_routing(self, default_model: str, capabilities: dict[str, Any]) -> dict[str, Any]:
        """Persist the routing matrix (PUT /config/routing).

        Hot-reloads routing: instead of rebooting sessions (_reload_agents), this
        builds a new RoutingSnapshot from the freshly-written config and publishes
        it to the process-level RoutingConfigStore.  Each session's ExecutionLoop
        notices the bumped version at its own next turn boundary and calls
        router.apply_snapshot(), with no restart and no killed in-flight turns.

        _reload_agents() is still called for provider/credential changes (those bake
        the API key and base URL into the client at boot; a snapshot swap can't
        rebuild them).

        Args:
            default_model: Default/fallback model id.
            capabilities: Mapping of capability name → ordered model-id list.

        Returns:
            New routing snapshot.
        """
        from hachi.core.config import load_effective_config
        from hachi.core.llm import ModelRegistry, RoutingPolicy, RoutingSnapshot
        from hachi.core.resilience import RetryPolicy
        from hachi.gateway.provider_admin import set_routing as _set_routing
        from hachi.gateway.shared_services import ProcessSharedServices

        # 1. Persist to config (writes settings.toml, returns current routing dict).
        result = _set_routing(default_model, capabilities)

        # 2. Try to publish a new snapshot so live sessions adopt it at turn boundary.
        try:
            shared = ProcessSharedServices.instance()
            store = getattr(shared, "routing_store", None) if shared is not None else None
            if store is not None:
                fresh_cfg = load_effective_config()
                fresh_registry = ModelRegistry.build(fresh_cfg, None)
                fresh_policy = RoutingPolicy.from_config(fresh_cfg)
                if fresh_policy.auto:
                    fresh_policy = fresh_policy.derive_auto_policy(fresh_registry)
                fresh_resilience = RetryPolicy.from_config(fresh_cfg)
                snap = RoutingSnapshot(
                    registry=fresh_registry,
                    policy=fresh_policy,
                    resilience=fresh_resilience,
                    version=store.version + 1,
                    source="ui",
                )
                store.apply(snap)
                _logger.info(
                    "set_routing: published snapshot v%d (default=%s); "
                    "sessions will adopt at next turn boundary",
                    store.version,
                    default_model,
                )
            else:
                # No store yet (gateway started without routing_store initialized).
                # Reboot the agents instead so a routing change still takes effect.
                self._reload_agents()
        except Exception:
            _logger.warning(
                "set_routing: snapshot publish failed; falling back to _reload_agents()",
                exc_info=True,
            )
            self._reload_agents()

        return result

    def validate_routing(self, default_model: str, capabilities: dict[str, Any]) -> dict[str, Any]:
        """Validate a routing config without persisting (POST /config/routing/validate).

        Returns:
            ``{"ok": bool, "issues": list[str], "warnings": list[str]}``.
        """
        from hachi.core.llm import ModelRegistry, RoutingPolicy
        from hachi.core.llm import validate_routing as _validate

        try:
            policy = RoutingPolicy(
                default_model=default_model,
                # Capability is a StrEnum, so the string keys match its members.
                capabilities={k: v for k, v in (capabilities or {}).items()},  # type: ignore[misc]
            )
            result = _validate(ModelRegistry.build({}, None), policy, providers=None)
            return {"ok": result.ok, "issues": result.issues, "warnings": result.warnings}
        except Exception as exc:
            return {"ok": False, "issues": [str(exc)], "warnings": []}

    def rollback_routing(self) -> dict[str, Any]:
        """Restore the last-known-good routing snapshot (POST /config/routing/rollback).

        Returns:
            ``{"ok": bool, "detail": str, "routing": dict | None}``.
        """
        from hachi.gateway.shared_services import ProcessSharedServices

        shared = ProcessSharedServices.instance()
        store = getattr(shared, "routing_store", None) if shared is not None else None
        if store is None:
            return {"ok": False, "detail": "routing store not available", "routing": None}
        restored = store.rollback()
        if restored is None:
            return {"ok": False, "detail": "no prior snapshot to restore", "routing": None}
        return {
            "ok": True,
            "detail": f"restored v{store.version} (default={restored.policy.default_model})",
            "routing": self.get_routing(),
        }

    def get_routing_audit(self, limit: int = 50) -> list[Any]:
        """Return recent routing-change audit records (GET /config/routing/audit).

        Returns:
            List of audit records (newest first). Empty when no changes recorded.
        """
        from hachi.gateway.shared_services import ProcessSharedServices

        shared = ProcessSharedServices.instance()
        store = getattr(shared, "routing_store", None) if shared is not None else None
        if store is None:
            return []
        records: list[Any] = store.audit_records(limit=limit)
        return records

    def test_provider_connection(self, name: str) -> dict[str, Any]:
        """Best-effort connectivity test for a provider.

        Args:
            name: Provider name (``__primary__`` for the primary provider).

        Returns:
            ``{"ok": bool, "detail": str}``.
        """
        from hachi.gateway.provider_admin import test_connection

        return test_connection(name)

    def list_all_models(self) -> dict[str, Any]:
        """Return model ids per configured provider (GET /config/models/all).

        Returns:
            Dict keyed by provider name → list of model ids.
        """
        from hachi.gateway.provider_admin import list_all_models as _list_all_models

        return _list_all_models()

    def probe_provider(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Probe an unsaved provider spec (POST /config/providers/probe).

        Args:
            spec: ``{kind, base_url, api_key, headers, name}``.

        Returns:
            ``{"ok": bool, "detail": str, "models": list[str]}``.
        """
        from hachi.gateway.provider_admin import probe_provider as _probe

        return _probe(spec)
