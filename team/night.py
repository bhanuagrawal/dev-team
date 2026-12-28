"""A session drives `devteam graph <app>`, by day or (`--night`) by the clock, in any AI tool.

A run takes longer than one command of a session may last, so the run is a process of its own.
The command starts or follows it, prints what is new, and comes back: by day every two minutes
with the run's own details (`team/watch.py`), so the owner sees what is going on, and at night
within nine minutes with one line per step, because nobody is reading. A
session that dies takes nothing with it: `unfinished` tells scripts/nightly.sh what is left."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from . import watch
from .core import load_json, pipeline_dir, save_json

TEAM_ROOT = Path(__file__).resolve().parents[1]
INSIDE = "DEVTEAM_NIGHT_RUN"  # set in the run's own process
BEGAN = "DEVTEAM_NIGHT_BEGAN"  # when this app's night started, for its time limit
STILL = 6
DAY_S, NIGHT_S = 120, 540
ONE_NIGHT_S = 6 * 3600


def _files(project: Path) -> tuple[Path, Path, Path]:
    root = pipeline_dir(project) / "graph"
    root.mkdir(parents=True, exist_ok=True)
    return root / "night.json", root / "night.log", root / "night.rc"


def _alive(project: Path) -> bool:
    book, _, rc = _files(project)
    try:
        os.kill(int((load_json(book) or {})["pid"]), 0)
    except (KeyError, OSError, ValueError):
        return False
    return not rc.exists()


def started(now: float) -> float | None:
    """The start of tonight as the caller handed it down, or None. An older value is a
    leftover of an earlier night, kept alive by a long-lived process that inherited it."""
    began = float(os.environ.get(BEGAN) or 0)
    return began if now - began < ONE_NIGHT_S else None


def follow(project: Path, ask: list[str] | tuple = (), by_night: bool = True, wait_s: float | None = None,
           cmd: list[str] | None = None) -> int:
    """Start a run or follow it. Its own exit code when it stopped, STILL while it works.
    `ask`: what this call adds, such as --answer or --request with its words."""
    wait_s = (NIGHT_S if by_night else DAY_S) if wait_s is None else wait_s
    same = f"devteam graph {project.name}{' --night' if by_night else ''}"
    book, log, rc = _files(project)
    at = load_json(book) or {}
    if _alive(project):
        if ask:
            print(f"graph: a run is working and waits for nothing; {ask[0]} was NOT passed on")
    elif ask or at.get("told", True) or not rc.exists():  # else it ended unseen: say how, start nothing
        rc.unlink(missing_ok=True)
        now = time.time()
        began = at.get("began") or 0
        began = float(started(now) or (began if now - began < ONE_NIGHT_S else now))
        if not cmd:  # what earlier runs changed in the team goes live here, between two runs
            from . import learn, report
            print(learn.refresh(report.projects()) or "team: up to date")
        cmd = cmd or [sys.executable, str(TEAM_ROOT / "cli.py"), "graph", str(project),
                      *(["--night"] if by_night else []), *ask]
        seen = watch.here(project)
        with log.open("w") as out:
            # In a session of its own, so closing the orchestrator cannot cut a release in half.
            run = subprocess.Popen(["/bin/sh", "-c", '"$@"; echo $? > "$0.part"; mv "$0.part" "$0"', str(rc), *cmd],
                                   cwd=TEAM_ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                   start_new_session=True, env={**os.environ, INSIDE: "1", **({BEGAN: str(began)} if by_night else {})})
        at = {"pid": run.pid, "began": began, "last": now, "read": 0, "told": False, "seen": seen}
        save_json(book, at)
    end = time.time() + wait_s
    if by_night:
        while _alive(project) and time.time() < end:
            time.sleep(min(2, wait_s))
        text = log.read_text(errors="replace") if log.exists() else ""
        print(text[int(at.get("read") or 0):][-6000:], end="")
        at["read"] = len(text)
    else:
        while True:
            working = _alive(project)  # asked first, so the last lines are read after the end
            at = _show(project, log, at, working)
            if not working or time.time() >= end:
                break
            time.sleep(min(2, wait_s))
    save_json(book, {**at, "told": rc.exists()})
    if rc.exists():
        return int(rc.read_text().strip() or 1)
    if not by_night and (where := watch.now(project)):
        print(where)
    print(f"STILL RUNNING. Follow it with the same command: {same}")
    if not by_night:
        print("Before you do, tell the owner in one or two plain sentences what happened just now.")
    return STILL


def _show(project: Path, log: Path, at: dict, working: bool) -> dict:
    """Print what is new: the run's own log, then what only the command said (a question, an error)."""
    lines, seen = watch.news(project, at.get("seen") or {})
    text = log.read_text(errors="replace") if log.exists() else ""
    start = int(at.get("read") or 0)
    stop = text.rfind("\n") + 1 if working else len(text)
    # The steps are in both logs, and are shown from the run's own, between its details.
    only = [x for x in text[start:stop].splitlines() if x.strip() and not (seen.get("run") and x.startswith("["))]
    if lines or only:
        print("\n".join(lines + only), flush=True)
    return {**at, "seen": seen, "read": max(start, stop)}


def opened(project: Path) -> bool:
    """A run of this app is half way, so tonight needs an orchestrator whatever the day."""
    from .graph import is_open
    return is_open(project)


def unfinished(project: Path, since: float, wait_s: float = 2 * 3600) -> bool:
    """After the session: is the night still to do? Yes when the session never started it, or
    left a question open. A run that is still working is waited for."""
    end = time.time() + wait_s
    while _alive(project) and time.time() < end:
        time.sleep(15)
    at = load_json(_files(project)[0]) or {}
    if _alive(project):
        return False
    current = load_json(pipeline_dir(project) / "graph" / "current.json") or {}
    return float(at.get("last") or 0) < since or current.get("status") == "waiting"
