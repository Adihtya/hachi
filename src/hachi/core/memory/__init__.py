"""Storing, indexing, and recalling memory (ADR-0009).

Code outside this package imports only the names below. The modules inside are
private: ``_session`` keeps a session's conversation and extracts facts from it,
``_vault`` is the ChromaDB store, ``_writer`` and ``_index`` write and search the
``.og`` memory files, ``_vectors`` and ``_embeddings`` add vector search, and
``_provider`` is the interface the rest of Hachi talks to, and ``_backends``
picks the backend that implements it.
"""

from hachi.core.memory._backends import (
    SEMANTIC_MEMORY_INSTALL,
    describe_backend,
    effective_backend,
    initialize_provider,
    open_memory,
    resolve_provider,
)
from hachi.core.memory._chroma_provider import ChromaMemoryProvider
from hachi.core.memory._conversation import ConversationMemory, IterationState
from hachi.core.memory._embeddings import (
    MINILM_NAME,
    EmbeddingError,
    MiniLMEmbedder,
    download_minilm,
)
from hachi.core.memory._episodes import add_episodes, save_session_episode
from hachi.core.memory._exporter import (
    ExportResult,
    chroma_to_files,
    copy_vault_at_start,
    migrate_vault_once,
)
from hachi.core.memory._file_providers import FTS5MemoryProvider, SqliteMemoryProvider
from hachi.core.memory._gardener import (
    GardeningProposal,
    GardeningResult,
    MemoryGardener,
    ProposalKind,
)
from hachi.core.memory._graph import (
    GraphNode,
    compose_resume_pack,
    expand_graph,
    parse_memory_file,
    retrieve_and_compose,
)
from hachi.core.memory._graph_recall import build_graph_recall_section
from hachi.core.memory._importer import ImportResult, ingest, parse_file
from hachi.core.memory._in_memory_provider import InMemoryProvider
from hachi.core.memory._index import MemoryIndex, rrf_merge
from hachi.core.memory._profiles import LIMIT_REACHED, PROFILE_LIMIT, Profile
from hachi.core.memory._provider import MemoryCounts, MemoryProvider, MemoryUnavailableError
from hachi.core.memory._records import (
    Delegation,
    LoggedDelegation,
    MemoryRecords,
    QuarantinedWrite,
)
from hachi.core.memory._session import MemoryManager, build_episode_summary, extract_facts
from hachi.core.memory._snapshot import file_snapshot
from hachi.core.memory._user_profile import (
    PROFILE_CATEGORIES,
    CorrectionLog,
    UserProfileStore,
)
from hachi.core.memory._vault import MemoryVault, get_memory_vault
from hachi.core.memory._vectors import VectorStore, vector_search_supported
from hachi.core.memory._writer import MemoryNode, MemoryWriter

__all__ = [
    "LIMIT_REACHED",
    "MINILM_NAME",
    "PROFILE_CATEGORIES",
    "PROFILE_LIMIT",
    "SEMANTIC_MEMORY_INSTALL",
    "ChromaMemoryProvider",
    "ConversationMemory",
    "CorrectionLog",
    "Delegation",
    "EmbeddingError",
    "ExportResult",
    "FTS5MemoryProvider",
    "GardeningProposal",
    "GardeningResult",
    "GraphNode",
    "ImportResult",
    "InMemoryProvider",
    "IterationState",
    "LoggedDelegation",
    "MemoryCounts",
    "MemoryGardener",
    "MemoryIndex",
    "MemoryManager",
    "MemoryNode",
    "MemoryProvider",
    "MemoryRecords",
    "MemoryUnavailableError",
    "MemoryVault",
    "MemoryWriter",
    "MiniLMEmbedder",
    "Profile",
    "ProposalKind",
    "QuarantinedWrite",
    "SqliteMemoryProvider",
    "UserProfileStore",
    "VectorStore",
    "add_episodes",
    "build_episode_summary",
    "build_graph_recall_section",
    "chroma_to_files",
    "compose_resume_pack",
    "copy_vault_at_start",
    "describe_backend",
    "download_minilm",
    "effective_backend",
    "expand_graph",
    "extract_facts",
    "file_snapshot",
    "get_memory_vault",
    "ingest",
    "initialize_provider",
    "migrate_vault_once",
    "open_memory",
    "parse_file",
    "parse_memory_file",
    "resolve_provider",
    "retrieve_and_compose",
    "rrf_merge",
    "save_session_episode",
    "vector_search_supported",
]
