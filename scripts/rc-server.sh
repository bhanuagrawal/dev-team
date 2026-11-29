#!/bin/bash
# rc-server.sh — keep one Claude Remote Control server alive for dev-team.
#
# The server exposes a single, persistent session at claude.ai/code (and in the
# Claude mobile app) so a nightly run can be watched and steered from anywhere.
# launchd owns this process (RunAtLoad + KeepAlive); --continue reattaches to the
# same cloud session on restart, so the URL recorded in logs/rc-session.url is
# stable across machine reboots and server restarts.
#
# Only the ORCHESTRATOR moves into the remote session. The launchd nightly job
# still owns the emulator baseline, watchdog, autopromote, alarm and mail.
set -u
TEAM="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLI="${CLAUDE_CLI:-$HOME/Generic/.venv-opencode-go-test/lib/python3.15/site-packages/claude_agent_sdk/_bundled/claude}"
LOG="$TEAM/logs/rc-server.log"
URL_FILE="$TEAM/logs/rc-session.url"
PEER_FILE="$TEAM/.pipeline/rc-peer.json"
POINTER="$HOME/.claude/projects/-Users-bhanuagrawal-dev-team/bridge-pointer.json"
mkdir -p "$TEAM/logs" "$TEAM/.pipeline"

exec >> "$LOG" 2>&1
echo "=== rc-server start $(date '+%F %T') ==="

# --continue only works while the bridge pointer is recent (~4h). Otherwise a
# fresh session is recorded for this directory and reattached from then on.
ARGS=()
if [ -f "$POINTER" ] && [ $(( $(date +%s) - $(stat -f %m "$POINTER" 2>/dev/null || echo 0) )) -lt 14400 ]; then
  ARGS+=(--continue)
fi

cd "$TEAM"
"$CLI" remote-control "${ARGS[@]}" --name DevTeamNightly \
  --permission-mode bypassPermissions &

# Wait for the bridge pointer, then publish the session URL for the owner.
for _ in $(seq 1 40); do
  [ -s "$POINTER" ] && break
  sleep 1
done
if [ -s "$POINTER" ]; then
  python3 - "$POINTER" "$URL_FILE" <<'PY'
import json, sys
sid = json.load(open(sys.argv[1]))["sessionId"]
if not sid.startswith("session_"):
    sid = "session_" + sid
url = f"https://claude.ai/code/{sid}"
open(sys.argv[2], "w").write(url + "\n")
print("=== RC session:", url, "===")
PY
else
  echo "=== RC session URL not recorded (no bridge pointer) ==="
fi

# Record the RC session's cross-session peer name. The CLI derives this name at
# startup (e.g. dev-team-cd) and it is what nightly.sh's messenger addresses.
# Discovery is retried because other transient sessions can be in the list
# briefly while this server is coming up. The RC session is the newest one.
PEER=""
for _ in $(seq 1 6); do
  PEER=$("$CLI" -p "Call ListAgents. Copy its ENTIRE raw output verbatim into your reply — every line, including the 'Peer sessions' header and the status after each name." \
    --model "$(python3 -c 'import sys, pathlib; sys.path.insert(0, str(pathlib.Path.home() / "agentconfig")); from llm_backends import role_model; print(role_model("nothink"))')" --permission-mode bypassPermissions 2>/dev/null \
    | python3 -c '
import re, sys
text = sys.stdin.read()
rows = re.findall(r"^\s*([A-Za-z0-9_-]+)\s*\[[0-9a-f]+\]\s*·\s*interactive\s*·\s*idle\s*·\s*started\s+(\d+)s? ago", text, re.M)
print(min(rows, key=lambda r: int(r[1]))[0] if rows else "")
' 2>/dev/null)
  [ -n "$PEER" ] && break
  sleep 5
done
python3 - "$PEER" "$PEER_FILE" <<'PY'
import datetime, json, pathlib, sys
name = sys.argv[1].strip() or None
pathlib.Path(sys.argv[2]).write_text(json.dumps(
    {"peer": name, "recorded_at": datetime.datetime.now().isoformat()}
) + "\n")
print("=== RC peer:", name, "===")
PY

wait
