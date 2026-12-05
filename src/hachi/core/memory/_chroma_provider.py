"""The ``chroma`` memory backend: the ChromaDB MemoryVault behind the provider interface."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.memory._listing import MemoryListing, vault_listing
from hachi.core.memory._provider import MemoryCounts, MemoryProvider
from hachi.core.memory._records import LoggedDelegation
from hachi.core.memory._snapshot import vault_snapshot

if TYPE_CHECKING:
    from hachi.core.memory._profiles import Profile
    from hachi.core.memory._records import Delegation


class ChromaMemoryProvider(MemoryProvider):
    """Default provider that wraps the existing MemoryVault.

    The vault-backed memory system works through this adapter unchanged.
    """

    def __init__(self, vault: Any = None) -> None:
        """Initialize with an optional pre-existing vault.

        Args:
            vault: An existing MemoryVault instance. If None, one will be
                   created during initialize().
        """
        self._vault: Any = vault

    @property
    def vault(self) -> Any:
        """Direct access to the underlying MemoryVault for tools that need it."""
        return self._vault

    def initialize(
        self,
        brain_dir: str,
        *,
        recall_distance_max: float | None = None,
        core_memory_max_entries: int | None = None,
        decay_half_life_days: float | None = None,
    ) -> None:
        """Create a MemoryVault if one wasn't provided at construction time.

        Args:
            brain_dir: Base directory for the ChromaDB persistent store.
            recall_distance_max: Optional cosine-distance ceiling for recall
                filtering (Issue 10). ``None`` keeps the MemoryVault default.
            core_memory_max_entries: Optional soft cap on the ``core_memory``
                collection (Issue 10). ``None`` keeps the MemoryVault default.
            decay_half_life_days: Optional recency-decay half-life in days.
                ``None`` disables decay (MemoryVault default). Only re-ranks
                relevance-gated recall; never applies to user_profile or
                get_recent_facts.
        """
        if self._vault is None:
            from hachi.core.memory._vault import MemoryVault

            _kwargs: dict[str, Any] = {"brain_dir": brain_dir}
            if recall_distance_max is not None:
                _kwargs["recall_distance_max"] = recall_distance_max
            if core_memory_max_entries is not None:
                _kwargs["core_memory_max_entries"] = core_memory_max_entries
            if decay_half_life_days is not None:
                _kwargs["decay_half_life_days"] = decay_half_life_days
            self._vault = MemoryVault(**_kwargs)

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Delegate to MemoryVault.upsert_fact()."""
        result: str = self._vault.upsert_fact(content, category)
        return result

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Delegate to MemoryVault.semantic_search()."""
        results: list[dict[str, Any]] = self._vault.semantic_search(query, top_k)
        return results

    def delete(self, fact_id: str) -> bool:
        """Delegate to MemoryVault.delete_fact()."""
        result: bool = self._vault.delete_fact(fact_id)
        return result

    def sync_turn(self, user_content: str, assistant_content: str) -> None:
        """Do nothing; MemoryManager.sync_turn() already handles this."""
        pass

    def shutdown(self) -> None:
        """ChromaDB PersistentClient handles its own cleanup."""
        pass

    def save_episode(self, session_id: str, summary: str, started_at: str) -> str:
        """Save to the vault's ``episodic_memory`` collection."""
        return str(
            self._vault.upsert_episode(
                session_id=session_id, summary=summary, started_at=started_at
            )
        )

    def search_episodes(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """Search the vault's ``episodic_memory`` collection."""
        results: list[dict[str, Any]] = self._vault.search_episodic(query, top_k=top_k)
        return results

    def log_delegation(self, delegation: Delegation) -> str:
        """Log to the vault's ``delegation_log`` collection."""
        return str(
            self._vault.log_delegation(
                role=delegation.role,
                task=delegation.task,
                status=delegation.status,
                summary=delegation.summary,
                duration_seconds=delegation.duration_seconds,
                iterations=delegation.iterations,
                token_estimate=delegation.tokens,
            )
        )

    def search_delegations(self, query: str, top_k: int = 10) -> list[LoggedDelegation]:
        """Search the vault's ``delegation_log`` collection by meaning."""
        rows = self._vault.search_delegations(query=query, top_k=top_k)
        return [
            LoggedDelegation(
                id=str(row["id"]),
                role=str(row.get("role", "unknown")),
                status=str(row.get("status", "unknown")),
                text=str(row.get("content", "")),
                duration_seconds=float(row.get("duration") or 0.0),
                iterations=int(row.get("iterations") or 0),
            )
            for row in rows
        ]

    def read_listing(self) -> MemoryListing:
        """List the vault's profile and workspace collections and its quarantine."""
        return vault_listing(self._vault)

    def read_memory_snapshot(self) -> str:
        """Return the memory block from the vault's profiles and newest facts."""
        return vault_snapshot(self._vault)

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:
        """Save to the vault's ``user_profile`` or ``agent_profile`` collection."""
        if profile == "user":
            return str(self._vault.upsert_user_fact(content, category=category))
        return str(self._vault.upsert_agent_fact(content, category=category))

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Search the vault's ``user_profile`` collection."""
        results: list[dict[str, Any]] = self._vault.search_user_profile(query, top_k)
        return results

    def delete_profile_fact(self, profile: Profile, fact_id: str) -> bool:
        """Delete from the vault's ``user_profile`` or ``agent_profile`` collection."""
        if profile == "user":
            return bool(self._vault.delete_user_fact(fact_id))
        return bool(self._vault.delete_agent_fact(fact_id))

    def count_memory(self) -> MemoryCounts:
        """Count each of the vault's collections."""
        vault = self._vault
        return MemoryCounts(
            core_memory=int(vault.collection.count()),
            user_profile=int(vault.user_collection.count()),
            agent_profile=int(vault.agent_profile.count()),
            delegation_log=int(vault.delegation_collection.count()),
            quarantine=int(vault.quarantine_collection.count()),
        )

    def count_profile(self, profile: Profile) -> int:
        """Count a profile collection's facts."""
        if profile == "user":
            return int(self._vault.get_profile_stats()["entries"])
        return int(self._vault.agent_profile.count())
