"""The provider catalog and the helpers that offer, check, and collect a provider."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from rich.console import Console
from rich.prompt import Prompt

from hachi.cli.wizard._menu import SelectOption
from hachi.core.config import (
    HachiPaths,
    OnboardingService,
    default_api_key_env_for,
    load_effective_config,
    provider_requires_api_key,
)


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
            from hachi.core.security import create_default_secret_store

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
