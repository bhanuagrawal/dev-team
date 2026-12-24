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
export JAVA_HOME="$(cd "$TEAM" && python3 -c 'from team import verify; print(verify.JAVA_HOME)')"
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

# Run interval (owner request 2026-12-07): launchd fires this every day, but the
# orchestrator only runs when the app is DUE — every_days in config/schedule.json
# (default 3, per-app override). The cheap, model-free steps at the bottom
# (autopromote, alarm, mail, digest) still run every day. DEVTEAM_FORCE_RUN=1
# (manual kickstart) runs regardless.
python3 "$TEAM/cli.py" due "$PROJECT" >> "$TEAM/logs/launchd.log" 2>&1
DUE_RC=$?
# A retired app (devteam retire) runs nothing at all — not the orchestrator and
# not the daily steps (the weekly promotion rule would otherwise still fire).
if [ "$DUE_RC" = "4" ]; then
  echo "=== nightly stopped: $PROJECT is retired ===" >> "$TEAM/logs/launchd.log"
  exit 0
fi
if [ "${DEVTEAM_FORCE_RUN:-0}" = "1" ] || [ "$DUE_RC" = "0" ]; then
  DUE=1
  python3 "$TEAM/cli.py" due "$PROJECT" --mark >> "$TEAM/logs/launchd.log" 2>&1
else
  DUE=0
  echo "=== orchestrator skipped: not due (daily steps still run) ===" >> "$TEAM/logs/launchd.log"
fi

if [ "$DUE" = "1" ]; then

# Orchestrator model: the `orchestrator` role, resolved by team/core.py for the
# ACTIVE backend (one rule for both — owner decision 2026-12-07):
#   claude-sub -> claude-config/models.json "orchestrator" (sonnet)
#   OpenCode   -> OPENCODE_ORCHESTRATOR_PROVIDER/OPENCODE_ORCHESTRATOR_MODEL
# The PLANNER is a separate call on the `thinker` role (below).
# Never hardcode a provider/model here.
orch_model() {
  (cd "$TEAM" && python3 -c 'from team.core import resolve_model, role_cfg; print(resolve_model(role_cfg("orchestrator")))' 2>/dev/null)
}
MODEL="$(orch_model)"

# MODEL is only required by the OpenCode branch below. The Claude-subscription
# branch uses its own model alias (CLAUDE_MODEL), so an empty MODEL is not fatal
# when the backend has been switched to Claude.
if [ "${LLM_BACKEND:-}" != "claude-sub" ] && [ "${LLM_BACKEND:-}" != "agy-sub" ] && [ "${LLM_BACKEND:-}" != "opencode-sub" ] && [ -z "$MODEL" ]; then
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
# `claude-sub` runs the bundled Claude CLI on the Claude Pro login (no API key,
# Opus/Sonnet/Haiku by role); anything else keeps OpenCode Go — the `else`
# branch at the bottom, untouched. Switching back is one env change in
# agentconfig, not a code edit: docs/loop.md "Watching a nightly run".
CLAUDE_CLI="${CLAUDE_CLI:-$HOME/Generic/.venv-opencode-go-test/lib/python3.15/site-packages/claude_agent_sdk/_bundled/claude}"
# The Claude path's models come from claude-config/models.json by role — never
# a hard-coded alias, never agentconfig.env (that is the OpenAI-compatible path).
claude_role_model() {
  python3 -c 'import sys, pathlib; sys.path.insert(0, str(pathlib.Path.home() / "agentconfig")); from llm_backends import role_model; print(role_model(sys.argv[1]))' "$1" 2>/dev/null
}
if [ "${LLM_BACKEND:-}" = "agy-sub" ]; then
  AGY_CLI="${AGY_CLI:-$(command -v agy || echo "$HOME/.local/bin/agy")}"
  AGY_MODEL="${AGY_MODEL:-$MODEL}"
  if [ -z "$AGY_MODEL" ]; then
    echo "ERROR: no Antigravity model for role orchestrator (check ~/agentconfig/agy-config/models.json)" >> "$TEAM/logs/launchd.log"
    rm -rf "$LOCK"
    exit 1
  fi
  echo "=== orchestrator: agy-sub (model $AGY_MODEL, remote-control) ===" >> "$TEAM/logs/launchd.log"
  run_capped 5400 "$AGY_CLI" -p "Use the dev-team skill. $PROMPT" \
    --model "$AGY_MODEL" --remote-control --dangerously-skip-permissions
elif [ "${LLM_BACKEND:-}" = "opencode-sub" ]; then
  OC_MODEL="${OC_MODEL:-$MODEL}"
  echo "=== orchestrator: opencode-sub (model $OC_MODEL) ===" >> "$TEAM/logs/launchd.log"
  run_capped 5400 opencode run --title "dev-team $PROJECT $(date +%F)" --model "$OC_MODEL" --auto "$PROMPT"
elif [ "${LLM_BACKEND:-}" = "claude-sub" ]; then
  CLAUDE_MODEL="${CLAUDE_MODEL:-$MODEL}"
  MESSENGER_MODEL="$(claude_role_model nothink)"
  # Planner (`devteam plan`) runs as its own headless call on the
  # `thinker` role, not inside the orchestrator session — on BOTH backends.
  # Its command is DEVTEAM_PRODUCT_SYNTHESIS_CMD, which agentconfig publishes
  # per backend (llmctl), so it reaches --bg sessions and manual runs too.
  if [ -z "$CLAUDE_MODEL" ] || [ -z "$MESSENGER_MODEL" ]; then
    echo "ERROR: no Claude model for role orchestrator/nothink (check ~/agentconfig/claude-config/models.json)" >> "$TEAM/logs/launchd.log"
    rm -rf "$LOCK"
    exit 1
  fi
  # How the Claude run is hosted — DEVTEAM_RC_MODE (docs/loop.md "Watching a
  # nightly run"):
  #   session (default) — every run is its OWN background Remote Control session,
  #                       named "dev-team <Project> <date>", one per app per night
  #                       in claude.ai/code and the Claude mobile app.
  #   peer              — the old single shared session (rc-server.sh), reached
  #                       by a cross-session SendMessage.
  #   0                 — headless `claude -p`, nothing to watch.
  # None of this applies to OpenCode: LLM_BACKEND != claude-sub skips this branch.
  RC_MODE="${DEVTEAM_RC_MODE:-session}"
  SENTINEL="$TEAM/logs/rc-done-${PROJECT}-$(date +%F).flag"
  RUN_PROMPT="Use the dev-team skill. ${PROMPT} When the workflow is completely finished, create an empty file at ${SENTINEL} using your Bash tool."
  UNATTENDED_NOTE="This is a scheduled, unattended run: nobody is watching live and nobody will answer a question. Never stop to wait for input or approval. A decision only the owner can make is recorded with the dev-team asks/mail verbs and the run carries on or ends with a report."
  # One field of a background session from `claude agents --json` (empty = gone).
  bg_field() {
    "$CLAUDE_CLI" agents --json 2>/dev/null | python3 -c '
import json, sys
for a in json.load(sys.stdin):
    if a.get("id") == sys.argv[1]:
        print(a.get(sys.argv[2]) or ""); break
' "$1" "$2" 2>/dev/null
  }
  if [ "$RC_MODE" = "session" ]; then
    SESSION_NAME="dev-team $PROJECT $(date +%F)"
    rm -f "$SENTINEL"
    # The previous run of this app keeps its session alive so the owner can
    # read and steer it; it is stopped here, when the next run takes over.
    # The transcript stays in the app — only the process on this Mac ends.
    "$CLAUDE_CLI" agents --json 2>/dev/null | python3 -c '
import json, sys
for a in json.load(sys.stdin):
    if a.get("kind") == "background" and (a.get("name") or "").startswith("dev-team " + sys.argv[1] + " "):
        print(a["id"])
' "$PROJECT" 2>/dev/null | while read -r old; do
      "$CLAUDE_CLI" stop "$old" >> "$TEAM/logs/launchd.log" 2>&1
    done
    # Unattended: nothing may stop to wait for a person at 2am. Bypass mode
    # covers tool approvals; the question and plan-approval tools are denied
    # (owner decisions go through `devteam asks` / mail, as in every run).
    # From the team dir, always: a --bg session refuses a folder Claude has not
    # been told to trust ("Workspace not trusted"), and launchd may start us in /.
    OUT=$(cd "$TEAM" && "$CLAUDE_CLI" --bg --remote-control "$SESSION_NAME" -n "$SESSION_NAME" \
      --model "$CLAUDE_MODEL" --permission-mode bypassPermissions \
      --disallowedTools=AskUserQuestion,EnterPlanMode,ExitPlanMode \
      --append-system-prompt="$UNATTENDED_NOTE" "$RUN_PROMPT" 2>&1)
    BG_ID=$(printf '%s\n' "$OUT" | sed -nE 's/.*backgrounded · ([0-9a-f]+).*/\1/p' | head -1)
  fi
  if [ "$RC_MODE" = "session" ] && [ -n "$BG_ID" ]; then
    echo "=== orchestrator: claude-sub session '$SESSION_NAME' id=$BG_ID (model $CLAUDE_MODEL) ===" >> "$TEAM/logs/launchd.log"
    # Done = the sentinel, or the session's turn has ended (state done) for
    # three polls running, or the session is gone. 90-minute cap as before.
    waited=0; settled=0; RC=0; url=""
    while [ ! -f "$SENTINEL" ] && [ "$waited" -lt 5400 ]; do
      sleep 10; waited=$((waited + 10))
      if [ -z "$url" ]; then
        url=$("$CLAUDE_CLI" logs "$BG_ID" 2>/dev/null | grep -oE 'https://claude.ai/code/session_[A-Za-z0-9]+' | head -1)
        [ -n "$url" ] && echo "=== session URL: $url ===" >> "$TEAM/logs/launchd.log"
      fi
      st=$(bg_field "$BG_ID" state)
      if [ -z "$st" ]; then echo "=== session $BG_ID ended ===" >> "$TEAM/logs/launchd.log"; break; fi
      if [ "$st" = "done" ]; then settled=$((settled + 1)); else settled=0; fi
      [ "$settled" -ge 3 ] && break
    done
    if [ -f "$SENTINEL" ] || [ "$settled" -ge 3 ]; then
      echo "=== session workflow done in ${waited}s ===" >> "$TEAM/logs/launchd.log"
    elif [ "$waited" -ge 5400 ]; then
      echo "=== watchdog: stopping session $BG_ID after 5400s ===" >> "$TEAM/logs/launchd.log"
      "$CLAUDE_CLI" stop "$BG_ID" >> "$TEAM/logs/launchd.log" 2>&1
      RC=1
    fi
    [ "$RC" -eq 0 ]
  elif [ "$RC_MODE" = "peer" ] && RC_PEER=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("peer") or "")' "$TEAM/.pipeline/rc-peer.json" 2>/dev/null) && [ -n "$RC_PEER" ]; then
    rm -f "$SENTINEL"
    echo "=== orchestrator: claude-sub RC session peer=$RC_PEER ===" >> "$TEAM/logs/launchd.log"
    run_capped 300 "$CLAUDE_CLI" -p "Call ListAgents. Send this exact instruction to the peer session named '$RC_PEER': '${RUN_PROMPT}' Reply with the SendMessage result." \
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
    # Headless: DEVTEAM_RC_MODE=0, no peer recorded, or the background session
    # failed to start — the night is still run, just not watchable.
    [ "$RC_MODE" = "session" ] && echo "=== session start failed, running headless: $(printf '%s' "$OUT" | tail -1) ===" >> "$TEAM/logs/launchd.log"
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
fi  # DUE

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
# The weekly digest (owner rule 2026-12-01: "I have lost track of it"): every app,
# three lines — does the core job work on a phone, users, what shipped. Whichever
# app's nightly runs first in a week sends it; the rest are no-ops.
python3 "$TEAM/cli.py" digest --send >> "$TEAM/logs/launchd.log" 2>&1
echo "=== nightly done $(date '+%F %T') ===" >> "$TEAM/logs/launchd.log"
