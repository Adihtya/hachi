"""The long-term memory block at the start of each turn.

Each turn's system prompt carries what Hachi knows independent of the question: the
user's profile, the agent's directives, and the newest workspace facts. The ChromaDB
vault and the ``.og`` memory files each produce that block here, with the same
headings, so the model sees the same shape whichever backend is in use (#292).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.core.memory_guard import scan as guard_scan

if TYPE_CHECKING:
    from hachi.core.memory._index import MemoryIndex
    from hachi.core.memory._vault import MemoryVault

logger = logging.getLogger(__name__)

_RECENT_FACTS = 8
# The vault keeps at most this many facts in each profile (USER_PROFILE_MAX_ENTRIES).
_PROFILE_LIMIT = 25

_USER_HEADING = "## User Profile"
_AGENT_HEADING = "## Agent Persona Directives (Evolution Protocol)"
_FACTS_HEADING = "## Known Context"  # prose: ignore


def vault_snapshot(vault: MemoryVault) -> str:
    """Build the memory block from a ChromaDB vault.

    Args:
        vault: The vault, or any object with the same snapshot methods.

    Returns:
        The user profile, the agent's directives, and the newest workspace facts,
        each under its heading, or an empty string when there are none.
    """
    parts = [part for part in (vault.get_user_snapshot(), vault.get_agent_snapshot()) if part]
    # get_recent_facts instead of a fixed search query, which would skew which facts
    # surface; vaults without it fall back to that search.
    try:
        if hasattr(vault, "get_recent_facts"):
            facts: list[str] = vault.get_recent_facts(collection="core_memory", limit=_RECENT_FACTS)
        else:
            rows = vault.semantic_search("important context", top_k=_RECENT_FACTS)
            facts = [row.get("raw_content", "") for row in rows if row.get("raw_content")]
        if facts:
            parts.append(_FACTS_HEADING + "\n" + "\n".join(f"- {fact}" for fact in facts if fact))
    except Exception:
        # Boundary: a vault read failure drops this section, not the turn.
        logger.warning(
            "vault_snapshot: get_recent_facts failed; workspace context will be absent this turn",
            exc_info=True,
        )
    return "\n\n".join(parts)


def _safe(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Drop facts the memory guard flags; hand-edited files are scanned like vault reads."""
    kept = []
    for row in rows:
        is_safe, threat_id = guard_scan(row["content"])
        if is_safe:
            kept.append(row)
        else:
            logger.warning(
                "MemoryGuard blocked a snapshot fact: threat=%s id=%s", threat_id, row["id"]
            )
    return kept


def file_snapshot(index: MemoryIndex) -> str:
    """Build the memory block from the ``.og`` memory files.

    The user profile comes from ``profile.og``, the agent's directives from
    ``agent.og``, and the facts from the newest fact and task nodes elsewhere.

    Args:
        index: The keyword index over the memory files.

    Returns:
        The same sections as :func:`vault_snapshot`, or an empty string when the files
        hold none of them.
    """
    parts = []
    profile = _safe(index.read_file_nodes("profile", _PROFILE_LIMIT))
    if profile:
        lines = [f"- [{row['category']}] {row['content']}" for row in profile]
        parts.append(_USER_HEADING + "\n" + "\n".join(lines))
    directives = _safe(index.read_file_nodes("agent", _PROFILE_LIMIT))
    if directives:
        lines = [f"- [{row['id']}] {row['content']}" for row in directives]
        parts.append(_AGENT_HEADING + "\n" + "\n".join(lines))
    facts = _safe(index.read_recent_facts(_RECENT_FACTS))
    if facts:
        parts.append(_FACTS_HEADING + "\n" + "\n".join(f"- {row['content']}" for row in facts))
    return "\n\n".join(parts)
