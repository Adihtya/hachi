"""The gateway HTTP server's startup handshake, its budget, and its stop path (BB-173).

`hachi serve` used to give startup a fixed five second deadline and poll uvicorn's
`Server.started` flag every 10 ms, so a cold start that did real work before the flag
flipped was reported as a timeout while the server was still coming up. A startup
failure and an occupied port reached the caller as the same generic timeout, because
uvicorn turns a bind failure into `sys.exit` inside its own thread.
"""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
from fastapi import FastAPI

from hachi.cli.gateway_server import _wait_for_gateway_readiness
from hachi.gateway._startup import DEFAULT_STARTUP_TIMEOUT_SECONDS, startup_timeout_seconds
from hachi.gateway.control_plane import GatewayControlPlane, GatewayHTTPServer

TOKEN = "startup-test-token"


def _health_app() -> FastAPI:
    """Return a minimal app that answers the health route the real app also serves."""
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _slow_app_factory(delay_seconds: float):
    """Return a `create_gateway_app` stand-in that does real work before it returns."""

    def _create_app(*_args, **_kwargs) -> FastAPI:
        time.sleep(delay_seconds)
        return _health_app()

    return _create_app


def _blocked_app_factory(release: threading.Event):
    """Return a `create_gateway_app` stand-in that never returns until the test releases it."""

    def _create_app(*_args, **_kwargs) -> FastAPI:
        release.wait()
        return _health_app()

    return _create_app


def _failing_app_factory(*_args, **_kwargs) -> FastAPI:
    raise RuntimeError("control plane wiring failed")


def _occupy(host: str) -> socket.socket:
    """Return a listening socket that holds a port, exclusively on Windows."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: SO_REUSEADDR lets a second bind win.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind((host, 0))
    sock.listen(1)
    return sock


def _server(port: int = 0) -> GatewayHTTPServer:
    return GatewayHTTPServer(GatewayControlPlane(), host="127.0.0.1", port=port, auth_token=TOKEN)


def test_start_waits_for_a_cold_startup_that_outlasts_five_seconds(monkeypatch) -> None:
    """BB-173: startup work past the old five second deadline still succeeds."""
    started = time.monotonic()
    monkeypatch.setattr("hachi.gateway.fastapi_app.create_gateway_app", _slow_app_factory(5.2))
    server = _server()
    try:
        port = server.start()
        assert port > 0
        assert server.bound_port == port
        assert httpx.get(f"http://127.0.0.1:{port}/health", timeout=5.0).status_code == 200
    finally:
        server.stop()
    assert time.monotonic() - started >= 5.0


def test_start_returns_the_port_the_real_server_answers_on() -> None:
    server = _server()
    try:
        port = server.start()
        assert server.bound_port == port
        response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5.0)
        assert response.status_code == 200
        assert response.json()["service"] == "hachi-gateway"
    finally:
        server.stop()
    assert server.bound_port == 0


def test_starting_twice_returns_the_running_port() -> None:
    server = _server()
    try:
        first = server.start()
        assert server.start() == first
    finally:
        server.stop()


def test_start_surfaces_a_startup_exception_before_the_budget_runs_out(monkeypatch) -> None:
    monkeypatch.setattr("hachi.gateway.fastapi_app.create_gateway_app", _failing_app_factory)
    server = _server()
    started = time.monotonic()
    try:
        with pytest.raises(OSError, match="control plane wiring failed") as excinfo:
            server.start()
    finally:
        server.stop()
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert time.monotonic() - started < 5.0


def test_start_reports_an_occupied_port_with_an_actionable_error() -> None:
    occupied = _occupy("127.0.0.1")
    try:
        port = int(occupied.getsockname()[1])
        server = _server(port=port)
        started = time.monotonic()
        with pytest.raises(OSError, match=f"Port {port} on 127.0.0.1 is already in use"):
            server.start()
        server.stop()
    finally:
        occupied.close()
    assert time.monotonic() - started < 5.0


def test_start_reports_a_port_held_by_an_ordinary_listener_as_in_use() -> None:
    """BB-175: on Windows the bind failed with an access error instead of "in use"."""
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    try:
        port = int(held.getsockname()[1])
        server = _server(port=port)
        with pytest.raises(OSError, match=f"Port {port} on 127.0.0.1 is already in use"):
            server.start()
        server.stop()
    finally:
        held.close()


def test_stop_is_safe_after_a_startup_failure(monkeypatch) -> None:
    monkeypatch.setattr("hachi.gateway.fastapi_app.create_gateway_app", _failing_app_factory)
    server = _server()
    with pytest.raises(OSError):
        server.start()

    server.stop()
    server.stop()

    assert server.bound_port == 0


def test_the_readiness_probe_returns_once_the_server_answers() -> None:
    server = _server()
    try:
        port = server.start()
        _wait_for_gateway_readiness(f"http://127.0.0.1:{port}", timeout_seconds=10.0)
    finally:
        server.stop()


def test_the_readiness_probe_gives_up_when_nothing_answers() -> None:
    free = _occupy("127.0.0.1")
    port = int(free.getsockname()[1])
    free.close()

    started = time.monotonic()
    with pytest.raises(OSError, match=f"did not answer http://127.0.0.1:{port}/readiness"):
        _wait_for_gateway_readiness(f"http://127.0.0.1:{port}", timeout_seconds=0.5)
    assert time.monotonic() - started < 5.0


def test_the_startup_budget_defaults_to_at_least_thirty_seconds(monkeypatch) -> None:
    monkeypatch.delenv("HACHI_GATEWAY_STARTUP_TIMEOUT", raising=False)

    assert DEFAULT_STARTUP_TIMEOUT_SECONDS >= 30.0
    assert startup_timeout_seconds() == DEFAULT_STARTUP_TIMEOUT_SECONDS


def test_the_startup_budget_override_is_honored(monkeypatch) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_STARTUP_TIMEOUT", "12.5")

    assert startup_timeout_seconds() == 12.5


@pytest.mark.parametrize("value", ["soon", "0", "-3"])
def test_an_unusable_startup_budget_override_is_reported(monkeypatch, value: str) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_STARTUP_TIMEOUT", value)

    with pytest.raises(OSError, match="HACHI_GATEWAY_STARTUP_TIMEOUT"):
        startup_timeout_seconds()


def test_a_stalled_startup_fails_on_the_configured_budget(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setenv("HACHI_GATEWAY_STARTUP_TIMEOUT", "0.5")
    monkeypatch.setattr(
        "hachi.gateway.fastapi_app.create_gateway_app", _blocked_app_factory(release)
    )
    server = _server()
    started = time.monotonic()
    try:
        with pytest.raises(OSError, match="HACHI_GATEWAY_STARTUP_TIMEOUT"):
            server.start()
        assert time.monotonic() - started < 5.0
    finally:
        release.set()
        server.stop()
