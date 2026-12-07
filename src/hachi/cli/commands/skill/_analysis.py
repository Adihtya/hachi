"""Commands that walk, check, draw, and lint a skill's graph."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.display import EMPTY_VALUE

console = Console()


# Module-level hoisted option to avoid B008 mutable-container annotation warning.
_ASSERT_PARAM_OPTION = typer.Option(
    None, "--param", "-p", help="Parameter value as key=value (repeatable)."
)


def skill_traverse(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    as_json: bool = typer.Option(False, "--json", help="Emit the traverse hints as JSON."),
) -> None:
    """Show a skill's ::traverse hints: priority, entry node, and depth limit.

    Traverse hints guide how the agent navigates the skill graph:
    - priority (high/normal/low): controls ranking in `skill search` results
    - entry: preferred sub-node to load first when this is a subgraph root
    - depth: how many requires edges to follow automatically
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    result = engine.get_traverse_hints(name)
    if result is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)

    if as_json:
        print(json.dumps(result, indent=2))
        return

    hints = result.get("traverse") or {}
    if not hints:
        console.print(f"[dim]{name} has no ::traverse hints.[/dim]")
        return

    console.print(f"[bold]{name}[/bold] traverse hints:")
    _KEY_LABELS = {"priority": "Priority", "entry": "Entry node", "depth": "Max depth"}
    for key, value in hints.items():
        label = _KEY_LABELS.get(key, key)
        console.print(f"  [cyan]{label}:[/cyan] {value}")


def skill_assert(
    name: str = typer.Argument(..., help="Exact skill node name (see `skill list`)."),
    param: list[str] | None = _ASSERT_PARAM_OPTION,
    as_json: bool = typer.Option(False, "--json", help="Emit the assertion report as JSON."),
) -> None:
    """Check a skill's ::assertion preconditions against parameter values.

    The check is deterministic: a bounded comparison grammar over the params you
    supply, with no shell or LLM. Exits non-zero if any assertion fails or needs a value, so it
    works as a CI gate. Supply inputs with --param k=v (repeatable).
    """
    from hachi.core.skills import evaluate_assertions
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    params: dict[str, str] = {}
    for item in param or []:
        if "=" not in item:
            console.print(f"[red]Invalid --param (expected key=value):[/red] {item}")
            raise typer.Exit(2)
        key, value = item.split("=", 1)
        params[key.strip()] = value.strip()

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    node = engine.get_node(name)
    if node is None:
        console.print(f"[red]Skill not found:[/red] {name} [dim](see `hachi skill list`)[/dim]")
        raise typer.Exit(1)

    results = evaluate_assertions(node.assertions, params)
    ok = all(r.status not in ("fail", "unknown") for r in results)
    report = {
        "skill": name,
        "ok": ok,
        "results": [
            {
                "assertion": r.assertion,
                "status": r.status,
                "message": r.message,
                "detail": r.detail,
            }
            for r in results
        ],
    }

    if as_json:
        print(json.dumps(report, indent=2))
        raise typer.Exit(0 if ok else 1)

    if not results:
        console.print(f"[dim]{name} has no ::assertion block.[/dim]")
        return
    status_style = {"pass": "green", "fail": "red", "unknown": "yellow", "manual": "dim"}
    for r in results:
        style = status_style.get(r.status, "white")
        line = f"  [{style}]{r.status.upper():7}[/{style}] {r.message or r.assertion}"
        if r.detail:
            line += f"  [dim]({r.detail})[/dim]"
        console.print(line)
    console.print(f"{name}: {'[green]OK[/green]' if ok else '[red]FAILED[/red]'}")
    raise typer.Exit(0 if ok else 1)


def skill_graph(
    as_json: bool = typer.Option(False, "--json", help="Emit the dependency graph as JSON."),
) -> None:
    """Show the whole-library skill dependency graph (who requires whom).

    Builds an adjacency view across every loaded skill from their typed
    `requires` edges, then flags entry-point roots, missing (referenced but not
    loaded) dependencies, and any dependency cycles. This is the .og
    dependency-aware traversal applied to the whole library.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    graph = engine.get_skill_graph()
    nodes = graph["nodes"]
    roots = graph["roots"]
    missing = graph["missing"]
    cyclic = graph["cyclic"]

    if as_json:
        print(json.dumps(graph, indent=2))
        return

    if not nodes:
        console.print("[dim]No skills loaded.[/dim]")
        return
    console.print(
        f"[bold]Skill dependency graph[/bold]  "
        f"({graph['skill_count']} skills, {graph['edge_count']} edges)"
    )
    for node in nodes:
        arrow = " → " + ", ".join(node["direct"]) if node["direct"] else "  [dim](no deps)[/dim]"
        flag = "  [red]⚠ cycle[/red]" if node["has_cycle"] else ""
        console.print(f"  [bold]{node['name']}[/bold] [dim]({node['role']})[/dim]{arrow}{flag}")
    if roots:
        console.print(f"\n  [cyan]entry-point roots:[/cyan] {', '.join(roots)}")
    if missing:
        console.print(f"  [yellow]missing (referenced, not loaded):[/yellow] {', '.join(missing)}")
    if cyclic:
        console.print(f"  [red]cycles in:[/red] {', '.join(cyclic)}")


def skill_viz(
    fmt: str = typer.Option(
        "mermaid", "--format", "-f", help="Diagram format: mermaid | dot | html."
    ),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Write to this file instead of stdout."
    ),
) -> None:
    """Visualize the skill dependency graph as a diagram.

    `mermaid` renders inline on GitHub/Markdown/Obsidian with no tooling; `dot`
    is Graphviz source (pipe to `dot -Tsvg -o skills.svg`); `html` is a
    self-contained interactive graph (drag/zoom/hover) to open in a browser.
    Nodes are colored by role; roots, cycles, and missing deps are highlighted.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine
    from hachi.og_engine.graph_viz import render_graph

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    graph = engine.get_skill_graph()

    try:
        diagram = render_graph(graph, fmt)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc

    if output is not None:
        out_path = Path(output)
        out_path.write_text(diagram, encoding="utf-8")
        console.print(
            f"[green]Wrote {fmt} diagram[/green] ({graph['skill_count']} skills, "
            f"{graph['edge_count']} edges) → [cyan]{out_path}[/cyan]"
        )
        return
    print(diagram)


def skill_report(
    stale_days: int = typer.Option(
        30, "--stale-days", help="Days of inactivity before a skill is flagged stale."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """Show skill-usage analytics: most-used, never-used, and stale skills.

    Hachi records a use every time the agent calls load_skill, so this report
    shows which skills get used and which are candidates to prune or refine.
    This is the .og self-optimization loop.
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())

    report = engine.get_usage_report()
    stale = engine.get_stale_skills(stale_days=stale_days)
    never_used = [s for s in stale if s["status"] == "never_used"]
    aged = [s for s in stale if s["status"] == "stale"]

    if json_output:
        print(
            json.dumps(
                {"report": report, "stale": aged, "never_used": never_used},
                indent=2,
                default=str,
            )
        )
        return

    if report["total_skills"] == 0:
        console.print("[dim]No skills loaded.[/dim]")
        return

    summary = (
        f"Total: [bold]{report['total_skills']}[/bold]   "
        f"Tracked: [bold]{report['tracked_skills']}[/bold]   "
        f"Stale (>{stale_days}d): [yellow]{report['stale_count']}[/yellow]   "
        f"Never used: [yellow]{report['never_used_count']}[/yellow]"
    )
    console.print(Panel(summary, title="Skill Usage Report", border_style="cyan"))

    top = report.get("top_skills", [])
    if top:
        console.print("[bold]Most used[/bold]")
        for item in top:
            last = item.get("last_used") or EMPTY_VALUE
            console.print(
                f"  [green]{item['use_count']:>4}x[/green]  {item['name']}  [dim]{last}[/dim]"
            )

    if aged:
        console.print(f"\n[bold yellow]Stale (>{stale_days}d inactive)[/bold yellow]")
        for item in sorted(aged, key=lambda s: s.get("days_inactive") or 0, reverse=True):
            console.print(
                f"  [dim]{item['days_inactive']}d ago[/dim]  {item['name']} "
                f"[dim](used {item['use_count']}x)[/dim]"
            )

    if never_used:
        console.print("\n[bold]Never used[/bold] [dim](candidates to prune or promote)[/dim]")
        for item in sorted(never_used, key=lambda s: s["name"]):
            console.print(f"  [dim]-[/dim] {item['name']}")


def skill_lint(
    path: str = typer.Argument(..., help="A .og file or a directory of .og skill files."),
    strict: bool = typer.Option(
        False, "--strict", help="Treat warnings as failures (exit non-zero). Useful in CI."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """Lint .og skill files for structure + token efficiency before shipping them.

    Flags un-routable nodes (missing ::index entry/keywords), missing or oversized
    ::dense blocks, empty nodes, and dangling ::index entries: the conventions the
    3-pass loader and search depend on. Exits non-zero on errors (or any warning with
    --strict), so it can gate community skill packs in CI.
    """
    from hachi.og_engine.engine import lint_og_file

    target = Path(path)
    if not target.exists():
        console.print(f"[red]Not found:[/red] {path}")
        raise typer.Exit(2)

    if target.is_dir():
        files = sorted(target.glob("**/*.og"))
    else:
        files = [target]
    if not files:
        console.print("[yellow]No .og files found.[/yellow]")
        return

    reports = [lint_og_file(f) for f in files]

    total_errors = sum(r["summary"]["errors"] for r in reports)
    total_warnings = sum(r["summary"]["warnings"] for r in reports)

    if json_output:
        print(json.dumps({"reports": reports}, indent=2, default=str))
    else:
        _level_style = {"error": "red", "warning": "yellow", "info": "dim"}
        for report in reports:
            name = Path(report["file"]).name
            count = report["node_count"]
            if not report["issues"]:
                console.print(f"[green]OK[/green] {name} [dim]({count} node(s))[/dim]")
                continue
            verdict = "[red]FAIL[/red]" if not report["ok"] else "[yellow]WARN[/yellow]"
            console.print(f"{verdict} {name} [dim]({count} node(s))[/dim]")
            for issue in report["issues"]:
                color = _level_style.get(issue["level"], "white")
                console.print(
                    f"  [{color}]{issue['level']:<7}[/{color}] "
                    f"[bold]{issue['node']}[/bold] [dim]{issue['code']}[/dim]: {issue['message']}"
                )
        console.print(
            f"\n[bold]{len(files)} file(s)[/bold]  "
            f"[red]{total_errors} error(s)[/red]  "
            f"[yellow]{total_warnings} warning(s)[/yellow]"
        )

    failed = total_errors > 0 or (strict and total_warnings > 0)
    if failed:
        raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    """Add these commands to ``hachi skill``, in help order."""
    app.command("traverse")(skill_traverse)
    app.command("assert")(skill_assert)
    app.command("graph")(skill_graph)
    app.command("viz")(skill_viz)
    app.command("report")(skill_report)
    app.command("lint")(skill_lint)
