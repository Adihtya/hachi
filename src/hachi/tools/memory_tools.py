"""LLM-facing bindings for the memory tools.

Provides the tool schemas for:
  - core_save_memory / core_search_memory / core_delete_memory  → workspace facts
  - core_save_user_profile / core_search_user_profile / core_delete_user_profile
  - core_save_user_profile_structured                           → categorized profile facts
  - core_search_sessions                                        → cross-session history search

The memory tools save and search through the session's memory provider
(``keyword_memory_tools.py``); without a provider that reads the memory files, each
says long-term memory isn't available.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.tools.keyword_memory_tools import use_keyword_memory

if TYPE_CHECKING:
    from hachi.core.loop import ToolRegistry
    from hachi.core.memory import MemoryProvider
    from hachi.core.session_store import SessionStore

_UNAVAILABLE = "Long-term memory is not available (backend=in_memory has no semantic store)."

# The memory tools' schemas; the descriptions are what the model reads.
_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "name": "core_save_memory",
        "description": (
            "Save an atomic, dense fact into the user's Long-Term Memory Vault. "
            "Use this to permanently store preferences, relationships, API keys, or context."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "facts": {
                    "type": "array",
                    "description": "List of atomic workspace facts to save.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": (
                                    "The exact fact to save. Make it highly descriptive "
                                    "(e.g. 'Project uses FastAPI 0.115')."
                                ),
                            },
                            "category": {
                                "type": "string",
                                "description": (
                                    "Optional category tag "
                                    "(e.g., 'workspace_state', 'architecture', 'bug_history')"
                                ),
                            },
                        },
                        "required": ["content"],
                    },
                }
            },
            "required": ["facts"],
        },
    },
    {
        "name": "core_search_memory",
        "description": (
            "Perform a semantic search against the Long-Term Memory Vault. "
            "Use this before asking the user a clarifying question "
            "to see if you already know the answer."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The semantic query (e.g., 'Who is the user's boss?')",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (default 5)",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "core_delete_memory",
        "description": "Remove an outdated or incorrect fact from the Memory Vault.",
        "input_schema": {
            "type": "object",
            "properties": {
                "fact_id": {
                    "type": "string",
                    "description": (
                        "The exact ID of the fact to delete, obtained from core_search_memory."
                    ),
                }
            },
            "required": ["fact_id"],
        },
    },
    {
        "name": "core_save_user_profile",
        "description": (
            "Save a user identity or preference fact into the PERMANENT user profile. "
            "Use this for things that define WHO the user is: their name, role, timezone, "
            "communication style, coding preferences, or personal relationships. "
            "This store is bounded (max 25 entries) — be precise and atomic. "  # prose: ignore
            "For workspace/project facts, use core_save_memory instead."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "facts": {
                    "type": "array",
                    "description": "List of atomic identity facts to save.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": (
                                    "The atomic identity fact "
                                    "(e.g., 'User's name is Aarav', "
                                    "'User prefers TypeScript')."
                                ),
                            },
                            "category": {
                                "type": "string",
                                "description": (
                                    "Category: name, role, preference, habit, "
                                    "relationship, timezone, style, identity."
                                ),
                                "enum": [
                                    "name",
                                    "role",
                                    "preference",
                                    "habit",
                                    "relationship",
                                    "timezone",
                                    "style",
                                    "identity",
                                ],
                            },
                        },
                        "required": ["content"],
                    },
                }
            },
            "required": ["facts"],
        },
    },
    {
        "name": "core_search_user_profile",
        "description": (
            "Search the user's permanent identity profile. Returns user-specific facts like "
            "name, role, preferences, and habits. Shows capacity stats (used/max slots)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "What to look up (e.g., 'user preferences', 'user's name', 'coding style')."
                    ),
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (default 10).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "core_delete_user_profile",
        "description": (
            "Remove an outdated or incorrect fact from the bounded User Profile store."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "fact_id": {
                    "type": "string",
                    "description": (
                        "The exact ID of the user profile fact to delete, "
                        "obtained from core_search_user_profile."
                    ),
                }
            },
            "required": ["fact_id"],
        },
    },
    {
        "name": "core_save_user_profile_structured",
        "description": (
            # prose: off
            "Save a structured user profile fact under one of the four P1-7 categories: "
            "identity (name, role, location), preferences (tools, style, dark mode), "
            "routines (recurring habits, schedule patterns), or "
            "knowledge (domain expertise the user has declared). "
            "Use this instead of core_save_user_profile when you want the fact "
            "categorised for structured retrieval. "
            "The profile is bounded (max 25 entries total) — be precise and atomic."
            # prose: on
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": (
                        "Category bucket: identity | preferences | routines | knowledge."
                    ),
                    "enum": ["identity", "preferences", "routines", "knowledge"],
                },
                "value": {
                    "type": "string",
                    "description": (
                        "The atomic profile fact "
                        '(e.g. "User\'s name is Aarav", '
                        '"User prefers TypeScript over JavaScript", '
                        '"User holds a daily standup at 9 am").'
                    ),
                },
            },
            "required": ["category", "value"],
        },
    },
)


def _unavailable(**_: Any) -> str:
    return _UNAVAILABLE


def register_memory_tools(registry: ToolRegistry, provider: MemoryProvider | None) -> None:
    """Mount the memory tools into the LLM's active toolset.

    Args:
        registry: The tool registry to populate.
        provider: The session's memory provider; the tools work through it when it
            reads the memory files, and say memory isn't available otherwise.
    """
    for schema in _SCHEMAS:
        registry.register(schema, _unavailable)
    if provider is not None and provider.reads_memory_files:
        use_keyword_memory(registry, provider)


def register_session_tools(registry: ToolRegistry, session_store: SessionStore) -> None:
    """Mount session history search tools into the LLM's toolset.

    Separated from register_memory_tools because SessionStore is initialized
    independently from memory in the boot sequence.

    Args:
        registry: The tool registry to register into.
        session_store: A SessionStore instance for cross-session search.
    """

    def search_sessions(query: str, limit: int = 10) -> str:
        """Search across all past session transcripts."""
        try:
            results = session_store.search_sessions(query, limit)
            if not results:
                return f"No past sessions found matching: '{query}'"

            lines = [f"Found {len(results)} match(es) across past sessions:"]
            for r in results:
                lines.append(
                    f"- [{r['session_date'][:10]}] [{r['role']}] "
                    f"(session {r['session_id']}): {r['snippet']}"
                )
            return "\n".join(lines)
        except Exception as e:
            return f"Session search failed: {str(e)}"

    registry.register(
        {
            "name": "core_search_sessions",
            "description": (
                "Search across ALL past conversation sessions. Use this to recall what "
                "was discussed in previous sessions, find past decisions, or locate "
                "information the user shared days or weeks ago."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The keyword or phrase to search for across past sessions.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of results (default 10).",
                    },
                },
                "required": ["query"],
            },
        },
        search_sessions,
    )
