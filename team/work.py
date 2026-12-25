"""The work inside the graph's steps, one plain function per job (`Ops.do(name, ...)`).

These were `devteam` commands. A step calls one and gets facts back, never printed text to
search through; whatever it prints lands in the run's log. Each takes the project first and
returns something JSON can hold, because slow ones run in a process of their own.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .core import RunLog, load_json, pipeline_dir, profile_of, save_json, state_of


def _log(project: Path, name: str) -> RunLog:
    return RunLog(project, f"{name}-{datetime.now():%Y-%m-%d}")


# -- begin

def adapt(project: Path) -> None:
    """The project's files match the team that is about to work on them."""
    from . import adapt as mod, publish
    mod.run(project, apply=True)
    publish.publish(project)


def phones_before(project: Path) -> None:
    from . import emulator
    emulator.record_baseline(project, _log(project, "emulators"), reset=True)


def phones_after(project: Path) -> str:
    """Stop only the emulators this run started."""
    from . import emulator
    return emulator.leak_check(project)[1]


def admit(project: Path, words: str, a: dict) -> dict:
    """Judge the owner's request against the plan; queue it first, or say who must answer."""
    from . import admit as mod
    res = mod.admit(project, words, a["kind"], a["advances"], a["why"], a["verdict"],
                    law=",".join(a["law"]), effect=a["effect"])
    if res.get("verdict") == "flag":
        mail_waiting(project)
    return {k: res.get(k) for k in ("ok", "who", "question", "verdict")}


def pick(project: Path, supervised: bool = False) -> dict:
    """What this run builds (`picker.pick`). Work that waits for the owner's word is mailed."""
    from . import picker
    got = picker.pick(project, supervised)
    for note in got["notes"]:
        print(note)
    if got["go"] in ("goal", "law"):
        mail_waiting(project)
    task = got.pop("task", None)
    return {**got, **({"id": task["id"], "title": picker.title(task)} if task else {})}


def checkup(project: Path) -> dict:
    """Walk the core journeys on the released app; each that fails becomes the next task."""
    from . import core_walk
    got = core_walk.checkup(project, log=_log(project, "checkup"))
    return {"passed": got["status"] == "passed", "why": str(got.get("why") or ""),
            "queued": got.get("queued") or [],
            "failed": [f"{i}: {why}" for i, why in ((got.get("core") or {}).get("flows") or {}).items()
                       if why != "ok"]}


def order(project: Path, words: str, wanted: dict) -> str:
    from . import orders
    return orders.apply(project, words, wanted)


def mail_waiting(project: Path) -> dict:
    """Mail the owner every decision not mailed yet. Never fails the work around it."""
    from . import mail
    try:
        return mail.send_pending(project, quiet=True)
    except Exception as exc:
        return {"status": "error", "why": str(exc)}


# -- health

def health(project: Path) -> dict:
    """{ill, text, shell: [...], browser: [...]}: what is broken, and who can fix it."""
    from . import asks, doctor
    report = doctor.run_doctor(project, _log(project, "doctor"))
    flags = state_of(project).get("upgrades") or (
        load_json(pipeline_dir(project) / "research.json", {}) or {}).get("upgrades") or []
    rows = asks.review_project(project, flags=asks.resolve_collector_flags(project, flags))
    can = [r for r in rows if r["verdict"] in ("agent", "mixed")]
    hands = ("browser", "desktop-use")
    return {"ill": [f"{b['requirement']}"[:160] for r in report.values()
                    if r["status"] == "blocked" for b in r["blocked"]],
            "text": asks.render(rows),
            "shell": [r["title"] for r in can if r.get("tool") not in hands],
            "browser": [{"title": r["title"], "steps": list(r.get("steps") or []),
                         "owner": list(r.get("owner_input") or [])}
                        for r in can if r.get("tool") in hands]}


def not_asked_lately(project: Path, titles: list[str], days: int = 7) -> list[str]:
    """Browser work is put to the orchestrator once a week per item, not on every run."""
    path = pipeline_dir(project) / "graph" / "browser-asked.json"
    asked, now = load_json(path, {}) or {}, datetime.now()
    due = [t for t in titles if t not in asked
           or now - datetime.fromisoformat(asked[t]) > timedelta(days=days)]
    save_json(path, {**{t: asked[t] for t in titles if t in asked},
                     **{t: now.isoformat(timespec="seconds") for t in due}})
    return due


def main() -> None:
    """`python -m team.work <job> <answer file>`, arguments as JSON on stdin (`Ops.do`)."""
    import sys
    name, out = sys.argv[1:3]
    try:
        args = json.load(sys.stdin)
        answer = {"ok": globals()[name](Path(args[0]), *args[1:])}
    except (Exception, SystemExit) as exc:
        import traceback
        traceback.print_exc()
        answer = {"error": str(exc) or type(exc).__name__}
    Path(out).write_text(json.dumps(answer))


if __name__ == "__main__":
    main()
