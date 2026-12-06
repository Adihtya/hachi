"""The in-process gateway runtime: gateway API calls served by an AgentSession in this process.

``_InProcessGatewayRuntime`` combines one mixin per area of the gateway API with the
core in ``_base``.
"""

from __future__ import annotations

from hachi.cli.gateway_runtime._authoring import _AuthoringMixin
from hachi.cli.gateway_runtime._base import (
    _RuntimeBase,
    active_runtime,
    resident_worker,
    set_active_runtime,
)
from hachi.cli.gateway_runtime._config import _ConfigMixin
from hachi.cli.gateway_runtime._mcp import _MCPMixin
from hachi.cli.gateway_runtime._permissions import _PermissionsMixin
from hachi.cli.gateway_runtime._providers import _ProvidersMixin
from hachi.cli.gateway_runtime._skills import _SkillsMixin


class _InProcessGatewayRuntime(
    _ConfigMixin,
    _SkillsMixin,
    _AuthoringMixin,
    _ProvidersMixin,
    _PermissionsMixin,
    _MCPMixin,
    _RuntimeBase,
):
    """Bridge gateway API calls to the in-process AgentSession runtime."""


__all__ = [
    "_InProcessGatewayRuntime",
    "active_runtime",
    "resident_worker",
    "set_active_runtime",
]
