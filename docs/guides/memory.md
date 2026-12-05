# Memory architecture

This guide covers how Hachi remembers things across turns and sessions, what gets written, how recall works, and the retrieval-quality controls.
The memory system was audited and hardened under issue 10 (see `docs/DECISIONS.md`).

## Three layers

| Layer | Store | Lifetime | Code |
|---|---|---|---|
| Active context | in-process message history | current session, compacted | `core/memory/_session.py` (`MemoryManager`) |
| SessionStore | SQLite transcript (`sessions.db`) | durable, per session | `core/session_store.py` |
| MemoryVault | ChromaDB vectors, with the `memory` extra | durable, long-lived facts | `core/memory/_vault.py` |

The MemoryVault is split into four collections:

- `core_memory`: workspace/task facts (the main semantically-queried store)
- `user_profile`: stable facts about the user (hard cap 25 entries)
- `agent_profile`: facts about the agent's own behavior (hard cap 25)
- `delegation_log`: sub-agent delegation outcomes

All writes are routed through the durable jobs queue (`jobs/queue.py`) so a turn is never blocked on embedding/IO; a resident worker drains it.

## Semantic memory and the memory extra

Semantic memory comes with the optional `memory` extra, which installs both semantic backends:

```bash
pip install 'hachi-og[memory]'   # or, from a clone: uv sync --extra memory
```

- `sqlite`, the default: keyword and vector search over the `.og` memory files, in the SQLite index next to them.
  Vectors come from `sqlite-vec`, and text is embedded with `all-MiniLM-L6-v2` on ONNX Runtime, the model ChromaDB uses, so both backends give the same vectors.
  The model files, about 90 MB, are downloaded from Hugging Face at a pinned revision the first time Hachi embeds text, checked against their SHA-256 hashes, and kept in Hachi's cache folder.
  The vector index rebuilds from the `.og` files, so deleting it loses nothing.
- `chroma`: the MemoryVault on ChromaDB.

Without the extra, both fall back to `fts5_only`: keyword search over the `.og` memory files.
`sqlite` also falls back when Python's `sqlite3` module can't load extensions, as with the python.org installer for macOS.
A Python that uv installs (`uv python install 3.11`) can load them on Linux, macOS, and Windows.
Hachi logs a warning at startup, and `hachi doctor` shows the backend in use as `memory_backend`.

To keep using ChromaDB, set it in `settings.toml`:

```toml
[memory]
backend = "chroma"
```

### Moving from ChromaDB

The first time Hachi starts on `sqlite` or `fts5_only` with a ChromaDB vault on disk, it copies the vault to the memory files, once.
It copies facts, both profiles, and past-session episodes whole into the `.og` files, through the memory guard, and the blocked writes and the delegation log into `memory_records.db`, never into the memory files.
`memory_records.db` notes when the copy finished, so later starts skip it, and a process copying holds a claim there, so two that start together copy once.
The vault copied is the one `HACHI_ACCOUNT` selects, and `hachi memory` commands copy it too if they run before any session.
The copy only adds: the vault stays as it was, so setting `backend = "chroma"` again finds everything there.
Without chromadb installed, Hachi can't read the vault; it logs how to install the `memory` extra and copies the vault at the next start after that.

`hachi memory migrate-files` runs the same copy by hand (add `--dry-run` to see the counts first), and skips whatever an earlier run copied.
A profile can end up with more than its 25 facts, none lost; Hachi then asks for room before it saves another.

Before this version, `migrate-files` wrote everything, the blocked writes included, as nodes in `journal/quarantine.og`, `journal/delegations.og`, `journal/chroma_export.og`, `profile.og`, and `agent.og`, where recall found them.
A copy now moves those three journal files into `memory-export-backup/<time>/`, next to the memory folder, where nothing reads them.
The `chroma-` nodes the old run added to the two profile files stay; remove them by hand, since the copy adds the same facts whole.

[ADR-0009](../architecture/adr/0009-store-memory-in-sqlite.md) moves semantic memory to SQLite, with the `.og` files as the source of truth, so that semantic recall no longer needs ChromaDB.

## Writing

There are three write paths, each producing atomic, structured facts (not raw transcript snippets):

1. Explicit: the `core_save_memory` tool enqueues a `_smart_upsert` job that semantically searches for the 3 most similar existing facts and asks an LLM to merge/atomize before writing.
   This is the highest-quality path.
   Issue 10 removed the old bare-`upsert_fact` fallback that bypassed this dedup on any error.
   On consolidation failure Hachi now logs and skips rather than write a likely duplicate.
2. Auto-sync: after every clean turn, `sync_turn` extracts `user_facts` / `workspace_facts` / `agent_facts` from the last exchange.
   Issue 10 added a `_is_substantive_fact` quality gate that drops trivial extractions (empty, very short, or pure acknowledgments like "ok"/"thanks") before they reach the vault.
   It runs in addition to the pre-existing 30-char combined-exchange gate.
3. Compaction flush: when active history exceeds `max_active_messages`, dropped messages are extracted and flushed into `core_memory`.

Dedup: facts are content-addressed by SHA-256 (identical strings are idempotent), plus the `_smart_upsert` LLM consolidation for near-duplicates.
Pure paraphrase dedup at write time remains a `# TODO(issue10)` (cosine-similarity skip > ~0.92).

Bounds: `user_profile`/`agent_profile` are hard-capped at 25 entries.
`core_memory` now has a configurable soft cap (`memory.core_memory_max_entries`, default 1000) with least-recently-used (LRU) pruning so it cannot grow unbounded.
Facts returned by `semantic_search` are stamped with a `last_accessed` time, and eviction removes the least recently used first.
Facts that were never recalled (including all written before this existed) fall back to their write time, i.e. oldest-first.
Only `semantic_search` hits count as use; `get_recent_facts` does not.
`delegation_log` remains unbounded (`# TODO(issue10)`).

## Reading / recall

Recall is query-driven, not bulk-injected, for the workspace store:

- Per-turn semantic recall: `core_memory` is queried with the actual user input (`top_k=5`) and the results injected into the per-turn (non-cached) system block.
  On turns after the first, this runs as a background prefetch keyed to the prior turn's input and is consumed at the next turn's start, hiding latency.
- Session-start snapshot: before the issue 10 fix, this probed the vault with a fixed literal query `"important context"`, which biased results toward whatever facts happened to use those words.
  It now calls `get_recent_facts(limit=8)`, an unbiased recency fetch, so the snapshot reflects what's recent.
- Profiles: `user_profile` and `agent_profile` are small (≤25) and injected into the session-stable, prefix-cached system block.
  Bulk injection here is acceptable because the size is bounded; it is not done for the unbounded `core_memory`.
- Without a vault, on the `sqlite` and `fts5_only` backends, the same block comes from the memory files: the user profile from `profile.og`, the agent's directives from `agent.og`, and the eight newest fact and task nodes, newest first, each read with the memory guard.
  `memory/_snapshot.py` builds the block for both kinds of backend, with the same headings.
- On those backends the profiles are edited in the same files: `core_save_user_profile`, `/remember`, and `POST /memory/facts` write to `profile.og` (and the `agent_profile` group to `agent.og`) through `memory/_profiles.py`, with the vault's limit of 25 facts per profile and the memory guard.
  Deleting a fact, with `core_delete_memory`, `core_delete_user_profile`, or `DELETE /memory/facts/{id}`, removes its node from its file; ids look like `profile:pref-1a2b3c` or `core_memory:fact-1a2b3c`.
- The Memory screen (`GET /memory`) lists the same three groups on every backend, through `memory/_listing.py`: about you, about Hachi, and the workspace.
  On the file backends, the blocked writes come from `memory_records.db` in the state folder.
- On those backends the memory provider screens each write with the memory guard first: workspace facts, profile facts, and episodes.
  A blocked write is kept in `memory_records.db` through `memory/_records.py`, never in the memory files or their index, so recall can't find it.
- The delegation log is kept there too: each task a sub-agent ran, with its role, status, and result, logged through the memory provider when it ends.
  The sub-agent reports (`GET /subagents/reports`) read it; without a vault, they list the newest entries, since the log isn't indexed.

### Retrieval-quality controls (issue 10)

The core fix is a similarity threshold.
Previously `_query_collection` fetched ChromaDB distances but never used them.
It returned `top_k` results regardless of relevance, so a query with no good match still injected 5 unrelated facts every turn.

Now results whose cosine distance exceeds `memory.recall_distance_max` (default 0.85, range `[0, 2]`) are dropped.
The default is deliberately conservative (it favors recall: it keeps broadly-related facts and drops only clearly-unrelated ones) and is fully tunable:

```toml
[memory]
recall_distance_max = 0.85      # lower = stricter; null = disable (legacy top-k-always)
core_memory_max_entries = 1000  # soft cap with oldest-first pruning
```

Both are wired from config into the `MemoryVault` constructor at session boot (`gateway/orchestrator.py` → `memory_provider.ChromaMemoryProvider.initialize`), so editing `settings.toml` changes runtime behavior.

Optional hybrid retrieval: with `memory.graph = true` an FTS5 (BM25) keyword index is merged with the vector results via Reciprocal Rank Fusion.
It is off by default.

## Benchmark-style assessment

The [memory recall benchmark](../reference/memory-benchmark.md) measures recall on a fixed corpus; the table below is the earlier design estimate.

This is a design-level estimate from the audit (no live corpus; reasoned from the code):

| Axis | Before | After |
|---|---|---|
| Query precision | Poor: top-k returned regardless of score | Improved: distance-thresholded |
| Session-snapshot relevance | Poor: biased fixed query | Improved: unbiased recency |
| Write precision | Medium: no quality gate on auto-sync | Improved: substantive-fact gate |
| Near-dedup | Poor: exact-hash only; fallback bypassed dedup | Improved: bare fallback removed |
| Store-size risk | High: `core_memory` unbounded | Bounded: soft cap + prune |
| Latency (first turn) | ~200–600 ms (Chroma client + embed-model load) | unchanged |
| Latency (later turns) | ~5–30 ms (embedded, prefetched) | unchanged |

Latency characteristics: the ChromaDB `PersistentClient` is lazily initialized on first access.
The embedding model (all-MiniLM-L6-v2) loads once (~200–400 ms).
Concurrent vault access is serialized by an `RLock`.

## Remaining follow-ups (`# TODO(issue10)`)

- Cosine-similarity write-time dedup for paraphrases (> ~0.92 → skip).
- Bound / TTL the `delegation_log` collection.
