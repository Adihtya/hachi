# Tests

This page says how Hachi's tests are organized and written.
The rules in `AGENTS.md` come first: never weaken a test to get to green, and for every bug write a failing test, then the fix, then a bug bank entry.

## Layout

Python tests are split by kind, and unit tests mirror the source tree:

```
tests/
  unit/          one module or class at a time, mirroring src/hachi
    core/
      memory/
        test_vault.py      tests the vault in hachi.core.memory
  integration/   several real components together
  e2e/           Hachi as a running process: the CLI or the gateway
  fixtures/      shared data files
  conftest.py    hermetic setup for every test
```

| Kind | Tests | May use |
|:--|:--|:--|
| Unit | One module or class through its public API. | Fakes for its collaborators, `tmp_path`. No network, no real model. |
| Integration | Real components wired together, such as the gateway app with real stores, or the loop with a fake model. | `tmp_path` databases, the FastAPI test client, fakes only at the outside edges. |
| End to end | The CLI or gateway as a separate process. | A temporary Hachi home and a fake model server. |

A unit test file mirrors the path of the module it tests, but imports through the package's public API like any other code.
Unit tests for the repo tooling in `scripts` and `qa` go in matching `scripts` and `qa` folders under the unit tests.

Today the 332 test files sit side by side in `tests/`.
They move into this layout with the cleanup of the area they test.
New test files go in the new layout.
The suite runs with `--import-mode=importlib`, so test files in different folders may share a name, and the folders need no `__init__.py`.

Frontend tests sit next to the code they test, as described on [the TypeScript page](typescript.md#tests).

## Naming

- A test file is named after the module or behavior it tests: `test_vault.py`, `test_session_resume.py`.
  Never name it after a ticket, a phase, or an audit, as in `test_p2_03b_benchmark_suite.py` or `test_backend_fixes_issues.py`.
- A test function names the behavior it checks, as a sentence: `test_expired_session_returns_410`, `test_writer_refuses_paths_outside_the_vault`.
- A regression test names the behavior too, and its docstring cites the bug bank entry: `"""BB-127: ..."""`.

## Writing a test

- Test through the public API, and assert what a caller can observe: return values, raised errors, stored data, emitted events, HTTP responses.
  Don't assert on private attributes or on how many times an internal function ran.
- Arrange, act, assert, in that order, with one behavior per test.
- Use `pytest.mark.parametrize` for the same behavior over several inputs instead of copying the test.
- Each test sets up its own state and leaves nothing behind, so tests pass in any order and in parallel.
- A test must pass the same way every time.
  Don't sleep to wait for something, and don't compare values that change between calls, such as timestamps or random ids.
  Inject a clock or a fake instead.

## Fakes and mocks

Replace only what Hachi doesn't control:

- the network and external services
- the model provider
- the clock and random values
- subprocesses and the OS keyring

Don't patch Hachi's own functions or classes to make a test pass.
If code is hard to test without that, pass the dependency in instead (see [the Python page](python.md#dependencies-are-passed-in)).

- Prefer a small fake class that implements the protocol over `unittest.mock.Mock`.
  A fake fails loudly when the protocol changes, and a mock doesn't.
- Shared fakes for core protocols live in `src/hachi/core/testing.py`.
  Fakes used by one test file stay in that file.
- Use `tmp_path` for files and databases.
  Never touch the user's real Hachi folders: `tests/conftest.py` points `HOME`, `USERPROFILE`, and the XDG folders at a temporary directory for every test.
- Never `patch.dict(sys.modules)` over a package with a compiled extension, such as `tokenizers` (BB-3).

## Coverage

`pytest --cov` measures line coverage over `src/hachi`, and fails when the total is below the floor in `[tool.coverage.report]` in `pyproject.toml`.
The `test` job in CI runs the suite this way on Linux, and so does the blocking test step in `scripts/preflight.py`.

The floor only goes up.
When your change raises the total by a point or more, raise `fail_under` to the new total, rounded down, in the same pull request.
Never lower it to make a change pass.
A new module comes with its own tests in the same pull request.

## Running tests

```bash
uv run pytest -q                             # the full suite
uv run pytest -q tests/test_checkpoints.py   # one file
npm run --prefix frontend test               # the frontend
```

Run the full suite before you say a change is done, and report the real counts.
Add `--cov` to see coverage and check the floor, as CI does.
Preflight runs it in one process, because a few tests that measure timing fail when workers compete for the CPU.
