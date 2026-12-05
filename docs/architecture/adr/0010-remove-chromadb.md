# ADR-0010: Remove ChromaDB without migrating its vaults

- Status: Accepted
- Date: 2026-12-06
- Deciders: Hachi maintainers
- Related: [ADR-0006](0006-lock-the-tech-stack.md), [ADR-0009](0009-store-memory-in-sqlite.md), #336, and the 2026-12-06 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

ADR-0009 made SQLite the memory store, with the `.og` memory files as the source of truth, and left retiring ChromaDB to a later ADR.
By 2026-12-05 the `sqlite` backend was the default and matched the ChromaDB backend on every number of the memory recall benchmark.
ChromaDB still backed three things: the `chroma` memory backend and its vault, skill ranking by embedding, and the `search_attachments` tool.

ADR-0009 planned a migration for existing vaults, and Hachi had one: on its first start on a file backend, it copied a vault into the memory files.
Hachi has no users yet, so no vault outside a developer's machine needs that copy, and the code to read, copy, and track a vault only served installs that don't exist.

Keeping ChromaDB meant keeping 33 packages in the lock file, four open advisories in chromadb 1.5.9 with no fixed release, and the test isolation work it needed (BB-3).

## Decision

We will remove ChromaDB from Hachi, without migrating its vaults.

1. Skills are ranked by keyword search only (#338).
2. The `search_attachments` tool and its index are removed (#340).
3. The vault migration is removed (#342), then the `chroma` backend, the vault, and the settings only the vault read: `memory.graph`, `memory.core_memory_max_entries`, and `memory.decay_half_life_days` (#346).
   `memory.backend` takes `sqlite`, `fts5_only`, or `in_memory`, and a settings file that names `chroma` reads as `sqlite` (#349).
4. `hachi backup` and `hachi restore` cover the memory files and the memory records (#347).
5. The `chromadb` package leaves the `memory` extra and the lock file, with its CI advisory exceptions (#336).

## Alternatives considered

1. Keep the migration that copies a vault into the memory files at first start.
   Rejected because no installs need it; a developer with a vault can copy facts by hand or start fresh.
2. Keep the `chroma` backend as an option.
   Rejected because it would keep the dependency, the advisories, and a second code path that every memory feature has to support, for recall the `sqlite` backend already matches.

## Consequences

Positive: one memory store, in files people can read, with one index that rebuilds from them.
The `memory` extra installs `sqlite-vec`, ONNX Runtime, `tokenizers`, and `numpy`, and none of chromadb's dependencies or advisories.

Negative / cost: facts kept in a ChromaDB vault stay in its folder, and Hachi no longer reads them.
Skill ranking loses embedding similarity.

Reversibility: low.
Bringing ChromaDB back means restoring the backend from git history and adding the dependency again; the memory provider protocol in `src/hachi/core/memory/_provider.py` is the seam.
