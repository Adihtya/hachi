"""Round-trip integration tests for the new Cockpit gaps:
  - Memory CRUD (POST /memory/facts, DELETE /memory/facts/{id})
  - Config actions (PUT /config/provider, PUT /config/permissions)

All tests start a real in-process gateway server (port 0 → OS-assigned),
exercise the HTTP API, and assert the state changed.

Boot pattern (from CLAUDE.md / test instructions):

    token = _resolve_gateway_auth_token("127.0.0.1")
    server, base_url, runtime = _start_gateway_server(
        host="127.0.0.1", port=0, attach_runtime=True
    )
    # ... test ...
    runtime.shutdown(); server.stop()

A live AgentSession is needed for vault operations, so each test that touches
the vault creates a session first.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _start_server() -> tuple[Any, str, Any]:
    """Start the gateway with runtime attached. Returns (server, base_url, runtime)."""
    from hachi.cli.gateway_server import _resolve_gateway_auth_token, _start_gateway_server

    _resolve_gateway_auth_token("127.0.0.1")  # ensure token exists
    server, base_url, runtime = _start_gateway_server(host="127.0.0.1", port=0, attach_runtime=True)
    return server, base_url, runtime


def _make_client(base_url: str) -> Any:
    """Return a GatewayClient wired to base_url with the persisted token."""
    import os
    from pathlib import Path

    from hachi.client.gateway import GatewayClient

    token = (os.environ.get("HACHI_GATEWAY_API_TOKEN") or "").strip()
    if not token:
        token_path = Path.home() / ".hachi" / "gateway-token"
        if token_path.exists():
            token = token_path.read_text(encoding="utf-8").strip()
    return GatewayClient(base_url, token)


def _create_session(client: Any) -> str:
    """Create a gateway session and return its id."""
    resp = client.create_session(client_id="test-cockpit-gaps", surface="test")
    sid = resp.get("session_id") or resp.get("id")
    assert sid, f"session_id missing from response: {resp}"
    return str(sid)


# ---------------------------------------------------------------------------
# Memory CRUD integration tests
# ---------------------------------------------------------------------------


class TestMemoryCRUD:
    """Live round-trip: add a fact, confirm it appears, delete it, confirm it's gone."""

    def test_add_and_delete_core_memory_fact(self) -> None:
        """POST /memory/facts → fact appears in GET /memory → DELETE removes it (core_memory)."""
        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)
            # Memory is ready once a session has booted.
            _create_session(client)

            # prose: off
            fact_text = "Test core fact — cockpit gaps integration test round-trip"
            # prose: on

            add_resp = client.add_memory_fact("core_memory", fact_text)
            fact_id = add_resp.get("id", "")
            assert fact_id, f"Expected non-empty id, got: {add_resp}"
            assert not fact_id.startswith("BLOCKED"), f"Fact was blocked: {fact_id}"

            core_group = next(g for g in client.get_memory().groups if g.id == "core_memory")
            assert fact_id in [f.id for f in core_group.facts]

            del_resp = client.delete_memory_fact(fact_id)
            assert del_resp.get("ok") is True, f"Delete did not return ok=true: {del_resp}"

            core_group2 = next(g for g in client.get_memory().groups if g.id == "core_memory")
            assert fact_id not in [f.id for f in core_group2.facts], (
                f"Deleted fact {fact_id!r} still appears in core_memory"
            )
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()

    def test_add_core_memory_fact(self) -> None:
        """POST /memory/facts with group=core_memory stores and returns id."""
        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)
            _create_session(client)

            fact_text = "Test core memory fact — cockpit gaps standalone"  # prose: ignore[em-dash]
            add_resp = client.add_memory_fact("core_memory", fact_text)
            assert add_resp.get("id"), f"Expected non-empty id, got: {add_resp}"
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()

    def test_add_fact_invalid_group(self) -> None:
        """POST /memory/facts with unknown group returns HTTP 422."""
        from hachi.client.gateway import GatewayError

        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)
            _create_session(client)
            time.sleep(0.2)

            with pytest.raises(GatewayError) as exc_info:
                client.add_memory_fact("invalid_group", "some text")
            assert exc_info.value.status_code in (400, 422, 500), (
                f"Unexpected status code: {exc_info.value.status_code}"
            )
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()


# ---------------------------------------------------------------------------
# Config actions integration tests
# ---------------------------------------------------------------------------


class TestConfigActions:
    """Live round-trip: change_tier via PUT /config/permissions."""

    def test_change_tier_to_sandbox(self) -> None:
        """PUT /config/permissions → tier changes → GET /config reflects new tier."""
        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)

            # First, record the current tier
            original_cfg = client.get_config()
            original_tier = original_cfg.tier

            # Change to sandbox
            result = client.set_permissions({"permissions": {"tier": "sandbox"}})
            assert isinstance(result, dict), f"Expected dict response, got: {result}"

            # Confirm the change
            new_cfg = client.get_config()
            assert new_cfg.tier == "sandbox", (
                f"Expected tier=sandbox after update, got: {new_cfg.tier}"
            )

            # Restore original tier so other tests are not affected
            if original_tier and original_tier != "sandbox":
                client.set_permissions({"permissions": {"tier": original_tier}})
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()

    def test_change_tier_cycle(self) -> None:
        """Tier cycles through sandbox → guided → unrestricted round-trip."""
        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)

            for tier in ("sandbox", "guided", "unrestricted", "guided"):
                client.set_permissions({"permissions": {"tier": tier}})
                cfg = client.get_config()
                assert cfg.tier == tier, (
                    f"After setting tier={tier!r}, GET /config returned tier={cfg.tier!r}"
                )
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()

    def test_set_provider_model(self) -> None:
        """PUT /config/provider with model field updates the model in GET /config."""
        server, base_url, runtime = _start_server()
        try:
            client = _make_client(base_url)
            original_cfg = client.get_config()

            # Switch model to something in the known list
            target_model = "claude-haiku-4-5"
            result = client.set_provider({"provider": {"model": target_model}})
            assert isinstance(result, dict), f"Expected dict, got: {result}"

            new_cfg = client.get_config()
            assert new_cfg.model == target_model, (
                f"Expected model={target_model!r}, got {new_cfg.model!r}"
            )

            # Restore
            if original_cfg.model and original_cfg.model != target_model:
                client.set_provider({"provider": {"model": original_cfg.model}})
        finally:
            if runtime is not None:
                runtime.shutdown()
            server.stop()


# ---------------------------------------------------------------------------
# CockpitData facade unit tests (offline mode, no gateway)
# ---------------------------------------------------------------------------


class TestCockpitDataFacade:
    """Verify the new facade methods behave gracefully in offline mode."""

    def test_add_fact_offline_returns_empty(self) -> None:
        from hachi.tui.cockpit.data import CockpitData

        data = CockpitData(None)
        result = data.add_fact("user_profile", "some fact")
        assert result == {}

    def test_delete_fact_offline_returns_empty(self) -> None:
        from hachi.tui.cockpit.data import CockpitData

        data = CockpitData(None)
        result = data.delete_fact("some-fact-id")
        assert result == {}

    def test_switch_model_offline_returns_empty(self) -> None:
        from hachi.tui.cockpit.data import CockpitData

        data = CockpitData(None)
        result = data.switch_model("claude-haiku-4-5")
        assert result == {}

    def test_change_tier_offline_returns_empty(self) -> None:
        from hachi.tui.cockpit.data import CockpitData

        data = CockpitData(None)
        result = data.change_tier("sandbox")
        assert result == {}


# ---------------------------------------------------------------------------
# TUI smoke tests (no crash on key dispatch)
# ---------------------------------------------------------------------------


class TestTUIKeyDispatch:
    """Verify the new key dispatches in CockpitScreen don't crash."""

    def test_memory_view_delete_selected_no_data(self) -> None:
        """delete_selected is a no-op when _data is None."""
        from hachi.tui.cockpit.views.memory import MemoryView

        view = MemoryView()
        view._data = None  # type: ignore[assignment]
        # Should not raise
        view.delete_selected()

    def test_settings_view_switch_model_no_data(self) -> None:
        """switch_model is a no-op when _data is None."""
        from hachi.tui.cockpit.views.settings import SettingsView

        view = SettingsView()
        view._data = None  # type: ignore[assignment]
        view.switch_model()  # must not raise

    def test_governance_view_change_tier_no_data(self) -> None:
        """change_tier is a no-op when _data is None."""
        from hachi.tui.cockpit.views.governance import GovernanceView

        view = GovernanceView()
        view._data = None  # type: ignore[assignment]
        view.change_tier()  # must not raise
