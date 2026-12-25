"""The work behind the planner graph's nodes (`team/graph.py`, group "planner").

These are the old `devteam competition`, `ux-audit` and `plan` commands as plain
functions: a node calls one, gets an answer back and decides. Nothing here prints for a
reader or parses what another command printed.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .core import RunLog, load_json, now_iso, pipeline_dir, profile_of, save_json

SEEN = "graph/troubles.json"


def _log(project: Path, name: str) -> RunLog:
    return RunLog(project, f"{name}-{datetime.now():%Y-%m-%d}")


def troubles_in(signals: dict, unproven: list[str]) -> dict[str, str]:
    """{id: what is wrong}: the facts no plan may sleep through."""
    out = {}
    for code in (signals.get("vitals") or {}).get("flagged") or []:
        out[f"crash:{code}"] = f"build {code} crashes or freezes for 1 in 100 sessions or more"
    ci = signals.get("ci") or {}
    if ci.get("last_conclusion") == "failure":
        run = (ci.get("runs") or [{}])[0]
        out[f"ci:{run.get('databaseId')}"] = f"the release build {run.get('headBranch')} is red"
    for g in (signals.get("ux") or {}).get("p0_blunders") or []:
        out[f"screen:{g.get('id')}"] = f"broken screen '{g.get('screen')}': {g.get('line')}"[:200]
    store = signals.get("store_status") or {}
    if store.get("state") in ("rejected", "suspended"):
        out[f"store:{store['state']}:{store.get('observed_at')}"] = \
            f"Google Play {store['state']} the app: {store.get('note')}"[:200]
    out.update({f"unproven:{i}": f"'{i}' is built, but nothing proves it works" for i in unproven})
    return out


def _unproven(project: Path) -> list[str]:
    from . import closure
    return [str(r["id"]) for r in closure.gaps(project)]


def new_troubles(project: Path) -> tuple[dict[str, str], list[str]]:
    """(trouble the standing plan was not made with, sources that gave no answer)."""
    from . import research
    profile = profile_of(project)
    live = {"vitals": research._play_vitals_pull(project, profile),
            "ci": research._ci_pull(project, profile),
            "ux": research._ux_pull(project, profile),
            "store_status": research._store_status_pull(project)}
    known = set((load_json(pipeline_dir(project) / SEEN, {}) or {}).get("ids") or [])
    now = troubles_in(live, _unproven(project))
    names = {"vitals": "crashes", "ci": "the release build"}
    silent = [n for k, n in names.items() if live[k].get("status") in ("unavailable", "unconfigured")]
    return {k: v for k, v in now.items() if k not in known}, silent


def rivals(project: Path) -> None:
    from . import competition
    res = competition.research_competitors(project, log=_log(project, "competition"))
    if res.get("status") != "ok":
        raise SystemExit(f"competitor research: {res.get('next') or res.get('status')}")


def audit(project: Path) -> None:
    from . import ux_audit
    res = ux_audit.run_audit(project, log=_log(project, "ux-audit"))
    if res["targets"] and not res["audited"]:
        raise SystemExit("no screen could be judged: " + "; ".join(
            f"{s['label']}: {s['reason']}" for s in res["skipped"][:3]))


def collect(project: Path) -> None:
    """Every signal into research.json, and the planner's question beside it."""
    from . import doctor, goals, research
    log = _log(project, "plan")
    goals.ensure_shape(project, log)
    doctor.run_doctor(project, log)
    research.research_run(project, log, use_llm=False)


def judge(project: Path, answer: Path) -> str:
    """Why this plan may not stand, or ""."""
    from . import research
    try:
        result = research._extract_json(answer.read_text())
    except (OSError, ValueError) as exc:
        return f"not valid JSON: {exc}"
    return research.validate_plan(
        project, result, load_json(pipeline_dir(project) / "research.json")) or ""


def save(project: Path, answer: Path) -> str:
    """Make the judged plan the plan, publish its page, and return the report."""
    from . import publish, research, tree
    research.research_apply_file(project, answer, _log(project, "plan"))
    signals = (load_json(pipeline_dir(project) / "research.json", {}) or {}).get("signals") or {}
    save_json(pipeline_dir(project) / SEEN,
              {"at": now_iso(), "ids": sorted(troubles_in(signals, _unproven(project)))})
    tree.write(project)
    publish.publish(project)
    return research.plan_report(project, applied=True)
