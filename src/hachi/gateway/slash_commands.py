"""Replies to the gateway's slash commands.

``POST /sessions/{session_id}/messages`` answers a prompt that starts with ``/``
without calling the model. A reply here reports what actually happened, so a failed
save is never answered as a saved one (BB-140).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hachi.gateway.control_plane import GatewayControlPlane


_SLASH_HELP_TEXT = (
    "Available slash commands:\n"
    "  /model: Show the current model and how to change it\n"
    "  /memory <query>: Search long-term memory\n"
    "  /remember <fact>: Save a fact to long-term memory\n"
    "  /help: Show this help text"
)


def remember_reply(control_plane: GatewayControlPlane, fact: str) -> str:
    """Save a fact for ``/remember`` and say whether it was saved.

    Args:
        control_plane: The gateway control plane, which saves the fact.
        fact: The fact to remember.

    Returns:
        The reply to show the user.
    """
    try:
        saved = control_plane.add_memory_fact(group="user_profile", text=fact)
    except Exception as exc:  # noqa: BLE001
        # Boundary: whatever the handler raised is shown to the user as the reason.
        return f"Couldn't save that fact: {exc}"
    error = saved.get("error") if isinstance(saved, dict) else None
    if error:
        return f"Couldn't save that fact: {error}"
    return f"Got it. Hachi will remember: “{fact}”."


def handle_slash_command(control_plane: GatewayControlPlane, prompt: str) -> dict[str, Any] | None:
    """Return a synthetic assistant response for leading-slash commands, or None.

    Returns None when ``prompt`` is NOT a slash command so the caller can
    fall through to the normal LLM path unaffected.
    """
    stripped = prompt.strip()
    if not stripped.startswith("/"):
        return None
    # Extract the command word (everything up to first whitespace) and the
    # remainder of the line as the command's argument text.
    rest = stripped[1:]
    parts = rest.split(maxsplit=1)
    word = parts[0].lower() if rest.strip() else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    return {"response": _command_reply(control_plane, word, arg)}


def _command_reply(control_plane: GatewayControlPlane, word: str, arg: str) -> str:
    if word == "model":
        return _model_reply()
    if word == "memory":
        return _memory_reply(control_plane, arg)
    if word == "remember":
        # /remember <fact>: real write, wired to POST /memory/facts' backing
        # handler (stored in the user_profile collection, like the UI's memory tool).
        if not arg:
            return "Usage: `/remember <fact>` saves a fact to long-term memory."
        return remember_reply(control_plane, arg)
    if word == "help":
        return _SLASH_HELP_TEXT
    return f"Unknown command `/{word}`. Try /help to see available commands."


def _model_reply() -> str:
    model_name: str
    provider_kind: str
    try:
        from hachi.core.config import load_effective_config as _load_cfg

        cfg = _load_cfg()
        model_name = cfg.provider.model
        provider_kind = cfg.provider.kind
    except Exception:
        model_name = "unknown"
        provider_kind = "unknown"
    return (
        f"Current model: **{model_name}** (provider: {provider_kind})\n\n"
        "To change the model, go to **Settings → Provider** in the web UI, "
        "or run `hachi setup --tier lightning` and select a different model."
    )


def _memory_reply(control_plane: GatewayControlPlane, arg: str) -> str:
    # /memory <query>: real semantic recall, wired to GET /memory/recall's
    # backing handler so this behaves identically to that endpoint.
    if not arg:
        return "Usage: `/memory <query>` searches long-term memory for a query."
    try:
        hits = control_plane.memory_recall(query=arg, top_k=5)
    except Exception:
        hits = []
    if not hits:
        return f"No memory found for “{arg}”."
    lines = [f"Memory results for “{arg}”:"]
    for hit in hits:
        content = (
            hit.get("content") or hit.get("raw_content") or ""
            if isinstance(hit, dict)
            else str(hit)
        )
        if content:
            lines.append(f"- {content}")
    return "\n".join(lines)
