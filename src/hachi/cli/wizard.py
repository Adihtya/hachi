"""Interactive inline CLI setup guide for Hachi.

Provides a stepped terminal setup flow (similar to ``gh auth login``,
``claude``, or ``create-vite``) that runs inline in the terminal scrollback:

- Pure stdlib + Rich (zero extra dependencies).
- Arrow-key interactive selector on POSIX (``termios``/``tty``) and Windows
  (``msvcrt``), degrading automatically to clean numbered prompts when piped,
  non-TTY, or inside a dumb terminal.
- Full provider catalog (Anthropic, OpenAI-compatible, Google Gemini free tier,
  OpenRouter, Groq, DeepSeek, Together, local Ollama) with live environment
  auto-detection badges.
- Masked API-key entry with verified OS keyring persistence (and automatic
  ``chmod 0600`` ``~/.config/hachi/.env`` fallback on headless machines).
- Live provider / Ollama connectivity probe with interactive retry / switch
  recovery so broken keys are caught before the user's first chat.
- Safety tier + allowed folders + optional per-session budget guardrail,
  writing BOTH ``settings.toml`` and ``device-permissions.og`` in one pass.
"""

from __future__ import annotations

import contextlib
import os
import select
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.rule import Rule
from rich.table import Table

from hachi.core.config_loader import load_effective_config
from hachi.core.onboarding import (
    PROVIDER_KEY_URLS,
    OnboardingService,
    ProviderProbeResult,
    default_api_key_env_for,
    default_model_for,
    forget_provider_api_key,
    persist_provider_api_key_with_fallback,
    probe_provider_connection,
    provider_requires_api_key,
)
from hachi.core.paths import HachiPaths, get_hachi_paths


@dataclass(frozen=True)
class SelectOption:
    """One selectable row in an inline menu."""

    value: str
    label: str
    description: str = ""
    badge: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    """Display metadata for one LLM provider in the setup guide."""

    kind: str
    label: str
    tagline: str
    env_flag: str
    free_hint: bool = False


PROVIDER_CATALOG: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        kind="anthropic",
        label="Anthropic (Claude)",
        tagline="Recommended. Most reliable tool use and .og skill following",
        env_flag="anthropic_env",
    ),
    ProviderSpec(
        kind="openai-compatible",
        label="OpenAI / Compatible",
        tagline="GPT-4o / o-series or any OpenAI-compatible endpoint",
        env_flag="openai_env",
    ),
    ProviderSpec(
        kind="gemini",
        label="Google Gemini",
        tagline="Generous free tier via Google AI Studio",
        env_flag="gemini_env",
        free_hint=True,
    ),
    ProviderSpec(
        kind="openrouter",
        label="OpenRouter",
        tagline="100+ models behind a single API key",
        env_flag="openrouter_env",
    ),
    ProviderSpec(
        kind="groq",
        label="Groq",
        tagline="Fast Llama inference, free developer tier",
        env_flag="groq_env",
        free_hint=True,
    ),
    ProviderSpec(
        kind="deepseek",
        label="DeepSeek",
        tagline="Low-cost reasoning & coding models",
        env_flag="deepseek_env",
    ),
    ProviderSpec(
        kind="together",
        label="Together AI",
        tagline="Hosted open-weight models",
        env_flag="together_env",
    ),
    ProviderSpec(
        kind="ollama",
        label="Ollama (Local, Free)",
        tagline="Private: runs locally on your machine, no API key",
        env_flag="ollama_cli",
        free_hint=True,
    ),
    ProviderSpec(
        kind="custom",
        label="Custom / self-hosted endpoint",
        tagline="Any OpenAI-compatible server over http (LM Studio, vLLM, llama.cpp)",
        env_flag="",
    ),
)

# The "custom" entry above is a UI affordance, not a provider kind. It configures
# an `openai-compatible` provider at a user-supplied base URL. That is the wire protocol
# every local inference server speaks (LM Studio, vLLM, llama.cpp's server,
# LocalAI, LiteLLM). Reusing the existing kind means no new provider plumbing in
# the client factory, router or registry.
CUSTOM_ENDPOINT_KIND = "custom"

CUSTOM_ENDPOINT_HINT = (
    "Any OpenAI-compatible server. Plain http:// is fine for a service running on "
    "this machine: http://127.0.0.1:1234/v1 (LM Studio), "
    "http://127.0.0.1:8000/v1 (vLLM), http://127.0.0.1:8080/v1 (llama.cpp), "
    "http://127.0.0.1:4000/v1 (LiteLLM proxy). Use https:// for a remote host."
)

# Sentinel value for the "keep the provider already in settings.toml" row.
KEEP_CURRENT_PROVIDER = "__keep_current__"


def _configured_provider_for_quickstart(svc: OnboardingService, paths: HachiPaths) -> Any | None:
    """Return the provider in settings.toml when it is complete and usable.

    ``quickstart`` is a reconfigure flow, so it offers the current provider first.
    Without this, re-running it starts at the provider menu, and choosing the same
    catalog kind re-uses that kind's *conventional* env var (e.g.
    ``OPENAI_API_KEY``) instead of the configured ``api_key_env``. That fails the
    key check and prompts for a base URL that was already saved. Offering the
    current provider keeps a working custom endpoint intact; a broken config
    still walks the user through setup.
    """
    if not paths.global_config_toml.exists():
        return None
    try:
        provider = load_effective_config(paths=paths).provider
    except Exception:
        return None

    kind = str(provider.kind or "").strip()
    model = str(provider.model or "").strip()
    if not kind or not model:
        return None

    env_name = (provider.api_key_env or default_api_key_env_for(kind) or "").strip()
    if not provider_requires_api_key(kind, base_url=provider.base_url, api_key_env=env_name):
        return provider

    # validate_provider checks the env var and the OS keyring by env-var name.
    key_ok, _ = svc.validate_provider(kind=kind, api_key_env=env_name or None)
    if key_ok:
        return provider
    # Some configs keep only api_key_ref; honor that too.
    if provider.api_key_ref:
        try:
            from hachi.core.secret_store import create_default_secret_store

            if create_default_secret_store(paths=paths).get(provider.api_key_ref):
                return provider
        except Exception:
            pass
    return None


def _normalize_base_url(raw: str) -> str:
    """Validate a user-supplied endpoint URL, defaulting a bare host to http.

    Only http(s) are accepted. The endpoint is called with the user's credentials
    attached, so ``file://`` and friends must never reach the HTTP client.
    """
    value = (raw or "").strip()
    if not value:
        raise ValueError("A base URL is required for a custom endpoint.")
    if "://" not in value:
        # People paste "127.0.0.1:11434/v1"; default it to http for local use.
        value = f"http://{value}"
    parsed = urlparse(value)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"Unsupported scheme '{parsed.scheme}'. Use http:// for a local service "
            "or https:// for a remote one."
        )
    if not parsed.netloc:
        raise ValueError("The base URL needs a host, e.g. http://127.0.0.1:1234/v1")
    return value.rstrip("/")


def _prompt_custom_endpoint(console: Console) -> tuple[str, str]:
    """Collect the base URL and optional model id for a custom endpoint."""
    console.print(f"  [dim]{CUSTOM_ENDPOINT_HINT}[/dim]")
    while True:
        raw = Prompt.ask(
            "  Base URL [dim](http:// is fine for a local service)[/dim]",
            default="",
            console=console,
        ).strip()
        try:
            base_url = _normalize_base_url(raw)
        except ValueError as exc:
            console.print(f"  [yellow]{exc}[/yellow]")
            continue
        break

    model = Prompt.ask(
        "  Model id [dim](Enter to auto-detect from the server)[/dim]",
        default="",
        console=console,
    ).strip()
    return base_url, model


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


def _supports_arrow_nav() -> bool:
    """Return True when stdin/stdout look like an interactive terminal supporting raw keys."""
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    if os.environ.get("HACHI_SIMPLE_PROMPTS", "").strip().lower() in {"1", "true", "yes"}:
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def _stdin_fd() -> int:
    """File descriptor the menu reads raw keystrokes from."""
    return sys.stdin.fileno()


@contextlib.contextmanager
def _menu_mode(fd: int) -> Iterator[bool]:
    r"""Put the terminal in cbreak mode ONCE for a whole menu, then restore it.

    Entering raw mode around each individual keypress breaks input twice over.
    ``tty.setraw`` defaults to ``TCSAFLUSH``, so every call *discards* whatever
    has already been typed: a key pressed while the menu redraws is silently
    dropped, and holding an arrow key loses presses. Meanwhile, in the cooked
    window between keys, the tty echoes those bytes as literal ``^[[B`` noise
    into the scrollback.

    ``setcbreak`` keeps output post-processing (a plain ``\n`` still returns the
    cursor) while turning off line buffering and echo, so queued keystrokes
    survive and nothing is echoed back.

    ``TCSANOW`` is deliberate. ``TCSAFLUSH`` discards the keystrokes, and
    ``TCSADRAIN`` (the conventional choice) *blocks* until
    the terminal's output queue drains, which never happens if the reading side
    is not consuming (a test pty, or a terminal paused with Ctrl+S). ``TCSANOW``
    preserves pending input and cannot block.

    Yields ``True`` when the mode was applied, and ``False`` when the fd is not a
    tty; the caller then falls back to clean numbered prompts.
    """
    if sys.platform == "win32":
        yield False
        return

    import termios
    import tty

    try:
        # tty.setcbreak returns the old settings only on Python 3.12 and later (BB-129).
        saved = termios.tcgetattr(fd)
        tty.setcbreak(fd, termios.TCSANOW)
    except (OSError, termios.error):
        yield False
        return
    try:
        yield True
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
        except (OSError, termios.error):
            pass


def _read_escape_tail(fd: int, timeout: float = 0.05) -> str:
    """Read the body of an escape sequence, or '' for a bare Escape press.

    Unconditionally reading two more bytes after ESC blocked forever when the
    user pressed Escape alone, which made the menu look frozen. Reading exactly
    two bytes is also wrong for longer sequences (``ESC [ 1 ; 5 A`` for
    Ctrl+arrow): the leftovers would be decoded as ordinary keypresses. So consume
    a whole CSI (``ESC [`` … final) or SS3 (``ESC O`` final) sequence, bounded by
    a short deadline so a lone Escape returns promptly.
    """
    buf = b""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except (OSError, ValueError):
            break
        if not ready:
            break
        try:
            chunk = os.read(fd, 1)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if len(buf) == 1:
            if buf not in (b"[", b"O"):
                break  # ESC followed by a plain character (Alt+key)
            continue
        if 0x40 <= buf[-1] <= 0x7E:
            break  # CSI/SS3 final byte terminates the sequence
    return buf.decode("utf-8", "replace")


def _read_key(fd: int) -> str:
    """Read one logical keypress: 'up', 'down', 'enter', 'esc', 'ctrl_c', or char.

    Expects ``fd`` to already be in cbreak mode (see :func:`_menu_mode`) and reads
    the descriptor directly rather than through ``sys.stdin``, so a half-arrived
    escape sequence can be timed out instead of blocking.
    """
    if sys.platform == "win32":
        import msvcrt

        ch = msvcrt.getwch()  # type: ignore[attr-defined]
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x03":
            return "ctrl_c"
        if ch == "\x1b":
            return "esc"
        if ch in ("\x00", "\xe0"):
            nxt = msvcrt.getwch()  # type: ignore[attr-defined]
            if nxt == "H":
                return "up"
            if nxt == "P":
                return "down"
            return ""
        return ch

    ch = os.read(fd, 1).decode("utf-8", "replace")
    if not ch:
        raise EOFError("terminal closed while waiting for a keystroke")
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        return "ctrl_c"
    if ch == "\x1b":
        seq = _read_escape_tail(fd)
        if seq in ("[A", "OA"):
            return "up"
        if seq in ("[B", "OB"):
            return "down"
        return "esc"
    return ch


def _arrow_select(
    console: Console,
    title: str,
    options: list[SelectOption],
    default_index: int = 0,
) -> str:
    """Inline arrow-key menu that redraws cleanly in place using ANSI cursor motion."""
    idx = max(0, min(default_index, len(options) - 1))

    def _render_lines(active: int) -> list[str]:
        lines: list[str] = []
        for i, opt in enumerate(options):
            pointer = "\033[1;36m❯\033[0m" if i == active else " "
            label = f"\033[1;36m{opt.label}\033[0m" if i == active else opt.label
            desc = f"  \033[2m{opt.description}\033[0m" if opt.description else ""
            badge = f"  \033[32m[{opt.badge}]\033[0m" if opt.badge else ""
            lines.append(f"  {pointer} {label}{badge}{desc}")
        return lines

    fd = _stdin_fd()
    with _menu_mode(fd):
        console.print(f"[bold]{title}[/bold]  [dim](↑/↓ to move, Enter to select)[/dim]")
        rendered = _render_lines(idx)
        sys.stdout.write("\n".join(rendered) + "\n")
        sys.stdout.flush()
        line_count = len(rendered)

        try:
            while True:
                key = _read_key(fd)
                if key == "ctrl_c":
                    raise KeyboardInterrupt
                if key == "up" or key == "k":
                    idx = (idx - 1) % len(options)
                elif key == "down" or key == "j":
                    idx = (idx + 1) % len(options)
                elif key == "enter":
                    # Collapse hint and leave clean selected summary in scrollback.
                    sys.stdout.write(f"\033[{line_count}A\033[J")
                    sys.stdout.flush()
                    chosen = options[idx]
                    console.print(f"  [green]✓[/green] [bold]{chosen.label}[/bold]")
                    return chosen.value
                elif key.isdigit():
                    num = int(key)
                    if 1 <= num <= len(options):
                        idx = num - 1
                else:
                    continue

                sys.stdout.write(f"\033[{line_count}A\033[J")
                rendered = _render_lines(idx)
                sys.stdout.write("\n".join(rendered) + "\n")
                sys.stdout.flush()
        except KeyboardInterrupt:
            # Collapse the menu the same way Enter does. Without this the whole
            # option list stays in the scrollback after Ctrl+C, so quitting the
            # wizard leaves a stale provider menu sitting above the terminal
            # prompt forever.
            sys.stdout.write(f"\033[{line_count}A\033[J")
            sys.stdout.flush()
            console.print("  [yellow]✗[/yellow] [dim]Setup cancelled[/dim]")
            raise


def select_option(
    console: Console,
    title: str,
    options: list[SelectOption],
    *,
    default_index: int = 0,
    interactive_arrows: bool | None = None,
) -> str:
    """Prompt the user to pick one option (arrow keys on TTY, numbered fallback otherwise)."""
    if not options:
        raise ValueError("options must not be empty")
    default_idx = max(0, min(default_index, len(options) - 1))

    use_arrows = _supports_arrow_nav() if interactive_arrows is None else interactive_arrows
    if use_arrows:
        try:
            return _arrow_select(console, title, options, default_index=default_idx)
        except KeyboardInterrupt:
            raise
        except Exception:
            # Fall back cleanly to numbered Rich prompt if terminal ioctl fails.
            pass

    console.print(f"\n[bold]{title}[/bold]")
    for i, opt in enumerate(options, start=1):
        badge = f" [green]({opt.badge})[/green]" if opt.badge else ""
        desc = f"  [dim]{opt.description}[/dim]" if opt.description else ""
        console.print(f"  [cyan]{i}[/cyan] [bold]{opt.label}[/bold]{badge}{desc}")

    valid = [str(i) for i in range(1, len(options) + 1)]
    pick = Prompt.ask("Choose", choices=valid, default=str(default_idx + 1), console=console)
    return options[int(pick) - 1].value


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


def _build_provider_options(
    detected: dict[str, Any], current_provider: Any | None = None
) -> tuple[list[SelectOption], int]:
    """Build selectable provider options and find the best default index.

    When *current_provider* is supplied (a working settings.toml entry), it is
    offered first and preselected, so re-running quickstart does not force the
    user to re-enter an endpoint/key they already configured.
    """
    options: list[SelectOption] = []
    default_idx = 0
    found_detected = False

    if current_provider is not None:
        endpoint = str(getattr(current_provider, "base_url", "") or "already configured")
        options.append(
            SelectOption(
                value=KEEP_CURRENT_PROVIDER,
                label=f"Keep current: {current_provider.kind} ({current_provider.model})",
                description=endpoint,
                badge="current ✓",
            )
        )
        found_detected = True

    for spec in PROVIDER_CATALOG:
        is_present = bool(detected.get(spec.env_flag))
        badge = ""
        if is_present:
            badge = "detected ✓"
            if not found_detected:
                default_idx = len(options)
                found_detected = True
        elif spec.free_hint:
            badge = "free tier"
        options.append(
            SelectOption(
                value=spec.kind,
                label=spec.label,
                description=spec.tagline,
                badge=badge,
            )
        )
    return options, default_idx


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
