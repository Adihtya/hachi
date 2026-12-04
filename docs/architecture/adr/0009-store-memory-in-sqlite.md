# ADR-0009: Store memory in SQLite, with the .og files as the source of truth

- Status: Accepted
- Date: 2026-12-05
- Deciders: Hachi maintainers
- Related: [ADR-0006](0006-lock-the-tech-stack.md), the [memory guide](../../guides/memory.md), #238, #275, and the 2026-12-05 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

Hachi remembers in three layers: the active context of a session, the session transcripts in SQLite (`sessions.db`), and long-lived facts.
Long-lived facts live in two places today.
`MemoryWriter` writes typed nodes to `.og` files that people can read, edit, and sync with git, and `MemoryIndex` keeps an FTS5 keyword index over them.
The `MemoryVault` keeps the same kind of facts in ChromaDB for semantic search, and recall merges both with reciprocal rank fusion.
ChromaDB also backs skill ranking by embedding and attachment search, each with its own client.

ChromaDB costs more than it gives a single-user, local-first product:

- It brings in 54 packages that Hachi doesn't otherwise need, among them the Kubernetes client, gRPC, ONNX Runtime, and OpenTelemetry.
- Version 1.5.9, the newest, has two critical and two high advisories with no fix (`SECURITY.md`).
- It has caused test failures that are hard to isolate (BB-3, #241).
- It adds 200 to 600 ms to the first turn while the client and the embedding model load.

Nothing measures recall quality today; the memory guide's assessment is a design estimate.

## Decision

We will make SQLite the memory store and keep the `.og` memory files as the source of truth.

1. The `.og` files under the memory folder remain what Hachi writes and what people read, edit, back up, and sync.
2. One SQLite index holds the search structures derived from them: FTS5 for keywords, which exists, and `sqlite-vec` for vectors.
   Recall merges the two with the reciprocal rank fusion Hachi already uses.
   The index can always be rebuilt from the files.
3. Embeddings come from a small embedding protocol.
   The default is a local model, the same `all-MiniLM-L6-v2` that ChromaDB uses today, so recall stays comparable; a provider's embedding API can be plugged in instead.
4. Every backend implements the memory provider protocol in `src/hachi/core/memory/_provider.py`, so the agent doesn't change when the store does.

The steps, each its own pull request:

1. Make chromadb optional (#275).
   Without the `memory` extra, the `chroma` backend falls back to keyword-only recall over the `.og` files.
2. Add a recall benchmark with a fixed corpus and queries, so backends can be compared with numbers.
3. Build the SQLite vector backend behind the provider protocol, and compare it with ChromaDB on the benchmark.
4. Make it the default once it matches ChromaDB, with a migration for existing vaults (`memory/_exporter.py` already exports ChromaDB facts to `.og` files).
5. Retire the ChromaDB backend in a later ADR.

`sqlite-vec` and the embedding runtime are new runtime dependencies, and their pull request names the exact packages for approval.

## Alternatives considered

1. Keep ChromaDB as the semantic store, as an optional extra.
   Rejected as the end state, because the base install would stay without semantic recall and the dependency, security, and test costs would remain for anyone who wants it.
   It remains the interim backend until step 4.
2. Another embedded vector database, such as LanceDB.
   Rejected because it adds a second storage engine next to SQLite, against ADR-0006's one tool per job.
3. A server vector database, such as Postgres with `pgvector` or Qdrant.
   Rejected for the product as it is: Hachi is single-tenant and local-first, and a database server is too heavy for one person's memory of tens of thousands of facts, where brute-force vector search in SQLite is fast enough.
   A hosted, multi-tenant Hachi would implement the same provider protocol on Postgres with `pgvector`; multi-tenancy is out of scope until an ADR changes that.

## Consequences

Positive: one store for one person's memory, in files they can read and a single index file that rebuilds from them.
The base install drops about half its dependencies and the open ChromaDB advisories.

Negative / cost: until step 4, an install without the `memory` extra has keyword-only recall.
Building and benchmarking the SQLite backend is new work, and `sqlite-vec` needs SQLite extension loading, which some Python builds turn off; step 3 checks the platforms Hachi supports.

Reversibility: medium.
The provider protocol is the seam: the ChromaDB backend keeps working until it is retired, and switching back is a configuration change.
