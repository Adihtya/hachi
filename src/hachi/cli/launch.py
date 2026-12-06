"""Start an agent session in the terminal: the Textual TUI, the Rich REPL, or one task."""

from __future__ import annotations

import json
import logging
from typing import Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.rule import Rule

from hachi.cli.first_run import _apply_quick_setup_if_needed, _pre_flight_check
from hachi.cli.gateway_server import _resolve_gateway_auth_token, _start_gateway_server
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.gateway.workspace import ensure_device_permissions, ensure_workspace

console = Console()


def _render_event(event_type: str, data: dict[str, Any]) -> None:
    """Render each significant action of a turn in the terminal as it happens.

    The ExecutionLoop calls this for every event.
    """
    if event_type in ("thinking", "thinking.step"):
        iteration = data.get("iteration", "?")
        console.print(Rule(f"[dim]Step {iteration}[/dim]", style="dim"))

    elif event_type in ("tool_call", "tool.call.started"):
        tool_name = data.get("name", "unknown")
        tool_input = data.get("input", {})

        # Format the input nicely
        input_display = json.dumps(tool_input, indent=2, default=str)
        if len(input_display) > 300:
            input_display = input_display[:300] + "\n  ..."

        console.print(
            Panel(
                f"[bold yellow]{tool_name}[/bold yellow]\n[dim]{input_display}[/dim]",
                title="[bold cyan]Tool Call[/bold cyan]",
                border_style="cyan",
                padding=(0, 1),
            )
        )

    elif event_type in ("tool_result", "tool.call.completed"):
        tool_name = data.get("name", "unknown")
        result = data.get("result", data.get("result_preview", ""))

        # Truncate long results for display
        if len(result) > 400:
            display_result = result[:400] + "\n..."
        else:
            display_result = result

        console.print(
            Panel(
                f"[dim]{display_result}[/dim]",
                title=f"[bold green]Result: {tool_name}[/bold green]",
                border_style="green",
                padding=(0, 1),
            )
        )

    elif event_type in ("text_chunk", "text.stream.delta"):
        # Intermediate text from the model (before it decides on a tool call)
        text = data.get("text", "")
        if text.strip():
            console.print(f"  [dim italic]{text[:200]}[/dim italic]")

    elif event_type in ("compaction", "memory.compaction"):
        old_skill = data.get("old_skill", "none")
        new_skill = data.get("new_skill", "unknown")
        console.print(
            Panel(
                f"[bold]Context switch detected[/bold]\n"
                f"[dim]{old_skill}[/dim] -> [bold cyan]{new_skill}[/bold cyan]\n"
                f"[dim]Previous task context compacted to save tokens.[/dim]",
                title="[bold yellow]Memory Compaction[/bold yellow]",
                border_style="yellow",
                padding=(0, 1),
            )
        )

    elif event_type == "boot.progress":
        idx = data.get("index", "?")
        total = data.get("total", "?")
        message = data.get("message", "Booting")
        console.print(f"[dim]Boot {idx}/{total}: {message}[/dim]")

    elif event_type == "boot.complete":
        console.print("[green]Runtime boot complete.[/green]")

    elif event_type == "permission.decided":
        decision = data.get("decision", "unknown")
        tool = data.get("tool", "unknown")
        console.print(f"[bold]Permission {decision}[/bold] for {tool}")

    elif event_type == "subagent.started":
        console.print(f"[cyan]Sub-agent started:[/cyan] {data.get('role', 'unknown')}")

    elif event_type == "subagent.completed":
        console.print(
            f"[cyan]Sub-agent completed:[/cyan] {data.get('role', 'unknown')} "
            f"({data.get('status', 'unknown')})"
        )


def _run_repl() -> None:
    """Start the compatibility Rich REPL agent session."""
    ensure_workspace()
    _apply_quick_setup_if_needed()

    # Ensure device permissions exist (runs wizard on first launch)
    ensure_device_permissions(console)

    console.print("[dim]Booting Hachi...[/dim]")

    try:
        agent: AgentSession = boot_agent(on_event=_render_event)
    except Exception as e:
        console.print(f"\n[bold red]Failed to boot agent:[/] {e}")
        console.print(
            "[yellow]Hint: Make sure your ANTHROPIC_API_KEY environment variable is set.[/yellow]"
        )
        raise typer.Exit(1) from None

    # Boot banner with permission tier
    skill_count = agent.skill_engine.node_count
    perm_summary = agent.permission_gate.summary

    console.print(
        Panel(
            f"[bold magenta]Hachi is online.[/bold magenta]\n"
            f"Skills loaded: [cyan]{skill_count}[/cyan] | {perm_summary}\n"
            f"Type [bold]'exit'[/bold] or [bold]'quit'[/bold] to terminate.",
            border_style="magenta",
        )
    )

    while True:
        try:
            user_input = Prompt.ask("\n[bold cyan]You[/bold cyan]")

            if user_input.strip().lower() in ["exit", "quit"]:
                console.print("[dim]Shutting down Hachi...[/dim]")
                agent.shutdown()
                break

            if not user_input.strip():
                continue

            # The loop will emit events via _render_event as it executes
            response = agent.chat(user_input)

            # Render the final response
            console.print(Rule("[bold magenta]Hachi[/bold magenta]", style="magenta"))
            console.print(Markdown(response))

        except KeyboardInterrupt:
            console.print("\n[dim]Session interrupted. Shutting down...[/dim]")
            agent.shutdown()
            break
        except Exception as e:
            console.print(f"\n[bold red]Error:[/] {e}")


def _resolve_resume_target(*, resume: bool, continue_latest: bool) -> str | None:
    """Resolve which prior session (if any) to resume into the new TUI session.

    ``--continue`` picks the most recent session non-interactively; ``--resume``
    prints a numbered list and asks the operator to choose. Returns the chosen
    session id, or None when nothing is selected.
    """
    if not (resume or continue_latest):
        return None

    store = SessionStore()
    try:
        if continue_latest:
            sid = store.get_latest_session_id()
            if not sid:
                console.print("[yellow]No previous session to continue. Starting fresh.[/yellow]")
            return sid

        sessions = store.get_recent_sessions(limit=10)
        if not sessions:
            console.print("[yellow]No previous sessions found. Starting fresh.[/yellow]")
            return None

        console.print(Rule("[bold magenta]Resume a session[/bold magenta]", style="magenta"))
        for index, item in enumerate(sessions, start=1):
            started = str(item.get("started_at", ""))[:19].replace("T", " ")
            turns = item.get("total_turns", 0)
            model = item.get("model", "unknown")
            title = (item.get("title") or "").strip()
            title_prefix = f"[white]{title}[/white]  " if title else ""
            console.print(
                f"  [cyan]{index}[/cyan]. {title_prefix}{started}"
                f"  ·  {turns} turns  ·  [dim]{model}[/dim]"
            )

        choice = Prompt.ask(
            "Select a session number (or press Enter to start fresh)", default=""
        ).strip()
        if not choice:
            return None
        try:
            selected = sessions[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[yellow]Invalid selection. Starting fresh.[/yellow]")
            return None
        return str(selected.get("id"))
    finally:
        store.shutdown()


def _launch_assistant(*, repl: bool, resume: bool, continue_latest: bool) -> None:
    """Shared entry point for `hachi` and `hachi run`.

    REST-only: boots an in-process gateway HTTP server on loopback and launches
    the Hachi Cockpit (Textual TUI) against it over the typed REST/SSE API. This is
    the same gateway that serves the web UI. Pass ``--repl`` for the legacy Rich REPL.
    """
    ensure_workspace()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)
    ensure_device_permissions(console)

    if repl:
        _run_repl()
        return

    resume_id = _resolve_resume_target(resume=resume, continue_latest=continue_latest)
    if (resume or continue_latest) and not resume_id:
        # _resolve_resume_target already printed an appropriate message.
        pass

    _launch_cockpit(resume_session_id=resume_id)


def _launch_cockpit(resume_session_id: str | None = None) -> None:
    """Boot an in-process gateway and run the Hachi Cockpit against it.

    The cockpit is a REST-only surface: it talks to the gateway over HTTP/SSE on
    loopback, never to the orchestrator in-process. The gateway (and its attached
    runtime) is torn down cleanly when the cockpit exits.

    Args:
        resume_session_id: When set, the first session booted by the runtime will
            replay this prior session's transcript so context carries over.
    """
    from hachi.daemon import _default_log_path, setup_rotating_log
    from hachi.tui.cockpit.app import CockpitApp

    # Route gateway/uvicorn logs to a rotating file so they never spew over the
    # Textual UI (or leave a stray traceback on exit). The cockpit owns the
    # terminal; the gateway runs silently in a background thread.
    if not any(hasattr(h, "baseFilename") for h in logging.getLogger().handlers):
        setup_rotating_log(_default_log_path())

    host = "127.0.0.1"
    try:
        token = _resolve_gateway_auth_token(host)
        server, base_url, runtime = _start_gateway_server(
            host=host,
            port=0,
            attach_runtime=True,
            resume_session_id=resume_session_id,
        )
    except OSError as exc:
        console.print(f"[bold red]Failed to start the gateway:[/] {exc}")
        raise typer.Exit(1) from exc

    try:
        CockpitApp(base_url=base_url, token=token).run()
    finally:
        if runtime is not None:
            runtime.shutdown()
        server.stop()


def _run_once(prompt: str) -> None:
    """Run a single agent turn non-interactively and print the reply.

    Powers ``hachi run --once`` (and the bare positional ``hachi run "<task>"``):
    boots an agent, runs one :meth:`AgentSession.chat` turn, writes ONLY the reply
    to stdout so it pipes byte-clean into scripts and CI, then exits. Diagnostics
    and errors go through ``console`` (Rich/stderr-ish) so they never contaminate
    the piped reply on success.
    """
    try:
        agent: AgentSession = boot_agent()
    except Exception as exc:  # noqa: BLE001 - any boot failure is a clean exit 1
        console.print(f"[bold red]Failed to boot agent:[/] {exc}")
        console.print(
            "[yellow]Hint: set your provider API key (e.g. ANTHROPIC_API_KEY) "
            "or run `hachi setup`.[/yellow]"
        )
        raise typer.Exit(1) from None

    try:
        response = agent.chat(prompt)
    except Exception as exc:  # noqa: BLE001 - a turn failure is a clean exit 1
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(1) from None
    finally:
        try:
            agent.shutdown()
        except Exception:  # noqa: BLE001 - shutdown is best-effort
            pass

    # Raw echo (not console.print): keep stdout unwrapped and ANSI-free so the
    # reply pipes cleanly into `jq`, files, and downstream commands.
    typer.echo(response)
