"""Tests for the inline CLI guided setup wizard (`wizard`, `quickstart`, `init`, `doctor`)."""

from __future__ import annotations

import io
import os
import sys
import threading
import time
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.cli.wizard import PROVIDER_CATALOG, SelectOption, run_guided_setup, select_option
from hachi.cli.wizard import _menu as wizard_menu
from hachi.cli.wizard import _providers as wizard_providers
from hachi.cli.wizard._context import _SetupInputs
from hachi.cli.wizard._guided import _ask_next_action
from hachi.core.config import (
    HachiPaths,
    MemorySettings,
    OnboardingService,
    ProviderProbeResult,
    load_effective_config,
)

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


def _memory_secret_store(monkeypatch: pytest.MonkeyPatch, stored: dict[str, str]) -> None:
    """Point Hachi's secret store at *stored*, so no test touches the OS keyring."""
    monkeypatch.setattr(
        "hachi.core.security._secret_store.create_default_secret_store",
        lambda *_a, **_kw: SimpleNamespace(
            set=stored.__setitem__,
            get=stored.get,
            delete=lambda name: stored.pop(name, None),
        ),
    )


# ── keystroke handling in the arrow menu ────────────────────────────────────
#
# These lock two defects that unit tests could not see because they monkeypatch
# Prompt.ask and so never exercise the terminal path at all:
#
#   * raw mode was entered per keypress, and tty.setraw defaults to TCSAFLUSH,
#     so every keypress discarded whatever had been typed while the menu was
#     redrawing (and echoed it as literal "^[[B" into the scrollback);
#   * reading two bytes after ESC blocked forever, so a bare Escape hung the menu.


def _read_key_from(payload: bytes, monkeypatch: pytest.MonkeyPatch) -> str:
    """Decode a key using the active platform's real input-reading branch."""
    if sys.platform == "win32":
        import msvcrt

        windows_keys = {
            b"\x1b[A": ("\xe0", "H"),
            b"\x1b[B": ("\xe0", "P"),
            b"\r": ("\r",),
            b"\n": ("\n",),
            b"\x03": ("\x03",),
            b"k": ("k",),
            b"\x1b": ("\x1b",),
        }
        keys = iter(windows_keys[payload])
        monkeypatch.setattr(msvcrt, "getwch", lambda: next(keys))
        return wizard_menu._read_key(0)

    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, payload)
        return wizard_menu._read_key(read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_read_key_returns_esc_for_a_lone_escape(monkeypatch: pytest.MonkeyPatch) -> None:
    """ESC must not block waiting for two bytes that never arrive."""
    started = time.monotonic()
    key = _read_key_from(b"\x1b", monkeypatch)
    elapsed = time.monotonic() - started
    assert key == "esc"
    assert elapsed < 1.0, f"a bare Escape took {elapsed:.2f}s: it blocked instead of timing out"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"\x1b[A", "up"),
        (b"\x1b[B", "down"),
        (b"\r", "enter"),
        (b"\n", "enter"),
        (b"\x03", "ctrl_c"),
        (b"k", "k"),
    ],
)
def test_read_key_decodes_single_keypresses(
    payload: bytes, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _read_key_from(payload, monkeypatch) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="PTY terminal-mode behavior is POSIX-specific")
def test_arrow_menu_changes_terminal_mode_once_for_the_whole_menu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The menu must enter cbreak/raw once, not once per keypress.

    Per-keypress `tty.setraw` uses TCSAFLUSH, which flushes queued input. Keys
    typed during a redraw were therefore dropped, and a held arrow key lost
    presses. Every key here is queued *before* the menu reads anything.
    """
    import pty
    import tty

    master, slave = pty.openpty()
    mode_changes = {"count": 0}

    for name in ("setraw", "setcbreak"):
        real = getattr(tty, name)

        def counting(fd, when=None, _real=real, **_kw):  # noqa: ANN001
            mode_changes["count"] += 1
            return _real(fd) if when is None else _real(fd, when)

        monkeypatch.setattr(tty, name, counting)

    monkeypatch.setattr(wizard_menu, "_stdin_fd", lambda: slave)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    options = [
        SelectOption("a", "Alpha"),
        SelectOption("b", "Beta"),
        SelectOption("c", "Gamma"),
    ]

    result: dict[str, str] = {}

    def _drive() -> None:
        result["picked"] = select_option(
            Console(file=io.StringIO()),
            "Pick one",
            options,
            interactive_arrows=True,
        )

    # Two "down" presses and Enter are already waiting in the terminal queue.
    os.write(master, b"\x1b[B\x1b[B\r")
    worker = threading.Thread(target=_drive, daemon=True)
    try:
        worker.start()
        worker.join(timeout=5.0)
        if worker.is_alive():
            pytest.fail(
                "the arrow menu blocked: keystrokes queued before the read were "
                "discarded (TCSAFLUSH), which is exactly the dropped-input defect"
            )
    finally:
        os.close(master)
        os.close(slave)

    assert result["picked"] == "c", "both queued 'down' presses must advance the selection"
    assert mode_changes["count"] == 1, (
        f"terminal mode changed {mode_changes['count']} times for 3 keys; "
        "it must be entered once per menu, not once per keypress"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console input is Windows-specific")
def test_windows_arrow_menu_reads_console_keys_and_selects_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Windows menu path must decode extended console arrow keys."""
    import msvcrt

    keys = iter(["\xe0", "P", "\xe0", "P", "\r"])
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(msvcrt, "getwch", lambda: next(keys))
    monkeypatch.setattr(wizard_menu, "_stdin_fd", lambda: 0)
    monkeypatch.setattr(sys, "stdout", io.StringIO())

    options = [
        SelectOption("a", "Alpha"),
        SelectOption("b", "Beta"),
        SelectOption("c", "Gamma"),
    ]
    picked = select_option(
        Console(file=io.StringIO()),
        "Pick one",
        options,
        interactive_arrows=True,
    )
    assert picked == "c"


# ── custom / self-hosted provider ───────────────────────────────────────────


def test_normalize_base_url_accepts_http_and_bare_hosts() -> None:
    assert (
        wizard_providers._normalize_base_url("http://127.0.0.1:1234/v1")
        == "http://127.0.0.1:1234/v1"
    )
    assert (
        wizard_providers._normalize_base_url("https://llm.internal/v1/")
        == "https://llm.internal/v1"
    )
    # A bare host:port is what people paste; default it to http for local use.
    assert wizard_providers._normalize_base_url("127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "ftp://example.com/v1", "gopher://x", ""])
def test_normalize_base_url_rejects_non_http_schemes(bad: str) -> None:
    with pytest.raises(ValueError):
        wizard_providers._normalize_base_url(bad)


def test_custom_provider_entry_is_in_step_one() -> None:
    kinds = [spec.kind for spec in PROVIDER_CATALOG]
    assert "custom" in kinds, "step 1 must offer a custom / self-hosted endpoint"
    spec = next(s for s in PROVIDER_CATALOG if s.kind == "custom")
    assert "http" in spec.tagline.lower() or "local" in spec.tagline.lower()


def test_run_guided_setup_custom_endpoint_over_http_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local proxied inference server needs http and usually no API key."""
    paths = _paths(tmp_path)
    console, buf = _console()
    custom_index = str([p.kind for p in PROVIDER_CATALOG].index("custom") + 1)

    # 1 provider menu, 2 base URL, 3 model id, 4 API key (blank),
    # 5 safety tier (guided), 6 folders (defaults), 7 spend cap (none)
    answers = iter([custom_index, "http://127.0.0.1:1234/v1", "local-model", "", "2", "", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

    probed: list[dict[str, object]] = []

    def _fake_probe(**kwargs: object) -> ProviderProbeResult:
        probed.append(dict(kwargs))
        return ProviderProbeResult(
            ok=True,
            message="Connected to openai-compatible (4ms).",
            status_code=200,
            latency_ms=4,
            models=["local-model"],
        )

    result = run_guided_setup(
        console=console,
        paths=paths,
        probe_fn=_fake_probe,
        interactive_arrows=False,
    )

    assert result.provider_kind == "openai-compatible"
    assert result.base_url == "http://127.0.0.1:1234/v1"
    assert probed, "the custom endpoint must be probed before saving"
    assert probed[0]["base_url"] == "http://127.0.0.1:1234/v1"
    assert not probed[0]["api_key"], "no key must be sent to an unauthenticated local server"

    cfg = load_effective_config(paths=paths)
    assert cfg.provider.kind == "openai-compatible"
    assert cfg.provider.base_url == "http://127.0.0.1:1234/v1"
    assert cfg.provider.model == "local-model"
    assert cfg.provider.api_key_env is None, (
        "a keyless local endpoint must not claim OPENAI_API_KEY, which belongs to api.openai.com"
    )

    # The real regression: a keyless custom endpoint must not send the user back
    # into setup on every boot.
    assert OnboardingService(paths=paths).needs_setup() is False

    assert "Hachi is ready!" in buf.getvalue()


def test_quickstart_offers_to_keep_an_already_configured_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-running quickstart with a working config must not demand the endpoint again.

    Regression: the wizard ignored settings.toml entirely, so re-running setup
    always started from the provider menu. Choosing the matching catalog entry
    then re-used that kind's *conventional* env var (OPENAI_API_KEY) instead of
    the configured one, failed the key check, and asked for a custom base URL,
    even though a working endpoint was already saved.
    """
    paths = _paths(tmp_path)
    paths.config_dir.mkdir(parents=True)
    paths.global_config_toml.write_text(
        "\n".join(
            [
                "[provider]",
                'kind = "openai-compatible"',
                'model = "deepseek-v4.1-flash"',
                'base_url = "https://opencode.ai/zen/v1"',
                'api_key_env = "OPENCODE_API_KEY"',
                'api_key_ref = "OPENCODE_API_KEY"',
                "",
                "[permissions]",
                'tier = "guided"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")

    console, buf = _console()
    # 1 provider menu (keep current), 2 safety tier (guided), 3 folders
    # (defaults), 4 spend cap (unlimited).
    answers = iter(["1", "2", "", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

    def _unexpected_probe(**_kwargs: object) -> ProviderProbeResult:
        raise AssertionError("keeping the current provider must not re-probe the endpoint")

    result = run_guided_setup(
        console=console,
        paths=paths,
        probe_fn=_unexpected_probe,
        interactive_arrows=False,
    )

    output = buf.getvalue()
    assert "Keep current" in output, "the configured provider must be offered first"
    assert "Base URL" not in output, "an existing endpoint must not be requested again"
    assert "deepseek-v4.1-flash" in output
    assert result.provider_kind == "openai-compatible"
    assert result.model == "deepseek-v4.1-flash"
    assert result.base_url == "https://opencode.ai/zen/v1"
    assert result.verified is True

    cfg = load_effective_config(paths=paths)
    assert cfg.provider.kind == "openai-compatible"
    assert cfg.provider.model == "deepseek-v4.1-flash"
    assert cfg.provider.base_url == "https://opencode.ai/zen/v1"
    assert cfg.provider.api_key_env == "OPENCODE_API_KEY"
    assert cfg.provider.api_key_ref == "OPENCODE_API_KEY", (
        "saving the kept config must preserve the secret-store reference"
    )


def test_arrow_menu_collapses_itself_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl+C must not leave the whole option list in the scrollback.

    The handler used to write a bare newline, so quitting the wizard stranded a
    full provider menu above the shell prompt, so it looked like setup was still
    running.
    """
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    console_out = io.StringIO()  # console.print has its own stream

    options = [SelectOption("a", "Alpha"), SelectOption("b", "Beta"), SelectOption("c", "Gamma")]
    if sys.platform == "win32":
        import msvcrt

        monkeypatch.setattr(msvcrt, "getwch", lambda: "\x03")
        monkeypatch.setattr(wizard_menu, "_stdin_fd", lambda: 0)
    else:
        # A pipe avoids terminal line-discipline handling of Ctrl+C.
        read_fd, write_fd = os.pipe()
        monkeypatch.setattr(wizard_menu, "_stdin_fd", lambda: read_fd)
        os.write(write_fd, b"\x03")
    try:
        with pytest.raises(KeyboardInterrupt):
            select_option(
                Console(file=console_out),
                "Pick one",
                options,
                interactive_arrows=True,
            )
    finally:
        if sys.platform != "win32":
            os.close(read_fd)
            os.close(write_fd)

    written = out.getvalue()
    assert "\033[3A\033[J" in written, (
        "the three rendered option lines must be erased on cancel, "
        f"otherwise the menu stays on screen; wrote {written!r}"
    )
    assert "Setup cancelled" in console_out.getvalue(), (
        "the user needs a one-line confirmation that setup was cancelled"
    )
    for label in ("Alpha", "Beta", "Gamma"):
        assert label not in written.split("\033[3A")[-1], (
            f"{label!r} was re-printed after the collapse"
        )


def test_select_option_numbered_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    console, buf = _console()
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: "2")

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
        "hachi.core.security._secret_store.create_default_secret_store",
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
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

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
        "hachi.core.security._secret_store.create_default_secret_store",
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
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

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


def test_cli_quickstart_custom_provider_scripted(tmp_path: Path, monkeypatch) -> None:
    """The scripted path: --provider custom --base-url ... --model ... --yes."""
    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard._guided.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.commands.onboarding.ensure_workspace", lambda: None)

    res = runner.invoke(
        app,
        [
            "quickstart",
            "--provider",
            "custom",
            "--base-url",
            "http://127.0.0.1:1234/v1",
            "--model",
            "local-model",
            "--tier",
            "guided",
            "--yes",
            "--skip-verify",
        ],
    )
    assert res.exit_code == 0, res.output
    cfg = load_effective_config(paths=paths)
    assert cfg.provider.kind == "openai-compatible"
    assert cfg.provider.base_url == "http://127.0.0.1:1234/v1"
    assert cfg.provider.model == "local-model"
    assert cfg.provider.api_key_env is None


def test_cli_quickstart_custom_provider_requires_an_endpoint(tmp_path: Path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard._guided.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.commands.onboarding.ensure_workspace", lambda: None)

    res = runner.invoke(app, ["quickstart", "--provider", "custom", "--yes"])
    assert res.exit_code != 0
    assert "--base-url" in res.output, "the error must say how to pass the endpoint"


def test_cli_quickstart_rejects_unsafe_endpoint_scheme(tmp_path: Path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard._guided.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.commands.onboarding.ensure_workspace", lambda: None)

    res = runner.invoke(
        app,
        [
            "quickstart",
            "--provider",
            "custom",
            "--base-url",
            "file:///etc/passwd",
            "--model",
            "x",
            "--yes",
            "--skip-verify",
        ],
    )
    assert res.exit_code != 0
    assert "scheme" in res.output.lower()


def test_quickstart_serve_action_passes_real_values_not_typer_sentinels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Choosing "Open web UI" must hand ``serve()`` concrete values (#184).

    ``serve`` is a Typer command, so its declared defaults are ``OptionInfo``
    sentinels rather than real values. The quickstart hand-off called it bare,
    which forwarded a sentinel as ``host``; ``_is_loopback_host`` then died on
    ``host.strip()`` with ``AttributeError: 'OptionInfo' object has no attribute
    'strip'`` before the server ever bound a port.
    """
    import inspect

    from hachi.cli.commands import onboarding
    from hachi.cli.wizard import WizardResult

    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard._guided.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.commands.onboarding.ensure_workspace", lambda: None)
    monkeypatch.setattr(
        "hachi.cli.wizard.run_guided_setup",
        lambda **_kw: WizardResult(
            provider_kind="ollama",
            model="llama3",
            permission_tier="unrestricted",
            verified=True,
            key_storage="keyring",
            next_action="serve",
        ),
    )

    original_serve = onboarding.serve
    captured: dict[str, object] = {}

    def spy(*args: object, **kwargs: object) -> None:
        bound = inspect.signature(original_serve).bind(*args, **kwargs)
        captured.update(bound.arguments)

    monkeypatch.setattr(onboarding, "serve", spy)
    onboarding._run_quickstart_wizard()

    assert captured == {
        "host": "127.0.0.1",
        "port": 8787,
        "no_frontend": False,
        "open_browser": True,
    }, (
        f"quickstart handed serve() {captured!r}; the gateway host then reached "
        "host.strip() as a Typer OptionInfo sentinel, and the web UI must open "
        "in the browser"
    )


def test_cli_init_and_quickstart_non_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr("hachi.cli.wizard._guided.get_hachi_paths", lambda: paths)
    monkeypatch.setattr("hachi.cli.commands.onboarding.ensure_workspace", lambda: None)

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
        memory=MemorySettings(),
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
    monkeypatch.setattr("hachi.cli.commands.diagnostics.get_hachi_paths", lambda: fake_paths)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.OnboardingService", FakeService)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.create_default_secret_store",
        lambda paths=None: SimpleNamespace(
            healthcheck=lambda: {"backend": "memory", "status": "ok"}
        ),
    )
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics._run_quickstart_wizard",
        lambda **_kw: called.__setitem__("wizard", called["wizard"] + 1),
    )

    res = runner.invoke(app, ["doctor", "--fix"])
    assert res.exit_code == 0, res.output
    assert "Action needed" in res.output
    assert called["wizard"] == 1


# ── BB-121 / issue #196: retry must re-prompt for a replacement key ─────────


def test_retry_after_auth_failure_clears_the_key_and_prompts_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Choosing "Retry connection / re-enter key" must ask for a new key.

    Before BB-121 the retry branch popped only ``os.environ``. The rejected key
    was still in the secret store, ``validate_provider`` found it there, reported
    "API key found (keyring)", and the wizard silently re-probed the same bad
    key. The user could never recover inside quickstart (issue #196).
    """
    paths = _paths(tmp_path)
    console, out = _console()

    stored: dict[str, str] = {}
    fake_store = SimpleNamespace(
        set=lambda k, v: stored.__setitem__(k, v),
        get=lambda k: stored.get(k),
        delete=lambda k: stored.pop(k, None),
    )
    monkeypatch.setattr(
        "hachi.core.security._secret_store.create_default_secret_store",
        lambda *_a, **_kw: fake_store,
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    #  1. custom base URL      -> Enter (OpenAI default)
    #  2. paste a BAD key
    #  3. recovery menu        -> "1" = retry / re-enter key
    #  4. paste a GOOD key     <- the prompt the bug suppressed
    #  5. allowed folders      -> Enter (guided tier asks)
    #  6. per-session cap      -> Enter (unlimited)
    answers = iter(["", "sk-bad", "1", "sk-good", "", ""])
    asked: list[str] = []

    def _ask(prompt: str = "", *_a: object, **_kw: object) -> str:
        asked.append(str(prompt))
        return next(answers)

    monkeypatch.setattr("rich.prompt.Prompt.ask", _ask)

    probes: list[str | None] = []

    def _probe(**kwargs: object) -> ProviderProbeResult:
        probes.append(kwargs.get("api_key"))  # type: ignore[arg-type]
        if len(probes) == 1:
            return ProviderProbeResult(
                ok=False, status_code=401, message="API key rejected (HTTP 401)."
            )
        return ProviderProbeResult(
            ok=True, status_code=200, latency_ms=120, message="Connected (120ms)."
        )

    result = run_guided_setup(
        console=console,
        paths=paths,
        provider="openai-compatible",
        tier="guided",
        probe_fn=_probe,
        interactive_arrows=False,
    )

    key_prompts = [p for p in asked if "Paste" in p]
    assert len(key_prompts) == 2, f"retry did not re-prompt for a key: {asked!r}"
    assert probes == ["sk-bad", "sk-good"]
    assert stored.get("OPENAI_API_KEY") == "sk-good"
    assert result.verified is True
    assert "Cleared the rejected" in out.getvalue()

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


# ── the next-action menu after setup (#492) ────────────────────────────────


def _next_action_inputs(tmp_path: Path, console: Console, *, yes: bool = False) -> _SetupInputs:
    paths = _paths(tmp_path)
    return _SetupInputs(
        console=console,
        service=OnboardingService(paths=paths),
        paths=paths,
        detected={},
        model=None,
        yes=yes,
        skip_verify=False,
        interactive_arrows=False,
        probe_fn=lambda **_kwargs: ProviderProbeResult(ok=True, message="ok"),
    )


def _record_next_action_menu(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Patch the wizard menu so it records the offer and picks the default row."""
    seen: dict[str, object] = {}

    def _select(
        _console: Console,
        _title: str,
        options: list[SelectOption],
        *,
        default_index: int = 0,
        interactive_arrows: bool | None = None,
    ) -> str:
        seen["values"] = [option.value for option in options]
        seen["labels"] = [option.label for option in options]
        seen["default_index"] = default_index
        return options[default_index].value

    monkeypatch.setattr("hachi.cli.wizard._guided.select_option", _select)
    monkeypatch.setattr("hachi.cli.wizard._guided._supports_arrow_nav", lambda: True)
    return seen


def test_the_next_action_menu_opens_the_web_ui_first_when_a_build_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The web UI is the surface a new user should land on after setup."""
    console, _buf = _console()
    seen = _record_next_action_menu(monkeypatch)
    monkeypatch.setattr(
        "hachi.cli.wizard._guided.find_frontend_dist", lambda: Path("/checkout/frontend/dist")
    )

    action = _ask_next_action(_next_action_inputs(tmp_path, console))

    assert action == "serve"
    assert seen["values"] == ["serve", "run", "exit"]
    assert seen["default_index"] == 0, "the web UI must be the default choice"
    assert seen["labels"][0] == "Open web UI"


def test_the_next_action_menu_falls_back_to_the_tui_without_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no build, `hachi serve` would answer with nothing, so the TUI is the default."""
    console, _buf = _console()
    seen = _record_next_action_menu(monkeypatch)
    monkeypatch.setattr("hachi.cli.wizard._guided.find_frontend_dist", lambda: None)

    action = _ask_next_action(_next_action_inputs(tmp_path, console))

    assert action == "run"
    assert seen["values"] == ["run", "exit"]
    assert seen["labels"][0] == "Start Hachi TUI now"
    assert seen["default_index"] == 0


def test_the_next_action_menu_is_skipped_in_a_non_interactive_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--yes` and a redirected terminal must not prompt, block, or open a browser."""
    console, _buf = _console()
    seen = _record_next_action_menu(monkeypatch)

    assert _ask_next_action(_next_action_inputs(tmp_path, console, yes=True)) == "exit"
    monkeypatch.setattr("hachi.cli.wizard._guided._supports_arrow_nav", lambda: False)
    assert _ask_next_action(_next_action_inputs(tmp_path, console)) == "exit"
    assert seen == {}, "a non-interactive setup must not offer a next action"


# ── BB-171 / issue #494: a key is stored only after the provider accepts it ──


def test_a_rejected_key_is_never_written_to_a_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-171: the wizard must verify a key before it persists it anywhere.

    Writing to the OS keyring on paste is what froze the wizard on macOS: a locked
    Keychain opens a prompt inside a blocking OS call, and the masked prompt gives
    no sign that anything happened.
    """
    paths = _paths(tmp_path)
    console, _out = _console()
    attempted: list[str] = []

    def _refuse(name: str, _value: str) -> None:
        attempted.append(name)
        raise RuntimeError("No keyring backend available")

    monkeypatch.setattr(
        "hachi.core.security._secret_store.create_default_secret_store",
        lambda *_a, **_kw: SimpleNamespace(
            set=_refuse,
            get=lambda _name: None,
            delete=lambda _name: None,
        ),
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    # 1 paste the rejected key, 2 recovery menu -> "3" continue anyway,
    # 3 allowed folders -> Enter, 4 per-session cap -> Enter
    answers = iter(["sk-ant-rejected", "3", "", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

    result = run_guided_setup(
        console=console,
        paths=paths,
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_kw: ProviderProbeResult(
            ok=False, status_code=401, message="API key rejected by anthropic (HTTP 401)."
        ),
        interactive_arrows=False,
    )

    assert attempted == [], "a key the provider rejected must not be sent to a store"
    env_file = paths.config_dir / ".env"
    written = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    assert "ANTHROPIC_API_KEY" not in written, f"the rejected key reached {env_file}: {written!r}"
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert result.verified is False
    assert "sk-ant-rejected" not in _out.getvalue()


def test_an_empty_hidden_paste_offers_a_visible_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-171: a paste the terminal drops must not look like an empty Enter.

    The paste prompt is masked, so nothing on screen tells the user whether the
    key arrived. An empty read now offers one retry where the key is visible.
    """
    paths = _paths(tmp_path)
    console, out = _console()
    stored: dict[str, str] = {}
    _memory_secret_store(monkeypatch, stored)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    # 1 hidden paste reads nothing, 2 visible retry, 3 allowed folders, 4 cap
    answers = iter(["", "sk-ant-retried", "", ""])
    asked: list[tuple[str, bool]] = []

    def _ask(prompt: str = "", *_a: object, **kwargs: object) -> str:
        asked.append((str(prompt), bool(kwargs.get("password"))))
        return next(answers)

    monkeypatch.setattr("rich.prompt.Prompt.ask", _ask)

    result = run_guided_setup(
        console=console,
        paths=paths,
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_kw: ProviderProbeResult(
            ok=True, status_code=200, latency_ms=120, message="Connected to anthropic (120ms)."
        ),
        interactive_arrows=False,
    )

    paste_prompts = [(prompt, hidden) for prompt, hidden in asked if "Paste" in prompt]
    assert len(paste_prompts) == 2, f"an empty hidden read must offer a retry: {asked!r}"
    assert paste_prompts[0][1] is True, "the first paste prompt stays hidden"
    assert paste_prompts[1][1] is False, "the retry must show what is typed"
    assert stored.get("ANTHROPIC_API_KEY") == "sk-ant-retried"
    assert result.verified is True
    assert "sk-ant-retried" not in out.getvalue(), "the raw key must never be echoed"


def test_the_wizard_confirms_a_received_key_and_where_it_went(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-171: the user sees that the paste arrived, and where the key was stored."""
    paths = _paths(tmp_path)
    console, out = _console()
    stored: dict[str, str] = {}
    _memory_secret_store(monkeypatch, stored)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    answers = iter(["sk-ant-live-key", "", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))

    result = run_guided_setup(
        console=console,
        paths=paths,
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_kw: ProviderProbeResult(
            ok=True, status_code=200, latency_ms=120, message="Connected to anthropic (120ms)."
        ),
        interactive_arrows=False,
    )

    output = out.getvalue()
    assert "Received" in output, "the masked prompt must confirm that the key arrived"
    assert "Saved ANTHROPIC_API_KEY" in output
    assert "sk-ant-live-key" not in output, "the raw key must never be echoed"
    assert result.key_storage == "keyring"
