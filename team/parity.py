"""PARITY — which journeys each client carries, and which it owes.

Why (owner question and approval, 2026-12-07)
---------------------------------------------
"How do I ensure the pipeline takes care of [the website]? … how would things
remain in parity, and also remain different when they should?"

BookSwap's phone app took 294 commits after the browser client appeared and
the browser took 29. Nothing recorded whether the gap was a choice or an
accident: a task never said which platforms it was for, and a journey never
said which clients carry it. The product law already holds the rules that must
be IDENTICAL (`binds: app, web`); this module holds the second level — the
journeys that SHOULD match unless a reason is written — and leaves the third
(layout, navigation, look) free.

The declaration lives on the journey, in `docs/ux-flows.json`:

    {"id": "request-a-book", "core": true, "platforms": ["android", "web"],
     "web": {"steps": [...], "done_when": ["Offer sent"]}}
    {"id": "shelf-photo-to-library", "platforms": ["android"],
     "absent_because": {"web": "needs a camera; a desktop reader adds by search"}}

A journey with no `platforms` key belongs to the phone alone on a single-client
app (nothing to decide) and is UNDECIDED on a multi-client app — that is the
question `doctor` asks, once per journey.

The grid's cells:
  ✓ pass     declared on the platform, last walk there passed
  ✗ fail     declared, last walk failed
  · unwalked declared, never walked there
  — absent   deliberately not on the platform (reason written)
  ? undecided

PARITY DEBT is a promise not yet kept on a SHIPPING platform: a journey
declared there that has never passed a walk, or a task that skipped a platform
its clause binds (recorded by `admit`, closed when the counterpart ships). A
`building` platform's gaps are shown, never queued: it is not public yet.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .core import load_json, profile_of, state_of

ICON = {"pass": "✓", "fail": "✗", "unwalked": "·", "absent": "—", "undecided": "?"}


def _flows(project: Path, root: Path | None = None) -> list[dict]:
    from . import ux_flow
    tree = Path(root) if root else ux_flow._delivery_root(project)
    return [f for f in (ux_flow.load_spec(tree).get("flows") or [])
            if isinstance(f, dict) and str(f.get("id") or "").strip()]


def _phone(profile: dict) -> str | None:
    from . import platforms
    return next((n for n, p in platforms.clients(profile).items()
                 if platforms.driver_for(p) == "emulator"), None)


def flow_platforms(flow: dict, profile: dict) -> list[str] | None:
    """The platforms a journey is declared on; None = undecided.

    With one client there is nothing to decide: every journey is that client's.
    """
    from . import platforms
    declared = flow.get("platforms")
    if isinstance(declared, list):
        return [str(p) for p in declared]
    names = list(platforms.clients(profile))
    if len(names) <= 1:
        return names
    return None


def cell(project: Path, flow: dict, name: str, profile: dict) -> tuple[str, str]:
    """(status, detail) of one journey on one platform."""
    from . import web_walk
    absent = (flow.get("absent_because") or {}).get(name)
    on = flow_platforms(flow, profile)
    if absent:
        return "absent", str(absent)
    if on is None:
        return "undecided", "no `platforms` on this journey"
    if name not in on:
        return "undecided", f"not declared on {name} and no `absent_because.{name}`"
    phone = _phone(profile)
    key = "android" if name == phone else name
    data = web_walk.read_result(project, str(flow["id"]), key)
    if not data:
        return "unwalked", f"never walked on {name}"
    why = web_walk.walk_problem(project, flow, key)
    at = str(data.get("at") or "")[:10]
    return ("fail", why) if why else ("pass", f"passed {at}".strip())


def grid(project: Path, root: Path | None = None) -> dict[str, Any]:
    """{platforms: {name: state}, rows: [{id, core, cells{name: (status, detail)}}],
       undecided[], debt[], counts{}}."""
    from . import platforms
    profile = profile_of(project)
    clients = platforms.clients(profile)
    rows = []
    undecided: list[str] = []
    gaps: list[dict] = []
    for flow in _flows(project, root):
        cells = {n: cell(project, flow, n, profile) for n in clients}
        rows.append({"id": str(flow["id"]), "core": bool(flow.get("core")), "cells": cells})
        if any(s == "undecided" for s, _ in cells.values()):
            undecided.append(str(flow["id"]))
        for n, (status, detail) in cells.items():
            if status in ("fail", "unwalked") and clients[n]["state"] == "shipping":
                gaps.append({"flow": str(flow["id"]), "platform": n, "why": detail,
                             "core": bool(flow.get("core"))})
    debt = open_debt(project)
    both = sum(1 for r in rows if len(clients) > 1
               and all(s in ("pass", "fail", "unwalked") for s, _ in r["cells"].values()))
    by_design = sum(1 for r in rows if any(s == "absent" for s, _ in r["cells"].values()))
    return {
        "platforms": {n: p["state"] for n, p in clients.items()},
        "rows": rows, "undecided": undecided, "gaps": gaps, "debt": debt,
        "counts": {"journeys": len(rows), "on_every_client": both,
                   "different_by_design": by_design, "undecided": len(undecided),
                   "gaps": len(gaps), "debt": len(debt)},
        "multi": len(clients) > 1,
    }


# --------------------------------------------------------------------------- #
# Parity debt recorded at admission
# --------------------------------------------------------------------------- #

def record_debt(state: dict, entry: dict, platform: str, origin: str, why: str) -> dict:
    """Write one owed counterpart into `state` (the caller saves)."""
    from .core import now_iso
    row = {"label": entry["label"], "platform": platform, "origin": origin,
           "why": why, "at": now_iso()}
    debt = state.setdefault("parity_debt", [])
    if not any(d.get("label") == row["label"] for d in debt):
        debt.append(row)
    return row


def open_debt(project: Path) -> list[dict]:
    """Recorded debt whose counterpart task has not shipped."""
    from . import queue as qmod
    state = state_of(project)
    try:
        _, shipped_labels = qmod.shipped_from_state(state)
    except Exception:
        shipped_labels = set()
    return [d for d in (state.get("parity_debt") or [])
            if d.get("label") not in shipped_labels and not d.get("closed")]


def required_platforms(project: Path, profile: dict, law_ids: list[str]) -> dict[str, str]:
    """{platform: clause} — the clients the cited clauses bind.

    A platform declares the law binding it renders (`platforms.<name>.binding`,
    e.g. BookSwap's `android → app`, `web → web`). A clause that binds `app,
    web` therefore requires both clients; a clause with no marker requires none.
    """
    from . import law as law_mod
    from . import platforms
    by_binding = {p["binding"]: n for n, p in platforms.clients(profile).items() if p.get("binding")}
    out: dict[str, str] = {}
    try:
        clauses = {c["id"]: c for c in law_mod.clauses(project)}
    except Exception:
        clauses = {}
    for cid in law_ids:
        for b in (clauses.get(cid) or {}).get("binds") or []:
            if b in by_binding:
                out.setdefault(by_binding[b], cid)
    return out


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #

def summary_line(project: Path) -> str | None:
    """One line for `status`; None for a single-client app (nothing to compare)."""
    try:
        g = grid(project)
    except Exception as exc:  # a report never takes status down
        return f"parity:     unreadable ({exc})"
    if not g["multi"]:
        return None
    c = g["counts"]
    plats = " + ".join(f"{n} ({s})" for n, s in g["platforms"].items())
    line = (f"parity:     {plats} · {c['journeys']} journeys: {c['on_every_client']} on "
            f"every client, {c['different_by_design']} different by design")
    if c["undecided"]:
        line += f", {c['undecided']} UNDECIDED"
    if c["gaps"] or c["debt"]:
        line += f" · debt: {c['gaps']} unproven journey(s), {c['debt']} owed task(s)"
    return line + f"  (devteam parity {project.name})"


def format_grid(project: Path, g: dict[str, Any]) -> str:
    names = list(g["platforms"])
    width = max([len(r["id"]) for r in g["rows"]] + [10])
    lines = [f"PARITY — {project.name}",
             "  platforms: " + ", ".join(f"{n} ({s})" for n, s in g["platforms"].items()),
             "",
             "  " + "journey".ljust(width) + "  " + "  ".join(n.ljust(9) for n in names)]
    for row in g["rows"]:
        marks = "  ".join((ICON[row["cells"][n][0]] + " " + row["cells"][n][0]).ljust(9)
                          for n in names)
        lines.append("  " + (row["id"] + (" *" if row["core"] else "")).ljust(width) + "  " + marks)
    lines.append("  (* core journey)")
    absent = [(r["id"], n, d) for r in g["rows"] for n, (s, d) in r["cells"].items() if s == "absent"]
    if absent:
        lines += ["", "  different by design:"]
        lines += [f"    {fid} — not on {n}: {why}" for fid, n, why in absent]
    if g["undecided"]:
        lines += ["", "  UNDECIDED — each journey needs `platforms`, or `absent_because` "
                      "for a client it skips (docs/ux-flows.json):"]
        lines += [f"    {fid}" for fid in g["undecided"]]
    if g["gaps"]:
        lines += ["", "  debt — declared on a shipping client, not proven there:"]
        lines += [f"    {d['flow']} on {d['platform']}: {d['why']}" for d in g["gaps"]]
    if g["debt"]:
        lines += ["", "  debt — owed counterpart tasks (admit):"]
        lines += [f"    {d['label']} ({d['platform']}) — {d['why']}" for d in g["debt"]]
    return "\n".join(lines)


def doctor_findings(project: Path) -> list[str]:
    """WARN lines for `doctor`: undeclared units, undecided journeys, a
    shipping platform with no walk driver, a client with no CI job."""
    from . import platforms
    out: list[str] = []
    profile = profile_of(project)
    for unit in platforms.undeclared_units(project, profile):
        out.append(f"platform: {unit['manifest']} ({unit['kind']}) is in no platform state — "
                   f"devteam platform {project.name} --set <name> "
                   "shipping|building|dormant|tool --dir " + (unit["dir"] or ".")
                   + ' --requested-by "<owner words>"')
    for name, plat in platforms.clients(profile, ("shipping",)).items():
        if not platforms.driver_for(plat):
            out.append(f"platform: {name} is shipping with no walk driver for "
                       f"{plat.get('kind') or 'its kind'}")
    try:
        g = grid(project)
    except Exception:
        return out
    if g["multi"] and g["undecided"]:
        out.append(f"parity: {len(g['undecided'])} journey(s) undecided across "
                   f"{', '.join(g['platforms'])} — devteam parity {project.name}")
    return out


def load_config() -> dict:
    return load_json(Path(__file__).resolve().parents[1] / "config" / "platforms.json", {}) or {}
