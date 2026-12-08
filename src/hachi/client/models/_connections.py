"""Cockpit models for integrations, capabilities, and MCP servers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from hachi.core.display import EMPTY_VALUE

_CAP_DESCRIPTIONS: dict[str, str] = {
    "google": "Read Gmail, Calendar, Drive",
    "gmail": "Read and send email",
    "google_calendar": "Read and create calendar events",
    "google_drive": "Read and write Drive files",
    "slack": "Send messages, read channels",
    "notion": "Read and write Notion pages",
    "github": "Read repos, open issues and PRs",
    "linear": "Create and update issues",
    "telegram": "Send Telegram messages",
    "discord": "Send Discord messages",
    "whatsapp": "Send WhatsApp messages",
}


_CAP_ICONS: dict[str, str] = {
    "google": "google",
    "gmail": "mail",
    "google_calendar": "calendar",
    "google_drive": "folder",
    "slack": "slack",
    "notion": "notion",
    "github": "github",
    "linear": "linear",
    "telegram": "telegram",
    "discord": "discord",
    "whatsapp": "whatsapp",
}


_RISKY_IDS = {"github", "google_drive", "google"}


def _pretty_name(cap_id: str) -> str:
    return cap_id.replace("_", " ").title()


@dataclass(frozen=True, slots=True)
class Capability:
    """Native integration / capability (GET /capabilities)."""

    id: str
    icon: str
    name: str
    can: str
    status: Literal["connected", "degraded", "none"]
    risky: bool
    enabled: bool
    configured: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Capability:
        cap_id = d.get("id") or "unknown"
        enabled = bool(d.get("enabled", False))
        configured = bool(d.get("configured", False))
        if configured and enabled:
            status: Literal["connected", "degraded", "none"] = "connected"
        elif configured and not enabled:
            status = "degraded"
        else:
            status = "none"
        return cls(
            id=cap_id,
            icon=_CAP_ICONS.get(cap_id.lower(), "plug"),
            name=_pretty_name(cap_id),
            can=_CAP_DESCRIPTIONS.get(cap_id.lower(), "Access external service"),
            status=status,
            risky=cap_id.lower() in _RISKY_IDS,
            enabled=enabled,
            configured=configured,
        )


@dataclass(frozen=True, slots=True)
class McpServer:
    """MCP server entry (GET /runtime/mcp/inventory → servers)."""

    name: str
    status: Literal["connected", "starting", "blocked"]
    tools: int
    transport: str
    uptime: str
    err: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> McpServer:
        raw_status = (d.get("status") or "").lower()
        status_map: dict[str, Literal["connected", "starting", "blocked"]] = {
            "connected": "connected",
            "ready": "connected",
            "running": "connected",
            "starting": "starting",
            "blocked": "blocked",
            "failed": "blocked",
            "error": "blocked",
        }
        return cls(
            name=d.get("name") or "unknown",
            status=status_map.get(raw_status, "starting"),
            tools=d.get("tool_count") or 0,
            transport=EMPTY_VALUE,
            uptime=EMPTY_VALUE,
            err="",
        )


@dataclass(frozen=True, slots=True)
class McpTool:
    """Individual MCP tool."""

    name: str
    server: str

    @classmethod
    def from_api(cls, name: str, server: str) -> McpTool:
        return cls(name=name, server=server)
