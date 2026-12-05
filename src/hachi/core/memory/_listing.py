"""What the Memory screen lists: every stored fact, grouped, and the blocked writes.

The ChromaDB vault and the ``.og`` memory files each produce the same listing here,
so the screen shows the same groups on every backend.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.memory._index import MemoryIndex
    from hachi.core.memory._records import MemoryRecords
    from hachi.core.memory._vault import MemoryVault

logger = logging.getLogger(__name__)

# Enough for a hand-edited profile past its 25-fact limit and the vault's 1,000-fact cap.
_MOST_LISTED = 1000


@dataclass(frozen=True)
class ListedFact:
    """One stored fact.

    Attributes:
        id: The id that deletes it.
        text: The fact.
        source: Its category, such as ``preference``.
    """

    id: str
    text: str
    source: str


@dataclass(frozen=True)
class FactGroup:
    """The facts of one kind: about the user, about Hachi, or about the workspace.

    Attributes:
        id: ``user_profile``, ``agent_profile``, or ``core_memory``.
        title: The heading the screen shows.
        facts: The facts in the group.
    """

    id: str
    title: str
    facts: tuple[ListedFact, ...]


@dataclass(frozen=True)
class BlockedFact:
    """A write the memory guard refused.

    Attributes:
        id: The quarantine entry's id.
        text: The text that was refused.
        reason: The threat the guard found.
    """

    id: str
    text: str
    reason: str


@dataclass(frozen=True)
class MemoryListing:
    """Everything the Memory screen shows.

    Attributes:
        groups: The fact groups, in the order the screen shows them.
        blocked: The writes the memory guard refused.
    """

    groups: tuple[FactGroup, ...] = ()
    blocked: tuple[BlockedFact, ...] = ()


_GROUPS = (
    ("user_profile", "About you"),
    ("agent_profile", "About Hachi"),
    ("core_memory", "Workspace"),
)


def vault_listing(vault: MemoryVault) -> MemoryListing:
    """List the vault's three fact collections and its quarantine.

    Args:
        vault: The vault, or any object with the same collections.

    Returns:
        The listing; a collection that can't be read is listed empty.
    """
    collections = {
        "user_profile": vault.user_collection,
        "agent_profile": vault.agent_profile,
        "core_memory": vault.collection,
    }
    groups = []
    for group_id, title in _GROUPS:
        facts: list[ListedFact] = []
        try:
            rows = collections[group_id].get()
            ids = rows.get("ids", [])
            docs = rows.get("documents", [])
            metas = rows.get("metadatas", []) or []
            for i, fact_id in enumerate(ids):
                doc = docs[i] if i < len(docs) else ""
                meta = (metas[i] if i < len(metas) else None) or {}
                facts.append(ListedFact(id=fact_id, text=doc, source=meta.get("category", "")))
        except Exception:
            # Boundary: one bad collection must not empty the whole screen, but
            # ChromaDB and persistence failures are logged so they stay visible.
            logger.warning(
                "vault_listing: failed to enumerate collection %r", group_id, exc_info=True
            )
        groups.append(FactGroup(id=group_id, title=title, facts=tuple(facts)))
    blocked: list[BlockedFact] = []
    try:
        for row in vault.get_quarantine_entries():
            reason = row.get("threat_id") or row.get("status") or "quarantined"
            blocked.append(
                BlockedFact(id=row.get("id", ""), text=row.get("content", ""), reason=reason)
            )
    except Exception:
        # Boundary: as above, for the quarantine.
        logger.warning("vault_listing: failed to enumerate quarantine entries", exc_info=True)
    return MemoryListing(groups=tuple(groups), blocked=tuple(blocked))


def file_listing(index: MemoryIndex, records: MemoryRecords | None) -> MemoryListing:
    """List the facts in the ``.og`` memory files and the writes the memory guard blocked.

    The user profile comes from ``profile.og``, Hachi's from ``agent.og``, and the
    workspace group holds the fact and task nodes elsewhere, newest first. The
    blocked writes come from ``records``, newest first.

    Args:
        index: The keyword index over the memory files.
        records: The store of blocked writes, if the backend keeps one.

    Returns:
        The listing.
    """
    rows = {
        "user_profile": index.read_file_nodes("profile", _MOST_LISTED),
        "agent_profile": index.read_file_nodes("agent", _MOST_LISTED),
        "core_memory": index.read_recent_facts(_MOST_LISTED),
    }
    groups = tuple(
        FactGroup(
            id=group_id,
            title=title,
            facts=tuple(
                ListedFact(id=row["id"], text=row["content"], source=row["category"])
                for row in rows[group_id]
            ),
        )
        for group_id, title in _GROUPS
    )
    quarantined = records.read_quarantine(_MOST_LISTED) if records is not None else []
    blocked = tuple(
        BlockedFact(id=write.id, text=write.content, reason=write.threat_id)
        for write in quarantined
    )
    return MemoryListing(groups=groups, blocked=blocked)
