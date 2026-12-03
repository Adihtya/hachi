# ADR-0001: Capability-based model routing

- Status: Proposed (phase 2 design)
- Date: 2026-06-21
- Deciders: Principal Architect (pending approval at the phase 2 design and the design review)

## Context

Hachi binds one statically-chosen model to a session and threads it everywhere (`gateway/orchestrator.py` `boot_agent`).
Model ids are hardcoded in business logic in 6+ sites (`sub_agent.py` `DEFAULT_SUB_AGENT_MODEL`, `llm.py` `AnthropicClient.__init__` and `create_llm_client`, `settings.py` `ProviderSettings.model`, …).
There is no capability metadata, no failover, no cost/context awareness, and the one multi-model path forces Anthropic (`sub_agent.py` `SubAgentRuntime._create_client`).
Capability-based routing itself, vision auto-routing, and multi-provider support cannot be built on this.

## Decision

Introduce a `ModelRegistry` (models → capabilities/cost/context), a config-driven `RoutingPolicy` (capability → ordered candidate models), and a `ModelRouter` that returns a resilient, failover-wrapped `BaseLLMClient` for a requested `Capability`.
Business logic asks for a capability, never a model name.
Model ids live only in a bundled data table and user config.
The existing single-model path is preserved as the default route (synthesized policy) so the upgrade is backward-compatible and invisible until configured.

## Alternatives considered

1. Keep static selection, special-case vision.
   Rejected: it does not generalize, vision auto-routing and multi-provider support stay blocked, and it perpetuates hardcoded names.
2. External routing library / gateway (LiteLLM-style proxy).
   Rejected for now: it adds an external dependency and a network hop, conflicts with the in-process single-node posture, and we already own `BaseLLMClient`.
   The `ModelRouter` interface does not preclude delegating to such a proxy later behind one provider adapter.
3. Bake quality/latency scores into descriptors now.
   Rejected: we have no telemetry, so hardcoded scores would be fiction.
   Deferred until the observability spine yields real latency/error data; the router's ordering step is the seam for it.
4. One unified capability resolver for models and services (STT/TTS/search).
   Rejected: `generate()` and `transcribe()`/`search()` have irreconcilable shapes.
   We unify the vocabulary (`Capability`), health, resilience, and config, but keep two typed resolvers (`ModelRouter` + `ProviderRegistry.get`).
   Callers still request by capability.

## Consequences

Positive: provider-agnostic by capability; vision never fails for lack of vision; cheap models for title/compaction reduce cost; failover + bounded timeout replace the 600s hang; model ids leave business logic; `/models` and pricing read from one place; vision auto-routing and multi-provider support are unblocked.

Negative / cost: a new core subsystem (registry/policy/router) and boot wiring; cost numbers must be migrated verbatim and pinned by test; a new `NoRouteError` failure mode (only under explicit constraints); slightly more moving parts at boot.
These are mitigated by the back-compat default route (zero-config behavior identical to today) and incremental, flag-gated rollout.

Reversibility: medium.
The router is additive and the loop accepts a plain client, so the feature can be disabled by not configuring `[routing]`.
Removing the registry entirely after adoption would be costly, hence this ADR.
