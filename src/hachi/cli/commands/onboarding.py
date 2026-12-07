"""Commands that set up Hachi: the workspace, guided setup, permissions, and a reset."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.cli.commands.gateway import (
    _SERVE_DEFAULT_HOST,
    _SERVE_DEFAULT_NO_FRONTEND,
    _SERVE_DEFAULT_PORT,
    serve,
)
from hachi.cli.launch import _launch_assistant
from hachi.core.config import OnboardingService, get_hachi_paths
from hachi.core.security import CredentialVault
from hachi.gateway.workspace import (
    ensure_workspace,
    get_permissions_file,
    get_workspace_dir,
    run_permissions_wizard,
    show_current_permissions,
)

console = Console()


def onboard() -> None:
    """Initialize the ~/.hachi/ workspace.

    Run this when installing the agent for the first time.
    """
    try:
        ensure_workspace()
        console.print(
            Panel(
                "[bold green]Hachi workspace initialized successfully![/bold green]\n\n"
                f"Your config directory: [cyan]{get_workspace_dir()}[/cyan]\n"
                f"Your skills directory: [cyan]{get_hachi_paths().skills_dir}[/cyan]",
                title="Setup Complete",
            )
        )
    except Exception as e:
        console.print(f"[bold red]Error initializing workspace:[/] {e}")


def _run_quickstart_wizard(
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    tier: str | None = None,
    yes: bool = False,
    skip_verify: bool = False,
) -> None:
    """Shared handler for ``hachi quickstart`` and ``hachi init``."""
    from hachi.cli.wizard import run_guided_setup

    ensure_workspace()
    try:
        result = run_guided_setup(
            console=console,
            provider=provider,
            model=model,
            base_url=base_url,
            tier=tier,
            yes=yes,
            skip_verify=skip_verify,
        )
    except KeyboardInterrupt:
        console.print(
            "\n[yellow]Setup cancelled. Nothing was saved.[/yellow] Run "
            "[bold]hachi quickstart[/bold] to start over."
        )
        raise typer.Exit(130) from None
    except ValueError as e:
        console.print(f"[red]Setup failed:[/red] {e}")
        raise typer.Exit(1) from e

    if result.next_action == "run":
        _launch_assistant(repl=False, resume=False, continue_latest=False)
    elif result.next_action == "serve":
        # Pass the defaults explicitly: ``serve`` is a Typer command, so calling it
        # bare hands its ``OptionInfo`` sentinels to the gateway as real values
        # (BB-109 / #184).
        serve(
            host=_SERVE_DEFAULT_HOST,
            port=_SERVE_DEFAULT_PORT,
            no_frontend=_SERVE_DEFAULT_NO_FRONTEND,
            open_browser=True,
        )


def quickstart(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
) -> None:
    """Set up Hachi interactively: pick a provider, verify credentials live, and set guardrails."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


def init_command(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
) -> None:
    """Guided first-time setup (alias for ``hachi quickstart``)."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


def permissions(
    reset: bool = typer.Option(
        False, "--reset", help="Re-run the permissions wizard from scratch."
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Set the tier directly: sandbox, guided, or unrestricted."
    ),
    allow: str | None = typer.Option(None, "--allow", help="Add a folder path to allowed_paths."),
    block: str | None = typer.Option(None, "--block", help="Add a folder path to blocked_paths."),
) -> None:
    """View or modify device permissions.

    Without flags, shows the current permission configuration.
    Use --reset to re-run the wizard, --tier to switch tiers,
    or --allow/--block to add paths.
    """
    from hachi.core.security import generate_permissions_og

    permissions_file = get_permissions_file()

    # --reset: Re-run the wizard
    if reset:
        if permissions_file.exists():
            permissions_file.unlink()
        run_permissions_wizard(console)
        return

    # --tier: Quick tier switch
    if tier:
        if tier not in ("sandbox", "guided", "unrestricted"):
            console.print(
                f"[bold red]Invalid tier:[/] '{tier}'. Must be: sandbox, guided, unrestricted."
            )
            raise typer.Exit(1)

        content = generate_permissions_og(tier)
        with open(permissions_file, "w", encoding="utf-8") as f:
            f.write(content)
        console.print(f"[bold green]Permission tier set to:[/] {tier}")
        show_current_permissions(console)
        return

    # --allow: Add a path to allowed_paths
    if allow:
        _modify_permissions_path(permissions_file, "allowed_paths", allow, "add", console)
        return

    # --block: Add a path to blocked_paths
    if block:
        _modify_permissions_path(permissions_file, "blocked_paths", block, "add", console)
        return

    # No flags: Show current permissions
    if not permissions_file.exists():
        console.print("[yellow]No permissions configured yet.[/yellow]")
        console.print("Run [bold]hachi permissions --reset[/bold] to set up permissions.")
        return

    show_current_permissions(console)


def _modify_permissions_path(
    permissions_file: Path,
    field: str,
    path: str,
    action: str,
    console: Console,
) -> None:
    """Modify a path field (allowed_paths or blocked_paths) in device-permissions.og.

    Reads the current file, finds the filesystem node's config, appends the path,
    and rewrites the file cleanly.

    Args:
        permissions_file: Path to device-permissions.og.
        field: 'allowed_paths' or 'blocked_paths'.
        path: The path string to add.
        action: 'add' (future: 'remove').
        console: Rich console for output.
    """
    if not permissions_file.exists():
        console.print(
            "[yellow]No permissions file found. Run 'hachi permissions --reset' first.[/yellow]"
        )
        return

    # Read current file content
    with open(permissions_file, encoding="utf-8") as f:
        content = f.read()

    # Find the filesystem node's field and append the path
    resolved = str(Path(path).expanduser().resolve())
    lines = content.splitlines()
    modified = False

    for i, line in enumerate(lines):
        if line.strip().startswith(f"{field}="):
            current_value = line.split("=", 1)[1].strip()
            # Compare exact comma-separated tokens, not a substring (otherwise
            # adding 'C:\\a' is wrongly rejected when 'C:\\abc' is already present).
            existing = [token.strip() for token in current_value.split(",") if token.strip()]
            if resolved in existing:
                console.print(f"[yellow]'{resolved}' is already in {field}.[/yellow]")
                return
            existing.append(resolved)
            lines[i] = f"{field}={', '.join(existing)}"
            modified = True
            break

    if not modified:
        console.print(
            f"[red]Could not find '{field}' in the permissions file. Re-run with --reset.[/red]"
        )
        return

    with open(permissions_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    console.print(f"[bold green]Added[/] '{resolved}' to {field}.")
    show_current_permissions(console)


def reauth() -> None:
    """Clear stored API credentials (like Slack/Notion tokens) so you can update them."""
    vault = CredentialVault()
    deleted = vault.clear_all()
    if deleted > 0:
        console.print(
            Panel(
                "[bold green]Credentials cleared successfully![/bold green]\n\n"
                "The next time you boot Hachi and trigger an integration,\n"
                "you will be prompted to enter your new tokens.",
                title="Reauthentication Complete",
                border_style="green",
            )
        )
    else:
        console.print("[yellow]No credentials vault found. You're already starting fresh.[/yellow]")


def setup(
    tier: str = typer.Option(
        "lightning", "--tier", help="Setup tier: lightning, recommended, enhanced, power."
    ),
    permission_tier: str = typer.Option(
        "guided", "--permission-tier", help="Permission tier: sandbox, guided, unrestricted."
    ),
) -> None:
    """Run or resume setup without launching a session."""
    ensure_workspace()

    service = OnboardingService()
    detected = service.detect_environment()

    provider: dict[str, str] = {
        "kind": "anthropic",
        "api_key_env": "ANTHROPIC_API_KEY",
        "model": "claude-haiku-4-5",
    }

    if detected.get("ollama_cli"):
        provider = {
            "kind": "ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "llama3.1:8b",
        }
    elif detected.get("openai_env"):
        provider = {
            "kind": "openai-compatible",
            "api_key_env": "OPENAI_API_KEY",
            "model": "gpt-4o-mini",
        }

    plan = service.build_tier_plan(
        tier,
        {
            "provider": provider,
            "permission_tier": permission_tier,
        },
    )
    service.apply_setup(plan)

    # Validate the API key immediately after saving. Surface missing keys now,
    # not cryptically at boot time.
    key_ok, key_msg = service.validate_provider(
        kind=provider["kind"], api_key_env=provider.get("api_key_env")
    )
    key_status = "[green]✓ API key found.[/green]" if key_ok else f"[yellow]⚠ {key_msg}[/yellow]"

    console.print(
        Panel(
            "[bold green]Setup saved.[/bold green]\n\n"
            f"Tier: [cyan]{tier}[/cyan]\n"
            f"Provider: [cyan]{provider['kind']}[/cyan]\n"
            f"Permission tier: [cyan]{permission_tier}[/cyan]\n"
            f"{key_status}\n\n"
            "You can rerun setup anytime with [bold]hachi setup[/bold].",
            title="Onboarding",
        )
    )

    # Post-setup suggestion chips: starter prompts for the first session.
    try:
        from hachi.core.config import chips_for_context, render_chips_text

        chips = chips_for_context(max_chips=4, prioritise_composer=True)
        header = "Start here. Paste any prompt into the agent:"
        chips_text = render_chips_text(chips, header=header)
        console.print(f"\n[dim]{chips_text}[/dim]")
        console.print("\n[dim]Run [bold]hachi run[/bold] to open the agent.[/dim]")
    except Exception:
        pass  # Chips are cosmetic; never block setup completion.


def register(app: typer.Typer) -> None:
    """Add the onboarding commands to the CLI app."""
    app.command()(onboard)
    app.command()(quickstart)
    app.command("init")(init_command)
    app.command()(permissions)
    app.command()(reauth)


def register_setup(app: typer.Typer) -> None:
    """Add the setup command to the CLI app, after the gateway commands."""
    app.command()(setup)
