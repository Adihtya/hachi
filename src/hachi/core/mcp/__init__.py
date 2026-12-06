"""The MCP client: connecting to MCP servers and calling their tools.

Code outside this package imports only the names below. ``_client`` holds the
server configuration, the stdio and HTTP transports, and the manager that starts
servers and registers their tools.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.mcp._client import MCPManager, MCPServerConfig

_EXPORTS = {
    "MCPManager": "_client",
    "MCPServerConfig": "_client",
}

__all__ = [
    "MCPManager",
    "MCPServerConfig",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
