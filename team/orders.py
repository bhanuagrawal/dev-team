"""What the owner decides about an app without anything being built: its rules, its goal,
what it is for, which clients it ships, whether the team works on it at all.

`apply` is the work of the graph's `order` step. Every change records the owner's words.
"""
from __future__ import annotations

from pathlib import Path

from . import goals
from .core import now_iso, pipeline_dir, profile_of, profile_root, save_json, save_state, state_of

# what an order may be -> the fields it needs
KINDS = {
    "rule_add": ("text",), "rule_change": ("id", "text"), "goal": ("text",),
    "purpose": ("stance",), "platform": ("name", "state"), "retire": (), "unretire": (),
    "autopromote": ("state",),
}


def problem(order: dict) -> str:
    """Why this order cannot be carried out as written, or ""."""
    need = KINDS.get(str(order.get("do")))
    if need is None:
        return f"order.do must be one of {', '.join(KINDS)}"
    gone = [k for k in need if not str(order.get(k) or "").strip()]
    if gone:
        return f"order {order['do']} needs {', '.join(gone)}"
    if order["do"] == "purpose" and order["stance"] not in ("passion", "parity"):
        return "order.stance must be passion or parity"
    if order["do"] == "autopromote" and order["state"] not in ("on", "off"):
        return "order.state must be on or off"
    return ""


def apply(project: Path, words: str, order: dict) -> str:
    """Carry out one order and say what is now true. SystemExit when it is refused."""
    why = problem(order)
    if why:
        raise SystemExit(why)
    do = order["do"]
    if do in ("rule_add", "rule_change"):
        return _rule(project, words, order)
    if do == "goal":
        return set_goal(project, order["text"], words)
    if do == "platform":
        return "; ".join(set_platforms(project, words, name=order["name"], state=order["state"],
                                       directory=order.get("dir"), kind=order.get("kind")))
    if do == "purpose":
        from . import strategy
        strategy.set_stance(project, order["stance"], requested_by=words)
        return strategy.line(project)
    if do == "autopromote":
        from . import autopromote
        autopromote.provision(project, on=order["state"] == "on", requested_by=words, note="")
        return autopromote.line(project)
    from . import retire
    if do == "retire":
        retire.retire(project, requested_by=words)
        return retire.line(project)
    retire.unretire(project, requested_by=words)
    return "back in the team; its nightly run is not installed yet"


def _rule(project: Path, words: str, order: dict) -> str:
    from . import checkout, law
    from .publish import commit_paths, snapshot_paths
    checkout.sync(project)  # the rules on main are the rules; never write over a newer copy
    before = snapshot_paths(project, ["PRODUCT.md"])
    detail = str(order.get("detail") or "")
    if order["do"] == "rule_add":
        cid = f"P{max((int(c['id'][1:]) for c in law.clauses(project)), default=0) + 1}"
        ok, said = law.add(project, cid, order["text"], words, detail)
    else:
        cid = str(order["id"]).upper()
        ok, said = law.amend(project, cid, order["text"], words, detail or None)
    if not ok:
        raise SystemExit(said)
    state = state_of(project)
    state.setdefault("law_amendments", []).append(
        {"at": now_iso(), "clause": cid, "to": said, "requested_by": words,
         **({"effect": "declared"} if order["do"] == "rule_add" else {})})
    save_state(project, state)
    landed = commit_paths(project, ["PRODUCT.md"], f"docs(law): {cid}, in the owner's words",
                          log=print, baseline=before)
    if not landed.get("pushed"):
        raise SystemExit(f"{said}; written in PRODUCT.md but NOT pushed: {landed.get('why')}")
    return said


def set_goal(project: Path, text: str, why: str = "") -> str:
    """The one sentence at the top of the plan."""
    from . import tree
    profile, state = profile_of(project), state_of(project)
    text = (text or "").strip()
    if not text:
        raise SystemExit("the goal needs the owner's sentence: what this app is for")
    block = profile.setdefault("goals", {})
    old = str(block.get("vision") or "")
    if old == text:
        return "the goal is already exactly that; nothing changed"
    block["vision"] = text
    block.setdefault("milestones", [])
    goals.change(state, "set the long-term goal", "vision",
                 why or "the owner wrote the goal the team works toward",
                 before=old or "(none)", after=text, by="owner")
    # The tier under it is structure, not direction, so code supplies it at once.
    had = len(goals.goal_tier(profile))
    goals.ensure_goal_tier(profile)
    if len(goals.goal_tier(profile)) > had:
        goals.change(state, "add", "goal tier",
                     "a new app gets the three ends the moment its goal exists",
                     before="vision only", after="vision → goals → milestones", by="agent")
    save_json(pipeline_dir(project) / "profile.json", profile)
    save_state(project, state)
    tree.write(project)
    return f"the goal is now: {text}"


def set_platforms(project: Path, words: str, name: str = "", state: str = "",
                  directory: str | None = None, kind: str | None = None,
                  binding: str | None = None, serve: str = "", adopt: bool = False,
                  dry_run: bool = False) -> list[str]:
    """Declare what a client is, and write what a client needs: a build gate and its rules."""
    from . import platforms as plat
    if not words.strip():
        raise SystemExit("a platform's state is the owner's decision: their words are needed")
    profile, changes = profile_of(project), []

    def put(*a, **k) -> None:
        ok, msg = plat.set_platform(profile, *a, **k)
        if not ok:
            raise SystemExit(msg)
        changes.append(msg)

    for n, p in (plat.suggest(project, profile) if adopt else {}).items():
        put(n, p["state"], directory=p["dir"], kind=p["kind"], binding=p.get("binding") or None)
    if name:
        put(name, state, directory=directory, kind=kind, binding=binding)
        if serve:
            profile["platforms"][name]["serve"] = serve
    for n, p in plat.clients(profile).items():
        if p["kind"] == "node" and not any(g["cwd"] == p["dir"] for g in plat.gates(profile)):
            verify = profile.setdefault("verify", {})
            tasks = verify.get("tasks")
            if not isinstance(tasks, list) or not tasks:
                tasks = plat.gates(profile)
                tasks = [{"label": "android", "cmd": g["cmd"], "cwd": "", "gradle": True}
                         for g in tasks if g["gradle"]] or tasks
            tasks.append({"label": n, "cmd": "npm ci --no-audit --no-fund && npm run build",
                          "cwd": p["dir"], "timeout": 900})
            verify["tasks"] = tasks
            changes.append(f"verify.tasks += {n} (npm run build in {p['dir']})")
        if p.get("binding") and p["dir"] and isinstance(profile.get("law_bindings"), dict):
            globs = profile["law_bindings"].setdefault(p["binding"], [])
            if f"{p['dir']}/**" not in globs:
                globs.append(f"{p['dir']}/**")
                changes.append(f"law_bindings.{p['binding']} += {p['dir']}/**")
    if dry_run:
        return changes
    save_json(profile_root(project) / ".pipeline/profile.json", profile)
    st = state_of(project)
    st.setdefault("platform_log", []).append(
        {"at": now_iso(), "requested_by": words.strip(), "changes": changes})
    save_state(project, st)
    return changes
