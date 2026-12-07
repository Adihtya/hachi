"""The guided setup flow that ``hachi quickstart`` and ``hachi init`` run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.rule import Rule
from rich.table import Table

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
    PROVIDER_KEY_URLS,
    HachiPaths,
    OnboardingService,
    ProviderProbeResult,
    default_api_key_env_for,
    default_model_for,
    forget_provider_api_key,
    get_hachi_paths,
    persist_provider_api_key_with_fallback,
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


def _step_header(console: Console, step: int, total: int, title: str, subtitle: str = "") -> None:
    console.print()
    console.print(
        Rule(f"[bold cyan]Step {step}/{total}[/bold cyan] · [bold]{title}[/bold]", style="dim")
    )
    if subtitle:
        console.print(f"[dim]{subtitle}[/dim]")


def _parse_cost_cap(raw: str) -> float | None:
    cleaned = raw.strip().lstrip("$").strip().lower()
    if not cleaned or cleaned in {"none", "off", "0", "unlimited", "skip"}:
        return None
    val = float(cleaned)
    if val <= 0:
        return None
    return val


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

    total_steps = 4
    valid_kinds = {spec.kind for spec in PROVIDER_CATALOG}

    # ── Step 1: Choose AI Provider ──────────────────────────────────────────
    _step_header(
        out,
        1,
        total_steps,
        "Choose your AI provider",
        "Tip: No API key yet? Pick Google Gemini (free tier) or Ollama (local, free).",
    )

    chosen_kind = (provider or "").strip().lower()
    if chosen_kind and chosen_kind not in valid_kinds:
        raise ValueError(
            f"Unknown provider '{provider}'. Choose one of: {', '.join(sorted(valid_kinds))}."
        )

    # Only offer "keep current" for the plain interactive flow. An explicit
    # --provider/--model/--base-url means the caller wants to change those.
    current_provider = (
        _configured_provider_for_quickstart(svc, resolved_paths)
        if not chosen_kind and not model and not base_url and not yes
        else None
    )

    if not chosen_kind:
        if yes:
            best = svc.best_provider_from_env()
            chosen_kind = str(best["kind"]) if best else "anthropic"
            out.print(f"  [green]✓[/green] Auto-selected [bold]{chosen_kind}[/bold]")
        else:
            provider_options, default_idx = _build_provider_options(detected, current_provider)
            chosen_kind = select_option(
                out,
                "Select provider",
                provider_options,
                default_index=default_idx,
                interactive_arrows=interactive_arrows,
            )

    kept_provider: Any = None
    keep_current = chosen_kind == KEEP_CURRENT_PROVIDER and current_provider is not None
    if keep_current:
        kept_provider = current_provider
        chosen_kind = str(kept_provider.kind)
        out.print(
            f"  [green]✓[/green] Keeping [bold]{chosen_kind}[/bold] "
            f"([cyan]{kept_provider.model}[/cyan])"
        )

    # "Custom / self-hosted" is collected here, then folded into the ordinary
    # openai-compatible flow so the rest of setup is identical.
    custom_base_url: str | None = None
    custom_model: str | None = None
    if chosen_kind == CUSTOM_ENDPOINT_KIND:
        if base_url:
            custom_base_url = _normalize_base_url(base_url)
            custom_model = (model or "").strip() or None
        elif yes:
            raise ValueError(
                "The custom provider needs an endpoint. Pass --base-url, e.g. "
                "--provider custom --base-url http://127.0.0.1:1234/v1 --model <model-id>."
            )
        else:
            custom_base_url, custom_model = _prompt_custom_endpoint(out)
        chosen_kind = "openai-compatible"

    # ── Step 2: Credentials & Live Connectivity Verification ────────────────
    _step_header(
        out,
        2,
        total_steps,
        "Connect & verify credentials",
        "We verify your key/connection now so your very first message works.",
    )

    chosen_base_url: str | None = custom_base_url
    is_custom_endpoint = custom_base_url is not None
    if keep_current:
        chosen_base_url = getattr(kept_provider, "base_url", None)
        chosen_model = str(kept_provider.model)
    elif is_custom_endpoint:
        # Deliberately no provider default here: "gpt-4o-mini" is api.openai.com's
        # model, not whatever a local server serves. Leaving it blank lets the probe
        # fill it in from /v1/models.
        chosen_model = (model or "").strip() or custom_model or ""
    else:
        chosen_model = (model or "").strip() or default_model_for(chosen_kind)
    key_storage = "none"
    verified = False
    raw_key: str | None = None
    # BB-121: set when the user chose "Retry connection / re-enter key", so the next
    # iteration always prompts for a key instead of trusting a saved one.
    force_key_prompt = False

    while True:
        env_name = default_api_key_env_for(chosen_kind)
        raw_key = None

        if keep_current:
            key_storage = "existing"
            verified = True
            out.print("  [green]✓[/green] Using the saved provider credentials.")
            break
        if chosen_kind == "ollama":
            chosen_base_url = chosen_base_url or "http://127.0.0.1:11434/v1"
            if not yes:
                out.print(f"  Ollama endpoint: [cyan]{chosen_base_url}[/cyan]")
        elif is_custom_endpoint:
            # A self-hosted endpoint normally has no auth at all, so the key is
            # optional here. Never fall through to validate_provider(): it would
            # pick up OPENAI_API_KEY, which belongs to api.openai.com and must not
            # be sent to somebody's local server.
            out.print(f"  Endpoint: [cyan]{chosen_base_url}[/cyan]")
            if not yes:
                entered = Prompt.ask(
                    "  API key [dim](optional; press Enter for a local server with no auth)[/dim]",
                    password=True,
                    default="",
                    console=out,
                ).strip()
                if entered:
                    raw_key = entered
                    persist_res = persist_provider_api_key_with_fallback(
                        chosen_kind,
                        raw_key,
                        api_key_env=env_name,
                        paths=resolved_paths,
                    )
                    key_storage = persist_res.storage
                    out.print(
                        f"  [green]✓[/green] Saved [bold]{env_name}[/bold] to "
                        f"[cyan]{persist_res.location}[/cyan]"
                    )
        else:
            key_ok, key_msg = svc.validate_provider(kind=chosen_kind, api_key_env=env_name)
            # BB-121: after a failed probe the user asked to re-enter the key, so the
            # saved one must not short-circuit the prompt even if a store could not be
            # cleared (a locked keyring, or a key held by another process).
            if key_ok and not force_key_prompt:
                out.print(f"  [green]✓[/green] {key_msg}")
                key_storage = "existing"
            elif yes:
                out.print(f"  [yellow]⚠[/yellow] {key_msg}")
            else:
                portal = PROVIDER_KEY_URLS.get(chosen_kind, "")
                if portal:
                    out.print(f"  Get a key here: [link={portal}][cyan]{portal}[/cyan][/link]")
                # BB-121: a retry is about the key, not the endpoint, so do not make the
                # user re-answer the base URL they just supplied.
                if chosen_kind == "openai-compatible" and not force_key_prompt:
                    custom_url = Prompt.ask(
                        "  Custom base URL [dim](Enter for OpenAI default)[/dim]",
                        default="",
                        console=out,
                    ).strip()
                    if custom_url:
                        chosen_base_url = custom_url

                entered = Prompt.ask(
                    f"  Paste [bold]{env_name}[/bold] [dim](hidden; Enter to skip)[/dim]",
                    password=True,
                    default="",
                    console=out,
                ).strip()
                if entered:
                    raw_key = entered
                    persist_res = persist_provider_api_key_with_fallback(
                        chosen_kind,
                        raw_key,
                        api_key_env=env_name,
                        paths=resolved_paths,
                    )
                    key_storage = persist_res.storage
                    out.print(
                        f"  [green]✓[/green] Saved [bold]{env_name}[/bold] to "
                        f"[cyan]{persist_res.location}[/cyan]"
                    )
                else:
                    out.print(
                        f"  [yellow]⚠[/yellow] Skipped key entry. You can set it later with "
                        f"[bold]hachi secrets --set {env_name}=<key>[/bold]"
                    )

        # BB-121: the forced prompt has now been shown (or skipped), so a later
        # iteration goes back to trusting a saved key.
        force_key_prompt = False

        # Live verification (unless --yes / --skip-verify or user skipped entering a key).
        # A custom endpoint is probed even without a key: "no auth" is the normal
        # case for a local server, and verifying reachability is the whole point.
        has_cred = (
            is_custom_endpoint
            or chosen_kind == "ollama"
            or bool(raw_key)
            or key_storage == "existing"
        )
        if skip_verify or yes or not has_cred:
            if not has_cred and not yes:
                if not Confirm.ask(
                    "  Continue setup without an API key?", default=True, console=out
                ):
                    continue
            break

        with out.status(f"[cyan]Testing connection to {chosen_kind}...[/cyan]"):
            probe = probe_fn(
                kind=chosen_kind,
                api_key=raw_key,
                api_key_env=env_name or None,
                base_url=chosen_base_url,
            )

        if probe.ok:
            verified = True
            out.print(f"  [green]✓[/green] {probe.message}")
            # A custom endpoint can advertise its models; use them when the user
            # did not name one.
            if is_custom_endpoint and not chosen_model and probe.models:
                if len(probe.models) == 1:
                    chosen_model = probe.models[0]
                    out.print(f"  [green]✓[/green] Using model [bold]{chosen_model}[/bold]")
                else:
                    model_opts = [
                        SelectOption(value=m, label=m, description="offered by the server")
                        for m in probe.models[:10]
                    ]
                    chosen_model = select_option(
                        out,
                        "Select a model",
                        model_opts,
                        default_index=0,
                        interactive_arrows=interactive_arrows,
                    )
            # For Ollama, let the user pick from models actually pulled on their machine.
            if chosen_kind == "ollama" and probe.models:
                if chosen_model not in probe.models:
                    if len(probe.models) == 1:
                        chosen_model = probe.models[0]
                        out.print(
                            f"  [green]✓[/green] Using local model [bold]{chosen_model}[/bold]"
                        )
                    else:
                        model_opts = [
                            SelectOption(value=m, label=m, description="installed locally")
                            for m in probe.models[:10]
                        ]
                        chosen_model = select_option(
                            out,
                            "Select an installed Ollama model",
                            model_opts,
                            default_index=0,
                            interactive_arrows=interactive_arrows,
                        )
            break

        out.print(f"  [red]✗[/red] {probe.message}")
        recovery = select_option(
            out,
            "Connection check failed. What next?",
            [
                SelectOption("retry", "Retry connection / re-enter key"),
                SelectOption("switch", "Switch to a different provider"),
                SelectOption("skip", "Continue anyway (verify later with `hachi doctor`)"),
            ],
            default_index=0,
            interactive_arrows=interactive_arrows,
        )
        if recovery == "retry":
            # BB-121: clear every store, including os.environ. validate_provider()
            # also reads the OS keyring, so a rejected key left there makes the
            # next iteration report "API key found (keyring)" and skip the prompt,
            # and the user can't recover inside quickstart (issue #196).
            if env_name:
                cleared = forget_provider_api_key(
                    chosen_kind, api_key_env=env_name, paths=resolved_paths
                )
                if cleared:
                    out.print(
                        f"  [dim]Cleared the rejected [bold]{env_name}[/bold] from "
                        f"{', '.join(cleared)}.[/dim]"
                    )
            key_storage = "none"
            force_key_prompt = True
            continue
        if recovery == "switch":
            provider_options, default_idx = _build_provider_options(detected)
            chosen_kind = select_option(
                out,
                "Select provider",
                provider_options,
                default_index=default_idx,
                interactive_arrows=interactive_arrows,
            )
            if chosen_kind == CUSTOM_ENDPOINT_KIND:
                chosen_base_url, custom_model = _prompt_custom_endpoint(out)
                chosen_kind = "openai-compatible"
                is_custom_endpoint = True
                chosen_model = (model or "").strip() or custom_model
            else:
                chosen_model = default_model_for(chosen_kind)
                chosen_base_url = None
                is_custom_endpoint = False
            key_storage = "none"
            continue
        break

    # A custom endpoint whose server advertised no models still needs a model id.
    if is_custom_endpoint and not chosen_model:
        if yes:
            raise ValueError("The custom provider needs a model id. Pass --model <model-id>.")
        chosen_model = Prompt.ask(
            "  Model id [dim](the server did not advertise one)[/dim]",
            default="",
            console=out,
        ).strip()
        if not chosen_model:
            raise ValueError(
                "A model id is required for a custom endpoint. Run `hachi quickstart` "
                "again once you know the model name your server serves."
            )

    # ── Step 3: Safety Tier & Device Permissions ────────────────────────────
    _step_header(
        out,
        3,
        total_steps,
        "Safety & device permissions",
        "Enforced in code via device-permissions.og (not a system prompt).",
    )

    chosen_tier = (tier or "").strip().lower()
    if chosen_tier and chosen_tier not in {"sandbox", "guided", "unrestricted"}:
        raise ValueError(f"Invalid safety tier '{tier}'. Must be sandbox, guided, or unrestricted.")

    if not chosen_tier:
        if yes:
            chosen_tier = "guided"
            out.print("  [green]✓[/green] Safety tier: [bold]guided[/bold]")
        else:
            chosen_tier = select_option(
                out,
                "How much access should Hachi have?",
                list(SAFETY_OPTIONS),
                default_index=1,
                interactive_arrows=interactive_arrows,
            )

    allowed_paths: list[str] | None = None
    if chosen_tier == "guided" and not yes:
        home = Path.home()
        defaults_display = f"{home / 'Desktop'}, {home / 'Downloads'}, {home / 'Documents'}"
        out.print(f"  Default folders: [cyan]{defaults_display}[/cyan]")
        folder_input = Prompt.ask(
            "  Allowed folders [dim](comma-separated, or Enter for defaults)[/dim]",
            default="",
            console=out,
        ).strip()
        if folder_input:
            allowed_paths = [p.strip() for p in folder_input.split(",") if p.strip()]

    # ── Step 4: Optional Cost Guardrail & Save ──────────────────────────────
    _step_header(
        out,
        4,
        total_steps,
        "Budget guardrail & save",
        "Caps API spend. Hachi checks it before every LLM call.",
    )

    session_cap: float | None = None
    if not yes and chosen_kind != "ollama":
        while True:
            cap_raw = Prompt.ask(
                "  Per-session spend cap in USD [dim](e.g. 2.00, or Enter for unlimited)[/dim]",
                default="",
                console=out,
            ).strip()
            if not cap_raw:
                session_cap = None
                break
            try:
                session_cap = _parse_cost_cap(cap_raw)
                break
            except ValueError:
                out.print(
                    "  [yellow]Please enter a positive number (e.g. 1.50) or press Enter.[/yellow]"
                )

    if keep_current:
        # Preserve the exact credential wiring (custom env var + secret-store ref)
        # instead of replacing it with the kind's conventional OPENAI_API_KEY.
        provider_payload = {
            "kind": chosen_kind,
            "model": chosen_model,
            "api_key_env": getattr(kept_provider, "api_key_env", None),
            "api_key_ref": getattr(kept_provider, "api_key_ref", None),
        }
        if chosen_base_url:
            provider_payload["base_url"] = chosen_base_url
    else:
        conventional_env = default_api_key_env_for(chosen_kind) or None
        if is_custom_endpoint:
            # Only claim the conventional OPENAI_API_KEY when the user actually gave a
            # key. Otherwise a keyless local server would inherit a real OpenAI key that
            # happens to be exported in their environment.
            conventional_env = conventional_env if raw_key else None

        provider_payload = {
            "kind": chosen_kind,
            "model": chosen_model,
            "api_key_env": conventional_env,
        }
        if chosen_base_url:
            provider_payload["base_url"] = chosen_base_url

    answers: dict[str, Any] = {
        "provider": provider_payload,
        "permission_tier": chosen_tier,
    }
    if allowed_paths is not None:
        answers["allowed_paths"] = allowed_paths
    if session_cap is not None:
        answers["limits"] = {"max_session_cost_usd": session_cap}

    plan_payload = svc.build_tier_plan("recommended", answers)
    svc.apply_setup(plan_payload)

    # ── Readiness Summary ───────────────────────────────────────────────────
    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_column("Check", style="bold")
    summary.add_column("Value")
    summary.add_row(
        "[green]✓[/green] Provider",
        f"[cyan]{chosen_kind}[/cyan] ({chosen_model})"
        + (" [green]verified[/green]" if verified else " [dim](unverified)[/dim]"),
    )
    if chosen_base_url:
        summary.add_row("[green]✓[/green] Endpoint", f"[dim]{chosen_base_url}[/dim]")
    summary.add_row(
        "[green]✓[/green] Safety tier",
        f"[cyan]{chosen_tier}[/cyan] → [dim]{resolved_paths.permissions_file}[/dim]",
    )
    summary.add_row(
        "[green]✓[/green] Config",
        f"[dim]{resolved_paths.global_config_toml}[/dim]",
    )
    if session_cap is not None:
        summary.add_row("[green]✓[/green] Session cap", f"[cyan]${session_cap:.2f}[/cyan]")

    out.print()
    out.print(
        Panel(
            summary,
            title="[bold green]Hachi is ready![/bold green]",
            border_style="green",
            padding=(1, 2),
        )
    )

    out.print(
        "  [bold]Next commands:[/bold]\n"
        "    [cyan]hachi[/cyan]                 Start the terminal chat TUI\n"
        "    [cyan]hachi serve[/cyan]           Launch gateway + web UI (http://127.0.0.1:8787)\n"
        '    [cyan]hachi run --once "..."[/cyan] Run a single non-interactive task\n'
        "    [cyan]hachi doctor[/cyan]          Inspect health & diagnostics anytime\n"
    )

    next_action = "exit"
    if not yes and _supports_arrow_nav():
        next_action = select_option(
            out,
            "What would you like to do now?",
            [
                SelectOption("exit", "Exit to terminal", "Run `hachi` whenever you're ready"),
                SelectOption("run", "Start Hachi TUI now", "Open interactive chat right away"),
                SelectOption("serve", "Start Web UI server", "http://127.0.0.1:8787"),
            ],
            default_index=0,
            interactive_arrows=interactive_arrows,
        )

    return WizardResult(
        provider_kind=chosen_kind,
        model=chosen_model,
        permission_tier=chosen_tier,
        verified=verified,
        key_storage=key_storage,
        next_action=next_action,
        base_url=chosen_base_url,
    )
