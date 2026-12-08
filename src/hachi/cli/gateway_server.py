"""Running the gateway's HTTP server for the CLI: auth tokens, readiness, and the control plane."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.panel import Panel

from hachi.cli.first_run import _apply_quick_setup_if_needed, _pre_flight_check
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime, resident_worker, set_active_runtime
from hachi.core.config import (
    default_api_key_env_for,
    get_hachi_paths,
    load_effective_config,
    read_env,
    set_env_default,
)
from hachi.core.security import create_default_secret_store
from hachi.gateway.control_plane import GatewayControlPlane, GatewayHTTPServer
from hachi.gateway.workspace import ensure_workspace

console = Console()

#: How long one readiness request may take before the probe retries, in seconds.
_READINESS_REQUEST_TIMEOUT_SECONDS = 2.0

#: How long to wait between readiness requests, in seconds.
_READINESS_POLL_INTERVAL_SECONDS = 0.05


def _gateway_readiness_probe() -> tuple[bool, list[str], dict[str, str]]:
    """Derive readiness blockers for the gateway with per-check detail.

    Checks performed (all fast + side-effect-free; no paid API calls):
    - ``config_file``: global settings TOML is present.
    - ``permissions_file``: device-permissions .og file is present.
    - ``provider_configured``: an LLM provider API key is resolvable from
      env / keyring (skipped for keyless providers such as Ollama).
    - ``session_store_writable``: the parent directory for the SQLite
      sessions DB is writable (create + unlink a sentinel file).
    - ``job_worker``: if a ResidentWorkerThread has been registered with the
      runtime (see ``resident_worker``), it must be alive.

    Returns:
        A three-tuple ``(ready, blockers, checks)`` where:
        - ``ready`` is *False* when any critical check fails,
        - ``blockers`` lists the names of failing checks (empty ↔ ready),
        - ``checks`` maps every check name to a short human-readable reason.
    """
    import os as _os
    import tempfile

    paths = get_hachi_paths()
    checks: dict[str, str] = {}
    blockers: list[str] = []

    # --- 1. Config file present ---
    if paths.global_config_toml.exists():
        checks["config_file"] = "ok"
    else:
        checks["config_file"] = "global config TOML missing"
        blockers.append("config_file")

    # --- 2. Permissions file present ---
    if paths.permissions_file.exists():
        checks["permissions_file"] = "ok"
    else:
        checks["permissions_file"] = "device-permissions file missing"
        blockers.append("permissions_file")

    # --- 3. Provider API key resolvable (no live API call) ---
    try:
        cfg = load_effective_config()
        kind = (getattr(cfg.provider, "kind", None) or "anthropic").strip().lower()
        _keyless = {"ollama"}
        if kind in _keyless:
            checks["provider_configured"] = f"ok (keyless: {kind})"
        else:
            api_key_env = getattr(cfg.provider, "api_key_env", None)
            env_name = api_key_env or default_api_key_env_for(kind) or ""
            resolved = read_env(env_name) if env_name else None
            if not resolved and env_name:
                try:
                    resolved = create_default_secret_store().get(env_name)
                except Exception:
                    pass
            if resolved:
                checks["provider_configured"] = f"ok ({env_name})"
            else:
                checks["provider_configured"] = (
                    f"no API key for {kind!r} (expected env {env_name!r})"
                )
                blockers.append("provider_configured")
    except Exception as exc:  # config load failure is also a blocker
        checks["provider_configured"] = f"config load error: {exc}"
        blockers.append("provider_configured")

    # --- 4. Session-store directory writable ---
    try:
        store_dir = paths.sessions_db.parent
        store_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=store_dir, prefix=".readiness-")
        try:
            _os.close(fd)
        finally:
            try:
                _os.unlink(tmp_path)
            except OSError:
                pass
        checks["session_store_writable"] = "ok"
    except Exception as exc:
        checks["session_store_writable"] = f"not writable: {exc}"
        blockers.append("session_store_writable")

    # --- 5. Job-worker thread alive (if one has been registered) ---
    worker = resident_worker()
    if worker is not None:
        if worker.is_running:
            checks["job_worker"] = "ok"
        else:
            checks["job_worker"] = "resident worker thread is not alive"
            blockers.append("job_worker")
    else:
        checks["job_worker"] = "not started"  # not a blocker during pre-session startup

    return (len(blockers) == 0, blockers, checks)


def _wait_until_interrupted() -> None:
    """Keep process alive until Ctrl+C without busy looping."""
    sleeper = threading.Event()
    while True:
        sleeper.wait(60.0)


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower()
    return normalized in {"127.0.0.1", "localhost", "::1"}


def _default_gateway_token_path() -> Path:
    """Return the path of the persisted gateway bearer token file.

    The token is stored in ``~/.hachi/gateway-token`` and created with
    0o600 permissions (owner-read-write only) on POSIX systems.
    Windows does not support Unix permissions, but the file is placed in the
    user home directory which is access-controlled by the OS.
    """
    return Path.home() / ".hachi" / "gateway-token"


def _load_or_generate_gateway_token() -> tuple[str, bool]:
    """Load the persisted gateway bearer token or generate and persist a new one.

    Returns:
        A ``(token, generated)`` pair where ``generated`` is *True* when a new
        token was created (so the caller can print it to the console).
    """
    import secrets as _secrets
    import stat

    token_path = _default_gateway_token_path()
    token_path.parent.mkdir(parents=True, exist_ok=True)

    if token_path.exists():
        token = token_path.read_text(encoding="utf-8").strip()
        if token:
            return token, False

    # Generate a new token, write it, and chmod 0600 on POSIX.
    token = _secrets.token_urlsafe(32)
    token_path.write_text(token + "\n", encoding="utf-8")
    try:
        token_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except NotImplementedError:
        pass  # Windows: chmod is a no-op here; OS-level ACLs protect the file.
    return token, True


def _resolve_gateway_auth_token(host: str) -> str:
    """Resolve (or generate) the bearer token for the gateway HTTP server.

    Resolution order:
    1. ``HACHI_GATEWAY_API_TOKEN`` env var (explicit, takes precedence).
    2. ``HACHI_GATEWAY_API_TOKEN_FILE`` env var → read the file.
    3. Persisted token file (``~/.hachi/gateway-token``).
    4. Generate a new ``secrets.token_urlsafe(32)``, persist it, print once.

    Loopback binding does not skip authentication; it gets a generated token.
    Non-loopback binding still REQUIRES an explicit token (options 1 or 2 above)
    because the auto-generated token path is only safe for a single machine.

    Returns:
        The resolved bearer token string.

    Raises:
        OSError: When binding to a non-loopback host and no explicit token is set.
    """
    token = (read_env("HACHI_GATEWAY_API_TOKEN") or "").strip()
    if not token:
        token_file = (read_env("HACHI_GATEWAY_API_TOKEN_FILE") or "").strip()
        if token_file:
            try:
                token = Path(token_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise OSError(
                    f"Unable to read HACHI_GATEWAY_API_TOKEN_FILE at '{token_file}': {exc}"
                ) from exc
    if token:
        return token

    # No explicit token configured.
    if not _is_loopback_host(host):
        raise OSError(
            "HACHI_GATEWAY_API_TOKEN (or HACHI_GATEWAY_API_TOKEN_FILE) is required "
            "when binding the gateway to a non-loopback host."
        )

    # Loopback: load or generate a persistent token.
    token, generated = _load_or_generate_gateway_token()
    if generated:
        token_path = _default_gateway_token_path()
        console.print(
            f"\n[bold yellow]Gateway token generated and saved to:[/bold yellow] {token_path}\n"
            f"[bold]Token:[/bold] [cyan]{token}[/cyan]\n"
            f"[dim]Set Authorization: Bearer {token} in your client.\n"
            f"Re-run to reuse the same token, or delete the file to rotate.[/dim]\n"
        )
    return token


def _wait_for_gateway_readiness(base_url: str, timeout_seconds: float) -> None:
    """Block until the running gateway answers its readiness route.

    The answer can be a 503 that lists blockers. It still proves the app is serving,
    which is all the URL Hachi prints needs, and it keeps the command working on a
    machine that has not been set up for a provider yet.

    Args:
        base_url: The URL the server reported, such as ``http://127.0.0.1:8787``.
        timeout_seconds: The most time to wait for the first answer.

    Raises:
        OSError: If the server does not answer within the budget.
    """
    url = f"{base_url}/readiness"
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            httpx.get(url, timeout=_READINESS_REQUEST_TIMEOUT_SECONDS)
        except httpx.HTTPError as exc:
            if time.monotonic() >= deadline:
                raise OSError(
                    f"The gateway did not answer {url} within {timeout_seconds:g} seconds."
                ) from exc
        else:
            return
        time.sleep(_READINESS_POLL_INTERVAL_SECONDS)


def _mark_oauth_non_interactive() -> None:
    """Mark this headless server process so a first-time Google OAuth call fails fast.

    The call then tells the user to run `hachi auth google` instead of opening a
    browser and blocking about two minutes on a server with no display. `hachi auth
    google` runs in its own interactive process and is unaffected, and a value the
    user already set is kept.
    """
    set_env_default("HACHI_OAUTH_NONINTERACTIVE", "1")


def _run_gateway_http_server(host: str, port: int, attach_runtime: bool) -> None:
    """Run typed gateway endpoints for web and TUI consumers."""
    _mark_oauth_non_interactive()

    # Enable the rotating log when running as a daemon (log path from env or default).
    from hachi.daemon import _default_log_path, setup_rotating_log

    _daemon_log = read_env("HACHI_DAEMON_LOG")
    if _daemon_log:
        setup_rotating_log(Path(_daemon_log))
    elif not any(True for h in logging.getLogger().handlers if hasattr(h, "baseFilename")):
        # Only attach file logging if no file handler is already present (e.g. not in tests).
        setup_rotating_log(_default_log_path())

    ensure_workspace()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)
    server: GatewayHTTPServer | None = None
    runtime: _InProcessGatewayRuntime | None = None
    try:
        server, base_url, runtime = _start_gateway_server(
            host=host,
            port=port,
            attach_runtime=attach_runtime,
        )
    except OSError as exc:
        console.print(f"[bold red]Failed to start gateway server:[/] {exc}")
        raise typer.Exit(1) from exc

    runtime_lines = ""
    if attach_runtime:
        runtime_lines = (
            f"Send Message: [cyan]{base_url}/sessions/{{session_id}}/messages[/cyan]\n"
            f"Session Events: [cyan]{base_url}/sessions/{{session_id}}/events[/cyan]\n"
            f"Session State: [cyan]{base_url}/sessions/{{session_id}}[/cyan]\n"
        )

    # Auth is always enabled; show guidance regardless of env var origin.
    no_auth = read_env("HACHI_GATEWAY_NO_AUTH", "").strip() == "1"
    if no_auth:
        auth_lines = "[bold red]WARNING: Auth disabled (HACHI_GATEWAY_NO_AUTH=1).[/bold red]\n"
    else:
        auth_lines = "Auth: [cyan]Authorization: Bearer <token>[/cyan]\n"
        token_path = _default_gateway_token_path()
        if not read_env("HACHI_GATEWAY_API_TOKEN") and token_path.exists():
            auth_lines += f"Token file: [cyan]{token_path}[/cyan]\n"

    console.print(
        Panel(
            "[bold green]Gateway HTTP server is running.[/bold green]\n\n"
            f"Base URL: [cyan]{base_url}[/cyan]\n"
            f"Readiness: [cyan]{base_url}/readiness[/cyan]\n"
            f"Create Session: [cyan]{base_url}/sessions[/cyan]\n"
            f"OpenAPI: [cyan]{base_url}/openapi.json[/cyan]\n"
            f"Docs: [cyan]{base_url}/docs[/cyan]\n\n"
            f"{auth_lines}"
            f"{runtime_lines}"
            "Press [bold]Ctrl+C[/bold] to stop.",
            title="Gateway",
            border_style="green",
        )
    )

    try:
        _wait_until_interrupted()
    except KeyboardInterrupt:
        console.print("[dim]Stopping gateway server...[/dim]")
    finally:
        if runtime is not None:
            runtime.shutdown()
        if server is not None:
            server.stop()


def _start_gateway_server(
    host: str = "127.0.0.1",
    port: int = 0,
    attach_runtime: bool = False,
    resume_session_id: str | None = None,
) -> tuple[GatewayHTTPServer, str, _InProcessGatewayRuntime | None]:
    """Start local gateway server and return ``(server, base_url, runtime_bridge)``.

    Startup guards:
    - ``HACHI_GATEWAY_NO_AUTH=1`` is rejected when binding a non-loopback host.
    - A non-loopback bind without a resolvable auth token raises :class:`OSError`.

    Both checks run before the server thread is created so failures are surfaced
    immediately at call time, not asynchronously inside the server thread.
    """
    # Guard 1: NO_AUTH is only permissible on loopback.
    _no_auth_env = read_env("HACHI_GATEWAY_NO_AUTH", "").strip() == "1"
    if _no_auth_env and not _is_loopback_host(host):
        raise OSError(
            f"HACHI_GATEWAY_NO_AUTH=1 is not permitted when binding to a non-loopback "
            f"host ('{host}'). Remove the env var or bind to 127.0.0.1/::1/localhost."
        )

    # Guard 2: non-loopback bind requires an explicit auth token.
    # _resolve_gateway_auth_token already raises OSError for non-loopback without a token,
    # but we call it here unconditionally so the error is clear and happens pre-server-start.
    auth_token = _resolve_gateway_auth_token(host)
    runtime = _InProcessGatewayRuntime() if attach_runtime else None
    # When resuming, capture the session id so the first on_connect call replays it.
    if runtime is not None and resume_session_id is not None:
        runtime._pending_resume_session_id = resume_session_id
    support = runtime or _InProcessGatewayRuntime()
    # Publish the active runtime so resume.py can rehydrate cold-start sessions.
    if runtime is not None:
        set_active_runtime(runtime)

    server = GatewayHTTPServer(
        _build_gateway_control_plane(runtime=runtime, support=support),
        host=host,
        port=port,
        auth_token=auth_token,
    )

    try:
        bound_port = server.start()
    except OSError as exc:
        console.print(f"[bold red]Failed to start gateway server:[/] {exc}")
        raise

    return server, f"http://{host}:{bound_port}", runtime


def _build_gateway_control_plane(
    runtime: _InProcessGatewayRuntime | None,
    support: _InProcessGatewayRuntime,
) -> GatewayControlPlane:
    try:
        max_active_sessions = int(read_env("HACHI_GATEWAY_MAX_SESSIONS", "100"))
    except ValueError:
        max_active_sessions = 100
    try:
        max_prompt_chars = int(read_env("HACHI_GATEWAY_MAX_PROMPT_CHARS", "100000"))
    except ValueError:
        max_prompt_chars = 100000

    return GatewayControlPlane(
        readiness_probe=_gateway_readiness_probe,
        on_connect=runtime.register_connection if runtime else None,
        on_disconnect=runtime.close_connection if runtime else None,
        on_chat=runtime.chat if runtime else None,
        read_events=runtime.read_events if runtime else None,
        get_session_state=runtime.session_state if runtime else None,
        get_recent_sessions=runtime.recent_sessions if runtime else None,
        get_session_messages=runtime.session_messages if runtime else None,
        delete_session=runtime.delete_session_record if runtime else None,
        get_runtime_events=runtime.runtime_events if runtime else None,
        get_mcp_inventory=runtime.mcp_inventory if runtime else None,
        get_active_jobs=runtime.active_jobs if runtime else None,
        get_failed_jobs=runtime.failed_jobs if runtime else None,
        get_permission_audit=runtime.permission_audit if runtime else None,
        get_subagent_reports=runtime.subagent_reports if runtime else None,
        get_capabilities=support.capabilities,
        get_config=support.get_config,
        update_provider=support.update_provider,
        validate_provider=support.validate_provider,
        update_permissions=support.update_permissions,
        update_memory=support.update_memory,
        list_models=support.list_models,
        get_setup_state=support.setup_state,
        apply_setup=support.apply_setup,
        list_schedules=runtime.list_schedules if runtime else None,
        cancel_schedule=runtime.cancel_schedule if runtime else None,
        toggle_schedule=runtime.toggle_schedule if runtime else None,
        run_schedule_now=runtime.run_schedule_now if runtime else None,
        # Web UI endpoints:
        get_skills=runtime.get_skills if runtime else None,
        get_memory=runtime.get_memory if runtime else None,
        get_memory_recall=runtime.get_memory_recall if runtime else None,
        get_og_graph=runtime.get_og_graph if runtime else None,
        get_authoring_targets=support.get_authoring_targets,
        get_authoring_target=support.get_authoring_target,
        authoring_generate=support.authoring_generate,
        authoring_apply=support.authoring_apply,
        authoring_revert=support.authoring_revert,
        authoring_save_source=support.authoring_save_source,
        get_spend=runtime.get_spend if runtime else None,
        get_spend_daily=support.get_spend_daily,
        set_capability_enabled=support.set_capability_enabled,
        # Memory CRUD:
        add_memory_fact=runtime.add_memory_fact if runtime else None,
        delete_memory_fact=runtime.delete_memory_fact if runtime else None,
        # Settings handlers:
        update_limits=support.update_limits,
        add_allowed_folder=support.add_allowed_folder,
        add_allowed_command=support.add_allowed_command,
        remove_allowed_folder=support.remove_allowed_folder,
        remove_allowed_command=support.remove_allowed_command,
        add_always_allow=support.add_always_allow,
        register_mcp_server=support.register_mcp_server,
        set_mcp_enabled=support.set_mcp_enabled,
        delete_mcp_server=support.delete_mcp_server,
        get_kennel=support.get_kennel,
        add_skill=support.add_skill_from_kennel,
        # Multi-provider admin:
        list_providers=support.list_providers,
        add_or_update_provider=support.add_or_update_provider,
        remove_provider=support.remove_provider,
        get_routing=support.get_routing,
        set_routing=support.set_routing,
        validate_routing=support.validate_routing,
        rollback_routing=support.rollback_routing,
        get_routing_audit=support.get_routing_audit,
        test_provider_connection=support.test_provider_connection,
        list_all_models=support.list_all_models,
        probe_provider=support.probe_provider,
        # Server-side turn interrupt
        on_interrupt=runtime.interrupt_session if runtime else None,
        # Credential manager (BB-9)
        store_secret=support.store_secret,
        list_secret_names=support.list_secret_names,
        delete_secret=support.delete_secret,
        # Tavily live reload (BB-11)
        reload_search_tools=support.reload_search_tools,
        max_active_sessions=max_active_sessions,
        max_prompt_chars=max_prompt_chars,
    )
