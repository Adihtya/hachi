"""Cockpit models for the gateway config, the model list, and onboarding state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """Effective gateway config (GET /config + GET /models)."""

    provider_kind: str
    model: str
    tier: str  # "sandbox" | "guided" | "unrestricted"
    safety: str  # "guarded" | "standard" | "open"
    enable_session_history: bool
    enable_semantic_memory: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ConfigSnapshot:
        prov = d.get("provider") or {}
        perms = d.get("permissions") or {}
        mem = d.get("memory") or {}
        tier = perms.get("tier") or "guided"
        tier_to_safety = {"sandbox": "guarded", "unrestricted": "open"}
        safety = tier_to_safety.get(tier, "standard")
        return cls(
            provider_kind=prov.get("kind") or "anthropic",
            model=prov.get("model") or "claude-haiku-4-5",
            tier=tier,
            safety=safety,
            enable_session_history=bool(mem.get("enable_session_history", True)),
            enable_semantic_memory=bool(mem.get("enable_semantic_memory", True)),
        )


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """Available model (GET /models)."""

    id: str
    label: str
    provider: str
    recommended: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ModelInfo:
        return cls(
            id=d.get("id") or "",
            label=d.get("label") or d.get("id") or "",
            provider=d.get("provider") or "",
            recommended=bool(d.get("recommended", False)),
        )


@dataclass(frozen=True, slots=True)
class SetupState:
    """Onboarding state (GET /setup)."""

    setup_version: int
    selected_tier: str
    completed_steps: tuple[str, ...]
    needs_setup: bool
    anthropic_env: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SetupState:
        state = d.get("state") or {}
        env = d.get("environment") or {}
        return cls(
            setup_version=state.get("setup_version") or 0,
            selected_tier=state.get("selected_tier") or "",
            completed_steps=tuple(state.get("completed_steps") or []),
            needs_setup=bool(d.get("needs_setup", False)),
            anthropic_env=bool(env.get("anthropic_env", False)),
        )
