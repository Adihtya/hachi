"""First-run setup and the checks that run before a session starts."""

from __future__ import annotations

import os
import sys

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt

from hachi.core.config import (
    OnboardingService,
    default_api_key_env_for,
    get_hachi_paths,
    load_effective_config,
)

console = Console()


def _apply_quick_setup_if_needed() -> None:
    """Silently apply a sensible default config on first run.

    Uses :meth:`~hachi.core.config.OnboardingService.best_provider_from_env`
    to pick the highest-priority provider whose credentials are present. Falls
    back to anthropic (the key may be missing; ``_pre_flight_check`` surfaces that).
    """
    service = OnboardingService()
    if not service.needs_setup():
        return

    provider = service.best_provider_from_env() or {
        "kind": "anthropic",
        "model": "claude-haiku-4-5",
        "api_key_env": "ANTHROPIC_API_KEY",
    }

    plan = service.build_tier_plan(
        "lightning",
        {
            "provider": provider,
            "permission_tier": "guided",
        },
    )
    service.apply_setup(plan)


def _interactive_first_run_setup(env_name: str, provider_kind: str) -> bool:
    """Interactively collect an API key when running in a terminal.

    Called by ``_pre_flight_check`` when a key is missing and stdin is a TTY.
    Offers three paths in priority order:

    1. Type the key now. It is written to ``os.environ`` for this session and
       appended to ``~/.config/hachi/.env`` for future sessions.
    2. Switch to a free alternative (Gemini free tier or local Ollama).
    3. Skip: return *False* and let ``_pre_flight_check`` abort the boot.

    Returns *True* if a key was accepted or a free provider was configured.
    """
    service = OnboardingService()
    detected = service.detect_environment()

    # Build a menu of free alternatives available right now.
    free_opts: list[tuple[str, str]] = []
    if detected.get("ollama_cli"):
        free_opts.append(("ollama", "Ollama (free, runs locally, already detected)"))
    # Gemini free tier is always an option (user may have a key or can get one).
    free_opts.append(("gemini", "Gemini free tier (get a key at https://aistudio.google.com/)"))

    console.print(
        "\n[bold yellow]You can still start now. Choose an option:[/bold yellow]\n"
        f"  [cyan]1[/cyan] Enter my [bold]{provider_kind}[/bold] API key now"
    )
    for i, (_, label) in enumerate(free_opts, start=2):
        console.print(f"  [cyan]{i}[/cyan] Switch to: {label}")
    console.print(f"  [cyan]{len(free_opts) + 2}[/cyan] Skip (I'll set the key manually)")

    valid_choices = [str(i) for i in range(1, len(free_opts) + 3)]
    try:
        pick = Prompt.ask("Your choice", choices=valid_choices, default="1")
    except (EOFError, KeyboardInterrupt):
        return False

    if pick == "1":
        # User wants to enter the key directly.
        try:
            key_value = Prompt.ask(f"Paste your {env_name}", password=True)
        except (EOFError, KeyboardInterrupt):
            return False
        key_value = (key_value or "").strip()
        if not key_value:
            console.print("[red]No key entered. Setup stopped.[/red]")
            return False
        # Inject into this process immediately.
        os.environ[env_name] = key_value
        # Persist to .env so future runs pick it up without a shell export.
        paths = get_hachi_paths()
        env_file = paths.config_dir / ".env"
        env_file.parent.mkdir(parents=True, exist_ok=True)
        lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
        lines = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
        lines.append(f"{env_name}={key_value}")
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        console.print(f"[green]✓[/green] Key saved to {env_file} and active for this session.")
        return True

    # Switch to a free alternative.
    opt_index = int(pick) - 2  # 0-based into free_opts
    if 0 <= opt_index < len(free_opts):
        alt_kind = free_opts[opt_index][0]
        if alt_kind == "gemini":
            try:
                key_value = Prompt.ask("Paste your GEMINI_API_KEY", password=True)
            except (EOFError, KeyboardInterrupt):
                return False
            key_value = (key_value or "").strip()
            if not key_value:
                console.print("[red]No key entered. Setup stopped.[/red]")
                return False
            os.environ["GEMINI_API_KEY"] = key_value
            paths = get_hachi_paths()
            env_file = paths.config_dir / ".env"
            env_file.parent.mkdir(parents=True, exist_ok=True)
            lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
            lines = [ln for ln in lines if not ln.startswith("GEMINI_API_KEY=")]
            lines.append(f"GEMINI_API_KEY={key_value}")
            env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Re-configure the provider to use the chosen alternative.
        provider_cfg = service.best_provider_from_env() or {
            "kind": alt_kind,
            "model": "gemini-2.0-flash" if alt_kind == "gemini" else "llama3",
        }
        plan = service.build_tier_plan(
            "lightning", {"provider": provider_cfg, "permission_tier": "guided"}
        )
        service.apply_setup(plan)
        console.print(f"[green]✓[/green] Switched to [bold]{provider_cfg['kind']}[/bold].")
        return True

    # Skip chosen.
    return False


def _pre_flight_check() -> bool:
    """Validate that the configured provider is ready to use.

    Runs **after** ``_apply_quick_setup_if_needed`` so the config is always
    present. Returns *True* when the provider is ready; prints a clear
    actionable banner and returns *False* when the API key is missing or the
    provider config is broken.

    When stdin is a TTY, offers an interactive recovery path so first-time
    users can paste their key without dropping to a shell.
    """
    cfg = load_effective_config()
    service = OnboardingService()
    api_key_env = getattr(cfg.provider, "api_key_env", None)
    ok, msg = service.validate_provider(kind=cfg.provider.kind, api_key_env=api_key_env)
    if ok:
        return True

    env_name = api_key_env or default_api_key_env_for(cfg.provider.kind) or "YOUR_API_KEY_ENV"
    provider_links: dict[str, str] = {
        "anthropic": "https://console.anthropic.com/settings/keys",
        "openai-compatible": "https://platform.openai.com/api-keys",
        "groq": "https://console.groq.com/keys",
        "together": "https://api.together.xyz/settings/api-keys",
        "deepseek": "https://platform.deepseek.com/api_keys",
        "openrouter": "https://openrouter.ai/keys",
        "gemini": "https://aistudio.google.com/",
    }
    link = provider_links.get(cfg.provider.kind, "")
    link_line = f"Get a key: [link]{link}[/link]\n" if link else ""

    # The onboarding panel must work in non-interactive/piped
    # contexts (CI, Docker, subprocess).  Use ``hachi secrets --set``
    # (cross-platform) instead of Unix-only ``export VAR=...`` so the guidance
    # is actionable on Windows where ``export`` does not exist.
    if sys.stdin.isatty():
        # TTY: show export as a convenient shell shorthand alongside the CLI.
        fix_cmd = (
            f"  hachi secrets --set {env_name}=<your-key>\n"
            f"  [dim]or set the env var:[/dim] [green]{env_name}=<your-key>[/green]"
        )
    else:
        # Non-TTY/piped: skip the shell env-var hint, which may not be applicable,
        # and we must not hang waiting for input.  Give the CLI command only.
        fix_cmd = f"  hachi secrets --set {env_name}=<your-key>"

    console.print(
        Panel(
            f"[bold red]API key missing. Hachi cannot start yet.[/bold red]\n\n"
            f"{msg}\n\n"
            f"[bold]Fix (one command):[/bold]\n"
            f"{fix_cmd}\n\n"
            f"{link_line}"
            f"Then run [bold]hachi run[/bold] again.\n"
            f"Or run [bold]hachi quickstart[/bold] to choose a different provider.",
            title="[bold red]Not ready[/bold red]",
            border_style="red",
        )
    )

    # Interactive recovery: offer to collect the key right now when in a TTY.
    # In non-TTY contexts return False immediately; never hang on input.
    if sys.stdin.isatty():
        fixed = _interactive_first_run_setup(env_name, cfg.provider.kind)
        if fixed:
            cfg2 = load_effective_config()
            api_key_env2 = getattr(cfg2.provider, "api_key_env", None)
            ok2, _ = service.validate_provider(kind=cfg2.provider.kind, api_key_env=api_key_env2)
            return ok2

    return False
