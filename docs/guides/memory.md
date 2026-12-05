# Memory architecture

This guide covers how Hachi remembers things across turns and sessions, what gets written, how recall works, and the retrieval-quality controls.

## Three layers

| Layer | Store | Lifetime | Code |
|---|---|---|---|
| Active context | in-process message history | current session, compacted | `core/memory/_session.py` (`MemoryManager`) |
| SessionStore | SQLite transcript (`sessions.db`) | durable, per session | `core/session_store.py` |
| Long-term memory | `.og` memory files, with a SQLite index beside them | durable, long-lived facts | `core/memory/` |

Long-term memory lives in the `.og` memory files under the memory folder (`hachi doctor` shows where):

- `profile.og`: stable facts about the user, at most 25.
- `agent.og`: directives about the agent's own behavior, at most 25.
- `core_memory.og` and the other files: workspace and task facts.
- `journal/<session>.og`: one episode per past session.

The files are the source of truth ([ADR-0009](../architecture/adr/0009-store-memory-in-sqlite.md)): people can read, edit, back up, and sync them.
`memory_index.db` in the state folder holds the keyword index, and on `sqlite` the vectors, and rebuilds from the files, so deleting it loses nothing.
`memory_records.db` beside it keeps what isn't a memory: the writes the memory guard blocked and the log of delegated tasks.
`hachi backup` copies the memory files and the records, and leaves the index out.

## Backends

`memory.backend` in `settings.toml` chooses how Hachi searches long-term memory:

- `sqlite`, the default: keyword and vector search over the memory files.
  Vectors come from `sqlite-vec`, and text is embedded with `all-MiniLM-L6-v2` on ONNX Runtime.
  The model files, about 90 MB, are downloaded from Hugging Face at a pinned revision the first time Hachi embeds text, checked against their SHA-256 hashes, and kept in Hachi's cache folder.
- `fts5_only`: keyword search over the memory files.
- `in_memory`: a list in the process, for tests; nothing is kept.

Setting `memory.enable_semantic_memory = false` turns `sqlite` into keyword-only memory, as `fts5_only`, and the embedding model is never downloaded.

`sqlite` needs the optional `memory` extra:

```bash
pip install 'hachi-og[memory]'   # or, from a clone: uv sync --extra memory
```

Without it, `sqlite` falls back to `fts5_only`.
It also falls back when Python's `sqlite3` module can't load extensions, as with the python.org installer for macOS.
A Python that uv installs (`uv python install 3.11`) can load them on Linux, macOS, and Windows.
Hachi logs a warning at startup, and `hachi doctor` shows the backend in use as `memory_backend`.

## Writing

Every write goes through the memory guard first; a blocked one is kept in `memory_records.db`, never in the memory files or their index, so recall can't find it.

1. Auto-sync: after every clean turn, `sync_turn` queues a durable `extract_fact` job (`core/runtime/job_handlers.py`).
   The job asks the model for typed nodes (facts, preferences, rules, and so on) and writes them to the memory files through `MemoryWriter`, which refreshes the index so the next turn can recall them.
   Exchanges under 30 characters are skipped.
2. Tools: `core_save_memory` saves workspace facts, and `core_save_user_profile` saves profile facts, through the session's memory provider.
   `/remember` and `POST /memory/facts` do the same.
3. Episodes: when a session ends, its turns are digested into an episode in `journal/<session>.og`.

`MemoryWriter` skips a node whose name is already in its file.
The profiles hold at most 25 facts each; a save past that is refused, so the agent has to remove one first.

## Reading and recall

- Per-turn recall: the memory files are searched with the user's message (`top_k=5`), and the results go into the per-turn (non-cached) system block.
  On turns after the first, this runs as a background prefetch keyed to the prior turn's message and is consumed at the next turn's start, hiding latency.
  Up to `memory.episodic_top_k` past-session episodes follow the facts, and `memory.graph_recall` adds a short graph-expanded section.
- Session snapshot: the user profile from `profile.og`, the agent's directives from `agent.og`, and the eight newest facts, newest first, go into the session-stable, prefix-cached system block.
  `core/memory/_snapshot.py` builds it and drops any fact the memory guard flags, since the files can be edited by hand.
- Profiles: `core_delete_memory`, `core_delete_user_profile`, and `DELETE /memory/facts/{id}` remove a node from its file; ids look like `profile:pref-1a2b3c` or `core_memory:fact-1a2b3c`.
- The Memory screen (`GET /memory`) lists three groups, through `core/memory/_listing.py`: about you, about Hachi, and the workspace, with the blocked writes from `memory_records.db`.
- The delegation log keeps each task a sub-agent ran, with its role, status, and result; the sub-agent reports (`GET /subagents/reports`) list the newest entries.

### Retrieval-quality controls

On `sqlite`, vector results come first, closest first, and keyword results fill the places left.
Vector results whose cosine distance exceeds `memory.recall_distance_max` (default 0.85, range `[0, 2]`) are dropped, so a message with no good match doesn't pull in unrelated facts:

```toml
[memory]
recall_distance_max = 0.85      # lower = stricter; null = disable the filter
episodic_top_k = 3              # past-session episodes per turn; 0 turns them off
```

The [memory recall benchmark](../reference/memory-benchmark.md) measures recall on a fixed corpus of facts and questions.

## Remaining follow-ups

- Skip paraphrased duplicates at write time, by cosine similarity.
- Bound the delegation log.
- Nothing runs the gardener (`core/memory/_gardener.py`), which would merge duplicates across files.
- `_is_substantive_fact` in `core/memory/_session.py` is no longer called; typed extraction doesn't filter trivial facts.
