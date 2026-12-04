# Changelog

This file records notable changes to Hachi.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).
Until 1.0, a minor version can include breaking changes.

## Unreleased

### Added

- A writing style guide in `docs/style-guide.md`, checked on every commit and in CI, where a finding now blocks the change.
- `pre-commit` hooks for writing style, commit messages, and ruff.
- Pull request checks for the title, the description, a linked issue, and commit messages.
- A policy for AI-assisted contributions in `CONTRIBUTING.md`.

### Changed

- `AGENTS.md` is now the main rules file for coding agents, and `CLAUDE.md` imports it.
- The architecture overview moved from `ARCHITECTURE.md` to `docs/architecture/README.md`.
- The code of conduct is now Contributor Covenant 3.0.
- The root docs were rewritten to follow the style guide, and claims were checked against the code.

### Fixed

- On Windows, unknown API paths return 404 instead of the web app.
- On Windows, the test suite no longer writes to an installed Hachi's settings, permissions, sessions, or memory.
- Recent jobs and interactions list newest first even when their timestamps are equal.

### Removed

- Internal audit, strategy, and planning documents.
