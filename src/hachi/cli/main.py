"""Hachi CLI entry point.

Provides the terminal interface for talking to the Hachi agent.
Uses Rich to render each step of a turn, including every tool call and its result.

Commands:
    hachi run          Start the interactive agent session.
    hachi onboard      Initialize the workspace.
    hachi permissions  View or reconfigure device permissions.
"""

import json
import logging
import os
import sys
import threading
from pathlib import Path

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.rule import Rule

from hachi.cli.commands.channel import channel_app
from hachi.cli.commands.config import register as register_config_commands
from hachi.cli.commands.daemon import daemon_app
from hachi.cli.commands.eval import eval_app
from hachi.cli.commands.jobs import jobs_app
from hachi.cli.commands.mcp import mcp_app
from hachi.cli.commands.memory import memory_app
from hachi.cli.commands.pack import ogpack_app
from hachi.cli.commands.schedule import schedule_app
from hachi.cli.commands.session import session_app
from hachi.cli.commands.skill import skill_app
from hachi.cli.gateway_runtime import _base as _runtime_base
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import (
    OnboardingService,
    default_api_key_env_for,
    get_hachi_paths,
    load_effective_config,
)
from hachi.core.memory import MEMORY_FOLDER, RECORDS_FILE, back_up_memory, describe_backend
from hachi.core.security import (
    CredentialVault,
    PermissionGate,
    create_default_secret_store,
)
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import (
    GatewayControlPlane,
    GatewayHTTPServer,
)
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.gateway.workspace import (
    ensure_device_permissions,
    ensure_workspace,
    get_permissions_file,
    get_workspace_dir,
    run_permissions_wizard,
    show_current_permissions,
)

app = typer.Typer(
    help="Hachi - The Autonomous Agent Engine powered by ObjectGraph",
    no_args_is_help=False,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(schedule_app, name="schedule")
app.add_typer(channel_app, name="channel")
app.add_typer(skill_app, name="skill")
app.add_typer(mcp_app, name="mcp")
app.add_typer(memory_app, name="memory")
app.add_typer(session_app, name="session")
app.add_typer(daemon_app, name="daemon")
app.add_typer(ogpack_app, name="pack")
app.add_typer(jobs_app, name="jobs")
app.add_typer(eval_app, name="eval")

# Sub-apps defined later in this file. They are registered here so they appear in --help.
keys_app = typer.Typer(help="Manage named API keys and credentials in the secure vault.")
og_app = typer.Typer(help="Manage ObjectGraph (.og) skill version history.")
app.add_typer(keys_app, name="keys")
app.add_typer(og_app, name="og")

# On Windows the default console encoding is often cp1252, which cannot represent
# Unicode arrows/dashes used throughout CLI output.  Reconfigure stdout/stderr to
# UTF-8 with replacement characters so output degrades gracefully instead of raising
# UnicodeEncodeError.  The reconfigure() call is a no-op on Python builds where the
# stream doesn't support it (e.g. when stdout is not a TextIOWrapper).
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_dotenv_into_environ(dotenv_path: Path) -> None:
    """Merge a .env file into os.environ (existing vars are NOT overwritten).

    This makes SMTP, Telegram, and Slack credentials set in .env visible to
    every tool that reads os.environ directly, in addition to the provider API-key
    path in core/llm/_client.py, which has its own .env fallback.

    Set ``HACHI_DISABLE_DOTENV_AUTOLOAD=1`` to skip the merge entirely. The pytest
    harness sets this in ``tests/conftest.py`` so the suite never pulls the
    developer's real provider keys into the process. Loading them flipped
    import-time skipif guards on live-gateway tests (flaky, order-dependent) and
    leaked real secrets into the test process.
    """
    if os.environ.get("HACHI_DISABLE_DOTENV_AUTOLOAD", "").strip() == "1":
        return
    if not dotenv_path.exists():
        return
    try:
        for line in dotenv_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except Exception:
        pass  # .env parse errors must never abort the CLI


_load_dotenv_into_environ(Path.cwd() / ".env")
# Also merge the user config-dir .env. That is where `hachi setup` persists API keys and
# OAuth client ids. Without this, a credential configured via the wizard was written to disk
# but never loaded on the next run (the loader only read cwd/.env), so Google and other
# integrations reported "not configured" despite being set. cwd/.env above wins on conflicts.
try:
    from hachi.core.config import get_hachi_paths as _get_hachi_paths

    _load_dotenv_into_environ(_get_hachi_paths().config_dir / ".env")
except Exception:
    pass  # path resolution must never abort the CLI

_logger = logging.getLogger(__name__)

console = Console()


def _resolve_version() -> str:
    """Best-effort package version for ``--version`` (falls back to a literal)."""
    try:
        from importlib.metadata import version

        return version("hachi-og")
    except Exception:
        return "0.1.0"


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"hachi {_resolve_version()}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(  # noqa: ARG001 - consumed eagerly by the callback
        False,
        "--version",
        "-v",
        help="Show the Hachi version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "-r",
        help="Pick a past session to resume (full context reload).",
    ),
    continue_latest: bool = typer.Option(
        False,
        "--continue",
        "-c",
        help="Resume the most recent session.",
    ),
    repl: bool = typer.Option(
        False,
        "--repl",
        help="Launch the legacy Rich REPL instead of the Textual TUI.",
    ),
) -> None:
    """Hachi, your autonomous personal assistant.

    Run `hachi` with no command to start the assistant. Use a subcommand
    (run, setup, doctor, skill, ...) for everything else; `hachi -h` lists them.
    """
    if ctx.invoked_subcommand is not None:
        return
    _launch_assistant(repl=repl, resume=resume, continue_latest=continue_latest)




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
      ``_GATEWAY_RESIDENT_WORKER`` slot in ``gateway_runtime._base``, it must be alive.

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
            resolved = _os.environ.get(env_name) if env_name else None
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
    worker = _runtime_base._GATEWAY_RESIDENT_WORKER
    if worker is not None:
        if worker.is_running:
            checks["job_worker"] = "ok"
        else:
            checks["job_worker"] = "resident worker thread is not alive"
            blockers.append("job_worker")
    else:
        checks["job_worker"] = "not started"  # not a blocker during pre-session startup

    return (len(blockers) == 0, blockers, checks)


#: Module-level slot for the most-recently-created in-process gateway runtime.
#: Set by :func:`_start_gateway_server` and the ``gateway`` command so that
#: :func:`~hachi.core.runtime.resume._do_resume` can call
#: :meth:`_InProcessGatewayRuntime.rehydrate_session` on cold-start resume
#: without importing the CLI or threading a runtime reference through every layer.
_ACTIVE_RUNTIME: "_InProcessGatewayRuntime | None" = None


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
    token = (os.environ.get("HACHI_GATEWAY_API_TOKEN") or "").strip()
    if not token:
        token_file = (os.environ.get("HACHI_GATEWAY_API_TOKEN_FILE") or "").strip()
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


def _run_gateway_http_server(host: str, port: int, attach_runtime: bool) -> None:
    """Run typed gateway endpoints for web and TUI consumers."""
    # Enable the rotating log when running as a daemon (log path from env or default).
    import os as _os

    # Mark this (headless server) process non-interactive so a first-time Google OAuth call
    # fails fast with a "run `hachi auth google`" message instead of opening a browser and
    # blocking ~120s on a server with no display. `hachi auth google` runs in its own
    # interactive process and is unaffected.
    _os.environ.setdefault("HACHI_OAUTH_NONINTERACTIVE", "1")

    from hachi.daemon import _default_log_path, setup_rotating_log

    _daemon_log = _os.environ.get("HACHI_DAEMON_LOG")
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
    no_auth = os.environ.get("HACHI_GATEWAY_NO_AUTH", "").strip() == "1"
    if no_auth:
        auth_lines = "[bold red]WARNING: Auth disabled (HACHI_GATEWAY_NO_AUTH=1).[/bold red]\n"
    else:
        auth_lines = "Auth: [cyan]Authorization: Bearer <token>[/cyan]\n"
        token_path = _default_gateway_token_path()
        if not os.environ.get("HACHI_GATEWAY_API_TOKEN") and token_path.exists():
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
    _no_auth_env = os.environ.get("HACHI_GATEWAY_NO_AUTH", "").strip() == "1"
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
        global _ACTIVE_RUNTIME  # noqa: PLW0603
        _ACTIVE_RUNTIME = runtime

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
        max_active_sessions = int(os.environ.get("HACHI_GATEWAY_MAX_SESSIONS", "100"))
    except ValueError:
        max_active_sessions = 100
    try:
        max_prompt_chars = int(os.environ.get("HACHI_GATEWAY_MAX_PROMPT_CHARS", "100000"))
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


def _apply_quick_setup_if_needed() -> None:
    """Silently apply a sensible default config on first run.

    Uses :meth:`~hachi.core.config.OnboardingService.best_provider_from_env`
    to pick the highest-priority provider whose credentials are present. Falls
    back to anthropic (the key may be missing; ``_pre_flight_check`` surfaces that).
    """
    service = OnboardingService()
    if not service.needs_setup():
        return

    provider = service.best_provider_from_env() or {
        "kind": "anthropic",
        "model": "claude-haiku-4-5",
        "api_key_env": "ANTHROPIC_API_KEY",
    }

    plan = service.build_tier_plan(
        "lightning",
        {
            "provider": provider,
            "permission_tier": "guided",
        },
    )
    service.apply_setup(plan)


def _interactive_first_run_setup(env_name: str, provider_kind: str) -> bool:
    """Interactively collect an API key when running in a terminal.

    Called by ``_pre_flight_check`` when a key is missing and stdin is a TTY.
    Offers three paths in priority order:

    1. Type the key now. It is written to ``os.environ`` for this session and
       appended to ``~/.config/hachi/.env`` for future sessions.
    2. Switch to a free alternative (Gemini free tier or local Ollama).
    3. Skip: return *False* and let ``_pre_flight_check`` abort the boot.

    Returns *True* if a key was accepted or a free provider was configured.
    """
    service = OnboardingService()
    detected = service.detect_environment()

    # Build a menu of free alternatives available right now.
    free_opts: list[tuple[str, str]] = []
    if detected.get("ollama_cli"):
        free_opts.append(("ollama", "Ollama (free, runs locally, already detected)"))
    # Gemini free tier is always an option (user may have a key or can get one).
    free_opts.append(("gemini", "Gemini free tier (get a key at https://aistudio.google.com/)"))

    console.print(
        "\n[bold yellow]You can still start now. Choose an option:[/bold yellow]\n"
        f"  [cyan]1[/cyan] Enter my [bold]{provider_kind}[/bold] API key now"
    )
    for i, (_, label) in enumerate(free_opts, start=2):
        console.print(f"  [cyan]{i}[/cyan] Switch to: {label}")
    console.print(f"  [cyan]{len(free_opts) + 2}[/cyan] Skip (I'll set the key manually)")

    valid_choices = [str(i) for i in range(1, len(free_opts) + 3)]
    try:
        pick = Prompt.ask("Your choice", choices=valid_choices, default="1")
    except (EOFError, KeyboardInterrupt):
        return False

    if pick == "1":
        # User wants to enter the key directly.
        try:
            key_value = Prompt.ask(f"Paste your {env_name}", password=True)
        except (EOFError, KeyboardInterrupt):
            return False
        key_value = (key_value or "").strip()
        if not key_value:
            console.print("[red]No key entered. Setup stopped.[/red]")
            return False
        # Inject into this process immediately.
        os.environ[env_name] = key_value
        # Persist to .env so future runs pick it up without a shell export.
        paths = get_hachi_paths()
        env_file = paths.config_dir / ".env"
        env_file.parent.mkdir(parents=True, exist_ok=True)
        lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
        lines = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
        lines.append(f"{env_name}={key_value}")
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        console.print(f"[green]✓[/green] Key saved to {env_file} and active for this session.")
        return True

    # Switch to a free alternative.
    opt_index = int(pick) - 2  # 0-based into free_opts
    if 0 <= opt_index < len(free_opts):
        alt_kind = free_opts[opt_index][0]
        if alt_kind == "gemini":
            try:
                key_value = Prompt.ask("Paste your GEMINI_API_KEY", password=True)
            except (EOFError, KeyboardInterrupt):
                return False
            key_value = (key_value or "").strip()
            if not key_value:
                console.print("[red]No key entered. Setup stopped.[/red]")
                return False
            os.environ["GEMINI_API_KEY"] = key_value
            paths = get_hachi_paths()
            env_file = paths.config_dir / ".env"
            env_file.parent.mkdir(parents=True, exist_ok=True)
            lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
            lines = [ln for ln in lines if not ln.startswith("GEMINI_API_KEY=")]
            lines.append(f"GEMINI_API_KEY={key_value}")
            env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Re-configure the provider to use the chosen alternative.
        provider_cfg = service.best_provider_from_env() or {
            "kind": alt_kind,
            "model": "gemini-2.0-flash" if alt_kind == "gemini" else "llama3",
        }
        plan = service.build_tier_plan(
            "lightning", {"provider": provider_cfg, "permission_tier": "guided"}
        )
        service.apply_setup(plan)
        console.print(f"[green]✓[/green] Switched to [bold]{provider_cfg['kind']}[/bold].")
        return True

    # Skip chosen.
    return False


def _pre_flight_check() -> bool:
    """Validate that the configured provider is ready to use.

    Runs **after** ``_apply_quick_setup_if_needed`` so the config is always
    present. Returns *True* when the provider is ready; prints a clear
    actionable banner and returns *False* when the API key is missing or the
    provider config is broken.

    When stdin is a TTY, offers an interactive recovery path so first-time
    users can paste their key without dropping to a shell.
    """
    cfg = load_effective_config()
    service = OnboardingService()
    api_key_env = getattr(cfg.provider, "api_key_env", None)
    ok, msg = service.validate_provider(kind=cfg.provider.kind, api_key_env=api_key_env)
    if ok:
        return True

    env_name = api_key_env or default_api_key_env_for(cfg.provider.kind) or "YOUR_API_KEY_ENV"
    provider_links: dict[str, str] = {
        "anthropic": "https://console.anthropic.com/settings/keys",
        "openai-compatible": "https://platform.openai.com/api-keys",
        "groq": "https://console.groq.com/keys",
        "together": "https://api.together.xyz/settings/api-keys",
        "deepseek": "https://platform.deepseek.com/api_keys",
        "openrouter": "https://openrouter.ai/keys",
        "gemini": "https://aistudio.google.com/",
    }
    link = provider_links.get(cfg.provider.kind, "")
    link_line = f"Get a key: [link]{link}[/link]\n" if link else ""

    # The onboarding panel must work in non-interactive/piped
    # contexts (CI, Docker, subprocess).  Use ``hachi secrets --set``
    # (cross-platform) instead of Unix-only ``export VAR=...`` so the guidance
    # is actionable on Windows where ``export`` does not exist.
    if sys.stdin.isatty():
        # TTY: show export as a convenient shell shorthand alongside the CLI.
        fix_cmd = (
            f"  hachi secrets --set {env_name}=<your-key>\n"
            f"  [dim]or set the env var:[/dim] [green]{env_name}=<your-key>[/green]"
        )
    else:
        # Non-TTY/piped: skip the shell env-var hint, which may not be applicable,
        # and we must not hang waiting for input.  Give the CLI command only.
        fix_cmd = f"  hachi secrets --set {env_name}=<your-key>"

    console.print(
        Panel(
            f"[bold red]API key missing. Hachi cannot start yet.[/bold red]\n\n"
            f"{msg}\n\n"
            f"[bold]Fix (one command):[/bold]\n"
            f"{fix_cmd}\n\n"
            f"{link_line}"
            f"Then run [bold]hachi run[/bold] again.\n"
            f"Or run [bold]hachi quickstart[/bold] to choose a different provider.",
            title="[bold red]Not ready[/bold red]",
            border_style="red",
        )
    )

    # Interactive recovery: offer to collect the key right now when in a TTY.
    # In non-TTY contexts return False immediately; never hang on input.
    if sys.stdin.isatty():
        fixed = _interactive_first_run_setup(env_name, cfg.provider.kind)
        if fixed:
            cfg2 = load_effective_config()
            api_key_env2 = getattr(cfg2.provider, "api_key_env", None)
            ok2, _ = service.validate_provider(kind=cfg2.provider.kind, api_key_env=api_key_env2)
            return ok2

    return False


def _render_event(event_type: str, data: dict):
    """Render each significant action of a turn in the terminal as it happens.

    The ExecutionLoop calls this for every event.
    """
    if event_type in ("thinking", "thinking.step"):
        iteration = data.get("iteration", "?")
        console.print(Rule(f"[dim]Step {iteration}[/dim]", style="dim"))

    elif event_type in ("tool_call", "tool.call.started"):
        tool_name = data.get("name", "unknown")
        tool_input = data.get("input", {})

        # Format the input nicely
        input_display = json.dumps(tool_input, indent=2, default=str)
        if len(input_display) > 300:
            input_display = input_display[:300] + "\n  ..."

        console.print(
            Panel(
                f"[bold yellow]{tool_name}[/bold yellow]\n[dim]{input_display}[/dim]",
                title="[bold cyan]Tool Call[/bold cyan]",
                border_style="cyan",
                padding=(0, 1),
            )
        )

    elif event_type in ("tool_result", "tool.call.completed"):
        tool_name = data.get("name", "unknown")
        result = data.get("result", data.get("result_preview", ""))

        # Truncate long results for display
        if len(result) > 400:
            display_result = result[:400] + "\n..."
        else:
            display_result = result

        console.print(
            Panel(
                f"[dim]{display_result}[/dim]",
                title=f"[bold green]Result: {tool_name}[/bold green]",
                border_style="green",
                padding=(0, 1),
            )
        )

    elif event_type in ("text_chunk", "text.stream.delta"):
        # Intermediate text from the model (before it decides on a tool call)
        text = data.get("text", "")
        if text.strip():
            console.print(f"  [dim italic]{text[:200]}[/dim italic]")

    elif event_type in ("compaction", "memory.compaction"):
        old_skill = data.get("old_skill", "none")
        new_skill = data.get("new_skill", "unknown")
        console.print(
            Panel(
                f"[bold]Context switch detected[/bold]\n"
                f"[dim]{old_skill}[/dim] -> [bold cyan]{new_skill}[/bold cyan]\n"
                f"[dim]Previous task context compacted to save tokens.[/dim]",
                title="[bold yellow]Memory Compaction[/bold yellow]",
                border_style="yellow",
                padding=(0, 1),
            )
        )

    elif event_type == "boot.progress":
        idx = data.get("index", "?")
        total = data.get("total", "?")
        message = data.get("message", "Booting")
        console.print(f"[dim]Boot {idx}/{total}: {message}[/dim]")

    elif event_type == "boot.complete":
        console.print("[green]Runtime boot complete.[/green]")

    elif event_type == "permission.decided":
        decision = data.get("decision", "unknown")
        tool = data.get("tool", "unknown")
        console.print(f"[bold]Permission {decision}[/bold] for {tool}")

    elif event_type == "subagent.started":
        console.print(f"[cyan]Sub-agent started:[/cyan] {data.get('role', 'unknown')}")

    elif event_type == "subagent.completed":
        console.print(
            f"[cyan]Sub-agent completed:[/cyan] {data.get('role', 'unknown')} "
            f"({data.get('status', 'unknown')})"
        )


@app.command()
def onboard():
    """Initialize the ~/.hachi/ workspace.

    Run this when installing the agent for the first time.
    """
    try:
        ensure_workspace()
        console.print(
            Panel(
                "[bold green]Hachi workspace initialized successfully![/bold green]\n\n"
                f"Your config directory: [cyan]{get_workspace_dir()}[/cyan]\n"
                f"Your skills directory: [cyan]{get_hachi_paths().skills_dir}[/cyan]",
                title="Setup Complete",
            )
        )
    except Exception as e:
        console.print(f"[bold red]Error initializing workspace:[/] {e}")


def _run_quickstart_wizard(
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    tier: str | None = None,
    yes: bool = False,
    skip_verify: bool = False,
) -> None:
    """Shared handler for ``hachi quickstart`` and ``hachi init``."""
    from hachi.cli.wizard import run_guided_setup

    ensure_workspace()
    try:
        result = run_guided_setup(
            console=console,
            provider=provider,
            model=model,
            base_url=base_url,
            tier=tier,
            yes=yes,
            skip_verify=skip_verify,
        )
    except KeyboardInterrupt:
        console.print(
            "\n[yellow]Setup cancelled. Nothing was saved.[/yellow] Run "
            "[bold]hachi quickstart[/bold] to start over."
        )
        raise typer.Exit(130) from None
    except ValueError as e:
        console.print(f"[red]Setup failed:[/red] {e}")
        raise typer.Exit(1) from e

    if result.next_action == "run":
        _launch_assistant(repl=False, resume=False, continue_latest=False)
    elif result.next_action == "serve":
        # Pass the defaults explicitly: ``serve`` is a Typer command, so calling it
        # bare hands its ``OptionInfo`` sentinels to the gateway as real values
        # (BB-109 / #184).
        serve(
            host=_SERVE_DEFAULT_HOST,
            port=_SERVE_DEFAULT_PORT,
            no_frontend=_SERVE_DEFAULT_NO_FRONTEND,
        )


@app.command()
def quickstart(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
):
    """Set up Hachi interactively: pick a provider, verify credentials live, and set guardrails."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


@app.command("init")
def init_command(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
):
    """Guided first-time setup (alias for ``hachi quickstart``)."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


@app.command()
def permissions(
    reset: bool = typer.Option(
        False, "--reset", help="Re-run the permissions wizard from scratch."
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Set the tier directly: sandbox, guided, or unrestricted."
    ),
    allow: str | None = typer.Option(None, "--allow", help="Add a folder path to allowed_paths."),
    block: str | None = typer.Option(None, "--block", help="Add a folder path to blocked_paths."),
):
    """View or modify device permissions.

    Without flags, shows the current permission configuration.
    Use --reset to re-run the wizard, --tier to switch tiers,
    or --allow/--block to add paths.
    """
    from hachi.core.security import generate_permissions_og

    permissions_file = get_permissions_file()

    # --reset: Re-run the wizard
    if reset:
        if permissions_file.exists():
            permissions_file.unlink()
        run_permissions_wizard(console)
        return

    # --tier: Quick tier switch
    if tier:
        if tier not in ("sandbox", "guided", "unrestricted"):
            console.print(
                f"[bold red]Invalid tier:[/] '{tier}'. Must be: sandbox, guided, unrestricted."
            )
            raise typer.Exit(1)

        content = generate_permissions_og(tier)
        with open(permissions_file, "w", encoding="utf-8") as f:
            f.write(content)
        console.print(f"[bold green]Permission tier set to:[/] {tier}")
        show_current_permissions(console)
        return

    # --allow: Add a path to allowed_paths
    if allow:
        _modify_permissions_path(permissions_file, "allowed_paths", allow, "add", console)
        return

    # --block: Add a path to blocked_paths
    if block:
        _modify_permissions_path(permissions_file, "blocked_paths", block, "add", console)
        return

    # No flags: Show current permissions
    if not permissions_file.exists():
        console.print("[yellow]No permissions configured yet.[/yellow]")
        console.print("Run [bold]hachi permissions --reset[/bold] to set up permissions.")
        return

    show_current_permissions(console)


def _modify_permissions_path(
    permissions_file: Path,
    field: str,
    path: str,
    action: str,
    console,
):
    """Modify a path field (allowed_paths or blocked_paths) in device-permissions.og.

    Reads the current file, finds the filesystem node's config, appends the path,
    and rewrites the file cleanly.

    Args:
        permissions_file: Path to device-permissions.og.
        field: 'allowed_paths' or 'blocked_paths'.
        path: The path string to add.
        action: 'add' (future: 'remove').
        console: Rich console for output.
    """
    if not permissions_file.exists():
        console.print(
            "[yellow]No permissions file found. Run 'hachi permissions --reset' first.[/yellow]"
        )
        return

    # Read current file content
    with open(permissions_file, encoding="utf-8") as f:
        content = f.read()

    # Find the filesystem node's field and append the path
    resolved = str(Path(path).expanduser().resolve())
    lines = content.splitlines()
    modified = False

    for i, line in enumerate(lines):
        if line.strip().startswith(f"{field}="):
            current_value = line.split("=", 1)[1].strip()
            # Compare exact comma-separated tokens, not a substring (otherwise
            # adding 'C:\\a' is wrongly rejected when 'C:\\abc' is already present).
            existing = [token.strip() for token in current_value.split(",") if token.strip()]
            if resolved in existing:
                console.print(f"[yellow]'{resolved}' is already in {field}.[/yellow]")
                return
            existing.append(resolved)
            lines[i] = f"{field}={', '.join(existing)}"
            modified = True
            break

    if not modified:
        console.print(
            f"[red]Could not find '{field}' in the permissions file. Re-run with --reset.[/red]"
        )
        return

    with open(permissions_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    console.print(f"[bold green]Added[/] '{resolved}' to {field}.")
    show_current_permissions(console)


@app.command()
def reauth():
    """Clear stored API credentials (like Slack/Notion tokens) so you can update them."""
    vault = CredentialVault()
    deleted = vault.clear_all()
    if deleted > 0:
        console.print(
            Panel(
                "[bold green]Credentials cleared successfully![/bold green]\n\n"
                "The next time you boot Hachi and trigger an integration,\n"
                "you will be prompted to enter your new tokens.",
                title="Reauthentication Complete",
                border_style="green",
            )
        )
    else:
        console.print("[yellow]No credentials vault found. You're already starting fresh.[/yellow]")


def _run_repl() -> None:
    """Start the compatibility Rich REPL agent session."""
    ensure_workspace()
    _apply_quick_setup_if_needed()

    # Ensure device permissions exist (runs wizard on first launch)
    ensure_device_permissions(console)

    console.print("[dim]Booting Hachi...[/dim]")

    try:
        agent: AgentSession = boot_agent(on_event=_render_event)
    except Exception as e:
        console.print(f"\n[bold red]Failed to boot agent:[/] {e}")
        console.print(
            "[yellow]Hint: Make sure your ANTHROPIC_API_KEY environment variable is set.[/yellow]"
        )
        raise typer.Exit(1) from None

    # Boot banner with permission tier
    skill_count = agent.skill_engine.node_count
    perm_summary = agent.permission_gate.summary

    console.print(
        Panel(
            f"[bold magenta]Hachi is online.[/bold magenta]\n"
            f"Skills loaded: [cyan]{skill_count}[/cyan] | {perm_summary}\n"
            f"Type [bold]'exit'[/bold] or [bold]'quit'[/bold] to terminate.",
            border_style="magenta",
        )
    )

    while True:
        try:
            user_input = Prompt.ask("\n[bold cyan]You[/bold cyan]")

            if user_input.strip().lower() in ["exit", "quit"]:
                console.print("[dim]Shutting down Hachi...[/dim]")
                agent.shutdown()
                break

            if not user_input.strip():
                continue

            # The loop will emit events via _render_event as it executes
            response = agent.chat(user_input)

            # Render the final response
            console.print(Rule("[bold magenta]Hachi[/bold magenta]", style="magenta"))
            console.print(Markdown(response))

        except KeyboardInterrupt:
            console.print("\n[dim]Session interrupted. Shutting down...[/dim]")
            agent.shutdown()
            break
        except Exception as e:
            console.print(f"\n[bold red]Error:[/] {e}")


def _resolve_resume_target(*, resume: bool, continue_latest: bool) -> str | None:
    """Resolve which prior session (if any) to resume into the new TUI session.

    ``--continue`` picks the most recent session non-interactively; ``--resume``
    prints a numbered list and asks the operator to choose. Returns the chosen
    session id, or None when nothing is selected.
    """
    if not (resume or continue_latest):
        return None

    store = SessionStore()
    try:
        if continue_latest:
            sid = store.get_latest_session_id()
            if not sid:
                console.print("[yellow]No previous session to continue. Starting fresh.[/yellow]")
            return sid

        sessions = store.get_recent_sessions(limit=10)
        if not sessions:
            console.print("[yellow]No previous sessions found. Starting fresh.[/yellow]")
            return None

        console.print(Rule("[bold magenta]Resume a session[/bold magenta]", style="magenta"))
        for index, item in enumerate(sessions, start=1):
            started = str(item.get("started_at", ""))[:19].replace("T", " ")
            turns = item.get("total_turns", 0)
            model = item.get("model", "unknown")
            title = (item.get("title") or "").strip()
            title_prefix = f"[white]{title}[/white]  " if title else ""
            console.print(
                f"  [cyan]{index}[/cyan]. {title_prefix}{started}"
                f"  ·  {turns} turns  ·  [dim]{model}[/dim]"
            )

        choice = Prompt.ask(
            "Select a session number (or press Enter to start fresh)", default=""
        ).strip()
        if not choice:
            return None
        try:
            selected = sessions[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[yellow]Invalid selection. Starting fresh.[/yellow]")
            return None
        return str(selected.get("id"))
    finally:
        store.shutdown()


def _launch_assistant(*, repl: bool, resume: bool, continue_latest: bool) -> None:
    """Shared entry point for `hachi` and `hachi run`.

    REST-only: boots an in-process gateway HTTP server on loopback and launches
    the Hachi Cockpit (Textual TUI) against it over the typed REST/SSE API. This is
    the same gateway that serves the web UI. Pass ``--repl`` for the legacy Rich REPL.
    """
    ensure_workspace()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)
    ensure_device_permissions(console)

    if repl:
        _run_repl()
        return

    resume_id = _resolve_resume_target(resume=resume, continue_latest=continue_latest)
    if (resume or continue_latest) and not resume_id:
        # _resolve_resume_target already printed an appropriate message.
        pass

    _launch_cockpit(resume_session_id=resume_id)


def _launch_cockpit(resume_session_id: str | None = None) -> None:
    """Boot an in-process gateway and run the Hachi Cockpit against it.

    The cockpit is a REST-only surface: it talks to the gateway over HTTP/SSE on
    loopback, never to the orchestrator in-process. The gateway (and its attached
    runtime) is torn down cleanly when the cockpit exits.

    Args:
        resume_session_id: When set, the first session booted by the runtime will
            replay this prior session's transcript so context carries over.
    """
    from hachi.daemon import _default_log_path, setup_rotating_log
    from hachi.tui.cockpit.app import CockpitApp

    # Route gateway/uvicorn logs to a rotating file so they never spew over the
    # Textual UI (or leave a stray traceback on exit). The cockpit owns the
    # terminal; the gateway runs silently in a background thread.
    if not any(hasattr(h, "baseFilename") for h in logging.getLogger().handlers):
        setup_rotating_log(_default_log_path())

    host = "127.0.0.1"
    try:
        token = _resolve_gateway_auth_token(host)
        server, base_url, runtime = _start_gateway_server(
            host=host,
            port=0,
            attach_runtime=True,
            resume_session_id=resume_session_id,
        )
    except OSError as exc:
        console.print(f"[bold red]Failed to start the gateway:[/] {exc}")
        raise typer.Exit(1) from exc

    try:
        CockpitApp(base_url=base_url, token=token).run()
    finally:
        if runtime is not None:
            runtime.shutdown()
        server.stop()


def _run_once(prompt: str) -> None:
    """Run a single agent turn non-interactively and print the reply.

    Powers ``hachi run --once`` (and the bare positional ``hachi run "<task>"``):
    boots an agent, runs one :meth:`AgentSession.chat` turn, writes ONLY the reply
    to stdout so it pipes byte-clean into scripts and CI, then exits. Diagnostics
    and errors go through ``console`` (Rich/stderr-ish) so they never contaminate
    the piped reply on success.
    """
    try:
        agent: AgentSession = boot_agent()
    except Exception as exc:  # noqa: BLE001 - any boot failure is a clean exit 1
        console.print(f"[bold red]Failed to boot agent:[/] {exc}")
        console.print(
            "[yellow]Hint: set your provider API key (e.g. ANTHROPIC_API_KEY) "
            "or run `hachi setup`.[/yellow]"
        )
        raise typer.Exit(1) from None

    try:
        response = agent.chat(prompt)
    except Exception as exc:  # noqa: BLE001 - a turn failure is a clean exit 1
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(1) from None
    finally:
        try:
            agent.shutdown()
        except Exception:  # noqa: BLE001 - shutdown is best-effort
            pass

    # Raw echo (not console.print): keep stdout unwrapped and ANSI-free so the
    # reply pipes cleanly into `jq`, files, and downstream commands.
    typer.echo(response)


@app.command()
def run(
    prompt: str | None = typer.Argument(
        None,
        help="One-shot task text. With this (or --once) Hachi runs a single turn, "
        "prints the reply, and exits without opening the TUI. Quote multi-word prompts.",
    ),
    once: bool = typer.Option(
        False,
        "--once",
        help="Run a single turn and exit instead of opening the TUI. Reads the "
        "prompt from the argument, or from stdin when piped.",
    ),
    repl: bool = typer.Option(
        False,
        "--repl",
        help="Launch the legacy Rich REPL instead of the Textual TUI.",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "-r",
        help="Pick a past session to resume (full context reload).",
    ),
    continue_latest: bool = typer.Option(
        False,
        "--continue",
        "-c",
        help="Resume the most recent session.",
    ),
):
    """Start Hachi.

    Default: Textual TUI.
    One-shot: ``hachi run --once "your task"`` (or pipe a prompt via stdin) runs a
    single turn, prints the reply, and exits without the TUI. Useful in scripts and CI.
    Fallback: pass --repl for the legacy terminal REPL.
    """
    # --resume / --continue are no-argument session pickers; a stray token after
    # them (e.g. the old `hachi run --resume <id>` form) now binds to `prompt`, so
    # reject that combination explicitly instead of silently running a one-shot.
    if (resume or continue_latest) and prompt is not None:
        console.print(
            "[bold red]Error:[/] --resume/--continue take no argument. Use them "
            'alone to pick a session, or `hachi run --once "your task"` for a '
            "one-shot run."
        )
        raise typer.Exit(2)

    # One-shot: an explicit --once, or any positional prompt, means "single turn,
    # no TUI". --once with no argument reads the prompt from stdin when piped.
    if once or prompt is not None:
        text = (prompt or "").strip()
        if not text and once and not sys.stdin.isatty():
            text = sys.stdin.read().strip()
        if not text:
            console.print(
                "[bold red]Error:[/] one-shot mode needs a prompt. Pass it as an "
                'argument (hachi run --once "your task") or pipe it via stdin.'
            )
            raise typer.Exit(2)
        _run_once(text)
        return

    _launch_assistant(repl=repl, resume=resume, continue_latest=continue_latest)


@app.command("cockpit")
def cockpit(
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        envvar="HACHI_GATEWAY_URL",
        help="Gateway base URL (e.g. http://127.0.0.1:8787). "
        "Falls back to $HACHI_GATEWAY_URL; omit for offline placeholder mode.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HACHI_GATEWAY_TOKEN",
        help="Bearer token for the gateway. Falls back to $HACHI_GATEWAY_TOKEN.",
    ),
):
    """Launch the Hachi Cockpit, the REST-only terminal UI.

    Talks to a running ``hachi gateway`` over HTTP when ``--base-url`` (or
    ``$HACHI_GATEWAY_URL``) is set; otherwise renders representative placeholder
    data so the surface is always demonstrable. For an interactive agent chat
    session, use ``hachi run`` (live chat streaming is not yet wired here).
    """
    # Lazy import: the cockpit is a self-contained REST-only surface and must not
    # pull the in-process agent stack into CLI startup.
    from hachi.tui.cockpit.app import CockpitApp

    CockpitApp(base_url=base_url, token=token).run()


@app.command("run-repl")
def run_repl_command():
    """Launch the compatibility Rich REPL explicitly."""
    _run_repl()


@app.command("gateway")
def gateway(
    host: str = typer.Option("127.0.0.1", "--host", help="Gateway bind address."),
    port: int = typer.Option(8787, "--port", min=0, max=65535, help="Gateway bind port."),
    runtime: bool = typer.Option(
        True,
        "--runtime/--no-runtime",
        help="Attach in-process runtime so chat/events/session endpoints are available.",
    ),
):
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


@app.command("serve")
def serve(
    host: str = typer.Option(_SERVE_DEFAULT_HOST, "--host", help="Gateway bind address."),
    port: int = typer.Option(
        _SERVE_DEFAULT_PORT, "--port", min=0, max=65535, help="Gateway bind port."
    ),
    no_frontend: bool = typer.Option(
        _SERVE_DEFAULT_NO_FRONTEND,
        "--no-frontend",
        help="Skip mounting the pre-built frontend (frontend/dist).",
    ),
):
    """Start the Hachi gateway AND serve the pre-built web frontend in one command.

    Binds the gateway HTTP server on *host:port*, auto-generates a bearer token
    (or reuses the persisted one at ~/.hachi/gateway-token), mounts the pre-built
    frontend at ``frontend/dist`` on the root path, and prints the URL.

    This is the recommended single-terminal way to run Hachi:

        hachi serve            # http://127.0.0.1:8787

    Use ``hachi gateway`` if you want the backend API without the frontend.
    """
    # Headless server → fail fast on a first-time Google OAuth call (run `hachi auth google`)
    # instead of opening a browser and blocking ~120s on a display-less server.
    os.environ.setdefault("HACHI_OAUTH_NONINTERACTIVE", "1")

    # Locate the pre-built frontend distribution directory.
    _frontend_dist: Path | None = None
    if not no_frontend:
        candidates = [
            Path(__file__).resolve().parents[3] / "frontend" / "dist",
            Path.cwd() / "frontend" / "dist",
        ]
        for candidate in candidates:
            if candidate.is_dir():
                _frontend_dist = candidate
                break
        if _frontend_dist is None:
            console.print(
                "[yellow]Warning: frontend/dist not found. "
                "Run [bold]npm run build --prefix frontend[/bold] first "
                "to serve the web UI. Starting gateway-only.[/yellow]"
            )

    ensure_workspace()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)

    runtime: _InProcessGatewayRuntime | None = None
    server: GatewayHTTPServer | None = None
    try:
        auth_token = _resolve_gateway_auth_token(host)
        runtime = _InProcessGatewayRuntime()
        # Publish the active runtime so resume.py can rehydrate cold-start sessions.
        global _ACTIVE_RUNTIME  # noqa: PLW0603
        _ACTIVE_RUNTIME = runtime

        server = GatewayHTTPServer(
            _build_gateway_control_plane(runtime=runtime, support=runtime),
            host=host,
            port=port,
            auth_token=auth_token,
            frontend_dist=_frontend_dist,
        )
        bound_port = server.start()
        base_url = f"http://{host}:{bound_port}"
    except OSError as exc:
        console.print(f"[bold red]Failed to start gateway:[/] {exc}")
        raise typer.Exit(1) from exc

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


@app.command("gateway-status")
def gateway_status(
    host: str = typer.Option("127.0.0.1", "--host", help="Gateway host to check."),
    port: int = typer.Option(8787, "--port", help="Gateway port to check."),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
    timeout: float = typer.Option(2.0, "--timeout", help="Connection timeout in seconds."),
) -> None:
    """Check whether a local Hachi gateway is reachable and healthy."""
    import urllib.error
    import urllib.request

    url = f"http://{host}:{port}/health"
    result: dict = {"host": host, "port": port, "url": url}
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            body = resp.read().decode("utf-8", errors="replace")
            result["status"] = "reachable"
            result["http_status"] = resp.status
            try:
                result["detail"] = json.loads(body)
            except Exception:
                result["detail"] = body[:200]
    except urllib.error.URLError as exc:
        result["status"] = "unreachable"
        result["error"] = str(exc.reason)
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


@app.command("gateway-openapi")
def gateway_openapi(
    output: Path = typer.Option(  # noqa: B008
        Path("openapi/hachi-openapi.json"),
        "--output",
        help="Write OpenAPI schema JSON to this path.",
    ),
):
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


@app.command()
def setup(
    tier: str = typer.Option(
        "lightning", "--tier", help="Setup tier: lightning, recommended, enhanced, power."
    ),
    permission_tier: str = typer.Option(
        "guided", "--permission-tier", help="Permission tier: sandbox, guided, unrestricted."
    ),
):
    """Run or resume setup without launching a session."""
    ensure_workspace()

    service = OnboardingService()
    detected = service.detect_environment()

    provider: dict[str, str] = {
        "kind": "anthropic",
        "api_key_env": "ANTHROPIC_API_KEY",
        "model": "claude-haiku-4-5",
    }

    if detected.get("ollama_cli"):
        provider = {
            "kind": "ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "llama3.1:8b",
        }
    elif detected.get("openai_env"):
        provider = {
            "kind": "openai-compatible",
            "api_key_env": "OPENAI_API_KEY",
            "model": "gpt-4o-mini",
        }

    plan = service.build_tier_plan(
        tier,
        {
            "provider": provider,
            "permission_tier": permission_tier,
        },
    )
    service.apply_setup(plan)

    # Validate the API key immediately after saving. Surface missing keys now,
    # not cryptically at boot time.
    key_ok, key_msg = service.validate_provider(
        kind=provider["kind"], api_key_env=provider.get("api_key_env")
    )
    key_status = "[green]✓ API key found.[/green]" if key_ok else f"[yellow]⚠ {key_msg}[/yellow]"

    console.print(
        Panel(
            "[bold green]Setup saved.[/bold green]\n\n"
            f"Tier: [cyan]{tier}[/cyan]\n"
            f"Provider: [cyan]{provider['kind']}[/cyan]\n"
            f"Permission tier: [cyan]{permission_tier}[/cyan]\n"
            f"{key_status}\n\n"
            "You can rerun setup anytime with [bold]hachi setup[/bold].",
            title="Onboarding",
        )
    )

    # Post-setup suggestion chips: starter prompts for the first session.
    try:
        from hachi.core.config import chips_for_context, render_chips_text

        chips = chips_for_context(max_chips=4, prioritise_composer=True)
        header = "Start here. Paste any prompt into the agent:"
        chips_text = render_chips_text(chips, header=header)
        console.print(f"\n[dim]{chips_text}[/dim]")
        console.print("\n[dim]Run [bold]hachi run[/bold] to open the agent.[/dim]")
    except Exception:
        pass  # Chips are cosmetic; never block setup completion.


register_config_commands(app)


@app.command("google-auth")
def google_auth(
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
    revoke: bool = typer.Option(
        False, "--revoke", help="Clear stored Google credentials and exit."
    ),
) -> None:
    """Authenticate with Google Workspace (Gmail, Calendar, Drive, …).

    Opens a browser window to complete the OAuth consent flow.  Credentials
    are cached in the secure store so subsequent runs do not re-prompt.

    Requires GOOGLE_CLIENT_ID (and optionally GOOGLE_CLIENT_SECRET) to be set
    in your environment.  Run ``hachi doctor`` to check the current status.
    """
    import os

    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    if not client_id:
        msg = (
            "GOOGLE_CLIENT_ID is not set.  "
            "Create OAuth 2.0 credentials at https://console.cloud.google.com/apis/credentials "
            "and export GOOGLE_CLIENT_ID=<your-id> before running this command."
        )
        if as_json:
            print(json.dumps({"ok": False, "error": "GOOGLE_CLIENT_ID not set", "detail": msg}))
            raise typer.Exit(1)
        console.print(f"[red]Error:[/red] {msg}")
        raise typer.Exit(1)

    from hachi.integrations.oauth import OAuthManager

    oauth = OAuthManager(secret_store=create_default_secret_store())

    if revoke:
        oauth.save_token("google", {})
        if as_json:
            print(json.dumps({"ok": True, "revoked": True}))
            return
        console.print("[green]Google credentials cleared.[/green]")
        return

    # Collect all scopes from the hub so we request them in one consent screen.
    from hachi.integrations.google import GoogleIntegrationHub

    hub = GoogleIntegrationHub()
    all_scopes: list[str] = []
    for svc in hub._services:
        for scope in svc.required_scopes:
            if scope not in all_scopes:
                all_scopes.append(scope)

    try:
        token = oauth.get_google_credentials(all_scopes)
        ok = bool(token)
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
            raise typer.Exit(1) from exc
        console.print(f"[red]Authentication failed:[/red] {exc}")
        raise typer.Exit(1) from exc

    if as_json:
        print(json.dumps({"ok": ok, "scopes_requested": len(all_scopes)}))
        if not ok:
            raise typer.Exit(1)
        return

    if ok:
        console.print("[green]✓[/green] Google Workspace authenticated successfully.")
        console.print(
            f"  [dim]{len(all_scopes)} scope(s) granted. "
            "Gmail, Calendar, Drive and more are now available.[/dim]"
        )
    else:
        console.print("[red]Authentication did not return a token.[/red]")
        raise typer.Exit(1)


@app.command()
def models(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
):
    """List models the active provider exposes; also shows all configured providers."""
    from hachi.core.llm import create_llm_client, resolve_available_models

    cfg = load_effective_config()
    provider = cfg.provider
    current = provider.model
    allowed = list(getattr(provider, "allowed_models", []) or [])

    provider_config = {
        "kind": provider.kind,
        "model": provider.model,
        "api_key_ref": getattr(provider, "api_key_ref", None),
        "api_key_env": getattr(provider, "api_key_env", None),
        "base_url": getattr(provider, "base_url", None),
    }
    # A missing provider credential makes create_llm_client raise
    # (AnthropicClient.__init__ -> "ANTHROPIC_API_KEY must be provided…").
    # "No API key yet" is the expected first-run state, not an error, so degrade
    # to the configured model list rather than letting the traceback escape with
    # exit 1. Without this the "live discovery unavailable (offline or no API
    # key)" hint below would be unreachable, because construction fails first.
    # Mirrors the TUI/memory list path, which already wraps construction.
    discovered: list[str] = []
    client = None
    discovery_error: str | None = None
    try:
        client = create_llm_client(provider_config, secret_store=create_default_secret_store())
        try:
            discovered = client.list_models()
        finally:
            # Nested INSIDE the outer try so a failing close() is swallowed by the
            # same handler. In a sibling `finally`, a close failure (dead HTTP
            # session on a flaky network) would escape as the traceback this
            # handler exists to prevent. This is the shape the TUI/memory list
            # path already uses.
            close = getattr(client, "close", None)
            if callable(close):
                close()
    except Exception as exc:  # noqa: BLE001 - degrade, never crash on discovery
        # Offline, missing API key, *or a broken provider config*. The reason is
        # kept and surfaced below: a typo'd `kind`, a bad `base_url` or a bad
        # `api_key_ref` must not masquerade as "no API key yet". That is the one
        # case the user need not act on, and the bug this could otherwise hide.
        discovery_error = str(exc) or exc.__class__.__name__

    options = resolve_available_models(discovered, allowed, current)
    source = "allowlist" if allowed else ("provider" if discovered else "configured")
    result: dict[str, object] = {
        "provider": provider.kind,
        "current": current,
        "source": source,
        "restricted": bool(allowed),
        "models": options,
        # Additive: lets CI distinguish "no key yet" (expected) from a broken
        # provider config (actionable). Both share source == "configured".
        "discovery_error": discovery_error,
    }
    named_providers: dict = getattr(cfg, "providers", {}) or {}
    if named_providers:
        result["other_providers"] = {
            n: {"kind": ps.kind, "default_model": ps.model} for n, ps in named_providers.items()
        }

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(result, indent=2))
        return

    console.print(
        f"[bold]Models[/bold] for [cyan]{provider.kind}[/cyan]"
        f"  [dim](active · source: {source})[/dim]"
    )
    if not options:
        console.print("  [dim]no models available[/dim]")
    else:
        for name in options:
            mark = "  [green](current)[/green]" if name == current else ""
            console.print(f"  • {name}{mark}")
    if allowed:
        console.print("  [dim]switching is restricted to the configured allowlist.[/dim]")
    elif not discovered:
        # Exception messages routinely end in a period; strip it so the
        # "; showing the configured model." clause reads cleanly.
        detail = (discovery_error or "offline or no API key").rstrip(".")
        console.print(
            f"  [dim]live discovery unavailable: {detail}; showing the configured model.[/dim]"
        )

    if named_providers:
        console.print()
        console.print("[bold]Other configured providers[/bold]")
        for pname, ps in named_providers.items():
            console.print(f"  • [cyan]{pname}[/cyan]  [{ps.kind}]  default: {ps.model}")
        console.print(
            "  [dim]Switch with:[/dim]  /model <provider>  [dim]or[/dim]  /model <provider> <model>"
        )


@app.command()
def secrets(
    list_only: bool = typer.Option(False, "--list", help="List stored secret metadata."),
    delete: str | None = typer.Option(None, "--delete", help="Delete a secret by logical name."),
    check: bool = typer.Option(False, "--check", help="Run secret backend health check."),
    set_key: str | None = typer.Option(
        None, "--set", metavar="KEY", help="Store a secret (prompts for the value)."
    ),
):
    """Inspect or manage secure secrets."""
    store = create_default_secret_store()

    if check:
        console.print(
            Panel(json.dumps(store.healthcheck(), indent=2), title="Secret backend health")
        )
        return

    if delete:
        store.delete(delete)
        console.print(f"Deleted secret metadata and value for: [cyan]{delete}[/cyan]")
        return

    if set_key:
        import sys

        if not sys.stdin.isatty():
            console.print("[red]--set requires an interactive terminal (stdin is not a TTY).[/red]")
            raise typer.Exit(1)
        value = typer.prompt(f"Value for '{set_key}'", hide_input=True, confirmation_prompt=True)
        if not value:
            console.print("[red]No value provided. The secret was not saved.[/red]")
            raise typer.Exit(1)
        store.set(set_key, value, metadata={"name": set_key, "labels": {"source": "cli"}})
        console.print(f"[green]Saved[/green] secret: [cyan]{set_key}[/cyan]")
        return

    if list_only:
        rows = store.list_metadata()
        console.print(Panel(json.dumps(rows, indent=2), title="Secret Metadata"))
        return

    console.print("Use --list, --delete <name>, --set <key>, or --check")


@app.command()
def doctor(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
    fix: bool = typer.Option(
        False, "--fix", help="Launch guided setup automatically if configuration issues are found."
    ),
    live: bool = typer.Option(
        False, "--live", help="Also run a live network probe against the configured provider."
    ),
):
    """Run environment diagnostics for onboarding and runtime health."""
    import sys

    paths = get_hachi_paths()
    cfg = load_effective_config()
    service = OnboardingService(paths=paths)
    store = create_default_secret_store(paths=paths)

    # The most common "why isn't it working" cause: the configured provider's API
    # key isn't actually resolvable. Surface it explicitly.
    provider_ok, provider_msg = service.validate_provider(
        kind=cfg.provider.kind,
        api_key_env=getattr(cfg.provider, "api_key_env", None),
    )

    skill_count = 0
    skills_health = "unknown"
    mcp_servers_declared = 0
    engine = None
    try:
        from hachi.og_engine.engine import SkillEngine, lint_og_file

        engine = SkillEngine()
        engine.load_directory(paths.skills_dir)
        skill_count = engine.node_count
        mcp_servers_declared = len(engine.get_nodes_by_role("mcp"))

        if paths.skills_dir.exists():
            og_files = sorted(paths.skills_dir.glob("**/*.og"))
            reports = [lint_og_file(f) for f in og_files]
            errors = sum(r["summary"]["errors"] for r in reports)
            warnings = sum(r["summary"]["warnings"] for r in reports)
            skipped = len(engine._skipped_files)
            skipped_note = f", {skipped} unparseable" if skipped else ""
            skills_health = (
                f"{len(og_files)} file(s){skipped_note}, {errors} error(s), {warnings} warning(s) "
                "(run `hachi skill lint` for detail)"
            )
        else:
            skills_health = "no skills directory yet"
    except Exception:
        skill_count = -1  # could not load skills directory
        skills_health = "error scanning skills"
        mcp_servers_declared = -1

    # Runtime safety + limits posture: the levers that silently stop or constrain
    # an autonomous run. Surfaced so "why did it halt / get rate-limited / refuse
    # to send" is diagnosable at a glance.
    safety_and_limits = {
        "session_cost_cap_usd": os.environ.get("HACHI_MAX_SESSION_COST_USD", "unset"),
        "session_token_cap": os.environ.get("HACHI_MAX_SESSION_TOKENS", "unset"),
        "channel_rate_limit": os.environ.get("HACHI_CHANNEL_RATE_LIMIT", "default"),
        "openai_rate_limit": os.environ.get("HACHI_OPENAI_RATE_LIMIT", "default"),
        "channel_allowlist": os.environ.get("HACHI_CHANNEL_ALLOWLIST", "unset"),
        "outbound_secret_guard": (
            "disabled"
            if os.environ.get("HACHI_ALLOW_OUTBOUND_SECRETS", "").strip().lower()
            in {"1", "true", "yes"}
            else "enabled"
        ),
        "rest_allow_private": os.environ.get("HACHI_REST_ALLOW_PRIVATE", "false"),
        "tracing": os.environ.get("HACHI_TRACING", "off"),
    }

    checks = {
        "python_version": sys.version.split()[0],
        "config_dir_exists": paths.config_dir.exists(),
        "data_dir_exists": paths.data_dir.exists(),
        "state_dir_exists": paths.state_dir.exists(),
        "settings_toml_exists": paths.global_config_toml.exists(),
        "provider_kind": cfg.provider.kind,
        "provider_model": cfg.provider.model,
        "provider_api_key": "ok" if provider_ok else provider_msg,
        "permissions_tier": cfg.permissions.tier,
        "skills_loaded": skill_count,
        "skills_health": skills_health,
        "skills_parse_failures": (
            [s["file"] for s in engine._skipped_files] if engine is not None else []
        ),
        "mcp_servers_declared": mcp_servers_declared,
        "session_cost_cap_usd": safety_and_limits["session_cost_cap_usd"],
        "safety_and_limits": safety_and_limits,
        "onboarding_needs_setup": service.needs_setup(),
        "secret_backend": store.healthcheck(),
        "memory_backend": describe_backend(cfg.memory),
        "environment_detection": service.detect_environment(),
    }
    live_probe_msg: str | None = None
    live_probe_ok: bool | None = None
    if live:
        from hachi.core.config import probe_provider_connection

        probe = probe_provider_connection(
            kind=cfg.provider.kind,
            api_key_env=getattr(cfg.provider, "api_key_env", None),
            base_url=getattr(cfg.provider, "base_url", None),
        )
        live_probe_ok = probe.ok
        live_probe_msg = probe.message
        checks["provider_live_probe"] = {
            "ok": probe.ok,
            "message": probe.message,
            "status_code": probe.status_code,
            "latency_ms": probe.latency_ms,
        }

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(checks, indent=2))
        return

    # Concise status checklist above the structured detail so humans spot failures
    # immediately while existing diagnostic keys remain visible.
    needs_attention = (
        (not provider_ok) or bool(checks["onboarding_needs_setup"]) or (live_probe_ok is False)
    )
    summary_lines = [
        f"{'[green]✓[/green]' if provider_ok else '[red]✗[/red]'} Provider: "
        f"[bold]{cfg.provider.kind}[/bold] ({cfg.provider.model}): "
        f"{'key ready' if provider_ok else provider_msg}",
        f"{'[green]✓[/green]' if paths.global_config_toml.exists() else '[yellow]![/yellow]'} "
        f"Config: {paths.global_config_toml}",
        f"{'[green]✓[/green]' if not checks['onboarding_needs_setup'] else '[yellow]![/yellow]'} "
        f"Permissions tier: [bold]{cfg.permissions.tier}[/bold]",
        f"[cyan]•[/cyan] Skills: {skills_health}",
    ]
    if live_probe_msg is not None:
        mark = "[green]✓[/green]" if live_probe_ok else "[red]✗[/red]"
        summary_lines.append(f"{mark} Live probe: {live_probe_msg}")
    if needs_attention:
        summary_lines.append(
            "\n[yellow]Action needed:[/yellow] run [bold]hachi quickstart[/bold] "
            "(or [bold]hachi doctor --fix[/bold]) to fix setup."
        )

    console.print(
        Panel(
            "\n".join(summary_lines),
            title="Hachi doctor summary",
            border_style="yellow" if needs_attention else "green",
        )
    )
    console.print(Panel(json.dumps(checks, indent=2), title="Hachi Doctor", border_style="green"))

    if fix and needs_attention:
        _run_quickstart_wizard()


@app.command("security-audit")
def security_audit(
    fail_on_high: bool = typer.Option(
        False, "--fail-on-high", help="Exit non-zero when any high severity finding exists."
    ),
    fail_on_medium: bool = typer.Option(
        False, "--fail-on-medium", help="Exit non-zero when high or medium severity findings exist."
    ),
    max_findings: int | None = typer.Option(
        None, "--max-findings", help="Exit non-zero if finding count exceeds this threshold."
    ),
    ignore_checks: str = typer.Option(
        "",
        "--ignore-checks",
        help=(
            "Comma-separated check ids to exclude from both the report and the exit-code "
            "gate. Use for checks that describe the *deployment/runner* rather than the "
            "source tree (e.g. sandbox.process_backend on a CI runner), so a pull-request "
            "gate can still be strict about everything a contributor can affect."
        ),
    ),
    scan_tree: bool = typer.Option(
        False,
        "--scan-tree",
        help=(
            "Also scan the tracked files of the source tree at --tree-root for "
            "credentials committed to the tree (check id tree.committed_secret). "
            "Off by default: a deployment audit describes the "
            "running installation, not a checkout. CI passes this flag."
        ),
    ),
    tree_root: Path | None = typer.Option(  # noqa: B008
        None,
        "--tree-root",
        help="Root of the source tree to scan with --scan-tree (default: current directory).",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
):
    """Run a security posture audit for a local Hachi deployment.

    Options for CI:
        - --json: Output machine-readable JSON to stdout for CI/automation integration.
        - --fail-on-high: Exit code 2 if any high-severity findings exist.
        - --fail-on-medium: Exit code 2 if any high or medium-severity findings exist.
        - --max-findings: Exit code 2 if total findings exceed threshold.
        - --ignore-checks: Exclude named check ids from the report and the gate.
        - --scan-tree: Also scan the tracked files at --tree-root for committed
          credentials (the checks above inspect the environment and resolved
          config only; they never open a file).

    By default, findings are printed in a readable format.
    """
    cfg = load_effective_config()
    permissions_file = get_permissions_file()
    gate = PermissionGate(permissions_file)

    findings = []

    def add_finding(severity: str, check_id: str, message: str, remediation: str):
        findings.append(
            {
                "severity": severity,
                "check_id": check_id,
                "message": message,
                "remediation": remediation,
            }
        )

    if not os.environ.get("GOOGLE_CLIENT_ID"):
        add_finding(
            "high",
            "oauth.google_client_id_missing",
            "GOOGLE_CLIENT_ID is not configured; Google OAuth will fail and should fail closed.",
            "Set GOOGLE_CLIENT_ID explicitly in your runtime environment.",
        )

    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    if secret.startswith("GOCSPX-"):
        add_finding(
            "high",
            "oauth.google_client_secret_embedded",
            "GOOGLE_CLIENT_SECRET appears to be a concrete client secret and may be "
            "exposed in process environment.",
            "Store OAuth secret in a secure secret backend and avoid plaintext shell profile "
            "exports.",
        )

    if cfg.permissions.tier == "unrestricted":
        add_finding(
            "high",
            "permissions.unrestricted_tier",
            "Permission tier is set to unrestricted.",
            "Use guided tier for routine operation and explicitly approve exceptional commands.",
        )

    if gate._term.allow_all:
        add_finding(
            "high",
            "terminal.allow_all",
            "Terminal policy allows all commands.",
            "Constrain terminal allowed_commands to a minimal allowlist.",
        )

    rest_allowlist = os.environ.get("HACHI_REST_ALLOWLIST", "").strip()
    if not rest_allowlist:
        add_finding(
            "high",
            "rest.allowlist_missing",
            "HACHI_REST_ALLOWLIST is empty; secret-bearing REST calls are blocked "
            "and outbound posture is broad.",
            "Define explicit allowed hosts, e.g. "
            "HACHI_REST_ALLOWLIST=api.example.com,*.example.org",
        )

    if os.environ.get("HACHI_REST_ALLOW_PRIVATE", "false").lower() == "true":
        add_finding(
            "high",
            "rest.private_egress_enabled",
            "Private-network REST egress is enabled.",
            "Unset HACHI_REST_ALLOW_PRIVATE or set it to false.",
        )

    from hachi.core.security import container_backend_available, sandbox_audit_finding

    _sb_backend = os.environ.get("HACHI_SANDBOX_BACKEND", "process")
    _sb_finding = sandbox_audit_finding(_sb_backend, container_backend_available())
    if _sb_finding is not None:
        add_finding(*_sb_finding)

    for cap_name, state in cfg.capabilities.items():
        if state.enabled and not state.secret_ref:
            add_finding(
                "medium",
                f"capability.{cap_name}.secret_ref_missing",
                f"Capability '{cap_name}' is enabled without a secret_ref.",
                "Bind the capability to a secret reference managed by the secret backend.",
            )

    # Tracked-tree secret scan. Every check above inspects the process
    # environment or the resolved config, and none of them opens a file, so
    # without this scan a credential committed to the tree passes the gate.
    # Opt-in via --scan-tree because a deployment audit describes the running
    # installation, not a checkout; CI passes the flag from the repo root.
    # Findings are grouped one per file so the report stays readable, and the
    # matched text is never echoed. Kind + line locates the credential
    # without republishing it into CI logs.
    #
    # The scan fails closed: an invalid --tree-root or an untrustworthy scan
    # (broken git enumeration, malformed allowlist) aborts the audit with a
    # non-zero exit, and files the scan could not check surface as a
    # tree.scan_incomplete high finding. An incomplete scan is never
    # reported as a clean one.
    tree_scan_stats: dict[str, object] | None = None
    if scan_tree:
        from hachi.core import security as secret_scanner

        _tree_root = (tree_root or Path.cwd()).resolve()
        if not _tree_root.is_dir():
            typer.echo(
                f"security-audit: --tree-root {_tree_root} does not exist or is not a directory.",
                err=True,
            )
            raise typer.Exit(code=2)
        try:
            _allowlist = secret_scanner.load_allowlist(
                _tree_root / secret_scanner.ALLOWLIST_FILENAME
            )
            _scan = secret_scanner.scan_tree(_tree_root, _allowlist)
        except secret_scanner.TreeScanError as exc:
            typer.echo(f"security-audit: tracked-tree scan failed: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        tree_scan_stats = {
            "files_discovered": _scan.files_discovered,
            "files_scanned": _scan.files_scanned,
            "files_binary_skipped": _scan.files_binary_skipped,
            "errors": len(_scan.errors),
            "enumeration": _scan.enumeration,
        }
        _tree_hits: dict[str, list[tuple[str, int]]] = {}
        for _hit in _scan.findings:
            _tree_hits.setdefault(_hit.path, []).append((_hit.kind, _hit.line))
        for _path in sorted(_tree_hits):
            _hits = _tree_hits[_path]
            _kinds = ", ".join(sorted({kind for kind, _line in _hits}))
            _lines = ", ".join(str(line) for _kind, line in _hits)
            add_finding(
                "high",
                "tree.committed_secret",
                f"Tracked file {_path} contains {len(_hits)} credential-shaped "
                f"string(s) ({_kinds}) at line(s) {_lines}.",
                "Remove the credential from the tree and rotate it. A committed "
                "secret stays in git history. If this is a deliberate test fixture, "
                "add a justified path:kind:fingerprint entry to "
                f"{secret_scanner.ALLOWLIST_FILENAME} (fingerprint: "
                "hachi.core.security.secret_fingerprint of the fixture value).",
            )
        if _scan.errors:
            _error_summary = "; ".join(
                f"{_error.path} ({_error.reason})" for _error in _scan.errors[:10]
            )
            add_finding(
                "high",
                "tree.scan_incomplete",
                f"Tracked-tree scan incomplete: {len(_scan.errors)} tracked "
                f"file(s) could not be scanned: {_error_summary}.",
                "Make every tracked file readable and within the scan size "
                "limit, then re-run. A partial scan cannot pass this gate.",
            )

    # --ignore-checks: drop named check ids before counting, so they are excluded
    # from BOTH the report and the exit-code gate. This exists because some checks
    # describe the *deployment* (e.g. sandbox.process_backend reports that the
    # active sandbox backend is process-isolation, which is the documented default
    # and not something a pull request can change). Without an escape hatch, a
    # PR-level --fail-on-medium gate is red for every contributor regardless of
    # their diff, which teaches contributors to ignore the gate.
    #
    # Filter in place (`[:]`) rather than rebinding `findings`. (Both work, since
    # `add_finding` closes over the *cell*, not the object, but in-place keeps
    # the list identity stable for anything else holding a reference.)
    #
    # A requested id that matches nothing is reported separately. Without that, a
    # typo (`sandbox.process back-end`) or a renamed check looks exactly like a
    # successful exclusion: the finding survives, the gate goes red, and the CI
    # log says the check was ignored.
    ignored_checks = sorted({c.strip() for c in ignore_checks.split(",") if c.strip()})
    ignored_checks_unmatched: list[str] = []
    if ignored_checks:
        _present = {f["check_id"] for f in findings}
        ignored_checks_unmatched = [c for c in ignored_checks if c not in _present]
        _ignored = set(ignored_checks)
        findings[:] = [f for f in findings if f["check_id"] not in _ignored]

    high_count = sum(1 for f in findings if f["severity"] == "high")
    medium_count = sum(1 for f in findings if f["severity"] == "medium")
    low_count = sum(1 for f in findings if f["severity"] == "low")
    total_count = len(findings)

    # Build result payload. `status` is set below, from the final exit code.
    result = {
        "high": high_count,
        "medium": medium_count,
        "low": low_count,
        "total": total_count,
        "findings": findings,
        # Echo the ignore set so a CI consumer can tell "no finding" apart from
        # "that finding was deliberately excluded", and can see when a requested
        # id matched nothing (a typo or a renamed check).
        "ignored_checks": ignored_checks,
        "ignored_checks_unmatched": ignored_checks_unmatched,
        # Present only when --scan-tree ran: how the tree scan enumerated
        # and covered the tree, so "clean" is distinguishable from "the scan
        # never really ran".
        **({"tree_scan": tree_scan_stats} if tree_scan_stats is not None else {}),
    }

    # Determine exit code based on fail thresholds
    exit_code = 0
    fail_reasons = []

    if fail_on_high and high_count > 0:
        exit_code = 2
        fail_reasons.append(f"{high_count} high-severity finding(s)")

    if fail_on_medium and (high_count > 0 or medium_count > 0):
        exit_code = 2
        if not fail_reasons:
            fail_reasons.append(f"{medium_count} medium-severity finding(s)")

    if max_findings is not None and total_count > max_findings:
        exit_code = 2
        fail_reasons.append(f"finding count ({total_count}) exceeds max ({max_findings})")

    result["exit_code"] = exit_code
    # Derive `status` from the exit code, not from high_count alone: with
    # --fail-on-medium, a medium-only run exits 2 while `status` said "pass",
    # and medium-only is the steady state for CI now that posture checks are
    # pinned. The two fields must not disagree.
    result["status"] = "pass" if exit_code == 0 else "fail"
    result["fail_reasons"] = fail_reasons if fail_reasons else []

    # Output format selection
    if json_output:
        # Plain print (not console.print) so Rich never soft-wraps the JSON
        # payload to the terminal width. That would inject newlines mid-token
        # and break `json.loads` for CI consumers.
        print(json.dumps(result, indent=2))
    else:
        # Human-friendly format with rich rendering
        border = "red" if high_count > 0 else "yellow" if medium_count > 0 else "green"
        console.print(
            Panel(
                json.dumps(
                    {
                        "status": result["status"],
                        "high": high_count,
                        "medium": medium_count,
                        "low": low_count,
                        "total": total_count,
                        "findings": findings,
                        **({"tree_scan": tree_scan_stats} if tree_scan_stats is not None else {}),
                    },
                    indent=2,
                ),
                title="Hachi Security Audit",
                border_style=border,
            )
        )

    if exit_code != 0 and not json_output:
        console.print(f"\n[bold red]Audit failed:[/] {', '.join(fail_reasons)}")
        console.print(
            "[dim]Use --json flag to export machine-readable output for CI integration.[/dim]"
        )

    if exit_code != 0:
        raise typer.Exit(exit_code)


@app.command("memoir")
def memoir(
    year: int = typer.Option(
        None, "--year", "-y", help="Year to summarize (default: current year)."
    ),
    output: Path = typer.Option(  # noqa: B008
        None, "--output", "-o", help="Write output to file."
    ),
    json_out: bool = typer.Option(False, "--json", help="Output as JSON."),
) -> None:
    """Generate a yearly memoir from your agent's memory journal."""
    import datetime

    from hachi.og_engine.parser import parse_og_file

    _year = year or datetime.date.today().year
    year_str = str(_year)

    paths = get_hachi_paths()
    memory_dir = paths.memory_dir

    facts: list[str] = []
    decisions: list[str] = []
    events: list[str] = []

    _role_buckets: dict[str, list[str]] = {
        "fact": facts,
        "decision": decisions,
        "episode": events,
        "event": events,
    }

    try:
        og_files = sorted(set(memory_dir.glob("*.og")) | set(memory_dir.glob("journal*.og")))
    except FileNotFoundError:
        og_files = []

    if not og_files:
        console.print("[dim]No memory files found.[/dim]")
        return

    for og_file in og_files:
        try:
            parsed = parse_og_file(str(og_file))
        except Exception:
            continue

        for node in parsed.nodes:
            # Check if the year appears anywhere in the node's text content
            node_text = " ".join(
                [
                    node.dense,
                    node.full,
                    node.summary,
                    " ".join(node.steps),
                    " ".join(node.assertions),
                    node.note,
                ]
            )
            if year_str not in node_text:
                continue

            role = (node.role or "").lower()
            bucket = _role_buckets.get(role)
            if bucket is not None:
                entry = node.dense.strip() or node.full.strip()[:120] or node.name
                bucket.append(entry)
            else:
                # Unknown role: add to events as a catch-all
                entry = node.dense.strip() or node.full.strip()[:120] or node.name
                events.append(entry)

    result: dict = {
        "year": _year,
        "facts": facts,
        "decisions": decisions,
        "events": events,
    }

    if json_out:
        output_text = json.dumps(result, indent=2)
        if output:
            output.write_text(output_text, encoding="utf-8")
            console.print(f"[green]Memoir written to[/green] {output}")
        else:
            print(output_text)
        return

    lines = [f"# Memoir {_year}\n"]
    if decisions:
        lines.append("## Decisions")
        for d in decisions:
            lines.append(f"- {d}")
        lines.append("")
    if facts:
        lines.append("## Facts")
        for f in facts:
            lines.append(f"- {f}")
        lines.append("")
    if events:
        lines.append("## Events")
        for e in events:
            lines.append(f"- {e}")
        lines.append("")

    if not (decisions or facts or events):
        lines.append(f"No memory entries found for {_year}.")

    human_text = "\n".join(lines)
    if output:
        output.write_text(human_text, encoding="utf-8")
        console.print(f"[green]Memoir written to[/green] {output}")
    else:
        console.print(Markdown(human_text))


# ---------------------------------------------------------------------------
# Credential management commands
# ---------------------------------------------------------------------------

KNOWN_CREDENTIAL_KEYS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Anthropic LLM provider",
    "OPENAI_API_KEY": "OpenAI-compatible provider",
    "GOOGLE_CLIENT_ID": "Google OAuth client ID (legacy)",
    "GOOGLE_CLIENT_SECRET": "Google OAuth client secret (legacy)",
    "HACHI_OAUTH_GOOGLE_CLIENT_ID": "Google connector client ID",
    "HACHI_OAUTH_GOOGLE_CLIENT_SECRET": "Google connector client secret",
    "HACHI_OAUTH_SLACK_CLIENT_ID": "Slack connector client ID",
    "HACHI_OAUTH_SLACK_CLIENT_SECRET": "Slack connector client secret",
    "HACHI_OAUTH_DISCORD_CLIENT_ID": "Discord connector client ID",
    "HACHI_OAUTH_DISCORD_CLIENT_SECRET": "Discord connector client secret",
    "HACHI_OAUTH_NOTION_CLIENT_ID": "Notion connector client ID",
    "HACHI_OAUTH_NOTION_CLIENT_SECRET": "Notion connector client secret",
    "HACHI_OAUTH_GITHUB_CLIENT_ID": "GitHub connector client ID",
    "HACHI_OAUTH_GITHUB_CLIENT_SECRET": "GitHub connector client secret",
    "telegram_bot_token": "Telegram bot token",
    "tavily_api_key": "Tavily web search API key",
    "META_WHATSAPP_TOKEN": "WhatsApp Meta access token",
    "META_WHATSAPP_PHONE_ID": "WhatsApp phone number ID",
    "TWILIO_ACCOUNT_SID": "Twilio account SID (WhatsApp optional)",
    "TWILIO_AUTH_TOKEN": "Twilio auth token (WhatsApp optional)",
    "HACHI_STT_API_KEY": "Speech-to-text API key",
    "HACHI_TTS_API_KEY": "Text-to-speech API key",
    "HACHI_SECRET_PASSPHRASE": "Passphrase for encrypted file secret store",
}


def _mask_secret(value: str) -> str:
    """Return a masked representation of a secret value.

    Shows first 4 and last 4 characters with ellipsis in between.
    For short values (< 8 chars), masks everything.
    """
    if len(value) >= 8:
        return f"{value[:4]}…{value[-4:]}"
    return "****"


def _get_vault() -> CredentialVault:
    """Instantiate a CredentialVault using the default backing store."""
    return CredentialVault()


# -- hachi set KEY=value [KEY2=value2 ...] ------------------------------------


@app.command(name="set")
def cred_set(
    pairs: list[str] = typer.Argument(  # noqa: B008
        ...,
        metavar="KEY=value",
        help="One or more KEY=value pairs to store in the credential vault.",
    ),
) -> None:
    """Store one or more named credentials in the secure vault.

    Each argument must be in KEY=value form.  The key is validated against
    KNOWN_CREDENTIAL_KEYS; unknown keys are accepted with a warning.

    Example::

        hachi set ANTHROPIC_API_KEY=sk-abc123 tavily_api_key=tv-xyz
    """
    from rich.table import Table

    vault = _get_vault()
    table = Table(show_header=False, box=None, padding=(0, 1))

    for pair in pairs:
        if "=" not in pair:
            console.print(
                f"[red]Error:[/red] {pair!r} is not a KEY=value pair. "
                "Each argument must contain '='."
            )
            raise typer.Exit(1)

        key, value = pair.split("=", 1)
        key = key.strip()
        value = value.strip()

        if not key:
            console.print("[red]Error:[/red] Empty key in argument. Provide KEY=value.")
            raise typer.Exit(1)

        if key not in KNOWN_CREDENTIAL_KEYS:
            console.print(f"[yellow]Warning:[/yellow] unknown key {key!r}. Storing it anyway.")

        vault.set_token(key, value)
        table.add_row("[green]Saved:[/green]", f"[cyan]{key}[/cyan]")

    console.print(table)


# -- hachi get KEY ------------------------------------------------------------


@app.command(name="get")
def cred_get(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to retrieve."),
) -> None:
    """Retrieve a credential from the vault and print it masked.

    The full value is NEVER printed.  Use this to confirm a key is set
    without exposing it in terminal history.
    """
    vault = _get_vault()
    value: str | None = None
    try:
        value = vault.get_token(key)
    except Exception:
        value = None

    if value is None:
        console.print(f"[yellow]{key}[/yellow]: [dim]\\[not set][/dim]")
    else:
        console.print(f"[cyan]{key}[/cyan]: {_mask_secret(value)}")


# -- hachi list-keys ----------------------------------------------------------


@app.command(name="list-keys")
def cred_list_keys() -> None:
    """List all known credential keys with their current status.

    Checks the vault first, then falls back to environment variables.
    Extra vault keys not in the built-in schema are appended at the bottom.
    """
    from rich.table import Table

    vault = _get_vault()

    # Collect vault metadata to detect extra keys
    try:
        vault_meta = vault.list_token_metadata()
        vault_keys_present: set[str] = {m["name"] for m in vault_meta}
    except Exception:
        vault_keys_present = set()

    table = Table(title="Credential Keys", show_header=True, header_style="bold")
    table.add_column("Key", style="cyan", no_wrap=True)
    table.add_column("Description")
    table.add_column("Status")

    shown: set[str] = set()

    for key, description in KNOWN_CREDENTIAL_KEYS.items():
        shown.add(key)
        # Check vault first
        vault_has: bool = key in vault_keys_present
        env_has: bool = key in os.environ

        if vault_has:
            status = "[green]SET (vault)[/green]"
        elif env_has:
            status = "[yellow]SET (env)[/yellow]"
        else:
            status = "[dim]not set[/dim]"

        table.add_row(key, description, status)

    # Append any extra vault keys not already in KNOWN_CREDENTIAL_KEYS
    extra_keys = vault_keys_present - shown
    for key in sorted(extra_keys):
        table.add_row(key, "[dim](custom)[/dim]", "[green]SET (vault)[/green]")

    console.print(table)


# -- hachi unset KEY ----------------------------------------------------------


@app.command(name="unset")
def cred_unset(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to remove."),
) -> None:
    """Remove a credential from the vault.

    If an environment variable of the same name is still set in the current
    shell session, a warning is printed because the env var will continue to
    shadow any future vault writes until the shell is restarted.
    """
    vault = _get_vault()
    try:
        vault.delete_token(key)
        console.print(f"[green]Removed:[/green] [cyan]{key}[/cyan]")
    except Exception as exc:
        console.print(f"[yellow]Warning:[/yellow] could not remove {key!r} from vault: {exc}")

    if key in os.environ:
        console.print(
            f"[yellow]Note:[/yellow] environment variable [cyan]{key}[/cyan] is still set "
            "in the current shell session and will continue to shadow the vault entry "
            "until you restart your shell or unset it manually."
        )


# -- keys sub-app aliases (hachi keys set/get/list/unset) ---------------------


@keys_app.command(name="set")
def keys_set(
    pairs: list[str] = typer.Argument(  # noqa: B008
        ...,
        metavar="KEY=value",
        help="One or more KEY=value pairs to store in the credential vault.",
    ),
) -> None:
    """Store one or more named credentials (alias of ``hachi set``)."""
    cred_set(pairs)


@keys_app.command(name="get")
def keys_get(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to retrieve."),
) -> None:
    """Retrieve a masked credential value (alias of ``hachi get``)."""
    cred_get(key)


@keys_app.command(name="list")
def keys_list() -> None:
    """List all credential keys and their status (alias of ``hachi list-keys``)."""
    cred_list_keys()


@keys_app.command(name="unset")
def keys_unset(
    key: str = typer.Argument(..., metavar="KEY", help="Credential key to remove."),
) -> None:
    """Remove a credential from the vault (alias of ``hachi unset``)."""
    cred_unset(key)


# ---------------------------------------------------------------------------
# ObjectGraph version history and rollback
# ---------------------------------------------------------------------------


@og_app.command(name="history")
def og_history_cmd(
    name: str = typer.Argument(..., metavar="NAME", help="Skill name (without .og extension)."),
) -> None:
    """Show the version history of an ObjectGraph skill file.

    Reads from the append-only .og-history sidecar in the skills directory.
    """
    from rich.table import Table

    from hachi.core.skills import list_versions

    skills_dir = get_hachi_paths().skills_dir
    versions = list_versions(name, skills_dir=skills_dir)

    if not versions:
        console.print(f"[yellow]No history found for skill:[/yellow] {name!r}")
        raise typer.Exit(0)

    table = Table(title=f"Version history: {name}", show_header=True, header_style="bold")
    table.add_column("Version", style="cyan", justify="right")
    table.add_column("Timestamp")
    table.add_column("Author")
    table.add_column("Summary")

    for entry in versions:
        table.add_row(
            str(entry.get("version", "?")),
            str(entry.get("timestamp", "")),
            str(entry.get("author", "")),
            str(entry.get("summary", "")),
        )

    console.print(table)


@og_app.command(name="rollback")
def og_rollback_cmd(
    name: str = typer.Argument(..., metavar="NAME", help="Skill name (without .og extension)."),
    version: int = typer.Option(
        ..., "--version", "-v", help="Version number to roll back to.", show_default=False
    ),
) -> None:
    """Roll back an ObjectGraph skill to a previous version.

    Retrieves the snapshot from history, writes it back to the skills
    directory (overwriting the current file), and records the rollback as
    a new history entry so the audit trail is preserved.
    """
    from hachi.core.skills import get_version, record_version

    skills_dir = get_hachi_paths().skills_dir

    # Retrieve the historical snapshot
    content = get_version(name, version, skills_dir=skills_dir)
    if content is None:
        console.print(
            f"[red]Error:[/red] version {version} of skill {name!r} not found in history."
        )
        raise typer.Exit(1)

    # Write the snapshot back to the skills dir (match the naming convention used
    # by upsert_skill: top-level .og for hand-authored, learned/<name>.og for
    # agent-authored).  We write to whichever location already has the file;
    # if neither exists yet, we use the top-level skills dir.
    candidate_paths: list[Path] = []
    if skills_dir.exists():
        candidate_paths = [
            skills_dir / f"{name}.og",
            skills_dir / "learned" / f"{name}.og",
        ]

    target: Path | None = None
    for p in candidate_paths:
        if p.exists():
            target = p
            break

    if target is None:
        # Skill file doesn't exist yet; write to the top-level skills dir
        skills_dir.mkdir(parents=True, exist_ok=True)
        target = skills_dir / f"{name}.og"

    # Atomic write via tempfile + replace to avoid corruption
    import tempfile

    tmp_fd, tmp_path_str = tempfile.mkstemp(
        dir=target.parent, prefix=f".{name}_rollback_", suffix=".og.tmp"
    )
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        tmp_path.replace(target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    # Record the rollback as a new human-authored version
    new_version = record_version(
        name,
        content,
        author="human",
        summary=f"rollback to v{version}",
        skills_dir=skills_dir,
    )

    console.print(
        f"[green]Rolled back[/green] [cyan]{name}[/cyan] to v{version} "
        f"→ written to [dim]{target}[/dim] (recorded as v{new_version})."
    )


_INCOMPLETE_BACKUP = ".incomplete"


@app.command("backup")
def backup(
    dest: Path = typer.Option(  # noqa: B008
        None,
        "--dest",
        help=(
            "Parent directory for the backup. Defaults to a 'backups' sub-dir of the Hachi"
            " state dir."
        ),
        show_default=False,
    ),
) -> None:
    """Create a timestamped backup of session history and long-term memory.

    Backs up (1) the sessions SQLite database via an online hot-backup, (2) the
    memory files and the memory records, and (3) the config-dir files
    ``settings.toml`` and ``device-permissions.og`` (non-secret config only).

    Secrets (.env files) are intentionally excluded because they contain credentials
    that should be managed through your secret manager, not copied into backup dirs.

    The backup is written to a timestamped sub-directory:
        <dest>/hachi-backup-<YYYYMMDD-HHMMSS>/
    """
    import shutil
    from datetime import datetime

    paths = get_hachi_paths()

    # Resolve destination directory: default to <state_dir>/backups/
    if dest is None:
        dest = paths.state_dir / "backups"

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = dest / f"hachi-backup-{timestamp}"

    try:
        backup_dir.mkdir(parents=True, exist_ok=False)
        incomplete_marker = backup_dir / _INCOMPLETE_BACKUP
        incomplete_marker.touch()
    except FileExistsError:
        console.print(f"[red]Backup directory already exists: {backup_dir}[/red]")
        raise typer.Exit(1) from None
    except OSError as exc:
        console.print(f"[red]Cannot create backup directory {backup_dir}: {exc}[/red]")
        raise typer.Exit(1) from exc

    manifest: list[str] = []
    errors: list[str] = []

    # 1. Sessions database (online hot backup, safe while the gateway is running).
    sessions_src = paths.sessions_db
    sessions_dest = backup_dir / "sessions.db"
    if sessions_src.exists():
        try:
            store = SessionStore(db_path=sessions_src)
            try:
                store.backup(sessions_dest)
            finally:
                store.shutdown()
            manifest.append(f"  sessions.db  ({sessions_src})")
        except Exception as exc:
            errors.append(f"sessions.db: {exc}")
    else:
        manifest.append("  sessions.db  (skipped: not yet created)")

    # 2. The memory files and the memory records; the index is rebuilt from the files.
    try:
        manifest += back_up_memory(paths, backup_dir)
    except Exception as exc:
        errors.append(f"memory: {exc}")

    # 3. Config files (non-secret): settings.toml + device-permissions.og
    for config_file in (paths.global_config_toml, paths.permissions_file):
        if config_file.exists():
            try:
                shutil.copy2(str(config_file), str(backup_dir / config_file.name))
                manifest.append(f"  {config_file.name}  ({config_file})")
            except Exception as exc:
                errors.append(f"{config_file.name}: {exc}")

    # Secrets are explicitly excluded; note it in the output.
    manifest.append("  .env files   (excluded: they contain secrets; manage separately)")

    if errors:
        console.print(f"[yellow]Incomplete backup:[/yellow] {backup_dir}")
        for err in errors:
            console.print(f"  [red]ERROR:[/red] {err}")
        raise typer.Exit(1)

    try:
        incomplete_marker.unlink()
    except OSError as exc:
        console.print(f"[red]Cannot finalize backup {backup_dir}: {exc}[/red]")
        raise typer.Exit(1) from exc

    console.print(
        Panel(
            f"[bold green]Backup created:[/bold green] {backup_dir}\n\n"
            "Contents:\n" + "\n".join(manifest),
            title="hachi backup",
            border_style="green",
        )
    )


def _restore_file(source: Path, destination: Path) -> None:
    """Install *source* at *destination* atomically, leaving the live file intact on failure.

    ``shutil.copy2`` writes straight onto the destination, so a copy that fails part
    way through truncates whatever was there. For ``sessions.db`` that leaves a
    corrupt SQLite database, so the restore destroys the history it was meant to
    protect (BB-112 / #190).

    Write beside the destination and rename instead: ``os.replace`` is atomic on both
    POSIX and Windows, so a reader only ever sees the old bytes or the new ones, never
    a half-written mixture. The temp file lives in the destination's own directory so
    the rename stays within one filesystem.
    """
    import shutil
    from tempfile import mkstemp

    from hachi.core.storage import file_lock

    destination.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(destination):
        # mkstemp only reserves a unique name in the same directory; the descriptor is
        # closed immediately because copyfile re-opens the path.
        fd, tmp_name = mkstemp(prefix=f".{destination.name}.restore-", dir=destination.parent)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copyfile(source, tmp)
            shutil.copystat(source, tmp)
            # Flush to disk before publishing so a crash cannot leave a rename that
            # points at unwritten data. Opened for append (not truncation) so fsync
            # works on Windows too.
            with tmp.open("ab") as fh:
                os.fsync(fh.fileno())
            tmp.replace(destination)
        except BaseException:
            # BaseException is deliberate: KeyboardInterrupt/SystemExit must still
            # drop the staged temp file rather than leave junk beside live data.
            tmp.unlink(missing_ok=True)
            raise


def _restore_folder(source: Path, destination: Path) -> None:
    """Copy before moving the live folder, and put it back if publishing fails."""
    import shutil
    from tempfile import mkdtemp

    from hachi.core.storage import file_lock

    with file_lock(destination):
        staging_dir = Path(mkdtemp(prefix=f".{destination.name}-restore-", dir=destination.parent))
        staged = staging_dir / "new"
        previous = staging_dir / "previous"
        published = False
        try:
            shutil.copytree(source, staged)
            try:
                if destination.exists():
                    destination.replace(previous)
                staged.replace(destination)
                published = True
            # Catch interrupts too so the previous folder is restored before control exits.
            except BaseException:
                if previous.exists() and not destination.exists():
                    try:
                        previous.replace(destination)
                    except OSError as exc:
                        raise OSError(
                            f"Could not put back the previous folder at {previous}"
                        ) from exc
                raise
        finally:
            if published or not previous.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)


def _restore_memory(src: Path, memory_dir: Path, records_db: Path) -> tuple[list[str], list[str]]:
    """Put back the memory folder and the memory records from the backup at *src*.

    Returns:
        The lines saying what was restored or skipped, and the errors.
    """
    restored: list[str] = []
    errors: list[str] = []
    for name, dest, put_back in (
        (MEMORY_FOLDER, memory_dir, _restore_folder),
        (RECORDS_FILE, records_db, _restore_file),
    ):
        if not (src / name).exists():
            restored.append(f"  {name}  (skipped: not in backup)")
            continue
        try:
            put_back(src / name, dest)
            restored.append(f"  {name}  → {dest}")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return restored, errors


@app.command("restore")
def restore(
    src: Path = typer.Argument(  # noqa: B008
        ...,
        help="Path to a backup directory created by `hachi backup`.",
    ),
    yes: bool = typer.Option(  # noqa: B008
        False,
        "--yes",
        "-y",
        help="Skip the confirmation prompt (required for non-interactive / CI use).",
    ),
) -> None:
    """Restore session history and long-term memory from a backup directory.

    WARNING: This operation overwrites live data.  The current sessions database,
    memory files, and memory records will be replaced with the contents of the
    backup.  Any data created after the backup was taken will be lost.

    Requires ``--yes`` or interactive confirmation to proceed.

    Stop the gateway before restoring, so no session writes the memory files while
    they are replaced; the memory index is rebuilt from the restored files.
    """
    paths = get_hachi_paths()
    src = Path(src)

    if not src.exists() or not src.is_dir():
        console.print(f"[red]Source backup directory not found: {src}[/red]")
        raise typer.Exit(1)
    if (src / _INCOMPLETE_BACKUP).exists():
        console.print(f"[red]Backup is incomplete: {src}[/red]")
        raise typer.Exit(1)

    # Guard: require explicit confirmation before overwriting live data.
    if not yes:
        confirm = typer.confirm(
            f"This will overwrite your live Hachi data with the backup at:\n  {src}\nContinue?",
            default=False,
        )
        if not confirm:
            console.print("[yellow]Restore cancelled.[/yellow]")
            raise typer.Exit(0)

    restored: list[str] = []
    errors: list[str] = []

    # 1. Sessions database.
    sessions_src = src / "sessions.db"
    sessions_dest = paths.sessions_db
    if sessions_src.exists():
        try:
            _restore_file(sessions_src, sessions_dest)
            restored.append(f"  sessions.db  → {sessions_dest}")
        except Exception as exc:
            errors.append(f"sessions.db: {exc}")
    else:
        restored.append("  sessions.db  (skipped: not in backup)")

    # 2. The memory files and the memory records.
    memory_restored, memory_errors = _restore_memory(src, paths.memory_dir, paths.memory_records_db)
    restored += memory_restored
    errors += memory_errors

    # 3. Config files (non-secret).
    for config_name in ("settings.toml", "device-permissions.og"):
        config_src = src / config_name
        config_dest = paths.config_dir / config_name
        if config_src.exists():
            try:
                _restore_file(config_src, config_dest)
                restored.append(f"  {config_name}  → {config_dest}")
            except Exception as exc:
                errors.append(f"{config_name}: {exc}")

    if errors:
        console.print("[yellow]Restore completed with errors:[/yellow]")
        for err in errors:
            console.print(f"  [red]ERROR:[/red] {err}")
        raise typer.Exit(1)

    console.print(
        Panel(
            "[bold green]Restore complete.[/bold green]\n\nRestored:\n" + "\n".join(restored),
            title="hachi restore",
            border_style="green",
        )
    )


if __name__ == "__main__":
    app()
