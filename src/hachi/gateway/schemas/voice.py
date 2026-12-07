"""Request models for the ``/voice`` routes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class VoiceSpeakBody(BaseModel):
    """Body for POST /voice/speak."""

    model_config = ConfigDict(extra="ignore")

    text: str = Field(max_length=8000)
    voice: str | None = None
    model: str | None = None
    format: str = "mp3"
    provider: Literal["openai", "elevenlabs"] | None = None
