"""Commands that show and roll back the version history of .og skills."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console

from hachi.core.config import get_hachi_paths

console = Console()


og_app = typer.Typer(help="Manage ObjectGraph (.og) skill version history.")


@og_app.command(name="history")
def og_history_cmd(
    name: str = typer.Argument(..., metavar="NAME", help="Skill name (without .og extension)."),
) -> None:
    """Show the version history of an ObjectGraph skill file.

    Reads from the append-only .og-history sidecar in the skills directory.
    """
    from rich.table import Table

    from hachi.core.skills import list_versions

    skills_dir = get_hachi_paths().skills_dir
    versions = list_versions(name, skills_dir=skills_dir)

    if not versions:
        console.print(f"[yellow]No history found for skill:[/yellow] {name!r}")
        raise typer.Exit(0)

    table = Table(title=f"Version history: {name}", show_header=True, header_style="bold")
    table.add_column("Version", style="cyan", justify="right")
    table.add_column("Timestamp")
    table.add_column("Author")
    table.add_column("Summary")

    for entry in versions:
        table.add_row(
            str(entry.get("version", "?")),
            str(entry.get("timestamp", "")),
            str(entry.get("author", "")),
            str(entry.get("summary", "")),
        )

    console.print(table)


@og_app.command(name="rollback")
def og_rollback_cmd(
    name: str = typer.Argument(..., metavar="NAME", help="Skill name (without .og extension)."),
    version: int = typer.Option(
        ..., "--version", "-v", help="Version number to roll back to.", show_default=False
    ),
) -> None:
    """Roll back an ObjectGraph skill to a previous version.

    Retrieves the snapshot from history, writes it back to the skills
    directory (overwriting the current file), and records the rollback as
    a new history entry so the audit trail is preserved.
    """
    from hachi.core.skills import get_version, record_version

    skills_dir = get_hachi_paths().skills_dir

    # Retrieve the historical snapshot
    content = get_version(name, version, skills_dir=skills_dir)
    if content is None:
        console.print(
            f"[red]Error:[/red] version {version} of skill {name!r} not found in history."
        )
        raise typer.Exit(1)

    # Write the snapshot back to the skills dir (match the naming convention used
    # by upsert_skill: top-level .og for hand-authored, learned/<name>.og for
    # agent-authored).  We write to whichever location already has the file;
    # if neither exists yet, we use the top-level skills dir.
    candidate_paths: list[Path] = []
    if skills_dir.exists():
        candidate_paths = [
            skills_dir / f"{name}.og",
            skills_dir / "learned" / f"{name}.og",
        ]

    target: Path | None = None
    for p in candidate_paths:
        if p.exists():
            target = p
            break

    if target is None:
        # Skill file doesn't exist yet; write to the top-level skills dir
        skills_dir.mkdir(parents=True, exist_ok=True)
        target = skills_dir / f"{name}.og"

    # Atomic write via tempfile + replace to avoid corruption
    import tempfile

    tmp_fd, tmp_path_str = tempfile.mkstemp(
        dir=target.parent, prefix=f".{name}_rollback_", suffix=".og.tmp"
    )
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        tmp_path.replace(target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    # Record the rollback as a new human-authored version
    new_version = record_version(
        name,
        content,
        author="human",
        summary=f"rollback to v{version}",
        skills_dir=skills_dir,
    )

    console.print(
        f"[green]Rolled back[/green] [cyan]{name}[/cyan] to v{version} "
        f"→ written to [dim]{target}[/dim] (recorded as v{new_version})."
    )
