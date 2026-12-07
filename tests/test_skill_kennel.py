"""The skill kennel lists the bundled packs and installs the one the user picks (BB-169)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import get_hachi_paths
from hachi.gateway.control_plane import GatewayProtocolError

BUNDLED = {"crm-agent", "finance-agent", "inbox-sentinel", "meeting-copilot", "research-agent"}


class _FakeSkillEngine:
    def __init__(self) -> None:
        self.loaded: list[Path] = []

    def load_file(self, path: Path) -> None:
        self.loaded.append(Path(path))


class _FakeAgent:
    def __init__(self) -> None:
        self.skill_engine = _FakeSkillEngine()


def test_kennel_lists_the_bundled_packs() -> None:
    items = _InProcessGatewayRuntime().get_kennel()

    assert {item["id"] for item in items} == BUNDLED
    research = next(item for item in items if item["id"] == "research-agent")
    assert research["version"] == "1.0.0"
    assert research["description"].startswith("Deep-research assistant")


def test_adding_a_pack_installs_its_files_and_loads_them_into_the_running_agent() -> None:
    runtime = _InProcessGatewayRuntime()
    agent = _FakeAgent()
    runtime._agents["session"] = agent  # type: ignore[assignment]

    result: dict[str, Any] = runtime.add_skill_from_kennel("research-agent")

    skills_dir = get_hachi_paths().skills_dir
    installed = [Path(f) for f in result["files"]]
    assert result["installed"] is True
    assert installed
    assert all(path.is_file() and skills_dir in path.parents for path in installed)
    assert sorted(agent.skill_engine.loaded) == sorted(p for p in installed if p.suffix == ".og")


def test_adding_an_unknown_pack_is_refused() -> None:
    with pytest.raises(GatewayProtocolError, match="no-such-pack"):
        _InProcessGatewayRuntime().add_skill_from_kennel("no-such-pack")
