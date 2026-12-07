"""Commands for Google Workspace, model providers, and the secret store that holds keys."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.config import load_effective_config
from hachi.core.security import create_default_secret_store

if TYPE_CHECKING:
    from hachi.core.config import ProviderSettings

console = Console()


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


def register(app: typer.Typer) -> None:
    """Add the providers commands to the CLI app."""
    app.command("google-auth")(google_auth)
    app.command()(models)
    app.command()(secrets)
