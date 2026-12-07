"""Strip the ``/api`` prefix the web UI puts in front of every gateway route.

The web UI calls ``/api/<route>`` (``frontend/src/lib/data/client.ts`` defaults
``API_BASE`` to ``/api``), while the gateway's own routes have no prefix
(``/sessions``, ``/config``, ...). Every front door that normally sits in front of the
gateway strips it: ``server.proxy['/api']`` in ``frontend/vite.config.ts`` and
``location /api/`` in ``frontend/nginx.conf.template``.

``hachi serve`` has no proxy. The gateway serves the built UI itself, on the same port,
so nothing stripped the prefix and every call the UI made returned 404 (BB-174).

What it does:

1. ``/api/<rest>`` is rewritten to ``/<rest>`` before routing, so the UI reaches the real
   routes. Paths without the prefix are untouched, so every existing API client, route,
   and OpenAPI path is unchanged. The scope is flagged with :data:`API_PREFIXED_SCOPE_KEY`
   so the SPA history fallback never answers a missing API route with ``index.html``.
2. No credentials are touched. The middleware never adds or replaces an ``Authorization``
   header, so the loopback token check keeps applying to every route.

Pure ASGI on purpose: ``BaseHTTPMiddleware`` buffers streaming bodies and would break the
SSE stream at ``GET /sessions/{id}/stream``, the same constraint ``TraceMiddleware`` has.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send

#: Prefix the web UI puts in front of every gateway route.
API_PREFIX = "/api"

#: ASGI scope key set on every request that arrived through :data:`API_PREFIX`.
API_PREFIXED_SCOPE_KEY = "hachi.api_prefixed"


class ApiPrefixMiddleware:
    """Strip the ``/api`` prefix that the bundled web UI calls the gateway through.

    Register with ``app.add_middleware(ApiPrefixMiddleware)`` only when the gateway itself
    serves the web UI. The middleware carries no credentials.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path: str = scope["path"]
            # `/api/` on its own names no route, so it keeps the normal 404 path.
            if path.startswith(API_PREFIX + "/") and len(path) > len(API_PREFIX) + 1:
                scope = self._rewrite(scope, path)
        await self.app(scope, receive, send)

    def _rewrite(self, scope: Scope, path: str) -> Scope:
        """Return a copy of ``scope`` whose path has the prefix removed.

        Args:
            scope: The incoming ASGI scope. The server owns it, so it is not modified.
            path: The scope's path, already known to start with the prefix.

        Returns:
            A new scope routed to the unprefixed path, flagged as API-prefixed.
        """
        new_scope: Scope = dict(scope)
        new_scope["path"] = path[len(API_PREFIX) :]
        raw_path = scope.get("raw_path")
        if isinstance(raw_path, bytes) and raw_path.startswith((API_PREFIX + "/").encode()):
            new_scope["raw_path"] = raw_path[len(API_PREFIX) :]
        else:
            # A percent-encoded prefix leaves the two paths inconsistent, and routing
            # reads `path`, so drop the optional raw path rather than let them disagree.
            new_scope.pop("raw_path", None)
        new_scope[API_PREFIXED_SCOPE_KEY] = True
        return new_scope
