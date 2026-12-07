# Rules for hachi.gateway

These rules add to the root `AGENTS.md` and the code standard in `docs/engineering/`, especially `docs/engineering/api.md`.
They cover the code in `src/hachi/gateway`, the REST service that the web UI, the client, the SDK, and channels call.

## Routes

- `fastapi_app.py` still holds most routes and is over 3,000 lines; the areas already moved are in `routes/`.
  Don't make it bigger.
- A new API area gets its own router module and schema module, included from `create_gateway_app`.
- A new tool registers with one entry in the `TOOL_SPECS` table in `src/hachi/tools/catalog.py`, so adding a tool doesn't edit the gateway.
  Put the tool itself in `src/hachi/tools`, and a value it needs from `boot_agent` in a `BootDeps` field.
- To add a route to an area that still lives in `fastapi_app.py`, move that area into its own router module first, in a separate pull request.
  The move changes no behavior: same paths, bodies, and status codes.
- Handlers stay thin: parse the request, call the engine or a gateway service, return a response model.
- A new route declares a response model, and its request body is a Pydantic model that forbids unknown fields.
- Errors are raised as typed exceptions and turned into the shared `ErrorResponse` shape by an exception handler.
  Don't raise `HTTPException` in new code; #240 fixes the existing ones.
- Blocking engine calls run through `anyio.to_thread.run_sync` (ADR-0007).
- Protected routes use the shared auth dependency.
  Don't check tokens or headers by hand.

## The contract

After any route change, regenerate the OpenAPI file and the frontend types in the same pull request (BB-4):

```bash
uv run hachi gateway-openapi --output openapi/hachi-openapi.json
npm run --prefix frontend generate:api
```

Routes move under `/api/v1` in one planned change (ADR-0008).
Until that lands, keep new routes beside the existing ones at the root path.
`/health`, `/readiness`, the OpenAI-compatible `/v1` routes, and the channel webhooks keep their paths for good.

## Layers

The gateway may import the engine.
The engine must not import the gateway; the existing exceptions in `pyproject.toml` are debt.
When the engine needs something from the gateway, define a protocol in `hachi.core` and implement it here.

## Security

The gateway binds to loopback by default, refuses another address unless a token is set, requires the token on protected routes, and checks user-supplied outbound URLs.
Changing the bind rules, the auth model, or how webhooks are trusted is a change to the security architecture, which is out of scope unless the maintainers ask for it.
