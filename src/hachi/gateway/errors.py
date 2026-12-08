"""Build the gateway's error responses in the shared ``ErrorResponse`` shape."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse

from hachi.gateway.schemas.errors import ErrorResponse

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import Request
    from starlette.exceptions import HTTPException as StarletteHTTPException

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "gone",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    502: "bad_gateway",
    503: "service_unavailable",
}


def _http_status_phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "HTTP error"


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Return a JSON response whose body is an ``ErrorResponse``."""
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(code=code, message=message, details=details).model_dump(mode="json"),
        headers=headers,
    )


async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Turn FastAPI and Starlette ``HTTPException`` raises into ``ErrorResponse``."""
    code = _HTTP_ERROR_CODES.get(exc.status_code, f"http_{exc.status_code}")
    raw_detail: Any = exc.detail
    details: dict[str, Any] | None = None

    if isinstance(raw_detail, dict):
        custom_code = raw_detail.get("code")
        if isinstance(custom_code, str) and custom_code:
            code = custom_code
        raw_message = raw_detail.get("message") or raw_detail.get("detail")
        message = (
            raw_message
            if isinstance(raw_message, str) and raw_message
            else _http_status_phrase(exc.status_code)
        )
        details = {str(k): v for k, v in raw_detail.items()}
    elif isinstance(raw_detail, str) and raw_detail:
        message = raw_detail
    elif raw_detail is not None:
        message = str(raw_detail)
        details = {"detail": raw_detail}
    else:
        message = _http_status_phrase(exc.status_code)

    return error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        details=details,
        headers=exc.headers,
    )
