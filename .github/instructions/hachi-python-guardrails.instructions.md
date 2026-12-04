---
description: "Use when editing Python code in hachi, including core runtime, CLI, TUI, tools, and tests. Enforces project coding conventions, runtime safety guardrails, and validation expectations."
name: "Hachi Python Guardrails"
applyTo: "**/*.py"
---
# Hachi Python guardrails

- Follow `AGENTS.md` and the code standard in `docs/engineering/`; this file is a short summary of them.
- Target Python 3.11+ syntax and typing.
- Keep line length at 100 and maintain existing Ruff-compatible style.
- Annotate every function signature, and add docstrings for public functions and classes.
- Prefer focused modules and small functions over broad multi-purpose files.
- Use `pathlib.Path` for filesystem paths.

## Runtime and security rules

- Do not introduce `subprocess` calls with `shell=True`.
- Do not add interactive credential prompts during Textual boot.
- Resolve credentials lazily at call time and return actionable missing-token errors.
- Avoid mutating shared loop prompt state per turn; use turn-scoped context patterns.
- Prefer durable queued background work over fire-and-forget daemon threads.

## Change and verification expectations

- Keep behavior and public APIs stable unless the task explicitly requests a change.
- Add or update focused tests under `tests/` for behavior changes.
- Before finishing a change, run the gate, `uv run python scripts/preflight.py`, and report the real test counts.
- On Windows, if editable install lock breaks pytest, use:
  - `PYTHONPATH=src uv run --with pytest --no-project pytest -q`
