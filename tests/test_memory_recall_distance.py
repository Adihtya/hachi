"""The memory vault's recall threshold works on cosine distance (BB-136)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("chromadb")

from hachi.core.memory._vault import MemoryVault  # noqa: E402
from hachi.core.vector_distance import cosine_distance  # noqa: E402


def test_paraphrased_question_recalls_its_fact_at_the_default_threshold(tmp_path: Path) -> None:
    """BB-136: the threshold read squared L2 distances as cosine and dropped this fact."""
    vault = MemoryVault(brain_dir=str(tmp_path), recall_distance_max=0.85)
    try:
        vault.upsert_fact("The user prefers Neovim as their code editor.")
        vault.upsert_fact("The user is allergic to peanuts.")
        results = vault.semantic_search("Which text tool does the user write software in?", 5)
    finally:
        vault.close()
    recalled = [r["raw_content"] for r in results]
    assert "The user prefers Neovim as their code editor." in recalled
    assert "The user is allergic to peanuts." not in recalled
    assert all(0.0 <= r["distance"] <= 2.0 for r in results)


def test_squared_l2_converts_to_cosine_and_other_spaces_pass_through() -> None:
    assert cosine_distance(0.98, "l2") == pytest.approx(0.49)
    assert cosine_distance(0.49, "cosine") == 0.49
    assert cosine_distance(0.49, "ip") == 0.49
    assert cosine_distance(0.49, None) == 0.49
