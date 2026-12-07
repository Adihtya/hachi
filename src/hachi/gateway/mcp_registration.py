"""Checks on a request to register an MCP server, run before the control plane sees it.

Each check returns the first problem as a message for the caller to send back, or
None when the request passes it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_ALLOWED_COMMANDS = frozenset({"npx", "uvx", "python", "python3", "node", "uv"})
_ALLOWED_TRANSPORTS = frozenset({"stdio", "sse", "http"})
_SECRET_PATTERNS = frozenset(
    {
        "key",
        "token",
        "secret",
        "password",
        "passwd",
        "credential",
        "private",
        "auth",
        "bearer",
        "apikey",
        "api_key",
    }
)


def name_or_transport_error(name: str, transport: str) -> str | None:
    """Check that the server name is a safe identifier and the transport is known."""
    if not name or not re.match(r"^[\w-]+$", name):
        return "name must be non-empty and contain only letters, digits, hyphens, underscores"
    if transport not in _ALLOWED_TRANSPORTS:
        return f"transport must be one of: {', '.join(sorted(_ALLOWED_TRANSPORTS))}"
    return None


def stdio_error(command: str, args: str) -> str | None:
    """Check a stdio command against the allowed launchers, and its args for shell syntax."""
    if command not in _ALLOWED_COMMANDS:
        return f"command must be one of: {', '.join(sorted(_ALLOWED_COMMANDS))}"
    if not args:
        return "args is required for stdio transport"
    if re.search(r"[;&|><`]|\$[({]|&&|\|\|", args):
        return "args must not contain shell metacharacters"
    return None


def remote_url_error(url: str, transport: str) -> str | None:
    """Check that an sse or http server has an http or https URL."""
    if not url or not re.match(r"^https?://", url):
        return f"url is required and must be an http/https URL for {transport} transport"
    return None


def secret_values_error(pairs: Iterable[tuple[str, str]]) -> str | None:
    """Reject raw secrets in env vars and headers, and references to credentials that don't exist.

    A key that looks like a secret (it contains "key", "token", and so on) is accepted
    only when its value is a ``secret:<name>`` reference, which resolves at connect time,
    so the real credential never reaches the TOML config (BB-9). A reference is checked
    against the secret store now, so a dangling one is caught before the config is saved.
    """
    for env_key, env_val in pairs:
        lower = env_key.lower()
        key_looks_secret = any(p in lower for p in _SECRET_PATTERNS)
        val_is_ref = isinstance(env_val, str) and env_val.startswith("secret:")
        if key_looks_secret and not val_is_ref:
            return (
                f"key '{env_key}' looks like a secret; "
                "store the value via POST /runtime/secrets "
                "and reference it as secret:<name>"
            )
        if val_is_ref:
            error = _missing_credential_error(env_val[len("secret:") :])
            if error is not None:
                return error
    return None


def _missing_credential_error(cred_name: str) -> str | None:
    """Return an error when the secret store has no credential for a ``secret:`` reference."""
    try:
        from hachi.core.security import create_default_secret_store

        if create_default_secret_store().get(f"cred:{cred_name}") is None:
            return (
                f"secret reference 'secret:{cred_name}' "
                "has no matching credential. "
                f"Store it via POST /runtime/secrets name='{cred_name}'."
            )
    except Exception:  # noqa: BLE001 - secret store unavailable: skip, fail at connect time
        return None
    return None
