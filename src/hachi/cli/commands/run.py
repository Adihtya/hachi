"""Commands that start the assistant: one task, the cockpit, or the Rich REPL."""

from __future__ import annotations

import sys

import typer
from rich.console import Console

from hachi.cli.launch import _launch_assistant, _run_once, _run_repl

console = Console()


def run(
    prompt: str | None = typer.Argument(
        None,
        help="One-shot task text. With this (or --once) Hachi runs a single turn, "
        "prints the reply, and exits without opening the TUI. Quote multi-word prompts.",
    ),
    once: bool = typer.Option(
        False,
        "--once",
        help="Run a single turn and exit instead of opening the TUI. Reads the "
        "prompt from the argument, or from stdin when piped.",
    ),
    repl: bool = typer.Option(
        False,
        "--repl",
        help="Launch the legacy Rich REPL instead of the Textual TUI.",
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
) -> None:
    """Start Hachi.

    Default: Textual TUI.
    One-shot: ``hachi run --once "your task"`` (or pipe a prompt via stdin) runs a
    single turn, prints the reply, and exits without the TUI. Useful in scripts and CI.
    Fallback: pass --repl for the legacy terminal REPL.
    """
    # --resume / --continue are no-argument session pickers; a stray token after
    # them (e.g. the old `hachi run --resume <id>` form) now binds to `prompt`, so
    # reject that combination explicitly instead of silently running a one-shot.
    if (resume or continue_latest) and prompt is not None:
        console.print(
            "[bold red]Error:[/] --resume/--continue take no argument. Use them "
            'alone to pick a session, or `hachi run --once "your task"` for a '
            "one-shot run."
        )
        raise typer.Exit(2)

    # One-shot: an explicit --once, or any positional prompt, means "single turn,
    # no TUI". --once with no argument reads the prompt from stdin when piped.
    if once or prompt is not None:
        text = (prompt or "").strip()
        if not text and once and not sys.stdin.isatty():
            text = sys.stdin.read().strip()
        if not text:
            console.print(
                "[bold red]Error:[/] one-shot mode needs a prompt. Pass it as an "
                'argument (hachi run --once "your task") or pipe it via stdin.'
            )
            raise typer.Exit(2)
        _run_once(text)
        return

    _launch_assistant(repl=repl, resume=resume, continue_latest=continue_latest)


def cockpit(
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        envvar="HACHI_GATEWAY_URL",
        help="Gateway base URL (e.g. http://127.0.0.1:8787). "
        "Falls back to $HACHI_GATEWAY_URL; omit for offline placeholder mode.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HACHI_GATEWAY_TOKEN",
        help="Bearer token for the gateway. Falls back to $HACHI_GATEWAY_TOKEN.",
    ),
) -> None:
    """Launch the Hachi Cockpit, the REST-only terminal UI.

    Talks to a running ``hachi gateway`` over HTTP when ``--base-url`` (or
    ``$HACHI_GATEWAY_URL``) is set; otherwise renders representative placeholder
    data so the surface is always demonstrable. For an interactive agent chat
    session, use ``hachi run`` (live chat streaming is not yet wired here).
    """
    # Lazy import: the cockpit is a self-contained REST-only surface and must not
    # pull the in-process agent stack into CLI startup.
    from hachi.tui.cockpit.app import CockpitApp

    CockpitApp(base_url=base_url, token=token).run()


def run_repl_command() -> None:
    """Launch the compatibility Rich REPL explicitly."""
    _run_repl()


def register(app: typer.Typer) -> None:
    """Add the run commands to the CLI app."""
    app.command()(run)
    app.command("cockpit")(cockpit)
    app.command("run-repl")(run_repl_command)
