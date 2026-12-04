## What and why

<!-- What does this change, and why? Keep it to what a reviewer can't see in the diff. -->

Closes #

## How you tested it

<!-- Paste real output, such as the pytest pass and fail counts. "Should work" isn't a test result. -->

## AI use

<!-- Which AI tools did you use, and for what? Write "None" if you didn't use any. You're responsible for every line either way. -->

## Checklist

- [ ] `uv run python scripts/preflight.py` passes.
- [ ] For a bug fix, a failing regression test came first, then the fix, then an entry in `docs/bug-bank.md`.
- [ ] The diff contains only what this pull request needs.
- [ ] The code follows the code standard in `docs/engineering/`, and it doesn't make existing code worse.
- [ ] New code has tests that go through public APIs and mock only what Hachi doesn't control.
- [ ] No new runtime dependency without an agreed issue.
- [ ] A gateway route change regenerates `openapi/hachi-openapi.json` and the frontend API types (`npm run --prefix frontend generate:api`).
- [ ] Text follows the writing style guide in `docs/style-guide.md`.
