"""THE BROWSER WALK — a web client is opened before it ships, like the phone.

Why (owner approval 2026-12-07, "Approved" on the platform-parity plan)
-----------------------------------------------------------------------
Law 5 says nothing ships unwalked, and until this module it held for one
platform. BookSwap's browser client (`web/`) went live through GitHub Pages the
moment its bundle reached `main`, and `verify` accepted an EMULATOR walk as the
evidence for a `web/src/*.tsx` diff — a walk of an APK vouching for a page the
APK never runs. Every web regression BookSwap shipped (the copy that
contradicted P13 for two days, the session that signed readers out every hour)
went out with a green phone walk beside it.

What a web walk is
------------------
The same evidence the emulator walk records, from a headless browser:

  * the dev server of the TASK TREE (`vite`, so the debug email+password door
    exists — a release bundle never draws it, and it refuses production hosts),
  * signed in with the audit account against the REAL backend (law 5: no mock),
  * the journey's declared browser steps (`flows[].web.steps` in
    `docs/ux-flows.json`), each step recording the words on screen and a still,
  * a verdict: the goal's words (`web.done_when`, else the flow's `expect` text)
    were seen, no step failed, the page threw no uncaught error.

The steps are declared, not improvised: a browser page has stable labels, so a
walk is deterministic and needs no model — and a step that cannot find its
label IS the finding.

The result lands beside the phone's (`.pipeline/ux_flows/@web/<flow>/result.json`)
in the phone's shape, so `verify`, the core gate and the parity grid read both
platforms with one reader.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from .core import now_iso, profile_of, run, save_json

RUNNER_DIR = Path(__file__).parent / "browser"
RUNNER = RUNNER_DIR / "runner.mjs"


# --------------------------------------------------------------------------- #
# Where a platform's walk is recorded — one reader for every platform.
# --------------------------------------------------------------------------- #

def result_path(project: Path, fid: str, platform: str = "android") -> Path:
    """The phone keeps its historical path; every other platform gets `@<name>/`."""
    from . import ux_flow
    base = ux_flow.run_dir(project)
    slug = ux_flow._slug(str(fid))
    if platform in ("", "android"):
        return base / slug / "result.json"
    return base / f"@{platform}" / slug / "result.json"


def read_result(project: Path, fid: str, platform: str = "android") -> dict:
    try:
        return json.loads(result_path(project, fid, platform).read_text())
    except Exception:
        return {}


def walk_problem(project: Path, flow: dict, platform: str = "android") -> str | None:
    """None when the last walk of `flow` on `platform` passed, else why not."""
    if platform in ("", "android"):
        from . import ux_flow
        return ux_flow.walk_problem(project, flow)
    data = read_result(project, str(flow.get("id")), platform)
    if not data:
        return f"never walked on {platform}"
    if data.get("crashes"):
        return f"the page threw ({data['crashes'][0][:120]})"
    if not data.get("goal_reached"):
        return f"did not reach the goal on {platform}: {str(data.get('reason') or '?')[:160]}"
    bad = [e for e in (data.get("expects") or []) if not e.get("ok")]
    if bad:
        return "; ".join(f"{e.get('kind')}: {e.get('detail')}" for e in bad)
    return None


# --------------------------------------------------------------------------- #
# The runtime: Playwright, installed once beside the runner.
# --------------------------------------------------------------------------- #

def runtime_ready() -> bool:
    return (RUNNER_DIR / "node_modules" / "playwright" / "package.json").is_file()


def setup(log=print) -> tuple[bool, str]:
    """Install the driver's one dependency. Uses the machine's Chrome to run."""
    if runtime_ready():
        return True, "browser walk runtime ready"
    log(f"~ installing the browser walk driver in {RUNNER_DIR}")
    res = run(["npm", "install", "--no-audit", "--no-fund"], RUNNER_DIR, timeout=600)
    if res.returncode != 0:
        return False, "npm install failed: " + (res.stdout + res.stderr)[-800:]
    return True, "browser walk runtime installed"


# --------------------------------------------------------------------------- #
# Serving the task tree
# --------------------------------------------------------------------------- #

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_up(url: str, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 - localhost
                if resp.status < 500:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def serve_cmd(plat: dict, port: int) -> str:
    custom = str(plat.get("serve") or "").strip()
    if custom:
        return custom.replace("{port}", str(port))
    return f"npx vite --port {port} --strictPort --host 127.0.0.1"


def web_platform(profile: dict, name: str | None = None) -> tuple[str, dict] | None:
    """The browser platform to walk: the named one, else the only node client."""
    from . import platforms
    clients = {n: p for n, p in platforms.declared(profile).items()
               if p.get("kind") == "node" and p["state"] in platforms.CLIENT_STATES}
    if name:
        plat = platforms.declared(profile).get(name)
        return (name, {**plat, **(profile.get("platforms", {}).get(name) or {})}) if plat else None
    if len(clients) == 1:
        n, p = next(iter(clients.items()))
        return n, {**p, **(profile.get("platforms", {}).get(n) or {})}
    return None


# --------------------------------------------------------------------------- #
# The walk
# --------------------------------------------------------------------------- #

def _expects(flow: dict, seen: str) -> list[dict]:
    """The flow's `expect` checks that a browser can read: words on screen."""
    out = []
    for exp in (flow.get("web") or {}).get("expect") or flow.get("expect") or []:
        if not isinstance(exp, dict) or exp.get("kind") != "text":
            continue
        want = [str(w) for w in (exp.get("all") or exp.get("any") or []) if str(w).strip()]
        if not want:
            continue
        hits = [w for w in want if " ".join(w.split()).lower() in seen]
        ok = len(hits) == len(want) if exp.get("all") else bool(hits)
        out.append({"kind": "text", "ok": ok,
                    "detail": ("saw " if ok else "never saw ") +
                              ", ".join(repr(w) for w in (want if ok else
                                                          [w for w in want if w not in hits]))})
    return out


def evaluate(flow: dict, raw: dict) -> dict:
    """Turn the runner's record into a verdict in the phone walk's shape."""
    steps = raw.get("steps") or []
    seen = "\n".join(" ".join(str(t).split()).lower()
                     for s in steps for t in (s.get("texts") or []))
    failed = next((s for s in steps if s.get("error")), None)
    web = flow.get("web") or {}
    done_when = [str(w) for w in (web.get("done_when") or []) if str(w).strip()]
    expects = _expects(flow, seen)
    missing = [w for w in done_when if " ".join(w.split()).lower() not in seen]
    crashes = list(raw.get("page_errors") or [])
    if raw.get("error"):
        reached, reason = False, f"the browser failed: {raw['error'][:200]}"
    elif failed:
        reached, reason = False, (f"step {failed.get('step')} "
                                  f"{json.dumps(failed.get('action'))[:120]} failed: "
                                  f"{str(failed.get('error'))[:200]}")
    elif missing:
        reached, reason = False, "the goal never appeared: " + ", ".join(repr(m) for m in missing[:3])
    elif not done_when and not expects:
        reached, reason = False, ("the journey declares no browser goal "
                                  "(`web.done_when` or a text `expect`)")
    else:
        reached, reason = True, "every step ran and the goal was on screen"
    return {
        "flow": flow.get("id"), "platform": "web", "driver": "browser",
        "goal_reached": reached and not crashes,
        "outcome": "reached" if reached and not crashes else "stopped",
        "reason": reason if not crashes else f"the page threw: {crashes[0][:200]}",
        "crashes": crashes,
        "console_errors": (raw.get("console_errors") or [])[:20],
        "expects": expects if (flow.get("core") or expects) else None,
        "steps": steps,
    }


def walk(project: Path, flow_id: str, worktree: Path | None = None,
         platform: str | None = None, log=print, url: str | None = None) -> dict:
    """Walk one journey in the browser on the task tree; record and return it."""
    from . import core_walk, ux_flow

    tree = Path(worktree) if worktree else Path(project)
    profile = profile_of(tree)
    picked = web_platform(profile, platform)
    if not picked:
        raise SystemExit("web-walk: no browser platform is declared "
                         f"(`devteam platform {Path(project).name} --set web building --dir web …`)")
    name, plat = picked
    flows = {str(f.get("id")): f for f in ux_flow.load_spec(tree).get("flows") or []
             if isinstance(f, dict)}
    flow = flows.get(flow_id)
    if not flow:
        raise SystemExit(f"web-walk: no journey '{flow_id}' in docs/ux-flows.json")
    if name not in (flow.get("platforms") or []):
        raise SystemExit(f"web-walk: '{flow_id}' does not list '{name}' in its platforms "
                         "— declare the journey on this platform first (`devteam parity`)")
    steps = (flow.get("web") or {}).get("steps")
    if not steps:
        raise SystemExit(f"web-walk: '{flow_id}' declares no `web.steps` — write the "
                         "browser path (signin, click, fill, wait) in docs/ux-flows.json")

    ok, msg = setup(log)
    if not ok:
        raise SystemExit(f"web-walk: {msg}")
    account = ux_flow.audit_account(project, root=tree)
    out_dir = result_path(project, flow_id, name).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("step-*.png"):
        old.unlink()

    server = None
    web_dir = tree / plat["dir"] if plat.get("dir") else tree
    try:
        if not url:
            if not (web_dir / "node_modules").is_dir():
                log(f"~ npm ci in {web_dir}")
                res = run(["npm", "ci", "--no-audit", "--no-fund"], web_dir, timeout=900)
                if res.returncode != 0:
                    raise SystemExit("web-walk: npm ci failed: " + (res.stdout + res.stderr)[-600:])
            port = _free_port()
            cmd = serve_cmd(plat, port)
            log(f"~ serving {web_dir.name}/: {cmd}")
            server = subprocess.Popen(["/bin/sh", "-c", cmd], cwd=str(web_dir),
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
            url = f"http://127.0.0.1:{port}{(flow.get('web') or {}).get('path') or '/'}"
            if not _wait_up(url, 90):
                raise SystemExit(f"web-walk: the dev server never answered at {url}")
        job = {"url": url, "steps": steps, "outdir": str(out_dir),
               "audit": {"email": account.get("email", ""),
                         "password": account.get("password", "")},
               "timeout_ms": int((flow.get("web") or {}).get("timeout_ms") or 15000),
               "geolocation": (flow.get("web") or {}).get("geolocation")}
        log(f"~ walking '{flow_id}' in the browser ({len(steps)} step(s))")
        proc = subprocess.run(["node", str(RUNNER)], input=json.dumps(job), cwd=str(RUNNER_DIR),
                              capture_output=True, text=True,
                              timeout=int(flow.get("seconds") or 300))
        try:
            raw = json.loads(proc.stdout or "{}")
        except ValueError:
            raw = {"error": (proc.stderr or proc.stdout or "no output")[-600:]}
    finally:
        if server is not None:
            try:
                os.killpg(server.pid, 15)
            except Exception:
                server.terminate()
    result = evaluate(flow, raw)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(tree),
                          capture_output=True, text=True)
    result.update({
        "at": now_iso(),
        "platform": name,
        "commit": (head.stdout or "").strip(),
        "tree": core_walk.work_tree_hash(tree) if (tree / ".git").exists() else "",
        "url": url,
    })
    save_json(result_path(project, flow_id, name), result)
    return result


def format_result(result: dict) -> str:
    lines = [f"WEB WALK — {result.get('flow')} on {result.get('platform')}",
             f"  verdict:  {'PASS' if result.get('goal_reached') else 'FAIL'} — {result.get('reason')}"]
    for step in result.get("steps") or []:
        mark = "✗" if step.get("error") else "·"
        words = " | ".join((step.get("texts") or [])[:4])
        lines.append(f"  {mark} {step.get('step'):>2} {json.dumps(step.get('action'))[:70]}"
                     f"  → {words[:90]}")
        if step.get("error"):
            lines.append(f"       {step['error'][:160]}")
    for exp in result.get("expects") or []:
        lines.append(f"  {'✓' if exp.get('ok') else '✗'} expect {exp.get('detail')}")
    return "\n".join(lines)


__all__: list[Any] = ["walk", "walk_problem", "result_path", "read_result", "setup",
                      "evaluate", "format_result", "runtime_ready"]
