"""Commands that show, check, read, and change the settings."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.config import (
    OnboardingService,
    get_hachi_paths,
    load_effective_config,
    write_global_config,
)
from hachi.gateway.workspace import get_workspace_dir

if TYPE_CHECKING:
    from hachi.core.config import PermissionTier

console = Console()


def config(
    show_paths: bool = typer.Option(
        False, "--paths", help="Show canonical config/data/cache/state paths."
    ),
) -> None:
    """Show the effective resolved configuration."""
    cfg = load_effective_config().model_dump(mode="python", exclude_none=True)
    console.print(Panel(json.dumps(cfg, indent=2), title="Effective Config", border_style="cyan"))

    if show_paths:
        p = get_hachi_paths()
        path_payload = {
            "config_dir": str(p.config_dir),
            "data_dir": str(p.data_dir),
            "cache_dir": str(p.cache_dir),
            "state_dir": str(p.state_dir),
            "settings_toml": str(p.global_config_toml),
        }
        console.print(
            Panel(
                json.dumps(path_payload, indent=2), title="Canonical Paths", border_style="magenta"
            )
        )


def config_validate(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """Validate the effective configuration and exit non-zero on any problem.

    Checks that settings.toml parses, the schema is sound (provider kind,
    permission tier, max_tokens), the configured model is consistent with the
    allowed_models guardrail, and the provider API key resolves. CI-friendly.
    """
    import tomllib

    from hachi.core.config import validate_config

    paths = get_hachi_paths()
    checks: list[dict[str, Any]] = []

    # load_effective_config silently falls back to defaults on malformed TOML, so
    # parse the raw file here to surface syntax errors rather than hide them.
    toml_path = paths.global_config_toml
    if toml_path.exists():
        try:
            with toml_path.open("rb") as handle:
                tomllib.load(handle)
            checks.append({"name": "settings_toml_parses", "ok": True, "detail": str(toml_path)})
        except Exception as exc:
            checks.append(
                {"name": "settings_toml_parses", "ok": False, "detail": f"parse error: {exc}"}
            )
    else:
        checks.append(
            {"name": "settings_toml_parses", "ok": True, "detail": "no settings.toml (defaults)"}
        )

    cfg = load_effective_config()
    service = OnboardingService(paths=paths)
    key_ok, key_msg = service.validate_provider(
        kind=cfg.provider.kind, api_key_env=getattr(cfg.provider, "api_key_env", None)
    )
    report = validate_config(cfg, provider_key_ok=key_ok, provider_key_detail=key_msg)

    all_checks = checks + report["checks"]
    overall = all(c["ok"] for c in all_checks)
    result = {"ok": overall, "checks": all_checks}

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(result, indent=2))
        raise typer.Exit(0 if overall else 1)

    console.print("[bold]Config validation[/bold]")
    for check in all_checks:
        mark = "[green]✓[/green]" if check["ok"] else "[red]✗[/red]"
        console.print(f"  {mark} {check['name']}  [dim]{check['detail']}[/dim]")
    verdict = "[green]Config OK[/green]" if overall else "[red]Hachi config has problems[/red]"
    console.print(f"\n{verdict}")
    raise typer.Exit(0 if overall else 1)


# Documented short config keys → their canonical nested path on ResolvedConfig.
# Keeping the friendly names as aliases avoids breaking existing docs and scripts
# while the canonical dotted keys remove the CLI/web/env tier-name drift.
_CONFIG_KEY_ALIASES = {
    "safety_tier": "permissions.tier",
    "max_tokens": "agent.max_tokens",
    "session_cost_cap_usd": "limits.max_session_cost_usd",
}


def config_get(
    key: str | None = typer.Argument(None, help="Dot-separated key, e.g. provider.model."),
    as_json: bool = typer.Option(False, "--json", help="Emit as JSON."),
) -> None:
    """Show one or all effective configuration values.

    Pass a key (dot-separated) to show a single value, or omit to show all
    top-level settings.  Read-only: use config-set to change values.
    """
    cfg = load_effective_config()
    flat: dict[str, object] = {
        "provider.kind": cfg.provider.kind,
        "provider.model": cfg.provider.model,
        "provider.base_url": cfg.provider.base_url,
        "permissions.tier": cfg.permissions.tier,
        "agent.max_tokens": cfg.agent.max_tokens,
        "limits.max_session_cost_usd": cfg.limits.max_session_cost_usd,
        "workspace_dir": str(get_workspace_dir()),
    }

    if key is not None:
        canonical = _CONFIG_KEY_ALIASES.get(key, key)
        if canonical not in flat:
            console.print(f"[red]Unknown key:[/red] {key!r}")
            known = sorted(flat) + sorted(_CONFIG_KEY_ALIASES)
            console.print(f"  Known keys: {', '.join(known)}")
            raise typer.Exit(1)
        value = flat[canonical]
        if as_json:
            print(json.dumps({key: value}))
        else:
            console.print(f"{key} = {value!r}")
        return

    if as_json:
        print(json.dumps(flat, default=str))
        return
    for k, v in sorted(flat.items()):
        console.print(f"[bold]{k}[/bold] = {v!r}")


def config_set(
    key: str = typer.Argument(..., help="Dot-separated key, e.g. provider.model."),
    value: str = typer.Argument(..., help="New value (always stored as a string or parsed)."),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Set a configuration value and persist it to settings.toml.

    Writable keys (canonical, with documented aliases):
      provider.model, provider.base_url,
      permissions.tier             (alias: safety_tier),
      agent.max_tokens             (alias: max_tokens),
      limits.max_session_cost_usd  (alias: session_cost_cap_usd).
    Changes take effect on the next ``hachi run``.
    """
    cfg = load_effective_config()

    canonical = _CONFIG_KEY_ALIASES.get(key, key)
    try:
        if canonical == "provider.model":
            cfg.provider.model = value
        elif canonical == "provider.base_url":
            cfg.provider.base_url = value
        elif canonical == "permissions.tier":
            if value not in {"sandbox", "guided", "unrestricted"}:
                console.print(
                    "[red]permission tier must be one of:[/red] sandbox, guided, unrestricted"
                )
                raise typer.Exit(1)
            # The check above limits value to the three tiers.
            cfg.permissions.tier = cast("PermissionTier", value)
        elif canonical == "agent.max_tokens":
            cfg.agent.max_tokens = int(value)
        elif canonical == "limits.max_session_cost_usd":
            parsed = float(value)
            if parsed < 0:
                console.print("[red]session_cost_cap_usd must be >= 0[/red]")
                raise typer.Exit(1)
            cfg.limits.max_session_cost_usd = parsed
        else:
            console.print(f"[red]Cannot set:[/red] {key!r}  (not a writable key)")
            console.print(
                "  Writable keys: provider.model, provider.base_url, permissions.tier "
                "(safety_tier), agent.max_tokens (max_tokens), limits.max_session_cost_usd "
                "(session_cost_cap_usd)"
            )
            raise typer.Exit(1)
    except (ValueError, TypeError) as exc:
        console.print(f"[red]Invalid value for {key}:[/red] {exc}")
        raise typer.Exit(1) from exc

    write_global_config(cfg)

    if as_json:
        print(json.dumps({"key": key, "value": value, "ok": True}))
        return
    console.print(f"[green]Set[/green] {key} = {value!r}")
    console.print("[dim]Restart the agent for changes to take effect.[/dim]")


def register(app: typer.Typer) -> None:
    """Add the config commands to the CLI app."""
    app.command()(config)
    app.command("config-validate")(config_validate)
    app.command("config-get")(config_get)
    app.command("config-set")(config_set)
