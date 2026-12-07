"""Build the gateway's error responses in the shared ``ErrorResponse`` shape."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from hachi.gateway.schemas.errors import ErrorResponse


def error_response(
    status_code: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    """Return a JSON response whose body is an ``ErrorResponse``."""
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(code=code, message=message, details=details).model_dump(mode="json"),
    )
