"""Past-session episodes: what a session did, saved when it ends and recalled in later turns.

An episode is a digest of the session's turns from the interaction log
(:func:`build_episode_summary`). The memory provider keeps it, in the vault's
``episodic_memory`` collection or in ``journal/<session>.og``, and finds the
episodes that match a turn's message, which recall adds after the facts.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.core.memory._session import build_episode_summary

if TYPE_CHECKING:
    from hachi.core.memory._provider import MemoryProvider
    from hachi.core.session_store import SessionStore

logger = logging.getLogger(__name__)

# The newest turns an episode digests.
_TURNS_DIGESTED = 50


def save_session_episode(provider: MemoryProvider, store: SessionStore, session_id: str) -> str:
    """Save the episode of a session that is ending.

    Args:
        provider: The session's memory provider.
        store: The session store that logged the session's turns.
        session_id: The session.

    Returns:
        The episode's id, ``BLOCKED:<threat>`` when the memory guard refused it, or an
        empty string when the session had no turns or the backend keeps no episodes.
    """
    newest_first = store.get_interactions(session_id=session_id, limit=_TURNS_DIGESTED)
    summary = build_episode_summary(list(reversed(newest_first)))
    if not summary:
        return ""
    session = store.get_session(session_id)
    started_at = str(session["started_at"]) if session else ""
    episode_id = provider.save_episode(session_id, summary, started_at)
    logger.debug(
        "save_session_episode: session %s gave %r (%d chars)", session_id, episode_id, len(summary)
    )
    return episode_id


def add_episodes(
    results: list[dict[str, Any]], provider: MemoryProvider | None, query: str, top_k: int
) -> list[dict[str, Any]]:
    """Return recall results followed by the matching episodes they don't already hold.

    Args:
        results: The facts recalled for the query.
        provider: The session's memory provider, if it has one.
        query: The text to search for.
        top_k: The most episodes to add; 0 adds none.

    Returns:
        A new list; ``results`` alone when there are no episodes or the search fails.
    """
    if provider is None or top_k <= 0:
        return results
    try:
        episodes = provider.search_episodes(query, top_k)
    except Exception:
        # Boundary: a turn recalls its facts even when the episode search fails.
        logger.debug("add_episodes: episode search failed for query %r", query[:80], exc_info=True)
        return results
    recalled = {result.get("id") for result in results}
    return results + [episode for episode in episodes if episode.get("id") not in recalled]
