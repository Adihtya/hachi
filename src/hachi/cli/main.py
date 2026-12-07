"""Hachi CLI entry point.

Provides the terminal interface for talking to the Hachi agent.
Uses Rich to render each step of a turn, including every tool call and its result.

Commands:
    hachi run          Start the interactive agent session.
    hachi onboard      Initialize the workspace.
    hachi permissions  View or reconfigure device permissions.
"""

import os
import sys
from pathlib import Path

import typer
from rich.console import Console

from hachi.cli.commands.backup import register as register_backup_commands
from hachi.cli.commands.channel import channel_app
from hachi.cli.commands.config import register as register_config_commands
from hachi.cli.commands.credentials import keys_app
from hachi.cli.commands.credentials import register as register_credentials_commands
from hachi.cli.commands.daemon import daemon_app
from hachi.cli.commands.diagnostics import register as register_diagnostics_commands
from hachi.cli.commands.eval import eval_app
from hachi.cli.commands.gateway import register as register_gateway_commands
from hachi.cli.commands.jobs import jobs_app
from hachi.cli.commands.mcp import mcp_app
from hachi.cli.commands.memoir import register as register_memoir_commands
from hachi.cli.commands.memory import memory_app
from hachi.cli.commands.og import og_app
from hachi.cli.commands.onboarding import register as register_onboarding_commands
from hachi.cli.commands.onboarding import register_setup
from hachi.cli.commands.pack import ogpack_app
from hachi.cli.commands.providers import register as register_providers_commands
from hachi.cli.commands.run import register as register_run_commands
from hachi.cli.commands.schedule import schedule_app
from hachi.cli.commands.session import session_app
from hachi.cli.commands.skill import skill_app
from hachi.cli.launch import _launch_assistant
from hachi.core.config import read_env

app = typer.Typer(
    help="Hachi - The Autonomous Agent Engine powered by ObjectGraph",
    no_args_is_help=False,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(schedule_app, name="schedule")
app.add_typer(channel_app, name="channel")
app.add_typer(skill_app, name="skill")
app.add_typer(mcp_app, name="mcp")
app.add_typer(memory_app, name="memory")
app.add_typer(session_app, name="session")
app.add_typer(daemon_app, name="daemon")
app.add_typer(ogpack_app, name="pack")
app.add_typer(jobs_app, name="jobs")
app.add_typer(eval_app, name="eval")

# Registered here, so the keys and og groups keep their place in --help.
app.add_typer(keys_app, name="keys")
app.add_typer(og_app, name="og")

# On Windows the default console encoding is often cp1252, which cannot represent
# Unicode arrows/dashes used throughout CLI output.  Reconfigure stdout/stderr to
# UTF-8 with replacement characters so output degrades gracefully instead of raising
# UnicodeEncodeError.  The reconfigure() call is a no-op on Python builds where the
# stream doesn't support it (e.g. when stdout is not a TextIOWrapper).
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_dotenv_into_environ(dotenv_path: Path) -> None:
    """Merge a .env file into os.environ (existing vars are NOT overwritten).

    This makes SMTP, Telegram, and Slack credentials set in .env visible to
    every tool that reads os.environ directly, in addition to the provider API-key
    path in core/llm/_client.py, which has its own .env fallback.

    Set ``HACHI_DISABLE_DOTENV_AUTOLOAD=1`` to skip the merge entirely. The pytest
    harness sets this in ``tests/conftest.py`` so the suite never pulls the
    developer's real provider keys into the process. Loading them flipped
    import-time skipif guards on live-gateway tests (flaky, order-dependent) and
    leaked real secrets into the test process.
    """
    if read_env("HACHI_DISABLE_DOTENV_AUTOLOAD", "").strip() == "1":
        return
    if not dotenv_path.exists():
        return
    try:
        for line in dotenv_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:  # standard: ignore[env] .env load (BB-2)
                os.environ[key] = value  # standard: ignore[env] .env load (BB-2)
    except Exception:
        pass  # .env parse errors must never abort the CLI


_load_dotenv_into_environ(Path.cwd() / ".env")
# Also merge the user config-dir .env. That is where `hachi setup` persists API keys and
# OAuth client ids. Without this, a credential configured via the wizard was written to disk
# but never loaded on the next run (the loader only read cwd/.env), so Google and other
# integrations reported "not configured" despite being set. cwd/.env above wins on conflicts.
try:
    from hachi.core.config import get_hachi_paths as _get_hachi_paths

    _load_dotenv_into_environ(_get_hachi_paths().config_dir / ".env")
except Exception:
    pass  # path resolution must never abort the CLI

console = Console()


def _resolve_version() -> str:
    """Best-effort package version for ``--version`` (falls back to a literal)."""
    try:
        from importlib.metadata import version

        return version("hachi-og")
    except Exception:
        return "0.1.0"


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"hachi {_resolve_version()}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(  # noqa: ARG001 - consumed eagerly by the callback
        False,
        "--version",
        "-v",
        help="Show the Hachi version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "-r",
        help="Pick a past session to resume (full context reload).",
    ),
    continue_latest: bool = typer.Option(
        False,
        "--continue",
        "-c",
        help="Resume the most recent session.",
    ),
    repl: bool = typer.Option(
        False,
        "--repl",
        help="Launch the legacy Rich REPL instead of the Textual TUI.",
    ),
) -> None:
    """Hachi, your autonomous personal assistant.

    Run `hachi` with no command to start the assistant. Use a subcommand
    (run, setup, doctor, skill, ...) for everything else; `hachi -h` lists them.
    """
    if ctx.invoked_subcommand is not None:
        return
    _launch_assistant(repl=repl, resume=resume, continue_latest=continue_latest)


# `hachi --help` lists commands in the order they are registered.
register_onboarding_commands(app)
register_run_commands(app)
register_gateway_commands(app)
register_setup(app)
register_config_commands(app)
register_providers_commands(app)
register_diagnostics_commands(app)
register_memoir_commands(app)
register_credentials_commands(app)
register_backup_commands(app)


if __name__ == "__main__":
    app()
