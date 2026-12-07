#!/usr/bin/env python
"""Check that a change keeps to the code standard's ratchet.

Usage:
    uv run python scripts/check_standard.py               # changes since origin/main
    uv run python scripts/check_standard.py --base REF    # changes since REF
    uv run python scripts/check_standard.py PATH [...]    # report only these files
    uv run python scripts/check_standard.py --part python # only the checks that need ruff

docs/engineering/README.md explains the ratchet: new code meets the standard, and a
change must not make existing code worse. Each changed file is compared with its
version at the merge base, so there is no baseline file to keep up to date.

- size: a file stays under 600 lines, and a file already over the limit grows by
  at most 10 lines. The old version is measured after formatting, because a change
  formats the files it touches.
- complexity: a function gets no new finding from ruff's size and complexity rules
  at their default limits. A function already over the statement limit may grow by
  at most 10 statements; its other measures must not grow.
- ruff: the change adds no findings from the rule groups the standard adds to ruff.
- env: the change adds no environment variable reads outside the settings layer.
- strict-typing: a changed file under src/hachi that is under the size limit is
  listed in mypy-strict-gate.ini, which CI type-checks in strict mode.
- lint: the change adds no Biome lint findings to the frontend.
- format: changed frontend files are formatted as Biome writes them.

The size checks for frontend files and the lint and format checks need Biome, from
`npm ci --prefix frontend`. CI runs `--part python` where ruff is installed and
`--part frontend` where Biome is.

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
from pathlib import Path, PurePosixPath

# Run as `python scripts/check_standard.py`, the repo root isn't on sys.path yet.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import biome  # noqa: E402
from scripts.changeset import (  # noqa: E402
    ROOT,
    changes,
    is_import_only,
    merge_base,
    read_at,
    read_now,
)
from scripts.ratchet import (  # noqa: E402
    Finding,
    Version,
    compare_counts,
    count_lines,
    source_lines,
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
SETTINGS_LAYER = frozenset({"src/hachi/core/config/_loader.py"})
ENV_PRAGMA = "standard: ignore[env]"
STRICT_GATE = "mypy-strict-gate.ini"
METRIC = re.compile(r"\((\d+) > (\d+)\)")
# Comments that ERA001 (commented-out code) misreads as code: the repo's pragmas, such
# as `# prose: off`, and route labels, such as `# POST /sessions/{session_id}/cancel`.
NOT_CODE = re.compile(r"#\s*(?:(?:prose|standard):|(?:GET|POST|PUT|PATCH|DELETE)\s+/)")
# Rules that report one finding under a code chosen by where the code sits, so a
# move can change the code without changing the finding. Each group counts as one:
# - an import used only for typing is TC001 when its module resolves to the repo,
#   TC002 when it doesn't (as the old path of a moved module doesn't), and TC003 for
#   the standard library (BB-164);
# - a missing return annotation is ANN201 in a public module and ANN202 in a private
#   one, such as a module moved into a package as `_loop.py` (BB-166).
SAME_FINDING_GROUPS = (("TC001", "TC002", "TC003"), ("ANN201", "ANN202"))
SAME_FINDING = {code: ",".join(group) for group in SAME_FINDING_GROUPS for code in group}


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


# Size


def ruff_formatted(text: str, path: str) -> str:
    """Return ``text`` as ``ruff format`` would write it, or unchanged if that fails."""
    proc = subprocess.run(
        ["ruff", "format", "--stdin-filename", path, "-"],
        input=text.encode("utf-8"),
        cwd=ROOT,
        capture_output=True,
    )
    return proc.stdout.decode("utf-8") if proc.returncode == 0 else text


def size_findings(v: Version, formatted_before: str | None = None) -> list[Finding]:
    """Check one file against the size limit and the allowance for files over it.

    Args:
        v: The changed file.
        formatted_before: The old version after formatting, if known. A change formats
            the files it touches, so the old size is the larger of the raw and the
            formatted line counts: formatting alone is never growth, and a file that
            was over the limit before formatting keeps its allowance.

    Returns:
        A finding when the file is too big, or an empty list.
    """
    if v.after is None or not is_sized(v.change.path):
        return []
    after = count_lines(v.after)
    old_path = v.change.old_path
    before = None
    if v.before is not None and old_path is not None and is_sized(old_path):
        before = count_lines(v.before)
        if formatted_before is not None:
            before = max(before, count_lines(formatted_before))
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
    if is_python(v.change.path) and v.before is not None:
        # Docstrings, comments, and blank lines don't count: a change must fix the
        # docstrings of a file it touches, even one over the limit.
        old_code = code_lines(v.before)
        if formatted_before is not None:
            old_code = max(old_code, code_lines(formatted_before))
        new_code = code_lines(v.after)
        if new_code > old_code + SIZE_ALLOWANCE:
            return [
                Finding(
                    v.change.path,
                    "size",
                    f"grew from {old_code} to {new_code} lines of code. A file over the "
                    f"{SIZE_LIMIT}-line limit may grow by at most {SIZE_ALLOWANCE} lines of "
                    "code; put new code in a new module.",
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


def code_lines(source: str) -> int:
    """Count the lines of Python code: not blank, not only a comment, not a docstring."""
    docstrings: set[int] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if not isinstance(
                node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
            ):
                continue
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
                and first.end_lineno is not None
            ):
                docstrings.update(range(first.lineno, first.end_lineno + 1))
    return sum(
        1
        for number, line in enumerate(source_lines(source), start=1)
        if number not in docstrings and line.strip() and not line.lstrip().startswith("#")
    )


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
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ruff failed: {detail}")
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
    that left its old file can match a finding from another changed file. A method
    that moved to another class (a class split into mixins) matches by its own name,
    when exactly one function of that name left (BB-167).
    """
    per_file: dict[int, dict[tuple[str, str], int]] = {}
    moved: dict[tuple[str, str], int] = {}
    left_by_name: dict[str, set[str]] = {}
    for i, v in enumerate(versions):
        old_path = v.change.old_path
        if v.before is None or not old_path or not is_python(old_path):
            continue
        found = {key: value for key, (value, _) in complexity(v.before, old_path).items()}
        per_file[i] = found
        remaining = set(qualnames(v.after).values()) if v.after is not None else set()
        for qualname in set(qualnames(v.before).values()) - remaining:
            left_by_name.setdefault(qualname.rsplit(".", 1)[-1], set()).add(qualname)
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
            sources = left_by_name.get(name.rsplit(".", 1)[-1], set())
            if old is None and len(sources) == 1:
                old = moved.get((rule, next(iter(sources))))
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
    route labels (see ``NOT_CODE``), so its findings on those lines don't count. Rules
    that report one finding under a code that depends on where the code sits count as
    one (see ``SAME_FINDING``).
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
        counts[SAME_FINDING.get(code, code)] += 1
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
    """Count findings in each changed Python file before and after, then compare."""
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
    return compare_counts(pairs, rule, describe)


def describe_rule(code: str, extra: int) -> str:
    """Describe new findings for one ruff rule."""
    return (
        f"{extra} new {code} finding(s). "
        f"Run `uv run ruff check --select {code} <file>` to see them."
    )


def describe_env(_key: str, extra: int) -> str:
    """Describe new environment reads."""
    return (
        f"{extra} new environment read(s). Use `read_env` from hachi.core.config, "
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

PARTS = ("all", "python", "frontend")


def check(versions: list[Version], root: Path = ROOT, part: str = "all") -> list[Finding]:
    """Run the ratchet checks on the changed files.

    Args:
        versions: The changed files, before and after.
        root: The repository root, which holds the strict mypy gate.
        part: ``python`` for the checks that need ruff, ``frontend`` for the ones that
            need Biome, or ``all``. With ``all``, the frontend checks are skipped with a
            note when Biome isn't installed.

    Returns:
        Every finding, in check order.

    Raises:
        RuntimeError: If ``part`` is ``frontend``, frontend files changed, and Biome
            isn't installed.
    """
    findings: list[Finding] = []
    if part in ("all", "python"):
        python = [v for v in versions if _touches(v, is_python)]
        for v in python:
            old_path = v.change.old_path
            known = None
            if v.before is not None and old_path is not None and is_python(old_path):
                known = ruff_formatted(v.before, old_path)
            findings += size_findings(v, known)
        findings += complexity_findings(python)
        findings += counted_findings(python, "ruff", rule_counts, describe_rule)
        findings += counted_findings(python, "env", env_counts, describe_env)
        findings += strict_findings(python, strict_gate(root))
    frontend = [v for v in versions if _touches(v, biome.is_frontend)]
    if part in ("all", "frontend") and frontend:
        if biome.binary() is None:
            if part == "frontend":
                raise RuntimeError("Biome isn't installed; run `npm ci --prefix frontend`.")
            print(
                "check_standard: skipping the frontend checks; "
                "run `npm ci --prefix frontend` to include them.",
                file=sys.stderr,
            )
            return findings
        formatted_befores = biome.format_texts(
            {
                v.change.old_path: v.before
                for v in frontend
                if v.before is not None and v.change.old_path and is_sized(v.change.old_path)
            }
        )
        for v in frontend:
            findings += size_findings(v, formatted_befores.get(v.change.old_path or ""))
        findings += biome.lint_findings(frontend)
        findings += biome.format_findings(frontend)
    return findings


def _touches(v: Version, in_scope: Callable[[str], bool]) -> bool:
    old_path = v.change.old_path
    return in_scope(v.change.path) or (old_path is not None and in_scope(old_path))


def load_versions(base_sha: str, root: Path = ROOT) -> list[Version]:
    """Read the before and after text of every changed file in scope."""
    versions = []
    for c in changes(base_sha, root):
        paths = [c.path] + ([c.old_path] if c.old_path else [])
        if not any(is_sized(p) or biome.is_frontend(p) for p in paths):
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
    parser.add_argument(
        "--part",
        choices=PARTS,
        default="all",
        help="python needs ruff, frontend needs Biome (default: all)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    base_sha = merge_base(args.base or "origin/main")
    if base_sha is None:
        if args.base:
            print(f"check_standard: can't find {args.base}.", file=sys.stderr)
            return 2
        print("check_standard: can't find origin/main; nothing to compare against.")
        return 0
    try:
        findings = check(load_versions(base_sha), part=args.part)
    except FileNotFoundError:
        print("check_standard: ruff isn't on PATH; run it through `uv run`.", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"check_standard: {exc}", file=sys.stderr)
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
