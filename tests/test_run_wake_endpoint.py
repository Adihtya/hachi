"""Tests for POST /runs/{run_id}/wake, which resumes a WAITING durable run."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime_events import now_iso
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app


def test_wake_resumes_the_run_without_a_job_queue_detour(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-134: the endpoint tried a job queue that doesn't exist on every wake."""
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    RunStateStore().upsert(
        RunState(
            run_id="run-1",
            session_id="session-1",
            status=RunStatus.WAITING,
            wait=WaitCondition(kind=WaitKind.USER, key="run-1", created_at=now_iso()),
            resume_cursor=1,
            payload={},
            updated_at=now_iso(),
        )
    )
    resumed: list[tuple[str, dict[str, Any]]] = []
    # resume_run boots a full agent session, so the test records the call instead.
    monkeypatch.setattr(
        "hachi.core.runtime.resume.resume_run",
        lambda run_id, payload: resumed.append((run_id, payload)),
    )
    client = TestClient(create_gateway_app(GatewayControlPlane(), auth_token=None))

    with caplog.at_level(logging.WARNING):
        response = client.post("/runs/run-1/wake", json={"result": {"approved": True}})

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "waking", "run_id": "run-1", "source": "webhook"}
    assert resumed == [("run-1", {"approved": True})]
    assert "failed to enqueue" not in caplog.text
