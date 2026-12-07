"""Skill command group: manage and import agent skills (.og / SKILL.md)."""

from __future__ import annotations

import typer

from hachi.cli.commands.skill import _analysis, _benchmark, _library, _packs

skill_app = typer.Typer(help="Manage and import agent skills (.og / SKILL.md).")

# Sub-app for community skill packs (legacy GitHub-based packs).
_community_pack_app = typer.Typer(help="Install and manage community skill packs.")
skill_app.add_typer(_community_pack_app, name="pack")

# `hachi skill --help` lists commands in the order they are registered.
_packs.register(_community_pack_app)
_library.register(skill_app)
_analysis.register(skill_app)
_benchmark.register(skill_app)

__all__ = ["skill_app"]
