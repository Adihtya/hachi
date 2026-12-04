"""Tests for the bug bank parser in .claude/hooks/session_start.py.

The hook adds the top bug bank rules to every new Claude Code session, so it has to read
both the original entry format and the one docs/style-guide.md asks for.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

HOOKS = Path(__file__).resolve().parents[1] / ".claude" / "hooks"


def _load_hook() -> ModuleType:
    sys.path.insert(0, str(HOOKS))
    try:
        spec = importlib.util.spec_from_file_location(
            "session_start_hook", HOOKS / "session_start.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(HOOKS))


hook = _load_hook()

# prose: off
# The original format, kept here on purpose.
OLD_FORMAT = """\
### BB-1 \u2014 Windows shim fails

- **Symptom:** it fails.
- **Avoid:** use `python -m pytest`, or
  the uv fallback.
- **Locked by:** nothing.
"""
# prose: on

NEW_FORMAT = """\
### BB-2: Dotenv loads too early

- Symptom: keys are missing.
- Avoid: load `.env` at the CLI edge only.
  Core code reads credentials when it needs them.
- Locked by: `tests/test_dotenv.py`.
"""


def _avoids(tmp_path: Path, text: str) -> list[str]:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "bug-bank.md").write_text(text, encoding="utf-8")
    return hook._top_avoids(tmp_path)


def test_reads_the_original_format(tmp_path: Path) -> None:
    assert _avoids(tmp_path, OLD_FORMAT) == [
        "BB-1 Windows shim fails \u2192 use `python -m pytest`, or the uv fallback."
    ]


def test_reads_the_style_guide_format(tmp_path: Path) -> None:
    assert _avoids(tmp_path, NEW_FORMAT) == [
        "BB-2 Dotenv loads too early \u2192 load `.env` at the CLI edge only. "
        "Core code reads credentials when it needs them."
    ]


def test_reads_a_mix_of_both_formats_in_order(tmp_path: Path) -> None:
    found = _avoids(tmp_path, OLD_FORMAT + "\n" + NEW_FORMAT)
    assert [line.split()[0] for line in found] == ["BB-1", "BB-2"]


def test_reads_the_real_bug_bank() -> None:
    root = Path(__file__).resolve().parents[1]
    found = hook._top_avoids(root)
    assert len(found) == 8
    assert all(line.startswith("BB-") for line in found)


def test_context_points_to_the_code_standard_and_its_check() -> None:
    text = "\n".join(hook._context_lines("feature", 2, []))
    assert "docs/engineering/README.md" in text
    assert "scripts/check_standard.py" in text
    assert "feature" in text
    assert "2 uncommitted file(s)" in text
