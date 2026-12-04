"""Memory tools for the keyword-only backend, which has no ChromaDB vault (BB-138).

Without the ``memory`` extra, Hachi saves facts to the ``.og`` memory files and
searches them with the keyword index (ADR-0009). ``register_memory_tools`` builds the
memory tools for the vault; :func:`use_keyword_memory` points the save and search tools
at the memory provider instead.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.loop import ToolRegistry
    from hachi.core.memory_provider import MemoryProvider


def save_facts(provider: MemoryProvider, facts: list[dict[str, Any]]) -> str:
    """Save facts to the memory files, as the ``core_save_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        facts: The tool's input: facts with ``content`` and an optional ``category``.

    Returns:
        A message for the model that says how many facts were saved.
    """
    saved = 0
    for fact in facts:
        content = fact.get("content")
        if content:
            provider.upsert(str(content), str(fact.get("category", "workspace_state")))
            saved += 1
    if not saved:
        return "No facts provided."
    return f"Saved {saved} fact(s) to the memory files."


def save_fact(provider: MemoryProvider | None, text: str, *, category: str) -> dict[str, str]:
    """Save one fact to the memory files, for the memory API (BB-140).

    Args:
        provider: The keyword-only memory provider, or None when the session has none.
        text: The fact to save.
        category: Stored with the fact as a keyword, such as ``user_profile``.

    Returns:
        ``{"id": ...}`` for a saved fact, or an empty id and an ``error`` that says
        why it wasn't saved.
    """
    if provider is None:
        return {"id": "", "error": "long-term memory isn't available"}
    try:
        return {"id": provider.upsert(text, category)}
    except (HachiError, OSError) as exc:
        return {"id": "", "error": f"memory write failed: {exc}"}


def search_facts(provider: MemoryProvider, query: str, top_k: int = 5) -> str:
    """Search the memory files, as the ``core_search_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        query: The text to search for.
        top_k: The most results to return.

    Returns:
        The matching facts, one per line, or a message that nothing matched.
    """
    results = provider.search(query, top_k)
    if not results:
        return f"No relevant memories found for query: '{query}'"
    lines = ["Found the following relevant memories:"]
    lines += [f"- [{r['category']}] (ID: {r['id']}) {r['content']}" for r in results]
    return "\n".join(lines)


def use_keyword_memory(registry: ToolRegistry, provider: MemoryProvider | None) -> None:
    """Point the registered save and search memory tools at the keyword-only backend.

    Args:
        registry: The registry that already holds the memory tools.
        provider: The keyword-only memory provider, or None to leave the tools as
            they are.
    """
    if provider is None:
        return
    registry.update_handler("core_save_memory", partial(save_facts, provider))
    registry.update_handler("core_search_memory", partial(search_facts, provider))
