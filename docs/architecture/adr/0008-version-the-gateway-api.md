# ADR-0008: Version the gateway API under /api/v1

- Status: Accepted
- Date: 2026-12-04
- Deciders: Hachi maintainers
- Related: the [gateway API page](../../engineering/api.md) of the code standard, #206, #238, and the 2026-12-04 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

The gateway serves its routes at the root path, such as `/sessions` and `/config`.
The web UI calls them under `/api`, and the dev proxy, the nginx config, and `hachi serve` each strip that prefix in their own way (#206 handles the `hachi serve` case).
The web UI, the `client` package, the SDK, and channels all depend on these paths, and nothing marks which version of the API a caller expects.
Without a version, the only safe way to change a response is to never change it.

## Decision

We will serve Hachi's own routes under `/api/v1`.
A breaking change to a route goes in a new version, and the old version keeps working until a release note announces its removal.
The first move is the one exception: the unversioned root paths stop working in the release that adds `/api/v1`, and `CHANGELOG.md` says so.
Keeping them as aliases would clash with the web app, whose pages use the same paths (such as `/approvals`) when the gateway serves the UI.
Hachi is before 1.0, where a minor release may include breaking changes.
When the gateway serves the web UI, an unknown path under `/api` returns a 404 error, never the web app's `index.html`.

A breaking change removes or renames a field, changes a field's type or meaning, or changes what a route does.
Adding a route, an optional request field, or a response field is not breaking and stays in the current version.

These routes keep their current paths, because something outside Hachi fixes them:

- `/health` and `/readiness`, which container health checks call.
- `/v1/chat/completions` and `/v1/models`, which follow the OpenAI API that existing clients expect.
- `/channels/{channel}/inbound`, the webhook URL users register with external services.

The move happens in its own pull request after #206 lands, and it updates the gateway, the OpenAPI file, the generated frontend types, the frontend's API base, the `client` package, the SDK, the dev proxy, and the nginx config together.

## Alternatives considered

1. Keep the routes unversioned and rely on the OpenAPI contract check.
   Rejected because the check stops accidental drift but gives no way to make an intended breaking change without breaking callers.
2. Version through a request header instead of the path.
   Rejected because a path version is visible in logs, proxies, and browser tools, and it needs no extra code in each caller.

## Consequences

Positive: every caller names the version it expects, breaking changes have a safe path, and the gateway's own routes are clearly separated from the compatibility routes.

Negative / cost: one migration that touches every caller at once, and a period where two versions run side by side whenever a breaking change happens.

Reversibility: medium.
The prefix is set when the routers are included in `create_gateway_app`, so the paths can change in one place, but every caller has to follow.
