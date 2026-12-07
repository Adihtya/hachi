"""Tests for the gateway's shared error response."""

from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.errors import error_response, http_exception_handler
from hachi.gateway.fastapi_app import create_gateway_app


def test_an_error_response_carries_the_status_and_the_shared_body() -> None:
    response = error_response(404, "unknown_connector", "Unknown connector: 'x'")

    assert response.status_code == 404
    assert json.loads(response.body) == {
        "code": "unknown_connector",
        "message": "Unknown connector: 'x'",
        "details": None,
    }


def test_an_error_response_includes_structured_details() -> None:
    response = error_response(422, "invalid_payload", "Bad body", {"field": "fields"})

    assert json.loads(response.body)["details"] == {"field": "fields"}


def test_http_exception_handler_formats_error_response_and_keeps_headers() -> None:
    """BB-176: HTTPException produces ErrorResponse with status code and headers."""
    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    exc = StarletteHTTPException(
        status_code=429,
        detail="rate limit exceeded; slow down",
        headers={"Retry-After": "12"},
    )

    response = asyncio.run(http_exception_handler(request, exc))

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "12"
    assert json.loads(response.body) == {
        "code": "rate_limited",
        "message": "rate limit exceeded; slow down",
        "details": None,
    }


def test_http_exception_handler_handles_dict_and_empty_detail() -> None:
    """BB-176: dict detail sets details and empty detail uses the HTTP phrase."""
    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})

    dict_exc = StarletteHTTPException(
        status_code=400,
        detail={"code": "custom_code", "message": "Invalid input", "field": "name"},
    )
    dict_resp = asyncio.run(http_exception_handler(request, dict_exc))
    assert json.loads(dict_resp.body) == {
        "code": "custom_code",
        "message": "Invalid input",
        "details": {"code": "custom_code", "message": "Invalid input", "field": "name"},
    }

    empty_exc = StarletteHTTPException(status_code=403, detail=None)
    empty_resp = asyncio.run(http_exception_handler(request, empty_exc))
    assert json.loads(empty_resp.body) == {
        "code": "forbidden",
        "message": "Forbidden",
        "details": None,
    }


def test_gateway_http_exception_returns_error_response_shape() -> None:
    """BB-176: routes raising HTTPException return ErrorResponse, not FastAPI detail."""
    client = TestClient(create_gateway_app(GatewayControlPlane()))

    missing_file = client.get("/files/not-valid..id")
    assert missing_file.status_code == 400
    assert missing_file.json() == {
        "code": "bad_request",
        "message": "Invalid file_id",
        "details": None,
    }

    missing_route = client.get("/no-such-endpoint")
    assert missing_route.status_code == 404
    body = missing_route.json()
    assert body["code"] == "not_found"
    assert body["message"] == "Not Found"
    assert "detail" not in body
