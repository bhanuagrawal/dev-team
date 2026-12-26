"""The work inside the graph's steps, one plain function per job (`Ops.do(name, ...)`).

These were `devteam` commands. A step calls one and gets facts back, never printed text to
search through; whatever it prints lands in the run's log. Each takes the project first and
returns something JSON can hold, because slow ones run in a process of their own.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .core import RunLog, load_json, now_iso, pipeline_dir, profile_of, save_json, save_state, state_of, today


def _log(project: Path, name: str) -> RunLog:
    return RunLog(project, f"{name}-{datetime.now():%Y-%m-%d}")


# -- a new app

def known(project: Path, about: dict) -> list[str]:
    """The app known to the team: its files, its goal, its stance, its rivals' features.
    Returns what could not be done and does not stop the app."""
    from . import competition, goals, onboard, orders, strategy
    path = pipeline_dir(project) / "profile.json"
    if not path.is_file():
        onboard.onboard(project)
    profile = load_json(path)
    profile.update(repo_slug=about["slug"], ci_workflow="release.yml", ci_trigger="tag",
                   market_terms=about["terms"])
    profile["ci"] = {"module": "composeApp", "package_name": about["package"],
                     **(profile.get("ci") or {})}
    save_json(path, profile)
    if not goals.vision(profile):
        orders.set_goal(project, about["vision"], "the owner confirmed this app")
    if about["passion"]:
        strategy.set_stance(project, "passion", requested_by=about["words"])
    try:
        res = competition.research_competitors(project, terms=about["terms"],
                                               log=_log(project, "competition"))
        why = "" if res.get("status") == "ok" else str(res.get("why") or res.get("status"))
    except (Exception, SystemExit) as exc:
        why = str(exc) or type(exc).__name__
    return [f"competitor features were not read: {why[-200:]}"] if why else []


def back_up_key(project: Path) -> str:
    """The signing key copied off this repository, and the copy read back."""
    from . import keystore_backup
    res = keystore_backup.backup_keystore(project)
    ok, detail = keystore_backup.verify_backup(project) if res.get("ok") else (False, res.get("error"))
    if not ok:
        raise RuntimeError(f"the signing key has no copy: {detail or 'nowhere to put it'}")
    return str(detail)


def write_ci(project: Path) -> dict:
    """The build file, from the team's template. The first push carries it: pushed on its
    own it left the app's folder behind GitHub, and the next push was refused."""
    from . import ci
    return ci.write(project)


def every_night(project: Path) -> str:
    """The app joins the nightly schedule, spread evenly between the others."""
    from . import scheduler
    if problems := scheduler.env_checks():
        print("environment: " + "; ".join(problems))
    scheduler.install_skill_symlinks()
    names = [j["project"] for j in scheduler.list_installed_jobs() if j["project"]]
    slots = scheduler.apply_plan([*names, project.name])[project.name]
    return ", ".join(f"{h:02d}:{m:02d}" for h, m in slots)


# -- begin

def adapt(project: Path) -> None:
    """The project's files match the team that is about to work on them."""
    from . import adapt as mod, publish
    mod.run(project, apply=True)
    publish.publish(project)


def phones_before(project: Path) -> None:
    from . import emulator
    emulator.record_baseline(project, _log(project, "emulators"), reset=True)


def phones_after(project: Path) -> str:
    """Stop only the emulators this run started."""
    from . import emulator
    return emulator.leak_check(project)[1]


def admit(project: Path, words: str, a: dict) -> dict:
    """Judge the owner's request against the plan; queue it first, or say who must answer."""
    from . import admit as mod
    res = mod.admit(project, words, a["kind"], a["advances"], a["why"], a["verdict"],
                    law=",".join(a["law"]), effect=a["effect"])
    if res.get("verdict") == "flag":
        mail_waiting(project)
    return {k: res.get(k) for k in ("ok", "who", "question", "verdict")}


def pick(project: Path, supervised: bool = False) -> dict:
    """What this run builds (`picker.pick`). Work that waits for the owner's word is mailed."""
    from . import picker
    got = picker.pick(project, supervised)
    for note in got["notes"]:
        print(note)
    if got["go"] in ("goal", "law"):
        mail_waiting(project)
    task = got.pop("task", None)
    return {**got, **({"id": task["id"], "title": picker.title(task)} if task else {})}


def checkup(project: Path) -> dict:
    """Walk the core journeys on the released app; each that fails becomes the next task."""
    from . import core_walk
    got = core_walk.checkup(project, log=_log(project, "checkup"))
    return {"passed": got["status"] == "passed", "why": str(got.get("why") or ""),
            "queued": got.get("queued") or [],
            "failed": [f"{i}: {why}" for i, why in ((got.get("core") or {}).get("flows") or {}).items()
                       if why != "ok"]}


# -- build

def worktree(project: Path, task_id: str, spec: str) -> dict:
    """{tree, base, server}: a fresh tree of main for this task, and one of the app's server."""
    from . import doors, revamp, server, worktrees
    log = _log(project, "worktree-" + task_id)
    made = worktrees.prepare(project, task_id, log)
    if not made:
        raise RuntimeError("no work folder: another session owns it, or main could not be read (see the log)")
    tree, base = made
    revamp.purge_when_asked(project, tree, json.loads(Path(spec).read_text()), log)
    srv = server.prepare(project, task_id, tree, log)
    for repo in (project, *([Path(srv["repo"])] if srv else [])):
        if why := doors.guard(repo):
            log("doors: " + why)
    return {"tree": str(tree), "base": base, "server": srv}


def gates(project: Path, tree: str, base: str, spec: str, walked: bool = False, srv: dict | None = None) -> list[str]:
    """What refuses this change, [] when nothing does. `walked`: the full check before a
    release, whose verdict is recorded with the exact tree it judged."""
    from . import emulator, server, verify
    log, folder = _log(project, "verify"), Path(tree)
    ok, failures = True, []
    if verify.changed_files(folder, base):
        ok, failures = verify.verify_all(project, folder, base, log, walks=walked,
                                         spec=json.loads(Path(spec).read_text()))
    if srv and not walked and server.files(srv) and (why := server.check(project, srv)):
        ok, failures = False, [*failures, why]
    if walked:
        state = state_of(project)
        state["last_verify"] = {"worktree": tree, "ok": bool(ok), "base": base, "at": now_iso(),
                                "fingerprint": verify.tree_fingerprint(folder), "gate": "verify",
                                "failures": [str(f)[:300] for f in failures][:6]}
        save_state(project, state)
        emulator.leak_check(project, log)
    for f in failures:
        print(f)
    return [] if ok else [str(f) for f in failures] or ["the check failed without a reason (see the log)"]


def deploy(project: Path, srv: dict, title: str) -> dict:
    from . import server
    return server.deploy(project, srv, title)


# -- prove

def walk(project: Path, tree: str, flow_id: str, client: str = "") -> dict:
    """Do one journey on this build: on a phone, or in a browser when `client` names a website.
    {state: passed | failed | person | broken, why, steps}. `failed` is about the app, `broken`
    about the phone or browser, and `person` is something only a hand can clear."""
    from . import ux_flow, web_walk
    if client:
        got = web_walk.walk(project, flow_id, worktree=Path(tree), platform=client)
        print(web_walk.format_result(got))
        broken, person = str(got.get("reason")).startswith("the browser failed"), ""
    else:
        ran = ux_flow.run(project, only=flow_id, worktree=Path(tree), log=_log(project, "ux-flow"))
        if not ran["run"]:
            return {"state": "broken", "why": str((ran["failed"] or [{}])[0].get("reason") or "no walk"), "steps": []}
        got = ran["run"][0]
        broken, person = got.get("outcome") == "error", str(got.get("unblock") or "")
    flow = next(f for f in ux_flow.load_spec(Path(tree))["flows"] if str(f.get("id")) == flow_id)
    why = "" if broken or person else web_walk.walk_problem(project, flow, client or "android") or ""
    if why and got.get("goal_reached") and got.get("verdict"):  # the walker gave up, the judge disagrees
        why += f". The judge, from the pictures: {str(got['verdict'])[:400]}"
    return {"state": "person" if person and not got.get("goal_reached") else "broken" if broken else
            "failed" if why else "passed", "why": person or why or str(got.get("reason") or ""),
            "steps": [{k: s.get(k) for k in ("n", "step", "did", "then", "action", "error") if s.get(k)}
                      | ({"saw": s["texts"][:25]} if s.get("texts") else {}) for s in got.get("steps") or []]}


# -- deliver

def release(project: Path, tree: str, spec: str, candidate: str, why: str) -> dict:
    from .release import release as go
    got = go(project, Path(tree), json.loads(Path(spec).read_text()), candidate, why)
    return {k: got.get(k) for k in ("delivered", "version", "commit", "error", "ci_blocked_by_billing")}


def record(project: Path, result: str, spec: str, note: str, version: str = "", commit: str = "",
           critical: str = "") -> str:
    """What the run did, in the ledger. `critical`: why this fix must not wait for the weekly
    release. Returns the handover, the text a person reads before trusting the build."""
    from . import ledger
    task = json.loads(Path(spec).read_text())
    ledger.record(project, result, task, note, version, commit, Path(spec).stem)
    if critical:
        ledger.call_candidate(project, True, version, critical, critical=True)
    page = pipeline_dir(project) / "runs" / f"{today()}-handover-v{version}.md"
    return page.read_text() if version and page.is_file() else ""


# -- the store page and the launch

def page_gaps(project: Path) -> list[str]:
    from . import store_page
    return store_page.gaps(project)


def page_start(project: Path) -> str:
    from . import store_page
    return str(store_page.start(project, RunLog(project, "store-page-" + today())))


def page_check(project: Path, tree: str) -> list[str]:
    from . import store_page
    return store_page.check(project, Path(tree), RunLog(project, "store-page-" + today()))


def page_land(project: Path, tree: str, order: dict | None) -> str:
    from . import store_page
    return store_page.land(project, Path(tree), order, RunLog(project, "store-page-" + today()))


def pictures(project: Path) -> dict:
    from . import store_page
    return store_page.refresh(project, RunLog(project, "store-page-" + today()))


def look_at_pictures(project: Path) -> list[str]:
    from . import store_page
    return store_page.look(project)


def publish_page(project: Path) -> dict:
    from . import store_page
    return store_page.publish(project, RunLog(project, "store-page-" + today()))


def to_users(project: Path, send: bool = False) -> dict:
    """The owner's recorded rules for production. Without `send` it only says what they decide."""
    from . import autopromote
    got = autopromote.run(project, yes=send, log=RunLog(project, "launch-" + today()))
    due = got.get("status") == "DRY-RUN"
    sent = send and got.get("status") not in ("not-provisioned", "nothing-to-promote", "already-promoted",
                                              "held", "refused", "ERROR", "DRY-RUN")
    why = got.get("error") or f"v{got.get('version')} {'sent to users' if sent else 'may go to users'}"
    if got.get("status") == "not-provisioned":  # the weekly rule is what decides then
        why = str(why).split("weekly rule: ", 1)[-1].split("; critical fix: ")[0]
    if sent and got.get("review_pending"):
        why += "; Play holds the review: send it in Play Console, Publishing overview"
    elif sent and got.get("managed_publishing"):
        why += "; managed publishing is on: press Publish in Play Console"
    return {"due": due, "sent": sent, "why": str(why), "status": str(got.get("status") or ""),
            "hand": bool(sent and (got.get("review_pending") or got.get("managed_publishing")))}


def after_launch(project: Path, told: str = "") -> dict:
    from . import launch
    return launch.told(project, told) if told else launch.check(project)


# -- close

def tidy(project: Path) -> dict:
    """The owner's checkout catches up; a silent, starved or failing app opens an issue."""
    from . import alarm, checkout
    said: list[str] = []
    moved = checkout.sync(project)
    bad = alarm.check(project, said.append)
    return {"checkout": moved, "alarms": [x.split("ALARM:", 1)[1].strip() for x in said if "ALARM:" in x] if bad else []}


def report(project: Path, run_id: str, title: str, text: str, mailed: bool) -> str:
    """Keep the run's report beside its log and mail it to the owner. Returns what happened."""
    from . import mail
    page = pipeline_dir(project) / "runs" / f"{today()}-report-{run_id}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(text + "\n")
    if not mailed:
        return f"report: {page}"
    try:
        got = mail.send(mail.load_config(), title, text)
        return f"report: {page} (mail: {got.get('status')})"
    except Exception as exc:  # a report that could not be mailed is still written
        return f"report: {page} (not mailed: {str(exc)[:160]})"


def night_mail(project: Path) -> str:
    """The night's last word: decisions still waiting for the owner, and once a week the page
    about every app (whichever app's night comes first sends it)."""
    from . import digest
    from .report import projects
    waiting, week = mail_waiting(project), digest.send(projects())
    return f"mail: {waiting.get('status')}; weekly page: {week.get('status')}"


def ask_owner(project: Path, title: str, question: str, why: str) -> str:
    """Put one question in the owner's inbox and send it. Returns what happened."""
    from . import mail
    got = mail.add_proposal(project, title=title, question=question, why=why)
    if not got["ok"]:
        return str(got["why"])
    sent = mail_waiting(project)
    return f"{sent['status']} {sent.get('why') or ''}".strip()


# -- the owner

def order(project: Path, words: str, wanted: dict) -> str:
    from . import orders
    return orders.apply(project, words, wanted)


def mail_waiting(project: Path) -> dict:
    """Mail the owner every decision not mailed yet. Never fails the work around it."""
    from . import mail
    try:
        return mail.send_pending(project, quiet=True)
    except Exception as exc:
        return {"status": "error", "why": str(exc)}


# -- health

def health(project: Path) -> dict:
    """{ill, text, shell: [...], browser: [...]}: what is broken, and who can fix it."""
    from . import asks, doctor
    report = doctor.run_doctor(project, _log(project, "doctor"))
    flags = state_of(project).get("upgrades") or (
        load_json(pipeline_dir(project) / "research.json", {}) or {}).get("upgrades") or []
    rows = asks.review_project(project, flags=asks.resolve_collector_flags(project, flags))
    can = [r for r in rows if r["verdict"] in ("agent", "mixed")]
    hands = ("browser", "desktop-use")
    return {"ill": [f"{b['requirement']}"[:160] for r in report.values()
                    if r["status"] == "blocked" for b in r["blocked"]],
            "text": asks.render(rows),
            "shell": [r["title"] for r in can if r.get("tool") not in hands],
            "browser": [{"title": r["title"], "steps": list(r.get("steps") or []),
                         "owner": list(r.get("owner_input") or [])}
                        for r in can if r.get("tool") in hands]}


def not_asked_lately(project: Path, titles: list[str], days: int = 7) -> list[str]:
    """Browser work is put to the orchestrator once a week per item, not on every run."""
    path = pipeline_dir(project) / "graph" / "browser-asked.json"
    asked, now = load_json(path, {}) or {}, datetime.now()
    due = [t for t in titles if t not in asked
           or now - datetime.fromisoformat(asked[t]) > timedelta(days=days)]
    save_json(path, {**{t: asked[t] for t in titles if t in asked},
                     **{t: now.isoformat(timespec="seconds") for t in due}})
    return due


# -- looking back (team/learn.py)

def noticed(project: Path, words: str) -> str:
    """A fault of the app nobody had written down: it joins the last run's note, which the planner reads."""
    from .graph import NOTICED
    state = state_of(project)
    if not state.get("runs"):
        return "no run to write it on"
    last = state["runs"][-1]
    last["note"] = f"{last.get('note') or ''} | {NOTICED} {words[:300]}"
    save_state(project, state)
    return "noted for the planner"


def team_copy(project: Path, folder: str, run_id: str) -> list[str]:
    from . import learn
    tree, base = learn.copy(Path(folder), run_id)
    return [str(tree), base]


def team_diff(project: Path, tree: str, base: str) -> str:
    from . import learn
    return learn.diff(Path(tree), base)


def team_loosened(project: Path, tree: str, base: str) -> str:
    from . import learn
    return learn.loosened(Path(tree), base)


def team_tests(project: Path, tree: str) -> list[str]:
    from . import learn
    return learn.run_tests(Path(tree))


def team_merge(project: Path, tree: str, title: str, why: str) -> str:
    from . import learn
    return learn.merge(Path(tree), title, why)


def team_leave(project: Path, tree: str, keep: bool) -> str:
    from . import learn
    return learn.leave(Path(tree), keep)


def main() -> None:
    """`python -m team.work <job> <answer file>`, arguments as JSON on stdin (`Ops.do`)."""
    import sys
    name, out = sys.argv[1:3]
    try:
        args = json.load(sys.stdin)
        answer = {"ok": globals()[name](Path(args[0]), *args[1:])}
    except (Exception, SystemExit) as exc:
        import traceback
        traceback.print_exc()
        answer = {"error": str(exc) or type(exc).__name__}
    Path(out).write_text(json.dumps(answer))


if __name__ == "__main__":
    main()
