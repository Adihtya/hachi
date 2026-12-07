"""Commands that create, import, list, export, and look up skills."""

from __future__ import annotations

import json
import re
from pathlib import Path

import typer
from rich.console import Console

console = Console()


def skill_new(
    name: str = typer.Argument(..., help="Skill name (e.g. my-skill or my_skill)."),
    output: Path | None = typer.Option(  # noqa: B008
        None,
        "--output",
        "-o",
        help="Output path. Defaults to <name>.og in the current directory.",
    ),
    domain: str = typer.Option("", "--domain", help="Domain tag (e.g. productivity)."),
    author: str = typer.Option("", "--author", help="Author identifier."),
) -> None:
    """Scaffold a new .og skill file with placeholder sections.

    Creates a ready-to-edit .og file in the ObjectGraph format. The generated
    file includes meta, index, and a single node with dense, full, steps, and
    assertion blocks pre-populated with TODO placeholders.

    Examples::

        hachi skill new my-skill
        hachi skill new my-skill --output skills/my-skill.og --domain productivity
    """
    # Derive a title-case name from the slug
    title = " ".join(word.capitalize() for word in re.split(r"[-_]", name))

    # Derive keywords from the name words
    keywords = ", ".join(re.split(r"[-_]", name))

    output_path = output if output is not None else Path(f"{name}.og")

    scaffold = f"""\
::meta
  title: {title}
  version: 0.1.0
  author: {author}
  domain: {domain}
  scope: all

::index
  # node-id   | type  | scope | conf | keywords
  {name:<10} | skill | all   | 0.90 | {keywords}

::node[{name}]
->[:role=skill]
->[:scope=all]
->[:keywords={keywords}]
::dense
{name}|TODO: add a brief keyword summary (10-15 tokens)
::full
TODO: describe what this skill does in 2-3 sentences.
::steps
1. TODO: first step.
2. TODO: second step.
::assertion
success: TODO: define what success looks like
"""

    output_path.write_text(scaffold, encoding="utf-8")
    console.print(f"[green]Created[/green] {output_path}", soft_wrap=True)  # BB-131


def skill_import(
    path: str = typer.Argument(..., help="A SKILL.md file or a directory containing .md skills."),
) -> None:
    """Import SKILL.md (Agent Skills) file(s) into Hachi's token-efficient .og library."""
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    target = Path(path)
    if not target.exists():
        console.print(f"[red]Not found:[/red] {path}")
        raise typer.Exit(2)

    engine = SkillEngine()
    skills_dir = get_skills_dir()
    engine.load_directory(skills_dir)

    files = sorted(target.glob("**/*.md")) if target.is_dir() else [target]
    if not files:
        console.print("[yellow]No .md files found.[/yellow]")
        return

    imported = 0
    for md in files:
        result = engine.import_skill_md(md)
        if result.get("status") == "imported":
            imported += 1
            kw = ", ".join(result.get("keywords", [])[:5])
            console.print(
                f"[green]Imported[/green] {md.name} → {result['name']}  [dim]({kw})[/dim]"
            )
        else:
            console.print(f"[yellow]Skipped[/yellow] {md.name}: {result.get('reason')}")

    console.print(
        f"\n[bold]Imported {imported}/{len(files)} skill(s)[/bold] into {skills_dir / 'imported'}."
    )


def skill_list() -> None:
    """List all loaded .og skills (name, role, keywords)."""
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    skills = engine.list_all_skills()
    if not skills:
        console.print("[dim]No skills loaded.[/dim]")
        return
    for item in sorted(skills, key=lambda s: s["name"]):
        keywords = item.get("keywords", "")
        console.print(
            f"[bold]{item['name']}[/bold] [dim][{item.get('role', 'skill')}][/dim]  {keywords}"
        )
    console.print(f"\n[bold]{len(skills)} skill(s) loaded.[/bold]")


def skill_export(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    output: str | None = typer.Option(None, "--output", "-o", help="Write to a file vs stdout."),
) -> None:
    """Export a loaded skill back to .og text."""
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    text = engine.export_skill(name)
    if text is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)
    if output:
        Path(output).write_text(text, encoding="utf-8")
        console.print(f"[green]Exported[/green] {name} → {output}")
    else:
        console.print(text)


def skill_deps(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    as_json: bool = typer.Option(False, "--json", help="Emit the dependency report as JSON."),
) -> None:
    """Resolve a skill's transitive `requires` dependency chain (load these first)."""
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    result = engine.get_dependency_chain(name)
    if result is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)

    if as_json:
        print(json.dumps(result, indent=2))
        return

    console.print(f"[bold]{name}[/bold] dependencies:")
    console.print(f"  direct:     {', '.join(result['direct']) or '(none)'}")
    console.print(f"  full chain: {', '.join(result['chain']) or '(none)'}")
    if result["missing"]:
        console.print(f"  [yellow]missing (not loaded):[/yellow] {', '.join(result['missing'])}")
    if result["has_cycle"]:
        console.print("  [red]⚠ dependency cycle detected[/red]")


def skill_show(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    as_json: bool = typer.Option(False, "--json", help="Emit the skill view as JSON."),
) -> None:
    """Inspect one skill's Pass-2 view without loading the full body.

    Shows the metadata, the dense summary, and a manifest of heavy blocks with
    their token cost (the .og 3-pass model), which is why selective loading saves
    tokens.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())

    node = engine.get_node(name)
    if node is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)

    peeked = engine.peek([name]).get(name, {})
    changelog = engine.get_node_changelog(name) or {}
    available = peeked.get("available_blocks", {})
    result = {
        "name": name,
        "role": node.role,
        "scope": node.scope,
        "version": changelog.get("version", ""),
        "keywords": list(node.keywords),
        "requires": list(node.requires),
        "requires_auth": list(node.requires_auth),
        "dense": peeked.get("dense", ""),
        "warning": peeked.get("warning", ""),
        "available_blocks": available,
        "full_load_tokens": sum(available.values()),
    }

    if as_json:
        print(json.dumps(result, indent=2))
        return

    console.print(f"[bold]{name}[/bold]  [dim]({node.role} · {node.scope})[/dim]")
    if result["version"]:
        console.print(f"  version:   {result['version']}")
    console.print(f"  keywords:  {', '.join(result['keywords']) or '(none)'}")
    console.print(f"  requires:  {', '.join(result['requires']) or '(none)'}")
    if result["requires_auth"]:
        console.print(f"  auth:      {', '.join(result['requires_auth'])}")
    console.print(f"  dense:     {result['dense'] or '(none)'}")
    if result["warning"]:
        console.print(f"  [yellow]warning:   {result['warning']}[/yellow]")
    if available:
        blocks = ", ".join(f"{block} (~{cost} tok)" for block, cost in available.items())
        console.print(f"  blocks:    {blocks}")
        console.print(
            f"  [dim]full load ≈ {result['full_load_tokens']} tokens "
            "(loaded only on demand via load_skill)[/dim]"
        )
    else:
        console.print("  blocks:    [dim](dense-only; no heavy content)[/dim]")


def skill_search(
    query: str = typer.Argument(..., help="Keywords / natural-language query to route on."),
    as_json: bool = typer.Option(False, "--json", help="Emit matches as JSON."),
) -> None:
    """Test Pass-1 routing: which skills match a query by keyword.

    This is the agent's first step, before peek and load, and shows the .og index
    doing O(1) routing.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    matches = sorted(engine.search(query), key=lambda m: m["name"])

    if as_json:
        print(json.dumps({"query": query, "matches": matches}, indent=2))
        return

    if not matches:
        console.print(
            f"[yellow]No skills matched:[/yellow] {query} [dim](try `hachi skill list`)[/dim]"
        )
        return
    console.print(f"[bold]{len(matches)} skill(s)[/bold] matched [cyan]{query}[/cyan]:")
    for match in matches:
        console.print(
            f"  • [bold]{match['name']}[/bold]  [dim]({match['role']})[/dim]  {match['keywords']}"
        )


def skill_changelog(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    as_json: bool = typer.Option(False, "--json", help="Emit the changelog as JSON."),
) -> None:
    """Show a skill's version and ::changelog entries.

    This is the .og delta load: check what changed (a few tokens) without
    re-reading the heavy content.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    result = engine.get_node_changelog(name)
    if result is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)

    if as_json:
        print(json.dumps(result, indent=2))
        return

    version = result.get("version") or "(unversioned)"
    header = f"[bold]{name}[/bold]  v{version}"
    if result.get("updated"):
        header += f"  [dim](updated {result['updated']})[/dim]"
    console.print(header)
    entries = result.get("changelog") or []
    if not entries:
        console.print("  [dim]no changelog entries[/dim]")
        return
    for entry in entries:
        console.print(
            f"  {entry.get('date', '')}  [cyan]{entry.get('action', '')}[/cyan]  "
            f"{entry.get('target', '')}  {entry.get('description', '')}".rstrip()
        )


def register(app: typer.Typer) -> None:
    """Add these commands to ``hachi skill``, in help order."""
    app.command("new")(skill_new)
    app.command("import")(skill_import)
    app.command("list")(skill_list)
    app.command("export")(skill_export)
    app.command("deps")(skill_deps)
    app.command("show")(skill_show)
    app.command("search")(skill_search)
    app.command("changelog")(skill_changelog)
