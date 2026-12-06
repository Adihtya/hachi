"""Tests for the bundled crates.og skill."""

from __future__ import annotations

from hachi.core.skills._skill_packs import _default_skills_root
from hachi.og_engine.engine import SkillEngine


def test_crates_skill_loads_and_routes() -> None:
    """crates.og loads cleanly and routes Rust crate queries to core_crates."""
    crates_path = _default_skills_root() / "technical" / "crates.og"
    assert crates_path.is_file()

    engine = SkillEngine()
    engine.load_file(crates_path)

    assert engine.failed_files == []
    node = engine.get_node("crates:core_crates")
    assert node is not None
    assert node.name == "core_crates"

    # Verify API definition and required User-Agent header for crates.io
    assert "get_crates_package" in node.api_defs
    api = node.api_defs["get_crates_package"]
    assert api["method"] == "GET"
    assert api["endpoint"] == "https://crates.io/api/v1/crates/{crate}"
    assert "User-Agent" in api["headers"]

    # Verify retrieval routing
    results = engine.search("rust crate version crates.io")
    assert any(r["name"] == "core_crates" for r in results)

    # Verify assertion guards against empty crate name
    assert node.assertions == ['assert crate != "" "A Rust crate name is required."']
