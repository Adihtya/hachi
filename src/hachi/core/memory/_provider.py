"""The memory provider interface (ADR-0009).

Every memory backend implements :class:`MemoryProvider`, so the agent doesn't change
when the store does; ``_backends.py`` lists the backends and picks one.

Lifecycle hooks:
    initialize()     Called once at boot.
    upsert()         Store a fact.
    search()         Retrieve facts for a query.
    delete()         Remove a fact.
    sync_turn()      Called after every completed turn (optional).
    on_session_end() Called at shutdown (optional).
    shutdown()       Clean up resources (optional).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from hachi.core.errors import HachiError
from hachi.core.memory._listing import MemoryListing

if TYPE_CHECKING:
    from hachi.core.memory._index import MemoryIndex
    from hachi.core.memory._profiles import Profile
    from hachi.core.memory._records import Delegation, LoggedDelegation
    from hachi.core.memory._writer import MemoryWriter


class MemoryUnavailableError(HachiError):
    """The memory backend can't store facts, for example because it isn't set up yet."""

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: What is missing.
        """
        super().__init__(detail, code="memory.unavailable")


@dataclass(frozen=True)
class MemoryCounts:
    """How much a memory backend holds, as ``hachi memory stats`` shows it.

    Attributes:
        core_memory: Workspace facts.
        user_profile: Facts in the user's profile.
        agent_profile: The agent's directives.
        delegation_log: Logged delegations.
        quarantine: Writes the memory guard blocked.
    """

    core_memory: int = 0
    user_profile: int = 0
    agent_profile: int = 0
    delegation_log: int = 0
    quarantine: int = 0


class MemoryProvider(ABC):
    """Abstract memory backend interface.

    Subclass this to create custom memory backends. Only upsert, search,
    delete, and initialize are required. All lifecycle hooks have no-op
    defaults so backends only implement what they need.

    Attributes:
        reads_memory_files: True for a backend that keeps its memory in the ``.og``
            memory files and needs the keyword index and writer over them, which
            :meth:`attach_memory_files` gives it.
    """

    reads_memory_files: ClassVar[bool] = False

    def attach_memory_files(self, index: MemoryIndex, writer: MemoryWriter) -> None:  # noqa: B027 (a backend that reads the memory files overrides it)
        """Give the backend the keyword index and writer over the memory files.

        Args:
            index: The keyword index over the memory files.
            writer: The writer for the memory files.
        """

    @abstractmethod
    def initialize(self, brain_dir: str) -> None:
        """Initialize the backend storage.

        Args:
            brain_dir: The base directory for persistent storage.
        """

    @abstractmethod
    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Store an atomic fact. Returns the fact ID or an error string.

        Args:
            content: The fact text to persist.
            category: Organizational tag for filtering.

        Returns:
            The unique fact ID, or a 'BLOCKED:<reason>' string on rejection.
        """

    @abstractmethod
    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Semantic similarity search.

        Args:
            query: Natural language query to match against stored facts.
            top_k: Maximum number of results to return.

        Returns:
            Ranked list of fact dicts with id, content, category, timestamp, raw_content.
        """

    @abstractmethod
    def delete(self, fact_id: str) -> bool:
        """Remove a fact by ID.

        Args:
            fact_id: The unique identifier of the fact to remove.

        Returns:
            True if deletion succeeded.
        """

    def sync_turn(self, user_content: str, assistant_content: str) -> None:  # noqa: B027
        """Optional: called after every completed turn for background extraction."""

    def on_session_end(self, messages: list[Any]) -> None:  # noqa: B027
        """Optional: called at shutdown for end-of-session processing."""

    def shutdown(self) -> None:  # noqa: B027
        """Optional: release resources."""

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:  # noqa: ARG002 (a default; backends with profiles override it)
        """Save a fact to the user's or the agent's profile.

        Args:
            profile: ``user`` or ``agent``.
            content: The fact.
            category: Stored with the fact, such as ``preference``.

        Returns:
            The fact's id, ``BLOCKED:<threat>``, or ``LIMIT_REACHED`` when the profile
            is full.

        Raises:
            MemoryUnavailableError: When the backend keeps no profiles.
        """
        raise MemoryUnavailableError("this memory backend keeps no profiles")

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:  # noqa: ARG002
        """Search the user's profile; a backend without profiles finds nothing."""
        return []

    def count_profile(self, profile: Profile) -> int:
        """Return how many facts a profile holds; a backend without profiles holds none."""
        return 0

    def delete_profile_fact(self, profile: Profile, fact_id: str) -> bool:  # noqa: ARG002 (a default; backends with profiles override it)
        """Remove a fact from the user's or the agent's profile.

        Args:
            profile: ``user`` or ``agent``.
            fact_id: The fact's id.

        Returns:
            True when the fact was removed; the vault, whose deletes are idempotent,
            also returns True for an id the profile doesn't hold.
        """
        return False

    def count_memory(self) -> MemoryCounts:
        """Return how much the backend holds; a backend that keeps nothing holds none."""
        return MemoryCounts()

    def save_episode(self, session_id: str, summary: str, started_at: str) -> str:  # noqa: ARG002 (a default; backends with episodes override it)
        """Save a digest of what a session did, replacing the session's earlier one.

        Args:
            session_id: The session.
            summary: The digest of its turns.
            started_at: When the session started, as an ISO 8601 time.

        Returns:
            The episode's id, ``BLOCKED:<threat>`` when the memory guard refused it, or
            an empty string for a backend that keeps no episodes.
        """
        return ""

    def search_episodes(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:  # noqa: ARG002
        """Find the past-session episodes nearest to a query; a backend without them finds none."""
        return []

    def log_delegation(self, delegation: Delegation) -> str:  # noqa: ARG002 (a default; backends with a log override it)
        """Log a delegated task that ended.

        Args:
            delegation: The task and how it ended.

        Returns:
            The log entry's id, or an empty string for a backend that keeps no log.
        """
        return ""

    def search_delegations(self, query: str, top_k: int = 10) -> list[LoggedDelegation]:  # noqa: ARG002
        """Find logged delegations for a query; a backend without a log finds none."""
        return []

    def read_listing(self) -> MemoryListing:
        """Return every stored fact, grouped, and the blocked writes, for the Memory screen.

        Returns:
            The listing, or an empty one for a backend that keeps nothing to list.
        """
        return MemoryListing()

    def read_memory_snapshot(self) -> str:
        """Return the long-term memory block for the start of a turn.

        Backends that keep profiles return the user's profile, the agent's directives,
        and the newest facts, each under its heading (``_snapshot.py``).

        Returns:
            The block, or an empty string for a backend without profiles.
        """
        return ""
