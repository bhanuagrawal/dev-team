"""Official retirement of an app (owner request 2026-12-07).

An app was dropped by the owner on 2026-12-01, but the decision lived only in
a chat: its nightly was booted out by hand (which a reboot undoes), its plist
stayed installed, and later changes "for all apps" kept counting it. A retired
app is now a RECORD in its own profile, written from the owner's words, and
every place that runs or lists apps reads it:

  * `devteam retire <App>` writes profile.retired, disarms auto-promotion, and
    removes the nightly schedule (plist deleted, not just booted out);
  * the CLI refuses every per-app command on a retired app except the few in
    ALLOWED_WHEN_RETIRED (it can still be looked at and brought back);
  * nightly.sh exits at once (`devteam due` -> exit 4), so neither the
    orchestrator nor the daily steps (incl. the weekly promotion rule) run;
  * `report.projects()` (digest, site, all-app sweeps) and the schedule plan
    leave it out.

`devteam unretire <App>` reverses the record, again only with the owner's words;
the schedule is not reinstalled by itself (`devteam setup --schedule auto`).
"""
from __future__ import annotations

from pathlib import Path

from .core import now_iso, profile_of, profile_root, save_json

# Per-app commands that still work on a retired app.
ALLOWED_WHEN_RETIRED = {"cmd_status", "cmd_graph", "cmd_due", "cmd_retire", "cmd_unretire",
                        "cmd_schedules"}
HISTORY_KEEP = 20


def retired_of(project: Path) -> dict | None:
    """The retirement record, or None when the app is live."""
    try:
        block = profile_of(Path(project)).get("retired") or {}
    except Exception:
        return None
    return block if block.get("at") else None


def is_retired(project: Path) -> bool:
    return retired_of(project) is not None


def line(project: Path) -> str:
    r = retired_of(project) or {}
    return (f"RETIRED on {str(r.get('at', ''))[:10]} — {r.get('why') or 'no reason recorded'} "
            f"(owner: \"{str(r.get('requested_by', ''))[:120]}\")")


def _write(project: Path, block: dict | None, entry: dict) -> None:
    profile = profile_of(Path(project))
    history = [h for h in (profile.get("retired_history") or []) if isinstance(h, dict)]
    history.append(entry)
    profile["retired_history"] = history[-HISTORY_KEEP:]
    if block is None:
        profile.pop("retired", None)
    else:
        profile["retired"] = block
    save_json(profile_root(Path(project)) / ".pipeline/profile.json", profile)


def retire(project: Path, *, requested_by: str, why: str = "") -> dict:
    words = str(requested_by or "").strip()
    if not words:
        raise SystemExit(
            "retire needs --requested-by \"<the owner's words>\" — retiring an app is "
            "the owner's decision, recorded as a sentence they wrote")
    project = Path(project)
    block = {"at": now_iso(), "requested_by": words, "why": str(why or "").strip()}
    _write(project, block, {**block, "action": "retire"})

    from . import autopromote, scheduler
    autopromote.provision(project, on=False, requested_by=words, note="app retired")
    scheduler.uninstall_launchd(project.name)
    scheduler.forget_run(project.name)
    return block


def unretire(project: Path, *, requested_by: str) -> None:
    words = str(requested_by or "").strip()
    if not words:
        raise SystemExit(
            "unretire needs --requested-by \"<the owner's words>\" — bringing an app "
            "back is the owner's decision")
    _write(Path(project), None, {"at": now_iso(), "requested_by": words,
                                 "action": "unretire"})
