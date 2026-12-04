"""Replies to the gateway's slash commands that change state.

``create_gateway_app`` answers slash commands such as ``/remember`` without calling
the model. A reply here reports what actually happened, so a failed save is never
answered as a saved one (BB-140).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.gateway.control_plane import GatewayControlPlane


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
