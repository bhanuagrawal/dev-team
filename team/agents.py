"""Which AI does which job, for `devteam graph`.

The nightlies of 2026-12-20..23 all died on one exhausted free tier, and nothing
had asked the tool whether it could answer before the run was spent. So every
candidate is PROBED first, a dead one is skipped, and the reviewer is picked to
be a different vendor than the coder whenever one answers.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from .core import TEAM_ROOT, load_json

BACKENDS = ("claude-sub", "agy-sub", "opencode-sub")
AGENTCONFIG = Path(os.environ.get("AGENTCONFIG_HOME") or Path.home() / "agentconfig")


class ToolDown(RuntimeError):
    """An AI or a tool could not answer. The step is NOT done: the run stops on
    its last checkpoint and the next invocation retries the same step."""


def config() -> dict:
    return load_json(TEAM_ROOT / "config" / "graph.json", {}) or {}


def ask(backend: str, prompt: str, role: str = "evaluator", timeout: int = 900) -> str:
    """One text-only answer from a fresh session with no tools and no memory."""
    if str(AGENTCONFIG) not in sys.path:
        sys.path.insert(0, str(AGENTCONFIG))
    try:
        from llm_backends import get_chat

        async def go() -> str:
            kw = {} if backend == "claude-sub" else {"timeout": timeout}
            chat = get_chat(role, backend=backend, **kw)
            return (await asyncio.wait_for(chat.ask(prompt), timeout + 60)).text

        text = asyncio.run(go())
    except Exception as exc:
        raise ToolDown(f"{backend}: {str(exc)[:300] or exc.__class__.__name__}") from exc
    if not text.strip():
        raise ToolDown(f"{backend}: empty answer")
    return text


def probe(backends=BACKENDS) -> dict[str, str]:
    """backend -> "" when it answers, else why it does not. Asked in parallel."""
    def one(b: str) -> str:
        try:
            ask(b, "Reply with exactly: OK", role="llm", timeout=60)
            return ""
        except ToolDown as exc:
            return str(exc)
    names = list(dict.fromkeys(backends))
    with ThreadPoolExecutor(max_workers=len(names) or 1) as pool:
        return dict(zip(names, pool.map(one, names)))


def choose(health: dict[str, str], cfg: dict, active: str = "",
           coder: str = "", reviewer: str = "") -> dict:
    """Pick coder and reviewer from the backends that answered.

    `coder`/`reviewer` pin one by hand; a pinned backend that is down is an
    error, never a silent substitution."""
    up = [b for b, why in health.items() if not why]
    for pinned in (coder, reviewer):
        if pinned and pinned not in up:
            raise ToolDown(f"{pinned} was asked for and is down: "
                           f"{health.get(pinned) or 'not probed'}")
    order = cfg.get("coders") or [active, *BACKENDS]
    coder = coder or next((b for b in order if b in up), "")
    if not coder:
        raise ToolDown("no coding AI answers: " + "; ".join(
            f"{b} ({w})" for b, w in health.items() if w))
    wanted = cfg.get("reviewers") or list(BACKENDS)
    reviewer = (reviewer or next((b for b in wanted if b in up and b != coder), "")
                or coder)
    return {"coder": coder, "reviewer": reviewer, "independent": reviewer != coder}


def code_session(backend: str, cwd: Path, title: str, prompt: str,
                 sentinel: Path, timeout: int, log_path: Path) -> int:
    """Run one full coding session (tools on) inside `cwd`."""
    argv = [str(AGENTCONFIG / "bin" / "run-session"), "--backend", backend,
            "--cwd", str(cwd), "--title", title, "--role", "worker", "--lean",
            "--prompt", prompt, "--timeout", str(timeout),
            "--sentinel", str(sentinel), "--unattended-note",
            "Nobody is watching this session. Never stop to wait for input: write "
            "the result file your instructions name and end."]
    env = {**os.environ, "LLM_BACKEND": backend}
    with log_path.open("a") as out:
        try:
            return subprocess.run(argv, cwd=cwd, env=env, stdout=out,
                                  stderr=subprocess.STDOUT, timeout=timeout + 300).returncode
        except (subprocess.TimeoutExpired, OSError) as exc:
            out.write(f"\ncode_session: {exc}\n")
            return 124


def session_tokens(cwd: Path, since: float) -> dict:
    """What Claude sessions in `cwd` used since `since`, from their own transcripts.
    Empty for other vendors: an unknown number is not reported as zero."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    turns: dict[str, dict] = {}
    for f in (Path.home() / ".claude" / "projects" / slug).glob("*.jsonl"):
        if f.stat().st_mtime < since:
            continue
        for line in f.read_text(errors="replace").splitlines():
            try:
                d = json.loads(line)
                at = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
                if d.get("type") == "assistant" and at >= since:
                    turns[d["message"]["id"]] = d["message"].get("usage") or {}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    if not turns:
        return {}
    total = {k: sum(int(u.get(f) or 0) for u in turns.values()) for k, f in (
        ("new", "input_tokens"), ("cached", "cache_creation_input_tokens"),
        ("reread", "cache_read_input_tokens"), ("written", "output_tokens"))}
    return {"turns": len(turns), "new": total["new"] + total["cached"],
            "reread": total["reread"], "written": total["written"]}


def extract_json(text: str) -> dict:
    """The JSON object in an answer (prose and fences around it are tolerated)."""
    dec = json.JSONDecoder()
    best: dict | None = None
    i = text.find("{")
    while i >= 0:
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict) and (best is None or len(obj) >= len(best)):
            best = obj
        i = text.find("{", end)
    if best is None:
        raise ValueError("no JSON object in the answer")
    return best
