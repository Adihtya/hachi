"""The startup handshake between the gateway's server thread and the caller waiting for it.

uvicorn reports a started server through a flag and turns a bind failure into
`sys.exit` inside its own thread, where nothing can report it. That leaves a caller
with only two answers: a flag it has to poll, or a timeout. This module gives startup
one result to wait on, either the port the server bound or the exception that stopped it.
"""

from __future__ import annotations

import errno
import socket
import sys
import threading
from typing import TYPE_CHECKING

import uvicorn

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The budget for startup, in seconds.
#:
#: A cold start imports the application, builds the control plane, sets up the
#: workspace, opens the secret store, and runs the lifespan hook before uvicorn
#: accepts connections, and a loaded machine can take far longer than five seconds.
DEFAULT_STARTUP_TIMEOUT_SECONDS = 30.0

#: The variable that overrides the startup budget, in seconds.
STARTUP_TIMEOUT_ENV = "HACHI_GATEWAY_STARTUP_TIMEOUT"


def startup_timeout_seconds() -> float:
    """Return the startup budget in seconds.

    ``HACHI_GATEWAY_STARTUP_TIMEOUT`` overrides the default when it is set.

    Returns:
        The number of seconds to wait for the server to report a bound port.

    Raises:
        OSError: If the override is not a positive number of seconds.
    """
    from hachi.core.config import read_env

    raw = read_env(STARTUP_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_STARTUP_TIMEOUT_SECONDS
    try:
        seconds = float(raw)
    except ValueError as exc:
        raise OSError(f"{STARTUP_TIMEOUT_ENV} must be a number of seconds, not {raw!r}.") from exc
    if seconds <= 0:
        raise OSError(f"{STARTUP_TIMEOUT_ENV} must be greater than zero, not {raw!r}.")
    return seconds


def bind_listening_socket(host: str, port: int) -> socket.socket:
    """Bind the listening socket before the server thread starts.

    Binding here is what makes an occupied port an error the caller can read. uvicorn
    binds inside its own thread and exits the process there, so the caller would only
    see the startup budget run out.

    Args:
        host: The interface to bind, such as ``127.0.0.1``.
        port: The port to bind, or 0 to let the OS pick one.

    Returns:
        A bound socket that uvicorn can listen on.

    Raises:
        OSError: If the address is already in use or cannot be bound at all.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family=family, type=socket.SOCK_STREAM)
    if sys.platform == "win32":
        # On Windows, SO_REUSEADDR turns a port in use into an access error (BB-175).
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        if exc.errno == errno.EADDRINUSE:
            raise OSError(
                f"Port {port} on {host} is already in use. "
                "Stop the process that holds it, or start Hachi on another port."
            ) from exc
        raise OSError(f"Cannot bind {host}:{port}: {exc}") from exc
    return sock


class GatewayStartup:
    """One startup attempt: the listening socket, the result, and the event that carries it."""

    def __init__(self, host: str, port: int, timeout_seconds: float) -> None:
        self._host = host
        self._port = port
        self._timeout_seconds = timeout_seconds
        self._socket = bind_listening_socket(host, port)
        self._bound_port = int(self._socket.getsockname()[1])
        self._settled = threading.Event()
        self._error: Exception | None = None
        self._server: uvicorn.Server | None = None

    @property
    def bound_port(self) -> int:
        """The port the socket holds, or 0 before the socket is bound."""
        return self._bound_port

    def serve(self, app: FastAPI) -> None:
        """Serve ``app`` on the bound socket until the server stops.

        Args:
            app: The assembled gateway application.
        """
        config = uvicorn.Config(
            app,
            host=self._host,
            port=self._port,
            log_level="warning",
            lifespan="on",
        )
        server = StartupReportingServer(config, self)
        self._server = server
        server.run(sockets=[self._socket])

    def report_started(self) -> None:
        """Record that the server accepts connections."""
        self._settled.set()

    def report_failed(self, error: Exception) -> None:
        """Record the exception that stopped startup."""
        self._error = error
        self._settled.set()

    def report_stopped(self) -> None:
        """Record that the server thread ended without ever accepting connections."""
        if not self._settled.is_set():
            self._error = RuntimeError("the server thread ended before it accepted connections")
            self._settled.set()

    def wait(self) -> int:
        """Wait for the server thread to settle and return the port it bound.

        Returns:
            The port the server is listening on.

        Raises:
            OSError: If startup failed, or the budget ran out first.
        """
        settled = self._settled.wait(self._timeout_seconds)
        if self._error is not None:
            raise OSError(f"Gateway server failed to start: {self._error}") from self._error
        if not settled:
            raise OSError(
                f"Gateway server did not start within {self._timeout_seconds:g} seconds. "
                f"Raise the budget with {STARTUP_TIMEOUT_ENV}."
            )
        return self._bound_port

    def stop(self) -> None:
        """Ask the server to stop. Safe when startup failed before the server existed."""
        server = self._server
        if server is not None:
            server.should_exit = True
            server.force_exit = True

    def close(self) -> None:
        """Close the listening socket. Safe to call more than once."""
        self._socket.close()


class StartupReportingServer(uvicorn.Server):
    """A uvicorn server that reports the moment it accepts connections."""

    def __init__(self, config: uvicorn.Config, startup: GatewayStartup) -> None:
        super().__init__(config)
        self._startup = startup

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Run uvicorn's startup and tell the caller whether it holds a listening socket.

        Args:
            sockets: The sockets the caller already bound.
        """
        await super().startup(sockets=sockets)
        if self.started:
            self._startup.report_started()
