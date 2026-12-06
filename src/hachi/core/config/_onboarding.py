from __future__ import annotations

import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from hachi.core.config._loader import load_effective_config, write_global_config
from hachi.core.config._paths import (
    HachiPaths,
    ensure_directories,
    get_hachi_paths,
)
from hachi.core.config._settings import PermissionTier, ProviderKind
from hachi.core.permissions import generate_permissions_og
from hachi.core.storage import atomic_write_json, quarantine_corrupt_file
from hachi.gateway.workspace import install_optional_skill_pack

SetupTier = Literal["lightning", "recommended", "enhanced", "power"]
SetupStep = Literal["welcome", "provider", "safety", "memory", "integrations", "advanced", "finish"]


class OnboardingState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    setup_version: int = 1
    selected_tier: str | None = None
    completed_steps: list[str] = Field(default_factory=list)
    last_seen_release: str | None = None
    migration_markers: dict[str, str] = Field(default_factory=dict)


class SetupPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tier: SetupTier
    steps: list[SetupStep] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
    enable_memory: bool = True
    show_integrations: bool = False
    show_advanced: bool = False


TIER_STEP_PLANS: dict[str, list[SetupStep]] = {
    "lightning": ["welcome", "provider", "safety", "finish"],
    "recommended": ["welcome", "provider", "safety", "memory", "finish"],
    "enhanced": ["welcome", "provider", "safety", "memory", "integrations", "finish"],
    "power": ["welcome", "provider", "safety", "memory", "integrations", "advanced", "finish"],
}


_PROVIDER_KINDS = {
    "anthropic",
    "openai-compatible",
    "openrouter",
    "groq",
    "together",
    "deepseek",
    "ollama",
    "gemini",
    "chatgpt-web",
}
_PERMISSION_TIERS = {"sandbox", "guided", "unrestricted"}

# Providers that require an API key (ollama runs locally and does not).
_KEYLESS_PROVIDERS = {"ollama"}


def provider_requires_api_key(
    kind: str, *, base_url: str | None = None, api_key_env: str | None = None
) -> bool:
    """Whether this provider configuration must resolve an API key to be usable.

    A self-hosted OpenAI-compatible endpoint is normally unauthenticated: the user
    points Hachi at a server on their own machine and configures no key reference.
    Demanding a key for that shape would bounce them back into setup on every boot
    even though the endpoint answers fine.
    """
    kind_n = (kind or "").strip().lower()
    if kind_n in _KEYLESS_PROVIDERS:
        return False
    if (base_url or "").strip() and not (api_key_env or "").strip():
        return False
    return True


# Sensible default model + the env var users are most likely to have set, per provider.
# Used by the conversational quickstart so non-technical users don't have to know
# model identifiers.
_PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "anthropic": {"model": "claude-haiku-4-5", "api_key_env": "ANTHROPIC_API_KEY"},
    "openai-compatible": {"model": "gpt-4o-mini", "api_key_env": "OPENAI_API_KEY"},
    "openrouter": {"model": "openai/gpt-4o-mini", "api_key_env": "OPENROUTER_API_KEY"},
    "groq": {"model": "llama-3.3-70b-versatile", "api_key_env": "GROQ_API_KEY"},
    "together": {
        "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "api_key_env": "TOGETHER_API_KEY",
    },
    "deepseek": {"model": "deepseek-chat", "api_key_env": "DEEPSEEK_API_KEY"},
    "ollama": {"model": "llama3.1", "api_key_env": ""},
    "gemini": {"model": "gemini-2.0-flash", "api_key_env": "GEMINI_API_KEY"},
    "chatgpt-web": {"model": "gpt-4o", "api_key_env": "CHATGPT_SESSION_TOKEN"},
}


def default_model_for(kind: str) -> str:
    """Return a reasonable default model id for a provider kind."""
    return _PROVIDER_DEFAULTS.get(kind.strip().lower(), {}).get("model", "")


def default_api_key_env_for(kind: str) -> str:
    """Return the conventional API-key env var name for a provider kind."""
    return _PROVIDER_DEFAULTS.get(kind.strip().lower(), {}).get("api_key_env", "")


def looks_like_env_var_name(value: str) -> bool:
    """True when ``value`` is shaped like an env-var NAME (UPPER_SNAKE), not a raw secret.

    Used to tell apart an ``api_key_ref`` that legitimately *references* a secret
    (e.g. ``"ANTHROPIC_API_KEY"``) from a raw key a client mistakenly placed in
    that field (e.g. ``"sk-ant-..."``, which has lowercase + hyphens).
    """
    return bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", (value or "").strip()))


@dataclass(frozen=True)
class KeyPersistResult:
    """Outcome of persisting a provider API key."""

    env_name: str | None
    storage: Literal["keyring", "dotenv", "env_only", "none"]
    location: str = ""


@dataclass(frozen=True)
class ProviderProbeResult:
    """Outcome of a live connectivity check against a configured LLM provider."""

    ok: bool
    message: str
    status_code: int | None = None
    latency_ms: int | None = None
    models: list[str] = field(default_factory=list)


# Key portal URLs displayed inline during guided setup when a user needs a key.
PROVIDER_KEY_URLS: dict[str, str] = {
    "anthropic": "https://console.anthropic.com/settings/keys",
    "openai-compatible": "https://platform.openai.com/api-keys",
    "gemini": "https://aistudio.google.com/apikey",
    "openrouter": "https://openrouter.ai/keys",
    "groq": "https://console.groq.com/keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "together": "https://api.together.xyz/settings/api-keys",
}

_PROVIDER_PROBE_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "openai-compatible": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "ollama": "http://127.0.0.1:11434/v1",
}


def _write_dotenv_key(env_file: Path, env_name: str, key_value: str) -> None:
    """Upsert ``env_name=key_value`` in *env_file* with restrictive POSIX perms (0600)."""
    env_file.parent.mkdir(parents=True, exist_ok=True)
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    filtered = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
    filtered.append(f"{env_name}={key_value}")
    env_file.write_text("\n".join(filtered) + "\n", encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(env_file, 0o600)
        except OSError:
            pass


def persist_provider_api_key_with_fallback(
    kind: str,
    raw_key: str,
    *,
    api_key_env: str | None = None,
    paths: HachiPaths | None = None,
    secret_store: Any | None = None,
) -> KeyPersistResult:
    """Persist a provider API key to the OS keyring, falling back to ``config_dir/.env``.

    Always exports the key into ``os.environ`` for the running process. Writes to
    the secret store and verifies read-back so silent keyring failures (common on
    headless Linux / WSL / containers) transparently fall back to a ``0600``
    ``.env`` file under ``paths.config_dir`` rather than losing the key on exit.
    """
    key = (raw_key or "").strip()
    if not key:
        return KeyPersistResult(env_name=None, storage="none")
    env_name = (api_key_env or default_api_key_env_for(kind) or "").strip()
    if not env_name:
        return KeyPersistResult(env_name=None, storage="none")

    os.environ[env_name] = key

    resolved_paths = paths if paths is not None else get_hachi_paths()
    try:
        store = secret_store
        if store is None:
            from hachi.core.secret_store import create_default_secret_store

            store = create_default_secret_store(paths=resolved_paths)
        store.set(env_name, key)
        if store.get(env_name) == key:
            return KeyPersistResult(
                env_name=env_name,
                storage="keyring",
                location="OS secret store (keyring)",
            )
    except Exception:
        pass

    env_file = resolved_paths.config_dir / ".env"
    try:
        _write_dotenv_key(env_file, env_name, key)
        return KeyPersistResult(
            env_name=env_name,
            storage="dotenv",
            location=str(env_file),
        )
    except OSError:
        return KeyPersistResult(
            env_name=env_name,
            storage="env_only",
            location="current session only",
        )


def _remove_dotenv_key(env_file: Path, env_name: str) -> bool:
    """Delete the ``env_name=...`` line from *env_file*. Returns True if one was removed."""
    if not env_file.exists():
        return False
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    kept = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
    if len(kept) == len(lines):
        return False
    try:
        env_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
    except OSError:
        return False
    return True


def forget_provider_api_key(
    kind: str,
    *,
    api_key_env: str | None = None,
    paths: HachiPaths | None = None,
    secret_store: Any | None = None,
) -> list[str]:
    """Remove a remembered provider API key from **every** store it may live in.

    A key rejected by a live probe must not survive anywhere, otherwise the next
    setup pass finds it again and silently re-uses it: ``validate_provider``
    checks the process env *and* the OS keyring, so clearing only ``os.environ``
    (the pre-BB-121 behavior) left the rejected key in place and the wizard
    skipped the "paste a key" prompt (issue #196).

    Clears, best effort, in this order:

    1. ``os.environ[env_name]`` for the running process;
    2. the OS secret store (keyring), verified by read-back;
    3. the ``0600`` ``config_dir/.env`` fallback written on headless machines.

    Returns a short human-readable list of the places a key was actually
    removed from, so the caller can tell the user what changed. An empty list
    means nothing was stored under that name.
    """
    env_name = (api_key_env or default_api_key_env_for(kind) or "").strip()
    if not env_name:
        return []

    resolved_paths = paths if paths is not None else get_hachi_paths()
    cleared: list[str] = []

    if os.environ.pop(env_name, None) is not None:
        cleared.append("this session's environment")

    try:
        store = secret_store
        if store is None:
            from hachi.core.secret_store import create_default_secret_store

            store = create_default_secret_store(paths=resolved_paths)
        # Only report the keyring when a key was actually there and is now gone;
        # "get() is None" alone is also true when nothing was ever stored.
        had_key = store.get(env_name) is not None
        store.delete(env_name)
        if had_key and store.get(env_name) is None:
            cleared.append("the OS secret store")
    except Exception:
        # A keyring that cannot delete is reported as "not cleared"; the caller
        # still forces the prompt, so a new key overwrites it either way.
        pass

    if _remove_dotenv_key(resolved_paths.config_dir / ".env", env_name):
        cleared.append(str(resolved_paths.config_dir / ".env"))

    return cleared


def persist_provider_api_key(
    kind: str,
    raw_key: str,
    *,
    api_key_env: str | None = None,
    secret_store: Any | None = None,
    paths: HachiPaths | None = None,
) -> str | None:
    """Persist a raw provider API key to the secret store + process env.

    Mirrors the TUI's paste-key flow: the key is written to the OS secret store
    (keyring) under the provider's conventional env-var name AND exported into
    ``os.environ`` for the running process, so the next LLM client build resolves
    it. The raw secret is never written to the config file; only the env-var
    *name* is (returned here, to be stored as ``api_key_ref`` / ``api_key_env``).

    Returns the env-var name, or ``None`` when there is nothing to persist
    (blank key, or a provider with no conventional env var).
    """
    return persist_provider_api_key_with_fallback(
        kind,
        raw_key,
        api_key_env=api_key_env,
        paths=paths,
        secret_store=secret_store,
    ).env_name


def _normalize_ollama_root(base_url: str | None) -> str:
    raw = (base_url or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").strip()
    raw = raw.rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


def probe_provider_connection(
    *,
    kind: str,
    api_key: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    timeout_s: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> ProviderProbeResult:
    """Verify live reachability & credentials for a provider before finishing setup.

    Performs a lightweight read-only metadata request (``/v1/models`` or Ollama
    ``/api/tags``) so invalid API keys, missing credits, or a stopped Ollama
    daemon are caught immediately with plain-English remediation instead of
    crashing on the user's first message.
    """
    kind_n = (kind or "").strip().lower()
    if kind_n not in _PROVIDER_KINDS:
        return ProviderProbeResult(
            ok=False,
            message=f"Unknown provider '{kind}'.",
        )

    # The endpoint is called with the user's credentials attached, so only
    # http(s) may be reached, never file:// or another local scheme.
    explicit_endpoint = bool((base_url or "").strip())
    if explicit_endpoint:
        scheme = urlparse(str(base_url)).scheme.lower()
        if scheme not in ("http", "https"):
            return ProviderProbeResult(
                ok=False,
                message=(
                    f"Unsupported base URL scheme '{scheme}' for {kind_n}. Use http:// "
                    "for a local service or https:// for a remote one."
                ),
            )

    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": True}
    if transport is not None:
        client_kwargs["transport"] = transport

    if kind_n == "ollama":
        root = _normalize_ollama_root(base_url)
        url = f"{root}/api/tags"
        start = time.monotonic()
        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.get(url)
            latency_ms = int((time.monotonic() - start) * 1000)
        except httpx.ConnectError:
            return ProviderProbeResult(
                ok=False,
                message=(
                    f"Could not reach Ollama at {root}. Start it with `ollama serve` "
                    "(or open the Ollama app) and retry."
                ),
            )
        except httpx.TimeoutException:
            return ProviderProbeResult(
                ok=False,
                message=f"Timed out connecting to Ollama at {root}. Check that it is running.",
            )
        except httpx.HTTPError as exc:
            return ProviderProbeResult(
                ok=False,
                message=f"Ollama connection error: {exc}",
            )

        if resp.status_code != 200:
            return ProviderProbeResult(
                ok=False,
                status_code=resp.status_code,
                latency_ms=latency_ms,
                message=f"Ollama returned HTTP {resp.status_code} at {url}.",
            )

        models: list[str] = []
        try:
            payload = resp.json()
            for item in payload.get("models", []) or []:
                name = str(item.get("name", "")).strip()
                if name:
                    models.append(name)
        except Exception:
            models = []

        if not models:
            return ProviderProbeResult(
                ok=False,
                status_code=200,
                latency_ms=latency_ms,
                models=[],
                message=(
                    "Ollama is running, but no models are installed yet. "
                    "Pull one first (e.g. `ollama pull llama3.1`) and retry."
                ),
            )

        return ProviderProbeResult(
            ok=True,
            status_code=200,
            latency_ms=latency_ms,
            models=models,
            message=f"Ollama connected ({len(models)} model(s) ready, {latency_ms}ms).",
        )

    # Cloud / OpenAI-compatible / Anthropic providers require a key.
    env_name = (api_key_env or default_api_key_env_for(kind_n)).strip()
    env_val = os.environ.get(env_name, "").strip() if env_name else ""
    resolved_key = (api_key or "").strip() or env_val
    if not resolved_key and env_name:
        try:
            from hachi.core.secret_store import create_default_secret_store

            stored = create_default_secret_store().get(env_name)
            if stored:
                resolved_key = stored.strip()
        except Exception:
            pass

    if not resolved_key and not explicit_endpoint:
        portal = PROVIDER_KEY_URLS.get(kind_n, "")
        hint = f" Get one at {portal}" if portal else ""
        return ProviderProbeResult(
            ok=False,
            message=f"No API key provided for {kind_n} ({env_name}).{hint}",
        )

    if kind_n == "anthropic":
        root = (base_url or _PROVIDER_PROBE_BASE_URLS["anthropic"]).rstrip("/")
        url = f"{root}/v1/models"
        headers: dict[str, str] = {"anthropic-version": "2023-06-01"}
        if resolved_key:
            headers["x-api-key"] = resolved_key
    else:
        resolved_base = (
            base_url or _PROVIDER_PROBE_BASE_URLS.get(kind_n, "https://api.openai.com/v1")
        ).rstrip("/")
        url = f"{resolved_base}/models"
        # A user-supplied endpoint may be an unauthenticated local server: send no
        # Authorization header rather than an empty bearer token.
        headers = {"Authorization": f"Bearer {resolved_key}"} if resolved_key else {}

    start = time.monotonic()
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, headers=headers)
        latency_ms = int((time.monotonic() - start) * 1000)
    except httpx.TimeoutException:
        return ProviderProbeResult(
            ok=False,
            message=f"Connection to {kind_n} timed out. Check your internet connection or proxy.",
        )
    except httpx.ConnectError:
        return ProviderProbeResult(
            ok=False,
            message=f"Could not reach {url}. Check your network connection or custom base URL.",
        )
    except httpx.HTTPError as exc:
        return ProviderProbeResult(
            ok=False,
            message=f"Network error contacting {kind_n}: {exc}",
        )

    if resp.status_code == 200:
        discovered: list[str] = []
        try:
            data = resp.json().get("data", []) or []
            for entry in data:
                mid = str(entry.get("id", "")).strip()
                if mid.startswith("models/"):
                    mid = mid[len("models/") :]
                if mid:
                    discovered.append(mid)
        except Exception:
            discovered = []
        return ProviderProbeResult(
            ok=True,
            status_code=200,
            latency_ms=latency_ms,
            models=discovered,
            message=f"Connected to {kind_n} ({latency_ms}ms).",
        )

    if resp.status_code in (401, 403):
        return ProviderProbeResult(
            ok=False,
            status_code=resp.status_code,
            latency_ms=latency_ms,
            message=(
                f"API key rejected by {kind_n} (HTTP {resp.status_code}). "
                "Double-check that you copied the full key without extra spaces."
            ),
        )

    if resp.status_code in (402, 429):
        return ProviderProbeResult(
            ok=False,
            status_code=resp.status_code,
            latency_ms=latency_ms,
            message=(
                f"{kind_n} returned HTTP {resp.status_code} "
                "(rate limited or insufficient credits). "
                "Check billing/quota on your provider dashboard."
            ),
        )

    return ProviderProbeResult(
        ok=False,
        status_code=resp.status_code,
        latency_ms=latency_ms,
        message=f"{kind_n} returned unexpected HTTP {resp.status_code} from {url}.",
    )


def resolve_provider_model(
    kind: str,
    model: str | None,
    *,
    previous_kind: str | None = None,
    previous_model: str | None = None,
) -> str:
    """Return a provider-appropriate model, preserving explicit overrides."""
    normalized_kind = kind.strip().lower()
    default_model = default_model_for(normalized_kind)
    resolved_model = (model or "").strip()
    previous_kind_n = previous_kind.strip().lower() if previous_kind else ""
    previous_model_n = previous_model.strip() if previous_model else ""

    if previous_kind_n and previous_model_n and normalized_kind != previous_kind_n:
        if not resolved_model or resolved_model == previous_model_n:
            return default_model or resolved_model or previous_model_n

    if resolved_model:
        return resolved_model
    return default_model or previous_model_n


class OnboardingService:
    def __init__(self, paths: HachiPaths | None = None):
        self.paths: HachiPaths = paths if paths is not None else get_hachi_paths()
        ensure_directories(self.paths)

    def resume_state(self) -> OnboardingState:
        path = self.paths.onboarding_state_file
        if not path.exists():
            return OnboardingState()

        try:
            return OnboardingState.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            # BB-51: quarantine the unparseable file BEFORE returning the empty
            # default, so the next save_state() can't silently clobber it.
            quarantine_corrupt_file(path)
            return OnboardingState()

    def save_state(self, state: OnboardingState) -> Path:
        dest: Path = self.paths.onboarding_state_file
        atomic_write_json(dest, state.model_dump(mode="json"))
        return dest

    def detect_environment(self, project_dir: Path | None = None) -> dict[str, Any]:
        """Probe the runtime environment for available providers and credentials.

        Returns a flat dict of boolean flags suitable for auto-selection logic.
        Keys ending in ``_env`` mean the corresponding API-key env var is set.
        Ollama is detected by CLI presence (no key needed).
        """
        return {
            "anthropic_env": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "openai_env": bool(os.environ.get("OPENAI_API_KEY")),
            "groq_env": bool(os.environ.get("GROQ_API_KEY")),
            "together_env": bool(os.environ.get("TOGETHER_API_KEY")),
            "deepseek_env": bool(os.environ.get("DEEPSEEK_API_KEY")),
            "openrouter_env": bool(os.environ.get("OPENROUTER_API_KEY")),
            "gemini_env": bool(
                os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_AI_API_KEY")
            ),
            "ollama_cli": shutil.which("ollama") is not None,
            "project_dir": str(project_dir) if project_dir else None,
        }

    def best_provider_from_env(self) -> dict[str, str] | None:
        """Return the highest-priority auto-detected provider config, or None.

        Priority (highest first):
        anthropic → openai-compatible → groq → together → deepseek → openrouter → gemini → ollama.
        Returns a provider dict ready for ``apply_setup`` / ``build_tier_plan``.
        """
        detected = self.detect_environment()
        if detected["anthropic_env"]:
            return {
                "kind": "anthropic",
                "model": _PROVIDER_DEFAULTS["anthropic"]["model"],
                "api_key_env": "ANTHROPIC_API_KEY",
            }
        if detected["openai_env"]:
            return {
                "kind": "openai-compatible",
                "model": _PROVIDER_DEFAULTS["openai-compatible"]["model"],
                "api_key_env": "OPENAI_API_KEY",
            }
        if detected["groq_env"]:
            return {
                "kind": "groq",
                "model": _PROVIDER_DEFAULTS["groq"]["model"],
                "api_key_env": "GROQ_API_KEY",
            }
        if detected["together_env"]:
            return {
                "kind": "together",
                "model": _PROVIDER_DEFAULTS["together"]["model"],
                "api_key_env": "TOGETHER_API_KEY",
            }
        if detected["deepseek_env"]:
            return {
                "kind": "deepseek",
                "model": _PROVIDER_DEFAULTS["deepseek"]["model"],
                "api_key_env": "DEEPSEEK_API_KEY",
            }
        if detected["openrouter_env"]:
            return {
                "kind": "openrouter",
                "model": _PROVIDER_DEFAULTS["openrouter"]["model"],
                "api_key_env": "OPENROUTER_API_KEY",
            }
        if detected["gemini_env"]:
            api_key_env = (
                "GEMINI_API_KEY" if os.environ.get("GEMINI_API_KEY") else "GOOGLE_AI_API_KEY"
            )
            return {
                "kind": "gemini",
                "model": _PROVIDER_DEFAULTS["gemini"]["model"],
                "api_key_env": api_key_env,
            }
        if detected["ollama_cli"]:
            return {
                "kind": "ollama",
                "base_url": "http://127.0.0.1:11434/v1",
                "model": _PROVIDER_DEFAULTS["ollama"]["model"],
            }
        return None

    def validate_provider(
        self,
        *,
        kind: str,
        api_key_env: str | None = None,
        api_key: str | None = None,
    ) -> tuple[bool, str]:
        """Check that a provider is usable BEFORE the first chat.

        Without this check, a missing/typo'd API key only surfaces when the agent
        first tries to answer, the most common stumbling block for non-technical
        users. This
        validates the provider kind and that an API key is actually resolvable
        (passed directly, or present in the named/conventional environment
        variable). Local providers (ollama) need no key.

        Returns ``(ok, message)`` where ``message`` is human-friendly guidance.
        """
        kind_n = (kind or "").strip().lower()
        if kind_n not in _PROVIDER_KINDS:
            return False, (
                f"Unknown provider '{kind}'. Choose one of: {', '.join(sorted(_PROVIDER_KINDS))}."
            )
        if kind_n in _KEYLESS_PROVIDERS:
            return True, "Local provider. No API key required."

        env_name = (api_key_env or default_api_key_env_for(kind_n)).strip()
        resolved = api_key or (os.environ.get(env_name) if env_name else None)
        # Also check the secret store (keyring): a key pasted during a prior
        # setup run is stored there and does not reappear in os.environ after a
        # restart, but the LLM client can still use it.
        if not resolved and env_name:
            try:
                from hachi.core.secret_store import create_default_secret_store

                resolved = create_default_secret_store().get(env_name)
            except Exception:
                pass
        if not resolved:
            return False, (
                f"No API key found for {kind_n}. Set it first, e.g.:\n"
                f"  export {env_name or 'YOUR_API_KEY_ENV'}=sk-...\n"
                "then re-run setup."
            )
        source = "keyring" if not os.environ.get(env_name) else env_name
        return True, f"API key found ({source})."

    def quick_setup(
        self,
        *,
        kind: str,
        model: str | None = None,
        api_key_env: str | None = None,
        permission_tier: str = "guided",
        enable_memory: bool = True,
        project_dir: Path | None = None,
    ) -> SetupPlan:
        """One-call conversational setup: pick provider + safety, persist, done.

        Wraps :meth:`build_tier_plan` + :meth:`apply_setup` with non-technical
        defaults (sensible model per provider, guided safety tier, memory on) so a
        brand-new user is ready after answering a couple of plain questions.
        """
        kind_n = (kind or "").strip().lower()
        if kind_n not in _PROVIDER_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(sorted(_PROVIDER_KINDS))}")
        resolved_model = (model or default_model_for(kind_n)).strip()
        resolved_env = (api_key_env or default_api_key_env_for(kind_n)).strip() or None

        answers = {
            "provider": {
                "kind": kind_n,
                "model": resolved_model,
                "api_key_env": resolved_env,
            },
            "permission_tier": permission_tier,
        }
        tier = "recommended" if enable_memory else "lightning"
        plan_payload = self.build_tier_plan(tier, answers)
        return self.apply_setup(plan_payload, project_dir=project_dir)

    def needs_setup(self, project_dir: Path | None = None) -> bool:
        config = load_effective_config(project_dir=project_dir, paths=self.paths)
        state = self.resume_state()

        provider_ready = bool(config.provider.kind and config.provider.model)
        tier_ready = bool(config.permissions.tier)
        completed = set(state.completed_steps)
        is_marked_done = {"provider", "safety"}.issubset(completed)

        if not (provider_ready and tier_ready and is_marked_done):
            return True

        # Even when setup is marked done, verify the provider key is actually
        # resolvable so we route the user back to Setup instead of booting into
        # a crash.  Keyless providers (Ollama) skip this check.
        kind = str(config.provider.kind).strip().lower()
        if provider_requires_api_key(
            kind,
            base_url=config.provider.base_url,
            api_key_env=config.provider.api_key_env,
        ):
            env_name = (config.provider.api_key_env or default_api_key_env_for(kind) or "").strip()
            api_key_ref = (config.provider.api_key_ref or "").strip()

            resolved: str | None = os.environ.get(env_name) if env_name else None
            if not resolved:
                lookup = api_key_ref or env_name
                if lookup:
                    try:
                        from hachi.core.secret_store import create_default_secret_store

                        resolved = create_default_secret_store().get(lookup)
                    except Exception:
                        pass
            if not resolved:
                return True

        return False

    def build_tier_plan(self, tier: str, answers: dict[str, Any]) -> dict[str, Any]:
        normalized_tier = str(tier).strip().lower()
        if normalized_tier not in TIER_STEP_PLANS:
            normalized_tier = "lightning"

        # Memory is core to the product, so enable it on ALL tiers, including
        # lightning.  The lightning tier stays fast and minimal (no memory
        # *setup step* in its flow) but the resulting config activates memory so
        # users who choose the fastest path still benefit from retention.
        return SetupPlan(
            tier=normalized_tier,  # type: ignore[arg-type]
            steps=TIER_STEP_PLANS[normalized_tier],
            answers=dict(answers),
            enable_memory=True,
            show_integrations=normalized_tier in {"enhanced", "power"},
            show_advanced=normalized_tier == "power",
        ).model_dump(mode="python")

    def apply_setup(
        self, plan_payload: dict[str, Any], project_dir: Path | None = None
    ) -> SetupPlan:
        plan = SetupPlan.model_validate(plan_payload)
        config = load_effective_config(project_dir=project_dir, paths=self.paths)
        current_provider_kind = str(config.provider.kind).strip()
        current_provider_model = str(config.provider.model).strip()

        provider = plan.answers.get("provider", {})
        if isinstance(provider, dict):
            kind = provider.get("kind")
            model = provider.get("model")
            base_url = provider.get("base_url")
            api_key = provider.get("api_key")
            api_key_env = provider.get("api_key_env")
            api_key_ref = provider.get("api_key_ref")

            if kind is not None:
                normalized_kind = str(kind).strip()
                if normalized_kind not in _PROVIDER_KINDS:
                    raise ValueError(
                        "provider.kind must be one of: anthropic, openai-compatible, ollama"
                    )
                config.provider.kind = cast(ProviderKind, normalized_kind)
            else:
                normalized_kind = current_provider_kind

            if model is not None:
                normalized_model = str(model).strip()
                if not normalized_model:
                    raise ValueError("provider.model cannot be empty")
                config.provider.model = resolve_provider_model(
                    normalized_kind,
                    normalized_model,
                    previous_kind=current_provider_kind,
                    previous_model=current_provider_model,
                )
            elif normalized_kind != current_provider_kind:
                config.provider.model = resolve_provider_model(
                    normalized_kind,
                    None,
                    previous_kind=current_provider_kind,
                    previous_model=current_provider_model,
                )
            if base_url is not None:
                config.provider.base_url = str(base_url).strip() or None

            # API key handling. The web wizard sends the raw key as `api_key`;
            # older clients sent it as `api_key_ref`. A raw secret must never land
            # in the config file: persist it to the secret store + process env
            # and record only the env-var NAME.
            raw_api_key = api_key
            if not raw_api_key and api_key_ref and not looks_like_env_var_name(str(api_key_ref)):
                raw_api_key = api_key_ref
                api_key_ref = None

            if api_key_env is not None:
                config.provider.api_key_env = str(api_key_env).strip() or None

            if raw_api_key:
                env_name = persist_provider_api_key(
                    normalized_kind,
                    str(raw_api_key),
                    api_key_env=config.provider.api_key_env,
                    paths=self.paths,
                )
                if env_name:
                    config.provider.api_key_ref = env_name
                    config.provider.api_key_env = env_name
            elif api_key_ref is not None:
                config.provider.api_key_ref = str(api_key_ref).strip() or None

        safety_tier = plan.answers.get("permission_tier")
        previous_tier = str(config.permissions.tier).strip()
        allowed_paths_raw = plan.answers.get("allowed_paths")
        custom_paths: list[str] | None = None
        if isinstance(allowed_paths_raw, list):
            cleaned_paths = [str(p).strip() for p in allowed_paths_raw if str(p).strip()]
            custom_paths = cleaned_paths or None

        if safety_tier is not None:
            normalized_tier = str(safety_tier).strip()
            if normalized_tier not in _PERMISSION_TIERS:
                raise ValueError("permission_tier must be one of: sandbox, guided, unrestricted")
            config.permissions.tier = cast(PermissionTier, normalized_tier)

        limits_answers = plan.answers.get("limits")
        if isinstance(limits_answers, dict):
            for limit_field in (
                "max_daily_cost_usd",
                "max_session_cost_usd",
                "max_turn_cost_usd",
            ):
                if limit_field in limits_answers:
                    raw_val = limits_answers[limit_field]
                    if raw_val is None:
                        setattr(config.limits, limit_field, None)
                    elif isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                        if float(raw_val) <= 0:
                            raise ValueError(f"limits.{limit_field} must be positive")
                        setattr(config.limits, limit_field, float(raw_val))
                    else:
                        raise ValueError(f"limits.{limit_field} must be a positive number")

        memory_answers = plan.answers.get("memory", {})
        if isinstance(memory_answers, dict):
            if "enable_session_history" in memory_answers:
                value = memory_answers["enable_session_history"]
                if not isinstance(value, bool):
                    raise ValueError("memory.enable_session_history must be a boolean")
                config.memory.enable_session_history = value
            if "enable_semantic_memory" in memory_answers:
                value = memory_answers["enable_semantic_memory"]
                if not isinstance(value, bool):
                    raise ValueError("memory.enable_semantic_memory must be a boolean")
                config.memory.enable_semantic_memory = value
        elif plan.enable_memory:
            config.memory.enable_session_history = True
            config.memory.enable_semantic_memory = True

        integrations = plan.answers.get("integrations", {})
        if isinstance(integrations, dict):
            for cap_id, cap_answer in integrations.items():
                if cap_id not in config.capabilities:
                    continue

                cap_state = config.capabilities[cap_id]
                if isinstance(cap_answer, dict):
                    if "enabled" in cap_answer:
                        enabled = cap_answer["enabled"]
                        if not isinstance(enabled, bool):
                            raise ValueError(f"integrations.{cap_id}.enabled must be a boolean")
                        cap_state.enabled = enabled
                    if "configured" in cap_answer:
                        configured = cap_answer["configured"]
                        if not isinstance(configured, bool):
                            raise ValueError(f"integrations.{cap_id}.configured must be a boolean")
                        cap_state.configured = configured
                else:
                    if not isinstance(cap_answer, bool):
                        raise ValueError(f"integrations.{cap_id} must be a boolean")
                    cap_state.enabled = cap_answer

                if cap_state.enabled:
                    install_optional_skill_pack(cap_id)

        write_global_config(config, paths=self.paths)

        # Ensure device-permissions.og stays in sync with settings.toml so the first
        # `hachi run` never pops up a second redundant permissions wizard. Preserve any
        # pre-existing hand-edited file when neither tier nor allowed_paths changed.
        perm_file = self.paths.permissions_file
        should_write_perms = (
            not perm_file.exists()
            or custom_paths is not None
            or (safety_tier is not None and config.permissions.tier != previous_tier)
        )
        if should_write_perms:
            perm_file.parent.mkdir(parents=True, exist_ok=True)
            perm_file.write_text(
                generate_permissions_og(config.permissions.tier, custom_paths),
                encoding="utf-8",
            )

        state = self.resume_state()
        state.selected_tier = plan.tier
        state.setup_version = max(state.setup_version, 1)
        for step in plan.steps:
            if (
                step in {"provider", "safety", "memory", "integrations", "advanced", "finish"}
                and step not in state.completed_steps
            ):
                state.completed_steps.append(step)
        self.save_state(state)

        return plan
