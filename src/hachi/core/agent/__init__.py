"""The execution loop and what one turn needs.

Code outside this package imports only the names below. The modules inside are
private: ``_loop`` runs the model and tool loop and holds the tool registry,
``_turn_context`` is the frozen per-turn state, ``_prompt_composer`` builds the
system prompt, ``_tool_results`` shapes tool output for the model, ``_sub_agent``
runs delegated tasks, ``_lease_manager`` keeps parallel delegations off each
other's write targets, ``_workflow_composer`` turns a request into a skill and
schedule for the user to approve, and ``_idempotency`` stops a retried request
from acting twice.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.agent._idempotency import IdempotencyGuard, make_idempotency_key
    from hachi.core.agent._lease_manager import LeaseManager
    from hachi.core.agent._loop import ExecutionLoop, SuspendWorkflow, ToolRegistry
    from hachi.core.agent._prompt_composer import build_stable_base
    from hachi.core.agent._sub_agent import (
        DEFAULT_SUB_AGENT_MODEL,
        RoleResolver,
        SubAgentMemory,
        SubAgentReport,
        SubAgentRuntime,
        SubAgentStatus,
    )
    from hachi.core.agent._tool_results import ToolResultBlocks
    from hachi.core.agent._turn_context import TurnContext

_EXPORTS = {
    "IdempotencyGuard": "_idempotency",
    "make_idempotency_key": "_idempotency",
    "LeaseManager": "_lease_manager",
    "ExecutionLoop": "_loop",
    "SuspendWorkflow": "_loop",
    "ToolRegistry": "_loop",
    "build_stable_base": "_prompt_composer",
    "DEFAULT_SUB_AGENT_MODEL": "_sub_agent",
    "RoleResolver": "_sub_agent",
    "SubAgentMemory": "_sub_agent",
    "SubAgentReport": "_sub_agent",
    "SubAgentRuntime": "_sub_agent",
    "SubAgentStatus": "_sub_agent",
    "ToolResultBlocks": "_tool_results",
    "TurnContext": "_turn_context",
}

__all__ = [
    "DEFAULT_SUB_AGENT_MODEL",
    "ExecutionLoop",
    "IdempotencyGuard",
    "LeaseManager",
    "RoleResolver",
    "SubAgentMemory",
    "SubAgentReport",
    "SubAgentRuntime",
    "SubAgentStatus",
    "SuspendWorkflow",
    "ToolRegistry",
    "ToolResultBlocks",
    "TurnContext",
    "build_stable_base",
    "make_idempotency_key",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
