"""The ``/voice`` routes: transcribe audio, speak text, and read or change the voice settings."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, File, HTTPException, UploadFile, params
from fastapi.responses import StreamingResponse

from hachi.gateway.errors import error_response
from hachi.gateway.schemas.voice import VoiceSpeakBody

_log = logging.getLogger(__name__)

_MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MB hard ceiling for audio uploads


def build_voice_router(protected_dependencies: Sequence[params.Depends]) -> APIRouter:
    """Build the voice router, with its handlers bound to what create_gateway_app passes in."""
    # ---- Voice router (STT/TTS provider endpoints) ----
    voice_router = APIRouter(prefix="/voice", tags=["voice"], dependencies=protected_dependencies)
    _add_speech_routes(voice_router)
    _add_config_routes(voice_router)
    return voice_router


def _add_speech_routes(voice_router: APIRouter) -> None:
    """Add the routes that transcribe audio and speak text."""
    # voice_endpoints is imported here, when the app is built, not when this module loads.
    from hachi.gateway.voice_endpoints import (
        VoiceConfigError,
    )
    from hachi.gateway.voice_endpoints import (
        speak_stream as _voice_speak_stream,
    )
    from hachi.gateway.voice_endpoints import (
        transcribe as _voice_transcribe,
    )

    @voice_router.post("/transcribe", summary="Transcribe audio via STT provider")
    async def route_voice_transcribe(audio: UploadFile = File(...)) -> Any:  # noqa: B008
        """Transcribe a multipart audio upload to text via the configured STT backend."""
        if audio.filename is None:
            raise HTTPException(status_code=400, detail="Filename is required")
        # Bounded read: prevents memory exhaustion from oversized uploads.
        raw = await audio.read(_MAX_AUDIO_BYTES + 1)
        if len(raw) > _MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio exceeds 25 MB limit")
        content_type = audio.content_type or "audio/webm"
        try:
            result = await anyio.to_thread.run_sync(
                lambda: _voice_transcribe(
                    raw, filename=audio.filename or "", content_type=content_type
                )
            )
        except VoiceConfigError as exc:
            return error_response(503, "voice_not_configured", str(exc))
        except Exception as exc:  # noqa: BLE001
            _log.warning("STT transcription failed: %s", exc)
            return error_response(
                500,
                "transcription_error",
                "Transcription failed, check voice provider configuration",
            )
        return result

    @voice_router.post("/speak", summary="Synthesize text via TTS provider")
    async def route_voice_speak(body: VoiceSpeakBody) -> Any:
        """Synthesize text to audio via the configured TTS backend.

        Uses :func:`~hachi.gateway.voice_endpoints.speak_stream` to pipe bytes
        through a generator so the first bytes reach the client before the full
        clip is produced (FIX P1).  Falls back to the buffered path automatically
        for providers that don't support streaming.
        """
        try:
            chunk_iter, media_type = await anyio.to_thread.run_sync(
                lambda: _voice_speak_stream(
                    body.text,
                    voice=body.voice,
                    model=body.model,
                    fmt=body.format,
                    provider=body.provider,
                )
            )
        except VoiceConfigError as exc:
            return error_response(503, "voice_not_configured", str(exc))
        except Exception as exc:  # noqa: BLE001
            _log.warning("TTS synthesis failed: %s", exc)
            return error_response(
                500,
                "synthesis_error",
                "Synthesis failed, check voice provider configuration",
            )
        return StreamingResponse(
            chunk_iter,
            media_type=media_type,
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )


def _add_config_routes(voice_router: APIRouter) -> None:
    """Add the routes that read and change the voice settings."""
    from hachi.gateway.voice_endpoints import (
        set_voice_config as _voice_set_config,
    )
    from hachi.gateway.voice_endpoints import (
        voice_config as _voice_config,
    )

    @voice_router.get("/config", summary="Get voice configuration")
    async def route_voice_config() -> Any:
        """Return the current voice provider config summary for the UI."""
        return await anyio.to_thread.run_sync(_voice_config)

    @voice_router.put("/config", summary="Update voice configuration")
    async def route_voice_set_config(patch: dict[str, Any]) -> Any:
        """Persist voice config fields and return the updated summary."""
        try:
            return await anyio.to_thread.run_sync(lambda: _voice_set_config(patch))
        except Exception as exc:  # noqa: BLE001
            return error_response(500, "config_write_error", str(exc))
