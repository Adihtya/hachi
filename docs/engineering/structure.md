# Code structure

This page says where code lives in Hachi and how packages relate to each other.
Read it before you add a file, a folder, or a package.

## The repository root

Every top-level entry is listed here.
A new top-level file or folder needs a reason in the pull request and a row in this table.
Tool configuration goes in `pyproject.toml` when the tool supports it.

| Entry | Holds |
|:--|:--|
| `src/hachi/` | The Python package. |
| `tests/` | The Python test suite. |
| `frontend/` | The web UI (React and TypeScript). |
| `docs/` | Everything people read, except the files GitHub expects at the root. |
| `scripts/` | Repo tooling: the preflight gate, the prose and docstring checks, and pull request checks. |
| `openapi/` | The generated OpenAPI file, the contract between the gateway and the frontend. |
| `spec/` | The normative `.og` spec and its conformance fixtures. |
| `benchmarks/` | The `.og` token benchmark, the memory recall benchmark, and the cost baseline. |
| `qa/` | The pytest metrics plugin and the isolated runtime fixtures. |
| `design-system/` | The design bundle that design tools read. |
| `.claude/` | Claude Code hooks and role subagents. |
| `.github/` | Workflows, issue and pull request templates, and editor agent instructions. |
| `AGENTS.md`, `CLAUDE.md` | Rules for coding agents. `CLAUDE.md` imports `AGENTS.md`. |
| `README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `TRADEMARK.md`, `LICENSE`, `NOTICE` | The files GitHub and package indexes expect at the root. |
| `pyproject.toml`, `uv.lock` | Python packaging, dependencies, and tool configuration. |
| `mypy-strict-gate.ini` | The list of files held to strict mypy. |
| `conftest.py` | Loads the `qa` metrics plugin for the whole test run. |
| `install.sh`, `install.ps1`, `hachi`, `hachi.bat` | Installers and the launchers that run the CLI from the project's virtual environment. |
| `Dockerfile`, `docker-compose.yml`, `.dockerignore` | The container build. |
| `settings.example.toml` | An annotated example of the user settings file. |
| `.gitattributes`, `.git-blame-ignore-revs`, `.gitignore`, `.pre-commit-config.yaml`, `.secret-scan-allowlist`, `CODEOWNERS` | Git, blame, commit hook, secret scan, and review settings. |

## Layers

The packages form three layers.
A layer may import the layers below it, never the ones above.

| Layer | Packages | Role |
|:--|:--|:--|
| Edges | `cli`, `tui`, `channels` | Entry points and transports. They parse input, call the service or engine, and format output. |
| Service | `gateway`, `client`, `sdk` | The REST surface and the code that consumes it. |
| Engine | `core`, `og_engine`, `tools`, `jobs`, `integrations` | The agent itself. It knows nothing about how it is called. |

`import-linter` checks part of this today: `og_engine` imports only `core`, and the engine doesn't import `cli`, `tui`, or `gateway`.
The known exceptions are listed, with a reason each, in the `[tool.importlinter]` section of `pyproject.toml`.
One more exception isn't listed yet: `src/hachi/tools/messaging_tools.py` imports the senders in `hachi.channels`.
A contract for the full table comes with the checks under #238, with that import listed as debt.

Don't add an exception to make a change pass.
Route the call through a protocol that the lower layer owns instead.

## Packages group by domain

A package holds one domain: the code that changes together for one reason.
Group by what the code is about (memory, permissions, sessions), not by what kind of code it is (models, helpers, managers).
The gateway is the one exception, described below, because every API area has exactly one router and one set of schemas.

`hachi.core` is the main case.
It has 74 modules side by side today.
The target layout splits it into these subpackages, and each cleanup issue under #238 moves one of them:

| Subpackage | Holds | Modules that move there |
|:--|:--|:--|
| `core.agent` | The execution loop and what one turn needs. | Done in #253: `loop.py`, `turn_context.py`, `prompt_composer.py`, `tool_results.py`, `sub_agent.py`, `workflow_composer.py`, and `idempotency.py` (now each with a `_` prefix), and `lease_manager.py` (now `_leases.py`) |
| `core.llm` | Model clients, model routing, and cost. | Done in #254: `llm.py` (now `_client.py`), `unofficial_providers.py`, `cost.py`, and `cache_observability.py` (now each with a `_` prefix), and the `routing` subpackage (now `_routing`) |
| `core.providers` | The provider adapters for every modality (models, speech, search, storage, embeddings) and their registry. | Stays its own subpackage: it serves more than models, so it doesn't belong in `core.llm` |
| `core.memory` | Storing, indexing, and recalling memory. | Done in #255: the former `memory.py` (now `_session.py`), the `memory_*.py` modules except `memory_guard.py`, `conversation_memory.py`, `graph_recall.py`, and `user_profile.py` |
| `core.security` | Permissions, approvals, secrets, sandboxing, rate limits, and untrusted input. | Done in #256: `permissions.py`, `approvals.py`, `sandbox.py`, `net_guard.py`, `secret_scanner.py`, `secret_store.py`, `credential_vault.py`, `untrusted_content.py`, `memory_guard.py`, `archive_safety.py`, and `rate_limit.py`, now each with a `_` prefix |
| `core.sessions` | Session persistence and titles. | Done in #257: `session_store.py` (now `_store.py`) and `session_titler.py` (now `_titler.py`) |
| `core.config` | Settings, paths, and first-run setup. | Done in #258: `settings.py`, `paths.py`, `timezones.py`, `onboarding.py`, and `suggestion_chips.py` (now each with a `_` prefix), `config_loader.py` (now `_loader.py`), and `config_validate.py` (now `_validate.py`) |
| `core.skills` | `.og` packs, their index, and their history. | Done in #259: `og_pack.py`, `pack_index.py`, `bundled_packs.py`, `community_packs.py`, `skill_packs.py`, `og_history.py`, `assertion_eval.py`, `models.py`, and `constants.py`, now each with a `_` prefix |
| `core.events` | The event taxonomy, the event bus, and the read models built from events. | Done in #260: `event_bus.py` (now `_bus.py`), `runtime_events.py` (now `_taxonomy.py`), and `runtime_read_models.py` (now `_read_models.py`) |
| `core.storage` | Atomic writes, file locks, undo checkpoints, migrations, and file storage. | Done in #261: `atomic_io.py`, `file_lock.py`, `checkpoints.py`, and `migrations.py` (now each with a `_` prefix), and `files/store.py` (now `_files.py`) |

These modules stay at the top of `hachi.core`:

- `errors.py`, because every domain raises Hachi errors.
- `resilience.py`, the one retry and circuit-breaker helper for every domain (ADR-0006).
- `display.py`, the display constants that the CLI, the TUI, and the client share.
- `testing.py`, the shared fakes for core protocols.
- `_lazy_exports.py`, which loads each subpackage's public names when they're first used.

#262 places the remaining modules:

| Module | Home |
|:--|:--|
| `oauth.py`, `validators.py`, `rest_adapter.py` | `hachi.integrations`, under the same names (done) |
| `integrations.py` | `hachi.integrations.runtime` (done) |
| `mcp_client.py` | a new `core.mcp` subpackage, as `_client.py` (done) |
| `tracing.py` | `core.obs.tracing` (done) |
| `search_cache.py` | `core.providers.search_cache` (done) |
| `browser.py`, `voice.py`, `notifier.py` | a new `core.devices` subpackage, each with a `_` prefix (done) |
The existing `eval`, `obs`, and `runtime` subpackages keep their names.

A move:

- Updates every import in the same pull request.
  Don't leave a re-export at the old path, because a second import path for the same thing never goes away.
- Changes no behavior.
  Moved code keeps its baseline entries under its new path, and the touched-file rules don't apply to files whose only change is an import line.
- Updates every doc and `AGENTS.md` file that names the old path.

The same rule applies elsewhere:

- `gateway`: one router module per API area under `gateway/routes/`, and one schema module per area under `gateway/schemas/` (see [the gateway API page](api.md)), with the app factory wiring them together.
- `cli`: one module per command group under `cli/commands/`, and `cli/main.py` only builds the Typer app.
- `tui`: one module per screen or widget.

## Public APIs

A subpackage declares its public API in its `__init__.py` with `__all__`.
Code outside the subpackage imports only names in that list, and an `import-linter` contract in `pyproject.toml` enforces it.
Modules that only the subpackage uses start with an underscore, such as `_bus.py`, and nothing outside the subpackage imports them.
A test may import a private module to test or patch what's in it.

A `hachi.core` subpackage loads its public names lazily, through `lazy_exports` in `src/hachi/core/_lazy_exports.py`.
Its `__init__.py` imports none of the subpackage's modules when it runs:

```python
# hachi/core/events/__init__.py
from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.events._bus import EventBus
    from hachi.core.events._taxonomy import RuntimeEvent

_EXPORTS = {
    "EventBus": "_bus",
    "RuntimeEvent": "_taxonomy",
}

__all__ = ["EventBus", "RuntimeEvent"]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
```

```python
# Elsewhere
from hachi.core.events import EventBus          # yes
from hachi.core.events._bus import EventBus     # no: private module
```

Reading a name imports the module that defines it and returns its current value.
So importing a subpackage loads only the modules whose names you use, subpackages that import each other can't fail on import order, and a patch on a name in its private module also applies to code that imports the name from the subpackage.
Patch the private module, such as `hachi.core.events._bus.EventBus`, not the subpackage: undoing a patch on the subpackage writes the saved value into it, where it hides later patches on the module.
An error inside a module that loads this way is raised as an `ImportError` with the original error as its cause, because Python would otherwise report only that the name can't be imported.
Type checkers read the names from the `TYPE_CHECKING` block and never see the `__getattr__`, which would make them accept any name imported from the subpackage.
`tests/unit/core/test_package_exports.py` checks these rules, and that the `TYPE_CHECKING` block, `_EXPORTS`, and `__all__` list the same names.
`hachi.core.memory` predates this and still imports its modules when it loads.

This applies to each subpackage once its `__init__.py` declares `__all__`, which its cleanup adds.
Until then, import from the module that defines the name, such as `from hachi.core.resilience import RetryPolicy`.

Use absolute imports everywhere.
Relative imports (`from . import x`) are not allowed.

## File and function size

A source file has at most 600 lines, including comments and docstrings.
A frontend component file should stay under 250 lines.
When a file grows past the limit, split it by responsibility, not by line count: one router per API area, one command group per module, one class and its helpers per module.

Functions stay within ruff's default limits: a complexity of 10, 12 branches, 50 statements, 5 arguments, and 6 return statements.
Keyword-only arguments count toward the 5.
When a function needs more, group the related arguments into a dataclass.

A file or function already over a limit must not grow, with one allowance: a change may add up to 10 lines to such a file for an import, a call into new code, or a registration line.
Everything else the change needs goes in a new module.
In a Python file, growth counts lines of code: docstrings, comments, and blank lines don't count, because a change must fix the docstrings of every file it touches.
A change inside an over-limit function, such as a bug fix, may add up to 10 statements to it; its complexity, branches, returns, and arguments must not grow.
`scripts/check_standard.py` checks all of these against the merge base of each change.

## Naming

- Modules and packages are nouns that say what they hold: `session_store`, `permissions`, `memory`.
- Functions and methods are verbs: `load_settings`, `record_turn`, `resolve_provider`.
- Classes are nouns: `SessionStore`, `PermissionGate`.
- Booleans read as yes-or-no questions: `is_enabled`, `has_credentials`, `should_retry`.
- Don't abbreviate, except for standard terms such as `id`, `url`, `http`, `llm`, `db`, and `og`.
- Don't name a module `utils`, `helpers`, `misc`, `common`, `shared`, or `manager`, or end its name with one of those words.
  A helper lives in the domain that uses it, and a helper used by several domains gets a module named for what it does, such as `atomic_io`.
  No module in `src` uses these names; the last one, `lease_manager.py`, became `agent/_leases.py`.
- Test files are named after the behavior or module they test, never after a ticket, phase, or audit (see [the tests page](testing.md)).

## Extension points

Hachi grows by adding model providers, integrations, tools, and channels.
The target is the same shape for each kind: one protocol that defines it, one registry that holds the installed implementations, and one registration line per implementation.
Registry tables are tuples or frozen mappings, not lists that code appends to at import.

| Kind | Protocol | Registry today | One implementation lives in |
|:--|:--|:--|:--|
| Model provider | `AIProvider` in `src/hachi/core/providers/base.py` | `ProviderRegistry` in `src/hachi/core/providers/registry.py` | one module in `providers` |
| Integration | none yet; `ConnectorDef` in `src/hachi/integrations/connector_registry.py` describes the connection | the `CONNECTORS` list in the same module | one folder, such as `src/hachi/integrations/notion` |
| Tool | the schema and function pair that `ToolRegistry` in `src/hachi/core/agent/_loop.py` registers | the `TOOL_SPECS` table inside `boot_agent` in `src/hachi/gateway/orchestrator.py` | one module in `src/hachi/tools` |
| Channel | `ChannelAdapter` in `src/hachi/channels/base.py`, an abstract base class | none yet; `src/hachi/cli/commands/channel.py` builds the Telegram and WhatsApp adapters | one module in `src/hachi/channels` |

Adding one means adding its module or folder, with its own tests, and one registration line.
A tool's line goes in `orchestrator.py` even though that file is over the size limit; it is covered by the 10-line allowance.
The tools and channels cleanups move the registration tables into their own modules, and the integrations and channels cleanups add the missing protocols and registries.

Beyond that line, an implementation must not need edits to the loop, the gateway, or another implementation.
If it does, the protocol is missing something: extend the protocol in its own pull request first.

## Where new code goes

1. Find the domain the code belongs to, and put it in that package.
2. If no domain fits, the code may be a new domain.
   Propose the package in the issue before you write it.
3. If two domains need the same helper, it belongs in the lower layer, in a module named for what it does.
4. Code that only tests use goes in `tests/`, or in `src/hachi/core/testing.py` when tests in several areas share a fake for a core protocol.
