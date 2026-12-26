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
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .core import TEAM_ROOT, load_json

BACKENDS = ("claude-sub", "agy-sub", "opencode-sub")
AGENTCONFIG = Path(os.environ.get("AGENTCONFIG_HOME") or Path.home() / "agentconfig")


class ToolDown(RuntimeError):
    """An AI or a tool could not answer. The step is NOT done: the run stops on
    its last checkpoint and the next invocation retries the same step."""


class NotYet(ToolDown):
    """A step whose result code could not confirm: run again, and it continues there."""


def config() -> dict:
    return load_json(TEAM_ROOT / "config" / "graph.json", {}) or {}


def ask(backend: str, prompt: str, role: str = "evaluator", timeout: int = 900) -> str:
    """One text-only answer from a fresh session with no tools and no memory."""
    return ask_counted(backend, prompt, role, timeout)[0]


def ask_counted(backend: str, prompt: str, role: str = "evaluator",
                timeout: int = 900) -> tuple[str, dict]:
    """(the answer, the tokens it really took)."""
    if str(AGENTCONFIG) not in sys.path:
        sys.path.insert(0, str(AGENTCONFIG))
    try:
        from llm_backends import get_chat

        async def go():
            kw = {} if backend == "claude-sub" else {"timeout": timeout}
            chat = get_chat(role, backend=backend, **kw)
            return await asyncio.wait_for(chat.ask(prompt), timeout + 60)

        reply = asyncio.run(go())
    except Exception as exc:
        raise ToolDown(f"{backend}: {str(exc)[:300] or exc.__class__.__name__}") from exc
    if not reply.text.strip():
        raise ToolDown(f"{backend}: empty answer")
    use = getattr(reply, "usage", None)
    return reply.text, {"sent": use.prompt_tokens, "written": use.completion_tokens} if use else {}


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


def code_session(backend: str, cwd: Path, title: str, prompt: str, sentinel: Path, timeout: int,
                 log_path: Path, tools: Path, resume: str = "") -> tuple[int, dict]:
    """One coding session inside `cwd`: a shell, the files and the team's own tools (`tools`
    is the file `tools.config` wrote), nothing else the owner has set up. `resume` continues
    an earlier conversation of the same AI. Returns (exit code, {session, usage})."""
    report = sentinel.with_suffix(".report.json")
    report.unlink(missing_ok=True)
    argv = [str(AGENTCONFIG / "bin" / "run-session"), "--backend", backend,
            "--cwd", str(cwd), "--title", title, "--role", "worker", "--lean",
            "--prompt", prompt, "--timeout", str(timeout), "--sentinel", str(sentinel),
            "--mcp-config", str(tools), "--report", str(report), "--unattended-note",
            "Nobody is watching this session. Never stop to wait for input: end with the "
            "tool your instructions name."]
    if resume:
        argv += ["--resume", resume]
    # A coding AI is not the run: it may not release or push app code to main.
    env = {k: v for k, v in os.environ.items() if k not in ("DEVTEAM_GRAPH_RUN", "DEVTEAM_COMMAND")}
    env["LLM_BACKEND"] = backend
    with log_path.open("a") as out:
        try:
            rc = subprocess.run(argv, cwd=cwd, env=env, stdout=out,
                                stderr=subprocess.STDOUT, timeout=timeout + 300).returncode
        except (subprocess.TimeoutExpired, OSError) as exc:
            out.write(f"\ncode_session: {exc}\n")
            rc = 124
    return rc, load_json(report, {}) or {}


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
