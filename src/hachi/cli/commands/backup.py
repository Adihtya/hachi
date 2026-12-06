"""Commands that back up and restore the session database, memory files, and config."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.config import get_hachi_paths
from hachi.core.memory import MEMORY_FOLDER, RECORDS_FILE, back_up_memory
from hachi.core.sessions import SessionStore

console = Console()


_INCOMPLETE_BACKUP = ".incomplete"


def backup(
    dest: Path = typer.Option(  # noqa: B008
        None,
        "--dest",
        help=(
            "Parent directory for the backup. Defaults to a 'backups' sub-dir of the Hachi"
            " state dir."
        ),
        show_default=False,
    ),
) -> None:
    """Create a timestamped backup of session history and long-term memory.

    Backs up (1) the sessions SQLite database via an online hot-backup, (2) the
    memory files and the memory records, and (3) the config-dir files
    ``settings.toml`` and ``device-permissions.og`` (non-secret config only).

    Secrets (.env files) are intentionally excluded because they contain credentials
    that should be managed through your secret manager, not copied into backup dirs.

    The backup is written to a timestamped sub-directory:
        <dest>/hachi-backup-<YYYYMMDD-HHMMSS>/
    """
    import shutil
    from datetime import datetime

    paths = get_hachi_paths()

    # Resolve destination directory: default to <state_dir>/backups/
    if dest is None:
        dest = paths.state_dir / "backups"

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = dest / f"hachi-backup-{timestamp}"

    try:
        backup_dir.mkdir(parents=True, exist_ok=False)
        incomplete_marker = backup_dir / _INCOMPLETE_BACKUP
        incomplete_marker.touch()
    except FileExistsError:
        console.print(f"[red]Backup directory already exists: {backup_dir}[/red]")
        raise typer.Exit(1) from None
    except OSError as exc:
        console.print(f"[red]Cannot create backup directory {backup_dir}: {exc}[/red]")
        raise typer.Exit(1) from exc

    manifest: list[str] = []
    errors: list[str] = []

    # 1. Sessions database (online hot backup, safe while the gateway is running).
    sessions_src = paths.sessions_db
    sessions_dest = backup_dir / "sessions.db"
    if sessions_src.exists():
        try:
            store = SessionStore(db_path=str(sessions_src))
            try:
                store.backup(sessions_dest)
            finally:
                store.shutdown()
            manifest.append(f"  sessions.db  ({sessions_src})")
        except Exception as exc:
            errors.append(f"sessions.db: {exc}")
    else:
        manifest.append("  sessions.db  (skipped: not yet created)")

    # 2. The memory files and the memory records; the index is rebuilt from the files.
    try:
        manifest += back_up_memory(paths, backup_dir)
    except Exception as exc:
        errors.append(f"memory: {exc}")

    # 3. Config files (non-secret): settings.toml + device-permissions.og
    for config_file in (paths.global_config_toml, paths.permissions_file):
        if config_file.exists():
            try:
                shutil.copy2(str(config_file), str(backup_dir / config_file.name))
                manifest.append(f"  {config_file.name}  ({config_file})")
            except Exception as exc:
                errors.append(f"{config_file.name}: {exc}")

    # Secrets are explicitly excluded; note it in the output.
    manifest.append("  .env files   (excluded: they contain secrets; manage separately)")

    if errors:
        console.print(f"[yellow]Incomplete backup:[/yellow] {backup_dir}")
        for err in errors:
            console.print(f"  [red]ERROR:[/red] {err}")
        raise typer.Exit(1)

    try:
        incomplete_marker.unlink()
    except OSError as exc:
        console.print(f"[red]Cannot finalize backup {backup_dir}: {exc}[/red]")
        raise typer.Exit(1) from exc

    console.print(
        Panel(
            f"[bold green]Backup created:[/bold green] {backup_dir}\n\n"
            "Contents:\n" + "\n".join(manifest),
            title="hachi backup",
            border_style="green",
        )
    )


def _restore_file(source: Path, destination: Path) -> None:
    """Install *source* at *destination* atomically, leaving the live file intact on failure.

    ``shutil.copy2`` writes straight onto the destination, so a copy that fails part
    way through truncates whatever was there. For ``sessions.db`` that leaves a
    corrupt SQLite database, so the restore destroys the history it was meant to
    protect (BB-112 / #190).

    Write beside the destination and rename instead: ``os.replace`` is atomic on both
    POSIX and Windows, so a reader only ever sees the old bytes or the new ones, never
    a half-written mixture. The temp file lives in the destination's own directory so
    the rename stays within one filesystem.
    """
    import shutil
    from tempfile import mkstemp

    from hachi.core.storage import file_lock

    destination.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(destination):
        # mkstemp only reserves a unique name in the same directory; the descriptor is
        # closed immediately because copyfile re-opens the path.
        fd, tmp_name = mkstemp(prefix=f".{destination.name}.restore-", dir=destination.parent)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copyfile(source, tmp)
            shutil.copystat(source, tmp)
            # Flush to disk before publishing so a crash cannot leave a rename that
            # points at unwritten data. Opened for append (not truncation) so fsync
            # works on Windows too.
            with tmp.open("ab") as fh:
                os.fsync(fh.fileno())
            tmp.replace(destination)
        except BaseException:
            # BaseException is deliberate: KeyboardInterrupt/SystemExit must still
            # drop the staged temp file rather than leave junk beside live data.
            tmp.unlink(missing_ok=True)
            raise


def _restore_folder(source: Path, destination: Path) -> None:
    """Copy before moving the live folder, and put it back if publishing fails."""
    import shutil
    from tempfile import mkdtemp

    from hachi.core.storage import file_lock

    with file_lock(destination):
        staging_dir = Path(mkdtemp(prefix=f".{destination.name}-restore-", dir=destination.parent))
        staged = staging_dir / "new"
        previous = staging_dir / "previous"
        published = False
        try:
            shutil.copytree(source, staged)
            try:
                if destination.exists():
                    destination.replace(previous)
                staged.replace(destination)
                published = True
            # Catch interrupts too so the previous folder is restored before control exits.
            except BaseException:
                if previous.exists() and not destination.exists():
                    try:
                        previous.replace(destination)
                    except OSError as exc:
                        raise OSError(
                            f"Could not put back the previous folder at {previous}"
                        ) from exc
                raise
        finally:
            if published or not previous.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)


def _restore_memory(src: Path, memory_dir: Path, records_db: Path) -> tuple[list[str], list[str]]:
    """Put back the memory folder and the memory records from the backup at *src*.

    Returns:
        The lines saying what was restored or skipped, and the errors.
    """
    restored: list[str] = []
    errors: list[str] = []
    for name, dest, put_back in (
        (MEMORY_FOLDER, memory_dir, _restore_folder),
        (RECORDS_FILE, records_db, _restore_file),
    ):
        if not (src / name).exists():
            restored.append(f"  {name}  (skipped: not in backup)")
            continue
        try:
            put_back(src / name, dest)
            restored.append(f"  {name}  → {dest}")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return restored, errors


def restore(
    src: Path = typer.Argument(  # noqa: B008
        ...,
        help="Path to a backup directory created by `hachi backup`.",
    ),
    yes: bool = typer.Option(  # noqa: B008
        False,
        "--yes",
        "-y",
        help="Skip the confirmation prompt (required for non-interactive / CI use).",
    ),
) -> None:
    """Restore session history and long-term memory from a backup directory.

    WARNING: This operation overwrites live data.  The current sessions database,
    memory files, and memory records will be replaced with the contents of the
    backup.  Any data created after the backup was taken will be lost.

    Requires ``--yes`` or interactive confirmation to proceed.

    Stop the gateway before restoring, so no session writes the memory files while
    they are replaced; the memory index is rebuilt from the restored files.
    """
    paths = get_hachi_paths()
    src = Path(src)

    if not src.exists() or not src.is_dir():
        console.print(f"[red]Source backup directory not found: {src}[/red]")
        raise typer.Exit(1)
    if (src / _INCOMPLETE_BACKUP).exists():
        console.print(f"[red]Backup is incomplete: {src}[/red]")
        raise typer.Exit(1)

    # Guard: require explicit confirmation before overwriting live data.
    if not yes:
        confirm = typer.confirm(
            f"This will overwrite your live Hachi data with the backup at:\n  {src}\nContinue?",
            default=False,
        )
        if not confirm:
            console.print("[yellow]Restore cancelled.[/yellow]")
            raise typer.Exit(0)

    restored: list[str] = []
    errors: list[str] = []

    # 1. Sessions database.
    sessions_src = src / "sessions.db"
    sessions_dest = paths.sessions_db
    if sessions_src.exists():
        try:
            _restore_file(sessions_src, sessions_dest)
            restored.append(f"  sessions.db  → {sessions_dest}")
        except Exception as exc:
            errors.append(f"sessions.db: {exc}")
    else:
        restored.append("  sessions.db  (skipped: not in backup)")

    # 2. The memory files and the memory records.
    memory_restored, memory_errors = _restore_memory(src, paths.memory_dir, paths.memory_records_db)
    restored += memory_restored
    errors += memory_errors

    # 3. Config files (non-secret).
    for config_name in ("settings.toml", "device-permissions.og"):
        config_src = src / config_name
        config_dest = paths.config_dir / config_name
        if config_src.exists():
            try:
                _restore_file(config_src, config_dest)
                restored.append(f"  {config_name}  → {config_dest}")
            except Exception as exc:
                errors.append(f"{config_name}: {exc}")

    if errors:
        console.print("[yellow]Restore completed with errors:[/yellow]")
        for err in errors:
            console.print(f"  [red]ERROR:[/red] {err}")
        raise typer.Exit(1)

    console.print(
        Panel(
            "[bold green]Restore complete.[/bold green]\n\nRestored:\n" + "\n".join(restored),
            title="hachi restore",
            border_style="green",
        )
    )


def register(app: typer.Typer) -> None:
    """Add the backup commands to the CLI app."""
    app.command("backup")(backup)
    app.command("restore")(restore)
