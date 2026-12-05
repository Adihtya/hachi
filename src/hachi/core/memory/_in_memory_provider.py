"""The ``in_memory`` memory backend: an in-process store for tests and throwaway sessions."""

from __future__ import annotations

import uuid
from typing import Any

from hachi.core.memory._provider import MemoryProvider


class InMemoryProvider(MemoryProvider):
    """Lightweight in-process memory provider with no external dependencies.

    Facts are stored in a plain list; search uses simple keyword overlap
    scoring. Data is NOT persisted across process restarts.

    Useful for:
    - Unit tests / CI (no ChromaDB process required)
    - Minimal deployments that don't need durable semantic memory
    - Rapid prototyping
    """

    def __init__(self) -> None:
        self._facts: list[dict[str, Any]] = []

    def initialize(self, brain_dir: str) -> None:
        """Do nothing; the in-memory provider needs no disk setup."""

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Store a fact; returns a new UUID as the fact ID."""
        fact_id = str(uuid.uuid4())
        self._facts.append(
            {
                "id": fact_id,
                "content": content,
                "raw_content": content,
                "category": category,
                "timestamp": "",
            }
        )
        return fact_id

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Keyword-overlap search (no embeddings); returns top_k results ranked by term hits."""
        query_terms = set(query.lower().split())
        if not query_terms:
            return []

        scored: list[tuple[int, dict[str, Any]]] = []
        for fact in self._facts:
            text_terms = set(fact["content"].lower().split())
            score = len(query_terms & text_terms)
            if score > 0:
                scored.append((score, fact))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [f for _, f in scored[:top_k]]

    def delete(self, fact_id: str) -> bool:
        """Remove a fact by ID."""
        before = len(self._facts)
        self._facts = [f for f in self._facts if f["id"] != fact_id]
        return len(self._facts) < before

    def shutdown(self) -> None:
        """Clear all in-memory facts."""
        self._facts.clear()
