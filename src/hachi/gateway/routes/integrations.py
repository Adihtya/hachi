"""The ``/integrations`` routes: list connectors, run their OAuth flow, and manage credentials."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, params
from fastapi.responses import JSONResponse

from hachi.gateway.connector_credentials import (
    checked_apikey_fields,
    lookup_connector,
    probe_connector_credentials,
    search_fallback_active,
    store_apikey_fields,
)
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.errors import error_response


def build_integrations_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the integrations router from what create_gateway_app passes in."""
    integrations_router = APIRouter(
        prefix="/integrations",
        tags=["integrations"],
        dependencies=protected_dependencies,
    )
    _add_list_route(integrations_router)
    _add_oauth_start_route(integrations_router)
    _add_disconnect_route(integrations_router)
    _add_store_credentials_route(integrations_router, control_plane)
    _add_test_credentials_route(integrations_router)
    _add_delete_credentials_route(integrations_router)
    return integrations_router


def build_integrations_callback_router(control_plane: GatewayControlPlane) -> APIRouter:
    """Build the OAuth callback router, with no auth: the browser popup calls it without a token."""
    # Callback does NOT carry the auth dependency: the browser popup calls it directly
    # and does not have the Bearer token.  State validation provides CSRF protection.
    integrations_callback_router = APIRouter(prefix="/integrations", tags=["integrations"])

    @integrations_callback_router.get("/oauth/callback")
    async def get_oauth_callback(
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> Any:
        """OAuth2 callback: the provider redirects the user's browser popup here.

        Validates the CSRF state, exchanges the code for tokens, stores them,
        then returns a small HTML page that:
        - postMessages ``{type: "hachi_oauth_done", id: "<id>", ok: true/false}``
          to the opener (the Hachi frontend).
        - Closes the popup window.

        This route is intentionally NOT protected by the Bearer auth dependency
        because the provider redirects the user's browser here directly.
        CSRF protection is provided by the ``state`` parameter.
        """
        from fastapi.responses import HTMLResponse

        from hachi.integrations.oauth_flow import (
            _callback_html_error,
            _callback_html_ok,
            oauth_callback,
        )

        if error:
            # Provider signalled an error (e.g. user denied consent).
            safe_error = str(error)[:200]
            html = _callback_html_error(
                "",
                f"The provider returned an error: {safe_error}. Please try again.",
            )
            return HTMLResponse(content=html, status_code=400)

        if not code or not state:
            html = _callback_html_error(
                "",
                "Missing code or state parameter. Please start the OAuth flow again.",
            )
            return HTMLResponse(content=html, status_code=400)

        connector_id, ok, err_msg = await anyio.to_thread.run_sync(
            lambda: oauth_callback(str(code), str(state))
        )
        if ok:
            # BB-11: auto-enable the capability so tools are registered on next boot.
            # Silently swallow errors (handler absent in tests; unknown cap id is non-fatal).
            try:
                control_plane.set_capability_enabled(connector_id, True)
            except Exception:
                pass
            html = _callback_html_ok(connector_id)
            return HTMLResponse(content=html, status_code=200)
        else:
            html = _callback_html_error(connector_id, err_msg)
            return HTMLResponse(content=html, status_code=400)

    return integrations_callback_router


def _add_list_route(integrations_router: APIRouter) -> None:
    """Add the route that lists the connectors and their status."""

    @integrations_router.get("")
    async def get_integrations() -> Any:
        """List all connectors with their auth_type, configured, connected, and status fields.

        The Tavily/search connector entry also carries ``fallback_active`` (True when
        no web_search provider is registered, so browse_web/Playwright is the active
        fallback). The frontend reads it from GET /integrations to show a notice that
        web search is using the Playwright fallback. It is computed here so
        GET /integrations and the POST /credentials response agree.
        """
        from hachi.integrations.oauth_flow import all_connector_statuses

        statuses = await anyio.to_thread.run_sync(all_connector_statuses)

        fallback_active = True
        try:
            from hachi.gateway.shared_services import ProcessSharedServices

            _shared = ProcessSharedServices.instance()
            if _shared is not None:
                _pr = getattr(_shared, "provider_registry", None)
                if _pr is not None and hasattr(_pr, "get_search"):
                    fallback_active = _pr.get_search() is None
        except Exception:
            pass

        for entry in statuses:
            if isinstance(entry, dict) and entry.get("id") == "tavily":
                entry["fallback_active"] = fallback_active
        return statuses


def _add_oauth_start_route(integrations_router: APIRouter) -> None:
    """Add the route that starts a connector's OAuth flow."""

    @integrations_router.post("/{connector_id}/oauth/start")
    async def post_oauth_start(connector_id: str) -> Any:
        """Begin the OAuth2 flow for the given connector.

        Returns ``{"authorization_url": "<provider-authorize-url>"}`` so the
        frontend can open it in a popup window.

        Returns HTTP 404 for unknown connectors, HTTP 409 when the connector's
        client credentials (env vars) are not configured on this machine.
        """
        import re

        from hachi.integrations.oauth_flow import oauth_start

        if not re.match(r"^[a-z0-9_-]+$", connector_id):
            return error_response(400, "invalid_connector_id", "Connector id is not valid")

        try:
            result = oauth_start(connector_id)
        except ValueError as exc:
            return error_response(404, "unknown_connector", str(exc))
        except LookupError as exc:
            return error_response(
                409,
                "credentials_not_configured",
                str(exc),
            )
        return result


def _add_disconnect_route(integrations_router: APIRouter) -> None:
    """Add the route that disconnects a connector."""

    @integrations_router.post("/{connector_id}/disconnect")
    async def post_disconnect(connector_id: str) -> Any:
        """Revoke and delete stored OAuth2 tokens for a connector.

        Returns ``{"connected": false, "connector_id": "<id>", ...status...}``.
        Returns HTTP 404 for unknown connectors.
        """
        import re

        from hachi.integrations.connector_registry import get_connector
        from hachi.integrations.oauth_flow import connector_status, oauth_disconnect

        if not re.match(r"^[a-z0-9_-]+$", connector_id):
            return error_response(400, "invalid_connector_id", "Connector id is not valid")

        connector = get_connector(connector_id)
        if connector is None:
            return error_response(404, "unknown_connector", f"Unknown connector: {connector_id!r}")

        result = await anyio.to_thread.run_sync(lambda: oauth_disconnect(connector_id))
        status_info = connector_status(connector_id)
        return {**result, **status_info}


def _add_store_credentials_route(
    integrations_router: APIRouter, control_plane: GatewayControlPlane
) -> None:
    """Add the route that stores a connector's API-key credentials."""

    @integrations_router.post("/{connector_id}/credentials")
    async def post_credentials(connector_id: str, payload: dict[str, Any]) -> Any:
        """Store apikey credentials for a connector.

        Body: ``{"fields": {"<key>": "<value>", ...}}``

        Only keys declared in the connector's ``credential_fields`` are accepted.
        Returns the updated connector status dict (same shape as ``GET /integrations``
        entries) so the frontend can update the card immediately without re-fetching.

        Returns HTTP 400 for invalid connector id format.
        Returns HTTP 404 for unknown connectors.
        Returns HTTP 422 for undeclared field keys or empty values.
        """
        from hachi.integrations.oauth_flow import connector_status

        connector = lookup_connector(connector_id)
        if isinstance(connector, JSONResponse):
            return connector
        fields = checked_apikey_fields(connector, connector_id, payload.get("fields"))
        if isinstance(fields, JSONResponse):
            return fields

        await anyio.to_thread.run_sync(lambda: store_apikey_fields(connector_id, fields))

        # BB-11: live-reload search tools when Tavily credentials are stored so the
        # web_search tool activates in the CURRENT session without a restart.
        if connector_id == "tavily":
            try:
                await anyio.to_thread.run_sync(control_plane.reload_search_tools)
            except Exception:
                pass  # non-fatal; tools activate on next boot regardless

        # Expose search fallback status for the UI (contract C-SEARCHFALLBACK).
        _fallback_active = search_fallback_active()

        status_info = await anyio.to_thread.run_sync(lambda: connector_status(connector_id))
        return {
            "id": connector.id,
            "name": connector.name,
            "category": connector.category,
            "fallback_active": _fallback_active,
            **status_info,
        }


def _add_test_credentials_route(integrations_router: APIRouter) -> None:
    """Add the route that tests a connector's stored credentials."""

    @integrations_router.post("/{connector_id}/credentials/test")
    async def post_credentials_test(connector_id: str) -> Any:
        """Validate a connector's stored credentials with a bounded live probe.

        Returns ``{"ok": bool, "message": str}``. It never echoes the secret and
        never raises: a failed or timed-out probe yields ``ok: false`` with a short
        message. Connectors without a cheap probe report ``ok: true`` with a
        "stored; live test not available" message, so the UI still confirms the
        credential was saved.
        """
        connector = lookup_connector(connector_id)
        if isinstance(connector, JSONResponse):
            return connector
        return await anyio.to_thread.run_sync(lambda: probe_connector_credentials(connector_id))


def _add_delete_credentials_route(integrations_router: APIRouter) -> None:
    """Add the route that deletes a connector's API-key credentials."""

    @integrations_router.delete("/{connector_id}/credentials")
    async def delete_credentials(connector_id: str) -> Any:
        """Clear all stored apikey credentials for a connector.

        Returns the updated connector status dict.

        Returns HTTP 400 for invalid connector id format.
        Returns HTTP 404 for unknown connectors.
        Returns HTTP 422 if the connector is not an apikey connector.
        """
        import re

        from hachi.integrations.connector_registry import get_connector
        from hachi.integrations.oauth_flow import (
            clear_apikey_credentials,
            connector_status,
        )

        if not re.match(r"^[a-z0-9_-]+$", connector_id):
            return error_response(400, "invalid_connector_id", "Connector id is not valid")

        connector = get_connector(connector_id)
        if connector is None:
            return error_response(404, "unknown_connector", f"Unknown connector: {connector_id!r}")

        if connector.auth_type != "apikey":
            return error_response(
                422,
                "wrong_auth_type",
                f"Connector {connector_id!r} uses {connector.auth_type!r} auth, not apikey",
            )

        await anyio.to_thread.run_sync(lambda: clear_apikey_credentials(connector_id))

        status_info = await anyio.to_thread.run_sync(lambda: connector_status(connector_id))
        return {
            "id": connector.id,
            "name": connector.name,
            "category": connector.category,
            **status_info,
        }
