# ADR-0004: Durable agent run-state on the existing SQLite job substrate

- Status: Proposed (phase 2 design)
- Date: 2026-06-21
- Related: depends on ADR-0003

## Context

There is no durable agent run-state; a restart loses in-flight runs.
`core_suspend_workflow` is a verified no-op that lies about persistence (`tools/workflow_tools.py` `suspend_workflow`).
Meanwhile a durable `SQLiteJobQueue` + `JobRegistry` already exists but is unwired: every production job is `func=`-only and is deliberately failed on restart (`jobs/queue.py` `SQLiteJobQueue._recover_running`).
The durable Scheduler and the approval-wait registry already model "park → external resolve → wake".

## Decision

Build the agent runtime on the substrate already present rather than adopting an external engine:

- Add a `RunState` record + `RunStateStore` (a SQLite table reusing `SessionStore`'s WAL/backup/migration patterns).
- Generalize `PendingApprovalRegistry` into a durable `WaitConditionRegistry` (USER/EVENT/TIME now; WEBHOOK/TOOL as seams).
- Activate `JobRegistry` so resumes and reactive handlers run as named, restart-surviving jobs.
- Replace `core_suspend_workflow` with a real suspend (persist `RunState=WAITING` + `WaitCondition`) and turn-granular resume.
  On wake, replay the durable transcript into a fresh turn with the wait result injected (reusing session-resume, `gateway/orchestrator.py` `AgentSession.resume_from_session`), rather than reconstructing fragile mid-loop state.
  Until resume is fully wired, the tool fails openly instead of lying.

## Alternatives considered

1. External workflow engine (Temporal/Restate/Airflow).
   Rejected: a heavyweight external dependency and operational surface for a single-node single-user app; the in-house job queue + session store already provide the primitives.
   Revisit only at multi-node scale.
2. Keep `core_suspend_workflow`, add persistence later.
   Rejected: it actively misinforms the model and shipped skills depend on it; the false success report must be removed now (fail openly), not deferred.
3. Persist full conversation in `RunState.payload`.
   Rejected: the transcript is already durable in `SessionStore`; `payload` carries only minimal continuation context to avoid duplication and drift.
4. Mid-iteration resume (re-enter the loop at a saved cursor).
   Rejected by an amendment in the design review: a turn's live state is more than a cursor (history, partial tool calls, in-flight reasoning), and reconstructing it exactly is fragile and a double-execution hazard.
   Turn-granular resume (replay → fresh turn) reuses proven machinery and is idempotent.

## Consequences

Positive: in-flight runs survive restart; `wait_for_user`/`wait_for_event`/`wait_until` become real and resumable; the misleading suspend is eliminated; the dormant durable-job path is finally used (also fixing background-job loss); one shared migration helper lands (closing the tech-debt item for the missing migration framework).

Negative: a new core subsystem and a `runs` table; `func=`→`handler=` job conversion must be regression-tested; resume re-entrancy needs idempotent wakes; the single-threaded worker remains a throughput limit (documented, deferred).

Reversibility: medium.
The runtime is additive and the loop is unchanged when nothing suspends, but adoption by skills makes removal costly.
