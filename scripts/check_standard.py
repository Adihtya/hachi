#!/usr/bin/env python
"""Check that a change keeps to the code standard's ratchet.

Usage:
    uv run python scripts/check_standard.py               # changes since origin/main
    uv run python scripts/check_standard.py --base REF    # changes since REF
    uv run python scripts/check_standard.py PATH [...]    # report only these files

docs/engineering/README.md explains the ratchet: new code meets the standard, and a
change must not make existing code worse. Each changed file is compared with its
version at the merge base, so there is no baseline file to keep up to date.

- size: a file stays under 600 lines, and a file already over the limit grows by
  at most 10 lines.
- complexity: a function gets no new finding from ruff's size and complexity rules
  at their default limits. A function already over the statement limit may grow by
  at most 10 statements; its other measures must not grow.
- ruff: the change adds no findings from the rule groups the standard adds to ruff.
- env: the change adds no environment variable reads outside the settings layer.
- strict-typing: a changed file under src/hachi that is under the size limit is
  listed in mypy-strict-gate.ini, which CI type-checks in strict mode.

Findings that move with code from one changed file to another still count as
existing, so a cleanup that moves code passes. A file whose only change is an
import line doesn't count as touched for strict typing.

Exit status is 0 when clean or when nothing applies, 1 on findings, and 2 on errors.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# Run as `python scripts/check_standard.py`, the repo root isn't on sys.path yet.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.changeset import (  # noqa: E402
    ROOT,
    Change,
    changes,
    is_import_only,
    merge_base,
    read_at,
    read_now,
)

SIZE_LIMIT = 600
SIZE_ALLOWANCE = 10
COMPLEXITY_RULES = "C901,PLR0911,PLR0912,PLR0913,PLR0915"
STATEMENTS_RULE = "PLR0915"
RATCHET_RULES = (
    "RUF,PIE,PERF,PLE,PLW,BLE,ASYNC,DTZ,"  # bug finders
    "SIM,C4,RET,ERA,ARG,FBT,"  # cleanup
    "N,PTH,T20,TID,ICN,TC,"  # conventions
    "S,ANN,PGH"  # security, annotations, and blanket noqa or type: ignore
)
SETTINGS_LAYER = frozenset({"src/hachi/core/config_loader.py"})
ENV_PRAGMA = "standard: ignore[env]"
STRICT_GATE = "mypy-strict-gate.ini"
METRIC = re.compile(r"\((\d+) > (\d+)\)")
# Comments that ERA001 (commented-out code) misreads as code: the repo's pragmas, such
# as `# prose: off`, and route labels, such as `# POST /sessions/{session_id}/cancel`.
NOT_CODE = re.compile(r"#\s*(?:(?:prose|standard):|(?:GET|POST|PUT|PATCH|DELETE)\s+/)")


@dataclass(frozen=True, slots=True)
class Finding:
    """One way a change breaks the ratchet."""

    path: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.rule}: {self.message}"


@dataclass(frozen=True, slots=True)
class Version:
    """A changed file before and after the change (None where it doesn't exist)."""

    change: Change
    before: str | None
    after: str | None


# Scope


def is_python(path: str) -> bool:
    """Return True for Python files in the package."""
    return path.startswith("src/hachi/") and path.endswith(".py")


def is_sized(path: str) -> bool:
    """Return True for source files the size limit covers."""
    if is_python(path):
        return True
    p = PurePosixPath(path)
    return (
        path.startswith("frontend/src/")
        and p.suffix in {".ts", ".tsx"}
        and not p.name.endswith(".d.ts")
        and ".test." not in p.name
        and not p.name.endswith(".gen.ts")
    )


def source_lines(text: str) -> list[str]:
    """Split ``text`` into lines the way Python numbers them.

    ``str.splitlines`` also splits on form feeds and other separators that Python
    source doesn't treat as line ends, which would shift line numbers.
    """
    lines = re.split(r"\r\n|\r|\n", text)
    return lines[:-1] if lines and lines[-1] == "" else lines


def count_lines(text: str) -> int:
    """Return the number of lines in ``text``."""
    return len(source_lines(text))


# Size


def size_findings(v: Version) -> list[Finding]:
    """Check one file against the size limit and the allowance for files over it."""
    if v.after is None or not is_sized(v.change.path):
        return []
    after = count_lines(v.after)
    old_path = v.change.old_path
    in_scope_before = v.before is not None and old_path is not None and is_sized(old_path)
    before = count_lines(v.before) if v.before is not None and in_scope_before else None
    if before is None or before <= SIZE_LIMIT:
        if after > SIZE_LIMIT:
            return [
                Finding(
                    v.change.path,
                    "size",
                    f"has {after} lines; the limit is {SIZE_LIMIT}. "
                    "Split it by responsibility (docs/engineering/structure.md).",
                )
            ]
        return []
    if after > before + SIZE_ALLOWANCE:
        return [
            Finding(
                v.change.path,
                "size",
                f"grew from {before} to {after} lines. A file over the {SIZE_LIMIT}-line "
                f"limit may grow by at most {SIZE_ALLOWANCE}; put new code in a new module.",
            )
        ]
    return []


# Ruff


def run_ruff(source: str, path: str, rules: str, *, isolated: bool) -> list[dict[str, object]]:
    """Run ruff on ``source`` as if it were the file at ``path`` and return its findings."""
    args = ["ruff", "check", "--no-cache", "--output-format", "json", "--select", rules]
    if isolated:
        args.append("--isolated")
    else:
        # RUF100 reports a noqa for a rule this run doesn't select as unused, but the
        # main lint or the docstring check may need it, such as `# noqa: B008`.
        args += ["--extend-ignore", "RUF100"]
    proc = subprocess.run(
        [*args, "--stdin-filename", path, "-"],
        input=source.encode("utf-8"),
        cwd=ROOT,
        capture_output=True,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace").strip())
    found: list[dict[str, object]] = json.loads(proc.stdout or b"[]")
    return [f for f in found if f.get("code")]


def qualnames(source: str) -> dict[int, str]:
    """Map the line of each function definition to its qualified name."""
    names: dict[int, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = f"{prefix}{child.name}"
                if not isinstance(child, ast.ClassDef):
                    names[child.lineno] = name
                visit(child, f"{name}.")
            else:
                visit(child, prefix)

    try:
        visit(ast.parse(source), "")
    except SyntaxError:
        return {}
    return names


def complexity(source: str, path: str) -> dict[tuple[str, str], tuple[int, int]]:
    """Return each function's size and complexity findings as (rule, name) -> (value, limit)."""
    names = qualnames(source)
    result: dict[tuple[str, str], tuple[int, int]] = {}
    for f in run_ruff(source, path, COMPLEXITY_RULES, isolated=True):
        location = f["location"]
        row = location["row"] if isinstance(location, dict) else 0
        match = METRIC.search(str(f.get("message", "")))
        if not match:
            continue
        key = (str(f["code"]), names.get(row, f"the function on line {row}"))
        value, limit = int(match.group(1)), int(match.group(2))
        if key not in result or value > result[key][0]:
            result[key] = (value, limit)
    return result


def complexity_findings(versions: list[Version]) -> list[Finding]:
    """Check that no function gets a new or worse size or complexity finding.

    A function is compared with its own version in the same file. Only a function
    that left its old file can match a finding from another changed file.
    """
    per_file: dict[int, dict[tuple[str, str], int]] = {}
    moved: dict[tuple[str, str], int] = {}
    for i, v in enumerate(versions):
        old_path = v.change.old_path
        if v.before is None or not old_path or not is_python(old_path):
            continue
        found = {key: value for key, (value, _) in complexity(v.before, old_path).items()}
        per_file[i] = found
        remaining = set(qualnames(v.after).values()) if v.after is not None else set()
        for key, value in found.items():
            if key[1] not in remaining:
                moved[key] = max(moved.get(key, 0), value)
    findings = []
    for i, v in enumerate(versions):
        if v.after is None or not is_python(v.change.path):
            continue
        own = per_file.get(i, {})
        for (rule, name), (value, limit) in complexity(v.after, v.change.path).items():
            old = own.get((rule, name), moved.get((rule, name)))
            allowance = SIZE_ALLOWANCE if rule == STATEMENTS_RULE else 0
            if old is not None and value <= old + allowance:
                continue
            was = f"it was {old}" if old is not None else "it was within the limit"
            findings.append(
                Finding(
                    v.change.path,
                    "complexity",
                    f"{rule} in `{name}`: {value} (limit {limit}); {was}. "
                    "Move the new logic into a smaller function.",
                )
            )
    return findings


def rule_counts(source: str, path: str) -> Counter[str]:
    """Count the findings per rule from the rule groups the standard adds.

    ERA001 (commented-out code) misreads some comments as code, such as pragmas and
    route labels (see ``NOT_CODE``), so its findings on those lines don't count.
    """
    lines = source_lines(source)
    counts: Counter[str] = Counter()
    for f in run_ruff(source, path, RATCHET_RULES, isolated=False):
        code = str(f["code"])
        location = f["location"]
        row = location["row"] if isinstance(location, dict) else 0
        line = lines[row - 1] if 0 < row <= len(lines) else ""
        if code == "ERA001" and NOT_CODE.search(line):
            continue
        counts[code] += 1
    return counts


# Environment reads


def env_reads(source: str) -> int:
    """Count reads of ``os.environ`` and ``os.getenv``, skipping lines with the pragma."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0
    os_names = {"os"}
    direct: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names.update(a.asname for a in node.names if a.name == "os" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            direct.update(a.asname or a.name for a in node.names if a.name in {"environ", "getenv"})
    lines = source_lines(source)
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            hit = (
                node.attr in {"environ", "getenv"}
                and isinstance(node.value, ast.Name)
                and node.value.id in os_names
            )
        elif isinstance(node, ast.Name):
            hit = node.id in direct and isinstance(node.ctx, ast.Load)
        else:
            continue
        if hit and ENV_PRAGMA not in lines[node.lineno - 1]:
            count += 1
    return count


def env_counts(source: str, path: str) -> Counter[str]:
    """Count environment reads in a file outside the settings layer."""
    if path in SETTINGS_LAYER:
        return Counter()
    return Counter({"env": env_reads(source)})


# Counted rules


def counted_findings(
    versions: list[Version],
    rule: str,
    count: Callable[[str, str], Counter[str]],
    describe: Callable[[str, int], str],
) -> list[Finding]:
    """Compare per-file counts, letting findings move between the changed files."""
    pairs = []
    for v in versions:
        old_path = v.change.old_path
        before = (
            count(v.before, old_path)
            if v.before is not None and old_path and is_python(old_path)
            else Counter()
        )
        after = (
            count(v.after, v.change.path)
            if v.after is not None and is_python(v.change.path)
            else Counter()
        )
        pairs.append((v.change.path, before, after))
    moved: Counter[str] = Counter()
    for _, before, after in pairs:
        moved.update({k: before[k] - after[k] for k in before if before[k] > after[k]})
    findings = []
    for path, before, after in pairs:
        for key in sorted(after):
            extra = after[key] - before[key]
            if extra <= 0:
                continue
            offset = min(extra, moved[key])
            moved[key] -= offset
            extra -= offset
            if extra > 0:
                findings.append(Finding(path, rule, describe(key, extra)))
    return findings


def describe_rule(code: str, extra: int) -> str:
    """Describe new findings for one ruff rule."""
    return (
        f"{extra} new {code} finding(s). "
        f"Run `uv run ruff check --select {code} <file>` to see them."
    )


def describe_env(_key: str, extra: int) -> str:
    """Describe new environment reads."""
    return (
        f"{extra} new environment read(s). Use `read_env` from hachi.core.config_loader, "
        "or a settings field (docs/engineering/python.md)."
    )


# Strict typing


def strict_gate(root: Path) -> set[str]:
    """Return the files listed in the strict mypy gate."""
    parser = configparser.ConfigParser()
    parser.read(root / STRICT_GATE, encoding="utf-8")
    raw = parser.get("mypy", "files", fallback="")
    return {f.strip().replace("\\", "/") for f in re.split(r"[,\s]+", raw) if f.strip()}


def strict_findings(versions: list[Version], gate: set[str]) -> list[Finding]:
    """Check that touched Python files under the size limit are in the strict gate."""
    findings = []
    for v in versions:
        path = v.change.path
        if v.after is None or not is_python(path) or path in gate:
            continue
        old_path = v.change.old_path
        moved_in = old_path is None or not is_python(old_path)
        if count_lines(v.after) > SIZE_LIMIT or (
            not moved_in and is_import_only(v.before, v.after)
        ):
            continue
        findings.append(
            Finding(
                path,
                "strict-typing",
                f"isn't in {STRICT_GATE}. Make it pass strict mypy and add it to the list "
                "(docs/engineering/python.md).",
            )
        )
    return findings


# Entry point


def check(versions: list[Version], root: Path = ROOT) -> list[Finding]:
    """Run every ratchet check on the changed files."""
    findings: list[Finding] = []
    for v in versions:
        findings += size_findings(v)
    findings += complexity_findings(versions)
    findings += counted_findings(versions, "ruff", rule_counts, describe_rule)
    findings += counted_findings(versions, "env", env_counts, describe_env)
    findings += strict_findings(versions, strict_gate(root))
    return findings


def load_versions(base_sha: str, root: Path = ROOT) -> list[Version]:
    """Read the before and after text of every changed file in scope."""
    versions = []
    for c in changes(base_sha, root):
        if not (is_sized(c.path) or (c.old_path and is_sized(c.old_path))):
            continue
        before = read_at(base_sha, c.old_path, root) if c.old_path else None
        after = read_now(c.path, root) if c.status != "D" else None
        versions.append(Version(c, before, after))
    return versions


def main(argv: Iterable[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="Check a change against the code standard.")
    parser.add_argument("paths", nargs="*", help="report only these files (default: all)")
    parser.add_argument("--base", help="compare against this ref (default: origin/main)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    base_sha = merge_base(args.base or "origin/main")
    if base_sha is None:
        if args.base:
            print(f"check_standard: can't find {args.base}.", file=sys.stderr)
            return 2
        print("check_standard: can't find origin/main; nothing to compare against.")
        return 0
    try:
        findings = check(load_versions(base_sha))
    except FileNotFoundError:
        print("check_standard: ruff isn't on PATH; run it through `uv run`.", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"check_standard: ruff failed: {exc}", file=sys.stderr)
        return 2
    if args.paths:
        wanted = {p.replace("\\", "/") for p in args.paths}
        findings = [f for f in findings if f.path in wanted]
    for f in findings:
        print(f)
    if findings:
        print(f"\n{len(findings)} finding(s). See docs/engineering/README.md.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
