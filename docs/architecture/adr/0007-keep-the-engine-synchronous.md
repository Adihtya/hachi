# ADR-0007: Keep the engine synchronous and use asyncio only at the edges

- Status: Accepted
- Date: 2026-12-04
- Deciders: Hachi maintainers
- Related: [ADR-0004](0004-durable-run-state-on-sqlite-job-substrate.md), the [Python page](../../engineering/python.md#concurrency) of the code standard, and the 2026-12-04 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

The engine (`core`, `og_engine`, `tools`, `jobs`, `integrations`) is synchronous.
The execution loop, tool calls, model calls, memory, and the SQLite stores all block.
Threads handle work that runs alongside a turn, in 39 modules, and the job queue in `src/hachi/jobs/queue.py` runs durable background work.

asyncio appears in three modules: the FastAPI app, its trace middleware, and the approval waits in `src/hachi/core/security/_approvals.py`.
The gateway calls the engine through `anyio.to_thread.run_sync` in 41 places.

A codebase that is half sync and half async is the costly case.
Each async function needs an async caller, blocking calls inside `async def` stall the event loop, and the same helper ends up written twice.
Agents are prone to converting one module at a time when a task touches it, which creates exactly that mix.

## Decision

We will keep the engine synchronous.
Only the gateway and channels may use asyncio, because they are I/O edges that serve many connections.

- Engine code doesn't define `async def` functions and doesn't call `asyncio.run`.
  The two async wrappers in `src/hachi/core/security/_approvals.py` (`wait_async` and `require_async`) exist for the gateway, and they move there in the security cleanup.
- Async code calls the engine through `anyio.to_thread.run_sync`.
- Work that must outlive the call that started it, or survive a restart, goes on the job queue.
- A thread belongs to the object that starts it, and that object stops and joins it on shutdown.
  The job queue's workers, the scheduler, the loop's tool pool, and the MCP pipe readers follow this pattern.
- State shared between threads is guarded by a lock owned by the object that holds the state.
  Per-turn state stays in the frozen `TurnContext`.

Moving the engine to asyncio would need a new ADR with a plan that converts it as a whole, not module by module.

## Alternatives considered

1. Move the engine to asyncio over time.
   Model calls, MCP, and tools are mostly I/O, so asyncio could serve more parallel turns per process.
   Rejected for now because Hachi is single-tenant and runs a few turns at a time, the threads and the job queue already cover that load, and a gradual move produces the mixed codebase described above.
2. Set no rule.
   Rejected because agents would keep introducing async code in the engine one module at a time.

## Consequences

Positive: one calling convention in the engine, so code is easier to read, test, and debug, and blocking calls can't stall an event loop inside the engine.

Negative / cost: each concurrent turn in the gateway uses a worker thread, so throughput is bounded by the thread pool.
That fits a single-tenant product and would limit a multi-tenant one, which is out of scope.

Reversibility: medium.
The seam is the `anyio.to_thread.run_sync` boundary in the gateway and channels, so an async engine could replace the sync one behind it.
