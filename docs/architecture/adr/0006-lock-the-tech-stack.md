# ADR-0006: Lock the tech stack to one tool per job

- Status: Accepted
- Date: 2026-12-04
- Deciders: Hachi maintainers
- Related: the code standard in [`docs/engineering`](../../engineering/README.md), #238, and the 2026-12-04 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

Coding agents write most of Hachi's code.
An agent picks whatever library it knows best for the task in front of it, so without a written list the codebase collects several tools for the same job.
That has already started: 23 modules import `httpx` for HTTP and 8 import `urllib.request`.
Every second tool doubles what a contributor has to learn, what a security review has to cover, and where a bug can hide.

## Decision

We will keep one approved tool for each job, listed below.
A pull request that adds a second tool for a listed job, or a new framework, needs a new ADR that supersedes this one.
A new runtime dependency also needs an agreed issue, as `AGENTS.md` requires.

Python (`src/hachi`):

| Job | Tool |
|:--|:--|
| Language | Python 3.11 and later; the minimum moves to 3.12 under #238 |
| Packaging and environments | `uv`, with `hatchling` as the build backend |
| HTTP server | FastAPI on Starlette, served by `uvicorn` |
| Validation at the edges | Pydantic 2 |
| Internal data | standard library frozen dataclasses |
| HTTP client | `httpx` |
| Running blocking code from async code | `anyio.to_thread.run_sync` (`anyio` comes with Starlette) |
| Platform folders | `platformdirs` |
| Form and file uploads in the gateway | `python-multipart` |
| Model provider SDK | `anthropic`; other providers through their OpenAI-compatible HTTP APIs with `httpx` |
| CLI | Typer, with Rich for output |
| Terminal UI | Textual |
| Relational storage | `sqlite3` from the standard library |
| Vector memory | `chromadb`, in the optional `memory` extra; SQLite with `sqlite-vec` replaces it (ADR-0009) |
| Secrets | `keyring`, with `cryptography` for the encrypted fallback |
| Reading and writing TOML | `tomllib` to read, `tomlkit` to write while keeping comments |
| Time zones | `zoneinfo`, with `tzdata` for Windows |
| Retries and circuit breaking | `src/hachi/core/resilience.py` |
| Logging | the standard `logging` module |
| Tracing | OpenTelemetry, in the optional `tracing` and `observability` extras |
| Images | Pillow |

Optional extras declared in `pyproject.toml` cover single jobs: `playwright` for browser automation, `tavily-python` for web search, `pypdf`, `python-docx`, and `openpyxl` for reading documents, and `python-pptx` for presentations.
They count as the approved tool for their job.

Web UI (`frontend`):

| Job | Tool |
|:--|:--|
| Language | TypeScript in strict mode |
| UI library | React 18; moves to React 19 under #238 |
| Build and dev server | Vite |
| Routing | TanStack Router, with TanStack Virtual for long lists |
| State | Zustand |
| API types | `openapi-typescript`, generated from the OpenAPI file |
| Styling | CSS Modules and the design tokens |
| Lint and format | Biome, added with the checks under #238 |
| Tests | Vitest, Testing Library, and jsdom |
| Runtime | Node 22.13 and later |

Tooling:

| Job | Tool |
|:--|:--|
| Python tests | `pytest`, with `pytest-xdist` for parallel runs; `pytest-cov` for coverage is added with the checks under #238 |
| Python lint and format | `ruff` |
| Type checks | `mypy` in strict mode |
| Module layers | `import-linter` |
| Dependency hygiene | `deptry` and `vulture` |
| Security scans | `bandit`, `pip-audit`, and the tracked-file secret scan |
| Commit hooks | `pre-commit` |

## Alternatives considered

1. List the stack as a default and allow alternatives with a reason in the pull request.
   Rejected because a reason in one pull request isn't visible to the next contributor, and the second tool stays after the reason is forgotten.
2. Don't document the stack.
   Rejected because agents can't follow a rule that isn't written down.

## Consequences

Positive: contributors and agents know which tool to use without asking, reviews can reject a second tool by pointing here, and the dependency and security surface stays small.

Negative / cost: changing a tool costs an ADR.
Existing second tools, such as `urllib.request` for HTTP, become cleanup work under #238.

Reversibility: low cost.
A superseding ADR changes any row.
