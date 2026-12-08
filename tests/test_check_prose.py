"""Tests for scripts/check_prose.py, the writing style check."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from scripts import check_prose as cp

RULES = cp.load_rules()
ROOT = Path(__file__).resolve().parents[1]

# prose: off
# The fixtures below break the rules on purpose.
EM = "\u2014"
EN = "\u2013"


def _check(tmp_path: Path, name: str, text: str, extra: tuple[str, ...] = ()) -> list[cp.Finding]:
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    for rel in extra:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    ctx = cp.make_context(RULES, [name, *extra], root=tmp_path)
    return cp.check_file(name, ctx, root=tmp_path)


def _rules(findings: list[cp.Finding]) -> list[str]:
    return [f.rule for f in findings]


# Text rules


def test_em_dash_is_flagged_in_prose_and_code_blocks(tmp_path: Path) -> None:
    text = f"One {EM} two.\n\n```\nthree {EM} four\n```\n"
    assert _rules(_check(tmp_path, "a.md", text)) == ["em-dash", "em-dash"]


def test_spaced_en_dash_is_flagged_but_ranges_are_not(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", f"One {EN} two.\n")) == ["en-dash"]
    assert _check(tmp_path, "b.md", f"Pages 2{EN}3 cover it.\n") == []


@pytest.mark.parametrize(
    ("word", "rule"),
    [
        ("robust", "hype"),
        ("leveraging", "hype"),
        ("Honestly", "filler"),
        ("genuinely", "filler"),
        ("moat", "jargon"),
        ("load-bearing", "jargon"),
        ("structurally impossible", "drama"),
        ("not just", "drama"),
        ("behaviour", "spelling"),
        ("initialise", "spelling"),
        ("analysed", "spelling"),
    ],
)
def test_banned_phrases(tmp_path: Path, word: str, rule: str) -> None:
    assert _rules(_check(tmp_path, "a.md", f"It is {word} here.\n")) == [rule]


@pytest.mark.parametrize("word", ["behavior", "initialize", "analyses", "license"])
def test_allowed_words_pass(tmp_path: Path, word: str) -> None:
    assert _check(tmp_path, "a.md", f"It is {word} here.\n") == []


def test_words_inside_urls_and_inline_code_are_ignored(tmp_path: Path) -> None:
    text = "See [docs](https://example.com/robust-guide) and `honest_count`.\n"
    assert _check(tmp_path, "a.md", text) == []


def test_tracking_ids(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "Fixed in ADV-023.\n")) == ["tracking-id"]
    assert _rules(_check(tmp_path, "b.md", "See AUDIT P1-1.\n")) == ["tracking-id"]
    assert _check(tmp_path, "c.md", "See BB-114 and ADR 0003.\n") == []


def test_garbled_encoding_is_flagged_everywhere(tmp_path: Path) -> None:
    garbled = "Saving" + chr(0xE2) + chr(0x20AC) + chr(0xA6)
    newline = chr(10)
    assert _rules(_check(tmp_path, "a.md", garbled + newline)) == ["mojibake"]
    assert _rules(_check(tmp_path, "a.tsx", "label = '" + garbled + "'" + newline)) == ["mojibake"]
    assert _check(tmp_path, "b.md", "Saving" + chr(0x2026) + newline) == []


def _garble(text: str) -> str:
    """Return the text as it reads after UTF-8 bytes are decoded as Windows-1252."""
    return "".join(bytes([b]).decode("cp1252", errors="ignore") or chr(b) for b in text.encode())


@pytest.mark.parametrize(
    "char",
    [chr(0x2192), chr(0x2500), chr(0x2713), chr(0x2026), chr(0xC9)],
    ids=["arrow", "box-line", "check-mark", "ellipsis", "e-acute-capital"],
)
def test_garbled_character_from_any_unicode_block_is_flagged(tmp_path: Path, char: str) -> None:
    newline = chr(10)
    assert _rules(_check(tmp_path, "a.py", "LABEL = 'a " + _garble(char) + " b'" + newline)) == [
        "mojibake"
    ]
    assert _check(tmp_path, "b.py", "LABEL = 'a " + char + " b'" + newline) == []


def test_stdin_is_read_as_utf8_whatever_the_console_encoding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "An " + chr(0xC9) + "clair from the caf" + chr(0xE9) + ", then " + chr(0x2192) + ".\n"
    console = io.TextIOWrapper(io.BytesIO(text.encode()), encoding="cp1252")
    monkeypatch.setattr(sys, "stdin", console)
    assert cp.main(["--stdin"]) == 0, capsys.readouterr().out


def test_line_reference(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "Look at `llm.py:50` first.\n")) == ["line-ref"]


def test_emoji_in_markdown(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "Done \u2705\n")) == ["emoji"]


# Python files


def test_python_checks_comments_and_strings_not_identifiers(tmp_path: Path) -> None:
    source = 'robust_parse = 1\n# A robust parser.\nlabel = "Initialise the vault"\n'
    findings = _check(tmp_path, "m.py", source)
    assert [(f.line, f.rule) for f in findings] == [(2, "hype"), (3, "spelling")]


def test_python_emoji_only_in_docstrings_and_comments(tmp_path: Path) -> None:
    source = '"""Module \u2705."""\nICON = "\u2705"\n'
    findings = _check(tmp_path, "m.py", source)
    assert [(f.line, f.rule) for f in findings] == [(1, "emoji")]


def test_python_multiline_string_reports_the_right_line(tmp_path: Path) -> None:
    source = f'def f():\n    """Summary.\n\n    Details {EM} here.\n    """\n'
    assert [(f.line, f.rule) for f in _check(tmp_path, "m.py", source)] == [(4, "em-dash")]


def test_escaped_em_dash_in_source_is_flagged(tmp_path: Path) -> None:
    source = 'LABEL = "Done \\u2014 next"\n'
    assert _rules(_check(tmp_path, "m.py", source)) == ["em-dash"]


def test_python_that_does_not_tokenize_is_checked_line_by_line(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "m.py", f'x = """unterminated {EM}\n')) == ["em-dash"]


# Suppression


def test_ignore_pragma_for_one_line(tmp_path: Path) -> None:
    source = f'SEP = "{EM}"  # prose: ignore[em-dash]\nOTHER = "{EM}"\n'
    assert [f.line for f in _check(tmp_path, "m.py", source)] == [2]


def test_ignore_pragma_for_another_rule_does_not_hide_this_one(tmp_path: Path) -> None:
    source = f'SEP = "{EM}"  # prose: ignore[hype]\n'
    assert _rules(_check(tmp_path, "m.py", source)) == ["em-dash"]


def test_off_and_on_pragmas(tmp_path: Path) -> None:
    text = f"<!-- prose: off -->\nOne {EM} two.\n<!-- prose: on -->\nThree {EM} four.\n"
    assert [f.line for f in _check(tmp_path, "a.md", text)] == [4]


# Dead paths


def test_dead_markdown_link(tmp_path: Path) -> None:
    text = "Read [this](docs/missing.md) and [that](docs/here.md).\n"
    findings = _check(tmp_path, "README.md", text, extra=("docs/here.md",))
    assert [f.message for f in findings] == ["'docs/missing.md' does not exist in the repo"]


def test_link_relative_to_the_file(tmp_path: Path) -> None:
    findings = _check(tmp_path, "docs/a.md", "See [b](b.md#part).\n", extra=("docs/b.md",))
    assert findings == []


def test_links_out_of_the_repo_and_placeholders_are_skipped(tmp_path: Path) -> None:
    text = "Open [issues](../../issues), [x](url), [y](#top), [z](https://a.b/c.md).\n"
    assert _check(tmp_path, "a.md", text) == []


def test_dead_path_in_inline_code(tmp_path: Path) -> None:
    text = "Edit `src/pkg/gone.py` and `src/pkg/here.py`.\n"
    findings = _check(tmp_path, "a.md", text, extra=("src/pkg/here.py",))
    assert [f.message for f in findings] == ["'src/pkg/gone.py' does not exist in the repo"]


def test_dead_path_in_python_comment(tmp_path: Path) -> None:
    source = "# See src/pkg/gone.py for details.\nX = 'src/pkg/gone.py'\n"
    findings = _check(tmp_path, "src/pkg/m.py", source)
    assert [(f.line, f.rule) for f in findings] == [(1, "dead-path")]


def test_gitignored_directory_counts_as_existing_even_when_absent(tmp_path: Path) -> None:
    # CI checks out a clean tree, so build folders such as dist/ don't exist there.
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("dist/" + chr(10), encoding="utf-8")
    text = "Build output goes to `src/dist` and `src/real.py`." + chr(10)
    findings = _check(tmp_path, "a.md", text, extra=("src/real.py",))
    assert findings == []


def test_a_blank_line_in_a_crlf_gitignore_ignores_no_path(tmp_path: Path) -> None:
    """BB-162: on Windows, a blank CRLF line in .gitignore matched every folder path."""
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_bytes(b"dist/\r\n\r\nbuild/\r\n")
    text = "See `src/gone.py` and the output in `src/dist`." + chr(10)
    findings = _check(tmp_path, "a.md", text, extra=("src/real.py",))
    assert [(f.rule, f.message) for f in findings] == [
        ("dead-path", "'src/gone.py' does not exist in the repo")
    ]


# Markdown structure


def test_title_case_heading(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "## Supported Versions\n")) == ["md-heading-case"]


@pytest.mark.parametrize(
    "heading",
    [
        "## Install on Windows",
        "## Use the CLI with GitHub",
        "## Step 1: Fork the repo",
        "## `uv` setup",
        "## Claude Code notes",
        "## 1. Stack",
        "### 11b. Send a WhatsApp message",
        "## 2.3 Data layer",
    ],
)
def test_sentence_case_headings_pass(tmp_path: Path, heading: str) -> None:
    assert _check(tmp_path, "a.md", heading + "\n") == []


def test_horizontal_rule(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "One.\n\n---\n\nTwo.\n")) == ["md-rule"]


def test_front_matter_is_not_a_rule(tmp_path: Path) -> None:
    assert _check(tmp_path, "a.md", "---\nname: x\n---\n\nText.\n") == []


def test_bold_list_lead(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "- **Format**: the file type.\n")) == ["md-bold-lead"]


def test_two_sentences_on_one_line(tmp_path: Path) -> None:
    assert _rules(_check(tmp_path, "a.md", "First one. Second one.\n")) == ["md-one-sentence"]


@pytest.mark.parametrize(
    "line",
    [
        "Use a tool, e.g. Ruff, for this.",
        "1. Fork the repo.",
        "Run `uv sync`, then test.",
        "Version 0.1.0 is next.",
    ],
)
def test_one_sentence_lines_pass(tmp_path: Path, line: str) -> None:
    assert _check(tmp_path, "a.md", line + "\n") == []


def test_wrapped_sentence(tmp_path: Path) -> None:
    text = "This sentence keeps going\nonto the next line.\n"
    assert [(f.line, f.rule) for f in _check(tmp_path, "a.md", text)] == [(1, "md-wrapped")]


def test_sentence_per_line_and_lists_are_not_wrapped(tmp_path: Path) -> None:
    text = "First sentence.\nSecond sentence.\n\nSteps:\n- one\n- two\n"
    assert _check(tmp_path, "a.md", text) == []


def test_lowercase_continuation_is_wrapped_even_after_a_period(tmp_path: Path) -> None:
    text = "The limit is 0.5.\nof the budget, roughly.\n"
    assert _rules(_check(tmp_path, "a.md", text)) == ["md-wrapped"]


def test_badge_lines_are_not_prose(tmp_path: Path) -> None:
    text = "[![A](https://a.io/a.svg)](https://a.io)\n[![B](https://b.io/b.svg)](LICENSE)\n"
    assert _check(tmp_path, "a.md", text, extra=("LICENSE",)) == []


def test_trailing_pragma_comment_does_not_hide_the_period(tmp_path: Path) -> None:
    text = (
        "- First sentence. <!-- prose: ignore[hype] -->" + chr(10) + "  Second sentence." + chr(10)
    )
    assert _check(tmp_path, "a.md", text) == []


def test_hard_line_break_is_allowed(tmp_path: Path) -> None:
    assert _check(tmp_path, "a.md", "Name<br>\nrole\n") == []


# Commit messages


def _commit(text: str) -> list[str]:
    return _rules(cp.check_message(text, RULES, label="msg", commit=True))


def test_good_commit_message() -> None:
    text = "fix(net-guard): reject CGNAT addresses\n\nThe guard let them through.\n"
    assert _commit(text + "\nCo-authored-by: A <a@b.c>\n") == []


@pytest.mark.parametrize(
    "header",
    ["Fixed the guard", "fix: reject CGNAT addresses.", "feat: " + "x" * 80, "feature: add x"],
)
def test_bad_commit_headers(header: str) -> None:
    assert "commit-header" in _commit(header + "\n")


def test_commit_body_follows_the_text_rules() -> None:
    assert _commit(f"docs: fix typo\n\nOne {EM} two.\n") == ["em-dash"]


def test_commit_comments_and_scissors_are_ignored() -> None:
    text = f"docs: fix typo\n# Please enter {EM}\n{cp.SCISSORS}\ndiff {EM}\n"
    assert _commit(text) == []


def test_merge_commits_are_skipped() -> None:
    assert _commit(f"Merge branch 'main' into x {EM}\n") == []


# prose: on

# Configuration and the real repo


def test_scope_excludes_verbatim_and_generated_files() -> None:
    assert cp.in_scope("README.md", RULES)
    assert cp.in_scope("src/hachi/core/agent/_loop.py", RULES)
    assert cp.in_scope("frontend/Dockerfile", RULES)
    assert not cp.in_scope("CODE_OF_CONDUCT.md", RULES)
    assert not cp.in_scope("frontend/src/routeTree.gen.ts", RULES)
    assert not cp.in_scope("src/hachi/default_skills/coder.og", RULES)


def test_every_phrase_has_a_rule_and_a_hint() -> None:
    assert RULES.phrases
    for phrase in RULES.phrases:
        assert phrase.rule in {"hype", "filler", "jargon", "drama", "spelling"}
        assert phrase.hint.strip()


def test_repo_follows_the_style_guide() -> None:
    findings = cp.run(None, cp.make_context(RULES, cp.git_tracked(ROOT), root=ROOT), root=ROOT)
    assert [str(f) for f in findings] == []
