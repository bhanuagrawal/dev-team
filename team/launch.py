"""After a build was sent to users: did Google put it live, and does it crash?

The public store page says which version is live. A build that is not there after a few days
needs a person's eyes in Play Console; a live one is watched for its first days. Every answer
ends once: what is settled is written on the promotion and never asked again.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path

from . import planner, research, store_status
from .core import load_json, now_iso, pipeline_dir, profile_of, save_state, state_of
from .promote import store_page

WAIT_DAYS = 3   # Google's review is usually hours; after this somebody looks
WATCH_DAYS = 3  # crash data arrives a day late, so two days would see one


def public_version(project: Path, package: str) -> str:
    """The version Google Play shows to everybody, or "" when the page does not say."""
    m = re.search(r'\[\[\["(\d[0-9A-Za-z.\-]*)"\]\]', store_page(package, project)[0])
    return m[1] if m else ""


def _days(since: str) -> float:
    at = datetime.fromisoformat(since)
    return (datetime.now(timezone.utc) - (at if at.tzinfo else at.replace(tzinfo=timezone.utc))).total_seconds() / 86400


def check(project: Path) -> dict:
    """{state, version, note}. States: nothing, waiting, late, rejected, watching, crash, well."""
    state, profile = state_of(project), profile_of(project)
    last = (state.get("promotions") or [{}])[-1]
    version = str(last.get("version") or "")
    if not version or last.get("settled"):
        return {"state": "nothing", "version": version,
                "note": f"v{version}: {last['settled']}" if version else "nothing was sent to users"}

    def say(kind: str, note: str, settled: bool = False) -> dict:
        if settled:
            last["settled"] = f"{note} ({date.today()})"
        save_state(project, state)
        return {"state": kind, "version": version, "note": note}

    package = str(last.get("package") or ((profile.get("connections") or {}).get("play_vitals") or {}).get("package")
                  or profile.get("package") or "")
    if not last.get("live_at"):
        shown = public_version(project, package)
        if shown.lstrip("v") != version.lstrip("v"):
            told = store_status.read(project)
            if told.get("state") in ("rejected", "suspended") and str(told.get("observed_at")) > str(last["at"]):
                return say("rejected", f"Google {told['state']} v{version}: {told.get('note')}"[:300], True)
            days = _days(last.get("asked_at") or last["at"])
            where = f"Play shows v{shown}" if shown else "the store page names no version"
            return say("late" if days >= WAIT_DAYS else "waiting",
                       f"v{version} was sent {_days(last['at']):.0f} day(s) ago; {where}")
        # Seen live for the first time. Sent long ago: its first days are over already.
        last["live_at"] = now_iso() if _days(last["at"]) < WAIT_DAYS + WATCH_DAYS else last["at"]
    vitals = research._play_vitals_pull(project, profile)
    bad = sorted({str(c) for c in vitals.get("flagged") or []} & {str(c) for c in last.get("versionCodes") or []})
    if bad:
        known = set((load_json(pipeline_dir(project) / planner.SEEN, {}) or {}).get("ids") or [])
        new = [c for c in bad if f"crash:{c}" not in known]
        return say("crash" if new else "well", f"v{version} crashes or freezes for 1 in 100 sessions or more"
                   + ("" if new else "; the plan already has it"), True)
    if _days(last["live_at"]) < WATCH_DAYS:
        return say("watching", f"v{version} is live, no crash alarm so far")
    seen = "no crash alarm" if vitals.get("status") == "ok" else f"crash data was not readable: {vitals.get('reason')}"
    return say("well", f"v{version} is live; {seen} in its first {WATCH_DAYS} days", True)


def told(project: Path, words: str) -> dict:
    """What the orchestrator read in Play Console, kept where the planner looks for it."""
    state = state_of(project)
    last = (state.get("promotions") or [{}])[-1]
    last["asked_at"] = now_iso()
    save_state(project, state)
    kind = next((k for k in ("rejected", "suspended") if k in words.lower()), "") or store_status.classify(words)[0]
    store_status.write(project, kind, note=words[:600], source="orchestrator", version=str(last.get("version") or ""))
    return check(project)
