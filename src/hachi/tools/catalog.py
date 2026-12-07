"""The table of tool registrations that ``boot_agent`` installs, in order.

Adding a tool means adding one ``ToolSpec`` here. ``BootDeps``, ``ToolSpec``, and
``ToolRegistrar`` live in ``hachi.tools.registration``, which the SDK re-exports;
keeping the table apart means importing the SDK doesn't load every tool module.
"""

from __future__ import annotations

from hachi.tools.browser_tools import register_browser_tools
from hachi.tools.config_tools import register_config_tools
from hachi.tools.delegation_tools import register_delegation_tools
from hachi.tools.file_tools import register_file_tools
from hachi.tools.google_tools import register_google_tools
from hachi.tools.memory_tools import register_session_tools
from hachi.tools.messaging_tools import register_messaging_tools
from hachi.tools.notification_tools import register_notification_tools
from hachi.tools.og_tools import USE_TOOLS_SCHEMA, _make_use_tools, register_og_tools
from hachi.tools.os_tools import register_os_tools
from hachi.tools.presentation_tools import register_presentation_tools
from hachi.tools.registration import ToolSpec, register_memory_tool_set
from hachi.tools.sandbox_tools import register_sandbox_tools
from hachi.tools.schedule_tools import register_schedule_tools
from hachi.tools.search_tools import register_search_if_available
from hachi.tools.vision_tools import register_vision_tools
from hachi.tools.voice_tools import register_voice_tools
from hachi.tools.workflow_tools import register_workflow_tools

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
