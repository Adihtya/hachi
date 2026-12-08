#!/usr/bin/env python
"""Check text against the Hachi writing style guide (docs/style-guide.md).

Usage:
    uv run python scripts/check_prose.py                  # every tracked file in scope
    uv run python scripts/check_prose.py PATH [PATH ...]  # only these files
    uv run python scripts/check_prose.py --stats          # finding counts per rule
    uv run python scripts/check_prose.py --commit-msg .git/COMMIT_EDITMSG
    echo "text" | uv run python scripts/check_prose.py --stdin
    uv run python scripts/check_prose.py --warn-only      # report, but always exit 0

The word lists, file globs, and heading proper nouns live in scripts/prose_rules.toml.
Python files are checked in their comments and strings only, never in identifiers.

Exit status is 0 when clean, 1 when there are findings, and 2 on a usage error.

To skip a line, put `prose: ignore` (or `prose: ignore[rule-id]`) in a comment on it.
To skip a block, put `prose: off` before it and `prose: on` after it.
Use these for quoted text, test fixtures, and prompts written for a model.
"""

from __future__ import annotations

import argparse
import fnmatch
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
RULES_FILE = Path(__file__).with_name("prose_rules.toml")

EM_DASH = "\u2014"  # prose: ignore[em-dash]
# The same character written as an escape in Python or TypeScript source.
EM_DASH_ESCAPE = "\\u2014"  # prose: ignore[em-dash]
SPACED_EN_DASH = re.compile(" \u2013 ")


def _cp1252_char(byte: int) -> str:
    """Return the character Windows-1252 shows for a byte, keeping the bytes it leaves undefined."""
    try:
        return bytes([byte]).decode("cp1252")
    except UnicodeDecodeError:
        return chr(byte)


# UTF-8 text decoded as Windows-1252, such as an em dash that turned into three characters:
# a lead byte followed by its continuation bytes (0x80 to 0xBF), each shown as a Windows-1252
# character. The last branch catches a garbled punctuation mark whose third byte was lost.
_CONTINUATION = re.escape("".join(_cp1252_char(byte) for byte in range(0x80, 0xC0)))
MOJIBAKE = re.compile(
    f"[\u00c2-\u00df][{_CONTINUATION}]"
    f"|[\u00e0-\u00ef][{_CONTINUATION}]{{2}}"
    f"|[\u00f0-\u00f4][{_CONTINUATION}]{{3}}"
    "|\u00e2\u20ac"
)
EMOJI = re.compile("[\u2600-\u27bf\U0001f000-\U0001faff\ufe0f]")
URL = re.compile(r"(?:https?|mailto):[^\s)>\]\"']+")
INLINE_CODE = re.compile(r"`[^`]*`")
LINE_REF = re.compile(
    r"(?<![\w/.-])[\w./-]+\.(?:py|pyi|ts|tsx|js|md|toml|ya?ml|og|sh|ps1|json)(?::\d+|#L\d+)\b"
)

PRAGMA_IGNORE = re.compile(r"prose:\s*ignore(?:\[([\w\s,-]+)\])?")
PRAGMA_OFF = re.compile(r"prose:\s*off\b")
PRAGMA_ON = re.compile(r"prose:\s*on\b")

LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")
BOLD_LEAD = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(\*\*|__)[^*_]+\1")
BLOCKQUOTE = re.compile(r"^\s*>+\s?")
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
HR = re.compile(r"^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")
LINK_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s+(\S+)")
MD_LINK_TARGET = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_TARGET = re.compile(r"\b(?:src|href)=\"([^\"]+)\"")
SECTION_NUMBER = re.compile(r"(?:§)?\d+(?:\.\d+)*[a-z]?[.):]?")
SENTENCE_BREAK = re.compile(r"[.!?][\"')\]*_]*\s+(?=[\"'(*_\[]*[A-Z])")
COMMIT_HEADER = re.compile(
    r"^(feat|fix|docs|refactor|test|chore|perf|build|ci|style|revert)"
    r"(\([a-z0-9][a-z0-9._/-]*\))?!?: \S.*$"
)
COMMIT_SKIP_PREFIXES = ("Merge ", 'Revert "', "fixup! ", "squash! ", "amend! ")
TRAILER = re.compile(r"^[A-Za-z][A-Za-z-]*: \S")
SCISSORS = "# ------------------------ >8 ------------------------"
COMMIT_HEADER_MAX = 72

FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", None)


IGNORE_MATCH = re.compile(r"^.*?:\d+:(.*)\t")


@dataclass(frozen=True, order=True)
class Finding:
    """One rule violation at one line."""

    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.message}"


@dataclass(frozen=True)
class Phrase:
    """A word or phrase the guide asks writers to avoid."""

    rule: str
    regex: re.Pattern[str]
    hint: str


@dataclass(frozen=True)
class Rules:
    """Everything loaded from prose_rules.toml."""

    include: tuple[str, ...]
    exclude: tuple[str, ...]
    phrases: tuple[Phrase, ...]
    proper_nouns: frozenset[str]
    abbreviations: frozenset[str]
    tracking_id: re.Pattern[str]


@dataclass
class Segment:
    """A piece of text from one source line, tagged with what kind of text it is.

    `kind` is one of: prose, heading, table, html, code (fenced Markdown code),
    comment, docstring, string, line (any line of a plain-text file).
    """

    line: int
    text: str
    kind: str


@dataclass
class Context:
    """Per-run state shared by every file check."""

    rules: Rules
    tracked: frozenset[str] = field(default_factory=frozenset)
    tracked_dirs: frozenset[str] = field(default_factory=frozenset)
    top_dirs: frozenset[str] = field(default_factory=frozenset)
    root: Path = ROOT
    _ignored: dict[str, bool] = field(default_factory=dict)

    def is_ignored(self, rel: str) -> bool:
        """True when .gitignore covers the path, e.g. build output or local config.

        A pattern such as ``dist/`` only matches a directory, and git can't tell that a
        path which doesn't exist is a directory, so the path is also tried with a
        trailing slash. Without that, the answer depends on whether the folder happens
        to exist on this machine.

        Only a match from a pattern with text counts. Git for Windows reads a blank
        line in a ``.gitignore`` checked out with CRLF endings as a pattern that
        matches every folder path, which hid every dead path there (BB-162).
        """
        if rel not in self._ignored:
            self._ignored[rel] = any(
                self._matched_by_a_pattern(candidate) for candidate in (rel, rel.rstrip("/") + "/")
            )
        return self._ignored[rel]

    def _matched_by_a_pattern(self, candidate: str) -> bool:
        result = subprocess.run(
            ["git", "check-ignore", "-v", "--no-index", "--", candidate],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return False
        # Each line is "<source>:<line>:<pattern>\t<path>".
        match = IGNORE_MATCH.match(result.stdout)
        return bool(match and match.group(1).strip())


def load_rules(path: Path = RULES_FILE) -> Rules:
    """Load and compile the rules file."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    phrases = []
    for entry in data.get("phrases", []):
        flags = 0 if entry.get("case_sensitive", False) else re.IGNORECASE
        regex = re.compile(r"(?<![\w])(?:" + entry["pattern"] + r")(?![\w])", flags)
        phrases.append(Phrase(entry["rule"], regex, entry["hint"]))
    return Rules(
        include=tuple(data["files"]["include"]),
        exclude=tuple(data["files"].get("exclude", [])),
        phrases=tuple(phrases),
        proper_nouns=frozenset(data["headings"]["proper_nouns"]),
        abbreviations=frozenset(a.lower() for a in data["sentences"]["abbreviations"]),
        tracking_id=re.compile(data["tracking_ids"]["pattern"]),
    )


def git_tracked(root: Path = ROOT) -> list[str]:
    """Return tracked file paths (POSIX, repo-relative), including staged additions."""
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [p for p in proc.stdout.decode("utf-8").split("\0") if p]


def make_context(rules: Rules, tracked: Iterable[str], root: Path = ROOT) -> Context:
    """Build the lookup sets used by the dead-path rule."""
    files = frozenset(tracked)
    dirs: set[str] = set()
    for f in files:
        parts = PurePosixPath(f).parts
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    top = frozenset(PurePosixPath(f).parts[0] for f in files if "/" in f)
    return Context(rules, files, frozenset(dirs), top, root)


def in_scope(rel: str, rules: Rules) -> bool:
    """Return True when a repo-relative path should be checked."""
    name = PurePosixPath(rel).name
    if not any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in rules.include):
        return False
    return not any(fnmatch.fnmatch(rel, g) for g in rules.exclude)


# Suppression pragmas


def suppressions(lines: list[str]) -> dict[int, frozenset[str] | None]:
    """Map line number to the rules suppressed there (None means every rule)."""
    out: dict[int, frozenset[str] | None] = {}
    off = False
    for n, raw in enumerate(lines, 1):
        if PRAGMA_ON.search(raw):
            off = False
            out[n] = None
            continue
        if off or PRAGMA_OFF.search(raw):
            off = True
            out[n] = None
            continue
        m = PRAGMA_IGNORE.search(raw)
        if m:
            out[n] = frozenset(r.strip() for r in m.group(1).split(",")) if m.group(1) else None
    return out


def suppressed(finding: Finding, table: dict[int, frozenset[str] | None]) -> bool:
    if finding.line not in table:
        return False
    rules = table[finding.line]
    return rules is None or finding.rule in rules


# Splitting files into segments


def markdown_segments(lines: list[str]) -> list[Segment]:
    """Classify each Markdown line. HTML comments and front matter are dropped."""
    segs: list[Segment] = []
    fence: str | None = None
    in_comment = False
    in_front = bool(lines) and lines[0].strip() == "---"
    for n, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if in_front:
            if n > 1 and stripped == "---":
                in_front = False
            continue
        if fence:
            if stripped.startswith(fence) and set(stripped) <= set(fence[0]):
                fence = None
            segs.append(Segment(n, raw, "code"))
            continue
        if in_comment:
            if "-->" in raw:
                in_comment = False
            continue
        if stripped.startswith("<!--"):
            in_comment = "-->" not in stripped
            continue
        m = FENCE.match(raw)
        if m:
            fence = m.group(1)
            segs.append(Segment(n, raw, "code"))
            continue
        if not stripped:
            segs.append(Segment(n, raw, "blank"))
        elif HEADING.match(raw):
            segs.append(Segment(n, raw, "heading"))
        elif stripped.startswith("|"):
            segs.append(Segment(n, raw, "table"))
        elif stripped.startswith("<") and not stripped.startswith("<http"):
            segs.append(Segment(n, raw, "html"))
        elif stripped.startswith(("![", "[![")):  # images and badges
            segs.append(Segment(n, raw, "html"))
        elif HR.match(raw):
            segs.append(Segment(n, raw, "hr"))
        elif LINK_DEF.match(raw):
            segs.append(Segment(n, raw, "linkdef"))
        else:
            segs.append(Segment(n, raw, "prose"))
    return segs


def python_segments(source: str) -> list[Segment] | None:
    """Return comments and strings from Python source, or None if it won't tokenize."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    statement_start = {tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT}
    skip = {tokenize.NL, tokenize.COMMENT}
    segs: list[Segment] = []
    prev: int | None = None
    for i, tok in enumerate(tokens):
        if tok.type == tokenize.COMMENT:
            segs.append(Segment(tok.start[0], tok.string, "comment"))
        elif tok.type == tokenize.STRING or (FSTRING_MIDDLE and tok.type == FSTRING_MIDDLE):
            kind = "string"
            if tok.type == tokenize.STRING and (prev is None or prev in statement_start):
                nxt = next((t for t in tokens[i + 1 :] if t.type not in skip), None)
                if nxt is None or nxt.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                    kind = "docstring"
            for offset, part in enumerate(tok.string.split("\n")):
                segs.append(Segment(tok.start[0] + offset, part, kind))
        if tok.type not in skip:
            prev = tok.type
    return segs


def plain_segments(lines: list[str]) -> list[Segment]:
    return [Segment(n, raw, "line") for n, raw in enumerate(lines, 1)]


# Rules that apply to any text


def _words_view(text: str, markdown: bool) -> str:
    """Text with URLs (and Markdown inline code) blanked out, for word rules."""
    text = URL.sub(" ", text)
    if markdown:
        text = INLINE_CODE.sub(" ", text)
    return text


def text_findings(
    path: str, seg: Segment, rules: Rules, *, markdown: bool, emoji: bool
) -> Iterator[Finding]:
    """Rules shared by every file type: dashes, phrases, ids, line refs, emoji."""
    text = seg.text
    if EM_DASH in text or EM_DASH_ESCAPE in text.lower():
        yield Finding(path, seg.line, "em-dash", "use a period, comma, colon, or parentheses")
    if MOJIBAKE.search(text):
        yield Finding(
            path, seg.line, "mojibake", "garbled text from a wrong encoding; restore the character"
        )
    if seg.kind == "code":
        return
    words = _words_view(text, markdown)
    if SPACED_EN_DASH.search(words):
        yield Finding(path, seg.line, "en-dash", "a spaced en dash is an em dash; rewrite it")
    for phrase in rules.phrases:
        for m in phrase.regex.finditer(words):
            yield Finding(path, seg.line, phrase.rule, f"'{m.group(0)}': {phrase.hint}")
    for m in rules.tracking_id.finditer(words):
        yield Finding(
            path,
            seg.line,
            "tracking-id",
            f"'{m.group(0)}' is an internal id; say the reason in words "
            "(BB-n and ADR ids are fine)",
        )
    for m in LINE_REF.finditer(URL.sub(" ", text)):
        yield Finding(
            path, seg.line, "line-ref", f"'{m.group(0)}': line numbers go stale; name the symbol"
        )
    if emoji and EMOJI.search(words):
        yield Finding(path, seg.line, "emoji", "no emoji in docs, comments, or commit messages")


# Dead paths


def _path_exists(rel: str, ctx: Context) -> bool:
    rel = rel.rstrip("/")
    return rel in ctx.tracked or rel in ctx.tracked_dirs or ctx.is_ignored(rel)


def _looks_like_repo_path(token: str, ctx: Context) -> bool:
    if any(c in token for c in "*<>{}$ \t") or "..." in token:
        return False
    head = token.split("/", 1)[0]
    return "/" in token and head in ctx.top_dirs


def dead_path_findings(path: str, seg: Segment, ctx: Context) -> Iterator[Finding]:
    """Flag repo paths in links, inline code, and comments that don't exist."""
    text = seg.text
    candidates: list[tuple[str, bool]] = []  # (target, relative to this file?)
    if path.endswith(".md"):
        for m in MD_LINK_TARGET.finditer(text):
            candidates.append((m.group(1), True))
        for m in HTML_TARGET.finditer(text):
            candidates.append((m.group(1), True))
        for m in LINK_DEF.finditer(text):
            candidates.append((m.group(1), True))
        for m in INLINE_CODE.finditer(text):
            token = m.group(0).strip("`").strip()
            if _looks_like_repo_path(token, ctx):
                candidates.append((token, False))
    else:
        for token in re.findall(r"[\w.@/-]+", URL.sub(" ", text)):
            token = token.rstrip(".,;:)")
            if _looks_like_repo_path(token, ctx):
                candidates.append((token, False))
    for target, relative in candidates:
        if target.startswith(("http:", "https:", "mailto:", "#", "data:")) or ":" in target:
            continue
        target = unquote(target.split("#", 1)[0].split("?", 1)[0])
        if not target or ("/" not in target and "." not in target):
            continue  # anchors and placeholders such as (url)
        beside = _normalize(PurePosixPath(path).parent / target)
        if target.startswith("/"):
            options = [target.lstrip("/")]
        elif relative:
            if beside is None:  # points outside the repo, e.g. GitHub UI routes
                continue
            options = [beside]
        else:  # inline code and comments: repo-relative, or relative to this file
            options = [target] + ([beside] if beside else [])
        if not any(_path_exists(o, ctx) for o in options):
            yield Finding(path, seg.line, "dead-path", f"'{target}' does not exist in the repo")


def _normalize(p: PurePosixPath) -> str | None:
    parts: list[str] = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


# Markdown structure


def _strip_for_structure(text: str) -> str:
    """Prose with code spans, link targets, and list or quote markers removed."""
    text = re.sub(r"<!--.*?-->", "", text)  # such as a trailing prose pragma
    text = BLOCKQUOTE.sub("", text)
    text = LIST_MARKER.sub("", text)
    text = INLINE_CODE.sub("CODE", text)
    text = re.sub(r"\]\([^)]*\)", "]", text)
    return URL.sub("URL", text).strip()


def _ends_sentence(text: str) -> bool:
    text = re.sub(r"[\"')\]*_`>]+$", "", text.rstrip())
    return text.endswith((".", "!", "?", ":"))


def _hard_break(raw: str) -> bool:
    return raw.endswith(("  ", "\\")) or raw.rstrip().lower().endswith(("<br>", "<br/>", "<br />"))


def heading_case_findings(path: str, seg: Segment, rules: Rules) -> Iterator[Finding]:
    m = HEADING.match(seg.text)
    if not m:
        return
    text = INLINE_CODE.sub(" ", m.group(2))
    text = re.sub(r"\]\([^)]*\)", "]", text)
    text = re.sub(r"[*_\[\]]", "", text)
    for name in rules.proper_nouns:
        if " " in name:  # multi-word names such as "Claude Code"
            text = text.replace(name, " ")
    words = text.split()
    # Section numbers such as "1.", "11b.", or "2.3" come before the first real word.
    start = 0
    while start < len(words) and SECTION_NUMBER.fullmatch(words[start]):
        start += 1
    after_colon = False
    bad = []
    for i, word in enumerate(words[start:]):
        core = word.strip(".,;:!?()\"'")
        for j, part in enumerate(core.split("-")):
            first = i == 0 and j == 0
            if (
                not first
                and not after_colon
                and part[:1].isupper()
                and part.isalpha()
                and not part.isupper()
                and not any(c.isupper() for c in part[1:])
                and part not in rules.proper_nouns
            ):
                bad.append(part)
        after_colon = word.endswith(":")
    if bad:
        yield Finding(
            path,
            seg.line,
            "md-heading-case",
            f"use sentence case ({', '.join(bad)}); add real proper nouns to prose_rules.toml",
        )


def markdown_structure_findings(path: str, segs: list[Segment], rules: Rules) -> Iterator[Finding]:
    for idx, seg in enumerate(segs):
        prev = segs[idx - 1] if idx else None
        if seg.kind == "hr" and (prev is None or prev.kind == "blank"):
            yield Finding(
                path, seg.line, "md-rule", "drop the horizontal rule; headings separate sections"
            )
        if seg.kind == "heading":
            yield from heading_case_findings(path, seg, rules)
        if seg.kind != "prose":
            continue
        if BOLD_LEAD.match(seg.text):
            yield Finding(path, seg.line, "md-bold-lead", "don't open list items with bold text")
        body = _strip_for_structure(seg.text)
        for m in SENTENCE_BREAK.finditer(body):
            before = body[: m.start() + 1].split()
            token = before[-1].lower() if before else ""
            if token in rules.abbreviations or re.fullmatch(r"[a-z]\.", token):
                continue
            yield Finding(path, seg.line, "md-one-sentence", "put each sentence on its own line")
            break
        nxt = segs[idx + 1] if idx + 1 < len(segs) else None
        if nxt is None or nxt.kind != "prose" or _hard_break(seg.text):
            continue
        if LIST_MARKER.match(BLOCKQUOTE.sub("", nxt.text)):
            continue
        if bool(BLOCKQUOTE.match(seg.text)) != bool(BLOCKQUOTE.match(nxt.text)):
            continue
        nxt_body = _strip_for_structure(nxt.text)
        if not nxt_body:
            continue
        if not _ends_sentence(body) or nxt_body[0].islower():
            yield Finding(path, seg.line, "md-wrapped", "sentence is wrapped across lines; join it")


# Per-file entry points


def check_file(rel: str, ctx: Context, root: Path = ROOT) -> list[Finding]:
    """Check one repo-relative file and return its unsuppressed findings."""
    source = (root / rel).read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    findings: list[Finding] = []
    if rel.endswith(".md"):
        segs = markdown_segments(lines)
        for seg in segs:
            if seg.kind in ("blank", "hr"):
                continue
            findings += text_findings(rel, seg, ctx.rules, markdown=True, emoji=True)
            findings += dead_path_findings(rel, seg, ctx)
        findings += markdown_structure_findings(rel, segs, ctx.rules)
    elif rel.endswith((".py", ".pyi")):
        segs_or_none = python_segments(source)
        if segs_or_none is None:
            segs_or_none = plain_segments(lines)
        for seg in segs_or_none:
            doc_like = seg.kind in ("comment", "docstring")
            findings += text_findings(rel, seg, ctx.rules, markdown=False, emoji=doc_like)
            if doc_like:
                findings += dead_path_findings(rel, seg, ctx)
    else:
        for seg in plain_segments(lines):
            findings += text_findings(rel, seg, ctx.rules, markdown=False, emoji=False)
    table = suppressions(lines)
    return sorted({f for f in findings if not suppressed(f, table)})


def check_message(text: str, rules: Rules, *, label: str, commit: bool) -> list[Finding]:
    """Check a commit message, PR body, or other free text."""
    if commit:
        text = text.split(SCISSORS, 1)[0]
        text = "\n".join(ln for ln in text.splitlines() if not ln.startswith("#"))
    lines = text.strip("\n").splitlines()
    findings: list[Finding] = []
    if commit and lines:
        header = lines[0]
        if header.startswith(COMMIT_SKIP_PREFIXES):
            return []
        if not COMMIT_HEADER.match(header):
            findings.append(
                Finding(
                    label,
                    1,
                    "commit-header",
                    "use Conventional Commits: 'type(scope): summary', where type is one of "
                    "feat, fix, docs, refactor, test, chore, perf, build, ci, style, revert",
                )
            )
        if len(header) > COMMIT_HEADER_MAX:
            findings.append(
                Finding(
                    label, 1, "commit-header", f"keep the header to {COMMIT_HEADER_MAX} characters"
                )
            )
        if header.rstrip().endswith("."):
            findings.append(Finding(label, 1, "commit-header", "drop the period at the end"))
        end = len(lines)
        while end > 1 and TRAILER.match(lines[end - 1]):
            end -= 1
        lines = lines[:end]
    for n, raw in enumerate(lines, 1):
        findings += text_findings(label, Segment(n, raw, "line"), rules, markdown=True, emoji=True)
    table = suppressions(lines)
    return sorted({f for f in findings if not suppressed(f, table)})


def run(paths: list[str] | None, ctx: Context, root: Path = ROOT) -> list[Finding]:
    """Check the given paths, or every tracked file in scope when paths is None."""
    if paths is None:
        targets = [p for p in sorted(ctx.tracked) if in_scope(p, ctx.rules)]
    else:
        targets = []
        for p in paths:
            rel = Path(p).resolve().relative_to(root.resolve()).as_posix()
            if (root / rel).is_dir():
                prefix = "" if rel == "." else rel + "/"
                targets += [t for t in sorted(ctx.tracked) if t.startswith(prefix)]
            elif (root / rel).is_file():
                targets.append(rel)
        targets = [t for t in dict.fromkeys(targets) if in_scope(t, ctx.rules)]
    findings: list[Finding] = []
    for rel in targets:
        findings += check_file(rel, ctx, root)
    return findings


def _report(findings: list[Finding], stats: bool) -> None:
    if stats:
        for rule, count in Counter(f.rule for f in findings).most_common():
            print(f"{count:7d}  {rule}")
    else:
        for f in findings:
            print(f)
    files = len({f.path for f in findings})
    if findings:
        print(f"\n{len(findings)} finding(s) in {files} file(s). See docs/style-guide.md.")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="Check text against docs/style-guide.md.")
    parser.add_argument("paths", nargs="*", help="files to check (default: all tracked files)")
    parser.add_argument("--stats", action="store_true", help="print counts per rule only")
    parser.add_argument("--commit-msg", metavar="FILE", help="check a commit message file")
    parser.add_argument("--stdin", action="store_true", help="check text read from stdin")
    parser.add_argument(
        "--warn-only", action="store_true", help="print findings but exit 0 (for rollout)"
    )
    args = parser.parse_args(argv)

    try:
        rules = load_rules()
    except (OSError, KeyError, tomllib.TOMLDecodeError, re.error) as exc:
        print(f"check_prose: can't load {RULES_FILE.name}: {exc}", file=sys.stderr)
        return 2

    if args.commit_msg:
        text = Path(args.commit_msg).read_text(encoding="utf-8", errors="replace")
        findings = check_message(text, rules, label="commit message", commit=True)
    elif args.stdin:
        text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        findings = check_message(text, rules, label="stdin", commit=False)
    else:
        try:
            ctx = make_context(rules, git_tracked())
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"check_prose: git ls-files failed: {exc}", file=sys.stderr)
            return 2
        findings = run(args.paths or None, ctx)

    _report(findings, args.stats)
    return 1 if findings and not args.warn_only else 0


if __name__ == "__main__":
    raise SystemExit(main())
