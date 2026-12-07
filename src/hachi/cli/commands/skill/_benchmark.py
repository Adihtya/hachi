"""The command that benchmarks skills against their assertions and token budget."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

console = Console()


def skill_benchmark(
    dir_path: str | None = typer.Option(
        None, "--dir", help="Skill directory to benchmark. Defaults to the bundled default_skills."
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Emit machine-readable JSON (for CI / sharing)."
    ),
    threshold: float = typer.Option(
        0.80,
        "--threshold",
        help="Minimum required savings fraction (0–1). Exit 1 if below. Default 0.80.",
    ),
    suite: str = typer.Option(
        "token",
        "--suite",
        help=(
            "Benchmark suite to run. "
            "'token' = token-savings only (default). "
            "'fast' = token-savings + M1 retrieval quality (P@5 ≥ 0.80, FPR < 0.20). "
            "'retrieval' = retrieval quality only. "
            "'full' = all arms (live-LLM arms need separate approval)."
        ),
    ),
    probe_file: str | None = typer.Option(
        None,
        "--probes",
        help="Path to a custom JSON probe file. Defaults to the bundled S-real corpus.",
    ),
) -> None:
    """Benchmark the 3-pass .og model against a dump-all baseline.

    Measures ObjectGraph token efficiency: loading skills via
    search → peek → resolve uses a fraction of the tokens compared to
    concatenating every skill into the prompt. Run this against
    your custom skill pack to see your own savings figure.

    --suite fast additionally gates M1 retrieval quality (P@5 ≥ 0.80 on keyword
    and paraphrase queries; false-positive rate < 0.20 on negative queries).

    Exits 1 when any gate fails (useful as a CI gate).
    """
    import json as _json

    from hachi.og_engine.engine import SkillEngine, estimate_tokens

    suite = suite.lower()
    if suite not in ("token", "fast", "retrieval", "full"):
        console.print(f"[red]Unknown --suite {suite!r}. Choose: token, fast, retrieval, full[/red]")
        raise typer.Exit(2)

    if dir_path is not None:
        skills_dir = Path(dir_path)
        if not skills_dir.exists():
            console.print(f"[red]Directory not found:[/red] {dir_path}")
            raise typer.Exit(2)
    else:
        from hachi.gateway.workspace import get_skills_dir

        skills_dir = get_skills_dir()

    engine = SkillEngine()
    engine.load_directory(skills_dir)
    nodes = engine.get_all_nodes()

    if len(nodes) < 3:
        console.print(
            "[yellow]Not enough skill nodes to run a meaningful benchmark "
            f"(found {len(nodes)}).[/yellow]"
        )
        raise typer.Exit(2)

    all_passed = True
    output: dict[str, object] = {"suite": suite, "nodes": len(nodes)}

    if suite in ("token", "fast", "full"):
        baseline_text = "\n".join(engine.resolve_node(n.name, blocks=["all"]) for n in nodes)
        baseline = estimate_tokens(baseline_text)

        import sys as _sys3

        _project_root = str(Path.cwd())
        if _project_root not in _sys3.path:
            _sys3.path.insert(0, _project_root)
        try:
            from benchmarks.og_bench.metrics import (
                pick_representative_query,
            )
        except ImportError as exc:
            console.print(f"[red]Cannot load benchmark metrics module: {exc}[/red]")
            raise typer.Exit(2) from exc

        # Don't pick keywords[0] blindly: it can land on a bare name defined once
        # per roles/*.og file (e.g. "identity"). resolve_node refuses the
        # ambiguous match and returns an "Error: ..." sentinel, which would
        # silently count as real Pass-3 content in the savings measurement.
        query = pick_representative_query(engine)
        if query is None:
            console.print(
                "[yellow]No indexed keyword resolves to a loadable skill node, "
                "so the token benchmark can't run.[/yellow]"
            )
            raise typer.Exit(2)

        results = engine.search(query)
        candidates = [r["name"] for r in results][:5]
        p1 = estimate_tokens(_json.dumps(results[:5]))
        p2 = estimate_tokens(_json.dumps(engine.peek(candidates)))
        resolved = engine.resolve_node(candidates[0])
        if resolved.startswith("Error:"):
            console.print(
                f"[red]Representative query {query!r} resolved to a failed skill "
                f"load: {resolved!r}[/red]"
            )
            raise typer.Exit(2)
        p3 = estimate_tokens(resolved)
        three_pass = p1 + p2 + p3
        savings = 1.0 - (three_pass / baseline) if baseline > 0 else 0.0
        token_passed = savings >= threshold
        all_passed = all_passed and token_passed

        output["token"] = {
            "baseline_tokens": baseline,
            "three_pass_tokens": three_pass,
            "savings_pct": round(savings, 6),
            "p1_tokens": p1,
            "p2_tokens": p2,
            "p3_tokens": p3,
            "threshold": threshold,
            "passed": token_passed,
            "query": query,
        }

        if not as_json:
            vc = "green" if token_passed else "red"
            vi = "✓" if token_passed else "✗"
            console.print(
                Panel(
                    f"[bold]Token-Savings Arm[/bold]\n\n"
                    f"Skills:        [bold]{len(nodes)}[/bold] nodes\n"
                    f"Baseline:      [bold]{baseline:,}[/bold] tok\n"
                    f"3-pass total:  [bold]{three_pass:,}[/bold] tok  "
                    f"[dim](p1={p1:,}, p2={p2:,}, p3={p3:,})[/dim]\n"
                    f"Token savings: [{vc}][bold]{savings:.1%}[/bold]  "
                    f"{vi} {'above' if token_passed else 'below'} "
                    f"{threshold:.0%} threshold[/{vc}]",
                    border_style=vc,
                )
            )

    if suite in ("fast", "retrieval", "full"):
        try:
            from benchmarks.og_bench.metrics import compute_m1, load_probes
        except ImportError:
            import sys as _sys

            _project_root = str(Path.cwd())
            if _project_root not in _sys.path:
                _sys.path.insert(0, _project_root)
            try:
                from benchmarks.og_bench.metrics import (
                    compute_m1,
                    load_probes,
                )
            except ImportError as exc:
                console.print(f"[red]Cannot load benchmark metrics module: {exc}[/red]")
                raise typer.Exit(2) from exc

        _probe_path = Path(probe_file) if probe_file else None
        probes = load_probes(_probe_path)
        m1 = compute_m1(engine, probes, query_types=("K", "P", "I"), top_k=5)

        _P5_THRESHOLD = 0.80
        _FPR_THRESHOLD = 0.20
        m1_passed = m1.p_at_5 >= _P5_THRESHOLD and m1.fpr_negative <= _FPR_THRESHOLD
        all_passed = all_passed and m1_passed

        output["m1"] = {
            "p_at_1": m1.p_at_1,
            "p_at_5": m1.p_at_5,
            "r_at_5": m1.r_at_5,
            "mrr": m1.mrr,
            "fpr_negative": m1.fpr_negative,
            "n_queries": m1.n_queries,
            "n_negative": m1.n_negative,
            "p5_threshold": _P5_THRESHOLD,
            "fpr_threshold": _FPR_THRESHOLD,
            "passed": m1_passed,
            "misses": m1.misses,
            "false_positives": m1.false_positives,
        }

        if not as_json:
            vc = "green" if m1_passed else "red"
            miss_lines = "\n".join(f"  {ms}" for ms in m1.misses[:5]) or "  (none)"
            fp_lines = "\n".join(f"  {fp}" for fp in m1.false_positives[:3]) or "  (none)"
            console.print(
                Panel(
                    f"[bold]M1 Retrieval Quality Arm[/bold]\n\n"
                    f"Queries: {m1.n_queries} positive + {m1.n_negative} negative\n"
                    f"P@1:  [bold]{m1.p_at_1:.2f}[/bold]    "
                    f"P@5:  [bold]{m1.p_at_5:.2f}[/bold] (gate ≥{_P5_THRESHOLD})    "
                    f"MRR:  [bold]{m1.mrr:.2f}[/bold]\n"
                    f"FPR:  [bold]{m1.fpr_negative:.2f}[/bold] (gate ≤{_FPR_THRESHOLD})\n\n"
                    f"Misses:\n{miss_lines}\n\n"
                    f"False positives:\n{fp_lines}",
                    border_style=vc,
                )
            )

    if suite == "full":
        try:
            from benchmarks.og_bench.metrics import compute_m2, compute_m4, compute_m7
        except ImportError:
            import sys as _sys2

            _project_root2 = str(Path.cwd())
            if _project_root2 not in _sys2.path:
                _sys2.path.insert(0, _project_root2)
            try:
                from benchmarks.og_bench.metrics import (
                    compute_m2,
                    compute_m4,
                    compute_m7,
                )
            except Exception as exc:
                console.print(f"[yellow]M2/M4/M7: cannot load metrics module: {exc}[/yellow]")
                compute_m2 = compute_m4 = compute_m7 = None  # type: ignore[assignment]

        _p = load_probes(Path(probe_file) if probe_file else None)

        if compute_m7 is not None:
            m7 = compute_m7(engine, _p)
            output["m7"] = {
                "p1_rate": m7.p1_rate,
                "p2_rate": m7.p2_rate,
                "p3_rate": m7.p3_rate,
                "n_queries": m7.n_queries,
                "pass1_total": m7.pass1_total,
                "pass2_total": m7.pass2_total,
                "pass3_total": m7.pass3_total,
            }
            if not as_json:
                console.print(
                    Panel(
                        f"[bold]M7 Pass-Depth Distribution[/bold]\n\n"
                        f"Queries: {m7.n_queries}\n"
                        f"Pass-1 sufficient: [bold]{m7.p1_rate:.0%}[/bold]  "
                        f"Pass-2 sufficient: [bold]{m7.p2_rate:.0%}[/bold]  "
                        f"Pass-3 required:   [bold]{m7.p3_rate:.0%}[/bold]",
                        border_style="blue",
                    )
                )

        if compute_m2 is not None:
            m2 = compute_m2(engine, _p)
            output["m2"] = {
                "avg_tokens_pass1": m2.avg_tokens_pass1,
                "avg_tokens_pass2": m2.avg_tokens_pass2,
                "avg_tokens_pass3": m2.avg_tokens_pass3,
                "avg_tokens_total": m2.avg_tokens_total,
                "estimated_usd_per_1k_queries": m2.estimated_usd_per_1k_queries,
                "n_queries": m2.n_queries,
            }
            if not as_json:
                console.print(
                    Panel(
                        f"[bold]M2 Token Cost Model[/bold]\n\n"
                        f"Avg tokens/query: P1={m2.avg_tokens_pass1:.0f}  "
                        f"P2={m2.avg_tokens_pass2:.0f}  P3={m2.avg_tokens_pass3:.0f}  "
                        f"total={m2.avg_tokens_total:.0f}\n"
                        f"Est. cost: [bold]${m2.estimated_usd_per_1k_queries:.4f}[/bold]"
                        f" / 1k queries (uncached input @ $3/Mtok)",
                        border_style="blue",
                    )
                )

        if compute_m4 is not None:
            m4 = compute_m4(engine, _p)
            output["m4"] = {
                "avg_engine_ms": m4.avg_engine_ms,
                "rtt_estimate_ms": m4.rtt_estimate_ms,
                "total_estimate_ms": m4.total_estimate_ms,
                "rtt_per_pass_ms": m4.rtt_per_pass_ms,
                "n_queries": m4.n_queries,
            }
            if not as_json:
                console.print(
                    Panel(
                        f"[bold]M4 Engine Latency Model[/bold]\n\n"
                        f"Avg engine ops:   [bold]{m4.avg_engine_ms:.2f} ms[/bold] / query\n"
                        f"RTT estimate:     [bold]{m4.rtt_estimate_ms:.0f} ms[/bold] "
                        f"(3 passes × {m4.rtt_per_pass_ms:.0f} ms)\n"
                        f"Total estimate:   [bold]{m4.total_estimate_ms:.0f} ms[/bold] / query",
                        border_style="blue",
                    )
                )

    output["passed"] = all_passed
    if as_json:
        print(_json.dumps(output, indent=2))

    if not as_json and not all_passed:
        console.print("[red]One or more benchmark gates FAILED.[/red]")
    elif not as_json and all_passed:
        console.print("[green]All benchmark gates passed.[/green]")

    if not all_passed:
        raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    """Add these commands to ``hachi skill``, in help order."""
    app.command("benchmark")(skill_benchmark)
