# Rules for hachi.core

These rules add to the root `AGENTS.md` and the code standard in `docs/engineering/`.
They cover the code in `src/hachi/core`, the foundation of the engine.

## Where code goes

- The target layout splits `hachi.core` into domain subpackages, listed in `docs/engineering/structure.md`.
  If the subpackage for your code exists, add the module there.
  If it doesn't exist yet, add the module at the top of `hachi.core`, named for its domain, and its cleanup moves it later.
- Don't create one of those subpackages, or move modules into it, inside a feature or a fix.
  Each subpackage is created by its cleanup issue under #238.
- Several modules here are over the 600-line limit, including `agent/_loop.py`, `memory/_session.py`, `mcp/_client.py`, `security/_permissions.py`, `llm/_client.py`, `config/_onboarding.py`, and `sessions/_store.py`.
  Don't make them bigger, except for up to 10 lines for an import, a call into new code, or a registration line.
  Put new code in a new module and call it from there.
- Shared fakes for core protocols go in `testing.py`, which only tests import.

## Layers

- `hachi.core` must not import the edges (`cli`, `tui`, `channels`) or the service layer (`gateway`, `client`, `sdk`).
  The known exceptions are listed in the `[tool.importlinter]` section of `pyproject.toml`.
  Don't add one; define a protocol in `hachi.core` and let the gateway implement it.
- `og_engine` may import `hachi.core`, so changes to what `hachi.core` exposes can affect skills.

## Runtime rules

- The engine is synchronous (ADR-0007).
  Don't write `async def` here, and don't call `asyncio.run`.
- Work that must outlive the call that started it goes on the job queue in `src/hachi/jobs/queue.py`.
  A thread belongs to the object that starts it, which joins it on shutdown.
- Per-turn state goes in `TurnContext` in `agent/_turn_context.py`, a frozen dataclass.
  Don't change shared loop state during a turn.
- Only the settings layer reads or changes environment variables (`docs/engineering/python.md` lists the exceptions).
  Elsewhere, call `read_env` from `hachi.core.config` inside the function that needs the value, never at import (BB-8), and `set_env`, `unset_env`, or `set_env_default` to change one.
  Never load `.env` here (BB-2).
- Don't print or use Rich here.
  Log through `logging.getLogger(__name__)`, and let the CLI or TUI format output.
- SQL lives only in stores such as `sessions/_store.py`, with parameters for every value.
  A store over the size limit becomes a package in its cleanup; until then, put new queries in a new module next to it that the store calls.
  A schema change needs a migration through `apply_migrations` from `hachi.core.storage` and a test that upgrades an existing database.
- Every exception derives from `HachiError` in `errors.py`.

## Security

Permissions, approvals, secrets, the sandbox, and the untrusted-content wrapper live here.
Changing how any of them decides what is allowed is a change to the security architecture, which is out of scope unless the maintainers ask for it.
Flag the need in an issue instead.
