"""Capabilities, limits, allowed folders and commands, and always-allow rules."""

from __future__ import annotations

import logging
from typing import Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.config import (
    load_effective_config,
    write_global_config,
)
from hachi.gateway.control_plane import GatewayProtocolError
from hachi.gateway.workspace import get_permissions_file
from hachi.tools.keyword_memory_tools import save_fact

_logger = logging.getLogger(__name__)


class _PermissionsMixin(_RuntimeBase):
    """Capabilities, limits, allowed folders and commands, and always-allow rules."""

    def set_capability_enabled(self, cap_id: str, enabled: bool) -> dict[str, Any]:
        """Toggle a capability on/off and persist to global config (PUT /capabilities/{id}/enabled).

        Mirrors update_permissions: load config, mutate, write, return result.
        """
        config = load_effective_config()
        if cap_id not in config.capabilities:
            raise GatewayProtocolError(f"unknown capability '{cap_id}'")
        config.capabilities[cap_id].enabled = bool(enabled)
        write_global_config(config)
        return {
            "id": cap_id,
            "enabled": bool(enabled),
            "configured": bool(config.capabilities[cap_id].configured),
        }

    def add_memory_fact(self, group: str, text: str) -> dict[str, Any]:
        """Add a fact to a memory group (POST /memory/facts).

        A ``core_memory`` fact goes to the workspace facts, and a ``user_profile`` or
        ``agent_profile`` fact to that profile, through the session's memory provider.

        Args:
            group: One of core_memory, user_profile, agent_profile.
            text:  Plain-text fact to persist.

        Returns:
            Dict with the fact's ``id``, or an empty id and an ``error`` that says why
            it wasn't saved.
        """
        if not text.strip():
            raise GatewayProtocolError("text cannot be empty")
        if group not in self._MEMORY_GROUPS:
            raise GatewayProtocolError(
                f"group must be one of: {', '.join(sorted(self._MEMORY_GROUPS))}"
            )
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"id": "", "error": "no active session"}
        return save_fact(agent.memory_provider, text.strip(), category=group)

    def update_limits(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist per-task and daily spend caps to global config (PUT /config/limits).

        Reads the existing config, updates limits.max_turn_cost_usd (frontend:
        ``per_task_cap_usd``) and limits.max_daily_cost_usd (frontend: ``daily_cap_usd``),
        writes back, and returns the updated config dump.

        Args:
            payload: Dict with optional ``per_task_cap_usd`` and ``daily_cap_usd`` (float, USD).

        Returns:
            Updated config dict.
        """
        per_task = payload.get("per_task_cap_usd")
        daily = payload.get("daily_cap_usd")

        config = load_effective_config()
        if per_task is not None:
            try:
                val = float(per_task)
                config.limits.max_turn_cost_usd = val if val > 0 else None
            except (TypeError, ValueError):
                raise GatewayProtocolError("per_task_cap_usd must be a number") from None
        if daily is not None:
            try:
                val = float(daily)
                # max_daily_cost_usd is the rolling calendar-day cap; distinct from
                # max_session_cost_usd which caps a single conversation session.
                config.limits.max_daily_cost_usd = val if val > 0 else None
            except (TypeError, ValueError):
                raise GatewayProtocolError("daily_cap_usd must be a number") from None

        write_global_config(config)
        return config.model_dump(mode="python", exclude_none=True)

    def add_allowed_folder(self, folder_path: str) -> dict[str, Any]:
        """Append a folder path to device-permissions.og allowed_paths.

        Mutates the on-disk device-permissions.og file using the same approach
        as the ``hachi permissions --allow`` CLI command.

        Args:
            folder_path: The path to add. Will be expanded and resolved.

        Returns:
            Dict with ok=True and the resolved path.
        """
        from pathlib import Path as _Path

        path = folder_path.strip()
        if not path:
            raise GatewayProtocolError("path cannot be empty")

        permissions_file = get_permissions_file()
        if not permissions_file.exists():
            raise GatewayProtocolError("device-permissions.og not found. Run `hachi setup` first.")

        resolved = str(_Path(path).expanduser().resolve())
        content = permissions_file.read_text(encoding="utf-8")
        lines = content.splitlines()
        modified = False
        for i, line in enumerate(lines):
            if line.strip().startswith("allowed_paths="):
                current_value = line.split("=", 1)[1].strip()
                existing = [t.strip() for t in current_value.split(",") if t.strip()]
                if resolved not in existing:
                    existing.append(resolved)
                    lines[i] = f"allowed_paths={', '.join(existing)}"
                    modified = True
                break

        if modified:
            permissions_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {"ok": True, "path": resolved, "modified": modified}

    def add_allowed_command(self, command: str) -> dict[str, Any]:
        """Append a command to device-permissions.og allowed_commands.

        Mutates the on-disk device-permissions.og file.

        Args:
            command: The command name to add.

        Returns:
            Dict with ok=True and the command.
        """
        cmd = command.strip()
        if not cmd:
            raise GatewayProtocolError("command cannot be empty")

        permissions_file = get_permissions_file()
        if not permissions_file.exists():
            raise GatewayProtocolError("device-permissions.og not found. Run `hachi setup` first.")

        content = permissions_file.read_text(encoding="utf-8")
        lines = content.splitlines()
        modified = False
        for i, line in enumerate(lines):
            if line.strip().startswith("allowed_commands="):
                current_value = line.split("=", 1)[1].strip()
                existing = [t.strip() for t in current_value.split(",") if t.strip()]
                if cmd not in existing:
                    existing.append(cmd)
                    lines[i] = f"allowed_commands={', '.join(existing)}"
                    modified = True
                break

        if modified:
            permissions_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {"ok": True, "command": cmd, "modified": modified}

    def remove_allowed_folder(self, folder_path: str) -> dict[str, Any]:
        """Remove a folder path from device-permissions.og allowed_paths."""
        from pathlib import Path as _Path

        path = folder_path.strip()
        if not path:
            raise GatewayProtocolError("path cannot be empty")

        permissions_file = get_permissions_file()
        if not permissions_file.exists():
            raise GatewayProtocolError("device-permissions.og not found. Run `hachi setup` first.")

        resolved = str(_Path(path).expanduser().resolve())
        content = permissions_file.read_text(encoding="utf-8")
        lines = content.splitlines()
        modified = False
        for i, line in enumerate(lines):
            if line.strip().startswith("allowed_paths="):
                current_value = line.split("=", 1)[1].strip()
                existing = [t.strip() for t in current_value.split(",") if t.strip()]
                # Accept both the raw path and the resolved path for removal.
                filtered = [p for p in existing if p != path and p != resolved]
                if len(filtered) != len(existing):
                    lines[i] = f"allowed_paths={', '.join(filtered)}"
                    modified = True
                break

        if modified:
            permissions_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {"ok": True, "path": path, "modified": modified}

    def remove_allowed_command(self, command: str) -> dict[str, Any]:
        """Remove a command from device-permissions.og allowed_commands."""
        cmd = command.strip()
        if not cmd:
            raise GatewayProtocolError("command cannot be empty")

        permissions_file = get_permissions_file()
        if not permissions_file.exists():
            raise GatewayProtocolError("device-permissions.og not found. Run `hachi setup` first.")

        content = permissions_file.read_text(encoding="utf-8")
        lines = content.splitlines()
        modified = False
        for i, line in enumerate(lines):
            if line.strip().startswith("allowed_commands="):
                current_value = line.split("=", 1)[1].strip()
                existing = [t.strip() for t in current_value.split(",") if t.strip()]
                filtered = [c for c in existing if c != cmd]
                if len(filtered) != len(existing):
                    lines[i] = f"allowed_commands={', '.join(filtered)}"
                    modified = True
                break

        if modified:
            permissions_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {"ok": True, "command": cmd, "modified": modified}

    def add_always_allow(self, session_id: str, request: str, action: str) -> dict[str, Any]:
        """Persist a standing always-allow rule to the global config.

        Writes the rule to a TOML config section so it survives gateway restart.
        The rule is a (request, action) pair; on boot the PermissionGate checks
        this list before prompting.

        Args:
            session_id: The session making the request ("current" = any active session).
            request:    The resource/tool being requested (e.g. a filesystem path).
            action:     The operation (e.g. "read", "write", "execute").

        Returns:
            Dict with ok=True and the persisted rule.
        """
        import tomlkit as _tomlkit

        from hachi.core.config import get_hachi_paths as _get_paths

        req = request.strip()
        act = action.strip()
        if not req or not act:
            raise GatewayProtocolError("request and action cannot be empty")

        paths = _get_paths()
        config_toml = paths.global_config_toml

        if config_toml.exists():
            doc = _tomlkit.parse(config_toml.read_text(encoding="utf-8"))
        else:
            doc = _tomlkit.document()

        # Store rules under [always_allow] as a list of {request, action} tables.
        if "always_allow" not in doc:
            doc["always_allow"] = _tomlkit.array()

        rules = list(doc.get("always_allow") or [])
        # Idempotent: don't add duplicates.
        for rule in rules:
            if isinstance(rule, dict) and rule.get("request") == req and rule.get("action") == act:
                return {"ok": True, "request": req, "action": act, "already_existed": True}

        new_rule: dict[str, Any] = {"request": req, "action": act}
        rules.append(new_rule)
        doc["always_allow"] = rules

        tmp = config_toml.with_name(f"{config_toml.name}.tmp")
        tmp.write_text(_tomlkit.dumps(doc), encoding="utf-8")
        import os as _os

        _os.replace(tmp, config_toml)

        return {"ok": True, "request": req, "action": act, "already_existed": False}
