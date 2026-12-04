@AGENTS.md

# Claude Code notes

The rules are in `AGENTS.md`, imported above.
This section adds what only applies to Claude Code.

## Hooks

The hooks in `.claude/hooks/` enforce some rules mechanically.
They run whatever the model decides, so don't route around them.
If a hook blocks something it shouldn't, say so.

- `bash_guard.py` blocks a push to `main` or `master` until the maintainer creates the approval file, and blocks a commit that stages `.env` or a likely secret.
- `auto_format.py` runs `ruff format` on each Python file you write or edit.
- `stop_guard.py` won't let you finish while `ruff check src tests` fails.
- `session_start.py` adds the gate command, the branch, the top code standard rules, and the top bug bank rules to a new session.

`.claude/hooks/README.md` explains each hook and how to approve a push.

## Subagents

Role subagents live in `.claude/agents/`.
They don't inherit this file, so each one restates the rules it needs.

- `regression-guard` fixes a bug the required way: failing test first, then the fix, then a bug bank entry.
- `scope-sentinel` reviews a diff against the rules before you commit.
- `code-standard-reviewer` reviews a diff against the code standard in `docs/engineering/` before you commit.
- `gate-keeper` runs the gate and reports the real result.
