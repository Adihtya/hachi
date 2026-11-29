#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

HOOK=".githooks/pre-push"

if [[ ! -f "$HOOK" ]]; then
    echo "ERROR: $HOOK not found."
    exit 1
fi

chmod +x "$HOOK"
git config core.hooksPath .githooks

echo "Git hooks installed."
echo "Pre-push Ruff validation is now active."
