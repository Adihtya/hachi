# Hachi documentation

This folder holds everything except the files GitHub expects at the repository root.
Start with the [README](../README.md) for what Hachi is and how to install it.

## Guides

- [Configuration](guides/configuration.md): every `settings.toml` key and environment variable, setting secrets on Windows, and the background daemon.
- [Cookbook](guides/cookbook.md): recipes for common tasks.
- [Memory](guides/memory.md): how Hachi remembers across turns and sessions.
- [Git sync](guides/git-sync.md): keep the memory graph in sync across devices.
- [Releasing](guides/releasing.md): cut and publish a release.

## Reference

- [ObjectGraph format](reference/objectgraph-spec.md): the `.og` format, the reasoning behind it, and how the reader and transpiler work.
- [Benchmark](reference/benchmark.md): how the `.og` token-savings number is measured.
- [Memory recall benchmark](reference/memory-benchmark.md): how well each memory backend finds what Hachi stored, with the current results.
- [`.og` security](reference/og-security.md): the trust tiers for skill files.
- [Normative spec](../spec/og-spec-v1.0.md) and its [conformance fixtures](../spec/conformance/README.md): the machine-checked definition of the format.

## How the project works

- [Architecture](architecture/README.md): the components, how a request flows through them, and the module layers.
- [Decisions](DECISIONS.md): the running log of settled decisions, newest at the bottom.
- [ADRs](architecture/adr/README.md): numbered records for major architectural choices.
- [Bug bank](bug-bank.md): past bugs and the rule each one left behind, worth reading before you debug.
- [Code standard](engineering/README.md): how code is organized and written, in Python and TypeScript, with the gateway API and test rules.
- [Writing style guide](style-guide.md): how to write docs, comments, commit messages, and UI text.

## Design

- [TUI spec](design/hachi-tui-spec.md) and [web UI requirements](design/hachi-web-ui-requirements.md).
- [Backend API gaps](web/backend-api-gaps.md): frontend features that still need gateway support.
- [Brand assets](brand/): the logo marks, app icon, and design tokens.

Running logs keep uppercase names (`DECISIONS.md`); everything else uses kebab-case.
