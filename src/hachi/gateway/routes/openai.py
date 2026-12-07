"""The OpenAI-compatible ``/v1`` routes: chat completions and the model list."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Request, params
from fastapi.responses import StreamingResponse

from hachi.core.security import RateLimiter
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_chat import (
    ChatTurn,
    completion_body,
    stream_chat_turn,
    unrecognized_model_error,
)
from hachi.gateway.schemas.openai import OpenAIChatRequest, OpenAIMessage


def _last_user_text(messages: list[OpenAIMessage]) -> str:
    """Extract the latest user message text from an OpenAI-style message list."""
    for message in reversed(messages):
        if message.role != "user":
            continue
        content = message.content
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [
                str(block.get("text", ""))
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            return " ".join(parts).strip()
    return ""


def build_openai_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    openai_limiter: RateLimiter,
) -> APIRouter:
    """Build the openai router from what create_gateway_app passes in."""
    # OpenAI-compatible facade: lets users point Open WebUI / LibreChat / any
    # OpenAI client at Hachi. Maps the latest user message to an auto-managed
    # agent session (the agent keeps its own conversation memory).
    openai_compat = APIRouter(tags=["openai"], dependencies=protected_dependencies)
    _add_chat_route(openai_compat, control_plane, _require_auth, openai_limiter)
    _add_models_route(openai_compat, control_plane)
    return openai_compat


def _add_chat_route(
    openai_compat: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    openai_limiter: RateLimiter,
) -> None:
    """Add the route that answers a chat completion, streamed or whole."""

    @openai_compat.post("/v1/chat/completions")
    async def openai_chat_completions(payload: OpenAIChatRequest, request: Request) -> Any:
        # H6: resolve the caller's identity so a facade session created below is
        # stamped with an owner, same as the normal POST /sessions route.
        caller_hash = _require_auth(request)
        prompt = _last_user_text(payload.messages)
        if not prompt:
            raise HTTPException(status_code=400, detail="no user message content")
        # BB-58: key the rate limiter per-principal (the same caller_hash H6 uses
        # for session ownership) instead of one shared global bucket. Otherwise
        # one caller exhausting the limit locks out every other caller too.
        # ``caller_hash`` is None in no-auth mode; fall back to a fixed key there
        # since there is no notion of distinct principals without auth.
        rate_key = caller_hash or "anonymous"
        if not openai_limiter.allow(rate_key):
            raise HTTPException(status_code=429, detail="rate limit exceeded; slow down")

        # BB-58: validate (not silently ignore) the requested model.
        requested_model = (payload.model or "").strip()
        if requested_model:
            model_error = await unrecognized_model_error(control_plane, requested_model)
            if model_error is not None:
                raise HTTPException(status_code=400, detail=model_error)

        turn = ChatTurn(
            chat_id=f"chatcmpl-{uuid.uuid4().hex[:24]}",
            created=int(time.time()),
            model=payload.model or "hachi",
            prompt=prompt,
            caller_hash=caller_hash,
        )

        if not payload.stream:
            # Full agent turn is synchronous; run it in a thread so the event loop stays free.
            result = await anyio.to_thread.run_sync(
                lambda: control_plane.complete_chat(prompt, owner_token_hash=caller_hash)
            )
            return completion_body(turn, result.get("response", ""))

        # Streaming path: forward text.stream.delta events as OpenAI SSE chunks.
        return StreamingResponse(
            stream_chat_turn(control_plane, request, turn),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )


def _add_models_route(openai_compat: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the route that lists the models in the OpenAI format."""

    @openai_compat.get("/v1/models")
    async def openai_models() -> Any:
        data: list[dict[str, Any]] = []
        try:
            models = control_plane.models()
            for item in models if isinstance(models, list) else []:
                model_id = item.get("id") if isinstance(item, dict) else str(item)
                if model_id:
                    data.append({"id": model_id, "object": "model", "owned_by": "hachi"})
        except Exception:
            pass
        if not data:
            data = [{"id": "hachi", "object": "model", "owned_by": "hachi"}]
        return {"object": "list", "data": data}
