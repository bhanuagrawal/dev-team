"""A night has an orchestrator again: an AI session that drives `devteam graph <app> --night`.

A run takes longer than one command of a session may last, so the run is a process of its own.
The command starts or follows it, prints what is new, and comes back within nine minutes. A
session that dies takes nothing with it: `unfinished` tells scripts/nightly.sh what is left."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from .core import load_json, pipeline_dir, save_json

TEAM_ROOT = Path(__file__).resolve().parents[1]
INSIDE = "DEVTEAM_NIGHT_RUN"  # set in the run's own process
BEGAN = "DEVTEAM_NIGHT_BEGAN"  # when this app's night started, for its time limit
STILL = 6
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


def follow(project: Path, answer: str = "", wait_s: float = 540, cmd: list[str] | None = None) -> int:
    """Start tonight's run or follow it. Its own exit code when it stopped, STILL while it works."""
    book, log, rc = _files(project)
    at = load_json(book) or {}
    if _alive(project):
        if answer:
            print("graph: the run is working and waits for no answer; nothing was passed on")
    else:
        rc.unlink(missing_ok=True)
        now = time.time()
        began = at.get("began") or 0
        began = float(os.environ.get(BEGAN) or (began if now - began < ONE_NIGHT_S else now))
        cmd = cmd or [sys.executable, str(TEAM_ROOT / "cli.py"), "graph", str(project), "--night",
                      *(["--answer", answer] if answer else [])]
        with log.open("w") as out:
            # In a session of its own, so closing the orchestrator cannot cut a release in half.
            run = subprocess.Popen(["/bin/sh", "-c", '"$@"; echo $? > "$0.part"; mv "$0.part" "$0"', str(rc), *cmd],
                                   cwd=TEAM_ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                   start_new_session=True, env={**os.environ, INSIDE: "1", BEGAN: str(began)})
        at = {"pid": run.pid, "began": began, "last": now, "read": 0}
        save_json(book, at)
    end = time.time() + wait_s
    while _alive(project) and time.time() < end:
        time.sleep(min(2, wait_s))
    text = log.read_text(errors="replace") if log.exists() else ""
    print(text[int(at.get("read") or 0):][-6000:], end="")
    save_json(book, {**at, "read": len(text)})
    if rc.exists():
        return int(rc.read_text().strip() or 1)
    print(f"STILL RUNNING. Follow it with the same command: devteam graph {project.name} --night")
    return STILL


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
