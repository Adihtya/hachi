"""Secret redaction for memory search results.

Search results pass through :func:`redact_results` before recall puts them in a
prompt or the API returns them, so an API key, bearer token, password, or long hex
secret saved in a fact comes back as a placeholder; what is stored doesn't change
(BB-147).
"""

from __future__ import annotations

import re as _re
from typing import Any

_REDACT_PATTERNS: list[tuple[_re.Pattern[str], str]] = [
    # API keys / bearer tokens (sk-... style)
    (
        _re.compile(r"sk-[a-zA-Z0-9]{20,}", _re.IGNORECASE),
        "[REDACTED_API_KEY]",
    ),
    # Generic bearer / Authorization header values
    (
        _re.compile(r"(Bearer\s+)[a-zA-Z0-9\-._~+/]{20,}", _re.IGNORECASE),
        r"\1[REDACTED_TOKEN]",
    ),
    # Passwords in key=value style (password=, passwd=, pwd=)
    (
        _re.compile(r"(password\s*[=:]\s*)\S+", _re.IGNORECASE),
        r"\1[REDACTED]",
    ),
    # AWS access key IDs
    (
        _re.compile(r"AKIA[A-Z0-9]{16}", _re.IGNORECASE),
        "[REDACTED_AWS_KEY]",
    ),
    # Long hex secrets (32+ hex chars that look like secrets/tokens)
    (
        _re.compile(r"\b[0-9a-fA-F]{32,}\b"),
        "[REDACTED_HEX]",
    ),
]


def redact_text(text: str) -> str:
    """Apply secret redaction patterns to a text string.

    Runs a fixed set of conservative regex replacements designed to catch
    the most common accidental secret formats.  Fast and deterministic:
    no LLM call, no I/O.

    Args:
        text: Raw string potentially containing secrets.

    Returns:
        Redacted copy of ``text``.
    """
    for pattern, replacement in _REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Redact secrets from memory search results.

    Produces a new list with the same structure but redacted ``content`` and
    ``raw_content`` fields so upstream callers receive clean data.

    Args:
        results: Search results, each with ``content`` and ``raw_content``.

    Returns:
        New list with redacted text fields.
    """
    cleaned = []
    for item in results:
        r = dict(item)
        if "content" in r and isinstance(r["content"], str):
            r["content"] = redact_text(r["content"])
        if "raw_content" in r and isinstance(r["raw_content"], str):
            r["raw_content"] = redact_text(r["raw_content"])
        cleaned.append(r)
    return cleaned
