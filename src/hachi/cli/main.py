"""Hachi CLI entry point.

Provides the terminal interface for talking to the Hachi agent.
Uses Rich to render each step of a turn, including every tool call and its result.

Commands:
    hachi run          Start the interactive agent session.
    hachi onboard      Initialize the workspace.
    hachi permissions  View or reconfigure device permissions.
"""

import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.panel import Panel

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
from hachi.cli.commands.pack import ogpack_app
from hachi.cli.commands.run import register as register_run_commands
from hachi.cli.commands.schedule import schedule_app
from hachi.cli.commands.session import session_app
from hachi.cli.commands.skill import skill_app
from hachi.cli.launch import _launch_assistant
from hachi.core.config import (
    OnboardingService,
    load_effective_config,
)
from hachi.core.security import (
    create_default_secret_store,
)
from hachi.gateway.workspace import (
    ensure_workspace,
)

if TYPE_CHECKING:
    from hachi.core.config import ProviderSettings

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
    if os.environ.get("HACHI_DISABLE_DOTENV_AUTOLOAD", "").strip() == "1":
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
            if key and key not in os.environ:
                os.environ[key] = value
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

_logger = logging.getLogger(__name__)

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


register_onboarding_commands(app)
register_run_commands(app)


register_gateway_commands(app)


@app.command()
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


register_config_commands(app)


@app.command("google-auth")
def google_auth(
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
    revoke: bool = typer.Option(
        False, "--revoke", help="Clear stored Google credentials and exit."
    ),
) -> None:
    """Authenticate with Google Workspace (Gmail, Calendar, Drive, …).

    Opens a browser window to complete the OAuth consent flow.  Credentials
    are cached in the secure store so subsequent runs do not re-prompt.

    Requires GOOGLE_CLIENT_ID (and optionally GOOGLE_CLIENT_SECRET) to be set
    in your environment.  Run ``hachi doctor`` to check the current status.
    """
    import os

    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    if not client_id:
        msg = (
            "GOOGLE_CLIENT_ID is not set.  "
            "Create OAuth 2.0 credentials at https://console.cloud.google.com/apis/credentials "
            "and export GOOGLE_CLIENT_ID=<your-id> before running this command."
        )
        if as_json:
            print(json.dumps({"ok": False, "error": "GOOGLE_CLIENT_ID not set", "detail": msg}))
            raise typer.Exit(1)
        console.print(f"[red]Error:[/red] {msg}")
        raise typer.Exit(1)

    from hachi.integrations.oauth import OAuthManager

    oauth = OAuthManager(secret_store=create_default_secret_store())

    if revoke:
        oauth.save_token("google", {})
        if as_json:
            print(json.dumps({"ok": True, "revoked": True}))
            return
        console.print("[green]Google credentials cleared.[/green]")
        return

    # Collect all scopes from the hub so we request them in one consent screen.
    from hachi.integrations.google import GoogleIntegrationHub

    hub = GoogleIntegrationHub()
    all_scopes: list[str] = []
    for svc in hub._services:
        for scope in svc.required_scopes:
            if scope not in all_scopes:
                all_scopes.append(scope)

    try:
        token = oauth.get_google_credentials(all_scopes)
        ok = bool(token)
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
            raise typer.Exit(1) from exc
        console.print(f"[red]Authentication failed:[/red] {exc}")
        raise typer.Exit(1) from exc

    if as_json:
        print(json.dumps({"ok": ok, "scopes_requested": len(all_scopes)}))
        if not ok:
            raise typer.Exit(1)
        return

    if ok:
        console.print("[green]✓[/green] Google Workspace authenticated successfully.")
        console.print(
            f"  [dim]{len(all_scopes)} scope(s) granted. "
            "Gmail, Calendar, Drive and more are now available.[/dim]"
        )
    else:
        console.print("[red]Authentication did not return a token.[/red]")
        raise typer.Exit(1)


@app.command()
def models(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """List models the active provider exposes; also shows all configured providers."""
    from hachi.core.llm import create_llm_client, resolve_available_models

    cfg = load_effective_config()
    provider = cfg.provider
    current = provider.model
    allowed = list(getattr(provider, "allowed_models", []) or [])

    provider_config = {
        "kind": provider.kind,
        "model": provider.model,
        "api_key_ref": getattr(provider, "api_key_ref", None),
        "api_key_env": getattr(provider, "api_key_env", None),
        "base_url": getattr(provider, "base_url", None),
    }
    # A missing provider credential makes create_llm_client raise
    # (AnthropicClient.__init__ -> "ANTHROPIC_API_KEY must be provided…").
    # "No API key yet" is the expected first-run state, not an error, so degrade
    # to the configured model list rather than letting the traceback escape with
    # exit 1. Without this the "live discovery unavailable (offline or no API
    # key)" hint below would be unreachable, because construction fails first.
    # Mirrors the TUI/memory list path, which already wraps construction.
    discovered: list[str] = []
    client = None
    discovery_error: str | None = None
    try:
        client = create_llm_client(provider_config, secret_store=create_default_secret_store())
        try:
            discovered = client.list_models()
        finally:
            # Nested INSIDE the outer try so a failing close() is swallowed by the
            # same handler. In a sibling `finally`, a close failure (dead HTTP
            # session on a flaky network) would escape as the traceback this
            # handler exists to prevent. This is the shape the TUI/memory list
            # path already uses.
            close = getattr(client, "close", None)
            if callable(close):
                close()
    except Exception as exc:  # noqa: BLE001 - degrade, never crash on discovery
        # Offline, missing API key, *or a broken provider config*. The reason is
        # kept and surfaced below: a typo'd `kind`, a bad `base_url` or a bad
        # `api_key_ref` must not masquerade as "no API key yet". That is the one
        # case the user need not act on, and the bug this could otherwise hide.
        discovery_error = str(exc) or exc.__class__.__name__

    options = resolve_available_models(discovered, allowed, current)
    source = "allowlist" if allowed else ("provider" if discovered else "configured")
    result: dict[str, object] = {
        "provider": provider.kind,
        "current": current,
        "source": source,
        "restricted": bool(allowed),
        "models": options,
        # Additive: lets CI distinguish "no key yet" (expected) from a broken
        # provider config (actionable). Both share source == "configured".
        "discovery_error": discovery_error,
    }
    named_providers: dict[str, ProviderSettings] = getattr(cfg, "providers", {}) or {}
    if named_providers:
        result["other_providers"] = {
            n: {"kind": ps.kind, "default_model": ps.model} for n, ps in named_providers.items()
        }

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(result, indent=2))
        return

    console.print(
        f"[bold]Models[/bold] for [cyan]{provider.kind}[/cyan]"
        f"  [dim](active · source: {source})[/dim]"
    )
    if not options:
        console.print("  [dim]no models available[/dim]")
    else:
        for name in options:
            mark = "  [green](current)[/green]" if name == current else ""
            console.print(f"  • {name}{mark}")
    if allowed:
        console.print("  [dim]switching is restricted to the configured allowlist.[/dim]")
    elif not discovered:
        # Exception messages routinely end in a period; strip it so the
        # "; showing the configured model." clause reads cleanly.
        detail = (discovery_error or "offline or no API key").rstrip(".")
        console.print(
            f"  [dim]live discovery unavailable: {detail}; showing the configured model.[/dim]"
        )

    if named_providers:
        console.print()
        console.print("[bold]Other configured providers[/bold]")
        for pname, ps in named_providers.items():
            console.print(f"  • [cyan]{pname}[/cyan]  [{ps.kind}]  default: {ps.model}")
        console.print(
            "  [dim]Switch with:[/dim]  /model <provider>  [dim]or[/dim]  /model <provider> <model>"
        )


@app.command()
def secrets(
    list_only: bool = typer.Option(False, "--list", help="List stored secret metadata."),
    delete: str | None = typer.Option(None, "--delete", help="Delete a secret by logical name."),
    check: bool = typer.Option(False, "--check", help="Run secret backend health check."),
    set_key: str | None = typer.Option(
        None, "--set", metavar="KEY", help="Store a secret (prompts for the value)."
    ),
) -> None:
    """Inspect or manage secure secrets."""
    store = create_default_secret_store()

    if check:
        console.print(
            Panel(json.dumps(store.healthcheck(), indent=2), title="Secret backend health")
        )
        return

    if delete:
        store.delete(delete)
        console.print(f"Deleted secret metadata and value for: [cyan]{delete}[/cyan]")
        return

    if set_key:
        import sys

        if not sys.stdin.isatty():
            console.print("[red]--set requires an interactive terminal (stdin is not a TTY).[/red]")
            raise typer.Exit(1)
        value = typer.prompt(f"Value for '{set_key}'", hide_input=True, confirmation_prompt=True)
        if not value:
            console.print("[red]No value provided. The secret was not saved.[/red]")
            raise typer.Exit(1)
        store.set(set_key, value, metadata={"name": set_key, "labels": {"source": "cli"}})
        console.print(f"[green]Saved[/green] secret: [cyan]{set_key}[/cyan]")
        return

    if list_only:
        rows = store.list_metadata()
        console.print(Panel(json.dumps(rows, indent=2), title="Secret Metadata"))
        return

    console.print("Use --list, --delete <name>, --set <key>, or --check")


register_diagnostics_commands(app)
register_memoir_commands(app)


# ---------------------------------------------------------------------------
# Credential management commands
# ---------------------------------------------------------------------------

register_credentials_commands(app)


register_backup_commands(app)


if __name__ == "__main__":
    app()
