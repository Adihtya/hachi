<p align="center">
  <img src="docs/assets/hachi-banner-readme.svg" alt="Hachi" width="780">
</p>

<div align="center">

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Status: pre-release](https://img.shields.io/badge/status-pre--release-orange.svg)](#project-status)

</div>

# Hachi

Hachi is an open-source agent engine that runs on your own machine.
Its skills are ObjectGraph (`.og`) files: plain text that is typed, versioned, and linted, so you can read and review everything the agent knows.
The loop enforces token and cost budgets between model calls, and permission checks run in code rather than in the prompt.

Hachi is pre-release, and the CLI and the `.og` format may still change between minor versions.

## Why Hachi

Personal agents tend to fail in two ways: third-party extensions that do more than they say, and self-learning that changes the agent's behavior without anyone reviewing it.
Hachi is designed around both.

| Problem | What Hachi does |
|:--|:--|
| Runaway spend | Caps tokens and cost per session and per turn. Before each model call, the loop estimates the worst-case cost and refuses the call if it would cross a cap. |
| Unreviewed self-learning | `save_skill` bumps the skill's version and appends a changelog entry instead of overwriting it. The linter and size limits bound what the agent can write, and `::assertion` blocks are checked before a learned procedure runs. Your own edits are never overwritten. |
| Exposed services | The gateway listens on localhost with bearer-token auth, and it refuses to run without auth on a public interface. Permission tiers decide each filesystem, shell, and MCP call when it happens. |
| Large skill libraries | The agent reads a short routing index first, then loads only the part of a skill that the task needs. |

## Install

### One-line install

The installer sets up `uv` and Python 3.11 or newer if you need them, puts `hachi` on your `PATH`, and starts the setup guide.
Until the first PyPI release, it installs Hachi from a source checkout.

On macOS and Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/OpenGigantic/hachi/main/install.sh | bash
```

On Windows, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/OpenGigantic/hachi/main/install.ps1 | iex
```

After `v0.1.0` is published to PyPI, you'll also be able to install with `uv tool install hachi-og` or `pipx install hachi-og`.

### From source

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).
You don't need an API key to develop or to run the tests.

```bash
git clone https://github.com/OpenGigantic/hachi && cd hachi
uv sync
uv run hachi quickstart   # choose a model provider and add a key
uv run hachi              # start chatting
```

### Web UI

The web UI needs Node.js 22 and npm.

For development, with hot reload and `/api` proxied to the gateway:

```bash
uv run hachi gateway                          # terminal 1
cd frontend && npm ci && npm run dev          # terminal 2
```

For a production build that `hachi serve` hosts:

```bash
cd frontend && npm ci && npm run build
cd ..
uv run hachi serve          # http://127.0.0.1:8787
uv run hachi serve --open   # the same server, then the UI in your browser
```

`hachi serve --open` opens the browser only after the gateway answers readiness, so the page is never a dead tab.
Set `HACHI_NO_BROWSER=1` to print the URL instead, for a machine with no display.
`hachi quickstart` offers the same hand-off as its first option when it finds a build.

Use `npm ci` rather than `npm install`, so `package-lock.json` doesn't change.

### Other commands

```bash
uv run hachi doctor          # diagnostics; add --live to test the API key, --fix to repair
uv run hachi skill benchmark # measure the token numbers below
```

## The `.og` format

Agents look things up rather than reading top to bottom, and `.og` is built for that.
A file starts with a routing index the agent can read for about 30 tokens, and then the agent loads only the node a task needs.

```og
::meta
  title: Software Engineer Sub-Agent
  version: 1.0.0
  scope: worker

::index
  # node-id             | type    | scope | conf | keywords
  identity              | concept | all   | 1.0  | persona, engineer
  execution-protocol    | concept | all   | 1.0  | rules, constraints

::node[execution-protocol]
->[:role=rule]
::dense
Never deviate from the assigned task. Read first, then act.
::steps
1. Read the files the task references
2. Execute with the minimum number of tool calls
::assertion
  trigger: after[write_file]
  check: file_exists == true
  on-fail: ->[:retry limit=1] current_step
::end
```

Three parts of the format make the agent's skills reviewable:

- `::dense` and `::full` let the agent read a summary and load the details only when it needs them.
- `::assertion` makes preconditions executable, so a learned procedure is checked before it runs.
- `::changelog` records each change the agent makes to a skill as a versioned entry.

Read the [specification](spec/og-spec-v1.0.md), the [conformance suite](spec/conformance/README.md), or the [paper](https://arxiv.org/abs/2604.27820), which we wrote.

### Token use

On the bundled skills (72 nodes, about 16,000 tokens in all), routing a sample query through the index reads 248 tokens, 98.5% fewer than putting every skill in the prompt.
That figure assumes routing finds the right node, and retrieval quality is measured separately.
Below about 30,000 tokens of skills, a cached prompt that holds every skill costs about the same, so routing pays off as a library grows.
Run `uv run hachi skill benchmark` to measure it yourself, and see the [benchmark notes](docs/reference/benchmark.md) for the method.

## Architecture

```
   CLI / TUI          Gateway (REST+SSE)      Channels            Web UI
       │                     │                   │                  │
       └─────────────────────┴─────────┬─────────┴──────────────────┘
                                       ▼
                            ┌─────────────────────┐
                            │    Orchestrator     │  session boot, wiring,
                            │                     │  shared services
                            └──────────┬──────────┘
                                       ▼
                            ┌─────────────────────┐
                            │   ExecutionLoop     │  reason → act → observe
                            │  ┌───────────────┐  │
                            │  │ budget checks │  │  refuses a call that
                            │  │ compaction    │  │  would cross a cap
                            │  └───────────────┘  │
                            └────┬───────────┬────┘
                                 │           │
                   ┌─────────────▼──┐   ┌────▼──────────────┐
                   │  ToolRegistry  │   │  BaseLLMClient    │
                   │  built-in and  │   │  any provider     │
                   │  MCP tools     │   │                   │
                   └─────────────┬──┘   └───────────────────┘
                                 │
                   ┌─────────────▼──────────────────────────┐
                   │  Guards, always in the call path       │
                   │  PermissionGate · net_guard ·          │
                   │  memory_guard · untrusted_content      │
                   └────────────────────────────────────────┘
```

`import-linter` enforces the module layers, and CI fails on a violation.
Entry points (`cli`, `tui`, `channels`) may import the service layer (`gateway`, `client`), which may import the engine (`core`, `og_engine`, `tools`), but never the other way around.
The [architecture overview](docs/architecture/README.md) covers the rest.

## Features

### Safety

- Permission tiers: `sandbox`, `guided`, and `unrestricted`.
- Path and shell checks at call time, and a guard against server-side request forgery.
- Cost caps per session and per turn, a daily spend ledger, and rate limits per sender.
- Third-party content that looks like a prompt injection is wrapped and labeled as data before the model reads it.

### Skills

- Bundled `.og` skills, found with BM25 search and optional embeddings.
- `save_skill` bumps the version and appends a changelog entry.
- Lint and `::assertion` checks before a skill runs.
- Usage tracking, stale-skill detection, and a graph view.

### Surfaces

- A Textual TUI with streaming and interrupts.
- A FastAPI gateway and a React web UI.
- Telegram, Slack, Discord, and WhatsApp channels.
- An OpenAI-compatible `/v1/chat/completions` endpoint.

### Models and integrations

- Anthropic, OpenAI-compatible APIs, OpenRouter, Groq, DeepSeek, Gemini, and local Ollama.
- Google Workspace (Gmail, Drive, Calendar), Notion, Slack, and MCP servers.
- A REST adapter configured with `.og` files.
- Browser automation, vision, and voice.

### Memory

- Facts in `.og` files you can read and edit, with keyword search, and semantic search with the `memory` extra (`pip install 'hachi-og[memory]'`).
- A bounded user profile.
- Episodic recall and a knowledge graph.
- A nightly gardener that only appends.

The [guides](docs/guides/) cover configuration, memory, recipes, and syncing with git.

## Security

| Control | Behavior |
|:--|:--|
| Gateway auth | Requires a bearer token, compared in constant time. `HACHI_GATEWAY_NO_AUTH=1` is refused on any address other than localhost. Only `/`, `/health`, `/readiness`, and the OAuth callback skip auth. |
| Defaults | If `device-permissions.og` is missing or malformed, Hachi uses the `sandbox` tier. |
| Credentials | Stored in the OS keyring and read when a call needs them, never at startup. |
| Memory writes | Content from untrusted sources waits in quarantine until you approve it. |
| CI | `security-audit` and `pip-audit` block pull requests, and `bandit` reports without blocking. |
| Secret scan | CI and `scripts/preflight.py` scan every tracked file for committed credentials and fail on a match. The scan doesn't cover git history. |

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Project status

Hachi is pre-release.
The one-line installers and the source install work today.
The package isn't on PyPI yet, so `uv tool install hachi-og` and `pipx install hachi-og` won't work until the first beta, `v0.1.0`, which will ship with a changelog and a signed release.
Until 1.0, treat a minor version bump as possibly breaking.

## Documentation

- [Configuration](docs/guides/configuration.md): every environment variable and `settings.toml` key.
- [Memory](docs/guides/memory.md): how Hachi remembers across turns and sessions.
- [Cookbook](docs/guides/cookbook.md): recipes for common tasks.
- [Benchmark](docs/reference/benchmark.md): how the token numbers are measured.
- [Decisions](docs/DECISIONS.md): settled choices and the reasons for them.
- [Bug bank](docs/bug-bank.md): past bugs and the rule each one left behind.
- [All docs](docs/README.md).

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first.
A new `.og` skill is the easiest first contribution: about 30 lines, no Python, and linted in CI.

```bash
uv run python scripts/preflight.py          # the full gate
uv run python scripts/preflight.py --quick  # a faster subset while you work
```

Hachi is built with the help of AI agents, so `AGENTS.md`, `CLAUDE.md`, and `.claude/` are tracked on purpose.
You don't need any of them to contribute.

## License

Hachi is licensed under [Apache-2.0](LICENSE); see also [NOTICE](NOTICE).
You may use, modify, and redistribute it, including commercially.
We chose it over MIT for its patent grant (section 3) and because it withholds trademark rights (section 6).

The name and logo are not licensed, as [TRADEMARK.md](TRADEMARK.md) explains.
Forks are welcome, but a fork can't present itself as the official Hachi.

The `.og` specification and the paper are separate works under CC BY 4.0.
