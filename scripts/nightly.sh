#!/bin/bash
# nightly.sh — launchd entry point, one app. On its run day an orchestrator session
# drives `devteam graph <app> --night`; on any other day the graph runs alone and does
# only production, the alarm and the mail. An app whose own .pipeline/profile.json says
# "runner": "session" gets the old night instead: a session that follows the written
# procedure, and the separate daily steps below it.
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
# A retired app (team/retire.py) runs nothing at all — not the orchestrator and
# not the daily steps (the weekly promotion rule would otherwise still fire).
if [ "$DUE_RC" = "4" ]; then
  echo "=== nightly stopped: $PROJECT is retired ===" >> "$TEAM/logs/launchd.log"
  exit 0
fi
RUNNER="$(cd "$TEAM" && python3 -c 'import sys; from team import scheduler; print(scheduler.runner(sys.argv[1]))' "$PROJECT")"
if [ "$RUNNER" = "graph" ]; then
  export DEVTEAM_NIGHT_BEGAN="$(date +%s)"  # the run stops starting long steps `night_minutes` after this
  night() { (cd "$TEAM" && python3 -c "import sys; from team import night; from team.core import resolve_project as r; sys.exit(0 if night.$1 else 1)" "$PROJECT"); }
  # A run day, or a run that stopped half way: an orchestrator session drives the graph, in
  # whichever tool is set (Claude, OpenCode, Antigravity). The graph itself marks the day.
  if [ "${DEVTEAM_FORCE_RUN:-0}" = "1" ] || [ "$DUE_RC" = "0" ] || night "opened(r(sys.argv[1]))"; then
    NAME="dev-team $PROJECT $(date +%F)"
    "${RUN_SESSION:-$HOME/agentconfig/bin/run-session}" --cwd "$TEAM" --title "$NAME" \
      --role orchestrator --skill dev-team --timeout 6300 \
      --prompt "Run workflow for $PROJECT. You are its orchestrator tonight: read the section The orchestrator in $TEAM/docs/graph.md, then run: python3 cli.py graph $PROJECT --night (give the command 10 minutes; exit code 6 means it is still working, so run it again until it ends). Answer its questions with --answer. You only answer: never edit code, run another devteam command that changes something, or do a step yourself. End with a short report." \
      --unattended-note "This is a scheduled night run: the owner is asleep and nobody will answer you. Never wait for approval. What only the owner can do is answered with 'owner: <the one thing>', and the graph mails it." \
      --sentinel "$TEAM/logs/rc-done-${PROJECT}-$(date +%F).flag" --stop-prefix "dev-team $PROJECT " \
      >> "$TEAM/logs/launchd.log" 2>&1
    echo "=== orchestrator session ended rc=$? ===" >> "$TEAM/logs/launchd.log"
    # The session never started the run, or left a question open: the graph ends the night alone.
    if night "unfinished(r(sys.argv[1]), $DEVTEAM_NIGHT_BEGAN)"; then ALONE=1; else ALONE=0; fi
  else
    ALONE=1  # a quiet day needs no AI: production, the alarm and the mail
  fi
  if [ "$ALONE" = "1" ]; then
    python3 "$TEAM/cli.py" graph "$PROJECT" --unattended >> "$TEAM/logs/launchd.log" 2>&1
    echo "=== graph alone rc=$? ===" >> "$TEAM/logs/launchd.log"
  else
    cat "$(cd "$TEAM" && python3 -c 'import sys; from team import night; from team.core import resolve_project as r; print(night._files(r(sys.argv[1]))[1])' "$PROJECT")" >> "$TEAM/logs/launchd.log" 2>/dev/null
  fi
  echo "=== nightly done $(date '+%F %T') ===" >> "$TEAM/logs/launchd.log"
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

# ONE composition root for the orchestrator: agentconfig/bin/run-session reads
# LLM_BACKEND (agy-sub, claude-sub, opencode-sub, or OpenCode default) and sends
# this prompt inside $TEAM using the active tool's native session mechanism.
RUN_SESSION="${RUN_SESSION:-$HOME/agentconfig/bin/run-session}"
SESSION_NAME="dev-team $PROJECT $(date +%F)"
SENTINEL="$TEAM/logs/rc-done-${PROJECT}-$(date +%F).flag"
UNATTENDED_NOTE="This is a scheduled, unattended run: nobody is watching live and nobody will answer a question. Never stop to wait for input or approval. A decision only the owner can make is recorded with the dev-team asks/mail verbs and the run carries on or ends with a report."
echo "=== orchestrator: backend=${LLM_BACKEND:-opencode} session='$SESSION_NAME' ===" >> "$TEAM/logs/launchd.log"
"$RUN_SESSION" \
  --cwd "$TEAM" \
  --title "$SESSION_NAME" \
  --role orchestrator \
  --skill dev-team \
  --prompt "$PROMPT" \
  --timeout 5400 \
  --unattended-note "$UNATTENDED_NOTE" \
  --sentinel "$SENTINEL" \
  --stop-prefix "dev-team $PROJECT " \
  >> "$TEAM/logs/launchd.log" 2>&1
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
