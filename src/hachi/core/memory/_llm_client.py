"""The model client that background memory work shares, such as fact extraction."""

from __future__ import annotations

import threading
from typing import Any

from hachi.core.config_loader import read_env

_lock = threading.Lock()
_client: Any = None  # AnthropicClient | None


def get_llm_client() -> Any:
    """Return the shared AnthropicClient for background memory work, creating it once.

    One stateless client serves every caller, so a turn doesn't build one per
    background job.

    Returns:
        The client, or None when ``ANTHROPIC_API_KEY`` is not set.
    """
    global _client
    if _client is not None:
        return _client
    if not read_env("ANTHROPIC_API_KEY"):
        return None
    with _lock:
        # Checked again under the lock, so two threads don't both build one.
        if _client is None:
            from hachi.core.llm import AnthropicClient

            _client = AnthropicClient(timeout=30.0)
    return _client
