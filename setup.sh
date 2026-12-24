#!/usr/bin/env bash
# dev-team setup — the setup agent's entry point.
# usage: setup.sh [--project ProjectName] [--at HH:MM]
set -euo pipefail
TEAM="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
chmod +x "$TEAM"/scripts/*.sh 2>/dev/null || true
# `devteam graph` runs on LangGraph; the rest of the team stays standard library.
if [ ! -x "$TEAM/.venv/bin/python" ]; then
  PY="$(command -v python3.12 || command -v python3.13 || command -v python3)"
  "$PY" -m venv "$TEAM/.venv" && "$TEAM/.venv/bin/pip" -q install -r "$TEAM/requirements-graph.txt"
fi
exec python3 "$TEAM/cli.py" setup "$@"

# The doc-overlap gate lives in scripts/hooks (versioned, so every clone has it).
# Without this line a fresh checkout commits straight past an overlap, which is
# exactly how two copies of one rule survive to mislead the next run.
git config core.hooksPath scripts/hooks
echo "hooks: core.hooksPath -> scripts/hooks (doc overlap gate on every commit)"
