"""Run the memory recall benchmark.

Usage:
    uv run python -m benchmarks.memory_bench                      # every backend
    uv run python -m benchmarks.memory_bench fts5_only chroma     # some backends
    uv run python -m benchmarks.memory_bench --output results.json

The chroma and hybrid backends need the memory extra. ChromaDB downloads its
embedding model the first time it runs, so that run needs a network connection.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from benchmarks.memory_bench.bench import BACKENDS, KINDS, load_corpus, report, run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the memory recall benchmark.")
    parser.add_argument("backends", nargs="*", help=f"any of: {', '.join(BACKENDS)} (default: all)")
    parser.add_argument("--output", type=Path, help="write the full results as JSON")
    args = parser.parse_args(argv)
    unknown = [b for b in args.backends if b not in BACKENDS]
    if unknown:
        parser.error(f"unknown backend(s): {', '.join(unknown)}")
    backends = args.backends or list(BACKENDS)

    corpus = load_corpus()
    results = {b: report(run(b, corpus)) for b in backends}

    header = f"{'backend':<10} {'kind':<11} {'R@1':>6} {'R@5':>6} {'R@10':>6} {'MRR':>6}"
    print(f"{len(corpus.facts)} facts, {len(corpus.queries)} queries\n\n{header}")
    for backend, r in results.items():
        for kind, s in [("all", r["overall"]), *((k, r["by_kind"][k]) for k in KINDS)]:
            print(
                f"{backend:<10} {kind:<11} {s['recall@1']:>6.2f} {s['recall@5']:>6.2f} "
                f"{s['recall@10']:>6.2f} {s['mrr']:>6.2f}"
            )
    if args.output:
        args.output.write_text(json.dumps(_rounded(results), indent=2) + "\n", encoding="utf-8")
    return 0


def _rounded(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    return value


if __name__ == "__main__":
    sys.exit(main())
