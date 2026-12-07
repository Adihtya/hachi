"""Tests for scripts/biome.py, which runs Biome for the frontend ratchet checks."""

from __future__ import annotations

import pytest

from scripts import biome
from scripts.changeset import Change
from scripts.check_standard import check
from scripts.ratchet import Finding, Version

needs_biome = pytest.mark.skipif(
    biome.binary() is None, reason="Biome isn't installed; run npm ci --prefix frontend"
)

UNFORMATTED = 'import {a} from "x"\nexport const b = a+1\n'
FORMATTED = "import { a } from 'x';\nexport const b = a + 1;\n"


def _modified(path: str, before: str, after: str) -> Version:
    return Version(Change("M", path, path), before, after)


def _size(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.rule == "size"]


def test_frontend_scope_covers_sources_tests_and_styles() -> None:
    assert biome.is_frontend("frontend/src/routes/work.tsx")
    assert biome.is_frontend("frontend/src/lib/data/cache.test.ts")
    assert biome.is_frontend("frontend/src/styles/global.css")
    assert biome.is_frontend("frontend/tests/setup.ts")
    assert not biome.is_frontend("frontend/src/routeTree.gen.ts")
    assert not biome.is_frontend("frontend/src/lib/data/schema.d.ts")
    assert not biome.is_frontend("frontend/vite.config.ts")
    assert not biome.is_frontend("src/hachi/core/agent/_loop.py")


@needs_biome
def test_format_text_uses_the_project_settings() -> None:
    assert biome.format_texts({"frontend/src/a.ts": UNFORMATTED}) == {
        "frontend/src/a.ts": FORMATTED
    }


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
    after = biome.format_texts({"frontend/src/big.ts": before})["frontend/src/big.ts"]
    assert _size(check([_modified("frontend/src/big.ts", before, after)], part="frontend")) == []


def test_formatting_an_over_limit_python_file_is_not_growth() -> None:
    call = "result = compute(" + ", ".join(f"argument_{i}" for i in range(12)) + ")\n"
    before = call * 700
    after = (
        "result = compute(\n" + "".join(f"    argument_{i},\n" for i in range(12)) + ")\n"
    ) * 700
    assert _size(check([_modified("src/hachi/core/big.py", before, after)], part="python")) == []


# Regressions found in review


@needs_biome
def test_react_and_test_rules_count_in_the_ratchet() -> None:
    component = (
        "import { useEffect } from 'react';\n\n"
        "export function List({ items, a }: { items: string[]; a: number }) {\n"
        "  useEffect(() => {\n    console.log(a);\n  }, []);\n"
        "  return items.map((item, i) => <li key={i}>{item}</li>);\n}\n"
    )
    counts = biome.lint_counts({"frontend/src/List.tsx": component})["frontend/src/List.tsx"]
    assert counts["correctness/useExhaustiveDependencies"] == 1
    assert counts["suspicious/noArrayIndexKey"] == 1


@needs_biome
def test_format_texts_formats_many_files_at_once() -> None:
    result = biome.format_texts(
        {"frontend/src/a.ts": UNFORMATTED, "frontend/src/b.css": "a{color:red}\n"}
    )
    assert result["frontend/src/a.ts"] == FORMATTED
    assert result["frontend/src/b.css"] == "a {\n  color: red;\n}\n"


def test_formatting_that_shrinks_an_over_limit_python_file_keeps_the_allowance() -> None:
    spread = "print(\n    1,\n    2\n)\n"  # ruff joins this onto one line
    before = "".join(f"v{i} = {i}\n" for i in range(590)) + spread * 4
    after = before + "z = 3\n"
    assert _size(check([_modified("src/hachi/core/big.py", before, after)], part="python")) == []
