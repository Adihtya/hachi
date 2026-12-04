# Engineering standard

This folder says how Hachi's code is organized and written.
It applies to every change, whether a person or a coding agent writes it.
How to write docs, comments, and commit messages is in [the style guide](../style-guide.md).

## Pages

| Page | Covers |
|:--|:--|
| [Structure](structure.md) | The repository root, layers, packages, public APIs, size limits, naming, extension points, and where new code goes. |
| [Python](python.md) | Functions and classes, passing dependencies in, types, data models, errors, logging, configuration, concurrency, storage, and dependencies. |
| [TypeScript](typescript.md) | The web UI: feature folders, components, data from the gateway, state, styling, and types. |
| [Gateway API](api.md) | Where routes live, thin handlers, the error shape, versions, and naming. |
| [Tests](testing.md) | Layout, naming, fakes and mocks, and coverage. |

The decisions behind the standard are recorded in three ADRs:

- [ADR-0006](../architecture/adr/0006-lock-the-tech-stack.md) locks the tech stack to one tool per job.
- [ADR-0007](../architecture/adr/0007-keep-the-engine-synchronous.md) keeps the engine synchronous and uses asyncio only at the edges.
- [ADR-0008](../architecture/adr/0008-version-the-gateway-api.md) versions the gateway API under `/api/v1`.

## Rules for every change

These rules apply in both languages.
No tool catches all of them, so reviewers check them on every pull request.

### Write only what the task needs

- Don't add a parameter or option that nothing passes yet, or a wrapper that only forwards a call.
- Don't add an interface with one implementation, unless tests need a fake for it or it marks an extension point or a layer boundary.
- A helper with one caller is fine only when its name explains a concept the caller would otherwise spell out.
- Delete the code you replace.
  Don't leave the old version behind, commented out or behind a flag.

### Trust the types

- Validate data where it enters Hachi: an HTTP request, a settings file, a file on disk, or a model's output.
  Trust it after that.
- Don't add `None` checks, `isinstance` checks, or `try` blocks for cases the types already rule out.
- Don't add a fallback that hides a bug.
  If a state can't happen, let the code fail loudly when it does.

### Comments explain why

- A comment says why the code is the way it is, when the code can't say it.
- Don't restate the next line.
- Don't write history in code: no ticket ids, phase names, `NEW:`, or `FIXED:`.
  History belongs in git, the bug bank, and ADRs.
- Delete commented-out code.

### One way to do each job

- Search before you write, and extend the existing helper instead of writing a near copy.
- Each job has one approved tool, listed in ADR-0006.
  Don't add a second HTTP client, retry helper, path helper, or state library.
- When review finds two ways of doing the same thing, merge them.

## How the rules apply to existing code

Most of the code predates this standard, so the rules apply with a ratchet:

- New files meet every rule.
- A change to an existing file must not add a violation.
- Some rules cover the whole file you touch: docstring layout, and strict mypy for files under the 600-line limit.
  Fixing those in a file you touch is part of your change, not a drive-by edit.
- A file or function already over a size limit must not grow, except for up to 10 lines in a file for an import, a call into new code, or a registration line (see [the structure page](structure.md#file-and-function-size)).
  A fix that needs more puts the new code in a new module.
  In Python files, only lines of code count toward the allowance, so fixing docstrings never runs into it.
- The checks compare each changed file with its version at the merge base, so there is no baseline file: what the code looked like before the change is the baseline.
  A cleanup lowers it for every later change, and nothing can raise it.
  Size and complexity are compared function by function, and the other rules file by file.
- Each area gets a cleanup issue under #238.
  Structural moves, such as splitting a file or moving modules into a subpackage, happen in those cleanup pull requests and not inside a feature or a fix.
- A move changes no behavior.
  Findings that move with code from one changed file to another still count as existing, and a file whose only change is an import line doesn't count as touched.

## How each rule is checked

| Rule | Check | Status |
|:--|:--|:--|
| Writing in docs, comments, and messages | `scripts/check_prose.py` | Blocks in pre-commit, preflight, and CI. |
| Docstring layout in touched files | `scripts/check_docstrings.py` | Blocks in pre-commit and in CI on pull requests; advisory in preflight, whose `origin/main` may be stale. |
| Module layers | `import-linter` | Blocks in preflight and CI for `og_engine` and for the engine importing `cli`, `tui`, or `gateway`. The full layer table comes with the checks under #238. |
| Strict typing | `mypy` with `mypy-strict-gate.ini`, and `scripts/check_standard.py` for which files must be in it | Blocks for the files in the gate; the touched-file rule blocks like the docstring check. Over-limit files gaining type errors is checked in review. |
| Ruff rule groups, including no `print` outside `cli` and `tui` | `scripts/check_standard.py`, which runs the groups through ruff | Blocks like the docstring check. |
| File and function size | `scripts/check_standard.py`, with ruff's complexity rules | Blocks like the docstring check. |
| No environment reads outside the settings layer | `scripts/check_standard.py` | Blocks like the docstring check. |
| Public APIs of subpackages | `import-linter` contracts | Added with each subpackage's cleanup. |
| Tests pass | the full suite, in the `test` job in CI (Linux) and in `scripts/preflight.py` | Blocks in CI and preflight. CI also runs the frontend tests. |
| Coverage floor | `pytest --cov` with `fail_under` in `pyproject.toml` | Blocks in CI and preflight. |
| Frontend lint and format | Biome, with `scripts/check_standard.py --part frontend` for lint | Formatting blocks on every file in CI and preflight; new lint findings block like the docstring check. |
| Everything else | review, and the `code-standard-reviewer` agent in `.claude/agents/` | Applies now. |

Until a check lands, its rule still applies, and reviewers enforce it by hand.

## Changing the standard

The standard changes through a pull request that edits the page and adds an entry to [`DECISIONS.md`](../DECISIONS.md).
A change that reverses an ADR needs a new ADR that supersedes it.
If a rule is wrong for a real case, open an issue instead of working around it in code.
