# Security policy

## Supported versions

| Version | Supported |
|:--|:--|
| Latest on `main` | Yes |

Hachi is pre-1.0.
We fix security issues on `main` only, and there are no backport branches yet.

## Reporting a vulnerability

Don't report security issues in public GitHub issues.
Email security@opengigantic.com instead, and include:

- A description of the vulnerability.
- Steps to reproduce it, or a minimal proof of concept.
- The affected component, such as `src/hachi/gateway/fastapi_app.py`, the permission gate, or the credential store.
- The impact you expect.

We acknowledge reports within 48 hours and send a triage decision within 7 days.
Remote code execution, credential leaks, and permission-gate bypasses are critical, and we fix them first.

## Disclosure

We follow coordinated disclosure.
Please give us 90 days to investigate and ship a fix before you disclose publicly.
We credit researchers by name or alias in the release notes, unless you'd rather stay anonymous.

## Scope

In scope:

- Permission gate bypass: any way to run an OS command or write to the filesystem outside the roots declared in `device-permissions.og` (`src/hachi/core/permissions.py`).
- Credential exposure: secrets leaking through logs, API responses, error messages, or the session transcript (`src/hachi/core/session_store.py`).
- Gateway authentication bypass: any condition that skips the bearer-token check in `src/hachi/gateway/fastapi_app.py`.
- Session isolation failures: one session's data readable from another session or from the gateway's event stream.
- Sub-agent privilege escalation: a delegated sub-agent using tools outside the scoped tool registry it was given (`src/hachi/core/sub_agent.py`).
- Supply chain: a skill pack that installs without the user's consent, once pack installation ships.

Out of scope (open a regular issue for these):

- Rate limiting or denial of service against a gateway you host locally.
- Attacks that need physical access to the machine.
- Social engineering of the user.

## Trust model

Hachi is built for a single operator: one trusted person per machine or server.
It is not multi-tenant, so don't expose one Hachi gateway to several users.

### Memory isolation

Every ChromaDB collection (`core_memory`, `user_profile`, `agent_profile`, and `delegation_log`) is shared across the whole install.
`MemoryVault` accepts an `account_id` that prefixes collection names per account, but nothing passes one yet.
`boot_agent` creates the vault without an `account_id`, and the `principal` in `TraceContext` is a fixed placeholder (`src/hachi/gateway/orchestrator.py`).

With one operator, this is safe, because a normal install has only one authenticated principal.
With a second user, it isn't: both would share one `user_profile` and `core_memory`, so each could recall the other's personal data.

Before adding a second user or tenant:

1. Pass the authenticated principal through to `MemoryVault` as its `account_id`.
2. Add the account to the `ProcessSharedServices` fingerprint, so each account gets its own shared vault.

The `MemoryVault` docstring in `src/hachi/core/memory/_vault.py` and the single-tenant entry in [docs/DECISIONS.md](docs/DECISIONS.md) explain the design.
Multi-tenant isolation is a long-term roadmap item.

## How Hachi is built for security

- Installing a skill never runs code.
  `.og` files are data, read by a pure-Python parser.
- The permission gate (`src/hachi/core/permissions.py`) checks filesystem roots and shell allowlists when each call happens, not in the prompt.
- Credentials live in the system keyring through `keyring`.
  Reading a key from a project `.env` file is a fallback for development only (`src/hachi/core/llm.py`).
- Writes to memory from untrusted content are scanned by `src/hachi/core/memory_guard.py` and quarantined until the user approves them.
- The container image runs as an unprivileged `hachi` user (UID 10001, no extra groups), and the gateway never needs root.

## Security checks in CI

| Check | Tool | Runs on | When it fails |
|:--|:--|:--|:--|
| Dependency advisories | `pip-audit` | push and pull request | Blocks pull requests, and only warns on `main` |
| Static analysis, medium severity and up | `bandit -ll` | push and pull request | Reports only, until the existing findings in `src/` are resolved |
| Application audit | `hachi security-audit` | push and pull request | Blocks on high and medium findings |

The application audit also scans every tracked file for committed credentials (`hachi security-audit --scan-tree`), in CI and in `scripts/preflight.py`.
It doesn't cover git history.

### Dependency advisories

Last audited on 2026-11-16.

| Package | Version | Status |
|:--|:--|:--|
| `aiohttp` | 3.14.5 (was 3.13.5) | Fixed. 3.13.5 had 31 advisories (12 high, 14 moderate, 5 low), and 3.14 fixes the high-severity ones. |
| `cryptography` | 50.0.2 (was 49.0.0) | Fixed. `CVE-2026-69247` (high, PKCS#7 Bleichenbacher) is fixed in 50.0.0. |
| `starlette` | 1.3.1 | No open advisories for this version. |
| `chromadb` | 1.5.9 | Optional, in the `memory` extra. No fixed release exists. Four open advisories; see below. |

`aiohttp` comes in through chromadb and kubernetes, so only with the `memory` extra; Hachi never imports it, and `uv.lock` holds its version.
`cryptography` is a direct dependency, so its minimum was raised to 50.0.0 in the published package metadata, not only in the lock file.

#### chromadb advisories

The chromadb package is installed only with the optional `memory` extra (`pip install 'hachi-og[memory]'`), so a default install doesn't include it.
Version 1.5.9 is the newest release and has four open advisories, two of them critical:

| Advisory | What it is |
|:--|:--|
| `CVE-2026-45829` | Code injection before authentication, through a model repository sent to a server endpoint with `trust_remote_code` |
| `CVE-2026-45833` | Code injection through the same server endpoint, after authentication |
| `CVE-2026-45830` | Reads, writes, and deletes across tenants on a server deployment |
| `CVE-2026-45831` | `SimpleRBACAuthorizationProvider` doesn't scope permissions by tenant, database, or collection |

All four are defects in chromadb's HTTP server API (`/api/v2/...`), which Hachi doesn't use:

- Hachi creates only `chromadb.PersistentClient`, which runs in-process with no listener and no `/api/v2` routes.
- It never imports `chromadb.HttpClient` and never runs `chroma run`.
- It never sets `trust_remote_code`.
- It is single-tenant, so the two tenant-isolation advisories don't apply.

`tests/test_dependency_policy.py` locks in the first three points, so adding server mode, an HTTP client, or `trust_remote_code` fails CI.

That doesn't make the dependency safe in general.
With the `memory` extra, the vulnerable code is still installed, and an advisory that affects the embedded client would apply right away.
Re-audit on every chromadb release.
ADR-0009 replaces chromadb with SQLite, which removes it entirely.

To ignore an advisory in CI, add `--ignore-vuln <ID>` to the `pip-audit` step in `.github/workflows/ci.yml`, with a comment that links the public tracking issue.
Don't add an ignore without one.

#### The embedding model

The `sqlite` memory backend embeds text with `all-MiniLM-L6-v2`.
The first time it embeds, Hachi downloads two files, the ONNX model and its tokenizer, from Hugging Face at a pinned revision, and keeps them in its cache folder.
Each file is checked against a SHA-256 hash pinned in `src/hachi/core/memory/_embeddings.py` before it's used, so a changed file is rejected.
The model is an ONNX graph run by ONNX Runtime, not Python code, and nothing from the download is executed as code.
