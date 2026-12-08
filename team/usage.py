"""The usage check: is anyone using this app, enough to keep building it?

WHY THIS EXISTS (owner rule 2026-12-01)
---------------------------------------
One app was in production for weeks while the planner opened milestone after
milestone under "never run out of work" — for an app with no measurable user,
no analytics by law and no reviews connected. Building more was the only move
the team had, so it kept making it.

The rule (config/usage.json): once an app has been in production for
`min_weeks`, and its weekly active users are below `min_weekly_users` (or
cannot be read at all), the planner may not open a new feature milestone. The
owner is asked continue / rebuild / drop, once, by mail. Fixes and the core
check-up still run — a broken app is fixed whatever its size. Nothing is
dropped automatically, and the owner's answer is recorded with
`devteam usage <project> --continue-until <date> --requested-by "<words>"`.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .core import TEAM_ROOT, now_iso, pipeline_dir, save_state, state_of

RULE_PATH = TEAM_ROOT / "config" / "usage.json"


def rule() -> dict:
    try:
        data = json.loads(RULE_PATH.read_text())
    except Exception:
        data = {}
    return {"min_weeks": int(data.get("min_weeks") or 8),
            "min_weekly_users": int(data.get("min_weekly_users") or 20),
            "requested_by": str(data.get("requested_by") or "")}


def _parse(at: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def production_since(state: dict) -> datetime | None:
    """The first production promotion the ledger recorded."""
    dates = [d for d in (_parse(p.get("at")) for p in state.get("promotions") or []) if d]
    return min(dates) if dates else None


def weekly_users(project: Path) -> tuple[int | None, str]:
    """Weekly active users and where the number came from; None when unknown."""
    try:
        sig = json.loads((pipeline_dir(project) / "research.json").read_text()).get("signals") or {}
    except Exception:
        sig = {}
    ga4 = sig.get("ga4") or {}
    if ga4.get("status") == "ok" and ga4.get("active_users_7d") is not None:
        return int(ga4["active_users_7d"]), "GA4 active users, last 7 days"
    play = sig.get("play_usage") or {}
    if play.get("status") == "ok" and play.get("active_devices_7d") is not None:
        return int(play["active_devices_7d"]), "Play active devices, last 7 days"
    return None, "no usage source readable (GA4 not connected, Play reports not granted)"


def check(project: Path, now: datetime | None = None) -> dict:
    """{due, weeks, users, source, why} — due means: ask, do not open features."""
    r = rule()
    state = state_of(project)
    now = now or datetime.now(timezone.utc)
    since = production_since(state)
    out = {"due": False, "weeks": None, "users": None, "source": "", "why": "",
           "rule": r}
    answer = (state.get("usage") or {}).get("continue_until")
    if answer and (_parse(answer) or now) > now:
        out["why"] = (f"the owner said continue until {answer[:10]} "
                      f"({(state.get('usage') or {}).get('requested_by', '')[:80]})")
        return out
    if since is None:
        out["why"] = "not in production yet — the usage check starts at the first promotion"
        return out
    weeks = (now - since).days / 7
    users, source = weekly_users(project)
    out.update({"weeks": round(weeks, 1), "users": users, "source": source})
    if weeks < r["min_weeks"]:
        out["why"] = (f"{weeks:.1f} of {r['min_weeks']} weeks in production — checked "
                      f"from week {r['min_weeks']}")
        return out
    if users is not None and users >= r["min_weekly_users"]:
        out["why"] = f"{users} weekly users ({source}) — at or above {r['min_weekly_users']}"
        return out
    out["due"] = True
    out["why"] = (f"{weeks:.0f} weeks in production with "
                  + (f"{users} weekly users ({source})" if users is not None else
                     f"an unknown number of users ({source})")
                  + f" — below the line of {r['min_weekly_users']}")
    return out


def plan_refusal(project: Path, result: dict) -> str | None:
    """A plan may not open a new feature milestone while the check is due."""
    adds = [c for c in (result.get("goal_changes") or [])
            if isinstance(c, dict) and str(c.get("action") or "") == "add"]
    if not adds:
        return None
    # Owner rule 2026-12-08: a competitor-parity rebuild IS the owner's answer
    # "rebuild" — it opens the milestones the market says the app is missing.
    from . import strategy as strategy_mod
    if strategy_mod.rebuild_open(project):
        return None
    c = check(project)
    if not c["due"]:
        return None
    ask_owner(project, c)
    return (f"usage check: {c['why']}. No new milestone is opened until the owner "
            "answers continue / rebuild / drop (mailed). Queue fixes and the core "
            "check-up instead; leave goal_changes without an add")


def ask_owner(project: Path, c: dict | None = None) -> dict:
    """Mail the continue / rebuild / drop question once."""
    from . import mail
    c = c or check(project)
    return mail.add_proposal(
        project,
        title=f"{project.name}: continue, rebuild or drop?",
        question=("Continue, rebuild or drop? The team will not open new features "
                  "until you answer; fixes and the core check-up continue."),
        why=c["why"],
        command=(f"devteam usage {project.name} --continue-until <YYYY-MM-DD> "
                 "--requested-by \"<your words>\"   (or tell the agent: rebuild / drop)"))


def record_continue(project: Path, until: str, requested_by: str) -> dict:
    if not requested_by.strip():
        raise SystemExit("--requested-by needs the owner's own words")
    if _parse(until) is None:
        raise SystemExit("--continue-until needs a date (YYYY-MM-DD)")
    state = state_of(project)
    state["usage"] = {"continue_until": until, "requested_by": requested_by,
                      "at": now_iso()}
    save_state(project, state)
    return state["usage"]


def line(project: Path) -> str:
    c = check(project)
    head = "⚠ DECISION NEEDED — " if c["due"] else ""
    return head + c["why"]
