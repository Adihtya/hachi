# Hachi role subagents

These are committed Claude Code subagents: reusable roles for the disciplines a hook can't enforce on its own.
The hooks in [`../hooks/`](../hooks/README.md) are the mechanical layer, and they block.
These agents are the workflow layer: they do the work the right way.
Claude Code delegates to them automatically based on their `description`, or you can ask for one by name.

| Agent | Use it when | Can edit? | Model |
|-------|-------------|-----------|-------|
| [`regression-guard`](regression-guard.md) | Fixing a bug or regression | yes | sonnet |
| [`scope-sentinel`](scope-sentinel.md) | Reviewing a diff before commit | no (read-only) | inherit |
| [`code-standard-reviewer`](code-standard-reviewer.md) | Reviewing code against the code standard before commit | no (read-only) | inherit |
| [`gate-keeper`](gate-keeper.md) | Checking the preflight gate before a push | no | sonnet |

## Why these agents

They map to the disciplines that can't be a one-shot hook:

- The regression law (failing test, then fix, then bug bank entry) needs judgment and code, so it can't be a Stop hook.
  `regression-guard` carries the whole sequence, so a fix never lands with the test step skipped.
- Scope and contract review is a reading and judgment task.
  `scope-sentinel` reads the diff against the rules in `AGENTS.md` (scope, tests as a contract, dependencies, layering, security) without touching it.
- The code standard in `docs/engineering/` covers structure, style, and the anti-slop rules, and most of it needs judgment.
  `code-standard-reviewer` reads the diff against it, so `scope-sentinel` can stay focused on the contract.
- The gate takes several minutes and is easy to fake.
  `gate-keeper` runs `scripts/preflight.py` and reports the real result, never an assumed green.
  (`stop_guard.py` only blocks on a red `ruff check`; the full gate is bigger than a hook should run.)

## Subagents don't inherit AGENTS.md

A subagent's Markdown body is its entire system prompt.
It doesn't receive the project's `AGENTS.md` (which `CLAUDE.md` imports), the conversation history, or the main Claude Code system prompt.
So each agent file restates the rules it needs: the regression law, the gate command, the BB-1 Windows fallback, the layering, and the security rules.
When a project rule changes, update the agent files too.
They repeat `AGENTS.md` on purpose, and someone has to keep the copies in sync.

## Editing or adding an agent

- Front matter: `name` and `description` are required; `tools`, `model`, `color`, and others are optional.
  Omit `tools` to inherit all tools; listing it narrows the grant.
  `model` may be `sonnet`, `opus`, `haiku`, or `inherit`.
- Keep each agent self-contained (see above) and in scope.
  Agents encode existing rules; they don't invent policy.
  New policy goes through `AGENTS.md` or `docs/DECISIONS.md` first.
