"""Declarative tool registration for the boot sequence.

TOOL_SPECS is a topologically-ordered table of registrations. ToolRegistrar
enforces ordering constraints (after, last) at install time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hachi.tools.browser_tools import register_browser_tools
from hachi.tools.config_tools import register_config_tools
from hachi.tools.delegation_tools import register_delegation_tools
from hachi.tools.file_tools import register_file_tools
from hachi.tools.google_tools import register_google_tools
from hachi.tools.memory_tools import register_memory_tools, register_session_tools
from hachi.tools.messaging_tools import register_messaging_tools
from hachi.tools.notification_tools import register_notification_tools
from hachi.tools.og_tools import USE_TOOLS_SCHEMA, _make_use_tools, register_og_tools
from hachi.tools.os_tools import register_os_tools
from hachi.tools.presentation_tools import register_presentation_tools
from hachi.tools.sandbox_tools import register_sandbox_tools
from hachi.tools.schedule_tools import register_schedule_tools
from hachi.tools.search_tools import register_search_if_available
from hachi.tools.vision_tools import register_vision_tools
from hachi.tools.voice_tools import register_voice_tools
from hachi.tools.workflow_tools import register_workflow_tools

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


@dataclass
class BootDeps:
    """Injectable dependency bundle for tool registration.

    Constructed from real objects in boot_agent(); tests pass fakes.
    """

    gate: Any
    skill_engine: Any
    checkpoint_manager: Any
    job_queue: Any
    session_store: Any
    integrations: Any
    mcp_manager: Any
    scheduler: Any
    relay_event: Callable[..., Any]
    sub_agent_llm: Any
    cost_tracker: Any
    provider_kind: str
    secret_store: Any
    tool_registry: Any  # ToolRegistry, passed so specs can access it
    # Write-target lease manager for delegated sub-agents (None when delegation is disabled).
    lease_manager: Any = None
    # ModelRouter for capability-based routing (None when routing is unconfigured).
    router: Any = None
    # ProviderRegistry for speech/search provider resolution (None when unavailable).
    provider_registry: Any = None
    # Session LLM client (raw, pre-routing); used to check supports_vision for vision tools.
    session_llm: Any = None
    # The session's memory provider; the memory tools work through it (BB-138), and
    # the delegation tools log through it.
    memory_provider: Any = None
    # The session's action approver; the Google tools gate destructive actions on it.
    action_approver: Any = None
    # Turns the ::api blocks in .og files into REST tools.
    rest_adapter: Any = None
    # The parent session's budget caps, which delegated sub-agents inherit (0 = none).
    max_session_cost_usd: float = 0.0
    max_session_tokens: int = 0
    max_turn_cost_usd: float = 0.0
    max_turn_tokens: int = 0


def register_memory_tool_set(deps: BootDeps) -> None:
    """Register the memory tools, over the memory files when the backend keeps them there.

    Args:
        deps: The boot dependencies.
    """
    register_memory_tools(deps.tool_registry, deps.memory_provider)


@dataclass
class ToolSpec:
    """One entry in the TOOL_SPECS table."""

    name: str
    register_fn: Callable[[BootDeps], Any]
    # Specs that must complete before this one runs (topological ordering).
    after: set[str] = field(default_factory=set)
    # If True, this spec runs after ALL others (except other last=True specs).
    last: bool = False


class ToolRegistrar:
    """Installs ToolSpecs in dependency order.

    Uses topological sort on the ``after`` constraints. ``last=True`` specs run
    after all non-last specs; ordering among ``last=True`` specs is by insertion order.
    Raises ValueError if a cycle is detected or an unknown ``after`` dep is named.
    """

    def install(self, specs: list[ToolSpec], deps: BootDeps) -> dict[str, Any]:
        """Run all specs in order, returning a map of name → return value.

        Args:
            specs: The TOOL_SPECS list.
            deps: The BootDeps bundle.

        Returns:
            dict mapping each spec name to the return value of its register_fn.
        """
        regular = [s for s in specs if not s.last]
        last_specs = [s for s in specs if s.last]

        ordered_regular = self._toposort(regular)
        results: dict[str, Any] = {}

        for spec in ordered_regular:
            logger.debug("Registering tool group: %s", spec.name)
            results[spec.name] = spec.register_fn(deps)

        for spec in last_specs:
            logger.debug("Registering tool group (last): %s", spec.name)
            results[spec.name] = spec.register_fn(deps)

        return results

    def _toposort(self, specs: list[ToolSpec]) -> list[ToolSpec]:
        """Sort specs with Kahn's algorithm; raise ValueError on cycles or unknown deps."""
        name_set = {s.name for s in specs}
        for spec in specs:
            unknown = spec.after - name_set
            if unknown:
                raise ValueError(
                    f"Tool spec '{spec.name}' declares after={unknown!r}, "
                    f"but those names are not in the spec list."
                )

        in_degree: dict[str, int] = {s.name: 0 for s in specs}
        dependents: dict[str, list[str]] = {s.name: [] for s in specs}
        for spec in specs:
            for dep in spec.after:
                dependents[dep].append(spec.name)
                in_degree[spec.name] += 1

        queue = [s for s in specs if in_degree[s.name] == 0]
        result: list[ToolSpec] = []
        spec_by_name = {s.name: s for s in specs}

        while queue:
            current = queue.pop(0)
            result.append(current)
            for dependent_name in dependents[current.name]:
                in_degree[dependent_name] -= 1
                if in_degree[dependent_name] == 0:
                    queue.append(spec_by_name[dependent_name])

        if len(result) != len(specs):
            remaining = {s.name for s in specs} - {s.name for s in result}
            raise ValueError(f"Cycle detected in tool registration order: {remaining}")

        return result


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="os",
        register_fn=lambda d: register_os_tools(
            d.tool_registry, d.gate, checkpoints=d.checkpoint_manager
        ),
    ),
    ToolSpec(
        name="og",
        register_fn=lambda d: register_og_tools(d.tool_registry, d.skill_engine),
    ),
    ToolSpec(
        # Lazy tool-loading meta-tool (core): lets the model unlock optional groups.
        name="use_tools",
        register_fn=lambda d: d.tool_registry.register(
            USE_TOOLS_SCHEMA, _make_use_tools(d.tool_registry), group="core"
        ),
    ),
    ToolSpec(name="workflow", register_fn=lambda d: register_workflow_tools(d.tool_registry)),
    ToolSpec(
        name="sandbox",
        register_fn=lambda d: register_sandbox_tools(d.tool_registry, d.gate),
    ),
    ToolSpec(
        # Headless browser automation (optional: needs `hachi-og[browser]` + a browser
        # binary). The controller is lazy: no browser launches until the agent first calls
        # browse_web. Return value is captured from registration_results["browser"].
        name="browser",
        register_fn=lambda d: register_browser_tools(d.tool_registry, d.gate),
    ),
    ToolSpec(
        # Outbound messaging (Slack/Discord/WhatsApp). Credentials resolve lazily at call
        # time, so these register cleanly even with no token set (return a "not configured"
        # hint until then).
        name="messaging",
        register_fn=lambda d: register_messaging_tools(d.tool_registry),
    ),
    ToolSpec(
        # Desktop push notifications + SMTP email digests. Zero config for desktop;
        # email requires HACHI_SMTP_* env vars (degrades gracefully if unset).
        name="notifications",
        register_fn=lambda d: register_notification_tools(d.tool_registry),
    ),
    ToolSpec(
        # Vision input: view local images.  Capability-routed:
        # session model with VISION → inline; else router.select(VISION) → routed;
        # else graceful text fallback.
        name="vision",
        register_fn=lambda d: register_vision_tools(
            d.tool_registry,
            d.gate,
            provider_kind=d.provider_kind,
            session_client=d.session_llm,
            router=d.router,
        ),
    ),
    ToolSpec(
        # Voice input: transcribe/synthesize audio.  Provider resolved via
        # ProviderRegistry.get_speech(); falls back to SpeechToText.from_env()
        # when registry is unavailable.
        name="voice",
        register_fn=lambda d: register_voice_tools(
            d.tool_registry, d.gate, provider_registry=d.provider_registry
        ),
    ),
    ToolSpec(
        # Web search + URL extraction.
        # Registered only when a SearchProvider is available in the ProviderRegistry.
        # Degrades gracefully to a no-op when no provider / key is configured.
        name="search",
        register_fn=register_search_if_available,
    ),
    ToolSpec(
        # File / attachment platform.
        # attach_file, list_attachments, read_attachment.
        # Permission-gated like os_tools; extraction runs as durable job handler.
        name="files",
        register_fn=lambda d: register_file_tools(d.tool_registry, d.gate),
    ),
    ToolSpec(
        # Google Workspace (Gmail, Calendar, Drive, Docs, Sheets, Contacts, Meet, Tasks).
        # Only mounted when GOOGLE_CLIENT_ID is set; degrades to a friendly stub otherwise.
        # The session-scoped action_approver gates destructive leaf tools (send_email,
        # trash_file, etc.) through the appropriate human-approval path.
        name="google",
        register_fn=lambda d: register_google_tools(d.tool_registry, approver=d.action_approver),
    ),
    ToolSpec(
        # Presentation generation: build .pptx from natural language.
        name="presentation",
        register_fn=lambda d: register_presentation_tools(d.tool_registry, d.gate),
    ),
    ToolSpec(
        name="schedule",
        register_fn=lambda d: register_schedule_tools(d.tool_registry, d.scheduler),
    ),
    ToolSpec(
        # Register Universal REST APIs parsed from .og files.
        name="rest_apis",
        register_fn=lambda d: [
            d.rest_adapter.register_node_apis(node) for node in d.skill_engine.get_all_nodes()
        ],
    ),
    ToolSpec(
        name="memory",
        register_fn=register_memory_tool_set,
    ),
    ToolSpec(
        name="session",
        register_fn=lambda d: register_session_tools(d.tool_registry, d.session_store),
    ),
    ToolSpec(
        name="integration_tools",
        register_fn=lambda d: d.integrations.register_tools(d.tool_registry),
    ),
    ToolSpec(
        name="mcp_tools",
        register_fn=lambda d: d.mcp_manager.register_tools(d.tool_registry),
    ),
    ToolSpec(
        # Agent-accessible configuration + MCP management tools.
        # Registered AFTER MCP manager so list_mcp_servers sees all nodes.
        name="config",
        after={"mcp_tools"},
        register_fn=lambda d: register_config_tools(d.tool_registry, gate=d.gate),
    ),
    ToolSpec(
        # MUST be LAST: needs full parent registry.
        # Pass skill_engine so sub-agent OG tools are rebound to a role-scoped
        # engine view, preventing sub-agents from reading scope=orchestrator nodes.
        name="delegation",
        last=True,
        register_fn=lambda d: register_delegation_tools(
            d.tool_registry,
            d.gate,
            d.relay_event,
            d.memory_provider,
            job_queue=d.job_queue,
            sub_agent_llm=d.sub_agent_llm,
            cost_tracker=d.cost_tracker,
            skill_engine=d.skill_engine,
            lease_manager=d.lease_manager,
            # Sub-agents inherit the parent session's configured budget caps
            # by default so a delegated task can never silently outspend them.
            max_cost_usd=d.max_session_cost_usd,
            max_tokens=d.max_session_tokens,
            max_cost_per_turn=d.max_turn_cost_usd,
            max_tokens_per_turn=d.max_turn_tokens,
        ),
    ),
)
