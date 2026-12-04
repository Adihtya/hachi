"""Run Biome, the web UI's formatter and linter, on text that isn't on disk.

The ratchet checks compare each changed frontend file with its version at the merge
base, so they lint and format text read from git as well as files in the working
tree. The texts go into a temporary workspace with the project's `biome.json`, and
Biome runs once per batch instead of once per file. Biome comes from
`frontend/node_modules`, so these helpers need `npm ci --prefix frontend` first.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from scripts.ratchet import Finding, Version, compare_counts

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PREFIX = "frontend/"
GENERATED = frozenset({"frontend/src/routeTree.gen.ts", "frontend/src/lib/data/schema.d.ts"})


def is_frontend(path: str) -> bool:
    """Return True for web UI source files that Biome formats and lints."""
    p = PurePosixPath(path)
    return (
        path.startswith(("frontend/src/", "frontend/tests/"))
        and p.suffix in {".ts", ".tsx", ".css"}
        and path not in GENERATED
    )


def binary(frontend: Path = FRONTEND) -> str | None:
    """Return the installed Biome executable, or None if it isn't installed.

    Prefers the native binary from Biome's platform package. On Windows the
    `node_modules/.bin` shim is a `.cmd` file that runs through cmd.exe, which
    misreads characters such as `&` in arguments.
    """
    packages = frontend / "node_modules" / "@biomejs"
    for exe in sorted(packages.glob("cli-*/biome*")):
        if exe.is_file() and exe.suffix in {"", ".exe"}:
            return str(exe)
    return shutil.which("biome", path=str(frontend / "node_modules" / ".bin"))


@contextmanager
def _workspace(files: dict[str, str], frontend: Path) -> Iterator[tuple[str, Path]]:
    """Write ``files`` into a temporary folder with the project's Biome settings."""
    biome = binary(frontend)
    if biome is None:
        raise RuntimeError("Biome isn't installed; run `npm ci --prefix frontend`.")
    config = json.loads((frontend / "biome.json").read_text(encoding="utf-8"))
    config.pop("$schema", None)
    config["vcs"] = {"enabled": False}
    config["files"] = {"includes": ["**"]}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "biome.json").write_text(json.dumps(config), encoding="utf-8")
        for path, text in files.items():
            target = root / path.removeprefix(PREFIX)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        yield biome, root


def format_texts(files: dict[str, str], frontend: Path = FRONTEND) -> dict[str, str]:
    """Return each text as Biome formats it, keyed by its repo path.

    A text that Biome can't parse comes back unchanged.

    Raises:
        RuntimeError: If Biome isn't installed.
    """
    if not files:
        return {}
    with _workspace(files, frontend) as (biome, root):
        subprocess.run([biome, "format", "--write", "."], cwd=root, capture_output=True)
        return {
            path: (root / path.removeprefix(PREFIX)).read_bytes().decode("utf-8") for path in files
        }


def lint_counts(files: dict[str, str], frontend: Path = FRONTEND) -> dict[str, Counter[str]]:
    """Lint the given texts with the project's Biome rules and count findings per rule.

    Args:
        files: Repo-relative paths under `frontend/`, mapped to the text to lint.
        frontend: The frontend folder, which holds `biome.json` and Biome itself.

    Returns:
        The findings per rule for each path. Paths without findings are left out.

    Raises:
        RuntimeError: If Biome isn't installed or fails to run.
    """
    if not files:
        return {}
    with _workspace(files, frontend) as (biome, root):
        proc = subprocess.run(
            [biome, "lint", "--reporter=json", "--max-diagnostics=none", "."],
            cwd=root,
            capture_output=True,
        )
    out = proc.stdout.decode("utf-8", errors="replace")
    start = out.find("{")
    if proc.returncode not in (0, 1) or start < 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace").strip())
    counts: dict[str, Counter[str]] = {}
    for d in json.loads(out[start:]).get("diagnostics", []):
        path = PREFIX + str(d["location"]["path"]).replace("\\", "/")
        if path == PREFIX + "biome.json":
            continue
        rule = str(d["category"]).removeprefix("lint/")
        counts.setdefault(path, Counter())[rule] += 1
    return counts


def lint_findings(versions: list[Version]) -> list[Finding]:
    """Check that the change adds no Biome lint findings to the frontend files."""
    befores = {
        v.change.old_path: v.before
        for v in versions
        if v.before is not None and v.change.old_path and is_frontend(v.change.old_path)
    }
    afters = {
        v.change.path: v.after
        for v in versions
        if v.after is not None and is_frontend(v.change.path)
    }
    old, new = lint_counts(befores), lint_counts(afters)
    pairs = []
    for v in versions:
        old_path = v.change.old_path
        before = old.get(old_path, Counter()) if old_path in befores else Counter()
        after = new.get(v.change.path, Counter()) if v.change.path in afters else Counter()
        pairs.append((v.change.path, before, after))
    return compare_counts(pairs, "lint", describe_lint)


def describe_lint(rule: str, extra: int) -> str:
    """Describe new findings for one Biome rule."""
    return f"{extra} new {rule} finding(s). Run `npm run --prefix frontend lint` to see them."


def format_findings(versions: list[Version]) -> list[Finding]:
    """Check that changed frontend files are formatted as Biome writes them."""
    afters = {
        v.change.path: v.after.replace("\r\n", "\n")
        for v in versions
        if v.after is not None and is_frontend(v.change.path)
    }
    want = format_texts(afters)
    return [
        Finding(path, "format", "isn't formatted. Run `npm run --prefix frontend format`.")
        for path, text in afters.items()
        if path in want and want[path] != text
    ]
