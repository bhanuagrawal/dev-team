"""What a run leaves behind: its record, the handover text, and the release-candidate call.

`record` is the only writer of `runs` and `shipped`; the handover it prints is also kept under
`.pipeline/runs/`, because the message that carried it is gone a week later.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import goals, scan, scribe, shipper
from .core import now_iso, pipeline_dir, profile_of, save_state, state_of, today


def _refreshed_play_store_flags(project: Path, flags: list) -> list:
    """Re-read the Play-readiness flags against the tree as it is NOW.

    The upgrade list is a snapshot taken at plan time, but `record` prints it
    after the run's change has landed — so a run that resolves the very blocker
    the snapshot named would otherwise hand the owner the same chore back, one
    minute after fixing it (seen 2026-11-02: a shipped QUERY_ALL_PACKAGES removal
    still told the owner to "resolve the Google Play Store readiness blockers").
    An upgrade is a hypothesis; before it is relayed as work, the cheap
    deterministic collector is re-run and the play-store flags are recomputed.
    Best-effort by design: an audit that errors leaves the snapshot untouched,
    because a broken audit must never erase an owner-facing flag.
    """
    from . import asks as asks_mod
    flags = asks_mod.resolve_collector_flags(Path(project), flags)
    # `resolve_collector_flags` has already re-read the Play collector, so the
    # list is current whether or not a play-store flag survived it. Returning
    # None on the play-store branch dropped the ENTIRE agent-flags block exactly
    # when the owner most needed it (2026-11-08: a shipped run printed nothing
    # while three flags were open).
    return flags


def _print_ask_review(title: str, how: str, profile: dict, tools: dict) -> str:
    """The deterministic tool verdict for ONE ask, on one indented line.

    Printed under every owner ask and every agent flag: an implementation chore
    dressed as an owner ask must never reach the owner as a chore. Returns the
    verdict so the block can count how many are actually agent work.
    """
    from . import asks as asks_mod

    row = asks_mod.review(title, how, profile=profile, tools=tools)
    if row["verdict"] == "owner":
        print(f"    agent-tool: none — {row['why']}")
        return "owner"
    where = row["tool_label"]
    state = ("available" if row["available"] else row["evidence"])
    print(f"    agent-tool: {where} CAN do this ({state})")
    if row["steps"]:
        import textwrap
        plan = " → ".join(row["steps"])
        print("      plan: " + "\n            ".join(
            textwrap.wrap(plan, width=100)))
    if row["owner_input"]:
        for note in row["owner_input"]:
            print(f"      owner supplies: {note}")
    else:
        print("      owner supplies: nothing — the agent can do this end to end")
    return row["verdict"]


def _print_ask_review_tail(verdicts: list[str]) -> None:
    agentish = sum(1 for v in verdicts if v in ("agent", "mixed"))
    if agentish:
        print(f"  ({agentish} of these are AGENT WORK, not owner chores — "
              "do them; `devteam asks <project>` prints the tool plan)")


def _project_upgrades(project: Path) -> list[dict]:
    """The agent flags this project currently carries — state first, then the
    research file, with the store-readiness ones refreshed from live checks so a
    banner never quotes a blocker the project already cleared."""
    state = state_of(project)
    flags = state.get("upgrades", [])
    if not flags:
        try:
            flags = json.loads((Path(project) / ".pipeline" / "research.json")
                               .read_text()).get("upgrades", [])
        except Exception:
            flags = []
    return _refreshed_play_store_flags(Path(project), flags)


def print_agent_flags(project: Path) -> None:
    flags = _project_upgrades(project)
    if not flags:
        return
    from . import asks as asks_mod
    profile, tools = profile_of(project), asks_mod.probe_tools()
    print("--- AGENT FLAGS (upgrades surfaced by research — quote these in the run banner) ---")
    verdicts = []
    for u in flags:
        print(f"  · {u.get('title', '?')} — {u.get('benefit', '?')}")
        print(f"    how: {u.get('how', '?')}")
        verdicts.append(_print_ask_review(u.get("title", ""), u.get("how", ""),
                                          profile, tools))
    _print_ask_review_tail(verdicts)


def print_owner_asks(project: Path) -> None:
    """Questions ONLY the owner can answer, printed by code on EVERY record.

    A run that ships is still a run that must ask: if the app has no long-term
    goal, the banner carries the ask for that one sentence instead of quietly
    shipping a goal-less build. `adapt`/`doctor` print the same ask at the start —
    this is the copy the run REPORT must contain, so the question cannot be
    buried in step-0 output."""
    asks = goals.owner_asks(profile_of(project), state_of(project), project.name)
    if not asks:
        return
    from . import asks as asks_mod
    profile, tools = profile_of(project), asks_mod.probe_tools()
    print("--- OWNER ASKS (only the owner can answer these — "
          "quote this block in the run banner) ---")
    verdicts = []
    for a in asks:
        print(f"  ? {a['what']}")
        if a.get("how"):
            print(f"    how: {a['how']}")
        verdicts.append(_print_ask_review(a["what"], a.get("how") or "", profile, tools))
    _print_ask_review_tail(verdicts)


def latest_shipped_version(state: dict) -> str:
    """The version this project last delivered, from the ledger (authoritative —
    the local checkout may lag origin/main by many commits)."""
    rows = state.get("shipped") or []
    if rows:
        v = str(rows[-1].get("version") or "")
        if v and v != "?":
            return v
    return str((state.get("last_run") or {}).get("version") or "")


def rc_verdict(state: dict, version: str) -> dict | None:
    """The release-candidate CALL recorded for `version` — newest wins, so a later
    call (an owner override) supersedes an earlier one. None until someone
    records one."""
    for e in reversed(state.get("release_candidates") or []):
        if str(e.get("version") or "") == str(version):
            return e
    return None


def _prev_shipped_entry(state: dict, version: str) -> dict | None:
    """The most recent shipped ledger entry OTHER than `version`, newest first.

    Used only to detect a release note that repeats the previous release
    verbatim — the case a curated note silently freezes into."""
    for entry in reversed(state.get("shipped") or []):
        if str(entry.get("version")) != str(version):
            return entry
    return None


def _handover_text(project: Path, task: dict, version: str, commit: str = "") -> str:
    """The owner-facing handover for a shipped build — one block, two audiences kept apart.

    THE SPLIT MATTERS. `what's new` is the ONLY part a user sees: it is public, it is
    length-capped by the store (`whatsnew_max_chars`), and it must never carry internal
    vocabulary (file paths, "release candidate", pipeline labels). The checklist and the
    release-candidate call are for the OWNER and are not shipped anywhere, so they are
    not squeezed into that cap — a store note that tried to be a test plan would either
    overflow the limit or leak internals to users (both have already happened here).

    The CALL IS NOT COMPUTED HERE (owner directive 2026-10-24: *"let llm decide this,
    ask this to llm only which made the changes, that's it, no eval nothing"*): when no
    call is recorded the block asks the question and prints the one command that records
    the answer. Nothing acts on the verdict — promotion stays the owner's manual step.
    """
    profile = profile_of(project)
    state = state_of(project)
    out: list[str] = []

    def line(text: str = "") -> None:
        out.append(text)

    line(f"--- RELEASE HANDOVER (v{version} → internal testing — quote this block) ---")
    wf_rel = profile.get("whatsnew_file")
    if wf_rel:
        cap = shipper.whatsnew_max_chars(profile)
        note = shipper.whatsnew_read(project, commit).rstrip("\n")
        if profile.get("whatsnew_curated"):
            source = (f"owner-curated in {wf_rel} — the pipeline reads it and only "
                      "writes a per-release `whatsnew` the task spec supplies")
        elif isinstance(task, dict) and (task.get("whatsnew") or "").strip():
            source = f"written by the orchestrator into {wf_rel}"
        else:
            source = f"pipeline-generated into {wf_rel}"
        line(f"  STORE NOTE — public, {len(note) if note else 0}/{cap} chars ({source}).")
        line("  This is the only part users see; keep it user-facing.")
        if not note:
            line(f"    NO note found at {wf_rel} — the store would show nothing for this release")
        else:
            for ln in note.splitlines():
                line(f"    {ln}")
            prev = _prev_shipped_entry(state, version)
            if profile.get("whatsnew_curated") and prev:
                prev_note = (shipper.whatsnew_read(project, prev.get("commit") or "")
                             or "").rstrip("\n")
                if prev_note and prev_note == note:
                    line(f"    ⚠ STALE: identical to v{prev.get('version')}'s note — this is the "
                         "defect that once let dozens of releases share one note. `verify` and "
                         "`release` now REFUSE a repeated note, so a new build cannot ship one: "
                         "put this release's line in the task spec's `whatsnew` (or edit "
                         f"{wf_rel}) before releasing.")

    tnotes_path = Path(project) / "distribution" / "tester-notes.md"
    if tnotes_path.exists():
        line("  TESTER NOTES (Firebase App Distribution) — detailed change for QA/testers:")
        line(f"    distribution/tester-notes.md ({len(tnotes_path.read_text())} chars)")

    areas = shipper.whatsnew_test_areas(task)
    claim = ((task.get("surface", {}) or {}).get("label") or "").strip()
    if not claim:
        claim = re.split(r"(?<=[.!?])\s", (task.get("reason") or "").strip())[0]
    if len(claim) > 200:
        claim = claim[:200].rsplit(" ", 1)[0].rstrip(" ,;") + " …"
    line("  YOUR CHECKLIST — owner only, never shipped, not bound by the store's cap.")
    if claim:
        line(f"    confirm: {claim}")
    # A checklist that tells the owner to "walk" a Gradle file is noise. If every
    # changed path is test/build plumbing, no user-facing surface moved and the
    # honest instruction is to say so.
    plumbing = ("test", "build.gradle", "libs.versions.toml", "gradle.properties",
                "screenshottest", "androidunittest", "androidinstrumentedtest",
                ".md", ".json", ".toml", "docs/", ".yml", ".yaml")
    user_areas = [a for a in areas if not any(k in a.lower() for k in plumbing)]
    if user_areas:
        line("    walk: " + ", ".join(user_areas))
    elif areas:
        line("    no user-facing surface changed (tests/build plumbing only) — "
             "nothing new to walk by hand")
    if user_areas:
        line(f"    how: update the app from internal testing (v{version}) and walk the surfaces "
             "above; a defect you find becomes the next cycle's queue head.")
    else:
        line(f"    how: install v{version} from internal testing only if you want a smoke test; "
             "nothing in this build is supposed to look different to a user.")
    if not areas and not claim:
        line("    (no targets or claim recorded for this run yet — if this build's run is "
             f"not recorded, run `devteam record <project> --result shipped --version "
             f"{version} --task-spec .pipeline/tasks/<id>.json` first, then reprint with "
             f"`devteam rc <project> --version {version} --yes|--no --note \"...\"`; the "
             "checklist then names the change that actually shipped)")

    verdict = rc_verdict(state, version)
    if verdict:
        who = "your override" if verdict.get("by") == "owner" else "the agent that made the change"
        line(f"  RELEASE CANDIDATE?  {'YES ✅' if verdict.get('rc') else 'NO'} — "
             f"{verdict.get('why') or verdict.get('note') or ''}  [{who}]")
    else:
        line("  RELEASE CANDIDATE?  NOT CALLED YET — the LLM that made the change decides.")
        line('    ask it: "you made these changes — does this build stand on its own in front '
             'of users, yes or no?"')
        line(f"    then: python3 cli.py rc {project.name} --version {version} "
             '--yes|--no --note "<its one line>"')
        line("    (recording the call reprints this handover with the verdict filled in)")
    return "\n".join(out)


def _task_for_version(state: dict, project: Path, version: str) -> dict:
    """The task spec behind a shipped version, so the handover can name its claim.

    The ledger's `runs[].version → task_id` is the ONLY honest link between a
    version and the change that shipped it, so an unmatched version returns {}
    rather than borrowing the newest run's spec: on 2026-11-04 `rc` was called for
    a build whose run had not been recorded yet, the fallback picked the previous
    release's task, and the owner's checklist asked them to "confirm" a feature
    that build did not contain. A missing spec degrades the handover to an
    explicit instruction; it never aborts the command that was asked to print it.
    """
    def _load(task_id: str) -> dict:
        for cand in (Path(".pipeline/tasks") / f"{task_id}.json",
                     project / ".pipeline/tasks" / f"{task_id}.json"):
            try:
                if cand.is_file():
                    return json.loads(cand.read_text())
            except Exception:
                continue
        return {}

    for run in reversed(state.get("runs", [])):
        if str(run.get("version") or "") == version and run.get("task_id"):
            task = _load(run["task_id"])
            if task:
                return task
    return {}


def print_release_handover(project: Path, task: dict, version: str,
                           commit: str = "") -> None:
    """Print the handover and keep a copy beside the run log.

    The chat message is ephemeral; a handover a week later is what the owner opens
    before deciding whether to promote. Same text, so it cannot say two things.
    """
    text = _handover_text(project, task, version, commit)
    print(text)
    try:
        out = project / ".pipeline/runs" / f"{today()}-handover-v{version}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n")
    except Exception:
        pass


def print_asset_handover(project: Path, task: dict, version: str,
                         commit: str = "") -> None:
    """The handover for a run that shipped an ARTEFACT, not a build.

    A store-listing refresh, a design export or a brand asset lands on main and
    needs no version bump: there is no new APK, so there is no new store note and
    no release-candidate call to make. `record` used to print the previous
    release's note and RC verdict in that case (they are read from the ledger),
    which claims a build the owner never received — the one thing a handover
    exists to prevent. Say what actually shipped, and point at the release that
    will carry it.
    """
    label = (task.get("surface") or {}).get("label") or task.get("id") or "?"
    targets = [str(t) for t in (task.get("surface") or {}).get("targets") or [] if t]
    lines = [
        "--- ARTEFACT SHIP (no new app build) ---",
        f"  SHIPPED:  {label}",
        f"  ref:      main @ {commit[:8] or 'unrecorded'}"
        + (f"  (described build: v{version})" if version else ""),
    ]
    if targets:
        lines.append("  files:    " + ", ".join(targets[:6]))
    lines += [
        "  NO STORE NOTE and NO RELEASE-CANDIDATE CALL: nothing in the app changed, so "
        "there is no new build to judge or to describe on Play.",
        f"  the build on internal testing stays v{version or '?'} — this artefact "
        "describes or decorates that build, it does not replace it.",
    ]
    text = "\n".join(lines)
    print(text)
    try:
        out = project / ".pipeline/runs" / f"{today()}-artefact-v{version or '?'}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n")
    except Exception:
        pass


def print_page(project: Path, note: str = "", file=None,
               published: dict | None = None) -> None:
    """Print where the plan lives — after EVERY change and on EVERY run.

    Two lines, because there are two copies of the same plan:
      goal page:   file://…/.pipeline/goals.html      (this machine, click to open)
      shared plan: https://<owner>.github.io/<repo>/goals.html  (the hosted copy)
    The GitHub line is only printed when it is TRUE (mirror committed, unchanged,
    on origin) — never a guessed URL. `published` is the result of a publish()
    that just ran; without it we check the local refs (no network).
    """
    from . import publish as publish_mod, tree as tree_mod
    dest = pipeline_dir(project) / "goals.html"
    if dest.exists():
        line = f"goal page:  {tree_mod.url(project)}"
        if note:
            line += f"   ({note})"
    else:
        line = f"goal page:  not built yet — python3 cli.py tree {project.name}"
    lines = [line]
    res = published or {}
    if res and not res.get("url"):
        why = str(res.get("why") or "unknown reason")
        lines.append(f"shared plan: pushed, not live yet — {why}"
                     if res.get("pushed")
                     else f"shared plan: NOT pushed — {why}")
    else:
        shared, why = publish_mod.published_url(project)
        lines.append(f"shared plan: {shared}" if shared
                     else f"shared plan: not published yet — {why}")
    print("\n".join(lines), file=file or sys.stdout)


def _print_report_url(project: Path) -> None:
    """Name the report page after a ledger change — the page itself was already
    rebuilt by `save_state`, which every ledger writer goes through.

    Never fatal: the page is a view of the ledger, and a view that cannot name its
    own URL must not fail the thing it describes.
    """
    try:
        port = 8788
        urls = _site_urls(port)
        tail = next((u for u in urls if "ts.net" in u), urls[0] if urls else "")
        print(f"report:     {tail}   ({project.name} updated)")
    except Exception:
        pass


def _site_urls(port: int) -> list[str]:
    """The URLs this page answers on: loopback, the tailnet IP, and MagicDNS."""
    urls = [f"http://127.0.0.1:{port}/"]
    try:
        from .core import run
        r = run(["tailscale", "status", "--json"], None, timeout=20)
        import json as _json
        me = _json.loads(r.stdout or "{}").get("Self") or {}
        dns = str(me.get("DNSName") or "").rstrip(".")
        ips = [str(i) for i in (me.get("TailscaleIPs") or []) if ":" not in str(i)]
        if ips:
            urls.append(f"http://{ips[0]}:{port}/")
        if dns:
            urls.append(f"http://{dns}:{port}/")
    except Exception:
        pass
    return urls


def _refresh_coverage_signal(project: Path) -> None:
    """Re-measure coverage against the SHIPPED tree at the end of a released run.

    A release CHANGES the tree, and the stored signal is what `status`, `doctor`
    and the report page read until the next plan re-collects it. Shipping a run
    that reached 100% and then telling the owner "unit 86%, below floor" is a
    reading of work that no longer exists (seen 2026-11-07: the release added the
    test that closed the gap and every report kept the pre-release number).
    Best-effort by design: the origin tree may be unreachable offline, and a
    stale number must never fail a run.
    """
    try:
        from . import coverage as coverage_mod, scan as scan_mod
        from .core import profile_of

        sig = coverage_mod.collect(scan_mod.origin_tree(project), profile_of(project))
        f = project / ".pipeline" / "research.json"
        data = json.loads(f.read_text())
        data.setdefault("signals", {})["coverage"] = sig
        data["coverage_refreshed_at"] = now_iso()
        f.write_text(json.dumps(data, indent=2) + "\n")
        print("coverage: " + coverage_mod.summary_line(sig))
    except Exception as e:  # never fail a record over a report line
        print(f"coverage: refresh skipped ({e})")


def call_candidate(project: Path, yes: bool, version: str = "", note: str = "",
                   owner: bool = False, critical: bool = False) -> None:
    """Record the release-candidate call for a shipped version.

    The call belongs to the LLM that MADE the change (owner directive
    2026-10-24, second pass: *"let llm decide this, ask this to llm only which
    made the changes, that's it, no eval nothing"*) — no rule computes it, no
    scoring, no validation of the answer. This command is only the pen: the agent
    (or the owner, with --owner) states yes/no and one line of why.

    Asked of the orchestrator's coding session — the agent that wrote the code
    — because it is the one that knows whether the work it did is a complete
    thing a user could receive; if that session is closed, the orchestrating LLM
    answers, having seen the diff and the run's report."""
    if critical and not yes:
        raise SystemExit("--critical only applies to --yes — a --no call stays a veto")
    state = state_of(project)
    version = str(version or latest_shipped_version(state))
    if not version:
        raise SystemExit("no shipped version to answer for — pass --version <ver>")
    by = "owner" if owner else "agent"
    if yes and by != "owner":
        # Owner rule 2026-12-01: "yes, but the core action was not walked" is not a
        # call an agent may make. One app's v1.0.54 was called a candidate with
        # "not walked: share" in its note and went to production review anyway.
        from . import core_walk
        unproven = core_walk.release_refusal(project, version)
        if unproven:
            raise SystemExit(
                f"refused: {unproven}. Walk the core journeys on this build "
                f"(`devteam ux-flow {project.name}`) and call again, or record "
                f"`devteam rc {project.name} --version {version} --no --note \"…\"`; "
                "the owner may still call it with --owner")
    entry = {"version": version, "rc": yes, "note": note,
             "why": note, "date": today(), "by": by}
    if critical:
        # The marker is the owner's critical-fix ask carried into the launch —
        # never inferred from a commit message. A later rc call without it
        # clears it (a later call wins); an rc --no stays a veto.
        entry["critical"] = True
    state.setdefault("release_candidates", []).append(entry)
    save_state(project, state)
    _print_report_url(project)
    verdict = "a RELEASE CANDIDATE (✅)" if entry["rc"] else "NOT a release candidate"
    print(f"recorded ({by}): v{version} is {verdict}"
          + (f" — {entry['note']}" if entry["note"] else "")
          + ("; CRITICAL FIX — eligible for production before the 7-day wait"
             if critical else ""))
    # Reprint the COMPLETE handover: the block `record` printed said "NOT CALLED YET",
    # and the owner must never be handed a stale verdict beside a fresh one.
    print()
    task = _task_for_version(state, project, version)
    if not task:
        print("note: no recorded run names this version yet, so the checklist below cannot "
              "name the change that shipped. Record the run first (`devteam record <project> "
              f"--result shipped --version {version} --task-spec .pipeline/tasks/<id>.json`) "
              "and call rc again for the full handover.")
    print_release_handover(project, task, version)
    prev = [v for v in reversed(state["release_candidates"][:-1])
            if str(v.get("version") or "") == version]
    if prev and bool(prev[-1].get("rc")) != entry["rc"]:
        print(f"  (this replaces an earlier call on v{version}: "
              f"{'YES' if prev[-1].get('rc') else 'NO'} by {prev[-1].get('by')})")
    print_page(project, "refreshed by this call")


def record(project: Path, result: str, task: dict, note: str = "", version: str = "",
           commit: str = "", task_id: str = "") -> None:
    """Write what a run did: its row, one ledger row per delivered target, the pages, the
    handover, and the clean-up of its work folder. Recording twice updates, never repeats."""
    task_id = task_id or str(task.get("id") or "?")
    state = state_of(project)
    # Read BEFORE this record appends its rows: the version the project had already
    # delivered is what tells a new BUILD from an ASSET-ONLY ship (see below).
    prev_version = latest_shipped_version(state)
    entry = {"date": today(), "task_id": task_id,
             "result": result, "note": note,
             "finished": now_iso()}
    if result == "shipped":
        entry["version"] = version
    runs = state.setdefault("runs", [])
    # Recording the same delivery twice (a retried command, a repair after the
    # ledger missed it) must UPDATE the run, never append a phantom second one.
    same_run = next(
        (r for r in runs
         if r.get("task_id") == entry["task_id"]
         and str(r.get("version") or "") == str(entry.get("version") or "")
         and r.get("result") == entry["result"]),
        None,
    )
    if same_run is not None:
        same_run.update(entry)
        entry = same_run
    else:
        runs.append(entry)
    if result == "shipped":
        label = task.get("surface", {}).get("label", task_id)
        targets = task.get("surface", {}).get("targets", [])
        # Attribute the delivery to the milestone the queue entry named, so the
        # goal tree can show WHICH goal each shipped version advanced. The spec
        # carries the branch (written at pick time); the label lookup is only the
        # fallback for specs picked before the tag existed.
        adv = str(task.get("advances") or "")
        if not adv:
            for q in state.get("queue", []):
                if (q.get("label") or "") == label:
                    adv = str(q.get("advances") or "")
                    break
        # One ledger row per (target, version): a later release that re-touches a
        # path must still record itself, or the delivery is invisible — the
        # queue entry cannot be recognised as delivered, `status` names the
        # previous version, and the next plan review re-queues shipped work
        # (seen 2026-11-01: v1.0.24 wrote no rows because v1.0.23 had already
        # shipped the same ui/screens + feature/summary + commonTest targets).
        version_key = str(version or "?")
        # Dedupe is per (target, version) so a concurrent run cannot write twice.
        # With no version there is nothing to dedupe ON: two different doc tasks
        # that share a path collapsed into one row, and the second delivery
        # vanished from the ledger (seen 2026-11-10: the design copy-fix task
        # wrote no rows because the redesign had used the same "?" version).
        already = ({(s.get("target"), str(s.get("version") or ""))
                    for s in state.get("shipped", [])}
                   if version_key not in ("", "?") else set())
        # ONE run may carry several queue entries (pick clubs a thin head with
        # same-milestone followers). Every delivered entry must land in the
        # ledger under ITS OWN label, or `already_delivered` cannot recognise it
        # and the next pick serves the same work again — the run would be paid
        # for twice.
        rows = [{"label": label, "targets": targets, "advances": adv}]
        for c in (task.get("closes") or []):
            if not isinstance(c, dict):
                continue
            c_adv = str(c.get("advances") or adv or "")
            rows.append({"label": str(c.get("label") or label),
                         "targets": [t for t in (c.get("targets") or []) if t],
                         "advances": c_adv})
        from . import evidence as evidence_mod
        for row in rows:
            for t in row["targets"]:
                # A RELEASE'S COMMIT IS USUALLY THE BUMP, and a bump touches one
                # file: name the commit that actually carried this target, or the
                # evidence check calls the delivery a rumour (2026-11-22).
                row_commit = evidence_mod.commit_for_target(project, commit, t)
                if (t, version_key) in already:
                    # A retried record may repair the commit a previous run
                    # stored; it never appends a second row for the release.
                    for s in state.get("shipped", []):
                        if s.get("target") == t and str(s.get("version") or "") == version_key:
                            if row_commit and not evidence_mod.touched(
                                    evidence_mod.commit_files(project, s.get("commit") or ""), t):
                                s["commit"] = row_commit
                    continue
                state.setdefault("shipped", []).append({
                    "target": t, "label": row["label"], "version": version or "?",
                    "version_code": state.get("last_version_code"),
                    "commit": row_commit, "date": today(),
                    "task_id": task_id,
                    "advances": row["advances"]})
        state["last_success_date"] = today()
        state["last_run"] = {**entry, "pushed_sha": commit}
    elif result in ("failed", "blocked") :
        state["last_run"] = entry
    state["remaining"] = [
        {k: t[k] for k in ("label", "paths", "risk") if k in t}
        for t in scan.scan_surfaces(project) if t["status"] == "unanimated"]
    save_state(project, state)
    if result == "shipped":
        # The tree just changed: re-measure before anything reads the old number.
        _refresh_coverage_signal(project)
    scribe.update(project)
    print(f"recorded: {entry['result']} {entry['task_id']}")
    _print_report_url(project)
    # A shipped run recorded WITHOUT its task-spec writes no shipped-ledger rows,
    # so the queue entry it delivered cannot later be recognised as delivered
    # (lesson 2026-10-18: exactly this let a delivered entry stay at the head of
    # the plan). Never silent — the orchestrator sees it where it happens.
    if result == "shipped" and not (task.get("surface", {}) or {}).get("targets"):
        print("WARNING: shipped recorded with no task-spec targets — no shipped-ledger "
              "rows written; pass --task-spec .pipeline/tasks/<id>.json so the queue "
              "entry is marked delivered")
    # Where this release sits in the goal tree — computed from data, no LLM.
    line = goals.report_line(profile_of(project), state, task)
    if line:
        print(line)
    # The orchestrator relays the research agents' flags mechanically —
    # code prints them here on EVERY record; the run banner quotes this block.
    print_agent_flags(project)
    # …and the owner's own open questions (no long-term goal yet) are printed on
    # EVERY record too: a shipped build must not swallow the ask.
    print_owner_asks(project)
    # A shipped run also hands the owner the BUILD itself: the note Play will
    # show, what to walk by hand, and the release-candidate call (asked of the
    # LLM that made the change — see SKILL 10d). Same rule as the blocks above:
    # code prints it, the banner quotes it.
    if result == "shipped":
        asset_only = bool(version) and version == prev_version
        if asset_only:
            print_asset_handover(project, task, version, str(commit))
        else:
            print_release_handover(project, task,
                                  str(version or latest_shipped_version(state)),
                                  str(commit))
        # The icon chain is a state machine with a `released` step; only a shipped
        # record knows a release happened, so this is where the step advances.
        # An artefact-only ship released nothing: the icon or the frames it wrote
        # go out with a build that has not been cut yet.
        if not asset_only:
            try:
                from . import brand_change

                brand_change.mark_released(project, str(version), str(commit))
            except Exception:
                pass
    block = goals.review_block(state_of(project))
    if block:
        print("\n" + block)
    # THE MOMENT THE OWNER ASKED ABOUT (2026-11-09): the last task of a branch has
    # just shipped, so "all tasks done" is now on the table. Print whether the
    # branch's own measures are backed — a built branch with no evidence is a GAP,
    # and that gap is what the next run builds, not the next feature.
    try:
        from . import closure

        mid = str(task.get("advances") or "")
        rows = closure.audit(project, node_id=mid) if mid else []
        done_rows = [r for r in rows if r["built"]]
        if done_rows:
            print("\n" + closure.format_audit(done_rows))
            # A GAP closes only when somebody RECORDS a verdict, and the block
            # above names the gap but not the verb. On 2026-11-10 a shipped proof
            # task left its branch reading "no evidence" until the orchestrator
            # went looking for `goal verdict` — so name the command here, for the
            # branch this run just advanced.
            for row in done_rows:
                if row["complete"]:
                    continue
                print(f"  close it with: devteam goal {project.name} verdict "
                      f"--id {row['id']} --met yes|no --evidence \"<the probe that "
                      f"decides it>\"  (record it once that evidence is on origin/main)")
    except Exception:
        pass
    # Every run ends by handing the owner the page: "where we are now", one paste.
    # The plan itself is published too, so what the owner opens is what the repo
    # says — see team/publish.py (best-effort: never fails a run).
    from . import publish as publish_mod
    published = publish_mod.publish(project)
    print_page(project, "refreshed by this record", published=published)
    from . import checkout as checkout_mod
    print(checkout_mod.sync(project))
    # Housekeeping: a run's tree is a CACHE, never the record. `record` is the
    # moment a run ends, so it is the moment to reclaim the tree: merge what
    # landed, park what did not (commit + push its branch) and delete only what
    # is safe somewhere else. Applies to failed/blocked runs too — those are the
    # ones that used to leave a 230 MB tree nobody could ever delete.
    try:
        from . import worktrees
        pruned = worktrees.prune(project, apply=True, ended=task_id)
        if pruned["removed"]:
            print(f"worktrees: removed {len(pruned['removed'])} tree(s), "
                  f"~{pruned['reclaimable_mb']} MB reclaimed")
        if pruned["parked"]:
            print(f"worktrees: parked {', '.join(pruned['parked'])} at origin — "
                  f"the attempt survives without the tree")
        for f in pruned["failed"]:
            print(f"worktrees: kept {f['task']} — {f['why']}")
        for k in pruned["kept"]:
            print(f"worktrees: kept {k['task']} — {k['reason']}")
    except Exception as e:  # cleanup must never fail a run
        print(f"worktrees: prune skipped ({e})")
