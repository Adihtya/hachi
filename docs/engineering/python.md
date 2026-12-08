# Python

This page says how Python code in `src/hachi` is written.
Where to put the code is in [the structure page](structure.md), and how to test it is in [the tests page](testing.md).

## Functions and classes

Write a plain function by default.
Use a class when the code owns state that outlives one call, or a resource with a lifecycle such as a connection, a file handle, or a thread.

- A class with only static methods is a module; write functions instead.
- A method that doesn't use `self` is a function.
- Prefer composition to inheritance.
  Inherit from library types that are made for it, such as Pydantic `BaseModel`, Textual widgets, Starlette middleware, `StrEnum`, `Protocol`, and `Exception`, and from Hachi's own error classes and extension bases.
  Don't build inheritance chains of your own classes to share code; pass a collaborator in instead.
- Define an interface with `typing.Protocol`.
  Use an abstract base class only when implementations must share code that lives in the base.
- Define an interface only when there are two implementations, when tests need a fake, or when it marks an extension point or a layer boundary.

## Dependencies are passed in

Don't keep mutable state at module level.
That rules out global caches, singletons, registries filled at import time, and the `global` statement.
Module-level constants (immutable values in `UPPER_CASE`) and the module's `logger` are fine.

A class receives what it uses through its constructor, and a function through its arguments.
Don't build a collaborator inside the code that uses it, and don't reach for a global to find one.

```python
# No: hidden dependency, hard to test
class SessionTitler:
    def title(self, history: list[Message]) -> str:
        client = get_default_llm_client()
        ...

# Yes: the caller decides
class SessionTitler:
    def __init__(self, client: LLMClient) -> None:
        self._client = client
```

Each entry point has one composition root that builds the objects and wires them together: a CLI command, the gateway app factory, the TUI app, and the daemon.
Tests build the same objects with fakes instead of patching module globals.

Use `functools.cache` only on pure functions whose result depends on nothing but their arguments.

## Types

Annotate every parameter and every return type, including `-> None`.

New files under `src/hachi` must pass strict mypy.
A file under `src/hachi` that you change must pass strict mypy as a whole and join the gate in `mypy-strict-gate.ini`, unless it is over the 600-line limit or the change only edits import lines.
A file over the limit is waiting for its cleanup issue, so a change there must not add type errors, and the cleanup makes it strict.
`scripts/check_standard.py` fails when a file that should be in the gate isn't, and the strict gate in CI type-checks every file listed.
Fixing the types or docstrings of a file you touch is part of the change, not a drive-by edit.

- Use `Any` only for data that hasn't been validated yet, such as raw JSON, and never in a public signature.
- A `cast` or `# type: ignore[code]` needs a comment that says why.
  A bare `# type: ignore` without a code is not allowed.
- Accept abstract types in parameters (`Sequence`, `Mapping`, `Iterable` from `collections.abc`) and return concrete types.
- Use `StrEnum` or `Literal` for a closed set of values, not plain strings.
- Write `X | None`, `list[str]`, and `dict[str, int]`.
  Once the minimum version moves to Python 3.12 (#238), write type aliases with the `type` statement and generics with the bracket syntax.

## Data models

Use Pydantic where data enters Hachi from outside, because that is where it needs validation:

- request and response bodies in the gateway
- settings files and environment values
- files read from disk
- model output and the tool arguments a model sends

Inside the engine, use frozen dataclasses:

```python
@dataclass(frozen=True, slots=True)
class TurnResult:
    reply: str
    tool_calls: tuple[ToolCall, ...]
    tokens_used: int
```

- Don't pass `dict[str, Any]` between functions.
  If data has a shape, give it a type.
  A `dict` is for a real mapping from keys to values of one type.
- Use `TypedDict` only to describe a dict that a library or a wire format requires.
- A validated Pydantic model may travel into the engine.
  Don't write a dataclass that copies it field for field.
- Use tuples or `frozenset` for collections inside frozen dataclasses.
- Return a new value instead of changing an argument.
  State for one turn goes in `TurnContext` (`src/hachi/core/agent/_turn_context.py`), which is frozen.

## Errors

Every Hachi exception derives from `HachiError` in `src/hachi/core/errors.py`.
Each domain has one base class there, such as `ConfigError` or `ToolError`, and specific errors subclass it.
Define a new domain base in `errors.py`; define specific errors next to the code that raises them.

- Signal failure by raising.
  Don't return `None`, `False`, or an error string to mean "it failed".
  `None` may mean "there is no value", such as a lookup that found nothing, when the docstring says so.
- Catch the narrowest exception you can handle.
- Catch `Exception` only at a boundary that must keep running, such as a loop turn, the app-level exception handlers in `create_gateway_app`, the job runner, a channel's message handler, the run loop of a thread Hachi owns, the top of a CLI command, or best-effort cleanup at shutdown.
  There, log it with `logger.exception`, turn it into the boundary's error result, and add a comment naming the boundary.
- Never write `except: pass`, and never swallow an exception without logging it.
- Keep the cause: `raise ConfigError("...") from exc`.
- Use `contextlib.suppress(SpecificError)` only for an expected and harmless case.
- Error messages follow the style guide: say what went wrong and what to do next.

## Logging and output

Each module that logs creates its logger once, at the top:

```python
logger = logging.getLogger(__name__)
```

- Only `cli` and `tui` print.
  `print` and Rich consoles are not allowed anywhere else, because the engine runs under the gateway, the daemon, and channels where there is no terminal.
  The engine returns data or emits events, and the edge formats them.
- Pass values as arguments so formatting is lazy and the message stays searchable: `logger.info("Loaded %d skills from %s", count, path)`, not an f-string.
- Use `debug` for detail while tracing a problem, `info` for state changes an operator cares about, `warning` for a problem Hachi recovered from, and `error` or `exception` when an operation failed.
- Never log secrets or tokens.
  Log user content and prompts only at `debug`.
- `setup_logging` in `src/hachi/core/obs/logging_setup.py` configures handlers.
  Only entry points call it.

## Configuration

Only the settings layer reads or changes environment variables.
Today that is `src/hachi/core/config/_loader.py`, which maps variables onto the settings models in `src/hachi/core/config/_settings.py`.
Everything else receives typed settings as arguments.

For a value that isn't a settings field yet, such as a provider credential resolved when it is used, call `read_env` from `hachi.core.config`.
`read_env(name, default)` returns what `os.environ.get(name, default)` would.
To change the environment of the running process, such as to make a key the user just entered visible to the next client build, call `set_env`, `unset_env`, or `set_env_default` from `hachi.core.config`.

`scripts/check_standard.py` fails when a change adds a use of `os.environ` or `os.getenv` outside `config/_loader.py`.
Two kinds of use are allowed, with `# standard: ignore[env]` and a reason on the line:

- the CLI entry point, which loads `.env` and checks `HACHI_DISABLE_DOTENV_AUTOLOAD` (BB-2)
- code that builds the environment for a child process, such as the sandbox or an MCP server

- A new setting is a field on a settings model, with a default and an entry in `docs/guides/configuration.md`.
- Resolve credentials when they are used, never at import (BB-8).
- Get paths from `get_hachi_paths()` in `src/hachi/core/config/_paths.py` (BB-5).
- In tests, build the settings object you need.
  Use `monkeypatch.setenv` only for code that still reads the environment itself.

## Concurrency

The engine is synchronous, and asyncio runs only in the gateway and channels.
[ADR-0007](../architecture/adr/0007-keep-the-engine-synchronous.md) explains why.

- Work that must outlive the call that started it, or survive a restart, goes on the job queue in `src/hachi/jobs/queue.py`.
- A thread belongs to the object that starts it, and that object stops and joins it on shutdown.
  Don't start a thread that nobody joins.
- Async code calls the engine through `anyio.to_thread.run_sync`.
  Don't call blocking code directly inside `async def`, and don't call `asyncio.run` inside the engine.
- State shared across threads is guarded by a lock that belongs to the object holding the state.

## Storage

Hachi stores data in SQLite through the standard `sqlite3` module.

- SQL lives only in stores, one per database, such as `src/hachi/core/sessions/_store.py`.
  A store returns typed dataclasses, not rows or dicts.
  When a store would pass the size limit, make it a package with one module per table or concern.
  Stores already over the limit, such as `src/hachi/core/sessions/_store.py` and `src/hachi/jobs/queue.py`, become packages in their cleanups; until then, put new queries in a new module next to the store that the store calls.
- Pass values as query parameters.
  Never format a value into an SQL string.
- Every schema change is a numbered migration with a test that upgrades a database from the previous version.
  Until the storage cleanup adds numbered migrations, use `apply_migrations` in `src/hachi/core/storage/_migrations.py` and add the upgrade test.
- Write files atomically through `src/hachi/core/storage/_atomic_io.py`, adding a function there when you need a format it doesn't cover, and use `pathlib.Path` for every path.

## Dependencies

- Add a runtime dependency only after the maintainers agree to it in an issue.
- Put an optional feature behind an extra in `pyproject.toml`, and import the package inside the function that needs it.
  When the package is missing, raise an error that names the extra to install.
- Each job has one approved library, listed in [ADR-0006](../architecture/adr/0006-lock-the-tech-stack.md).
  For example, HTTP calls use `httpx`, not `urllib.request` or `requests`.
- A version floor excludes versions with known vulnerabilities.

## Lint and format

- Line length is 100.
- Run `uv run ruff format` on the files you changed, never on the whole repo.
- `ruff check` runs `E`, `F`, `I`, `W`, `B`, and `UP` on the whole repo, and every finding blocks.
- `scripts/check_standard.py` runs these groups on the files a change touches under `src/hachi`, and fails when the change adds findings:
  - Bug finders (`RUF`, `PIE`, `PERF`, `PLE`, `PLW`, `BLE`, `ASYNC`, `DTZ`).
  - Cleanup (`SIM`, `C4`, `RET`, `ERA`, `ARG`, `FBT`).
  - Conventions (`N`, `PTH`, `T20`, `TID`, `ICN`, `TC`).
  - Security and annotations (`S`, `ANN`), and `PGH` for a bare `noqa` or `type: ignore`.
  - Size and complexity (`C901`, `PLR0911`, `PLR0912`, `PLR0913`, `PLR0915`) at ruff's default limits.
- `pyproject.toml` allows `print` in `cli` and `tui`, boolean flags in `cli`, where Typer declares them, and runtime imports for annotations in `cli` and `gateway`, where Typer and FastAPI read them.
- To see the findings in a file, run `uv run ruff check --select <rule> <file>`.
- A `# noqa` needs a rule code and a comment that says why.

Docstrings and comments follow [the style guide](../style-guide.md).
`scripts/check_docstrings.py` checks the docstring layout of every file you change under `src/`.
