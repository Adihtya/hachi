"""Commands that run the gateway: the HTTP server, the web UI, its status, and its OpenAPI file."""

from __future__ import annotations

import json
import os
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.cli.first_run import _apply_quick_setup_if_needed, _pre_flight_check
from hachi.cli.frontend_build import find_frontend_dist
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime, set_active_runtime
from hachi.cli.gateway_server import (
    _build_gateway_control_plane,
    _default_gateway_token_path,
    _resolve_gateway_auth_token,
    _run_gateway_http_server,
    _wait_for_gateway_readiness,
    _wait_until_interrupted,
)
from hachi.core.config import read_env
from hachi.gateway._startup import startup_timeout_seconds
from hachi.gateway.control_plane import GatewayHTTPServer
from hachi.gateway.workspace import ensure_workspace

console = Console()


def gateway(
    host: str = typer.Option("127.0.0.1", "--host", help="Gateway bind address."),
    port: int = typer.Option(8787, "--port", min=0, max=65535, help="Gateway bind port."),
    runtime: bool = typer.Option(
        True,
        "--runtime/--no-runtime",
        help="Attach in-process runtime so chat/events/session endpoints are available.",
    ),
) -> None:
    """Run the typed gateway HTTP server for connect/readiness flow consumers."""
    _run_gateway_http_server(host=host, port=port, attach_runtime=runtime)


#: Defaults for ``hachi serve``.
#:
#: ``serve`` is a Typer command, so the values inside ``typer.Option(...)`` are only
#: defaults for the *CLI parser*. The Python-level defaults are ``OptionInfo``
#: sentinels. Any in-process caller (e.g. the quickstart hand-off) must pass real
#: values explicitly or the sentinel travels onward and dies on ``host.strip()``
#: (BB-109 / #184). These constants are shared by the options and the in-process
#: caller so the two can never drift apart.
_SERVE_DEFAULT_HOST = "127.0.0.1"
_SERVE_DEFAULT_PORT = 8787
_SERVE_DEFAULT_NO_FRONTEND = False
_SERVE_DEFAULT_OPEN_BROWSER = False

#: Setting this stops Hachi from opening a browser, for a machine with no display.
_BROWSER_OPT_OUT = "HACHI_NO_BROWSER"
_BROWSER_OPT_OUT_VALUES = frozenset({"1", "true", "yes"})


def _start_serve_gateway(
    host: str, port: int, frontend_dist: Path | None
) -> tuple[GatewayHTTPServer, str, _InProcessGatewayRuntime, str]:
    """Start the server `hachi serve` prints the URL for, and wait until it answers.

    Args:
        host: The interface to bind.
        port: The port to bind, or 0 to let the OS pick one.
        frontend_dist: The built web UI to mount, or None to serve the API only.

    Returns:
        The running server, its base URL, the in-process runtime it serves, and the
        bearer token the server requires.

    Raises:
        OSError: If the server cannot start or does not answer the readiness route.
    """
    auth_token = _resolve_gateway_auth_token(host)
    runtime = _InProcessGatewayRuntime()
    # Publish the active runtime so resume.py can rehydrate cold-start sessions.
    set_active_runtime(runtime)

    server = GatewayHTTPServer(
        _build_gateway_control_plane(runtime=runtime, support=runtime),
        host=host,
        port=port,
        auth_token=auth_token,
        frontend_dist=frontend_dist,
    )
    try:
        base_url = f"http://{host}:{server.start()}"
        _wait_for_gateway_readiness(base_url, startup_timeout_seconds())
    except OSError:
        server.stop()
        runtime.shutdown()
        set_active_runtime(None)
        raise
    return server, base_url, runtime, auth_token


def _web_ui_url(base_url: str, auth_token: str) -> str:
    """Return the web UI URL that hands the gateway bearer token to the page.

    The token travels in the fragment, which the browser keeps out of the request and the
    ``Referer`` header, and the app removes it from the address bar once it has read it.

    Args:
        base_url: The URL that serves the web UI.
        auth_token: The bearer token the gateway requires.

    Returns:
        The URL to open in the browser, with a ``token`` fragment.
    """
    return f"{base_url}/#token={quote(auth_token, safe='')}"


def _open_web_ui(base_url: str, auth_token: str) -> None:
    """Open the mounted web UI in the default browser, or say how to reach it.

    The browser is a convenience, so a machine with no display keeps serving instead of
    failing the command.

    Args:
        base_url: The URL that serves the web UI.
        auth_token: The bearer token the page needs. It goes in the fragment only.
    """
    if read_env(_BROWSER_OPT_OUT, "").strip().lower() in _BROWSER_OPT_OUT_VALUES:
        console.print(
            f"[dim]Skipped opening a browser ({_BROWSER_OPT_OUT} is set). "
            f"Open [cyan]{base_url}[/cyan] yourself.[/dim]"
        )
        return
    try:
        opened = webbrowser.open(_web_ui_url(base_url, auth_token))
    except Exception as exc:  # noqa: BLE001 - a browser that fails must not stop the server
        opened = False
        console.print(f"[yellow]The browser did not open:[/] {exc}")
    if not opened:
        console.print(f"[yellow]Open[/] [cyan]{base_url}[/cyan] [yellow]in your browser.[/yellow]")


def serve(
    host: str = typer.Option(_SERVE_DEFAULT_HOST, "--host", help="Gateway bind address."),
    port: int = typer.Option(
        _SERVE_DEFAULT_PORT, "--port", min=0, max=65535, help="Gateway bind port."
    ),
    no_frontend: bool = typer.Option(
        _SERVE_DEFAULT_NO_FRONTEND,
        "--no-frontend",
        help="Serve the API only, without mounting the web UI.",
    ),
    open_browser: bool = typer.Option(
        _SERVE_DEFAULT_OPEN_BROWSER,
        "--open/--no-open",
        help="Open the web UI in your browser once the gateway answers readiness.",
    ),
) -> None:
    """Start the Hachi gateway AND serve the pre-built web frontend in one command.

    Binds the gateway HTTP server on *host:port*, auto-generates a bearer token
    (or reuses the persisted one at ~/.hachi/gateway-token), mounts the web UI on
    the root path, and prints the URL. The UI comes from the built assets that the
    wheel ships as package data, so an installed Hachi needs neither Node nor a
    source checkout. A checkout serves ``frontend/dist`` instead.

    This is the recommended single-terminal way to run Hachi:

        hachi serve            # http://127.0.0.1:8787
        hachi serve --open     # and open it in the browser once it is ready

    Use ``hachi gateway`` if you want the backend API without the frontend.
    """
    # Headless server → fail fast on a first-time Google OAuth call (run `hachi auth google`)
    # instead of opening a browser and blocking ~120s on a display-less server.
    os.environ.setdefault("HACHI_OAUTH_NONINTERACTIVE", "1")

    # Locate the built web UI: the copy in the installed package, then a checkout.
    _frontend_dist: Path | None = None
    if not no_frontend:
        _frontend_dist = find_frontend_dist()
        if _frontend_dist is None:
            console.print(
                "[yellow]Warning: no web UI found. This install bundles none and "
                "there is no frontend/dist build. Run "
                "[bold]npm run build --prefix frontend[/bold] in a source checkout, "
                "or install the published wheel. Starting gateway-only.[/yellow]"
            )

    ensure_workspace()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)

    runtime: _InProcessGatewayRuntime | None = None
    server: GatewayHTTPServer | None = None
    auth_token = ""
    try:
        server, base_url, runtime, auth_token = _start_serve_gateway(host, port, _frontend_dist)
    except OSError as exc:
        console.print(f"[bold red]Failed to start gateway:[/] {exc}")
        raise typer.Exit(1) from exc

    # The gateway answers readiness by now, so the browser lands on a working page.
    if open_browser and _frontend_dist is not None:
        _open_web_ui(base_url, auth_token)

    frontend_line = f"Web UI:     [cyan]{base_url}[/cyan]\n" if _frontend_dist else ""
    console.print(
        Panel(
            "[bold green]Hachi is running.[/bold green]\n\n"
            f"{frontend_line}"
            f"API:        [cyan]{base_url}/docs[/cyan]\n"
            f"Readiness:  [cyan]{base_url}/readiness[/cyan]\n"
            f"Auth:       [cyan]Authorization: Bearer <token>[/cyan]\n"
            f"Token file: [cyan]{_default_gateway_token_path()}[/cyan]\n\n"
            "Press [bold]Ctrl+C[/bold] to stop.",
            title="Hachi Serve",
            border_style="green",
        )
    )

    try:
        _wait_until_interrupted()
    except KeyboardInterrupt:
        console.print("[dim]Stopping...[/dim]")
    finally:
        if runtime is not None:
            runtime.shutdown()
        if server is not None:
            server.stop()


def gateway_status(
    host: str = typer.Option("127.0.0.1", "--host", help="Gateway host to check."),
    port: int = typer.Option(8787, "--port", help="Gateway port to check."),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
    timeout: float = typer.Option(2.0, "--timeout", help="Connection timeout in seconds."),
) -> None:
    """Check whether a local Hachi gateway is reachable and healthy."""
    import httpx

    url = f"http://{host}:{port}/health"
    result: dict[str, Any] = {"host": host, "port": port, "url": url}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers={"Accept": "application/json"})
            if not 200 <= resp.status_code < 300:
                # A gateway that answers /health with an error isn't serving.
                result["status"] = "unreachable"
                result["error"] = resp.reason_phrase
            else:
                body = resp.text
                result["status"] = "reachable"
                result["http_status"] = resp.status_code
                try:
                    result["detail"] = json.loads(body)
                except Exception:
                    result["detail"] = body[:200]
    except httpx.RequestError as exc:
        result["status"] = "unreachable"
        result["error"] = str(exc)
    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)

    if as_json:
        print(json.dumps(result))
        raise typer.Exit(0 if result.get("status") == "reachable" else 1)

    ok = result.get("status") == "reachable"
    icon = "[green]●[/green]" if ok else "[red]●[/red]"
    state = "reachable" if ok else result.get("status", "unknown")
    console.print(f"{icon} {host}:{port}: {state}")
    if not ok:
        console.print(f"  [dim]{result.get('error', '')}[/dim]")
        console.print(
            f"  Start gateway with: [bold]hachi gateway --host {host} --port {port}[/bold]"
        )
        raise typer.Exit(1)
    http_status = result.get("http_status", "")
    console.print(f"  HTTP {http_status}  {url}")


def gateway_openapi(
    output: Path = typer.Option(  # noqa: B008
        Path("openapi/hachi-openapi.json"),
        "--output",
        help="Write OpenAPI schema JSON to this path.",
    ),
) -> None:
    """Export the local gateway OpenAPI schema without starting a server process."""
    from hachi.gateway.fastapi_app import create_gateway_app

    ensure_workspace()
    support = _InProcessGatewayRuntime()
    control_plane = _build_gateway_control_plane(runtime=None, support=support)
    app_instance = create_gateway_app(control_plane)
    schema = app_instance.openapi()

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(schema, indent=2), encoding="utf-8")
    console.print(f"[bold green]OpenAPI schema written:[/] {output}")


def register(app: typer.Typer) -> None:
    """Add the gateway commands to the CLI app."""
    app.command("gateway")(gateway)
    app.command("serve")(serve)
    app.command("gateway-status")(gateway_status)
    app.command("gateway-openapi")(gateway_openapi)
