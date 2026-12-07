"""Reading and changing the config, the provider, and first-run setup."""

from __future__ import annotations

import logging
from typing import Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.config import (
    OnboardingService,
    load_effective_config,
    looks_like_env_var_name,
    persist_provider_api_key,
    write_global_config,
)
from hachi.core.security import create_default_secret_store
from hachi.gateway.control_plane import GatewayProtocolError
from hachi.gateway.workspace import get_permissions_file

_logger = logging.getLogger(__name__)


class _ConfigMixin(_RuntimeBase):
    """Reading and changing the config, the provider, and first-run setup."""

    def capabilities(self) -> list[dict[str, Any]]:
        config = load_effective_config()
        # Pull OAuth status for each capability from the connector registry.
        # Import is deferred to avoid circular imports at module load time.
        try:
            from hachi.integrations.oauth_flow import connector_status as _connector_status
        except Exception:
            # The import probe failed; the name is never read.
            _connector_status = None  # type: ignore[assignment]  # noqa: F841

        items: list[dict[str, Any]] = []
        for capability_id, state in config.capabilities.items():
            entry: dict[str, Any] = {
                "id": capability_id,
                "kind": "native_integration",
                "enabled": bool(state.enabled),
                "configured": bool(state.configured),
                "secret_ref": state.secret_ref,
                # OAuth status fields, present when the connector is in the registry
                "auth_type": "none",
                "connected": False,
                "status": "disconnected",
            }
            if _connector_status is not None:
                try:
                    oauth = _connector_status(capability_id)
                    entry["auth_type"] = oauth["auth_type"]
                    entry["connected"] = oauth["connected"]
                    # Override "configured" with the registry's view (env var present)
                    # only when the connector is OAuth2; otherwise keep the config value.
                    if oauth["auth_type"] == "oauth2":
                        entry["configured"] = oauth["configured"]
                    entry["status"] = oauth["status"]
                except Exception:
                    pass
            items.append(entry)
        return items

    def get_config(self) -> dict[str, Any]:
        # BB-57: GET /config must never echo secret-shaped fields. Mirror the
        # masking GET /config/providers already applies via provider_admin._mask_provider
        # (drops api_key_ref/api_key_env/base_url, masks header values). The raw
        # ResolvedConfig would leak env-var names, base URLs, and raw header values
        # (e.g. Authorization bearer tokens) verbatim.
        from hachi.gateway.provider_admin import _mask_provider

        config = load_effective_config()
        raw = config.model_dump(mode="python", exclude_none=True)

        raw["provider"] = _mask_provider("__primary__", config.provider)
        raw["providers"] = {
            name: _mask_provider(name, ps) for name, ps in (config.providers or {}).items()
        }

        capabilities_block = raw.get("capabilities")
        if isinstance(capabilities_block, dict):
            for entry in capabilities_block.values():
                if isinstance(entry, dict) and entry.get("secret_ref"):
                    entry["secret_ref"] = "***"

        # Ensure GET /config always includes a ``limits`` block with the frontend-facing
        # keys ``per_task_cap_usd`` / ``daily_cap_usd`` so caps saved via PUT /config/limits
        # round-trip on reload.
        # Internally: max_turn_cost_usd = per-task cap, max_daily_cost_usd = daily cap.
        limits_block = raw.setdefault("limits", {})
        limits_block["per_task_cap_usd"] = getattr(config.limits, "max_turn_cost_usd", None)
        limits_block["daily_cap_usd"] = getattr(config.limits, "max_daily_cost_usd", None)
        return raw

    def update_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = payload.get("provider", payload)
        if not isinstance(provider, dict):
            raise GatewayProtocolError("provider payload must be an object")

        config = load_effective_config()
        current_provider_kind = str(config.provider.kind).strip()
        current_provider_model = str(config.provider.model).strip()
        kind = provider.get("kind")
        model = provider.get("model")
        base_url = provider.get("base_url")
        api_key = provider.get("api_key")
        api_key_ref = provider.get("api_key_ref")
        api_key_env = provider.get("api_key_env")

        if kind is not None:
            from typing import get_args

            from hachi.core.config import ProviderKind

            kind_text = str(kind)
            _valid_kinds = set(get_args(ProviderKind))
            if kind_text not in _valid_kinds:
                raise GatewayProtocolError(
                    f"provider.kind must be one of: {', '.join(sorted(_valid_kinds))}"
                )
            # The check above limits kind_text to the ProviderKind values.
            config.provider.kind = kind_text  # type: ignore[assignment]

        if model is not None:
            model_text = str(model).strip()
            if not model_text:
                raise GatewayProtocolError("provider.model cannot be empty")
            from hachi.core.config import resolve_provider_model

            config.provider.model = resolve_provider_model(
                str(config.provider.kind),
                model_text,
                previous_kind=current_provider_kind,
                previous_model=current_provider_model,
            )
        elif kind is not None and str(config.provider.kind).strip() != current_provider_kind:
            from hachi.core.config import resolve_provider_model

            config.provider.model = resolve_provider_model(
                str(config.provider.kind),
                None,
                previous_kind=current_provider_kind,
                previous_model=current_provider_model,
            )

        if base_url is not None:
            config.provider.base_url = str(base_url).strip() or None

        # API key handling: persist raw secrets to the secret store + process
        # env (never the config file); record only the env-var NAME. A raw key may
        # arrive via `api_key` (preferred) or, for backward compatibility, as a
        # non-env-name `api_key_ref`.
        raw_api_key = api_key
        if not raw_api_key and api_key_ref and not looks_like_env_var_name(str(api_key_ref)):
            raw_api_key = api_key_ref
            api_key_ref = None

        if api_key_env is not None:
            config.provider.api_key_env = str(api_key_env).strip() or None

        if raw_api_key:
            env_name = persist_provider_api_key(
                str(config.provider.kind),
                str(raw_api_key),
                api_key_env=config.provider.api_key_env,
                secret_store=create_default_secret_store(),
            )
            if env_name:
                config.provider.api_key_ref = env_name
                config.provider.api_key_env = env_name
        elif api_key_ref is not None:
            config.provider.api_key_ref = str(api_key_ref).strip() or None

        write_global_config(config)
        # Provider/credential changes are baked into the LLM client at boot, so
        # reboot any live session to apply them without a manual restart.
        self._reload_agents()
        return config.model_dump(mode="python", exclude_none=True)

    def validate_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = payload.get("provider", payload)
        if not isinstance(provider, dict):
            raise GatewayProtocolError("provider payload must be an object")

        kind = str(provider.get("kind") or "").strip()
        model = str(provider.get("model") or "").strip()
        api_key_ref = str(provider.get("api_key_ref") or "").strip()
        api_key_env = str(provider.get("api_key_env") or "").strip()
        errors: list[str] = []
        warnings: list[str] = []

        from typing import get_args

        from hachi.core.config import ProviderKind

        _valid_kinds = set(get_args(ProviderKind))
        if kind not in _valid_kinds:
            errors.append(f"provider.kind must be one of: {', '.join(sorted(_valid_kinds))}")
        if not model:
            errors.append("provider.model is required")

        if kind in {"anthropic", "openai-compatible"} and not (api_key_ref or api_key_env):
            warnings.append("api_key_ref or api_key_env should be set for remote providers")

        if kind == "ollama" and not str(provider.get("base_url") or "").strip():
            warnings.append("base_url is recommended for ollama providers")

        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}

    def update_permissions(self, payload: dict[str, Any]) -> dict[str, Any]:
        permissions = payload.get("permissions", payload)
        if not isinstance(permissions, dict):
            raise GatewayProtocolError("permissions payload must be an object")

        tier = str(permissions.get("tier") or "").strip()
        if tier and tier not in {"sandbox", "guided", "unrestricted"}:
            raise GatewayProtocolError("permissions.tier must be sandbox, guided, or unrestricted")

        ask_before = permissions.get("ask_before")
        if ask_before is not None and not isinstance(ask_before, dict):
            raise GatewayProtocolError("permissions.ask_before must be an object")

        config = load_effective_config()
        if tier:
            # tier was checked against the three tiers above.
            config.permissions.tier = tier  # type: ignore[assignment]
        if isinstance(ask_before, dict):
            # Only the recognized "Ask before…" rule keys may be set; each value
            # must be a boolean. This persists the Settings panel toggles so they
            # survive a reload (the rule labels live in the frontend).
            valid_keys = set(config.permissions.ask_before.model_dump().keys())
            for key, value in ask_before.items():
                if key not in valid_keys:
                    raise GatewayProtocolError(
                        f"permissions.ask_before.{key} is not a recognized rule"
                    )
                if not isinstance(value, bool):
                    raise GatewayProtocolError(f"permissions.ask_before.{key} must be a boolean")
                setattr(config.permissions.ask_before, key, value)

        write_global_config(config)

        # write_global_config persists the tier to settings.toml, but
        # PermissionGate reads device-permissions.og (not settings.toml).  A tier
        # change must therefore regenerate the .og so that (a) fresh boots pick it up
        # and (b) boot_agent's reconcile step can detect the drift.
        if tier:
            _perm_file = get_permissions_file()
            try:
                from hachi.core.security import PermissionGate, generate_permissions_og

                # Preserve any custom allowed_paths the user added manually.
                _custom_paths: list[str] | None = None
                if _perm_file.exists():
                    try:
                        _gate = PermissionGate(_perm_file)
                        if not _gate._fs.allow_all and _gate._fs.allowed_paths:
                            _custom_paths = [str(p) for p in _gate._fs.allowed_paths]
                    except Exception:
                        pass
                _og_content = generate_permissions_og(tier, _custom_paths)
                _tmp = _perm_file.with_suffix(".og.tmp")
                _tmp.write_text(_og_content, encoding="utf-8")
                import os as _os

                _os.replace(_tmp, _perm_file)
            except Exception:
                _logger.warning(
                    "update_permissions: failed to regenerate device-permissions.og", exc_info=True
                )

        return config.model_dump(mode="python", exclude_none=True)

    def update_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        memory = payload.get("memory", payload)
        if not isinstance(memory, dict):
            raise GatewayProtocolError("memory payload must be an object")

        config = load_effective_config()
        if "enable_session_history" in memory:
            value = memory["enable_session_history"]
            if not isinstance(value, bool):
                raise GatewayProtocolError("memory.enable_session_history must be a boolean")
            config.memory.enable_session_history = value
        if "enable_semantic_memory" in memory:
            value = memory["enable_semantic_memory"]
            if not isinstance(value, bool):
                raise GatewayProtocolError("memory.enable_semantic_memory must be a boolean")
            config.memory.enable_semantic_memory = value

        write_global_config(config)
        return config.model_dump(mode="python", exclude_none=True)

    def list_models(self) -> list[dict[str, Any]]:
        """Return provider-specific model lists using live discovery when possible.

        Attempts live discovery via the same path as the ``hachi models`` CLI command.
        Falls back to a current static list when the provider API is unreachable or
        no API key is configured.  The configured default model is always present.

        Keep the static fallback list current. It includes claude-opus-4-8,
        claude-sonnet-4-6, and claude-haiku-4-5.
        """
        # Current static fallback lists per provider kind.
        _STATIC_FALLBACK: dict[str, list[str]] = {
            "anthropic": [
                "claude-haiku-4-5",
                "claude-sonnet-4-6",
                "claude-opus-4-8",
            ],
            "openai-compatible": ["gpt-4.1-mini", "gpt-4.1"],
            "ollama": ["llama3.1:8b", "qwen2.5-coder:7b"],
        }
        config = load_effective_config()
        kind = config.provider.kind
        current = config.provider.model
        allowed = list(getattr(config.provider, "allowed_models", []) or [])

        # Attempt live discovery, the same path as the ``hachi models`` CLI command.
        discovered: list[str] = []
        try:
            from hachi.core.llm import create_llm_client, resolve_available_models

            provider_config = {
                "kind": kind,
                "model": current,
                "api_key_ref": getattr(config.provider, "api_key_ref", None),
                "api_key_env": getattr(config.provider, "api_key_env", None),
                "base_url": getattr(config.provider, "base_url", None),
            }
            client = create_llm_client(provider_config, secret_store=create_default_secret_store())
            try:
                discovered = client.list_models()
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
        except Exception:
            # Offline, missing API key, or import error: fall through to the static list.
            pass

        if discovered:
            from hachi.core.llm import resolve_available_models

            model_ids = resolve_available_models(discovered, allowed, current)
        else:
            # Static fallback: use allowlist if configured, else provider defaults.
            fallback = list(allowed) if allowed else _STATIC_FALLBACK.get(kind, [current])
            model_ids = list(fallback)
            if current and current not in model_ids:
                model_ids.insert(0, current)

        return [
            {
                "id": model,
                "label": model,
                "provider": kind,
                "recommended": model == current,
            }
            for model in model_ids
        ]

    def setup_state(self) -> dict[str, Any]:
        service = OnboardingService()
        state = service.resume_state()
        return {
            "state": state.model_dump(mode="python", exclude_none=True),
            "needs_setup": service.needs_setup(),
            "environment": service.detect_environment(),
        }

    def apply_setup(self, payload: dict[str, Any]) -> dict[str, Any]:
        plan_payload = payload.get("plan", payload)
        if not isinstance(plan_payload, dict):
            raise GatewayProtocolError("setup payload must be an object")

        service = OnboardingService()
        try:
            plan = service.apply_setup(plan_payload)
        except ValueError as exc:
            raise GatewayProtocolError(str(exc)) from exc
        # Apply provider/credential changes from the wizard to any live session.
        self._reload_agents()
        return {
            "ok": True,
            "plan": plan.model_dump(mode="python", exclude_none=True),
            "state": service.resume_state().model_dump(mode="python", exclude_none=True),
        }
