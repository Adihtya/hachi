# AGENTS.md

Instructions for coding agents working on Hachi.
Every agent tool reads this file, and `CLAUDE.md` imports it.
These rules take precedence over your defaults.
If a rule makes a task impossible, stop and ask instead of working around it.

Hachi is an autonomous agent engine whose skills are ObjectGraph (`.og`) files.
A request flows from the CLI to the Orchestrator, the ExecutionLoop, the ToolRegistry, and then the LLM.

## Commands

```bash
uv sync --extra dev                         # install dev dependencies
uv run pre-commit install                   # run the commit checks locally
uv run python scripts/preflight.py          # the full gate, same checks as CI
uv run python scripts/preflight.py --quick  # skips the full test suite and the frontend build
uv run python scripts/check_standard.py     # the code standard's ratchet on your changes
uv run pytest -q                            # the full test suite
uv run hachi run                            # start the Textual TUI
uv run hachi doctor                         # diagnostics and resolved paths
```

On Windows, if a `.exe` shim breaks pytest or mypy with OS error 4551, run `python -m pytest` or `python -m mypy` instead (BB-1).

## Verify before you report

A change you can't verify doesn't land.
Run the gate yourself and report what it actually printed, including test pass and fail counts.

## Rules

1. Git is the safety net.
   - Before you start, report any uncommitted work that was already there, so it isn't mixed up with yours.
   - Commit only when asked or at a natural stopping point, using Conventional Commits.
   - Never amend, rebase, force-push, or `reset --hard` existing commits without permission.
   - Never push to `main` or `master` without the maintainer's explicit OK in the current conversation.
   - If something breaks and two attempts don't fix it, stop and report the last known-good commit.
2. Tests are a contract.
   - Never weaken, skip, comment out, or delete a test to get to green.
     Fix the code instead.
   - For every bug, write a failing regression test first, then fix the code, then add an entry to `docs/bug-bank.md`.
   - Assert real, observed behavior.
   - Run the full test suite before you say you're done, and report the real counts.
     Scoped runs miss regressions that cross modules.
3. Stay in scope.
   - Change only what the task needs, with no drive-by refactors, renames, or reformatting.
     Type and docstring fixes that the code standard requires for a file you touch are part of the task.
   - Never run `ruff format` on the whole repo, because it reflows about 100 files.
     Format only the files you touched.
   - Never delete functionality, edge-case handling, validation, or comments unless asked.
     Flag them instead.
   - Search for existing code before writing new logic, and reuse it.
   - Don't add a dependency without asking.
4. Check library APIs instead of guessing.
   Read the installed package source or the official docs, especially for `anthropic`, `textual`, and `fastapi`, and respect the version pins in `pyproject.toml`.
5. Report the real state.
   If you're stuck, blocked, or unsure, say so.
   Never claim a success you haven't seen, especially on Windows.
   Solve the stated problem without over-engineering it.

## Security rules

These have no exceptions.

- Never call `subprocess` with `shell=True`.
- Never prompt for credentials while the Textual app starts.
  Resolve credentials when they're used.
- Never load `.env` from core or library code.
  Only the CLI entry point loads it, and `HACHI_DISABLE_DOTENV_AUTOLOAD=1` turns that off (BB-2).
- Never change shared loop state during a turn.
  Per-turn state goes in `TurnContext`, a frozen dataclass.
- Put background work on the job queue in `src/hachi/jobs/queue.py` instead of starting threads that nobody waits for.

## Code

The code standard is in `docs/engineering/README.md`.
Read the page for the area you change before you write code, and the rules file in that folder if there is one (`src/hachi/core`, `src/hachi/gateway`, and `frontend` have their own `AGENTS.md`).
The rules agents break most often:

- Put code in the package for its domain.
  Once a subpackage declares `__all__`, import it only through its `__init__.py`.
  Don't name a module `utils`, `helpers`, `misc`, `common`, `shared`, or `manager`, or end its name with one of those words.
- Keep files under 600 lines and functions within ruff's complexity limits.
  Don't make a file or function that is already over a limit bigger, except for up to 10 lines in a file for an import, a call into new code, or a registration line.
- Don't move or split existing modules inside a feature or a fix.
  That happens in the cleanup issues under #238.
- Write a plain function by default, and a class only when it owns state or a lifecycle.
  Pass dependencies in, and don't keep mutable state at module level.
- Use Pydantic where data enters Hachi and frozen dataclasses inside the engine.
  Don't pass `dict[str, Any]` between functions.
- Raise exceptions derived from `HachiError`, and catch `Exception` only at a documented boundary.
- Log with `logging.getLogger(__name__)`.
  Only `cli` and `tui` print.
- Read or change environment variables only in the settings layer; elsewhere call `read_env` or `set_env` from `hachi.core.config` (exceptions are in `docs/engineering/python.md`).
- Keep the engine synchronous; asyncio belongs in the gateway and channels (ADR-0007).
- Use the approved tool for each job (ADR-0006), and don't add a second one.
- Annotate every signature.
  A file you change under `src/hachi` must pass strict mypy unless it is over the 600-line limit or you only changed its imports.
- Don't write speculative code, checks the types already rule out, comments that restate the code or record history, or a near copy of an existing helper.
- Test through public APIs, and mock only what Hachi doesn't control: the network, the model, the clock, randomness, subprocesses, and the OS keyring.

## Writing

Every docs page, docstring, comment, commit message, pull request, and user-facing string follows `docs/style-guide.md`.
The essentials:

- Don't use em dashes.
  Use a period, comma, colon, or parentheses.
- Don't use selling words, filler, or internal jargon.
  The lists are in `scripts/prose_rules.toml`.
- Address the reader as "you", and use American spelling.
- In Markdown, use sentence-case headings, put each sentence on its own line, and skip emoji, bold list openers, and `---` dividers.
- Write Google-style docstrings that describe what the code does now, not its history.
- In code, cite only bug bank (`BB-n`) and ADR ids, and name files and symbols instead of line numbers.
- Leave `.og` skills, system prompts, and tool descriptions as they are unless the task is about them, because changing them changes agent behavior.

`scripts/check_prose.py` checks these rules on every commit and in CI.

## Read before you decide

- `docs/bug-bank.md` lists past bugs and the rule each one left behind.
  Read it before debugging, and add an entry for every bug you fix.
- `docs/architecture/README.md` maps the entry points, the loop, memory, permissions, the gateway, the frontend contract, CI, and the module layers.
  `import-linter` blocks new imports across layers: the engine must not import `cli`, `tui`, or `gateway`, and `og_engine` depends only on `core`.
- `docs/engineering/` is the code standard: structure, Python, TypeScript, the gateway API, and tests.
- `docs/DECISIONS.md` and `docs/architecture/adr/` hold settled decisions.
  Don't reopen them; record new ones there.
- `docs/reference/objectgraph-spec.md` defines the `.og` format.
- `CONTRIBUTING.md` covers conventions and the pull request flow.

The CLI entry point is `src/hachi/cli/main.py`, CI is defined in `.github/workflows/ci.yml`, and `docs/README.md` indexes the rest of the docs.

## Out of scope unless asked

Don't build these unless the maintainer asks.
Flag the need instead.

- Multi-tenant support.
  Hachi is single-tenant by design, and other code relies on that.
- Encryption at rest, or any other change to the security architecture.
- Desktop and mobile apps, until the product is stable.
- New runtime dependencies.
  Propose them first instead of adding them to `pyproject.toml`.
- Compatibility shims for the old `tokoboros` name.
  It was removed on purpose, and tracked code and docs stay free of it.
