from __future__ import annotations

import json
import webbrowser
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from hachi.cli.first_run import _apply_quick_setup_if_needed
from hachi.cli.frontend_build import _checkout_root
from hachi.cli.main import app
from hachi.core.config import MemorySettings
from hachi.core.memory import describe_backend

runner = CliRunner()


def test_gateway_command_starts_and_stops_server(monkeypatch) -> None:
    server_state: dict[str, object] = {
        "started": False,
        "stopped": False,
        "host": None,
        "port": None,
    }

    class FakeServer:
        def __init__(
            self, _control_plane, host: str, port: int, auth_token: str | None = None
        ) -> None:
            server_state["host"] = host
            server_state["port"] = port
            server_state["auth_token"] = auth_token

        def start(self) -> int:
            server_state["started"] = True
            return 9001

        def stop(self) -> None:
            server_state["stopped"] = True

    def _raise_interrupt() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.gateway_server.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.gateway_server.GatewayHTTPServer", FakeServer)
    monkeypatch.setattr("hachi.cli.gateway_server._wait_until_interrupted", _raise_interrupt)
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "test-token")

    result = runner.invoke(app, ["gateway", "--host", "0.0.0.0", "--port", "9000"])

    assert result.exit_code == 0
    assert server_state["started"] is True
    assert server_state["stopped"] is True
    assert server_state["host"] == "0.0.0.0"
    assert server_state["port"] == 9000
    assert server_state["auth_token"] == "test-token"


_OAUTH_FLAG = "HACHI_OAUTH_NONINTERACTIVE"


def _clear_oauth_flag(monkeypatch) -> None:
    """Start without the flag, and restore whatever was there when the test ends."""
    monkeypatch.setenv(_OAUTH_FLAG, "placeholder")
    monkeypatch.delenv(_OAUTH_FLAG)


def _gateway_fakes(monkeypatch) -> None:
    class FakeServer:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def start(self) -> int:
            return 9001

        def stop(self) -> None:
            pass

    def _raise_interrupt() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.gateway_server.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.gateway_server.GatewayHTTPServer", FakeServer)
    monkeypatch.setattr("hachi.cli.gateway_server._wait_until_interrupted", _raise_interrupt)
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "test-token")


def test_gateway_command_marks_the_process_headless_for_oauth(monkeypatch) -> None:
    import os

    _clear_oauth_flag(monkeypatch)
    _gateway_fakes(monkeypatch)

    result = runner.invoke(app, ["gateway", "--port", "9000"])

    assert result.exit_code == 0
    assert os.environ.get(_OAUTH_FLAG) == "1"


def test_gateway_command_keeps_an_oauth_flag_the_user_set(monkeypatch) -> None:
    import os

    monkeypatch.setenv(_OAUTH_FLAG, "0")
    _gateway_fakes(monkeypatch)

    result = runner.invoke(app, ["gateway", "--port", "9000"])

    assert result.exit_code == 0
    assert os.environ.get(_OAUTH_FLAG) == "0"


def test_gateway_command_returns_error_when_server_fails(monkeypatch) -> None:
    class FailingServer:
        def __init__(
            self, _control_plane, host: str, port: int, auth_token: str | None = None
        ) -> None:
            self._host = host
            self._port = port
            self._auth_token = auth_token

        def start(self) -> int:
            raise OSError("port already in use")

        def stop(self) -> None:
            return None

    monkeypatch.setattr("hachi.cli.gateway_server.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.gateway_server.GatewayHTTPServer", FailingServer)

    result = runner.invoke(app, ["gateway", "--port", "9000"])

    assert result.exit_code == 1
    assert "Failed to start gateway server" in result.stdout


def test_gateway_command_requires_auth_token_for_non_loopback_host(monkeypatch) -> None:
    monkeypatch.setattr("hachi.cli.gateway_server.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._pre_flight_check", lambda: True)
    monkeypatch.delenv("HACHI_GATEWAY_API_TOKEN", raising=False)

    result = runner.invoke(app, ["gateway", "--host", "0.0.0.0", "--port", "9000"])

    assert result.exit_code == 1
    assert "HACHI_GATEWAY_API_TOKEN_FILE" in result.stdout


def test_gateway_command_reads_auth_token_from_file(monkeypatch, tmp_path: Path) -> None:
    server_state: dict[str, object] = {}
    token_file = tmp_path / "gateway-token.txt"
    token_file.write_text("file-secret-token", encoding="utf-8")

    class FakeServer:
        def __init__(
            self, _control_plane, host: str, port: int, auth_token: str | None = None
        ) -> None:
            server_state["host"] = host
            server_state["port"] = port
            server_state["auth_token"] = auth_token

        def start(self) -> int:
            return 9001

        def stop(self) -> None:
            return None

    def _raise_interrupt() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.gateway_server.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.gateway_server._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.gateway_server.GatewayHTTPServer", FakeServer)
    monkeypatch.setattr("hachi.cli.gateway_server._wait_until_interrupted", _raise_interrupt)
    monkeypatch.delenv("HACHI_GATEWAY_API_TOKEN", raising=False)
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN_FILE", str(token_file))

    result = runner.invoke(app, ["gateway", "--host", "0.0.0.0", "--port", "9000"])

    assert result.exit_code == 0
    assert server_state["auth_token"] == "file-secret-token"


def test_gateway_command_passes_runtime_flag(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _fake_run_gateway_http_server(host: str, port: int, attach_runtime: bool) -> None:
        captured["host"] = host
        captured["port"] = port
        captured["attach_runtime"] = attach_runtime

    monkeypatch.setattr(
        "hachi.cli.commands.gateway._run_gateway_http_server", _fake_run_gateway_http_server
    )

    result = runner.invoke(app, ["gateway", "--port", "8999", "--no-runtime"])

    assert result.exit_code == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8999
    assert captured["attach_runtime"] is False


class _ServeFakes:
    """Patch the pieces of `hachi serve` that would open a socket, wait, or ask for setup."""

    def __init__(self, monkeypatch, port: int) -> None:
        self.order: list[str] = []
        calls = self.order

        class FakeServer:
            def __init__(self, _control_plane: object, *_args: object, **_kwargs: object) -> None:
                return None

            def start(self) -> int:
                calls.append("start")
                return port

            def stop(self) -> None:
                calls.append("stop")

        monkeypatch.setattr("hachi.cli.commands.gateway.GatewayHTTPServer", FakeServer)
        monkeypatch.setattr("hachi.cli.commands.gateway.ensure_workspace", lambda: None)
        monkeypatch.setattr("hachi.cli.commands.gateway._apply_quick_setup_if_needed", lambda: None)
        monkeypatch.setattr("hachi.cli.commands.gateway._pre_flight_check", lambda: True)
        monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "test-token")


def test_serve_waits_for_readiness_before_it_prints_the_url(monkeypatch) -> None:
    port = 9123
    fakes = _ServeFakes(monkeypatch, port)
    order = fakes.order

    def _readiness(base_url: str, timeout_seconds: float) -> None:
        order.append(f"readiness {base_url} {timeout_seconds:g}")

    def _interrupt() -> None:
        order.append("wait")
        raise KeyboardInterrupt()

    monkeypatch.setenv("HACHI_GATEWAY_STARTUP_TIMEOUT", "30")
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_for_gateway_readiness", _readiness)
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_until_interrupted", _interrupt)

    result = runner.invoke(app, ["serve", "--no-frontend", "--port", str(port)])

    assert result.exit_code == 0
    assert order == ["start", f"readiness http://127.0.0.1:{port} 30", "wait", "stop"]
    assert f"API:        http://127.0.0.1:{port}/docs" in result.stdout
    assert "Hachi is running." in result.stdout


def test_serve_marks_the_process_headless_for_oauth(monkeypatch) -> None:
    import os

    _clear_oauth_flag(monkeypatch)
    _ServeFakes(monkeypatch, 9124)

    def _interrupt() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.commands.gateway._wait_for_gateway_readiness", lambda *_a: None)
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_until_interrupted", _interrupt)

    result = runner.invoke(app, ["serve", "--no-frontend", "--port", "9124"])

    assert result.exit_code == 0
    assert os.environ.get(_OAUTH_FLAG) == "1"


def test_serve_prints_no_url_when_the_readiness_check_fails(monkeypatch) -> None:
    port = 9124
    fakes = _ServeFakes(monkeypatch, port)

    def _readiness(base_url: str, timeout_seconds: float) -> None:
        raise OSError(f"The gateway did not answer {base_url}/readiness within 30 seconds.")

    monkeypatch.setattr("hachi.cli.commands.gateway._wait_for_gateway_readiness", _readiness)

    result = runner.invoke(app, ["serve", "--no-frontend", "--port", str(port)])

    assert result.exit_code == 1
    assert "Hachi is running" not in result.stdout
    assert "Failed to start gateway" in result.stdout
    assert "/readiness within 30 seconds" in result.stdout
    assert fakes.order == ["start", "stop"]


def _serve_with_web_ui(monkeypatch, port: int) -> _ServeFakes:
    """Patch `hachi serve` so it runs a real web UI against a fake server."""
    fakes = _ServeFakes(monkeypatch, port)
    monkeypatch.setattr(
        "hachi.cli.commands.gateway.find_frontend_dist",
        lambda: Path("/checkout/frontend/dist"),
    )
    monkeypatch.setattr(
        "hachi.cli.commands.gateway._wait_for_gateway_readiness",
        lambda base_url, _timeout: fakes.order.append(f"readiness {base_url}"),
    )

    def _interrupt() -> None:
        fakes.order.append("wait")
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.commands.gateway._wait_until_interrupted", _interrupt)
    return fakes


def _record_browser_calls(monkeypatch, fakes: _ServeFakes, *, result: object = True) -> list[str]:
    """Record `webbrowser.open` calls, in order, next to the server events."""
    opened: list[str] = []

    def _open(url: str) -> object:
        fakes.order.append(f"open {url}")
        opened.append(url)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr("hachi.cli.commands.gateway.webbrowser.open", _open)
    return opened


def test_the_serve_ui_lookup_reads_the_source_checkout() -> None:
    """The checkout root sits three directories above `cli/frontend_build.py`.

    A wrong depth would silently stop a source checkout from serving `frontend/dist`,
    and `hachi serve` would fall back to the API-only warning with no error.
    """
    assert (_checkout_root() / "pyproject.toml").is_file()


def test_serve_opens_the_browser_once_the_gateway_is_ready(monkeypatch) -> None:
    port = 9126
    fakes = _serve_with_web_ui(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert opened == [f"http://127.0.0.1:{port}/#token=test-token"]
    assert fakes.order == [
        "start",
        f"readiness http://127.0.0.1:{port}",
        f"open http://127.0.0.1:{port}/#token=test-token",
        "wait",
        "stop",
    ], "the browser must open after the readiness wait, not before it"


def test_the_browser_url_hands_the_token_over_in_the_fragment(monkeypatch) -> None:
    """A fragment never reaches the server or the Referer header, a query string would."""
    port = 9131
    fakes = _serve_with_web_ui(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert len(opened) == 1
    assert opened[0].endswith("/#token=test-token")
    assert "?token=" not in opened[0]


def test_the_printed_output_never_carries_the_token(monkeypatch) -> None:
    """The panel and the logs keep the base URL; only the browser gets the token."""
    port = 9132
    fakes = _serve_with_web_ui(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert "#token=" in opened[0]
    assert "test-token" not in result.stdout
    assert f"http://127.0.0.1:{port}/docs" in result.stdout


def test_a_token_with_reserved_characters_is_encoded_in_the_fragment(monkeypatch) -> None:
    """An explicit token may hold characters that would otherwise end the fragment."""
    port = 9133
    fakes = _serve_with_web_ui(monkeypatch, port)
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "a b/c?d")
    opened = _record_browser_calls(monkeypatch, fakes)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert opened == [f"http://127.0.0.1:{port}/#token=a%20b%2Fc%3Fd"]
    assert "a b/c?d" not in result.stdout


def test_serve_opens_no_browser_without_the_open_flag(monkeypatch) -> None:
    """`hachi serve` stays a plain server command unless the caller asks for a browser."""
    port = 9127
    fakes = _serve_with_web_ui(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)

    result = runner.invoke(app, ["serve", "--port", str(port)])

    assert result.exit_code == 0
    assert opened == []


def test_serve_opens_no_browser_when_no_web_ui_is_mounted(monkeypatch) -> None:
    """`--open` with no build must not send the browser to a URL that serves nothing."""
    port = 9128
    fakes = _ServeFakes(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)

    def _readiness(base_url: str, _timeout: float) -> None:
        fakes.order.append(f"readiness {base_url}")

    def _interrupt() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("hachi.cli.commands.gateway.find_frontend_dist", lambda: None)
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_for_gateway_readiness", _readiness)
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_until_interrupted", _interrupt)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert opened == []
    assert "no web UI found" in result.stdout
    assert "Web UI:" not in result.stdout


def test_serve_opens_no_browser_when_the_opt_out_is_set(monkeypatch) -> None:
    port = 9129
    fakes = _serve_with_web_ui(monkeypatch, port)
    opened = _record_browser_calls(monkeypatch, fakes)
    monkeypatch.setenv("HACHI_NO_BROWSER", "1")

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert opened == []
    assert f"http://127.0.0.1:{port}" in result.stdout
    assert "HACHI_NO_BROWSER" in result.stdout
    assert "test-token" not in result.stdout


@pytest.mark.parametrize(
    ("browser_result", "message"),
    [
        (False, "Open"),
        (webbrowser.Error("no browser found"), "The browser did not open"),
    ],
)
def test_serve_prints_the_url_when_the_browser_does_not_open(
    monkeypatch, browser_result: object, message: str
) -> None:
    """A browser that refuses the URL leaves the server running and prints where to go."""
    port = 9130
    fakes = _serve_with_web_ui(monkeypatch, port)
    _record_browser_calls(monkeypatch, fakes, result=browser_result)

    result = runner.invoke(app, ["serve", "--open", "--port", str(port)])

    assert result.exit_code == 0
    assert message in result.stdout
    assert f"http://127.0.0.1:{port}" in result.stdout
    assert "test-token" not in result.stdout
    assert fakes.order[-1] == "stop", "the server must still run and shut down cleanly"


def test_serve_shuts_the_runtime_down_when_readiness_fails(monkeypatch) -> None:
    """A start that never reaches readiness releases the runtime it published."""
    from hachi.cli.gateway_runtime import (
        _InProcessGatewayRuntime,
        active_runtime,
        set_active_runtime,
    )

    shuts: list[str] = []

    class RecordingRuntime(_InProcessGatewayRuntime):
        def shutdown(self) -> None:
            shuts.append("runtime.shutdown")
            super().shutdown()

    class FakeServer:
        def __init__(self, _control_plane: object, *_args: object, **_kwargs: object) -> None:
            return None

        def start(self) -> int:
            return 9125

        def stop(self) -> None:
            return None

    def _readiness(base_url: str, timeout_seconds: float) -> None:
        raise OSError(f"The gateway did not answer {base_url}/readiness within 30 seconds.")

    monkeypatch.setattr("hachi.cli.commands.gateway._InProcessGatewayRuntime", RecordingRuntime)
    monkeypatch.setattr("hachi.cli.commands.gateway.GatewayHTTPServer", FakeServer)
    monkeypatch.setattr("hachi.cli.commands.gateway._wait_for_gateway_readiness", _readiness)
    monkeypatch.setattr("hachi.cli.commands.gateway.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.commands.gateway._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.commands.gateway._pre_flight_check", lambda: True)
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "test-token")

    previous = active_runtime()
    try:
        result = runner.invoke(app, ["serve", "--no-frontend", "--port", "9125"])
        assert active_runtime() is None
    finally:
        set_active_runtime(previous)

    assert result.exit_code == 1
    assert shuts == ["runtime.shutdown"]


def test_run_command_launches_tui_in_local_mode(monkeypatch) -> None:
    state: dict[str, object] = {
        "cockpit_launched": False,
    }

    def _fake_launch_cockpit(**kwargs) -> None:  # noqa: ANN003
        state["cockpit_launched"] = True

    monkeypatch.setattr("hachi.cli.launch.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.launch.ensure_device_permissions", lambda _console: None)
    monkeypatch.setattr("hachi.cli.launch._launch_cockpit", _fake_launch_cockpit)

    result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    assert state["cockpit_launched"] is True


def test_bare_invocation_launches_tui(monkeypatch) -> None:
    state: dict[str, object] = {"cockpit_launched": False}

    def _fake_launch_cockpit(**kwargs) -> None:  # noqa: ANN003
        state["cockpit_launched"] = True

    monkeypatch.setattr("hachi.cli.launch.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.launch.ensure_device_permissions", lambda _console: None)
    monkeypatch.setattr("hachi.cli.launch._launch_cockpit", _fake_launch_cockpit)

    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert state["cockpit_launched"] is True


def test_run_repl_skips_gateway_bootstrap(monkeypatch) -> None:
    state: dict[str, bool] = {
        "run_repl_called": False,
        "gateway_started": False,
    }

    def _fake_run_repl() -> None:
        state["run_repl_called"] = True

    def _fake_start_gateway_server(
        host: str = "127.0.0.1",
        port: int = 0,
        attach_runtime: bool = False,
    ):
        state["gateway_started"] = True
        raise AssertionError("gateway should not start for --repl")

    monkeypatch.setattr("hachi.cli.launch.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.launch.ensure_device_permissions", lambda _console: None)
    monkeypatch.setattr("hachi.cli.launch._run_repl", _fake_run_repl)
    monkeypatch.setattr("hachi.cli.launch._start_gateway_server", _fake_start_gateway_server)

    result = runner.invoke(app, ["run", "--repl"])

    assert result.exit_code == 0
    assert state["run_repl_called"] is True
    assert state["gateway_started"] is False


def test_apply_quick_setup_runs_only_when_needed(monkeypatch) -> None:
    state: dict[str, int] = {
        "best_provider": 0,
        "build": 0,
        "apply": 0,
    }

    class FakeOnboardingService:
        def __init__(self) -> None:
            self._needs_setup = True

        def needs_setup(self) -> bool:
            return self._needs_setup

        def best_provider_from_env(self) -> dict:
            state["best_provider"] += 1
            return {
                "kind": "anthropic",
                "model": "claude-haiku-4-5",
                "api_key_env": "ANTHROPIC_API_KEY",
            }

        def build_tier_plan(self, tier: str, answers: dict) -> dict:
            state["build"] += 1
            assert tier == "lightning"
            assert answers["permission_tier"] == "guided"
            return {"tier": tier, "answers": answers}

        def apply_setup(self, plan: dict) -> None:
            state["apply"] += 1
            assert plan["tier"] == "lightning"

    monkeypatch.setattr("hachi.cli.first_run.OnboardingService", FakeOnboardingService)
    _apply_quick_setup_if_needed()

    assert state == {"best_provider": 1, "build": 1, "apply": 1}


def test_apply_quick_setup_skips_when_already_configured(monkeypatch) -> None:
    state: dict[str, int] = {
        "detect": 0,
        "build": 0,
        "apply": 0,
    }

    class FakeOnboardingService:
        def needs_setup(self) -> bool:
            return False

        def detect_environment(self) -> dict[str, bool]:
            state["detect"] += 1
            return {}

        def build_tier_plan(self, tier: str, answers: dict) -> dict:
            state["build"] += 1
            return {}

        def apply_setup(self, plan: dict) -> None:
            state["apply"] += 1

    monkeypatch.setattr("hachi.cli.first_run.OnboardingService", FakeOnboardingService)
    _apply_quick_setup_if_needed()

    assert state == {"detect": 0, "build": 0, "apply": 0}


def test_doctor_command_reports_environment(monkeypatch, tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    settings_toml = config_dir / "settings.toml"

    for directory in (config_dir, data_dir, state_dir):
        directory.mkdir()
    settings_toml.write_text("[provider]\nkind='anthropic'\n", encoding="utf-8")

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

    class FakeOnboardingService:
        def __init__(self, paths) -> None:
            self.paths = paths

        def needs_setup(self) -> bool:
            return False

        def validate_provider(self, *, kind, api_key_env=None):
            return (True, "ok")

        def detect_environment(self) -> dict[str, bool]:
            return {"anthropic_env": True}

    class FakeSecretStore:
        def healthcheck(self) -> dict[str, str]:
            return {"backend": "memory", "status": "ok"}

    monkeypatch.setattr("hachi.cli.commands.diagnostics.get_hachi_paths", lambda: fake_paths)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.OnboardingService", FakeOnboardingService)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.create_default_secret_store",
        lambda paths=None: FakeSecretStore(),
    )
    # Exercise the safety/limits surfacing deterministically.
    monkeypatch.setenv("HACHI_MAX_SESSION_COST_USD", "5.0")
    monkeypatch.setenv("HACHI_ALLOW_OUTBOUND_SECRETS", "true")
    monkeypatch.delenv("HACHI_MAX_SESSION_TOKENS", raising=False)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "provider_kind" in result.stdout
    assert "anthropic" in result.stdout
    assert "secret_backend" in result.stdout
    assert "environment_detection" in result.stdout
    # skills_health is reported; with no skills dir it degrades gracefully.
    assert "skills_health" in result.stdout
    assert "no skills directory yet" in result.stdout
    # MCP count + the new safety/limits posture section.
    assert "mcp_servers_declared" in result.stdout
    assert "safety_and_limits" in result.stdout
    assert "5.0" in result.stdout  # cost cap echoed
    # The outbound-secret guard is reported disabled when the override is set.
    assert '"outbound_secret_guard": "disabled"' in result.stdout
    assert "session_token_cap" in result.stdout


def test_doctor_json_is_parseable(monkeypatch, tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    for directory in (config_dir, data_dir):
        directory.mkdir()
    settings_toml = config_dir / "settings.toml"
    settings_toml.write_text("[provider]\nkind='anthropic'\n", encoding="utf-8")

    fake_paths = SimpleNamespace(
        config_dir=config_dir,
        data_dir=data_dir,
        state_dir=tmp_path / "state",
        global_config_toml=settings_toml,
        skills_dir=data_dir / "skills",
    )
    fake_config = SimpleNamespace(
        provider=SimpleNamespace(kind="anthropic", model="claude-haiku-4-5", api_key_env=None),
        permissions=SimpleNamespace(tier="guided"),
        memory=MemorySettings(),
    )

    class FakeOnboardingService:
        def __init__(self, paths) -> None:
            self.paths = paths

        def needs_setup(self) -> bool:
            return False

        def validate_provider(self, *, kind, api_key_env=None):
            return (True, "ok")

        def detect_environment(self) -> dict[str, bool]:
            return {"anthropic_env": True}

    class FakeSecretStore:
        def healthcheck(self) -> dict[str, str]:
            return {"backend": "memory", "status": "ok"}

    monkeypatch.setattr("hachi.cli.commands.diagnostics.get_hachi_paths", lambda: fake_paths)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.OnboardingService", FakeOnboardingService)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.create_default_secret_store",
        lambda paths=None: FakeSecretStore(),
    )

    # Narrow console: --json must emit via plain print() so the payload is NOT
    # soft-wrapped to the terminal width (which would break json.loads).
    result = runner.invoke(app, ["doctor", "--json"], env={"COLUMNS": "40"})
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["provider_kind"] == "anthropic"
    assert "safety_and_limits" in payload
    assert payload["safety_and_limits"]["tracing"] in ("off", "true", "false")
    assert "mcp_servers_declared" in payload
    # sqlite is the default; a Python that can't load SQLite extensions falls back to
    # keyword-only memory, and doctor names the backend in use either way.
    assert payload["memory_backend"] == describe_backend(MemorySettings())


def test_security_audit_json_reports_findings_and_exit_code(monkeypatch, tmp_path: Path) -> None:
    permissions_file = tmp_path / "device-permissions.og"
    permissions_file.write_text("", encoding="utf-8")

    fake_config = SimpleNamespace(
        permissions=SimpleNamespace(tier="unrestricted"),
        capabilities={
            "slack": SimpleNamespace(enabled=True, secret_ref=None),
            "notion": SimpleNamespace(enabled=False, secret_ref=None),
        },
    )

    class FakePermissionGate:
        def __init__(self, _permissions_file: Path) -> None:
            self._term = SimpleNamespace(allow_all=True)

    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.get_permissions_file", lambda: permissions_file
    )
    monkeypatch.setattr("hachi.cli.commands.diagnostics.PermissionGate", FakePermissionGate)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("HACHI_REST_ALLOWLIST", raising=False)
    monkeypatch.setenv("HACHI_REST_ALLOW_PRIVATE", "false")

    # Force a narrow console: --json must emit via plain print() so the payload
    # is NOT soft-wrapped to the terminal width (which would break json.loads).
    result = runner.invoke(
        app, ["security-audit", "--json", "--fail-on-high"], env={"COLUMNS": "40"}
    )

    assert result.exit_code == 2
    # The machine-readable payload parses straight from stdout (regression: was
    # routed through console.print, which wrapped long lines mid-token).
    payload = json.loads(result.stdout)
    check_ids = {finding["check_id"] for finding in payload["findings"]}

    assert payload["status"] == "fail"
    assert payload["exit_code"] == 2
    assert "oauth.google_client_id_missing" in check_ids
    assert "permissions.unrestricted_tier" in check_ids
    assert "terminal.allow_all" in check_ids
    assert "rest.allowlist_missing" in check_ids
    assert "sandbox.process_backend" in check_ids


def _security_audit_fixture(monkeypatch, tmp_path: Path) -> None:
    """Point security-audit at a config that reliably produces findings."""
    permissions_file = tmp_path / "device-permissions.og"
    permissions_file.write_text("", encoding="utf-8")

    fake_config = SimpleNamespace(
        permissions=SimpleNamespace(tier="unrestricted"),
        capabilities={},
    )

    class FakePermissionGate:
        def __init__(self, _permissions_file: Path) -> None:
            self._term = SimpleNamespace(allow_all=True)

    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.get_permissions_file", lambda: permissions_file
    )
    monkeypatch.setattr("hachi.cli.commands.diagnostics.PermissionGate", FakePermissionGate)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("HACHI_REST_ALLOWLIST", raising=False)
    # A developer machine with HACHI_SANDBOX_BACKEND=container and no Docker
    # flips the sandbox finding to `sandbox.container_unavailable`, which would
    # make the ignore-checks tests depend on the host's setup.
    monkeypatch.delenv("HACHI_SANDBOX_BACKEND", raising=False)
    monkeypatch.setenv("HACHI_REST_ALLOW_PRIVATE", "false")


def test_security_audit_ignore_checks_excludes_findings(monkeypatch, tmp_path: Path) -> None:
    """--ignore-checks suppresses named checks so CI can gate on the rest.

    Regression for the open-source launch blocker: the PR security gate ran
    --fail-on-medium, but `sandbox.process_backend` describes the *runner's*
    deployment posture and can never be resolved by a contributor's diff, so
    every external PR was red for reasons unrelated to its contents. CI now
    ignores that one check id while keeping the strict gate for everything else.
    """
    _security_audit_fixture(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        [
            "security-audit",
            "--json",
            "--fail-on-medium",
            "--ignore-checks",
            "sandbox.process_backend",
        ],
        env={"COLUMNS": "40"},
    )

    payload = json.loads(result.stdout)
    check_ids = {finding["check_id"] for finding in payload["findings"]}

    # The ignored check is gone from the report entirely (not merely de-counted),
    # so the JSON a CI consumer reads matches what was actually gated on.
    assert "sandbox.process_backend" not in check_ids
    # Everything not ignored still reports.
    assert "oauth.google_client_id_missing" in check_ids
    assert "rest.allowlist_missing" in check_ids
    # The echoed contract is what CI reads to know what it gated on.
    assert payload["ignored_checks"] == ["sandbox.process_backend"]
    assert payload["ignored_checks_unmatched"] == []
    # Still fails on the remaining highs: filtering must not clear the gate.
    assert payload["exit_code"] == 2
    assert payload["status"] == "fail"


def test_security_audit_reports_ignore_ids_that_matched_nothing(
    monkeypatch, tmp_path: Path
) -> None:
    """A typo'd or renamed check id must be visible, not silently a no-op.

    `--ignore-checks "sandbox.process back-end"` previously echoed the requested
    string while the real finding survived, so the log said "ignored" and the
    gate still failed, with nothing pointing at the mismatch.
    """
    _security_audit_fixture(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        [
            "security-audit",
            "--json",
            "--fail-on-medium",
            "--ignore-checks",
            "sandbox.process back-end",
        ],
        env={"COLUMNS": "40"},
    )

    payload = json.loads(result.stdout)
    check_ids = {finding["check_id"] for finding in payload["findings"]}
    assert "sandbox.process_backend" in check_ids, "the real check must survive a typo"
    assert payload["ignored_checks_unmatched"] == ["sandbox.process back-end"]
    assert payload["exit_code"] == 2


def test_security_audit_ignore_checks_can_clear_the_gate(monkeypatch, tmp_path: Path) -> None:
    """Ignoring every remaining finding makes the gate pass, deterministically.

    Pins the property CI relies on: the gate outcome is a function of the
    ignore set, not of whether Docker happens to be on the runner.
    """
    _security_audit_fixture(monkeypatch, tmp_path)

    all_ids = (
        "oauth.google_client_id_missing,permissions.unrestricted_tier,"
        "terminal.allow_all,rest.allowlist_missing,sandbox.process_backend"
    )
    result = runner.invoke(
        app,
        ["security-audit", "--json", "--fail-on-medium", "--ignore-checks", all_ids],
        env={"COLUMNS": "40"},
    )

    payload = json.loads(result.stdout)
    assert payload["findings"] == []
    assert payload["exit_code"] == 0, payload
    assert result.exit_code == 0


def test_security_audit_ignore_checks_tolerates_whitespace(monkeypatch, tmp_path: Path) -> None:
    """A comma list with stray spaces is accepted (people write them in YAML)."""
    _security_audit_fixture(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        [
            "security-audit",
            "--json",
            "--fail-on-medium",
            "--ignore-checks",
            " terminal.allow_all , sandbox.process_backend ",
        ],
        env={"COLUMNS": "40"},
    )

    payload = json.loads(result.stdout)
    check_ids = {finding["check_id"] for finding in payload["findings"]}
    assert "terminal.allow_all" not in check_ids
    assert "sandbox.process_backend" not in check_ids
