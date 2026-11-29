"""Tests for the inline CLI guided setup wizard (`wizard`, `quickstart`, `init`, `doctor`)."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.cli.wizard import PROVIDER_CATALOG, SelectOption, run_guided_setup, select_option
from hachi.core.config_loader import load_effective_config
from hachi.core.onboarding import OnboardingService, ProviderProbeResult
from hachi.core.paths import HachiPaths

runner = CliRunner()


def _paths(tmp_path: Path) -> HachiPaths:
    return HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )


def _console() -> tuple[Console, StringIO]:
    buf = StringIO()
    return Console(file=buf, force_terminal=False, width=100), buf


def test_select_option_numbered_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    console, buf = _console()
    monkeypatch.setattr("hachi.cli.wizard.Prompt.ask", lambda *_a, **_kw: "2")

    picked = select_option(
        console,
        "Pick one",
        [
            SelectOption("a", "Alpha", "first"),
            SelectOption("b", "Beta", "second", badge="recommended"),
        ],
        default_index=0,
        interactive_arrows=False,
    )
    assert picked == "b"
    out = buf.getvalue()
    assert "Alpha" in out
    assert "Beta" in out
    assert "recommended" in out


def test_run_guided_setup_non_interactive_yes_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    console, buf = _console()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    result = run_guided_setup(
        console=console,
        paths=paths,
        provider="anthropic",
        tier="sandbox",
        yes=True,
        interactive_arrows=False,
    )

    assert result.provider_kind == "anthropic"
    assert result.permission_tier == "sandbox"
    assert result.next_action == "exit"
    assert paths.global_config_toml.exists()
    assert paths.permissions_file.exists()
    assert "tier=sandbox" in paths.permissions_file.read_text(encoding="utf-8")
    assert "Hachi is ready!" in buf.getvalue()


def test_run_guided_setup_interactive_pastes_key_probes_and_saves_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    console, buf = _console()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_AI_API_KEY", raising=False)
    monkeypatch.setattr(
        "hachi.core.secret_store.create_default_secret_store",
        lambda *_a, **_kw: SimpleNamespace(
            set=lambda _k, _v: (_ for _ in ()).throw(RuntimeError("no keyring")),
            get=lambda _k: None,
        ),
    )

    # Interactive prompt sequence:
    # 1. provider menu -> "3" (Google Gemini)
    # 2. paste GEMINI_API_KEY -> "gm-live-key-test"
    # 3. safety tier menu -> "2" (Guided)
    # 4. allowed folders -> "" (defaults)
    # 5. session spend cap -> "$2.50"
    answers = iter(["3", "gm-live-key-test", "2", "", "$2.50"])
    monkeypatch.setattr("hachi.cli.wizard.Prompt.ask", lambda *_a, **_kw: next(answers))

    probed: list[dict[str, object]] = []

    def _fake_probe(**kwargs: object) -> ProviderProbeResult:
        probed.append(dict(kwargs))
        return ProviderProbeResult(
            ok=True,
            message="Connected to gemini (120ms).",
            status_code=200,
            latency_ms=120,
            models=["gemini-2.0-flash"],
        )

    result = run_guided_setup(
        console=console,
        paths=paths,
        probe_fn=_fake_probe,
        interactive_arrows=False,
    )

    assert result.provider_kind == "gemini"
    assert result.verified is True
    assert result.key_storage == "dotenv"
    assert len(probed) == 1
    assert probed[0]["kind"] == "gemini"
    assert probed[0]["api_key"] == "gm-live-key-test"

    cfg = load_effective_config(paths=paths)
    assert cfg.provider.kind == "gemini"
    assert cfg.permissions.tier == "guided"
    assert cfg.limits.max_session_cost_usd == pytest.approx(2.50)
    assert paths.permissions_file.exists()
    assert (paths.config_dir / ".env").exists()
    assert "GEMINI_API_KEY=gm-live-key-test" in (paths.config_dir / ".env").read_text("utf-8")
    assert "Connected to gemini" in buf.getvalue()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def test_run_guided_setup_failed_probe_allows_switching_to_ollama_and_picking_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    console, _buf = _console()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        "hachi.core.secret_store.create_default_secret_store",
        lambda *_a, **_kw: SimpleNamespace(
            set=lambda _k, _v: (_ for _ in ()).throw(RuntimeError("no keyring")),
            get=lambda _k: None,
        ),
    )

    ollama_index = str([p.kind for p in PROVIDER_CATALOG].index("ollama") + 1)

    # 1. Pick provider 1 (anthropic)
    # 2. Paste bad key
    # 3. Probe fails -> pick "2" (switch provider)
    # 4. Pick ollama
    # 5. Ollama probe returns 2 local models -> pick "2" (qwen2.5:7b)
    # 6. Pick safety tier "1" (sandbox)
    answers = iter(["1", "sk-bad-key", "2", ollama_index, "2", "1"])
    monkeypatch.setattr("hachi.cli.wizard.Prompt.ask", lambda *_a, **_kw: next(answers))

    def _fake_probe(**kwargs: object) -> ProviderProbeResult:
        if kwargs.get("kind") == "anthropic":
            return ProviderProbeResult(ok=False, status_code=401, message="API key rejected.")
        return ProviderProbeResult(
            ok=True,
            status_code=200,
            latency_ms=15,
            models=["llama3.1:8b", "qwen2.5:7b"],
            message="Ollama connected (2 model(s) ready, 15ms).",
        )

    result = run_guided_setup(
        console=console,
        paths=paths,
        probe_fn=_fake_probe,
        interactive_arrows=False,
    )

    assert result.provider_kind == "ollama"
    assert result.model == "qwen2.5:7b"
    assert result.verified is True
    assert result.permission_tier == "sandbox"
    cfg = load_effective_config(paths=paths)
    assert cfg.provider.kind == "ollama"
    assert cfg.provider.model == "qwen2.5:7b"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_cli_init_and_quickstart_non_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.main.ensure_workspace", lambda: None)

    for cmd in ("quickstart", "init"):
        res = runner.invoke(
            app,
            [cmd, "--provider", "ollama", "--tier", "guided", "--yes", "--skip-verify"],
        )
        assert res.exit_code == 0, res.output
        assert "Hachi is ready!" in res.output
        assert not OnboardingService(paths=paths).needs_setup()


def test_cli_doctor_fix_triggers_wizard_when_setup_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    for d in (config_dir, data_dir, state_dir):
        d.mkdir()
    settings_toml = config_dir / "settings.toml"

    fake_paths = SimpleNamespace(
        config_dir=config_dir,
        data_dir=data_dir,
        state_dir=state_dir,
        global_config_toml=settings_toml,
        skills_dir=data_dir / "skills",
    )
    fake_config = SimpleNamespace(
        provider=SimpleNamespace(kind="anthropic", model="claude-haiku-4-5", api_key_env=None),
        permissions=SimpleNamespace(tier="guided"),
    )

    class FakeService:
        def __init__(self, paths=None) -> None:
            self.paths = paths

        def needs_setup(self) -> bool:
            return True

        def validate_provider(self, *, kind, api_key_env=None):
            return (False, "No API key found for anthropic.")

        def detect_environment(self) -> dict[str, bool]:
            return {"anthropic_env": False}

    called = {"wizard": 0}
    monkeypatch.setattr("hachi.cli.main.get_hachi_paths", lambda: fake_paths)
    monkeypatch.setattr("hachi.cli.main.load_effective_config", lambda: fake_config)
    monkeypatch.setattr("hachi.cli.main.OnboardingService", FakeService)
    monkeypatch.setattr(
        "hachi.cli.main.create_default_secret_store",
        lambda paths=None: SimpleNamespace(
            healthcheck=lambda: {"backend": "memory", "status": "ok"}
        ),
    )
    monkeypatch.setattr(
        "hachi.cli.main._run_quickstart_wizard",
        lambda **_kw: called.__setitem__("wizard", called["wizard"] + 1),
    )

    res = runner.invoke(app, ["doctor", "--fix"])
    assert res.exit_code == 0, res.output
    assert "Action needed" in res.output
    assert called["wizard"] == 1
