"""The weekly digest: three lines per app, so the owner never loses track again.

WHY THIS EXISTS (owner rule 2026-12-01)
---------------------------------------
"As an owner I have lost track of it" — one app's core job had been broken for
weeks, and nothing the owner read said so: the reports were long, per-run and
about what shipped, never about whether the app does its job.

One email a week, all apps, the same three lines each:
  1. can a user do the core job today?  ✅/❌ with the walk that says so
  2. how many people use it               weekly users and where the number is from
  3. what shipped                         releases in the last 7 days
plus whatever decision is waiting on the owner. Sent by the nightly at most once
every 7 days (`devteam digest --send`); `devteam digest` prints it any time.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .core import now_iso, state_of

STAMP = Path.home() / ".config" / "devteam" / "digest.json"
EVERY_DAYS = 7


def _shipped_last_week(state: dict, now: datetime) -> list[str]:
    out = []
    since = (now - timedelta(days=7)).date().isoformat()
    seen = set()
    for row in state.get("shipped") or []:
        if str(row.get("date") or "") < since:
            continue
        key = (row.get("version"), row.get("label"))
        if key in seen:
            continue
        seen.add(key)
        out.append(f"v{row.get('version') or '?'} — {str(row.get('label') or '')[:90]}")
    return out


def app_block(project: Path, now: datetime | None = None) -> str:
    from . import core_walk, usage
    now = now or datetime.now(timezone.utc)
    state = state_of(project)
    lines = [f"■ {project.name}"]
    try:
        s = core_walk.status(project)
        if not s["declared"]:
            lines.append("  core job:  ❓ not declared — the team cannot say whether it works")
        elif s["ok"]:
            lines.append(f"  core job:  ✅ works on a phone ({s['declared']} journey(s), "
                         "results checked)")
        else:
            lines.append("  core job:  ❌ " + " | ".join(s["problems"][:2]))
        from . import ux_flow
        for f in core_walk.core_flows(project):
            video = (ux_flow.run_dir(project) / ux_flow._slug(str(f["id"])) / "video.mp4")
            if video.is_file():
                lines.append(f"             walk recording: {video}")
    except Exception as exc:
        lines.append(f"  core job:  could not be read ({exc})")
    try:
        users, source = usage.weekly_users(project)
        c = usage.check(project, now)
        lines.append("  users:     " + (f"{users} a week ({source})" if users is not None
                                         else f"unknown — {source}")
                     + (f" · {c['weeks']} weeks in production" if c.get("weeks") else ""))
        if c["due"]:
            lines.append(f"  ⚠ DECISION: continue, rebuild or drop? {c['why']}")
    except Exception as exc:
        lines.append(f"  users:     could not be read ({exc})")
    shipped = _shipped_last_week(state, now)
    lines.append("  shipped:   " + ("; ".join(shipped[:3]) + (f" (+{len(shipped) - 3} more)"
                                                             if len(shipped) > 3 else "")
                                    if shipped else "nothing this week"))
    asks = [a for a in ((state.get("mail") or {}).get("asks") or [])
            if not a.get("resolved")]
    if asks:
        lines.append(f"  waiting on you: {len(asks)} question(s) — "
                     + "; ".join(str(a.get('title') or '')[:70] for a in asks[:2]))
    return "\n".join(lines)


def build(projects: list[Path], now: datetime | None = None) -> tuple[str, str]:
    now = now or datetime.now(timezone.utc)
    blocks = [app_block(p, now) for p in projects]
    broken = sum(1 for b in blocks if "core job:  ❌" in b or "core job:  ❓" in b)
    subject = (f"dev-team weekly: {len(projects)} apps, "
               + (f"{broken} not proven working" if broken else "all core jobs work"))
    body = (f"Week ending {now.date().isoformat()}. One block per app: does it do its "
            "job on a phone, who uses it, what shipped.\n\n" + "\n\n".join(blocks)
            + "\n\n— dev-team (`devteam digest` prints this any time)\n")
    return subject, body


def due(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(json.loads(STAMP.read_text())["sent_at"])
    except Exception:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now - last >= timedelta(days=EVERY_DAYS)


def send(projects: list[Path], force: bool = False, dry_run: bool = False) -> dict:
    from . import mail
    if not force and not due():
        return {"status": "not-due", "why": f"sent within the last {EVERY_DAYS} days"}
    subject, body = build(projects)
    res = mail.send(mail.load_config(), subject, body, dry_run=dry_run)
    if not dry_run:
        STAMP.parent.mkdir(parents=True, exist_ok=True)
        STAMP.write_text(json.dumps({"sent_at": now_iso(), "subject": subject}) + "\n")
    return {"status": res.get("status", "sent"), "subject": subject}
