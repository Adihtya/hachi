"""Model routing and capability registry for Hachi.

Exports the primary public surface: Capability, ModelDescriptor, ModelRegistry,
RoutingPolicy, ModelRouter, RouteConstraints, ResolvedModel, NoRouteError,
and the budget-aware constraint helper (Slice 2.5).
"""

from hachi.core.llm._routing.budget import budget_constraints
from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import BUNDLED_MODEL_DEFAULTS, ModelDescriptor, Pricing
from hachi.core.llm._routing.policy import RoutingPolicy
from hachi.core.llm._routing.registry import ModelRegistry
from hachi.core.llm._routing.router import (
    ModelRouter,
    NoRouteError,
    ResolvedModel,
    RouteConstraints,
)

__all__ = [
    "Capability",
    "ModelDescriptor",
    "Pricing",
    "BUNDLED_MODEL_DEFAULTS",
    "ModelRegistry",
    "RoutingPolicy",
    "ModelRouter",
    "RouteConstraints",
    "ResolvedModel",
    "NoRouteError",
    "budget_constraints",
]
