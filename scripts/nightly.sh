#!/bin/bash
# nightly.sh — launchd entry point. Runs the AGENTIC orchestrator via
# `opencode run --auto` (a new OpenCode session each night), operating on
# the given project.
#
# usage: nightly.sh <ProjectName>
set -u
TEAM="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# No default project: the team is project-independent (a baked-in default was
# a project reference inside team code). Require the name explicitly.
PROJECT="${1:?usage: nightly.sh <ProjectName>}"
export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:$PATH"
# LLM provider/model + keys come from the macOS login session: agentconfig
# publishes them (llmctl publish -> launchctl setenv, the com.bhanu.agentconfig
# LaunchAgent, a guarded ~/.zshenv), and launchd hands them to this job. Do NOT
# source ~/agentconfig/*.env here — a subscription to a file the session already
# carries would mask a broken publisher (owner decision 2026-10-22).
mkdir -p "$TEAM/logs"
# Single-instance guard: launchd re-fires or a manual kickstart must never
# run two orchestrators against the same project (last night's race lesson).
LOCK="$TEAM/.nightly.lock"
cleanup_lock() { rm -rf "$LOCK"; }
if mkdir "$LOCK" 2>/dev/null; then
  echo $$ > "$LOCK/pid"
  trap cleanup_lock EXIT INT TERM
else
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "=== skipped $(date '+%F %T'): previous nightly still running (pid $pid) ===" >> "$TEAM/logs/launchd.log"
    exit 0
  fi
  echo "=== stale lock removed (previous run died) ===" >> "$TEAM/logs/launchd.log"
  rm -rf "$LOCK"
  mkdir "$LOCK"; echo $$ > "$LOCK/pid"
  trap cleanup_lock EXIT INT TERM
fi
echo "=== nightly start $(date '+%F %T') project=$PROJECT ===" >> "$TEAM/logs/launchd.log"

# Model for `opencode run --model`: prefer the orchestrator provider/model that
# agentconfig publishes into the launchd session. Fall back to the role token in
# runtimes.json (llm/thinker -> LLM_MODEL/THINKER_LLM_MODEL, qualified with
# LLM_PROVIDER) only when those are missing. Never hardcode a provider/model.
if [ -n "${OPENCODE_ORCHESTRATOR_PROVIDER:-}" ] && [ -n "${OPENCODE_ORCHESTRATOR_MODEL:-}" ]; then
  MODEL="${OPENCODE_ORCHESTRATOR_PROVIDER}/${OPENCODE_ORCHESTRATOR_MODEL}"
else
  MODEL=$(python3 -c "
import json, pathlib
cfg = json.loads(pathlib.Path('$TEAM/config/runtimes.json').read_text())
print(cfg.get('roles', {}).get('orchestrator', {}).get('model', ''))
" 2>/dev/null)
  case "$MODEL" in
    llm)     MODEL="${LLM_MODEL:-}" ;;
    thinker) MODEL="${THINKER_LLM_MODEL:-}" ;;
  esac
  case "$MODEL" in
    */*) ;;
    *)   [ -n "${LLM_PROVIDER:-}" ] && MODEL="${LLM_PROVIDER}/${MODEL}" ;;
  esac
fi

# MODEL is only required by the OpenCode branch below. The Claude-subscription
# branch uses its own model alias (CLAUDE_MODEL), so an empty MODEL is not fatal
# when the backend has been switched to Claude.
if [ "${LLM_BACKEND:-}" != "claude-sub" ] && [ -z "$MODEL" ]; then
  echo "ERROR: no orchestrator model resolved (check agentconfig env)" >> "$TEAM/logs/launchd.log"
  rm -rf "$LOCK"
  exit 1
fi

PROMPT="Run workflow for $PROJECT."

# Emulator baseline (run start): snapshot what is ALREADY running so run end can
# tell the orchestrator's emulator apart from one the owner opened deliberately.
python3 "$TEAM/cli.py" emulators "$PROJECT" --record --reset >> "$TEAM/logs/launchd.log" 2>&1

# The orchestrator is ANY agentic tool — nothing vendor-specific is launched
# here. The command template comes from roles.orchestrator.command in
# config/runtimes.json, or from DEVTEAM_AGENT_CMD in the environment.

# watchdog: a hung orchestrator session must not block every future night (90 min cap)
run_capped() {
  local cap_s="$1"; shift
  "$@" >> "$TEAM/logs/launchd.log" 2>&1 &
  local pid=$!
  ( sleep "$cap_s"; kill "$pid" 2>/dev/null; echo "=== watchdog: killed orchestrator after ${cap_s}s ===" >> "$TEAM/logs/launchd.log" ) &
  local wd=$!
  wait "$pid"; local rc=$?
  kill "$wd" 2>/dev/null
  return $rc
}

# ONE composition root for the orchestrator: agentconfig publishes LLM_BACKEND.
# `claude-sub` runs the bundled Claude CLI headlessly on the Claude Pro login
# (no API key, Opus/Sonnet/Haiku by role); anything else keeps OpenCode Go.
# Swapping back next month is one env change in agentconfig, not a code rewrite.
CLAUDE_CLI="${CLAUDE_CLI:-$HOME/Generic/.venv-opencode-go-test/lib/python3.15/site-packages/claude_agent_sdk/_bundled/claude}"
# The Claude path's models come from claude-config/models.json by role — never
# a hard-coded alias, never agentconfig.env (that is the OpenAI-compatible path).
claude_role_model() {
  python3 -c 'import sys, pathlib; sys.path.insert(0, str(pathlib.Path.home() / "agentconfig")); from llm_backends import role_model; print(role_model(sys.argv[1]))' "$1" 2>/dev/null
}
if [ "${LLM_BACKEND:-}" = "claude-sub" ]; then
  CLAUDE_MODEL="${CLAUDE_MODEL:-$(claude_role_model thinker)}"
  MESSENGER_MODEL="$(claude_role_model nothink)"
  if [ -z "$CLAUDE_MODEL" ] || [ -z "$MESSENGER_MODEL" ]; then
    echo "ERROR: no Claude model for role thinker/nothink (check ~/agentconfig/claude-config/models.json)" >> "$TEAM/logs/launchd.log"
    rm -rf "$LOCK"
    exit 1
  fi
  RC_PEER_FILE="$TEAM/.pipeline/rc-peer.json"
  RC_PEER=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("peer") or "")' "$RC_PEER_FILE" 2>/dev/null)
  # Remote-control mode is opt-out. When the persistent RC server is up and has
  # published its peer name, the agentic turn runs INSIDE the session the owner
  # can watch and steer at claude.ai/code. Set DEVTEAM_RC_MODE=0 to keep the
  # old headless -p run (the one-line rollback path).
  if [ "${DEVTEAM_RC_MODE:-1}" = "1" ] && [ -n "$RC_PEER" ]; then
    SENTINEL="$TEAM/logs/rc-done-${PROJECT}-$(date +%F).flag"
    rm -f "$SENTINEL"
    echo "=== orchestrator: claude-sub RC session peer=$RC_PEER ===" >> "$TEAM/logs/launchd.log"
    run_capped 300 "$CLAUDE_CLI" -p "Call ListAgents. Send this exact instruction to the peer session named '$RC_PEER': 'Use the dev-team skill. ${PROMPT} When the workflow is completely finished, create an empty file at ${SENTINEL} using your Bash tool.' Reply with the SendMessage result." \
      --model "$MESSENGER_MODEL" --permission-mode bypassPermissions
    RC=$?
    if [ "$RC" -ne 0 ]; then
      # No message was delivered, so no sentinel can ever appear. Do not hold
      # the emulator (or the nightly slot) for a watchdog that cannot fire.
      echo "=== RC messenger exited rc=$RC; skipping sentinel wait ===" >> "$TEAM/logs/launchd.log"
    else
      # Emulator teardown below must not fire while the workflow is still running.
      waited=0
      while [ ! -f "$SENTINEL" ] && [ "$waited" -lt 5400 ]; do
        sleep 10
        waited=$((waited + 10))
      done
      if [ -f "$SENTINEL" ]; then
        echo "=== RC workflow done in ${waited}s ===" >> "$TEAM/logs/launchd.log"
      else
        echo "=== RC workflow watchdog: no completion after 5400s ===" >> "$TEAM/logs/launchd.log"
      fi
    fi
    [ "$RC" -eq 0 ]
  else
    echo "=== orchestrator: claude-sub (model $CLAUDE_MODEL) ===" >> "$TEAM/logs/launchd.log"
    run_capped 5400 "$CLAUDE_CLI" -p "Use the dev-team skill. $PROMPT" \
      --model "$CLAUDE_MODEL" --permission-mode bypassPermissions
  fi
else
  run_capped 5400 opencode run --title "dev-team $PROJECT $(date +%F)" --model "$MODEL" --auto "$PROMPT"
fi
RC=$?
if [ $RC -ne 0 ]; then
  echo "=== orchestrator exited rc=$RC ===" >> "$TEAM/logs/launchd.log"
fi

# Emulator teardown (run end). A watchdog kill above can orphan an emulator the
# orchestrator started; this stops only what appeared after the run began, and
# only ever the ones this run started (see team/emulator.py).
python3 "$TEAM/cli.py" emulators "$PROJECT" >> "$TEAM/logs/launchd.log" 2>&1

# The owner's standing promotion asks, executed every run:
#   * per-app provision (2026-11-17): an armed app promotes its newest release
#     candidate once CI has put it on the internal track;
#   * weekly rule (2026-11-24): when production has not changed in more than 7
#     days, the newest release candidate goes out even for an unarmed app. The
#     age is read LIVE from Play (config/promote.json), never from state.json.
# An explicit `rc --no` on the version still vetoes it — this runs the recorded
# asks, it does not create one.
python3 "$TEAM/cli.py" autopromote "$PROJECT" --run --yes >> "$TEAM/logs/launchd.log" 2>&1

# staleness + CI reconciliation + issue filing (deterministic)
python3 "$TEAM/cli.py" alarm "$PROJECT" >> "$TEAM/logs/launchd.log" 2>&1

# The owner's inbox (owner ask 2026-11-22). A nightly that hands a decision back
# mails it from inside the run; this is the second net for asks recorded while the
# relay was down or unconfigured. Deduplicated in the project ledger: an open
# question already delivered is not mailed again.
python3 "$TEAM/cli.py" mail send "$PROJECT" >> "$TEAM/logs/launchd.log" 2>&1
echo "=== nightly done $(date '+%F %T') ===" >> "$TEAM/logs/launchd.log"
