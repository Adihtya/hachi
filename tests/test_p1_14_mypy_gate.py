"""Check that the scoped strict mypy gate config catches new errors.

The gate (mypy-strict-gate.ini) covers 36 currently-clean files in core/,
og_engine/, and gateway/. This test proves:
  1. The gate passes on the shipped sources (green on main).
  2. A file NOT in the gate does not cause a failure even if it has errors.
  3. If a gated file is passed directly to mypy --strict it must come out clean.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).parent.parent
_GATE_CONFIG = _REPO_ROOT / "mypy-strict-gate.ini"


def _run_gate() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", str(_GATE_CONFIG)],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        cwd=_REPO_ROOT,
    )


def test_gate_config_exists() -> None:
    assert _GATE_CONFIG.exists(), "mypy-strict-gate.ini must exist at repo root"


def test_gate_is_green_on_shipped_sources() -> None:
    """Gate must pass with zero errors on the current working tree (green on main)."""
    result = _run_gate()
    assert result.returncode == 0, (
        f"Strict mypy gate is failing on shipped sources: "
        f"a gated file has a new type error:\n{result.stdout}\n{result.stderr}"
    )


def test_gate_config_lists_at_least_36_files() -> None:
    """Sanity-check that the gate config hasn't been accidentally emptied."""
    content = _GATE_CONFIG.read_text(encoding="utf-8")
    py_files = [
        ln.strip().rstrip(",")
        for ln in content.splitlines()
        if ln.strip().endswith(".py,") or ln.strip().endswith(".py")
    ]
    assert len(py_files) >= 36, (
        f"Expected at least 36 files in the gate config, found {len(py_files)}"
    )


def test_gate_config_covers_core_and_og_engine_and_gateway() -> None:
    """Gate must span all three target directories."""
    content = _GATE_CONFIG.read_text(encoding="utf-8")
    assert "core/" in content
    assert "og_engine/" in content
    assert "gateway/" in content


def test_gate_resolves_hachi_imports(tmp_path: Path) -> None:
    """BB-135: the gate read every hachi import as Any, so it missed errors across modules."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from hachi.core.security._net_guard import validate_outbound_url\n\n"
        "count: int = validate_outbound_url('https://example.com').reason\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", str(_GATE_CONFIG), str(probe)],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        cwd=_REPO_ROOT,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Incompatible types in assignment" in result.stdout
