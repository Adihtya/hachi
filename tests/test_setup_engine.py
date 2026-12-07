"""Tests for Commit 1: core setup engine reliability & live provider probes.

Regression coverage for:
- ``gemini`` is a valid ProviderKind in settings.toml (previously crashed Pydantic
  on ``load_effective_config`` after ``quick_setup(kind="gemini")``).
- ``apply_setup`` writes ``device-permissions.og`` alongside ``settings.toml`` so
  first-time users are not interrogated about safety tiers twice.
- ``persist_provider_api_key_with_fallback`` verifies keyring read-back and falls
  back to ``config_dir/.env`` with mode 0600 on headless machines.
- ``probe_provider_connection`` performs real HTTP verification against provider
  APIs (Anthropic, OpenAI-compat, Gemini, OpenRouter, Groq, DeepSeek, Together,
  Ollama) with clear actionable diagnostics on 401/402/429/ConnectError/timeout.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from hachi.core.config import (
    HachiPaths,
    OnboardingService,
    forget_provider_api_key,
    load_effective_config,
    persist_provider_api_key_with_fallback,
    probe_provider_connection,
)


def _paths(tmp_path: Path) -> HachiPaths:
    return HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )


# ── Regression 1: gemini is a valid ProviderKind in settings.toml ────────────


def test_quick_setup_persists_and_reloads_gemini(tmp_path: Path) -> None:
    """Previously ProviderKind Literal omitted 'gemini', so reloading crashed."""
    paths = _paths(tmp_path)
    service = OnboardingService(paths=paths)

    plan = service.quick_setup(kind="gemini", permission_tier="guided")
    assert plan.answers["provider"]["kind"] == "gemini"
    assert plan.answers["provider"]["model"] == "gemini-2.0-flash"

    loaded = load_effective_config(paths=paths)
    assert loaded.provider.kind == "gemini"
    assert loaded.provider.model == "gemini-2.0-flash"


# ── Regression 2: apply_setup writes device-permissions.og ───────────────────


def test_quick_setup_writes_device_permissions_og(tmp_path: Path) -> None:
    """Setup must write device-permissions.og so first `hachi run` doesn't re-ask."""
    paths = _paths(tmp_path)
    service = OnboardingService(paths=paths)
    assert not paths.permissions_file.exists()

    service.quick_setup(kind="ollama", permission_tier="sandbox")

    assert paths.permissions_file.exists()
    content = paths.permissions_file.read_text(encoding="utf-8")
    assert "tier=sandbox" in content


def test_apply_setup_writes_custom_allowed_paths_and_cost_cap(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    service = OnboardingService(paths=paths)
    custom = tmp_path / "work"
    custom.mkdir()

    plan = service.build_tier_plan(
        "recommended",
        {
            "provider": {"kind": "ollama", "model": "llama3.1"},
            "permission_tier": "guided",
            "allowed_paths": [str(custom)],
            "limits": {"max_session_cost_usd": 1.5},
        },
    )
    service.apply_setup(plan)

    assert paths.permissions_file.exists()
    perm_text = paths.permissions_file.read_text(encoding="utf-8")
    assert "tier=guided" in perm_text
    assert str(custom) in perm_text

    cfg = load_effective_config(paths=paths)
    assert cfg.limits.max_session_cost_usd == pytest.approx(1.5)


def test_apply_setup_preserves_existing_permissions_when_tier_unchanged_and_no_override(
    tmp_path: Path,
) -> None:
    """Re-running setup with custom paths already in device-permissions.og must not
    clobber them unless the user explicitly changed tier or passed allowed_paths."""
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.permissions_file.write_text("# custom hand-edited permissions\ntier=guided\n", "utf-8")

    service = OnboardingService(paths=paths)
    plan = service.build_tier_plan(
        "lightning",
        {"provider": {"kind": "ollama", "model": "llama3.1"}},
    )
    service.apply_setup(plan)

    assert "# custom hand-edited permissions" in paths.permissions_file.read_text("utf-8")


# ── Key persistence with verified keyring + .env fallback ────────────────────


def test_persist_key_uses_keyring_when_roundtrip_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    stored: dict[str, str] = {}
    fake_store = SimpleNamespace(
        set=lambda k, v: stored.__setitem__(k, v),
        get=lambda k: stored.get(k),
    )

    result = persist_provider_api_key_with_fallback(
        "anthropic",
        "sk-ant-test-key-1234",
        paths=paths,
        secret_store=fake_store,
    )
    assert result.env_name == "ANTHROPIC_API_KEY"
    assert result.storage == "keyring"
    assert stored["ANTHROPIC_API_KEY"] == "sk-ant-test-key-1234"
    assert os.environ.get("ANTHROPIC_API_KEY") == "sk-ant-test-key-1234"
    assert not (paths.config_dir / ".env").exists()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_persist_key_falls_back_to_dotenv_when_keyring_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    def _boom(_k: str, _v: str) -> None:
        raise RuntimeError("No keyring backend available")

    fake_store = SimpleNamespace(set=_boom, get=lambda _k: None)

    result = persist_provider_api_key_with_fallback(
        "groq",
        "gsk_live_fallback_test",
        paths=paths,
        secret_store=fake_store,
    )
    assert result.env_name == "GROQ_API_KEY"
    assert result.storage == "dotenv"
    env_file = paths.config_dir / ".env"
    assert env_file.exists()
    assert "GROQ_API_KEY=gsk_live_fallback_test" in env_file.read_text(encoding="utf-8")
    if sys.platform != "win32":
        mode = stat.S_IMODE(env_file.stat().st_mode)
        assert mode == 0o600
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


def test_persist_key_falls_back_to_dotenv_when_the_secret_store_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-170: a locked OS keychain must not hold the setup wizard hostage.

    macOS opens its unlock prompt inside the Security framework call, where Python
    cannot interrupt it, so the store write and its read-back run in a bounded
    worker and the key goes to the 0600 .env fallback when the worker is too slow.
    """
    from hachi.core.security import _bounded_store

    paths = _paths(tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(_bounded_store, "SECRET_STORE_TIMEOUT_S", 0.2)

    release = threading.Event()

    def _hang(_name: str, _value: str) -> None:
        release.wait(5.0)

    fake_store = SimpleNamespace(set=_hang, get=lambda _name: None)

    started = time.monotonic()
    try:
        result = persist_provider_api_key_with_fallback(
            "groq",
            "gsk_hang_test_key",
            paths=paths,
            secret_store=fake_store,
        )
    finally:
        release.set()
    elapsed = time.monotonic() - started

    assert result.storage == "dotenv", "a store that never answers must fall back to .env"
    assert elapsed < 2.0, f"the caller waited {elapsed:.1f}s for a store that never answered"
    env_file = paths.config_dir / ".env"
    assert "GROQ_API_KEY=gsk_hang_test_key" in env_file.read_text(encoding="utf-8")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


def test_a_dotenv_override_never_touches_the_os_keyring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HACHI_SECRET_STORE=dotenv`` bypasses the keyring completely."""
    paths = _paths(tmp_path)
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    touched: list[str] = []

    def _record(name: str, _value: str) -> None:
        touched.append(name)

    def _read(name: str) -> str | None:
        touched.append(name)
        return None

    fake_store = SimpleNamespace(set=_record, get=_read)

    result = persist_provider_api_key_with_fallback(
        "anthropic",
        "sk-ant-dotenv-only",
        paths=paths,
        secret_store=fake_store,
    )

    assert result.storage == "dotenv"
    assert touched == [], f"the keyring was used despite the override: {touched}"
    env_file = paths.config_dir / ".env"
    assert "ANTHROPIC_API_KEY=sk-ant-dotenv-only" in env_file.read_text(encoding="utf-8")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_the_dotenv_backend_is_a_store_that_never_asks_the_keyring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default store honors the override, so every reader sees the .env file."""
    from hachi.core.security import create_default_secret_store

    paths = _paths(tmp_path)
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    monkeypatch.setattr(
        "hachi.core.security._secret_store.keyring.set_password",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("keyring write")),
    )

    store = create_default_secret_store(paths=paths)
    store.set("ANTHROPIC_API_KEY", "sk-ant-store-only")

    assert store.get("ANTHROPIC_API_KEY") == "sk-ant-store-only"
    assert store.healthcheck()["backend"] == "dotenv"
    env_file = paths.config_dir / ".env"
    assert "ANTHROPIC_API_KEY=sk-ant-store-only" in env_file.read_text(encoding="utf-8")
    if sys.platform != "win32":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_an_unknown_secret_store_override_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typo in the override fails with the variable name, not a quiet keyring write."""
    from hachi.core.errors import ConfigError
    from hachi.core.security import read_secret_store_backend

    monkeypatch.setenv("HACHI_SECRET_STORE", "keychain")

    with pytest.raises(ConfigError, match="HACHI_SECRET_STORE"):
        read_secret_store_backend()


def test_a_secret_store_write_times_out_instead_of_hanging() -> None:
    """BB-170: the store write itself reports the timeout to its caller."""
    from hachi.core.security import SecretStoreTimeout, set_secret_with_timeout

    release = threading.Event()
    fake_store = SimpleNamespace(set=lambda _n, _v: release.wait(5.0), get=lambda _n: None)

    started = time.monotonic()
    try:
        with pytest.raises(SecretStoreTimeout):
            set_secret_with_timeout(
                fake_store,
                "ANTHROPIC_API_KEY",
                "sk-ant-slow",
                timeout_s=0.2,
            )
    finally:
        release.set()

    assert time.monotonic() - started < 2.0


# ── Live provider connectivity probes ────────────────────────────────────────


def test_probe_anthropic_200_succeeds() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-api-key") == "sk-ant-valid"
        assert request.url.path.endswith("/v1/models")
        return httpx.Response(200, json={"data": [{"id": "claude-haiku-4-5"}]})

    transport = httpx.MockTransport(_handler)
    res = probe_provider_connection(
        kind="anthropic",
        api_key="sk-ant-valid",
        transport=transport,
    )
    assert res.ok is True
    assert res.status_code == 200
    assert "claude-haiku-4-5" in res.models


def test_probe_anthropic_401_reports_invalid_key() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(401, json={"error": "invalid"}))
    res = probe_provider_connection(
        kind="anthropic",
        api_key="sk-ant-bad",
        transport=transport,
    )
    assert res.ok is False
    assert res.status_code == 401
    assert "invalid" in res.message.lower() or "rejected" in res.message.lower()


def test_probe_openai_compat_429_reports_quota_or_rate_limit() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(429, json={"error": "quota"}))
    res = probe_provider_connection(
        kind="openrouter",
        api_key="sk-or-test",
        transport=transport,
    )
    assert res.ok is False
    assert res.status_code == 429
    assert "rate" in res.message.lower() or "credit" in res.message.lower()


def test_probe_gemini_uses_bearer_and_parses_models() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer gm-key-1"
        assert "generativelanguage.googleapis.com" in str(request.url)
        return httpx.Response(200, json={"data": [{"id": "models/gemini-2.0-flash"}]})

    transport = httpx.MockTransport(_handler)
    res = probe_provider_connection(
        kind="gemini",
        api_key="gm-key-1",
        transport=transport,
    )
    assert res.ok is True
    assert res.models == ["gemini-2.0-flash"]


def test_probe_ollama_discovers_installed_models() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/api/tags")
        return httpx.Response(
            200,
            json={"models": [{"name": "llama3.1:8b"}, {"name": "qwen2.5:7b"}]},
        )

    transport = httpx.MockTransport(_handler)
    res = probe_provider_connection(
        kind="ollama",
        base_url="http://127.0.0.1:11434/v1",
        transport=transport,
    )
    assert res.ok is True
    assert res.models == ["llama3.1:8b", "qwen2.5:7b"]


def test_probe_ollama_zero_models_gives_pull_hint() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={"models": []}))
    res = probe_provider_connection(
        kind="ollama",
        base_url="http://127.0.0.1:11434/v1",
        transport=transport,
    )
    assert res.ok is False
    assert "ollama pull" in res.message.lower()


def test_probe_ollama_connection_refused_gives_serve_hint() -> None:
    def _refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    transport = httpx.MockTransport(_refused)
    res = probe_provider_connection(
        kind="ollama",
        base_url="http://127.0.0.1:11434/v1",
        transport=transport,
    )
    assert res.ok is False
    assert "ollama serve" in res.message.lower()


# ── BB-121: forgetting a rejected key must clear every store ────────────────


def test_forget_provider_api_key_clears_env_keyring_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected key must not survive in env, keyring, or .env (issue #196)."""
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    env_file = paths.config_dir / ".env"
    env_file.write_text("SOME_OTHER_KEY=keep-me\nOPENAI_API_KEY=sk-bad\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-bad")

    stored: dict[str, str] = {"OPENAI_API_KEY": "sk-bad"}
    fake_store = SimpleNamespace(
        set=lambda k, v: stored.__setitem__(k, v),
        get=lambda k: stored.get(k),
        delete=lambda k: stored.pop(k, None),
    )

    cleared = forget_provider_api_key(
        "openai-compatible",
        api_key_env="OPENAI_API_KEY",
        paths=paths,
        secret_store=fake_store,
    )

    # validate_provider() consults both of these, so both must be empty now.
    assert os.environ.get("OPENAI_API_KEY") is None
    assert fake_store.get("OPENAI_API_KEY") is None
    # Unrelated lines in the same .env survive.
    text = env_file.read_text(encoding="utf-8")
    assert "SOME_OTHER_KEY=keep-me" in text
    assert "OPENAI_API_KEY" not in text
    assert len(cleared) == 3


def test_forget_provider_api_key_reports_nothing_when_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    fake_store = SimpleNamespace(
        get=lambda _k: None, delete=lambda _k: None, set=lambda _k, _v: None
    )
    assert forget_provider_api_key("groq", paths=paths, secret_store=fake_store) == []
