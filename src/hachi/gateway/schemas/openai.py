"""Request models for the OpenAI-compatible ``/v1`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class OpenAIMessage(BaseModel):
    """One chat message in the OpenAI-compatible format."""

    model_config = ConfigDict(extra="allow")
    role: str
    content: Any = None  # string or list of content blocks


class OpenAIChatRequest(BaseModel):
    """A chat completion request in the OpenAI-compatible format."""

    model_config = ConfigDict(extra="allow")
    messages: list[OpenAIMessage]
    model: str | None = None
    stream: bool = False
