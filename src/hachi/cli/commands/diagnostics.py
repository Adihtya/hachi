"""Commands that check the installation's health and audit it for security problems."""

from __future__ import annotations

import json
import os
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.cli.commands.onboarding import _run_quickstart_wizard
from hachi.core.config import OnboardingService, get_hachi_paths, load_effective_config
from hachi.core.memory import describe_backend
from hachi.core.security import PermissionGate, create_default_secret_store
from hachi.gateway.workspace import get_permissions_file

console = Console()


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
) -> None:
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
) -> None:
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

    def add_finding(severity: str, check_id: str, message: str, remediation: str) -> None:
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


def register(app: typer.Typer) -> None:
    """Add the diagnostics commands to the CLI app."""
    app.command()(doctor)
    app.command("security-audit")(security_audit)
