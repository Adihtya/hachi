# Gateway API

This page says how routes in the gateway (`src/hachi/gateway`) are designed.
The gateway is a FastAPI app built by `create_gateway_app` in `src/hachi/gateway/fastapi_app.py`.
The web UI, the `client` package, the SDK, and channels all call it.

## The contract

The OpenAPI file in `openapi/hachi-openapi.json` is the contract between the gateway and its callers.
The frontend's types are generated from it.
Preflight and CI regenerate the file from the code, regenerate the types from the file, and fail when the committed types differ (BB-4).

When you change a route, regenerate both files in the same pull request:

```bash
uv run hachi gateway-openapi --output openapi/hachi-openapi.json
npm run --prefix frontend generate:api
```

## Where routes live

- Each API area has one router module and one schema module, under `gateway/routes/` and `gateway/schemas/`, named after the area: `sessions`, `config`, `setup`, `approvals`, `skills`, `channels`, and so on.
- A router module defines an `APIRouter` and its handlers, and nothing else.
  Its `build_<area>_router` function takes what the handlers need from `create_gateway_app`, such as the control plane, and returns the router.
  A large area adds its routes through `_add_<group>_routes` functions that the builder calls in order, so each function stays within the complexity limits.
- A schema module holds the Pydantic request and response models for its area.
- `create_gateway_app` builds the app, adds middleware and error handlers, and includes the routers.

Most routes and their models still live in `fastapi_app.py`, a file of over 3,000 lines; the areas already moved are in `gateway/routes/`.
The gateway cleanup issue under #238 moves them out one area at a time.
A move changes no behavior: the paths, request bodies, response bodies, and status codes stay the same, so callers see no difference.

## Handlers stay thin

A handler parses the request, calls the engine or a gateway service, and returns a response model.
It holds no business logic, so the same behavior is reachable from the CLI and tests without HTTP.

- A new route declares `response_model`, or a return type FastAPI can turn into one.
  Don't return a bare `dict`.
- A new route's request body is a Pydantic model with `extra="forbid"`, so a misspelled field fails instead of being ignored.
  Existing routes change this only in a new API version, because callers may send extra fields today.
- Blocking engine calls run through `anyio.to_thread.run_sync`, because the engine is synchronous ([ADR-0007](../architecture/adr/0007-keep-the-engine-synchronous.md)).
- Routes that need the API token use the shared auth dependency instead of checking headers themselves.

## Errors

Error responses use one shape, the `ErrorResponse` model:

```json
{"code": "session_expired", "message": "The session has ended. Start a new one.", "details": null}
```

- `code` is a stable, lowercase identifier that callers can branch on.
  Don't change or reuse one.
- `message` is for people and follows the style guide.
- `details` holds structured data about the error, or `null`.
- Raise a typed exception and let an exception handler build the response.
  Don't build error responses inside handlers, and don't raise `HTTPException` in new code.
- Today 46 places raise `HTTPException`, which returns FastAPI's default `{"detail": ...}` body that the web UI can't read.
  Issue #240 fixes that.
- Use status codes for what they mean: 400 for a bad request, 401 for missing auth, 403 for refused auth, 404 for a missing resource, 409 for a conflict, 410 for something gone for good, 422 for validation, 503 when Hachi isn't ready.

## Versions

Hachi's own routes move under `/api/v1` ([ADR-0008](../architecture/adr/0008-version-the-gateway-api.md)).
A breaking change to a `/api/v1` route goes in a new version instead of changing the old one.

These routes keep their paths, because something outside Hachi fixes them:

- `/health` and `/readiness`, which container health checks call.
- `/v1/chat/completions` and `/v1/models`, which follow the OpenAI API that existing clients expect.
- `/channels/{channel}/inbound`, the webhook URL that users register with external services.

Changes that don't break callers stay in the current version: a new route, a new optional field in a request, or a new field in a response.
Removing or renaming a field, changing its type, or changing what a route does is breaking.

## Naming

- Paths are plural nouns in lowercase, with hyphens between words: `/sessions/{session_id}/messages`.
- The HTTP method carries the verb.
  Use a verb in the path only for an action that isn't create, read, update, or delete, such as `/sessions/{session_id}/cancel`.
- JSON fields use `snake_case`, the same as the Python models.
- Times are ISO 8601 strings in UTC.
- A new route that returns a list that can grow returns an object with an `items` field, so paging can be added without a breaking change.
