"""The Memory screen's listing, from the memory files and from the ChromaDB vault."""

from __future__ import annotations

from pathlib import Path

from hachi.core.memory import (
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryWriter,
)


def _groups(provider: FTS5MemoryProvider) -> dict[str, list[str]]:
    return {g.id: [f.text for f in g.facts] for g in provider.read_listing().groups}


def test_the_memory_files_list_profile_directives_and_workspace_facts(tmp_path: Path) -> None:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    provider.save_profile_fact("user", "The user prefers dark mode.", "preference")
    provider.save_profile_fact("agent", "Keep answers short.", "directive")
    provider.upsert("Deploys go out on Thursdays.")

    listing = provider.read_listing()

    assert [(g.id, g.title) for g in listing.groups] == [
        ("user_profile", "About you"),
        ("agent_profile", "About Hachi"),
        ("core_memory", "Workspace"),
    ]
    assert _groups(provider) == {
        "user_profile": ["The user prefers dark mode."],
        "agent_profile": ["Keep answers short."],
        "core_memory": ["Deploys go out on Thursdays."],
    }
    workspace = listing.groups[2].facts[0]
    assert provider.delete(workspace.id)
    assert listing.blocked == ()
