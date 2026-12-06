"""Session persistence and titles.

Code outside this package imports only the names below. The modules inside are
private: ``_store`` keeps each session's messages, tool calls, costs, and metadata
in SQLite, and ``_titler`` names a session from its first exchange.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.sessions._store import SessionStore
    from hachi.core.sessions._titler import fallback_title, generate_title

_EXPORTS = {
    "SessionStore": "_store",
    "fallback_title": "_titler",
    "generate_title": "_titler",
}

__all__ = [
    "SessionStore",
    "fallback_title",
    "generate_title",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
