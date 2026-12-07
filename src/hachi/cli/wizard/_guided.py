"""The guided setup flow that ``hachi quickstart`` and ``hachi init`` run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from hachi.cli.frontend_build import find_frontend_dist
from hachi.cli.wizard._connect import _connect, _Connection
from hachi.cli.wizard._context import TOTAL_STEPS, _ProviderChoice, _SetupInputs, _step_header
from hachi.cli.wizard._menu import SelectOption, _supports_arrow_nav, select_option
from hachi.cli.wizard._providers import (
    CUSTOM_ENDPOINT_KIND,
    KEEP_CURRENT_PROVIDER,
    PROVIDER_CATALOG,
    _build_provider_options,
    _configured_provider_for_quickstart,
    _normalize_base_url,
    _prompt_custom_endpoint,
)
from hachi.core.config import (
    HachiPaths,
    OnboardingService,
    ProviderProbeResult,
    default_api_key_env_for,
    get_hachi_paths,
    probe_provider_connection,
)

SAFETY_OPTIONS: tuple[SelectOption, ...] = (
    SelectOption(
        value="sandbox",
        label="Sandbox",
        description="Read-only Desktop, no shell commands (safest for trying out)",
    ),
    SelectOption(
        value="guided",
        label="Guided",
        description="Chosen folders + safe commands, asks before risky actions",
        badge="recommended",
    ),
    SelectOption(
        value="unrestricted",
        label="Unrestricted",
        description="Full filesystem & terminal access (developers / power users)",
    ),
)


@dataclass
class WizardResult:
    """Structured outcome returned by :func:`run_guided_setup`."""

    provider_kind: str
    model: str
    permission_tier: str
    verified: bool
    key_storage: str
    next_action: str = "exit"
    base_url: str | None = None


def _parse_cost_cap(raw: str) -> float | None:
    cleaned = raw.strip().lstrip("$").strip().lower()
    if not cleaned or cleaned in {"none", "off", "0", "unlimited", "skip"}:
        return None
    val = float(cleaned)
    if val <= 0:
        return None
    return val


@dataclass(frozen=True, slots=True)
class _SafetyChoice:
    """Step 3's answer: the safety tier, and the folders a guided tier may use."""

    tier: str
    allowed_paths: list[str] | None


def run_guided_setup(
    *,
    console: Console | None = None,
    service: OnboardingService | None = None,
    paths: HachiPaths | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    tier: str | None = None,
    yes: bool = False,
    skip_verify: bool = False,
    probe_fn: Callable[..., ProviderProbeResult] = probe_provider_connection,
    interactive_arrows: bool | None = None,
) -> WizardResult:
    """Run Hachi's inline step-by-step guided setup wizard.

    Supports both full interactive mode (arrow keys, masked API key input, live
    connectivity probe with retry/switch loop, folder selection, optional budget
    cap) and non-interactive/flag mode (``--yes`` / ``--provider`` / ``--tier``)
    for CI and scripted installs.
    """
    out = console or Console()
    resolved_paths = paths if paths is not None else get_hachi_paths()
    svc = service if service is not None else OnboardingService(paths=resolved_paths)
    detected = svc.detect_environment()

    out.print(
        Panel(
            "[bold]Welcome to Hachi[/bold], the autonomous agent engine (.og)\n"
            "[dim]This guided setup connects an AI model, verifies it live, and configures "
            "safety guardrails.\n"
            "Nothing is saved until the last step, so pressing Ctrl+C exits without "
            "changing your config. Run [bold]hachi quickstart[/bold] to start over.[/dim]",
            title="[bold cyan]Hachi guided setup[/bold cyan]",
            border_style="cyan",
            padding=(1, 2),
        )
    )

    inputs = _SetupInputs(
        console=out,
        service=svc,
        paths=resolved_paths,
        detected=detected,
        model=model,
        yes=yes,
        skip_verify=skip_verify,
        interactive_arrows=interactive_arrows,
        probe_fn=probe_fn,
    )
    choice = _choose_provider(inputs, provider, base_url)
    connection = _connect(inputs, choice)
    safety = _choose_safety(inputs, tier)
    session_cap = _ask_budget(inputs, connection.kind)
    _save_setup(inputs, choice, connection, safety, session_cap)
    _print_summary(inputs, connection, safety.tier, session_cap)
    next_action = _ask_next_action(inputs)

    return WizardResult(
        provider_kind=connection.kind,
        model=connection.model,
        permission_tier=safety.tier,
        verified=connection.verified,
        key_storage=connection.key_storage,
        next_action=next_action,
        base_url=connection.base_url,
    )


def _choose_provider(
    inputs: _SetupInputs, provider: str | None, base_url: str | None
) -> _ProviderChoice:
    """Run step 1: take the provider from the flags, the environment, or a menu."""
    console = inputs.console
    _step_header(
        console,
        1,
        TOTAL_STEPS,
        "Choose your AI provider",
        "Tip: No API key yet? Pick Google Gemini (free tier) or Ollama (local, free).",
    )

    valid_kinds = {spec.kind for spec in PROVIDER_CATALOG}
    chosen_kind = (provider or "").strip().lower()
    if chosen_kind and chosen_kind not in valid_kinds:
        raise ValueError(
            f"Unknown provider '{provider}'. Choose one of: {', '.join(sorted(valid_kinds))}."
        )

    # Only offer "keep current" for the plain interactive flow. An explicit
    # --provider/--model/--base-url means the caller wants to change those.
    current_provider = (
        _configured_provider_for_quickstart(inputs.service, inputs.paths)
        if not chosen_kind and not inputs.model and not base_url and not inputs.yes
        else None
    )

    if not chosen_kind:
        if inputs.yes:
            best = inputs.service.best_provider_from_env()
            chosen_kind = str(best["kind"]) if best else "anthropic"
            console.print(f"  [green]✓[/green] Auto-selected [bold]{chosen_kind}[/bold]")
        else:
            provider_options, default_idx = _build_provider_options(
                inputs.detected, current_provider
            )
            chosen_kind = select_option(
                console,
                "Select provider",
                provider_options,
                default_index=default_idx,
                interactive_arrows=inputs.interactive_arrows,
            )

    kept_provider: Any = None
    if chosen_kind == KEEP_CURRENT_PROVIDER and current_provider is not None:
        kept_provider = current_provider
        chosen_kind = str(kept_provider.kind)
        console.print(
            f"  [green]✓[/green] Keeping [bold]{chosen_kind}[/bold] "
            f"([cyan]{kept_provider.model}[/cyan])"
        )

    # "Custom / self-hosted" is collected here, then folded into the ordinary
    # openai-compatible flow so the rest of setup is identical.
    custom_base_url: str | None = None
    custom_model: str | None = None
    if chosen_kind == CUSTOM_ENDPOINT_KIND:
        custom_base_url, custom_model = _resolve_custom_endpoint(inputs, base_url)
        chosen_kind = "openai-compatible"

    return _ProviderChoice(
        kind=chosen_kind,
        kept=kept_provider,
        custom_base_url=custom_base_url,
        custom_model=custom_model,
    )


def _resolve_custom_endpoint(inputs: _SetupInputs, base_url: str | None) -> tuple[str, str | None]:
    """Take the custom endpoint from --base-url, or ask for it."""
    if base_url:
        return _normalize_base_url(base_url), (inputs.model or "").strip() or None
    if inputs.yes:
        raise ValueError(
            "The custom provider needs an endpoint. Pass --base-url, e.g. "
            "--provider custom --base-url http://127.0.0.1:1234/v1 --model <model-id>."
        )
    return _prompt_custom_endpoint(inputs.console)


def _choose_safety(inputs: _SetupInputs, tier: str | None) -> _SafetyChoice:
    """Run step 3: pick the safety tier, and the allowed folders for the guided tier."""
    console = inputs.console
    _step_header(
        console,
        3,
        TOTAL_STEPS,
        "Safety & device permissions",
        "Enforced in code via device-permissions.og (not a system prompt).",
    )

    chosen_tier = (tier or "").strip().lower()
    if chosen_tier and chosen_tier not in {"sandbox", "guided", "unrestricted"}:
        raise ValueError(f"Invalid safety tier '{tier}'. Must be sandbox, guided, or unrestricted.")

    if not chosen_tier:
        if inputs.yes:
            chosen_tier = "guided"
            console.print("  [green]✓[/green] Safety tier: [bold]guided[/bold]")
        else:
            chosen_tier = select_option(
                console,
                "How much access should Hachi have?",
                list(SAFETY_OPTIONS),
                default_index=1,
                interactive_arrows=inputs.interactive_arrows,
            )

    allowed_paths: list[str] | None = None
    if chosen_tier == "guided" and not inputs.yes:
        home = Path.home()
        defaults_display = f"{home / 'Desktop'}, {home / 'Downloads'}, {home / 'Documents'}"
        console.print(f"  Default folders: [cyan]{defaults_display}[/cyan]")
        folder_input = Prompt.ask(
            "  Allowed folders [dim](comma-separated, or Enter for defaults)[/dim]",
            default="",
            console=console,
        ).strip()
        if folder_input:
            allowed_paths = [p.strip() for p in folder_input.split(",") if p.strip()]
    return _SafetyChoice(tier=chosen_tier, allowed_paths=allowed_paths)


def _ask_budget(inputs: _SetupInputs, kind: str) -> float | None:
    """Start step 4: ask for a per-session spend cap, except with --yes or local Ollama."""
    _step_header(
        inputs.console,
        4,
        TOTAL_STEPS,
        "Budget guardrail & save",
        "Caps API spend. Hachi checks it before every LLM call.",
    )
    if inputs.yes or kind == "ollama":
        return None
    while True:
        cap_raw = Prompt.ask(
            "  Per-session spend cap in USD [dim](e.g. 2.00, or Enter for unlimited)[/dim]",
            default="",
            console=inputs.console,
        ).strip()
        if not cap_raw:
            return None
        try:
            return _parse_cost_cap(cap_raw)
        except ValueError:
            inputs.console.print(
                "  [yellow]Please enter a positive number (e.g. 1.50) or press Enter.[/yellow]"
            )


def _save_setup(
    inputs: _SetupInputs,
    choice: _ProviderChoice,
    connection: _Connection,
    safety: _SafetyChoice,
    session_cap: float | None,
) -> None:
    """Finish step 4: write the provider, safety tier, folders, and cap in one plan."""
    answers: dict[str, Any] = {
        "provider": _build_provider_payload(choice, connection),
        "permission_tier": safety.tier,
    }
    if safety.allowed_paths is not None:
        answers["allowed_paths"] = safety.allowed_paths
    if session_cap is not None:
        answers["limits"] = {"max_session_cost_usd": session_cap}

    plan_payload = inputs.service.build_tier_plan("recommended", answers)
    inputs.service.apply_setup(plan_payload)


def _build_provider_payload(choice: _ProviderChoice, connection: _Connection) -> dict[str, Any]:
    """Build the provider section that the setup plan writes to settings.toml."""
    if choice.kept is not None:
        # Preserve the exact credential wiring (custom env var + secret-store ref)
        # instead of replacing it with the kind's conventional OPENAI_API_KEY.
        provider_payload = {
            "kind": connection.kind,
            "model": connection.model,
            "api_key_env": getattr(choice.kept, "api_key_env", None),
            "api_key_ref": getattr(choice.kept, "api_key_ref", None),
        }
    else:
        conventional_env = default_api_key_env_for(connection.kind) or None
        if connection.is_custom:
            # Only claim the conventional OPENAI_API_KEY when the user actually gave a
            # key. Otherwise a keyless local server would inherit a real OpenAI key that
            # happens to be exported in their environment.
            conventional_env = conventional_env if connection.entered_key else None

        provider_payload = {
            "kind": connection.kind,
            "model": connection.model,
            "api_key_env": conventional_env,
        }
    if connection.base_url:
        provider_payload["base_url"] = connection.base_url
    return provider_payload


def _print_summary(
    inputs: _SetupInputs, connection: _Connection, tier: str, session_cap: float | None
) -> None:
    """Show what was configured and the commands to try next."""
    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_column("Check", style="bold")
    summary.add_column("Value")
    summary.add_row(
        "[green]✓[/green] Provider",
        f"[cyan]{connection.kind}[/cyan] ({connection.model})"
        + (" [green]verified[/green]" if connection.verified else " [dim](unverified)[/dim]"),
    )
    if connection.base_url:
        summary.add_row("[green]✓[/green] Endpoint", f"[dim]{connection.base_url}[/dim]")
    summary.add_row(
        "[green]✓[/green] Safety tier",
        f"[cyan]{tier}[/cyan] → [dim]{inputs.paths.permissions_file}[/dim]",
    )
    summary.add_row(
        "[green]✓[/green] Config",
        f"[dim]{inputs.paths.global_config_toml}[/dim]",
    )
    if session_cap is not None:
        summary.add_row("[green]✓[/green] Session cap", f"[cyan]${session_cap:.2f}[/cyan]")

    inputs.console.print()
    inputs.console.print(
        Panel(
            summary,
            title="[bold green]Hachi is ready![/bold green]",
            border_style="green",
            padding=(1, 2),
        )
    )

    inputs.console.print(
        "  [bold]Next commands:[/bold]\n"
        "    [cyan]hachi[/cyan]                 Start the terminal chat TUI\n"
        "    [cyan]hachi serve[/cyan]           Launch gateway + web UI (http://127.0.0.1:8787)\n"
        '    [cyan]hachi run --once "..."[/cyan] Run a single non-interactive task\n'
        "    [cyan]hachi doctor[/cyan]          Inspect health & diagnostics anytime\n"
    )


def _ask_next_action(inputs: _SetupInputs) -> str:
    """Offer to open the web UI, start the TUI, or exit, on an interactive terminal."""
    if inputs.yes or not _supports_arrow_nav():
        return "exit"

    # With no build, opening the web UI would point the browser at a URL that serves
    # nothing, so the TUI is the way in and it takes the first slot and the default.
    options = [
        SelectOption("run", "Start Hachi TUI now", "Open interactive chat right away"),
        SelectOption("exit", "Exit to terminal", "Run `hachi` whenever you're ready"),
    ]
    if find_frontend_dist() is not None:
        options.insert(
            0,
            SelectOption("serve", "Open web UI", "http://127.0.0.1:8787 in your browser"),
        )
    return select_option(
        inputs.console,
        "What would you like to do now?",
        options,
        default_index=0,
        interactive_arrows=inputs.interactive_arrows,
    )
