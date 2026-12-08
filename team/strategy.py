"""THE STRATEGY — what an app is FOR, as a recorded stance (owner rule 2026-12-08).

Owner, 2026-12-08: *"any new app until it is marked as a passion project is to
align or to be what the competitors are doing and getting revenue … provide
everything that these top apps similar to that are giving … initially for free …
a different user experience, but … we won't even deviate much from the user
experience. We will copy everything in the allowed limit … all the apps except
the [passion app] … all the planning has to be redone … if the competitors have
some backend … create the backend also."*

So every app carries ONE stance, read by the planner, `pick`, `doctor` and
`status`:

  * ``parity`` (the default — nothing to record): the app is a competitor. Its
    plan is a parity plan: every feature the top revenue-earning apps in its
    category give, given here too, FREE at first; the experience is ours but
    stays close to what users already know. "Allowed limit" means features,
    flows and conventions are copied; another app's name, logo, artwork,
    screenshots, listing text, content and code are never copied, and nothing
    is copied that a patent or licence protects.
  * ``passion``: the owner's own product. The vision and PRODUCT.md lead;
    competitors are information, not a target. Only the owner's words mark it.

Switching an app to parity (or the rule landing on an app that was never
re-planned under it) opens a REBUILD: the next plan must carry a ``parity``
matrix (competitor feature → ours), and until one is applied `pick` builds only
pinned priority work (owner asks, crashes). The rebuild is the owner's answer
"rebuild" to the usage check, so it may open feature milestones.

A backend is planned when the competitors' features need one (accounts, sync,
sharing, feeds, search across users). Its shape is the team's reference
backend: the one a project declares with ``profile.backend.reference: true``
(read from profiles, never named in team code — see ``reference_backend``).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .core import (TEAM_ROOT, now_iso, pipeline_dir, profile_of, profile_root,
                   save_json, save_state, state_of)

CONFIG = TEAM_ROOT / "config" / "strategy.json"
STANCES = ("parity", "passion")
PARITY_FILE = "parity.json"
MIN_PARITY_ROWS = 8
OURS = ("have", "queued", "planned", "refused")
HISTORY_KEEP = 20


def rule() -> dict:
    try:
        return json.loads(CONFIG.read_text())
    except Exception:
        return {"default_stance": "parity"}


# --------------------------------------------------------------------------- #
# the stance
# --------------------------------------------------------------------------- #
def record_of(project: Path) -> dict:
    try:
        block = profile_of(Path(project)).get("strategy") or {}
    except Exception:
        block = {}
    return block if isinstance(block, dict) else {}


def stance_of(project: Path) -> str:
    s = str(record_of(project).get("stance") or "").strip().lower()
    if s in STANCES:
        return s
    d = str(rule().get("default_stance") or "parity").strip().lower()
    return d if d in STANCES else "parity"


def is_passion(project: Path) -> bool:
    return stance_of(project) == "passion"


def set_stance(project: Path, stance: str, *, requested_by: str, why: str = "") -> dict:
    stance = str(stance or "").strip().lower()
    if stance not in STANCES:
        raise SystemExit(f"strategy: stance must be one of {', '.join(STANCES)}")
    words = " ".join(str(requested_by or "").split())
    if not words:
        raise SystemExit('strategy: --requested-by "<the owner\'s words>" is required — '
                         "what an app is for is the owner's decision")
    project = Path(project)
    profile = profile_of(project)
    prev = profile.get("strategy") if isinstance(profile.get("strategy"), dict) else {}
    history = [h for h in (profile.get("strategy_history") or []) if isinstance(h, dict)]
    block = {"stance": stance, "at": now_iso(), "requested_by": words,
             "why": str(why or "").strip()}
    history.append({**block, "from": (prev or {}).get("stance") or "default"})
    profile["strategy"] = block
    profile["strategy_history"] = history[-HISTORY_KEEP:]
    save_json(profile_root(project) / ".pipeline/profile.json", profile)
    if stance == "parity" and (prev or {}).get("stance") != "parity":
        open_rebuild(project, requested_by=words)
    if stance == "passion":
        state = state_of(project)
        if (state.get("strategy_rebuild") or {}).get("status") == "open":
            state["strategy_rebuild"]["status"] = "withdrawn"
            state["strategy_rebuild"]["closed_at"] = now_iso()
            save_state(project, state)
    return block


# --------------------------------------------------------------------------- #
# the rebuild — the one re-plan the rule owes every parity app
# --------------------------------------------------------------------------- #
def rebuild_of(project: Path) -> dict:
    try:
        r = state_of(Path(project)).get("strategy_rebuild") or {}
    except Exception:
        r = {}
    return r if isinstance(r, dict) else {}


def open_rebuild(project: Path, *, requested_by: str = "") -> dict:
    state = state_of(Path(project))
    cur = state.get("strategy_rebuild") or {}
    if isinstance(cur, dict) and cur.get("status") == "open":
        return cur
    block = {"status": "open", "opened_at": now_iso(),
             "rule_recorded_at": rule().get("recorded_at", ""),
             "requested_by": requested_by or rule().get("requested_by", "")}
    state["strategy_rebuild"] = block
    save_state(Path(project), state)
    return block


def rebuild_due(project: Path) -> bool:
    """A parity app owes a parity re-plan until one has been applied under the
    CURRENT rule. An app never re-planned since the rule landed owes one too."""
    if stance_of(project) != "parity":
        return False
    r = rebuild_of(project)
    if r.get("status") == "open":
        return True
    done_for = str(r.get("rule_recorded_at") or "")
    return r.get("status") != "done" or done_for < str(rule().get("recorded_at") or "")


# What a run may build while the rebuild is owed (owner 2026-12-08: "Yes" to
# "never idle during a rebuild"): fixes keep shipping, only new features wait
# for the rebuilt plan. A pinned entry (owner ask, crash, core-journey fix) is
# always allowed.
BUILD_DURING_REBUILD = ("bugfix",)


def allowed_during_rebuild(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("pinned")) or str(entry.get("type") or "").strip().lower() \
        in BUILD_DURING_REBUILD


def rebuild_pick(project: Path) -> dict:
    """While a rebuild is owed: which queue entry a run may build.

    Returns {"ok": True} when nothing is owed or the head is allowed;
    {"ok": True, "moved": label} after moving the first allowed entry to the
    head (recorded in queue_events); {"ok": False} when the queue holds only
    feature work — then the run re-plans and builds nothing new.
    """
    if not rebuild_due(project):
        return {"ok": True}
    state = state_of(Path(project))
    queue = state.get("queue") or []
    if queue and allowed_during_rebuild(queue[0]):
        return {"ok": True}
    from . import queue as queue_mod
    for entry in queue:
        if allowed_during_rebuild(entry):
            label = queue_mod.label_of(entry)
            queue_mod.move_to_head(
                state, label, source="strategy",
                reason="parity rebuild owed: fixes keep shipping, new features "
                       "wait for the rebuilt plan")
            save_state(Path(project), state)
            return {"ok": True, "moved": label}
    return {"ok": False}


def rebuild_open(project: Path) -> bool:
    """The usage check reads this: a parity rebuild is the owner's 'rebuild'."""
    return rebuild_due(project)


# --------------------------------------------------------------------------- #
# the parity matrix — the planner's evidence that it planned against the market
# --------------------------------------------------------------------------- #
def validate_parity(project: Path, result: dict) -> str | None:
    """A planner result for a parity app that owes a rebuild MUST carry the
    matrix; one that carries a matrix must carry a valid one."""
    rows = result.get("parity")
    due = rebuild_due(project)
    if rows in (None, []) and not due:
        return None
    from . import rivals
    inv = rivals.inventory_of(project)
    known = {str(f.get("id")): f for f in inv.get("features") or []}
    if due and not known:
        return ("strategy: the rebuild needs the rivals' feature inventory first — "
                f"devteam competition {Path(project).name} (then plan again)")
    if due and rivals.due(project):
        return (f"strategy: the rivals' feature inventory is older than "
                f"{rivals.max_age_days()} days — devteam competition "
                f"{Path(project).name} --force, then plan again")
    need = min(MIN_PARITY_ROWS, len(known)) if known else MIN_PARITY_ROWS
    if not isinstance(rows, list) or len(rows) < need:
        return (f"strategy: this is a PARITY app that owes its rebuild — the result "
                f"must carry \"parity\": ≥{need} rows, one per feature of "
                "signals.rivals.features (feature_id, feature, competitors, ours, "
                "ref, why)")
    queued = set()
    for q in result.get("queue") or []:
        if isinstance(q, dict) and q.get("label"):
            queued.add(str(q["label"]))
    for q in state_of(Path(project)).get("queue") or []:
        if isinstance(q, dict) and q.get("label"):
            queued.add(str(q["label"]))
    branches = _branch_ids(project, result)
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return f"strategy: parity[{i}] is not an object"
        feat = str(row.get("feature") or "").strip()
        ours = str(row.get("ours") or "").strip().lower()
        if not feat:
            return f"strategy: parity[{i}] names no feature"
        if not [c for c in (row.get("competitors") or []) if str(c).strip()]:
            return f"strategy: parity[{i}] ({feat}) names no competitor that gives it"
        if ours not in OURS:
            return f"strategy: parity[{i}] ({feat}) ours must be one of {', '.join(OURS)}"
        fid = str(row.get("feature_id") or "").strip()
        if known and fid not in known:
            return (f"strategy: parity[{i}] ({feat}) cites feature_id '{fid}', which is "
                    "not in the rivals' inventory (signals.rivals.features) — the matrix "
                    "maps THEIR features, quoted from their own listings")
        ref = str(row.get("ref") or "").strip()
        if ours == "queued" and ref not in queued:
            return (f"strategy: parity[{i}] ({feat}) says queued but ref "
                    f"'{ref}' is not a queue label")
        if ours == "planned" and ref not in branches:
            return (f"strategy: parity[{i}] ({feat}) says planned but ref "
                    f"'{ref}' is not a branch of the plan")
        if ours == "refused" and len(str(row.get("why") or "").strip()) < 12:
            return (f"strategy: parity[{i}] ({feat}) is refused with no reason — only "
                    "the allowed limit (protected name/artwork/content/code, a patent) "
                    "or a PRODUCT.md clause refuses a competitor feature; say which")
    if known:
        covered = {str(r.get("feature_id") or "") for r in rows if isinstance(r, dict)}
        shared = [f for fid, f in known.items()
                  if len(f.get("competitors") or []) >= 2 and fid not in covered]
        if shared:
            return ("strategy: the matrix skips features ≥2 rivals give: "
                    + ", ".join(f"{f['id']} ({f['name']})" for f in shared[:8])
                    + " — every shared feature gets a row (have/queued/planned/refused)")
    return None


def _branch_ids(project: Path, result: dict) -> set[str]:
    ids: set[str] = set()

    def walk(nodes: Any) -> None:
        for n in nodes or []:
            if isinstance(n, dict):
                if n.get("id"):
                    ids.add(str(n["id"]))
                walk(n.get("children"))
    walk((profile_of(Path(project)).get("goals") or {}).get("milestones"))
    for c in result.get("goal_changes") or []:
        if isinstance(c, dict) and c.get("id"):
            ids.add(str(c["id"]))
    return ids


def apply_parity(project: Path, result: dict) -> dict | None:
    """Record the matrix and close the rebuild. Called after the plan applied."""
    rows = result.get("parity")
    if not isinstance(rows, list) or not rows:
        return None
    doc = {"at": now_iso(), "stance": stance_of(project),
           "rule_recorded_at": rule().get("recorded_at", ""), "rows": rows}
    save_json(pipeline_dir(Path(project)) / PARITY_FILE, doc)
    state = state_of(Path(project))
    r = state.get("strategy_rebuild") if isinstance(state.get("strategy_rebuild"), dict) else {}
    r.update({"status": "done", "closed_at": doc["at"],
              "rule_recorded_at": doc["rule_recorded_at"], "rows": len(rows)})
    state["strategy_rebuild"] = r
    save_state(Path(project), state)
    return doc


def parity_of(project: Path) -> dict:
    try:
        return json.loads((pipeline_dir(Path(project)) / PARITY_FILE).read_text())
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# the reference backend
# --------------------------------------------------------------------------- #
def reference_backend() -> dict:
    """The backend every new backend is modelled on: declared by a project as
    ``profile.backend = {"repo": "<path>", "reference": true, ...}``."""
    from .core import PROJECTS_BASES
    for base in PROJECTS_BASES:
        try:
            kids = list(base.iterdir())
        except OSError:
            continue
        for d in kids:
            prof = d / ".pipeline" / "profile.json"
            try:
                b = (json.loads(prof.read_text()).get("backend") or {}) if prof.exists() else {}
            except Exception:
                continue
            if isinstance(b, dict) and b.get("reference") and b.get("repo"):
                return {**b, "project": d.name}
    return {}


# --------------------------------------------------------------------------- #
# what the planner reads
# --------------------------------------------------------------------------- #
def prompt_block(project: Path) -> str:
    stance = stance_of(project)
    rec = record_of(project)
    if stance == "passion":
        return ("THE STRATEGY: PASSION PROJECT (owner: \"" + str(rec.get("requested_by", ""))[:160]
                + "\"). The vision and the product law lead. Competitors are "
                "information, never a target: do not plan a feature only because "
                "another app has it. Leave \"parity\" out of the result.")
    r = rule()
    ref = reference_backend()
    backend = ""
    if ref:
        backend = (f"\n- BACKEND: if the competitors' features need a server (accounts, "
                   "cross-device sync, sharing, social/feeds, search across users, "
                   "server-side AI), plan one — a milestone of its own, before the "
                   "features that need it. Its shape is the team's reference backend "
                   f"at {ref.get('repo')} ({ref.get('stack', 'see its AGENTS.md and docs/backend-contract.md')}): "
                   "a separate `<app>-backend` repo, deployed only from main, its "
                   "contract written down, its SQL migrations applied and read back. "
                   "Provisioning (cloud project, database, auth, keys) is agent work "
                   "done with the CLIs and browser control — never an owner ask unless "
                   "a card, a password or a phone tap is needed.")
    rebuild = ""
    if rebuild_due(project):
        rebuild = ("\n- THIS CYCLE IS THE REBUILD: the plan is being redone under this "
                   "rule. Re-tier the features (goal_changes: add / park / retire) so the "
                   "plan reaches parity, and queue the first parity work. Park or retire "
                   "branches that serve neither parity nor the law. The result MUST carry "
                   f"\"parity\" (≥{MIN_PARITY_ROWS} rows).")
    return (
        "THE STRATEGY: COMPETITOR PARITY (owner rule " + str(r.get("recorded_at", ""))[:10]
        + ": \"" + str(r.get("requested_by", ""))[:220] + "…\").\n"
        "- This app competes with the top revenue-earning apps in its category "
        "(research.competitors, docs/COMPETITION_RESEARCH.md). Plan to give EVERY "
        "feature they give, FREE at first — money comes later, once users stay.\n"
        "- The experience is ours but close to what their users already know: same "
        "flows and conventions, cleaner execution. Do not invent a different product.\n"
        "- ALLOWED LIMIT: features, flows, layouts-by-convention and ideas are fair to "
        "take; another app's name, logo, artwork, screenshots, listing text, content, "
        "data and code are never copied, and nothing protected by a patent or licence.\n"
        "- PRODUCT.md still binds: a competitor feature a clause forbids is \"refused\" "
        "with that clause as the reason, and if the clause looks wrong, file it in "
        "issues_to_file for the owner — never queue against it.\n"
        "- The market is research.signals.rivals: the earning rivals (installs, in-app "
        "purchases, price range), their feature INVENTORY (each feature quoted from a "
        "rival's own listing / release notes / emulator walk, with how many rivals give "
        "it, whether it is paid, whether it needs a server) and `changes` since the last "
        "refresh — a rival's new feature or a feature that went paid is news to plan on.\n"
        "- Output \"parity\": [{\"feature_id\": \"<id from signals.rivals.features>\", "
        "\"feature\": \"…\", \"competitors\": [\"<package>\", …], "
        "\"ours\": \"have|queued|planned|refused\", \"ref\": \"<queue label for queued, "
        "branch id for planned>\", \"why\": \"…\"}] — one row per inventory feature, and "
        "EVERY feature ≥2 rivals give must have a row. Check `have` against the app's "
        "code, not its plan." + backend + rebuild)


def line(project: Path) -> str:
    stance = stance_of(project)
    rec = record_of(project)
    if stance == "passion":
        return f"passion project (owner: \"{str(rec.get('requested_by', ''))[:80]}\")"
    r = rebuild_of(project)
    p = parity_of(project)
    rows = p.get("rows") or []
    if rebuild_due(project):
        tail = "REBUILD OWED — next plan must carry the parity matrix; fixes keep shipping, new features wait"
    else:
        have = sum(1 for x in rows if str(x.get("ours")) == "have")
        tail = (f"parity matrix {have}/{len(rows)} have · rebuilt "
                f"{str(r.get('closed_at', ''))[:10]}")
    return "competitor parity — " + tail


def doctor_checks(project: Path) -> list[tuple[str, bool, str]]:
    stance = stance_of(project)
    if stance == "passion":
        return [("strategy recorded (passion, owner's words)",
                 bool(record_of(project).get("requested_by")),
                 f'devteam strategy {Path(project).name} --passion --requested-by "<owner words>"')]
    from . import rivals
    inv = rivals.inventory_of(project)
    n = len(inv.get("rivals") or [])
    return [
        ("parity: market terms declared", bool(rivals.market_terms(project)),
         f'devteam competition {Path(project).name} --terms "<term>" "<term>"'),
        (f"parity: rivals' feature inventory on file (≥{rivals.MIN_RIVALS} earning apps) "
         f"and fresher than {rivals.max_age_days()} days",
         n >= rivals.MIN_RIVALS and not rivals.due(project),
         f"devteam competition {Path(project).name} --force"),
        ("parity: the plan was rebuilt under the parity rule", not rebuild_due(project),
         f"devteam plan {Path(project).name}  (the planner carries the parity matrix)"),
    ]
