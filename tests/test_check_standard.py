"""Tests for scripts/check_standard.py, the code standard's ratchet check."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.changeset import Change
from scripts.check_standard import (
    SIZE_ALLOWANCE,
    SIZE_LIMIT,
    check,
    complexity_findings,
    counted_findings,
    describe_env,
    describe_rule,
    env_counts,
    env_reads,
    is_sized,
    load_versions,
    qualnames,
    rule_counts,
    size_findings,
    strict_findings,
)
from scripts.ratchet import Version, count_lines


def _lines(n: int) -> str:
    return "".join(f"x{i} = {i}\n" for i in range(n))


def _modified(path: str, before: str, after: str) -> Version:
    return Version(Change("M", path, path), before, after)


def _added(path: str, after: str) -> Version:
    return Version(Change("A", path, None), None, after)


def _deleted(path: str, before: str) -> Version:
    return Version(Change("D", path, path), before, None)


def _rules(findings: list[object]) -> list[str]:
    return [str(f).split(": ")[1] for f in findings]


# Scope


def test_size_limit_covers_package_python_and_frontend_source() -> None:
    assert is_sized("src/hachi/core/agent/_loop.py")
    assert is_sized("frontend/src/routes/work.tsx")
    assert is_sized("frontend/src/lib/data/client.ts")
    assert not is_sized("frontend/src/lib/data/schema.d.ts")
    assert not is_sized("frontend/src/routeTree.gen.ts")
    assert not is_sized("frontend/src/lib/data/cache.test.ts")
    assert not is_sized("tests/test_loop.py")
    assert not is_sized("scripts/preflight.py")


# Size


def test_new_file_over_the_limit_fails() -> None:
    assert _rules(size_findings(_added("src/hachi/a.py", _lines(SIZE_LIMIT + 1)))) == ["size"]
    assert size_findings(_added("src/hachi/a.py", _lines(SIZE_LIMIT))) == []


def test_file_under_the_limit_must_stay_under_it() -> None:
    v = _modified("src/hachi/a.py", _lines(SIZE_LIMIT - 5), _lines(SIZE_LIMIT + 1))
    assert _rules(size_findings(v)) == ["size"]


def test_file_over_the_limit_may_grow_by_the_allowance_only() -> None:
    before = _lines(900)
    assert size_findings(_modified("src/hachi/a.py", before, _lines(900 + SIZE_ALLOWANCE))) == []
    grown = _modified("src/hachi/a.py", before, _lines(900 + SIZE_ALLOWANCE + 1))
    assert _rules(size_findings(grown)) == ["size"]


def test_renamed_file_keeps_its_size_from_the_old_path() -> None:
    v = Version(Change("R", "src/hachi/new.py", "src/hachi/old.py"), _lines(900), _lines(900))
    assert size_findings(v) == []


# Complexity

SIX_ARGS = "def wide(a, b, c, d, e, f):\n    return a\n"
LONG = "def long() -> None:\n" + "".join(f"    v{i} = {i}\n" for i in range(55))
LONGER = "def long() -> None:\n" + "".join(f"    v{i} = {i}\n" for i in range(55 + 11))


def test_qualnames_include_classes() -> None:
    names = qualnames("class Box:\n    def size(self) -> int:\n        return 1\n")
    assert names == {2: "Box.size"}


def test_new_function_over_a_limit_fails() -> None:
    findings = complexity_findings([_added("src/hachi/a.py", SIX_ARGS)])
    assert _rules(findings) == ["complexity"]
    assert "PLR0913" in str(findings[0])
    assert "`wide`" in str(findings[0])


def test_unchanged_function_over_a_limit_passes() -> None:
    assert (
        complexity_findings([_modified("src/hachi/a.py", SIX_ARGS, SIX_ARGS + "\nX = 1\n")]) == []
    )


def test_function_moved_to_a_new_file_keeps_its_finding() -> None:
    versions = [_deleted("src/hachi/a.py", SIX_ARGS), _added("src/hachi/b.py", SIX_ARGS)]
    assert complexity_findings(versions) == []


def _in_class(name: str, source: str) -> str:
    return f"class {name}:\n" + "".join(f"    {line}\n" for line in source.splitlines())


WIDE_METHOD = "def wide(self, a, b, c, d, e, f):\n    return a\n"


def test_method_moved_to_another_class_in_a_new_file_keeps_its_finding() -> None:
    # BB-167: splitting a class into mixins changes each method's qualified name
    # (Runtime.wide becomes Mixin.wide), so the ratchet read the move as a new finding.
    versions = [
        _modified("src/hachi/a.py", _in_class("Runtime", WIDE_METHOD), "X = 1\n"),
        _added("src/hachi/b.py", _in_class("Mixin", WIDE_METHOD)),
    ]

    assert complexity_findings(versions) == []


def test_a_method_name_that_left_twice_does_not_hide_a_new_finding() -> None:
    plain = "def wide(self, a):\n    return a\n"
    before = _in_class("One", WIDE_METHOD) + "\n\n" + _in_class("Two", plain)
    versions = [
        _modified("src/hachi/a.py", before, "X = 1\n"),
        _added("src/hachi/b.py", _in_class("Three", WIDE_METHOD)),
    ]

    findings = complexity_findings(versions)

    assert len(findings) == 1
    assert "Three.wide" in str(findings[0])


def test_over_limit_function_may_gain_statements_within_the_allowance() -> None:
    within = "def long() -> None:\n" + "".join(f"    v{i} = {i}\n" for i in range(65))
    assert complexity_findings([_modified("src/hachi/a.py", LONG, within)]) == []
    assert _rules(complexity_findings([_modified("src/hachi/a.py", LONG, LONGER)])) == [
        "complexity"
    ]


# Ruff rule groups


def test_new_print_in_the_engine_is_a_new_finding() -> None:
    before = "def f() -> None:\n    return None\n"
    after = "def f() -> None:\n    print('hi')\n"
    findings = counted_findings(
        [_modified("src/hachi/core/a.py", before, after)], "ruff", rule_counts, describe_rule
    )
    assert len(findings) == 1
    assert "T201" in str(findings[0])


def test_print_in_the_cli_is_allowed() -> None:
    after = "def f() -> None:\n    print('hi')\n"
    assert rule_counts(after, "src/hachi/cli/a.py")["T201"] == 0


def test_findings_that_move_with_code_still_count_as_existing() -> None:
    code = "def f() -> None:\n    print('hi')\n"
    versions = [_deleted("src/hachi/core/a.py", code), _added("src/hachi/core/b.py", code)]
    assert counted_findings(versions, "ruff", rule_counts, describe_rule) == []


def test_a_moved_module_does_not_turn_an_import_used_for_typing_into_a_new_finding() -> None:
    # BB-164: ruff calls a typing-only import TC002 (third-party) when its module
    # doesn't resolve, as the old path of a moved module doesn't, and TC001 when it does.
    body = "\n\ndef f(e: HachiError) -> None:\n    return None\n"
    before = "from __future__ import annotations\n\nfrom hachi.core.moved_away import HachiError\n"
    after = "from __future__ import annotations\n\nfrom hachi.core.errors import HachiError\n"
    versions = [_modified("src/hachi/core/a.py", before + body, after + body)]

    assert counted_findings(versions, "ruff", rule_counts, describe_rule) == []


def test_a_new_import_used_only_for_typing_is_still_a_new_finding() -> None:
    body = "\n\ndef f(e: HachiError) -> None:\n    return None\n"
    before = "from __future__ import annotations\n" + body.replace("HachiError", "object")
    after = (
        "from __future__ import annotations\n\nfrom hachi.core.errors import HachiError\n" + body
    )
    versions = [_modified("src/hachi/core/a.py", before, after)]

    findings = counted_findings(versions, "ruff", rule_counts, describe_rule)

    assert len(findings) == 1
    assert "TC001" in str(findings[0])


def test_moving_a_module_to_a_private_name_does_not_make_its_findings_new() -> None:
    # BB-166: ruff calls a missing return annotation ANN201 in a public module and
    # ANN202 in a private one (`_loop.py`), so a move flipped the code of a finding.
    code = "class Registry:\n    def register(self, name: str):\n        return name\n"
    versions = [
        Version(Change("R", "src/hachi/core/agent/_loop.py", "src/hachi/core/loop.py"), code, code)
    ]

    assert counted_findings(versions, "ruff", rule_counts, describe_rule) == []


def test_a_new_function_without_a_return_annotation_is_still_a_new_finding() -> None:
    before = "def f(x: int) -> int:\n    return x\n"
    after = before + "\n\ndef g(x: int):\n    return x\n"
    versions = [_modified("src/hachi/core/agent/_loop.py", before, after)]

    findings = counted_findings(versions, "ruff", rule_counts, describe_rule)

    assert len(findings) == 1
    assert "ANN20" in str(findings[0])


def test_pragma_comments_are_not_commented_out_code() -> None:
    source = "# prose: off\nTEXT = 'x'\n# prose: on\n"
    assert rule_counts(source, "src/hachi/core/a.py")["ERA001"] == 0


# Environment reads


def test_env_reads_count_every_form() -> None:
    source = (
        "import os\n"
        "import os as o\n"
        "from os import environ, getenv\n"
        "a = os.environ['A']\n"
        "b = os.getenv('B')\n"
        "c = o.environ.get('C')\n"
        "d = environ['D']\n"
        "e = getenv('E')\n"
    )
    assert env_reads(source) == 5


def test_env_reads_skip_lines_with_the_pragma() -> None:
    source = "import os\nenv = dict(os.environ)  # standard: ignore[env] child process\n"
    assert env_reads(source) == 0


def test_new_env_read_outside_the_settings_layer_fails() -> None:
    before = "import os\n"
    after = "import os\nKEY = os.environ.get('KEY')\n"
    findings = counted_findings(
        [_modified("src/hachi/core/a.py", before, after)], "env", env_counts, describe_env
    )
    assert _rules(findings) == ["env"]
    allowed = _modified("src/hachi/core/config/_loader.py", before, after)
    assert counted_findings([allowed], "env", env_counts, describe_env) == []


# Strict typing


def test_touched_file_must_be_in_the_strict_gate() -> None:
    v = _modified("src/hachi/core/a.py", "X = 1\n", "X = 2\n")
    assert _rules(strict_findings([v], gate=set())) == ["strict-typing"]
    assert strict_findings([v], gate={"src/hachi/core/a.py"}) == []


def test_import_only_and_oversized_files_are_not_held_to_the_strict_gate() -> None:
    imports = _modified("src/hachi/core/a.py", "import os\nX = 1\n", "import sys\nX = 1\n")
    big = _modified("src/hachi/core/b.py", _lines(700), _lines(701))
    assert strict_findings([imports, big], gate=set()) == []


# End to end


def test_check_reads_a_real_change(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "mypy-strict-gate.ini").write_text(
        "[mypy]\nfiles =\n    src/hachi/core/typed.py,\n", encoding="utf-8"
    )
    pkg = tmp_path / "src" / "hachi" / "core"
    pkg.mkdir(parents=True)
    (pkg / "typed.py").write_text("X = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "chore: start")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()

    (pkg / "typed.py").write_text("X = 2\n", encoding="utf-8")
    (pkg / "untyped.py").write_text("Y = 1\n", encoding="utf-8")
    git("add", ".")

    findings = check(load_versions(base, tmp_path), tmp_path)
    assert [str(f) for f in findings] == [
        "src/hachi/core/untyped.py: strict-typing: isn't in mypy-strict-gate.ini. "
        "Make it pass strict mypy and add it to the list (docs/engineering/python.md)."
    ]


# Regressions found in review


def test_noqa_for_a_rule_the_ratchet_does_not_run_is_not_a_finding() -> None:
    header = "from fastapi import Depends\n\n\n"
    source = header + "def f(x: int = Depends(int)) -> int:  # noqa: B008\n    return x\n"
    assert rule_counts(source, "src/hachi/core/a.py")["RUF100"] == 0


def test_same_function_name_in_another_file_does_not_hide_a_new_finding() -> None:
    nested = "".join(f"    if x == {i}:\n        return {i}\n" for i in range(12))
    old_main = "def main(x: int) -> int:\n" + nested + "    return -1\n"
    new_main = "def main(x: int) -> int:\n" + nested + "    return -1\n"
    versions = [
        _modified("src/hachi/core/a.py", old_main, old_main + "\nX = 1\n"),
        _modified("src/hachi/core/b.py", "Y = 1\n", "Y = 1\n\n\n" + new_main),
    ]
    paths = {str(f).split(": ")[0] for f in complexity_findings(versions)}
    assert paths == {"src/hachi/core/b.py"}


def test_renames_across_the_scope_boundary_use_the_in_scope_path() -> None:
    out_of_scope = Version(
        Change("R", "tests/helpers.py", "src/hachi/core/helpers.py"), _lines(500), _lines(650)
    )
    assert size_findings(out_of_scope) == []
    into_scope = Version(
        Change("R", "src/hachi/core/big.py", "tools/big.py"), _lines(900), _lines(900)
    )
    assert _rules(size_findings(into_scope)) == ["size"]
    small = Version(Change("R", "src/hachi/core/small.py", "tools/small.py"), "X = 1\n", "X = 1\n")
    assert _rules(strict_findings([small], gate=set())) == ["strict-typing"]


def test_form_feed_is_not_a_line_end() -> None:
    assert count_lines("a = 1\n\x0c\nb = 2\n") == 3
    assert count_lines("a = 1\r\nb = 2") == 2


def test_route_labels_are_not_commented_out_code() -> None:
    source = "# POST /sessions/{session_id}/cancel\nX = 1\n"
    assert rule_counts(source, "src/hachi/gateway/a.py")["ERA001"] == 0


def test_docstrings_and_comments_added_to_an_over_limit_file_are_not_growth() -> None:
    """A change must fix the docstrings of a file it touches, which adds lines."""
    before = "".join(f"class M{i}:\n    x: int = {i}\n\n\n" for i in range(200))
    after = "".join(
        f'class M{i}:\n    """Model {i}."""\n\n    # Why: an example.\n    x: int = {i}\n\n\n'
        for i in range(200)
    )
    assert size_findings(_modified("src/hachi/core/a.py", before, after)) == []
