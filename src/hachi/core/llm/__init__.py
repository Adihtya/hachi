"""Model clients, model routing, and cost.

Code outside this package imports only the names below. The modules inside are
private: ``_client`` defines the model client interface and its clients,
``_unofficial_providers`` adds clients for web-session providers, ``_routing``
picks a model for each turn by capability and budget, ``_cost`` tracks spend, and
``_cache_observability`` breaks one call's usage into cache and cost figures.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.llm._client import (
        _OPENAI_COMPAT_PRESETS,
        AnthropicClient,
        BaseLLMClient,
        LLMResponse,
        Message,
        OpenAICompatibleClient,
        TokenUsage,
        ToolCall,
        UnconfiguredLLMClient,
        create_llm_client,
        resolve_available_models,
    )
    from hachi.core.llm._cost import (
        CostTracker,
        clamp_nonnegative_cost_delta,
        record_background_usage,
        record_voice_usage,
        today_utc_str,
    )
    from hachi.core.llm._routing.capability import Capability
    from hachi.core.llm._routing.classifier import classify_turn_capability
    from hachi.core.llm._routing.descriptor import BUNDLED_MODEL_DEFAULTS, ModelDescriptor
    from hachi.core.llm._routing.policy import RoutingPolicy
    from hachi.core.llm._routing.registry import ModelRegistry
    from hachi.core.llm._routing.router import ModelRouter, NoRouteError, RouteConstraints
    from hachi.core.llm._routing.snapshot import RoutingSnapshot
    from hachi.core.llm._routing.validate import validate_routing

_EXPORTS = {
    "AnthropicClient": "_client",
    "BaseLLMClient": "_client",
    "LLMResponse": "_client",
    "Message": "_client",
    "OpenAICompatibleClient": "_client",
    "TokenUsage": "_client",
    "ToolCall": "_client",
    "UnconfiguredLLMClient": "_client",
    "_OPENAI_COMPAT_PRESETS": "_client",
    "create_llm_client": "_client",
    "resolve_available_models": "_client",
    "CostTracker": "_cost",
    "clamp_nonnegative_cost_delta": "_cost",
    "record_background_usage": "_cost",
    "record_voice_usage": "_cost",
    "today_utc_str": "_cost",
    "Capability": "_routing.capability",
    "classify_turn_capability": "_routing.classifier",
    "BUNDLED_MODEL_DEFAULTS": "_routing.descriptor",
    "ModelDescriptor": "_routing.descriptor",
    "RoutingPolicy": "_routing.policy",
    "ModelRegistry": "_routing.registry",
    "ModelRouter": "_routing.router",
    "NoRouteError": "_routing.router",
    "RouteConstraints": "_routing.router",
    "RoutingSnapshot": "_routing.snapshot",
    "validate_routing": "_routing.validate",
}

__all__ = [
    "BUNDLED_MODEL_DEFAULTS",
    "_OPENAI_COMPAT_PRESETS",
    "AnthropicClient",
    "BaseLLMClient",
    "Capability",
    "CostTracker",
    "LLMResponse",
    "Message",
    "ModelDescriptor",
    "ModelRegistry",
    "ModelRouter",
    "NoRouteError",
    "OpenAICompatibleClient",
    "RouteConstraints",
    "RoutingPolicy",
    "RoutingSnapshot",
    "TokenUsage",
    "ToolCall",
    "UnconfiguredLLMClient",
    "clamp_nonnegative_cost_delta",
    "classify_turn_capability",
    "create_llm_client",
    "record_background_usage",
    "record_voice_usage",
    "resolve_available_models",
    "today_utc_str",
    "validate_routing",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
