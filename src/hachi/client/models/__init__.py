"""Hachi Cockpit display models.

Frozen dataclasses mirroring ``frontend/src/lib/data/types.ts``.
Every class exposes a ``from_api(d: dict[str, Any]) -> Self`` classmethod that
adapts raw gateway JSON to the model, replicating the TypeScript
domain-adapter logic (defaults / fallbacks / normalization included).
"""

from __future__ import annotations

from hachi.client.models._approvals import Approval, AuditEntry
from hachi.client.models._config import ConfigSnapshot, ModelInfo, SetupState
from hachi.client.models._connections import Capability, McpServer, McpTool
from hachi.client.models._dashboard import DashboardSnapshot, TrustBarSnapshot
from hachi.client.models._jobs import Routine, TaskRow
from hachi.client.models._memory import (
    BlockedItem,
    Fact,
    MemGroup,
    MemorySnapshot,
    ProposedChange,
    RecallHit,
)
from hachi.client.models._runtime import ActivityEvent, AgentRow, HealthStatus, ToolCallRow
from hachi.client.models._sessions import SessionInfo
from hachi.client.models._skills import AuthTarget, DiffLine, OgNode, Skill, source_to_diff_lines
from hachi.client.models._spend import SpendModel, SpendSnapshot, SpendTidy, SpendTurn

__all__ = [
    "ActivityEvent",
    "AgentRow",
    "Approval",
    "AuditEntry",
    "AuthTarget",
    "BlockedItem",
    "Capability",
    "ConfigSnapshot",
    "DashboardSnapshot",
    "DiffLine",
    "Fact",
    "HealthStatus",
    "McpServer",
    "McpTool",
    "MemGroup",
    "MemorySnapshot",
    "ModelInfo",
    "OgNode",
    "ProposedChange",
    "RecallHit",
    "Routine",
    "SessionInfo",
    "SetupState",
    "Skill",
    "SpendModel",
    "SpendSnapshot",
    "SpendTidy",
    "SpendTurn",
    "TaskRow",
    "ToolCallRow",
    "TrustBarSnapshot",
    "source_to_diff_lines",
]
