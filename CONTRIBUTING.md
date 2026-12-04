# Contributing to Hachi

Thanks for helping.
Hachi is pre-release, so the code moves quickly and reviews come back fast.
This page covers how to set up, what we expect in a pull request, and how we review.

## Set up

You don't need an API key to develop or to run the tests.

```bash
git clone https://github.com/OpenGigantic/hachi && cd hachi
uv sync --extra dev                         # Python 3.11+; uv installs it if needed
uv run pre-commit install                   # checks each commit: writing style, message, ruff
uv run pytest -q                            # about 4,700 tests, a few minutes
uv run python scripts/preflight.py --quick  # the fast gate: ruff, mypy, skill lint, eval
```

You'll run the quick gate most often.
CI runs the full gate, `uv run python scripts/preflight.py`.

To use the agent itself, run `uv run hachi quickstart` and add a model provider key.
The [README](README.md) explains what Hachi is.

## Before you start

Check the [issues](https://github.com/OpenGigantic/hachi/issues) first, so two people don't build the same thing.

1. Search open issues and pull requests for your bug or idea, including different wordings.
2. If someone is already on it, comment on their issue and offer to help instead of starting a parallel one.
3. If nothing exists, open an issue that describes the problem or the plan, and say you're working on it.
4. Link your pull request to the issue with `Closes #123`.
5. If you stop working on it, say so on the issue so someone else can pick it up.

A pull request needs a linked issue, and CI checks for one.
Maintainers can add the `trivial` label to skip the check for typo fixes and small doc corrections.

Don't open a public issue for a security vulnerability.
Follow [SECURITY.md](SECURITY.md) instead.

## Using AI tools

You can use AI tools to write code, tests, and docs.
You are responsible for every line you submit, as if you had typed it yourself.

- Say how you used AI in the pull request description; the template has a section for it.
- Read and understand all of the change, and be ready to explain any line in review.
- Run the gate yourself and paste the real output.
- Keep the change small and focused on the issue.

We close pull requests that look unreviewed without a full review.
Signs include code the author can't explain, APIs that don't exist, unrelated edits, and descriptions that don't match the diff.
One careful pull request is worth more to us than ten generated ones.

## Where to ask

- Questions and ideas: an issue with the `question` label.
- Bugs: the [bug report template](.github/ISSUE_TEMPLATE/bug_report.md).
- Security vulnerabilities: [SECURITY.md](SECURITY.md), not an issue.
- Conduct concerns: <conduct@opengigantic.com>.

## Finding something to work on

A new `.og` skill is the easiest first contribution: about 30 lines, no Python, and linted in CI.
Look at `src/hachi/default_skills/` for examples and at the [format reference](docs/reference/objectgraph-spec.md) for the tags.

Issues labeled `good first issue` are scoped and include a file path and an acceptance criterion.
For anything larger, agree on the approach in the issue before you write a lot of code.

## Your first pull request

1. Fork the [repository](https://github.com/OpenGigantic/hachi) on GitHub.
2. Clone your fork and add the original as `upstream`:

   ```bash
   git clone https://github.com/YOUR_USERNAME/hachi.git
   cd hachi
   git remote add upstream https://github.com/OpenGigantic/hachi.git
   ```

3. Update `main` and create a branch:

   ```bash
   git fetch upstream
   git switch main
   git merge --ff-only upstream/main
   git switch -c fix/short-description
   ```

4. Make your change, then run the checks:

   ```bash
   uv sync --extra dev
   uv run python scripts/preflight.py
   ```

5. Stage only the files your change needs, then commit and push:

   ```bash
   git add path/to/changed-file
   git commit -m "fix(scope): describe the change"
   git push -u origin fix/short-description
   ```

6. Open a pull request against `OpenGigantic/hachi` `main`, fill in the template with real test output, and link the issue.

## Branches and pull requests

Branch from `main`, and keep each pull request to one logical change.

```
main                 protected; never commit to it directly
feat/<short-name>    a new capability
fix/<short-name>     a bug fix
docs/<short-name>    documentation only
chore/<short-name>   tooling, dependencies, CI
```

- Write commit messages as [Conventional Commits](https://www.conventionalcommits.org/) in the imperative mood, such as `fix(net-guard): reject CGNAT addresses`.
  The commit hook checks the format.
- Keep the diff to what the title says.
  Drive-by refactors, renames, and reformatting make review harder, and we'll ask you to split them out.
  Type and docstring fixes that the code standard requires for a file you touch are part of the change.
- A reviewer should be able to hold the whole change in their head.
  If the description needs three unrelated paragraphs, it's three pull requests.

## Tests

Tests are a contract.

- A bug fix starts with a failing test.
  Write the test, watch it fail for the right reason, and then fix the code.
- Don't weaken, skip, or delete a test to make CI pass.
  If a test is wrong, say so in the pull request and change it on purpose.
- Run the full suite with `uv run pytest -q` before you say you're done.
  Regressions that cross modules are the usual way things break here.
- A passing test proves what it asserts and nothing more.
  If your commit message says the gate now catches something, a test has to exercise exactly that.

The [bug bank](docs/bug-bank.md) has several entries where the code change was right but the sentence describing it was wrong.

## Module layers

The packages form three layers:

```
edges    cli, tui, channels                          entry points
service  gateway, client, sdk                        the REST surface
engine   core, og_engine, tools, jobs, integrations  the foundation
```

A layer may import the layers below it, never the ones above.
`import-linter` blocks the gate when `og_engine` imports anything but `core`, or when the engine imports `cli`, `tui`, or `gateway`; the full table is checked once the work in #238 lands.
Route a call across layers through a protocol that the lower layer owns.
If a new import across layers seems unavoidable, raise it in the issue first, and the maintainers decide whether it gets a commented `ignore_imports` entry in `pyproject.toml`.

`deptry`, `vulture`, and the ruff complexity counts are advisory for now.
Don't refactor to fix them inside a feature or a fix; the cleanups under #238 handle them.

## Code style

The code standard in [`docs/engineering`](docs/engineering/README.md) covers how code is organized and written: structure, Python, TypeScript, the gateway API, and tests.
Read the page for the area you change before you start.
The essentials:

- PEP 8 with 100-character lines, enforced by ruff.
- Type hints on every function signature, and strict mypy for files you change that are under 600 lines.
- Files under 600 lines, functions within ruff's complexity limits, and code in the package for its domain.
- Pydantic where data enters Hachi, frozen dataclasses inside, and exceptions derived from `HachiError`.
- Docstrings on public functions and classes, in Google style.
  The commit hook and CI check the layout of every docstring in a file you change under `src/`.
- The commit hook and CI also run `scripts/check_standard.py`, which compares your change with its merge base for file size, complexity, the added ruff rules, environment reads, and strict typing.
- `pathlib.Path` for filesystem paths instead of plain strings.
- One responsibility per module.

Existing code doesn't meet every rule yet.
Your change must not make it worse, and cleanups happen in their own pull requests under #238.

Format only the files you touched, with `uv run ruff format <paths>`.
Don't run `ruff format` on the whole repo; it reflows about 100 files and buries the real change.

## Writing

Docs, docstrings, comments, commit messages, pull requests, and user-facing text follow the [writing style guide](docs/style-guide.md).
In short: write for the reader, use plain words, skip em dashes and selling words, use American spelling, and put each sentence on its own line in Markdown.
`scripts/check_prose.py` checks the mechanical rules on every commit and in CI.

## Contributing `.og` skills

1. Use the full tag set, such as `::meta`, `::index`, `::dense`, `::full`, `::steps`, and `::assertion`.
2. Give every node `keywords`, so search can find it.
3. Add `::assertion` blocks for a skill's preconditions; they run before the skill does.
4. Keep `::dense` within its budget, because the linter rejects an over-long summary.
5. Lint the skill with `uv run hachi skill lint src/hachi/default_skills/`.

## Decisions and the bug bank

Record settled decisions in [`docs/DECISIONS.md`](docs/DECISIONS.md).
A major architectural choice that needs a comparison of alternatives gets a numbered ADR in [`docs/architecture/adr/`](docs/architecture/adr/README.md): copy `0000-template.md` and add it to the index.

When you fix a bug worth remembering, add an entry to the [bug bank](docs/bug-bank.md) with the symptom, the root cause, a one-line rule, and the test that locks it.

## AI agent files

Maintainers work with AI coding agents, so `AGENTS.md`, `CLAUDE.md`, and `.claude/` are tracked on purpose.
`AGENTS.md` holds the rules every agent follows, and `.claude/` holds hooks that apply to maintainer sessions.
You don't need any of them to contribute; the gate is what counts.

## License

By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE); see also [NOTICE](NOTICE).
Section 5 of the license covers contributions, so there is no separate CLA.

Contributing doesn't grant rights to the project's name or logo, which the license withholds in section 6.
See [TRADEMARK.md](TRADEMARK.md).
