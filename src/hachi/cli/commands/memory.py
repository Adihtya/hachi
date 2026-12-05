"""Memory command group: inspect and manage the agent's long-term memory.

Each command opens the backend ``[memory]`` configures, as a session does: the
ChromaDB vault, or the ``.og`` memory files on ``sqlite`` and ``fts5_only``.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING

import typer
from rich.console import Console

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.memory import MemoryProvider, Profile

console = Console()

memory_app = typer.Typer(help="Inspect and manage the agent's long-term memory.")

_PROFILES: dict[str, Profile] = {"user": "user", "agent": "agent"}


def _open_memory() -> MemoryProvider:
    """Open the configured memory backend (BB-152)."""
    from hachi.core.config_loader import load_effective_config
    from hachi.core.memory import open_memory

    return open_memory(load_effective_config().memory)


@memory_app.command("search")
def memory_search(
    query: str = typer.Argument(..., help="Natural-language query to search memory for."),
    top_k: int = typer.Option(5, "--top-k", "-k", help="Max number of results."),
    profile: bool = typer.Option(
        False, "--profile", help="Search the user_profile collection instead of core memory."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit results as JSON."),
) -> None:
    """Search long-term memory from the terminal.

    Searches the workspace facts by default (what the agent has learned about the
    workspace); --profile searches the bounded user profile (identity/prefs).
    """
    memory = _open_memory()
    rows = memory.search_profile(query, top_k) if profile else memory.search(query, top_k)
    scope = "user profile" if profile else "core memory"

    if as_json:
        print(json.dumps({"query": query, "scope": scope, "results": rows}, indent=2))
        return

    if not rows:
        console.print(f"[dim]No {scope} facts matched:[/dim] {query}")
        return
    console.print(f"[bold]{len(rows)}[/bold] {scope} match(es) for [cyan]{query}[/cyan]:")
    for row in rows:
        ts = row.get("timestamp", "")
        category = row.get("category", "")
        console.print(
            f"  [dim]{ts}[/dim] [magenta]{category}[/magenta]  {row.get('raw_content', '')}"
        )


@memory_app.command("stats")
def memory_stats(
    as_json: bool = typer.Option(False, "--json", help="Emit counts as JSON."),
) -> None:
    """Show how many facts, profile entries, delegations, and blocked writes are stored."""
    stats = dataclasses.asdict(_open_memory().count_memory())

    if as_json:
        print(json.dumps(stats, indent=2))
        return

    console.print("[bold]Memory[/bold]")
    for name, count in stats.items():
        console.print(f"  {name:<16} [cyan]{count}[/cyan]")


@memory_app.command("add")
def memory_add(
    text: str = typer.Argument(..., help="Fact text to store."),
    to: str = typer.Option(
        "core",
        "--to",
        help="Collection to write to: core | user | agent",
    ),
    category: str = typer.Option(
        "",
        "--category",
        "-c",
        help=(
            "Category tag (core default: workspace_state; "
            "user default: preference; agent default: directive)."
        ),
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Add a fact directly to long-term memory.

    Examples::

        hachi memory add "The project uses PostgreSQL 15."
        hachi memory add "User prefers dark mode." --to user
        hachi memory add "Always cite sources." --to agent --category directive
    """
    defaults = {"core": "workspace_state", "user": "preference", "agent": "directive"}
    if to not in defaults:
        console.print(f"[red]Unknown collection:[/red] {to!r}. Choose core, user, or agent.")
        raise typer.Exit(1)

    cat = category or defaults[to]
    memory = _open_memory()
    try:
        if to == "core":
            fact_id = memory.upsert(text, cat)
        else:
            fact_id = memory.save_profile_fact(_PROFILES[to], text, cat)
    except (HachiError, OSError) as exc:
        console.print(f"[red]Couldn't save the fact:[/red] {exc}")
        raise typer.Exit(1) from exc

    if as_json:
        print(json.dumps({"id": fact_id, "collection": to, "category": cat}))
        return

    if fact_id.startswith("BLOCKED:"):
        console.print(f"[red]Blocked by memory guard:[/red] {fact_id}")
        raise typer.Exit(1)
    if fact_id == "LIMIT_REACHED":
        console.print(
            "[yellow]User profile is full.[/yellow] Remove facts with "
            "`hachi memory forget` before adding more."
        )
        raise typer.Exit(1)

    console.print(f"[green]Stored[/green] [dim]({to}/{cat})[/dim]  {fact_id[:16]}…")


@memory_app.command("forget")
def memory_forget(
    fact_id: str = typer.Argument(..., help="Fact ID returned by `memory search` or `memory add`."),
    from_: str = typer.Option(
        "core",
        "--from",
        help="Collection to delete from: core | user | agent",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Delete a fact from long-term memory by its ID.

    Run `hachi memory search <query>` to find the ID shown on each result.
    """
    if from_ not in {"core", *_PROFILES}:
        console.print(f"[red]Unknown collection:[/red] {from_!r}. Choose core, user, or agent.")
        raise typer.Exit(1)

    memory = _open_memory()
    if from_ == "core":
        ok = memory.delete(fact_id)
    else:
        ok = memory.delete_profile_fact(_PROFILES[from_], fact_id)

    if as_json:
        print(json.dumps({"deleted": ok, "id": fact_id, "collection": from_}))
        return

    if ok:
        console.print(f"[green]Deleted[/green] {fact_id[:16]}… from [dim]{from_}[/dim]")
    else:
        console.print(f"[yellow]Not found:[/yellow] {fact_id!r} in {from_} collection.")
        raise typer.Exit(1)


@memory_app.command("import")
def memory_import(
    file: str = typer.Argument(..., help="Path to the exported conversation file (JSON)."),
    format: str = typer.Option(
        "auto",
        "--format",
        "-f",
        help="Export format: chatgpt | gemini | hermes | auto (default: auto-detect).",
    ),
    no_memory: bool = typer.Option(
        False,
        "--no-memory",
        help="Skip writing summary facts to long-term memory (sessions are still imported).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse and report what would be imported without writing anything.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Import conversation history from a ChatGPT, Gemini, or Hermes export file.

    After export, run:

    \b
    ChatGPT: download conversations.json from chatgpt.com > Settings > Data exports
    Gemini:  Google Takeout > Gemini > conversations.json
    Hermes:  any JSON file containing [{role, content}] turns

    Each conversation becomes a searchable session (visible in `hachi session list`)
    and a summary fact in long-term memory for semantic retrieval.
    """  # noqa: D301 (Click reads the backspace line as: keep the next lines as written)
    from pathlib import Path

    from hachi.core.memory import ImportResult, ingest, parse_file
    from hachi.core.session_store import SessionStore

    path = Path(file)
    if not path.exists():
        console.print(f"[red]File not found:[/red] {file}")
        raise typer.Exit(1)

    try:
        conversations, detected_format = parse_file(path, format=format)
    except (ValueError, json.JSONDecodeError) as exc:
        console.print(f"[red]Parse error:[/red] {exc}")
        raise typer.Exit(1) from exc

    if dry_run:
        result = ImportResult(
            format_detected=detected_format,
            conversations_parsed=len(conversations),
            sessions_created=0,
            memory_facts_added=0,
            skipped=sum(1 for c in conversations if not c.turns),
        )
        if as_json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "format": detected_format,
                        "conversations_found": result.conversations_parsed,
                        "would_import": result.conversations_parsed - result.skipped,
                        "skipped_empty": result.skipped,
                    }
                )
            )
        else:
            console.print(
                f"[cyan]Dry run[/cyan]. Detected format: [bold]{detected_format}[/bold]\n"
                f"  Found {result.conversations_parsed} conversation(s), "
                f"{result.skipped} empty (would skip).\n"
                f"  Would create {result.conversations_parsed - result.skipped} session(s) "
                f"and memory facts."
            )
        return

    store = SessionStore()
    memory = None if no_memory else _open_memory()
    try:
        result = ingest(conversations, store, memory, model_label=f"import:{detected_format}")
    finally:
        store.shutdown()

    result.format_detected = detected_format

    if as_json:
        print(
            json.dumps(
                {
                    "format": result.format_detected,
                    "conversations_parsed": result.conversations_parsed,
                    "sessions_created": result.sessions_created,
                    "memory_facts_added": result.memory_facts_added,
                    "skipped": result.skipped,
                }
            )
        )
        return

    console.print(
        f"[green]Import complete[/green]. Format: [bold]{result.format_detected}[/bold]\n"
        f"  Parsed:  {result.conversations_parsed} conversation(s)\n"
        f"  Created: {result.sessions_created} session(s)\n"
        f"  Memory:  {result.memory_facts_added} fact(s) added\n"
        f"  Skipped: {result.skipped} empty conversation(s)"
    )


@memory_app.command("migrate-files")
def memory_migrate_files(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be written without writing."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Copy the ChromaDB vault to the memory files, which then become the primary store.

    Facts, profiles, and past-session episodes go to the ``.og`` memory files, and the
    blocked writes and the delegation log to the memory records.  Whatever an earlier
    run copied is skipped.

    After running, set ``memory.backend = "sqlite"`` (or ``"fts5_only"``) in your
    config to stop using ChromaDB.
    """
    from hachi.core.memory import MemoryRecords, MemoryVault, chroma_to_files
    from hachi.core.paths import get_hachi_paths

    paths = get_hachi_paths()
    try:
        vault = MemoryVault(brain_dir=str(paths.data_dir))
    except Exception as exc:
        console.print(f"[red]Could not open Chroma vault: {exc}[/red]")
        raise typer.Exit(1) from exc

    # A dry run counts the records without creating their store.
    records = None if dry_run else MemoryRecords(paths.memory_records_db)
    try:
        result = chroma_to_files(vault, paths.memory_dir, dry_run=dry_run, records=records)
    finally:
        vault.close()

    if as_json:
        print(
            json.dumps(
                {
                    "exported": result.exported,
                    "recorded": result.recorded,
                    "skipped_existing": result.skipped_existing,
                    "errors": result.errors,
                    "output_files": result.output_files,
                    "legacy_files": result.legacy_files,
                    "legacy_moved_to": result.legacy_moved_to,
                    "dry_run": dry_run,
                }
            )
        )
        return

    prefix = "[dim](dry run)[/dim] " if dry_run else ""
    console.print(
        f"{prefix}[green]Migration complete[/green]\n"
        f"  Exported:  {result.exported} fact(s)\n"
        f"  Recorded:  {result.recorded} blocked write(s) and delegation(s)\n"
        f"  Skipped:   {result.skipped_existing} already copied\n"
        f"  Errors:    {result.errors}\n"
        f"  Files:     {', '.join(result.output_files) or 'none'}"
    )
    if result.legacy_moved_to:
        console.print(
            "\n[yellow]An earlier version of this command left files in the memory folder, "
            "where recall searched them; journal/quarantine.og held writes the memory guard "
            f"blocked. They're moved to {result.legacy_moved_to}.[/yellow]"
        )
    elif result.legacy_files:
        console.print(
            "\n[yellow]A real run moves these files an earlier version left out of the "
            "memory folder:[/yellow]\n  " + "\n  ".join(result.legacy_files)
        )
    if not dry_run and result.exported > 0:
        console.print(
            '\n[dim]If your config sets [bold]memory.backend = "chroma"[/bold], remove it '
            "to use the memory files, which sqlite, the default, searches.[/dim]"
        )
