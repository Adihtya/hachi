"""Request models for the channel webhook route."""

from __future__ import annotations

from pydantic import BaseModel


class ChannelInboundRequest(BaseModel):
    """A message that a channel webhook delivers from an external service."""

    sender_id: str
    text: str
    sender_name: str = ""
