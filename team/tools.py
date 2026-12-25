"""The tools an AI session of `devteam graph` gets, served over MCP (stdio).

A session has a shell and the files of its tree. Everything the team knows or decides comes
through here instead of commands it has to remember: the rules, the design, the compiler, the
gates, a question to the orchestrator, and saying it is finished. The step that starts the
session writes a small context file; `config()` turns it into what `run-session --mcp-config`
takes. Nothing here blocks the graph's own checks: the steps after the coder run them again.
"""
from __future__ import annotations

import contextlib
import json
import shlex
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable

SERVER = "devteam"
ROOT = Path(__file__).resolve().parent.parent
LONGEST = 8000  # characters of an answer; a build log's end says what failed


class Tool:
    def __init__(self, fn: Callable[..., str], about: str, **fields: Any):
        """`fields`: name=(type, meaning), or (type, meaning, None) when it may be left out."""
        self.fn, self.about = fn, about
        self.schema = {"type": "object", "additionalProperties": False,
                       "properties": {k: {**({"type": f[0]} if isinstance(f[0], str) else f[0]),
                                          "description": f[1]} for k, f in fields.items()},
                       "required": [k for k, f in fields.items() if len(f) == 2]}


STRINGS = {"type": "array", "items": {"type": "string"}}


class Session:
    """What one AI session may do. `ctx`: project, tree, spec, result, done, tools."""

    def __init__(self, ctx: dict):
        self.ctx = ctx
        self.project, self.tree = Path(ctx["project"]), Path(ctx["tree"])

    def _task(self) -> dict:
        return json.loads(Path(self.ctx["spec"]).read_text())

    def _profile(self) -> dict:
        from .core import profile_of
        return profile_of(self.project)

    def _cli(self, *argv: str) -> str:
        """A team command that has not become plain code yet."""
        r = subprocess.run([sys.executable, str(ROOT / "cli.py"), *argv], cwd=ROOT,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        return ("OK\n" if r.returncode == 0 else "FAILED\n") + (r.stdout + r.stderr).strip()

    # -- what the task is judged against

    def rules(self, ids: str = "") -> str:
        from . import law
        if not ids:
            return "\n".join(f"{c['id']}: {c['text']}" for c in law.clauses(self.project))
        return "\n\n".join(law.show(self.project, i)[1] for i in ids.replace(",", " ").split())

    def compile(self) -> str:
        from . import platforms
        ok, why = platforms.run_gates(self.tree, self._profile(), lambda *_: None)
        return "OK: it compiles" if ok else why

    def check(self) -> str:
        from . import verify, work
        refused = work.gates(self.project, str(self.tree), verify.base_of(self.tree), self.ctx["spec"], False,
                             json.loads(self.ctx.get("server") or "{}"))
        return "FAIL\n" + "\n".join(refused) if refused else "PASS"

    # -- the design

    def design_question(self) -> str:
        from . import designer
        task = self._task()
        state = designer.status(self.project, task, root=self.tree)
        return (f"State now: {state['state']} {state.get('decision') or ''}\n\n"
                + designer.compile_brief(self.project, task, root=self.tree)["prompt"]
                + "\nGive the answer with the tool `design_answer`; the screens are made with "
                "`screen_change`, `screen_new` and `screen_write`, not with commands.")

    def design_answer(self, **answer: Any) -> str:
        from . import designer
        answer["screen"] = {"id": answer.pop("screen_id", ""), "title": answer.pop("screen_title", "")}
        got = designer.record(self.project, self._task(), answer, root=self.tree)
        return f"Recorded: {got['decision']} {got['screen'].get('title') or ''}"

    def screen_change(self, screen: str, change: str) -> str:
        return self._cli("stitch-tweak", self.project.name, "--screen", screen,
                         "--change", change, "--worktree", str(self.tree))

    def screen_new(self, name: str, spec: dict, device: str = "MOBILE") -> str:
        path = Path(self.ctx["result"]).with_suffix(".screen.json")
        path.write_text(json.dumps(spec))
        return self._cli("stitch-screen", self.project.name, "--screen", name, "--generate", "--device",
                         device, "--spec", str(path), "--worktree", str(self.tree))

    def screen_write(self, screen: str, html_file: str) -> str:
        return self._cli("stitch-write", self.project.name, "--screen", screen,
                         "--html", html_file, "--worktree", str(self.tree))

    # -- the end of the session

    def _end(self, **said: Any) -> str:
        Path(self.ctx["result"]).write_text(json.dumps(said))
        Path(self.ctx["done"]).touch()
        return "Noted. Stop here: end your turn now, with no more tool calls."

    def finish(self, summary: str, **more: Any) -> str:
        return self._end(status="done", summary=summary, **more)

    def ask(self, question: str) -> str:
        return self._end(status="blocked", summary=question)

    def dispute(self, reason: str) -> str:
        return self._end(status="dispute", summary=reason)


TOOLS: dict[str, Tool] = {
    "rules": Tool(Session.rules, "The app's product rules. Without ids: every rule in one line. "
                  "With ids: those rules in full detail.", ids=("string", "e.g. 'P3 P8'", None)),
    "compile": Tool(Session.compile, "Compile what this task's project builds. Minutes, not seconds."),
    "check": Tool(Session.check, "Run every gate the next step will run on your change, except the "
                  "phone walk. Use it once, when you think you are finished."),
    "design_question": Tool(Session.design_question, "What the designer has to decide for this task, "
                            "with the screens that exist."),
    "design_answer": Tool(
        Session.design_answer, "Record the design decision for this task.",
        decision=({"type": "string", "enum": ["local_system", "existing_screen", "tweak_screen",
                                              "new_screen", "not_applicable"]}, "one of the options"),
        reason=("string", "one short paragraph"),
        screen_id=("string", "the screen it is about", None),
        screen_title=("string", "its title", None),
        tweak=("string", "for tweak_screen: the exact change", None),
        actions=(STRINGS, "what the developer must do", None)),
    "screen_change": Tool(Session.screen_change, "Change one existing design screen and save its new "
                          "picture and HTML into the tree.",
                          screen=("string", "its id or title"), change=("string", "the exact change")),
    "screen_new": Tool(
        Session.screen_new, "Design a new screen and save it into the tree.",
        name=("string", "a short name"),
        spec=({"type": "object"}, "{title, context, zones: [], ctas: []}: what is on it"),
        device=({"type": "string", "enum": ["MOBILE", "DESKTOP", "TABLET"]}, "default MOBILE", None)),
    "screen_write": Tool(Session.screen_write, "Save HTML you wrote as an existing screen's design.",
                         screen=("string", "its id or title"), html_file=("string", "path of the file")),
    "finish": Tool(
        Session.finish, "Say you are finished. Always your last call.",
        summary=("string", "what changed, and what you could not do"),
        release_candidate=({"type": "string", "enum": ["yes", "no"]},
                           "can this build stand on its own in front of users?", None),
        release_candidate_why=("string", "one line", None),
        noticed=(STRINGS, "defects outside this task that you saw and did not fix", None)),
    "ask": Tool(Session.ask, "Ask the orchestrator the one question that blocks you, then stop. This "
                "conversation continues with the answer.", question=("string", "everything needed to decide")),
    "dispute": Tool(Session.dispute, "Say the acceptance test contradicts the task or cannot be met, "
                    "then stop.", reason=("string", "what is wrong with it")),
}

DESIGN = ["design_question", "design_answer", "screen_change", "screen_new", "screen_write"]
JOBS = {"develop": ["rules", "compile", "check", *DESIGN, "finish", "ask", "dispute"],
        "design": ["rules", *DESIGN, "finish"]}  # any other job has only `finish`


def config(folder: Path, job: str, **ctx: Any) -> Path:
    """Write the context of one session and return the file `run-session --mcp-config` reads."""
    held = folder / f"{job}.tools.json"
    held.write_text(json.dumps({k: str(v) for k, v in ctx.items()} | {"tools": JOBS.get(job, ["finish"])}))
    start = f"cd {shlex.quote(str(ROOT))} && exec {shlex.quote(sys.executable)} -m team.tools {shlex.quote(str(held))}"
    path = folder / f"{job}.mcp.json"
    path.write_text(json.dumps({"mcpServers": {SERVER: {"command": "/bin/sh", "args": ["-c", start]}}}))
    return path


def answer(session: Session, request: dict) -> dict:
    names, params = session.ctx["tools"], request.get("params") or {}
    if request["method"] == "initialize":
        return {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": "1.0"}}
    if request["method"] == "tools/list":
        return {"tools": [{"name": n, "description": TOOLS[n].about, "inputSchema": TOOLS[n].schema}
                          for n in names]}
    if request["method"] != "tools/call":
        return {}
    name, wrong = params["name"], True
    try:
        if name not in names:
            raise ValueError(f"there is no tool {name}")
        text, wrong = TOOLS[name].fn(session, **(params.get("arguments") or {})), False
    except (Exception, SystemExit) as exc:
        traceback.print_exc()
        text = f"{type(exc).__name__}: {exc}"
    return {"content": [{"type": "text", "text": text[-LONGEST:]}], "isError": wrong}


def serve(ctx: dict) -> None:
    session, out, turn = Session(ctx), sys.stdout, threading.Lock()

    def reply(request: dict) -> None:
        body = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": answer(session, request)})
        with turn:
            out.write(body + "\n")
            out.flush()

    with contextlib.redirect_stdout(sys.stderr):  # stdout carries the protocol only
        jobs = []
        for line in sys.stdin:
            request = json.loads(line)
            if "id" in request and "method" in request:  # the rest are notifications
                jobs.append(threading.Thread(target=reply, args=(request,)))
                jobs[-1].start()  # so a build does not hold up the others
        for job in jobs:
            job.join()


if __name__ == "__main__":
    serve(json.loads(Path(sys.argv[1]).read_text()))
