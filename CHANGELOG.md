# Changelog

This file records notable changes to Hachi.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).
Until 1.0, a minor version can include breaking changes.

## Unreleased

## 0.2.0 - 2026-12-08

### Added

- The published wheel bundles the built web UI at `hachi/webui/dist`, so `hachi serve` works from a PyPI install without Node or a source checkout.
- `hachi serve --open` opens the web UI in your browser once the gateway answers readiness, and the guided setup hands off to it.
- `hachi serve` hands the gateway bearer token to the web UI in the URL fragment, and the page keeps it in `sessionStorage` for the tab and removes it from the address bar, so the UI can call protected routes without a proxy injecting the header.
- The web UI calls the gateway through the `/api` prefix under `hachi serve`: the gateway strips it in-process, as the Vite dev and nginx proxies do.
- `HACHI_NO_BROWSER=1` keeps the browser closed: `hachi serve --open` and the quickstart hand-off print the URL and keep serving.
- On the `sqlite` and `fts5_only` memory backends, the Memory screen lists the user profile, Hachi's directives, and the workspace facts from the memory files.
- On the `sqlite` and `fts5_only` memory backends, the user profile tools, `/remember`, and the memory API save to and delete from `profile.og`, `agent.og`, and the other memory files, with a limit of 25 facts per profile.
- On the `sqlite` and `fts5_only` memory backends, each turn starts with the user's profile, the agent's directives, and the newest facts from the memory files.
- A `sqlite` memory backend, the default, that keeps vectors with `sqlite-vec` next to the keyword index over the `.og` memory files.
- A memory recall benchmark (`uv run python -m benchmarks.memory_bench`) that scores each memory backend on 60 facts and 45 queries.
- A writing style guide in `docs/style-guide.md`, checked on every commit and in CI, where a finding now blocks the change.
- `pre-commit` hooks for writing style, commit messages, and ruff.
- Pull request checks for the title, the description, a linked issue, and commit messages.
- A policy for AI-assisted contributions in `CONTRIBUTING.md`.
- CI scans every tracked file for committed credentials and fails the build on a match.
- A docstring layout check (Google style) for files a change touches under `src/`.
- `scripts/check_standard.py` checks each change against the code standard's ratchet (size, complexity, added ruff rules, environment reads, and strict typing) in pre-commit, preflight, and CI.
- CI runs the Python test suite again, on Linux, with a coverage floor, and runs the frontend tests.
- Biome lints and formats the web UI, and `scripts/check_standard.py` fails on new frontend lint findings.
- `read_env` in `hachi.core.config` for reading one environment variable outside the settings models.
- A code standard in `docs/engineering/` for structure, Python, TypeScript, the gateway API, and tests, with ADRs that lock the tech stack, keep the engine synchronous, and version the gateway API.

### Changed

- The last step of `hachi quickstart` offers "Open web UI" first and defaults to it when a build exists.
  With no build it offers "Start Hachi TUI now" first, so a new install never points the browser at a URL that serves nothing.
- Semantic memory runs on SQLite: `memory.backend` defaults to `sqlite`, which needs the `memory` extra (`pip install 'hachi-og[memory]'`, or `uv sync --extra memory`).
  Without it, Hachi uses keyword search over the `.og` memory files, and `hachi doctor` says so.
  A settings file that still names `chroma` reads as `sqlite`.
- Skills are ranked by keyword search only.
- `CODEOWNERS` lists owners by area (core, the `.og` engine, the gateway, the web UI, CI and tooling, and the standard), so assigning an area is a one-line change.
- The session start hook reminds coding agents of the code standard and the command that checks it.
- `AGENTS.md` is now the main rules file for coding agents, and `CLAUDE.md` imports it.
- The architecture overview moved from `ARCHITECTURE.md` to `docs/architecture/README.md`.
- The code of conduct is now Contributor Covenant 3.0.
- The root docs were rewritten to follow the style guide, and claims were checked against the code.

### Fixed

- `hachi serve` waits for the gateway to answer readiness with a configurable 30 second budget, and reports an occupied port as its own error instead of a five second timeout.
- Under `hachi serve`, every call the web UI made to `/api/<route>` answers from the gateway instead of 404, and a missing API route answers 404 instead of the web app.
- The TUI opens on the chat with a focused composer and starter prompts at 80x24, instead of a dashboard with no text box and a demo transcript.
- Pasting an API key in `hachi quickstart` no longer waits on a locked macOS Keychain: the key is checked with the provider first, the keychain write is bounded, a store that does not answer falls back to the `0600` `config_dir/.env` file, and `HACHI_SECRET_STORE=dotenv` skips the keychain entirely.
- Without the `memory` extra, `/remember` and `POST /memory/facts` save to the memory files, `/remember` says so when a save fails, and the recall endpoint searches the memory files.
- `hachi backup` and `hachi restore` cover the memory files and the memory records; before, a backup held no long-term memory on the default backend.
- Without the `memory` extra, Hachi saves facts from conversations to the `.og` memory files and recalls them in later turns; before, it did neither.
- Without the `memory` extra, keyword memory search finds facts for natural questions; recall at 1 on the memory benchmark rose from 0.29 to 0.71.
- Validating a routing change (`POST /config/routing/validate`) reports when a capability is routed to a much pricier model than the default.
- Waking a durable run no longer logs a job queue failure on every call.
- The strict mypy gate checks types across Hachi's own modules; before, it read every `hachi` import as untyped.
- On Python 3.11, the setup wizard's arrow-key menu works instead of falling back to the numbered prompt, and the terminal is restored afterward.
- `hachi skill new` prints the created path on one line, so it can be copied.
- QA report file names keep the timezone of the time they were generated for.
- Garbled text in the TUI's schedule rows and the web UI's voice settings panel.
- Empty values now show the same marker in the CLI, the TUI, and the web UI.
- On Windows, unknown API paths return 404 instead of the web app.
- On Windows, the test suite no longer writes to an installed Hachi's settings, permissions, sessions, or memory.
- Recent jobs and interactions list newest first even when their timestamps are equal.

### Removed

- ChromaDB (ADR-0010): the `chroma` memory backend and its vault, the `memory.graph`, `memory.core_memory_max_entries`, and `memory.decay_half_life_days` settings, and the `chromadb` package.
  Facts in a ChromaDB vault aren't copied to the memory files.
- The `search_attachments` tool and its index.
- Internal audit, strategy, and planning documents.
- The old `TOKOBOROS_*` environment variables are no longer read.
  Rename any you still set to their `HACHI_*` names, such as `HACHI_SMTP_USER`.
