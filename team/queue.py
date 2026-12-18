"""Queue admission + impact review — generic, deterministic, no project names.

Standing rule (owner requirement 2026-10-16): the moment a task enters the
queue — whether the research synthesis refills it or the orchestrator adds one
explicitly — the pipeline MUST judge the impact on the tasks ALREADY queued,
because a new task can make an older one irrelevant (already covered, the same
target+work, or a better replacement).

Contract:
- An agent PROPOSES (research's `supersedes`/`dropped` fields, or the
  orchestrator's `--supersedes`); CODE judges and applies — same pattern as the
  rest of the team ("LLM proposes, code validates and applies").
- Nothing is ever silently dropped: every affected entry is preserved in
  `state['queue_events']` with a verdict + reason, and the impact block is
  printed so the run banner can relay it verbatim.

Verdicts per already-queued entry:
- superseded — a new entry explicitly lists it, re-queues the same label, or
  does the same type of work on the same target(s).
- redundant  — a MOTION entry whose surface already shipped (nothing to do).
- keep       — unaffected by the new work.
A queued entry that simply disappears from a research plan without any verdict
is recorded as `dropped` (unexplained) — the honest signal that a plan dropped
work without judging it.
"""
from __future__ import annotations

import hashlib
import json
import re

from .core import now_iso


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def label_of(entry: dict) -> str:
    """Queue entries carry 'label'; task specs carry surface.label. Accept both."""
    return (entry.get("label") or (entry.get("surface") or {}).get("label")
            or entry.get("id") or "?")


def targets_of(entry: dict) -> list[str]:
    """Queue entries carry 'target' (str|list); task specs carry
    surface.targets. Accept both so assessment works on either shape."""
    t = entry.get("target")
    if isinstance(t, list):
        return [str(x) for x in t if x]
    if isinstance(t, str) and t.strip():
        return [t.strip()]
    t = (entry.get("surface") or {}).get("targets")
    if isinstance(t, list):
        return [str(x) for x in t if x]
    return []


def shipped_from_state(state: dict) -> tuple[list[str], list[str]]:
    """(shipped_targets, shipped_labels) read from the ledger. Labels are the
    task-level identity of delivered work; targets are the file paths it
    touched. Both shapes are needed — see verdict_for."""
    shipped = [s.get("target") for s in state.get("shipped", []) if s.get("target")]
    labels = [s.get("label") for s in state.get("shipped", []) if s.get("label")]
    return shipped, labels


def verdict_for(old: dict, incoming: list[dict],
                shipped: set[str],
                shipped_labels: set[str] | None = None) -> tuple[str, str, str]:
    """Judge ONE already-queued entry against the incoming plan.
    Returns (verdict, reason, superseded_by); verdict ∈ keep|superseded|redundant."""
    olabel = label_of(old)
    otargs = set(targets_of(old))
    otype = old.get("type")
    # A queue entry whose LABEL already appears in the shipped ledger is work
    # that was already delivered — whatever its type. This is label-level only:
    # a bugfix/feature may legitimately re-touch a shipped *path*, so the
    # path-overlap test below stays motion-only (see lesson 2026-10-16 #37).
    # An EXPLICIT supersede beats "already shipped". Without this, a task whose
    # label had ever been written to the shipped ledger could never be re-opened:
    # every re-admission was answered "obsolete — already shipped", even when the
    # shipped entry was the one with unmet acceptance. (Seen live 2026-11-15: the
    # offer-screen task was refused three times by runs that had shipped nothing.)
    for new in incoming or []:
        supersedes = {_norm(x) for x in (new.get("supersedes") or [])}
        oid = _norm(old.get("id", ""))
        if _norm(olabel) in supersedes or (oid and oid in supersedes):
            return ("superseded",
                    new.get("reason") or "explicitly superseded by the new task",
                    label_of(new))
    if shipped_labels and _norm(olabel) in shipped_labels:
        return ("redundant",
                "already shipped (its task label is in the shipped ledger)", "")
    # A MOTION task whose surface already shipped has nothing left to do. A
    # bugfix/feature on shipped code is normal work, so only motion is judged
    # obsolete this way.
    if otype == "motion" and otargs and otargs <= shipped:
        return ("redundant",
                f"its target(s) already shipped: {', '.join(sorted(otargs))}", "")
    for new in incoming or []:
        supersedes = {_norm(x) for x in (new.get("supersedes") or [])}
        oid = _norm(old.get("id", ""))
        if _norm(olabel) in supersedes or (oid and oid in supersedes):
            return ("superseded",
                    new.get("reason") or "explicitly superseded by the new task",
                    label_of(new))
        nlabel, ntargs, ntype = label_of(new), set(targets_of(new)), new.get("type")
        if _norm(nlabel) == _norm(olabel):
            return ("superseded", "the same task re-queued under an updated entry",
                    nlabel)
        # Same kind of work on the SAME surface, serving the SAME milestone, is
        # folded into the new task. Two tasks that advance different features
        # are different work even when they touch the same module: in a
        # single-module app every feature touches composeApp/**, so target
        # overlap alone folded the library task into the wishes task and
        # silently deleted it (2026-11-10).
        same_milestone = (str(old.get("advances") or "")
                          == str(new.get("advances") or ""))
        if (otargs and ntargs and otype and otype == ntype
                and otargs == ntargs and same_milestone):
            shared = ", ".join(sorted(otargs))
            return ("superseded",
                    f"same type ({ntype}) on exactly {shared} — folded into the new task",
                    nlabel)
    return ("keep", "", "")


def judge(existing: list[dict], incoming: list[dict],
          shipped_targets=(), shipped_labels=()) -> list[dict]:
    """Verdicts for every already-queued entry, in queue order."""
    shipped = {str(x) for x in shipped_targets}
    labels = {_norm(x) for x in shipped_labels if x}
    out = []
    for old in existing or []:
        verdict, reason, by = verdict_for(old, incoming or [], shipped, labels)
        out.append({"label": label_of(old), "entry": old, "verdict": verdict,
                    "reason": reason, "superseded_by": by})
    return out


def _record(state: dict, source: str, action: str, label: str,
            reason: str = "", superseded_by: str = "") -> None:
    state.setdefault("queue_events", []).append({
        "at": now_iso(), "source": source, "action": action, "label": label,
        "reason": reason, "superseded_by": superseded_by,
    })


def impact_block(source: str, added: list[dict], verdicts: list[dict],
                 unexplained: list[dict] | None = None,
                 existing_labels: set[str] | None = None) -> str:
    """Human/agent-readable impact summary. Printed on every admission and
    quotable verbatim in the run banner.

    The planner re-reads the plan EVERY cycle, so an entry that is simply kept
    must not read as new work: with `existing_labels` (the queue as it was), an
    incoming entry whose label was already queued prints as kept, not added."""
    lines = [f"QUEUE IMPACT ({source}):"]
    existing_labels = existing_labels or set()
    new_labels = {_norm(label_of(a)) for a in added}
    printed_added: set[str] = set()
    for a in added:
        n = _norm(label_of(a))
        if existing_labels and n in existing_labels:
            continue                     # already queued: reported once, as kept
        printed_added.add(n)
        lines.append(f"  + added      {label_of(a)}")
    unexplained = unexplained or []
    gone = {_norm(label_of(u)) for u in unexplained}
    kept: list[str] = []
    seen: set[str] = set()
    for v in verdicts:
        n = _norm(v["label"])
        if n in seen:
            continue
        seen.add(n)
        same_label = _norm(v["superseded_by"]) == n
        if v["verdict"] == "superseded" and same_label and n in new_labels:
            # The plan kept this work and re-queued it as-is. The old copy being
            # "replaced" is bookkeeping — and the planner re-reads the plan every
            # cycle, so this MUST read as kept, not as churn. Unless this very
            # entry was just reported as "+ added" (an explicit admission), which
            # already says what happened.
            if n not in printed_added:
                kept.append(v["label"])
        elif v["verdict"] == "superseded":
            if same_label:
                lines.append(f"  x replaced   {v['label']}  ({v['reason']})")
            else:
                lines.append(f"  x superseded {v['label']}  ← by {v['superseded_by']}"
                             f"  ({v['reason']})")
        elif v["verdict"] == "redundant":
            lines.append(f"  x obsolete   {v['label']}  ({v['reason']})")
        elif n in gone:
            lines.append(f"  ! dropped    {v['label']}  "
                         "(vanished from the plan with no verdict — review)")
        else:
            kept.append(v["label"])            # unaffected: it stays queued
    if kept:
        lines.append(f"  = kept       {', '.join(kept)}")
    if len(lines) == 1:
        lines.append("  (nothing queued was affected)")
    return "\n".join(lines)


#: One developer session's target length in minutes — the plan's documented size.
#: CANONICAL: `team/research.py` renders its prompt from these two values, so the
#: plan asks for exactly what admission enforces (they used to be duplicated and
#: could drift apart silently). See the calibration comment in research.py.
DEFAULT_EFFORT_MIN = 210
EFFORT_BAND = (120, 300)


def normalise_admission(entry: dict) -> list[str]:
    """Every queued entry carries a size and a goal — whoever admitted it.

    The PLAN path validates both (`effort_min` inside the band, `advances` naming a
    live branch or "none"), but the explicit-add path validated neither and had no
    way to declare a size at all: on 2026-11-01 `queue add --label …` produced
    `effort_min: null` and `advances: ""`, and `pick` then handed the developer an
    unsized, undirected task. Normalising here — the single admission point — closes
    that for every caller (the CLI, the prompt handler's pinned owner request)
    instead of trusting each one to remember.
    """
    notes: list[str] = []
    if entry.get("type") in ("feature", "bugfix", "motion", "investigation"):
        effort = entry.get("effort_min")
        if effort is None:
            entry["effort_min"] = DEFAULT_EFFORT_MIN
            notes.append(f"effort_min defaulted to {DEFAULT_EFFORT_MIN} min (the target "
                         "size) — pass --effort-min to size it deliberately")
        else:
            try:
                value = int(effort)
            except (TypeError, ValueError):
                value = DEFAULT_EFFORT_MIN
            lo, hi = EFFORT_BAND
            clamped = min(max(value, lo), hi)
            if clamped != value:
                entry["effort_min"] = clamped
                notes.append(f"effort_min {value} is outside the {lo}-{hi} band → {clamped} "
                             "(split or bundle the entry instead of shipping a mis-sized run)")
            else:
                entry["effort_min"] = clamped
    if not str(entry.get("advances") or "").strip():
        entry["advances"] = "none"
        notes.append('advances named no milestone → declared off-goal ("none"), never left blank')
    return notes


def add_task(state: dict, entry: dict, source: str = "orchestrator",
             position: str = "head") -> str:
    """Admit ONE task: judge the existing queue against it, drop what it makes
    irrelevant (recording every verdict), and place it head|tail. Mutates
    `state` in place; the caller saves."""
    admission_notes = normalise_admission(entry)
    existing = list(state.get("queue", []))
    shipped, shipped_labels = shipped_from_state(state)
    verdicts = judge(existing, [entry], shipped, shipped_labels)
    kept = [v["entry"] for v in verdicts if v["verdict"] == "keep"]
    queue = [entry] + kept if position == "head" else kept + [entry]
    state["queue"] = queue
    _record(state, source, "added", label_of(entry),
            entry.get("reason", ""))
    for v in verdicts:
        if v["verdict"] in ("superseded", "redundant"):
            _record(state, source, v["verdict"], v["label"], v["reason"],
                    v["superseded_by"])
    block = impact_block(source, [entry], verdicts)
    if admission_notes:
        block += "\n  admission: " + "; ".join(admission_notes)
    return block


def apply_plan(state: dict, incoming: list[dict], source: str = "research",
               explicit_drops: list[dict] | None = None) -> str:
    """Replace the queue with a new plan, judging what it makes irrelevant.
    Any previously-queued entry that the plan neither carries forward nor
    explicitly drops is recorded as an unexplained drop (never silent)."""
    existing = list(state.get("queue", []))
    new_queue = [dict(q) for q in incoming]
    # A PINNED entry is a live owner request (the prompt handler admitted it).
    # The planner may reorder everything else, but it cannot quietly drop the
    # owner's own sentence: it stays at the head until it ships or the owner
    # drops it explicitly (`queue --done`). Observed need: a plan review that
    # did not know about the request replaced the queue and the request simply
    # vanished (2026-11-01).
    carried_labels = {_norm(label_of(q)) for q in new_queue}
    # "Until it ships" is literal, so the pin is checked against the ledgers.
    # A delivered owner request that stayed pinned was re-prepended on every
    # cycle, and the review then announced it as THIS RUN'S task while the
    # picker refused to serve it (seen 2026-11-05). Shipped work is not a live
    # request: the pin retires with the release, and the entry is judged like
    # any other (obsolete / superseded) instead of being resurrected.
    from . import scan as scan_mod
    live_pins = [q for q in existing
                 if q.get("pinned") and not scan_mod.already_delivered(q, state)]
    pinned = [q for q in live_pins if _norm(label_of(q)) not in carried_labels]
    # A plan that CARRIES a pinned request forward must not demote it: the
    # incoming copy is the planner's own rewrite (no pin, a numbered priority),
    # so the owner's request lost the head on the very next `plan` and `pick`
    # built something else (2026-12-18). Restore the pin and move it to the head.
    pin_src = {_norm(label_of(q)): q for q in live_pins}
    kept_pins = []
    for q in list(new_queue):
        src = pin_src.get(_norm(label_of(q)))
        if src is None:
            continue
        new_queue.remove(q)
        q["pinned"] = True
        q["priority"] = src.get("priority", q.get("priority"))
        if src.get("owner_request") and not q.get("owner_request"):
            q["owner_request"] = src["owner_request"]
        kept_pins.append(q)
    if pinned or kept_pins:
        new_queue = pinned + kept_pins + new_queue
        carried_labels |= {_norm(label_of(q)) for q in pinned}
    # Explicit drops become synthetic supersede-markers so judge() can explain
    # them; they are signals for the verdict pass, never queue entries.
    markers = [{"label": d.get("label"), "type": d.get("type"),
                "target": d.get("target"), "supersedes": [d.get("label")],
                "reason": d.get("reason") or "dropped from the new plan"}
               for d in (explicit_drops or []) if d.get("label")]
    shipped, shipped_labels = shipped_from_state(state)
    verdicts = judge(existing, new_queue + markers, shipped, shipped_labels)
    carried = {_norm(label_of(q)) for q in new_queue}
    unexplained = [v["entry"] for v in verdicts
                   if v["verdict"] == "keep" and _norm(v["label"]) not in carried]
    state["queue"] = new_queue
    _record(state, source, "plan", f"{len(new_queue)} entries")
    for v in verdicts:
        if v["verdict"] in ("superseded", "redundant"):
            _record(state, source, v["verdict"], v["label"], v["reason"],
                    v["superseded_by"])
    for u in unexplained:
        _record(state, source, "dropped", label_of(u),
                "not carried forward by the new plan")
    block = impact_block(source, new_queue, verdicts, unexplained,
                         existing_labels={_norm(label_of(q)) for q in existing})
    # A plan that DROPS a pinned owner request is overruled (above), and saying
    # only "kept" hid that the drop was refused (2026-12-03: a pin whose work had
    # already landed in another repo stayed the head with no word why).
    pinned_labels = {_norm(label_of(q)) for q in pinned}
    refused = [d.get("label") for d in (explicit_drops or [])
               if d.get("label") and _norm(d.get("label")) in pinned_labels]
    for label in refused:
        block += (f"\n  ! drop REFUSED  {label} — a pinned owner request stays until it "
                  f"ships; if it is already delivered, retire it with "
                  f"`devteam queue <project> --done {label}` and say so in the report")
    return block


def review(state: dict) -> str:
    """On-demand standing check: does the CURRENT queue still make sense?
    Flags entries whose target already shipped and internal duplicates (an
    earlier copy is shadowed by a later one) — the same judgments, applied
    without admitting anything new."""
    queue = list(state.get("queue", []))
    shipped, shipped_labels = shipped_from_state(state)
    # verdict_for() compares target SETS; shipped_from_state() hands back the
    # ledger as lists. Normalise both here — judge() already does (lesson
    # 2026-10-18: the read-only review path was never exercised after the
    # shipped-label feature landed, so it crashed on the first real queue).
    shipped = {str(x) for x in shipped}
    shipped_labels = {_norm(x) for x in shipped_labels if x}
    verdicts = []
    for i, q in enumerate(queue):
        # later entries supersede an earlier duplicate of the same task
        verdict, reason, by = verdict_for(q, queue[i + 1:], shipped,
                                          shipped_labels)
        verdicts.append({"label": label_of(q), "entry": q, "verdict": verdict,
                         "reason": reason, "superseded_by": by})
    return impact_block("queue-review", [], verdicts)


# --------------------------------------------------------------------------- #
# The plan heals itself
# --------------------------------------------------------------------------- #
def queue_fingerprint(queue: list[dict]) -> str:
    """Stable digest of what the queue still claims — labels + the goal each
    serves. Two queues with the same digest are the same plan, whatever else the
    entries carry."""
    material = [[label_of(q), str(q.get("advances") or "")] for q in queue or []]
    return hashlib.sha1(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def reconcile(state: dict, source: str = "reconcile") -> dict:
    """Drop the entries the ledgers already answer. Deterministic, idempotent,
    and it NEVER refuses or blocks anything: a stale queue is fixed here, not
    reported and stopped on.

    This is the second half of the rule `save_state` follows for the report page:
    the queue is a VIEW of the ledgers, so pruning belongs to the write — not to
    the release, the record or the agent that happened to remember it. It runs
    inside `save_state`, so every verb inherits it, and again at pick time so a
    state written by any bypass cannot hand a delivered task to a run.

    Two kinds of staleness are answered by the ledgers alone (no judgement):
    - the task has already shipped (`scan.already_delivered`, the ONE definition
      shared with the picker), or
    - an earlier entry in the queue IS the same task (same normalised label).

    Anything that needs an opinion — a scope that a newer change invalidated, a
    task that should split or merge — stays with the planner (`plan`/`replan`).
    Reconcile never rewrites what a queued task says.

    Every drop is recorded in `state['queue_events']` (source 'reconcile'), so a
    plan never loses an entry silently.
    """
    from . import scan as scan_mod

    queue = list(state.get("queue") or [])
    kept: list[dict] = []
    dropped: list[dict] = []
    seen: set[str] = set()
    for entry in queue:
        label = label_of(entry)
        key = _norm(label)
        if scan_mod.already_delivered(entry, state):
            dropped.append({"label": label, "action": "dropped",
                            "reason": "already shipped (its task label is in the "
                                      "shipped ledger)"})
            continue
        if key and key in seen:
            # The FIRST copy is the one a pick serves; a later duplicate is the
            # stale one. (review() reports the opposite, because there it only
            # flags; here the head keeps its place.)
            dropped.append({"label": label, "action": "superseded",
                            "reason": "the same task is already queued above"})
            continue
        kept.append(entry)
        if key:
            seen.add(key)
    changed = len(kept) != len(queue)
    if changed:
        state["queue"] = kept
        for d in dropped:
            _record(state, source, d["action"], d["label"], d["reason"])
    state["queue_reconciled_at"] = now_iso()
    state["queue_fingerprint"] = queue_fingerprint(kept)
    return {"changed": changed, "dropped": dropped, "kept": len(kept)}


def stale(state: dict) -> list[dict]:
    """What `reconcile` WOULD drop, without touching `state` — the read-only form
    `doctor` and the status line use. Same definition, no mutation."""
    probe = {"queue": [dict(q) for q in (state.get("queue") or [])],
             "shipped": list(state.get("shipped") or []),
             "runs": list(state.get("runs") or [])}
    return reconcile(probe)["dropped"]


def drop_task(state: dict, label: str, source: str = "orchestrator",
              reason: str = "") -> bool:
    """Remove ONE entry by label (the `queue --done` door). True when it was there."""
    queue = list(state.get("queue") or [])
    kept = [q for q in queue if label_of(q) != label]
    if len(kept) == len(queue):
        return False
    state["queue"] = kept
    _record(state, source, "dropped", label,
            reason=reason or "popped by hand — removed outside a plan review")
    return True


def move_to_head(state: dict, label: str, source: str = "orchestrator",
                 reason: str = "") -> bool:
    """Move ONE entry, by label, to the head — order only, nothing added or
    dropped. True when it was there (and not already the head)."""
    queue = list(state.get("queue") or [])
    idx = next((i for i, q in enumerate(queue) if label_of(q) == label), -1)
    if idx <= 0:
        return False
    queue.insert(0, queue.pop(idx))
    state["queue"] = queue
    _record(state, source, "moved-to-head", label, reason=reason)
    return True
