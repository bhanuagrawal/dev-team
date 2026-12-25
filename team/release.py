"""Give a verified change a version, put it on main, and wait until testers have it."""
from __future__ import annotations

from pathlib import Path

from . import shipper, verify
from .core import RunLog, git, profile_of, save_state, state_of, today


def release(project: Path, worktree: Path, task: dict, candidate: str = "", note: str = "") -> dict:
    """{delivered, version, commit, error}. `candidate` is the yes or no of the AI that made the
    change; empty records no call. Everything that can refuse does so before the version moves."""
    log, worktree = RunLog(project, "release-" + today()), Path(worktree).resolve()

    def refuse(gate: str, why: str, version: str = "") -> dict:
        log(f"release: BLOCKED — {gate}: {why}")
        return {"delivered": False, "version": version, "error": f"{gate}: {why}", "ci": {}}

    # One undelivered version at a time: a red build would otherwise pile up tags nobody can install.
    if pending := shipper.pending_delivery(project, log):
        return {**refuse("not delivered yet", f"v{pending.get('version')} is on main but testers do not have "
                         f"it ({pending.get('reason')}). Fix that and re-run its CI run "
                         "(`gh run rerun <id> --failed`) first", str(pending.get("version") or "")),
                "blocked_by": "pending_delivery"}
    latest = shipper.remote_latest_version(project)
    if latest is None:
        raise SystemExit("no v* tags on origin; cannot compute the next version")
    main = profile_of(project)["main_branch"]
    mine = git(["rev-parse", "HEAD^{tree}"], cwd=worktree).stdout.strip()
    theirs = git(["rev-parse", f"origin/{main}^{{tree}}"], cwd=project).stdout.strip()
    # Asked twice, or nothing of the app changed. Uncommitted work is still to be released.
    if mine and mine == theirs and not git(["status", "--porcelain"], cwd=worktree).stdout.strip():
        return {"delivered": True, "already_shipped": True, "version": ".".join(map(str, latest)),
                "note": "main already holds exactly this tree"}

    state = state_of(project)
    name, why = shipper.next_version_name(project, rc=candidate == "yes")
    floor, floor_note = shipper.play_max_version_code(project)
    code = shipper.next_version_code(state, floor)
    log(f"version {name} (code {code}): {why}; {floor_note}")
    log(f"release candidate: {candidate or 'not called; `devteam rc` records it'}")
    if why_not := verify.release_blocker(state, worktree):
        return refuse("verify gate", why_not, name)
    if base := verify.base_of(worktree) or f"origin/{main}":
        ok, said = verify.flow_gate(project, worktree, task, verify.changed_files(worktree, base))
        if not ok:
            return refuse("ux-flow gate", said, name)
    ok, said = shipper.whatsnew_gate(project, task, root=worktree, log=log)
    if not ok:
        return refuse("release note gate", said, name)

    name = shipper.bump_version_file(worktree, name, log, floor_code=floor, code=code)
    shipper.write_whatsnew(worktree, task, log)
    shipper.write_tester_notes(worktree, task, name, code=code, log=log)
    if candidate:
        state.setdefault("release_candidates", []).append({
            "version": name, "rc": candidate == "yes", "note": note or why, "why": note or why,
            "date": today(), "by": "agent", "stage": "release", "code": code})
    state["last_version_code"] = code
    save_state(project, state)
    return shipper.push_and_deliver(project, worktree, task, name, log, code=code)
