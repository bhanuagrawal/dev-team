"""What a run is doing right now, in plain lines, for whoever is looking on.

The run writes everything into its own `run.log`: each step, every command the coding AI runs
and what it says, every tap of a phone walk. This reads what is new there and makes it
readable. It only reads, so it works the same in every AI tool and in a terminal."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from .core import load_json, pipeline_dir

MOST = 60  # lines shown at once; the rest is named, never silently dropped
_TOOL = re.compile(r"^  · (\S+) (\{.*)$")
_STEP = re.compile(r"^\[(\d\d:\d\d:\d\d)\] (▶ (\w+))?")
_TEAM = {"rules": "reads the product rules", "compile": "compiles the app", "check": "runs the gates",
         "finish": "hands in its work", "ask": "asks a question", "dispute": "disputes a finding",
         "design_answer": "settles the design", "screen_write": "updates the design screen"}
_VERB = {"read": "reads", "edit": "edits", "write": "writes", "multiedit": "edits", "grep": "searches",
         "glob": "looks for files", "bash": "runs", "shell": "runs"}


def _field(raw: str, *names: str) -> str:
    """One value out of a tool call. The log cuts long calls, so the JSON may have no end."""
    for name in names:
        if m := re.search(rf'"{name}": "((?:[^"\\]|\\.)*)', raw):
            try:
                return json.loads(f'"{m[1]}"')
            except ValueError:
                return m[1]
    return ""


def plain(line: str) -> str:
    """One line of run.log as a person would want it; "" when it says nothing."""
    line = line.rstrip()
    if m := _TOOL.match(line):
        tool, raw = m[1], m[2]
        if tool.startswith("mcp__devteam__"):
            name = tool.rsplit("__", 1)[1]
            return "    · " + _TEAM.get(name, name.replace("_", " "))
        said = _field(raw, "description")
        if not said:
            said = _field(raw, "command", "file_path", "filePath", "AbsolutePath", "CommandLine", "pattern", "path")
            said = re.sub(r"^(cd \S+\s*(;|&&)\s*)+", "", said)
            if said.startswith("/") and " " not in said:
                said = Path(said).name
        said = " ".join(said.split())[:140]
        return f"    · {_VERB.get(tool.lower(), tool)} {said}".rstrip()
    if not line.strip() or line.startswith("— "):
        return ""
    if _STEP.match(line):
        if "] ~ " in line:  # a walk or a build telling what it does
            when, said = line.split("] ~ ", 1)
            return f"    {when[1:]} {re.sub(r'^(ux-flow|ux-video): ', '', said)[:260]}"
        return line[:400]
    return "    " + line.strip()[:300]


def _run(project: Path) -> str:
    return str((load_json(pipeline_dir(project) / "graph" / "current.json") or {}).get("run_id") or "")


def _log(project: Path, run: str) -> Path:
    return pipeline_dir(project) / "graph" / run / "run.log"


def here(project: Path) -> dict:
    """The place in the log to read on from: its end, now."""
    run = _run(project)
    path = _log(project, run)
    return {"run": run, "at": path.stat().st_size if run and path.exists() else 0}


def news(project: Path, place: dict) -> tuple[list[str], dict]:
    """What the run wrote since `place`, and the new place. Another run is read from its start."""
    run = _run(project)
    if not run:
        return [], place
    at = int(place.get("at") or 0) if place.get("run") == run else 0
    path = _log(project, run)
    if not path.exists():
        return [], {"run": run, "at": 0}
    with path.open("rb") as f:
        f.seek(at)
        new = f.read()
    new = new[:new.rfind(b"\n") + 1]  # a line still being written waits for its end
    lines, inside = [], False
    for x in new.decode(errors="replace").splitlines():
        # A Python traceback is noise here: its last line, the error itself, is kept.
        inside = x.startswith("Traceback (") or (inside and x.startswith(" "))
        if not inside and (said := plain(x)):
            lines.append(said)
    if len(lines) > MOST:
        lines = [f"    ({len(lines) - MOST} earlier lines: {path})", *lines[-MOST:]]
    return lines, {"run": run, "at": at + len(new)}


def now(project: Path) -> str:
    """The step the run is on, and for how long."""
    run = _run(project)
    path = _log(project, run)
    if not run or not path.exists():
        return ""
    for line in reversed(path.read_text(errors="replace").splitlines()):
        if (m := _STEP.match(line)) and m[3]:
            began = datetime.strptime(m[1], "%H:%M:%S")
            t = datetime.now()
            s = (t.hour * 3600 + t.minute * 60 + t.second
                 - began.hour * 3600 - began.minute * 60 - began.second) % 86400
            return f"NOW: step `{m[3]}`, {s // 60} min {s % 60} s so far"
    return ""


def live(project: Path, alive, every_s: float = 1) -> int:
    """`--watch`: print the run as it happens until it stops. Never starts or answers one."""
    run = _run(project)
    if not run:
        print("graph: no run yet")
        return 0
    place = {"run": run, "at": 0}
    while True:
        working = alive()  # asked first, so the last lines are read after the end
        lines, place = news(project, place)
        if lines:
            print("\n".join(lines), flush=True)
        if not working:
            print("graph: no run is working now")
            return 0
        time.sleep(every_s)
