"""Tests for scripts/biome.py, which runs Biome for the frontend ratchet checks."""

from __future__ import annotations

import pytest

from scripts import biome
from scripts.changeset import Change
from scripts.check_standard import size_findings
from scripts.ratchet import Version

needs_biome = pytest.mark.skipif(
    biome.binary() is None, reason="Biome isn't installed; run npm ci --prefix frontend"
)

UNFORMATTED = 'import {a} from "x"\nexport const b = a+1\n'
FORMATTED = "import { a } from 'x';\nexport const b = a + 1;\n"


def _modified(path: str, before: str, after: str) -> Version:
    return Version(Change("M", path, path), before, after)


def test_frontend_scope_covers_sources_tests_and_styles() -> None:
    assert biome.is_frontend("frontend/src/routes/work.tsx")
    assert biome.is_frontend("frontend/src/lib/data/cache.test.ts")
    assert biome.is_frontend("frontend/src/styles/global.css")
    assert biome.is_frontend("frontend/tests/setup.ts")
    assert not biome.is_frontend("frontend/src/routeTree.gen.ts")
    assert not biome.is_frontend("frontend/src/lib/data/schema.d.ts")
    assert not biome.is_frontend("frontend/vite.config.ts")
    assert not biome.is_frontend("src/hachi/core/loop.py")


@needs_biome
def test_format_text_uses_the_project_settings() -> None:
    assert biome.format_text(UNFORMATTED, "frontend/src/a.ts") == FORMATTED


@needs_biome
def test_lint_counts_findings_per_rule() -> None:
    counts = biome.lint_counts(
        {
            "frontend/src/a.ts": "export function f(x: any) {\n  return x;\n}\n",
            "frontend/src/b.ts": "export const c = 1;\n",
        }
    )
    assert counts == {"frontend/src/a.ts": {"suspicious/noExplicitAny": 1}}


@needs_biome
def test_new_lint_finding_fails_and_an_existing_one_passes() -> None:
    clean = "export function f(x: number) {\n  return x;\n}\n"
    loose = "export function f(x: any) {\n  return x;\n}\n"
    added = biome.lint_findings([_modified("frontend/src/a.ts", clean, loose)])
    assert [f.rule for f in added] == ["lint"]
    assert "noExplicitAny" in added[0].message
    assert biome.lint_findings([_modified("frontend/src/a.ts", loose, loose + "\n")]) == []


@needs_biome
def test_unformatted_frontend_file_fails() -> None:
    assert [
        f.rule for f in biome.format_findings([_modified("frontend/src/a.ts", "", UNFORMATTED)])
    ] == ["format"]
    assert biome.format_findings([_modified("frontend/src/a.ts", "", FORMATTED)]) == []
    crlf = FORMATTED.replace("\n", "\r\n")
    assert biome.format_findings([_modified("frontend/src/a.ts", "", crlf)]) == []


@needs_biome
def test_formatting_an_over_limit_frontend_file_is_not_growth() -> None:
    before = "".join(f'export const v{i} = {{a:{i},b:"{i}"}}\n' for i in range(700))
    after = biome.format_text(before, "frontend/src/big.ts")
    assert after is not None
    assert size_findings(_modified("frontend/src/big.ts", before, after)) == []


def test_formatting_an_over_limit_python_file_is_not_growth() -> None:
    call = "result = compute(" + ", ".join(f"argument_{i}" for i in range(12)) + ")\n"
    before = call * 700
    after = (
        "result = compute(\n" + "".join(f"    argument_{i},\n" for i in range(12)) + ")\n"
    ) * 700
    assert size_findings(_modified("src/hachi/core/big.py", before, after)) == []
