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
from hachi.core.memory import LIMIT_REACHED, PROFILE_CATEGORIES, PROFILE_LIMIT, Profile

if TYPE_CHECKING:
    from hachi.core.loop import ToolRegistry
    from hachi.core.memory import MemoryProvider


_PROFILE_GROUPS: dict[str, Profile] = {"user_profile": "user", "agent_profile": "agent"}
_PROFILE_CATEGORIES: dict[Profile, str] = {"user": "preference", "agent": "directive"}


def save_facts(provider: MemoryProvider, facts: list[dict[str, Any]]) -> str:
    """Save facts to the memory files, as the ``core_save_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        facts: The tool's input: facts with ``content`` and an optional ``category``.

    Returns:
        A message for the model that says how many facts were saved, and why it
        stopped when the memory guard rejects a fact.
    """
    saved = 0
    for fact in facts:
        content = fact.get("content")
        if not content:
            continue
        result = provider.upsert(str(content), str(fact.get("category", "workspace_state")))
        if result.startswith("BLOCKED:"):
            return (
                f"Saved {saved} fact(s). Stopped because content was rejected by the "
                f"security scanner: {result}"
            )
        saved += 1
    if not saved:
        return "No facts provided."
    return f"Saved {saved} fact(s) to the memory files."


def save_fact(provider: MemoryProvider | None, text: str, *, category: str) -> dict[str, str]:
    """Save one fact to the memory files, for the memory API (BB-140).

    A fact for the ``user_profile`` or ``agent_profile`` group goes to that profile.

    Args:
        provider: The keyword-only memory provider, or None when the session has none.
        text: The fact to save.
        category: The API's group, such as ``user_profile``, or a category for a
            workspace fact.

    Returns:
        ``{"id": ...}`` for a saved fact, or an empty id and an ``error`` that says
        why it wasn't saved.
    """
    if provider is None:
        return {"id": "", "error": "long-term memory isn't available"}
    profile = _PROFILE_GROUPS.get(category)
    try:
        if profile is None:
            fact_id = provider.upsert(text, category)
        else:
            fact_id = provider.save_profile_fact(profile, text, _PROFILE_CATEGORIES[profile])
    except (HachiError, OSError) as exc:
        return {"id": "", "error": f"memory write failed: {exc}"}
    if fact_id == LIMIT_REACHED:
        return {"id": "", "error": f"the profile already holds {PROFILE_LIMIT} facts"}
    if fact_id.startswith("BLOCKED:"):
        return {"id": "", "error": f"the memory guard rejected the fact ({fact_id})"}
    return {"id": fact_id}


def save_user_profile(provider: MemoryProvider, facts: list[dict[str, Any]]) -> str:
    """Save facts to the user's profile, as the ``core_save_user_profile`` tool.

    Args:
        provider: The keyword-only memory provider.
        facts: The tool's input: facts with ``content`` and an optional ``category``.

    Returns:
        A message for the model that says how many facts were saved, and why it
        stopped when the profile is full or the memory guard rejects a fact.
    """
    saved = 0
    for fact in facts:
        content = fact.get("content")
        if not content:
            continue
        category = str(fact.get("category", "preference"))
        result = provider.save_profile_fact("user", str(content), category)
        if result == LIMIT_REACHED:
            return (
                f"Saved {saved} facts. Stopped because the user profile is full "
                f"({PROFILE_LIMIT}/{PROFILE_LIMIT} entries). Use core_search_user_profile "
                "to find outdated facts, then core_delete_user_profile to remove them "
                "before saving new ones."
            )
        if result.startswith("BLOCKED:"):
            return (
                f"Saved {saved} facts. Stopped because content was rejected by the "
                f"security scanner: {result}"
            )
        saved += 1
    if not saved:
        return "No facts provided."
    return f"Successfully saved {saved} user profile facts."


def save_structured_profile(provider: MemoryProvider, category: str, value: str) -> str:
    """Save a user profile fact under a profile category, as ``core_save_user_profile_structured``.

    Args:
        provider: The keyword-only memory provider.
        category: One of identity, preferences, routines, or knowledge; stored as the
            fact's category.
        value: The fact.

    Returns:
        A message for the model that says whether the fact was saved, and why not.
    """
    if category not in PROFILE_CATEGORIES:
        return f"Invalid category: {category!r}. Use one of {sorted(PROFILE_CATEGORIES)}."
    try:
        result = provider.save_profile_fact("user", value, category)
    except (HachiError, OSError) as exc:
        return f"Failed to save profile fact: {exc}"
    if result == LIMIT_REACHED:
        return (
            f"Profile is full ({PROFILE_LIMIT}/{PROFILE_LIMIT} entries). "
            "Use core_search_user_profile to find outdated facts and "
            "core_delete_user_profile to remove them before saving new ones."
        )
    if result.startswith("BLOCKED:"):
        return f"Content rejected by security scanner: {result}"
    return (
        f"Saved [{category}] profile fact (id: {result}). This will be recalled in future sessions."
    )


def search_user_profile(provider: MemoryProvider, query: str, top_k: int = 10) -> str:
    """Search the user's profile, as the ``core_search_user_profile`` tool.

    Args:
        provider: The keyword-only memory provider.
        query: The text to search for.
        top_k: The most results to return.

    Returns:
        The matching facts with their ids, one per line, or a message that none match.
    """
    results = provider.search_profile(query, top_k)
    if not results:
        return f"No user profile facts found for: '{query}'"
    used = provider.count_profile("user")
    lines = [f"User Profile ({used}/{PROFILE_LIMIT} slots used):"]
    lines += [f"- [{r['category']}] (ID: {r['id']}) {r['content']}" for r in results]
    return "\n".join(lines)


def delete_fact(provider: MemoryProvider, fact_id: str) -> str:
    """Delete a fact from the memory files, as the delete memory and profile tools.

    Args:
        provider: The keyword-only memory provider.
        fact_id: The fact's id, as search results show it.

    Returns:
        A message for the model that says whether the fact was removed.
    """
    if provider.delete(fact_id):
        return f"Memory fact {fact_id} has been removed. It will not appear in future searches."
    return f"Could not find memory fact {fact_id} in the memory files; nothing was removed."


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
    """Point the registered memory and user profile tools at the keyword-only backend.

    Args:
        registry: The registry that already holds the memory tools.
        provider: The keyword-only memory provider, or None to leave the tools as
            they are.
    """
    if provider is None:
        return
    registry.update_handler("core_save_memory", partial(save_facts, provider))
    registry.update_handler("core_search_memory", partial(search_facts, provider))
    registry.update_handler("core_delete_memory", partial(delete_fact, provider))
    registry.update_handler("core_save_user_profile", partial(save_user_profile, provider))
    registry.update_handler("core_search_user_profile", partial(search_user_profile, provider))
    registry.update_handler("core_delete_user_profile", partial(delete_fact, provider))
    registry.update_handler(
        "core_save_user_profile_structured", partial(save_structured_profile, provider)
    )
