"""What this run builds: the first task the plan allows, with everything a coder needs on it.

The planner decides the order and which small tasks ship together (`clubs`). This only
executes that: it checks a run may start at all, takes the first entry that can be built,
joins the ones it names, and writes the brief every later step reads.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import goals, law, scan
from .core import pipeline_dir, profile_of, save_json, save_state, state_of

CODE = ("bugfix", "feature", "motion", "visual")


def _tidy(project: Path) -> list[str]:
    """Drop what is already delivered, reclaim dead work folders. Never stops a pick."""
    from . import queue, worktrees
    said = []
    try:
        state = state_of(project)
        healed = queue.reconcile(state)
        if healed["changed"]:
            save_state(project, state)
            said.append(f"{len(healed['dropped'])} delivered task(s) dropped from the queue")
    except Exception as exc:
        said.append(f"the queue could not be tidied: {exc}")
    try:  # a folder goes only once its branch is at origin or its work landed
        swept = worktrees.prune(project, apply=True)
        if swept["removed"]:
            said.append(f"{len(swept['removed'])} old work folder(s) removed")
        if swept["parked"]:
            said.append("saved on their branch: " + ", ".join(swept["parked"]))
    except Exception as exc:
        said.append(f"old work folders were not cleaned: {exc}")
    return said


def _held(project: Path, profile: dict) -> tuple[str, str]:
    """(why no work may start, in words), or ("", "")."""
    from . import core_walk, strategy
    if goals.vision_required(profile):
        return "goal", "no long-term goal is set, so nothing is picked or built"
    status, note = law.readiness(project, profile)
    if status == "blocked":
        return "law", note
    # While a parity plan is owed, fixes keep shipping (they move to the front) and new
    # features wait for the plan.
    if not strategy.rebuild_pick(project)["ok"]:
        return "rebuild", "only new features are queued and the parity plan is still owed"
    # Until the core journeys passed once on a phone, only the check-up's own fixes are built.
    refusal = core_walk.pick_refusal(project, (state_of(project).get("queue") or [None])[0])
    return ("checkup", refusal["why"]) if refusal else ("", "")


def _clients(entry: dict) -> set[str]:
    return set(entry.get("platforms") or ["android"])


def choose(project: Path, supervised: bool = False) -> tuple[list[dict], list[str]]:
    """(the queue entries this run builds, why a named one was left behind)."""
    state, profile = state_of(project), profile_of(project)
    queue, surfaces, left = state.get("queue") or [], scan.scan_surfaces(project), []
    still = {scan._norm_label(s.get("label")): s for s in surfaces}

    def can_build(q: dict) -> bool:
        if q.get("type") not in CODE or not q.get("target") or scan.already_delivered(q, state):
            return False
        if q.get("risk") == "supervised" and not supervised:
            return False
        if q.get("type") != "motion":
            return True
        s = still.get(scan._norm_label(q.get("label"))) or {}  # animated since: nothing left to do
        return s.get("status") == "unanimated" and (supervised or s.get("risk") != "supervised")

    def can_join(head: dict, q: dict) -> bool:
        why = "it cannot be built now" if not can_build(q) else \
            "it names no product rule" if law.entry_block(project, q, profile) else \
            "it is for other clients" if _clients(q) != _clients(head) else ""
        if why:
            left.append(f"{q.get('label')}: not joined, {why}")
        return not why

    # After a failed run, code that restores delivery goes before everything else.
    if (state.get("last_run") or {}).get("result") == "failed":
        if chain := scan.declared_chain(
                queue, lambda q: q.get("type") in ("bugfix", "feature") and can_build(q), can_join):
            return chain, left
    if chain := scan.declared_chain(queue, can_build, can_join):
        return chain, left
    for s in surfaces:  # nothing queued: the next screen that still has no motion
        if s.get("status") == "unanimated" and (supervised or s.get("risk") != "supervised"):
            return [{"surface": s}], left
    return [], left


def brief(project: Path, chain: list[dict]) -> dict:
    """The task as every later step reads it. `closes` holds each joined task whole."""
    from . import spec
    seq = len(state_of(project).get("runs") or []) + 1
    if "surface" in chain[0]:
        task = scan.task_for(profile_of(project), chain[0]["surface"], seq)
    else:
        task = scan.chain_task(chain, seq)
    task = spec.attach(project, task)
    # Filled in by whoever writes the acceptance test: what the walk has to show.
    task.setdefault("walk", {"flows": [], "observables": []})
    if any(p != "android" for p in task.get("platforms") or []):
        task["walk"].setdefault("web_observables", [])
    return task


def pick(project: Path, supervised: bool = False) -> dict:
    """{go, why, notes}, and with go "ok" also {task, spec}.

    go: ok · goal, law (somebody must say what the app is) · rebuild · checkup ·
    supervised (only work a person must watch) · none."""
    notes, profile = _tidy(project), profile_of(project)
    held, why = _held(project, profile)
    if held:
        return {"go": held, "why": why, "notes": notes}
    chain, left = choose(project, supervised)
    notes += left
    if not chain:
        if not supervised and (alone := choose(project, True)[0]):
            name = alone[0].get("label") or alone[0]["surface"].get("label")
            return {"go": "supervised", "notes": notes, "why": f"a person must be present for: {name}"}
        return {"go": "none", "why": "nothing in the queue can be built", "notes": notes}
    if "surface" not in chain[0] and (gap := law.entry_block(project, chain[0], profile)):
        return {"go": "law", "why": gap, "notes": notes, "label": chain[0].get("label")}
    task = brief(project, chain)
    path = pipeline_dir(project) / "tasks" / f"{task['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, task)
    run = task.get("run") or {}
    if run.get("entries") == 1 and run["effort_min"] < scan.RUN_TARGET_MIN:
        notes.append(f"a small run: {run['effort_min']} min of work for a whole release, and the "
                     "plan joined nothing to it")
    return {"go": "ok", "why": "", "notes": notes, "task": task, "spec": str(path)}


def parts(task: dict) -> list[dict]:
    """The task and each one joined to it, as separate tasks."""
    return [task, *(c for c in task.get("closes") or [] if isinstance(c, dict))]


def title(task: dict) -> str:
    return " + ".join(str(t.get("label") or (t.get("surface") or {}).get("label") or t.get("id"))
                      for t in parts(task))


if __name__ == "__main__":  # look without writing a brief: python -m team.picker <project folder>
    import sys
    chosen, behind = choose(Path(sys.argv[1]))
    print(json.dumps({"chosen": [c.get("label") for c in chosen], "left": behind}, indent=1))
