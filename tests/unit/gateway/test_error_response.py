"""Tests for the gateway's shared error response."""

from __future__ import annotations

import json

from hachi.gateway.errors import error_response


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
