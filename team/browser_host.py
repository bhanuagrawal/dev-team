"""Host-aware browser control adapter for dev-team.

dev-team can be driven by different agentic hosts:
- Antigravity (`ANTIGRAVITY_*` env) -> Antigravity's built-in `browser` subagent
- Claude (`CLAUDECODE` / `LLM_BACKEND=claude-sub`) -> Claude's native browser tool
  (Claude in Chrome / browser MCP)
- OpenCode (`OPENCODE_*` env / standalone default) -> `browser-control` CLI/relay

Instead of hardcoding OpenCode's `browser-control` everywhere, code and ask
reviews inspect which agentic host is driving this run and either run OpenCode's
`browser-control` or emit a structured browser-control request for the active
host agent to fulfill with its own browser tool.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping

OPENCODE_HARNESS_CONFIGS = (
    ".config/opencode/opencode.jsonc",
    ".config/opencode/opencode.json",
    ".opencode/opencode.json",
    ".codex/config.json",
)

_ANTIGRAVITY_ENV_KEYS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_ROOT_CONVERSATION_ID",
    "ANTIGRAVITY_AGENTAPI_EXE",
    "ANTIGRAVITY_APP_DATA_DIR",
)

_CLAUDE_ENV_KEYS = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_SESSION_ID",
    "CLAUDE_PROJECT_DIR",
)

_OPENCODE_ENV_KEYS = (
    "OPENCODE_CLIENT",
    "OPENCODE_SESSION_ID",
    "OPENCODE_ORCHESTRATOR_PROVIDER",
    "OPENCODE_ORCHESTRATOR_MODEL",
    "OPENCODE_API_KEY",
    "OPENCODE_SERVER_PASSWORD",
)

_HOST_ALIASES = {
    "antigravity": "antigravity",
    "agy": "antigravity",
    "gemini": "antigravity",
    "claude": "claude",
    "claude-code": "claude",
    "claude-sub": "claude",
    "opencode": "opencode",
    "browser-control": "opencode",
    "codex": "opencode",
}


def detect_agent_host(env: Mapping[str, str] | None = None,
                      home: Path | None = None) -> str:
    """Return which agentic host is driving dev-team: antigravity | claude | opencode."""
    env = os.environ if env is None else env
    home = Path(home or Path.home())

    for key in ("DEVTEAM_BROWSER_HOST", "DEVTEAM_AGENT_HOST", "AGENT_HOST"):
        raw = (env.get(key) or "").strip().lower()
        if raw in _HOST_ALIASES:
            return _HOST_ALIASES[raw]

    # Live session markers win over inherited environment variables (for example,
    # a macOS user session may export OPENCODE_* globally even inside Antigravity).
    if any((env.get(k) or "").strip() for k in _ANTIGRAVITY_ENV_KEYS):
        return "antigravity"
    backend = (env.get("LLM_BACKEND") or "").strip().lower()
    if backend == "claude-sub" or any((env.get(k) or "").strip() for k in _CLAUDE_ENV_KEYS):
        return "claude"
    if backend == "opencode" or any((env.get(k) or "").strip() for k in _OPENCODE_ENV_KEYS):
        return "opencode"

    if shutil.which("browser-control") or any(
        (home / rel).is_file() for rel in OPENCODE_HARNESS_CONFIGS
    ):
        return "opencode"
    if (home / ".claude.json").is_file() or (home / ".claude").is_dir():
        return "claude"
    if (home / ".gemini" / "antigravity").is_dir():
        return "antigravity"
    return "opencode"


def _read_opencode_texts(home: Path) -> list[str]:
    texts: list[str] = []
    for rel in OPENCODE_HARNESS_CONFIGS:
        try:
            texts.append((home / rel).read_text(errors="ignore"))
        except OSError:
            continue
    return texts


def browser_profile(env: Mapping[str, str] | None = None,
                    home: Path | None = None,
                    texts: list[str] | None = None) -> dict[str, Any]:
    """Describe browser capability and instructions for the active agent host."""
    env_map = os.environ if env is None else env
    home_dir = Path(home or Path.home())
    host = detect_agent_host(env=env_map, home=home_dir)

    if host == "antigravity":
        in_live_session = any((env_map.get(k) or "").strip() for k in _ANTIGRAVITY_ENV_KEYS)
        agy_dir = home_dir / ".gemini" / "antigravity"
        available = in_live_session or agy_dir.is_dir()
        evidence = (
            "active host is Antigravity (built-in browser subagent)"
            if in_live_session
            else f"Antigravity config present at {agy_dir}" if agy_dir.is_dir()
            else "Antigravity selected, but neither live session env nor ~/.gemini/antigravity found"
        )
        return {
            "id": "browser",
            "host": "antigravity",
            "driver": "antigravity-browser",
            "label": "Antigravity browser subagent (built-in browser control)",
            "available": available,
            "evidence": evidence,
            "run": (
                "ask the active Antigravity agent to run the steps above with its "
                "native `browser` subagent (`invoke_subagent` with TypeName \"browser\")"
            ),
            "open_note": "Antigravity's built-in `browser` subagent — ask the user if sign-in is needed",
        }

    if host == "claude":
        in_live_session = (
            (env_map.get("LLM_BACKEND") or "").strip().lower() == "claude-sub"
            or any((env_map.get(k) or "").strip() for k in _CLAUDE_ENV_KEYS)
        )
        claude_cfg = home_dir / ".claude.json"
        claude_dir = home_dir / ".claude"
        available = in_live_session or claude_cfg.is_file() or claude_dir.is_dir()
        evidence = (
            "active host is Claude (native Claude browser control)"
            if in_live_session
            else f"Claude config present at {claude_cfg if claude_cfg.is_file() else claude_dir}"
            if available
            else "Claude host selected, but no Claude session/config detected"
        )
        return {
            "id": "browser",
            "host": "claude",
            "driver": "claude-browser",
            "label": "Claude native browser control (Claude in Chrome / browser MCP)",
            "available": available,
            "evidence": evidence,
            "run": (
                "ask the active Claude agent to run the steps above using Claude's "
                "own browser control (Claude in Chrome / browser MCP)"
            ),
            "open_note": "Claude's native browser control — never shell out to another agent's relay",
        }

    # OpenCode / standalone CLI -> browser-control relay
    cfg_texts = _read_opencode_texts(home_dir) if texts is None else texts
    evidence = ""
    found = shutil.which("browser-control")
    if found:
        evidence = f"browser-control at {found}"
    elif any("browser-control" in t for t in cfg_texts):
        evidence = "browser-control declared in harness config"
    else:
        skill_dir = home_dir / ".agents" / "skills" / "browser-control"
        if skill_dir.is_dir():
            evidence = f"skill browser-control installed at {skill_dir}"
    return {
        "id": "browser",
        "host": "opencode",
        "driver": "browser-control",
        "label": "browser-control (OpenCode — the owner's own logged-in Chromium)",
        "available": bool(evidence),
        "evidence": evidence or (
            "not detected on this machine (no browser-control binary, harness config entry, "
            "or agent skill) — the work is still an agent's; ask the host agent or start browser-control"
        ),
        "run": "browser-control execute '<playwright steps above>'",
        "open_note": "browser-control drives the tab that is already signed in — never a fresh profile",
    }


def host_request_message(task: str, *, url: str = "", steps: list[str] | None = None,
                         host: str | None = None, env: Mapping[str, str] | None = None,
                         home: Path | None = None) -> str:
    """Build a structured request asking the current agentic tool to drive its browser."""
    prof = browser_profile(env=env, home=home)
    active_host = host or prof["host"]
    payload = {
        "kind": "BROWSER_HOST_REQUEST",
        "host": active_host,
        "driver": prof["driver"],
        "how": prof["run"],
        "task": task or "run browser action",
        **({"url": url} if url else {}),
        **({"steps": steps} if steps else {}),
    }
    return (
        f"[BROWSER_HOST_REQUEST] Host `{active_host}` should execute this browser step via "
        f"{prof['label']}. {prof['run']}. Payload: {json.dumps(payload, ensure_ascii=False)}"
    )


def strip_relay_banner(stdout: str) -> str:
    """Return only the trailing JSON document when a relay prepends a session banner."""
    out = stdout or ""
    start = out.find("{")
    end = out.rfind("}")
    if start >= 0 and end > start:
        return out[start:end + 1]
    return out


def execute_browser_script(
    script: str,
    *,
    task: str = "",
    url: str = "",
    steps: list[str] | None = None,
    json_output: bool = True,
    timeout: int = 240,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a browser script through the active agent host when supported.

    Under OpenCode, executes `browser-control execute` directly (unless overridden
    by `DEVTEAM_BROWSER_BRIDGE_CMD`). Under Antigravity or Claude, Python scripts
    cannot invoke the IDE's native browser tool directly, so this returns a clean
    `[BROWSER_HOST_REQUEST]` response instructing the active agentic host to run
    the browser task with its own native browser control.
    """
    env_map = os.environ if env is None else env
    prof = browser_profile(env=env_map, home=home)
    bridge = (env_map.get("DEVTEAM_BROWSER_BRIDGE_CMD") or "").strip()
    if bridge:
        argv = shlex.split(bridge) + [script]
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return subprocess.CompletedProcess(
            res.args, res.returncode, strip_relay_banner(res.stdout or ""), res.stderr or ""
        )

    if prof["host"] == "opencode":
        binary = shutil.which("browser-control")
        if binary:
            cmd = [binary, "execute"]
            if json_output:
                cmd.append("--json")
            cmd.append(script)
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return subprocess.CompletedProcess(
                res.args, res.returncode, strip_relay_banner(res.stdout or ""), res.stderr or ""
            )

    msg = host_request_message(task=task, url=url, steps=steps, host=prof["host"],
                               env=env_map, home=home)
    return subprocess.CompletedProcess(
        args=[prof["driver"]],
        returncode=2,
        stdout="",
        stderr=msg,
    )
