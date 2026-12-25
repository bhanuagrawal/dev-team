#!/usr/bin/env python3
"""dev-team CLI — deterministic bookkeeping and gates ONLY.

The orchestrator is ANY agentic tool running with the dev-team skill: it decides
and drives; it develops the task itself, from the spec and one skill page.
This CLI exposes the deterministic actions
that agent needs, and nothing project-shaped is hardcoded here — every project
fact comes from <project>/.pipeline/profile.json. No vendor or binary is baked
in either: headless launches come from roles.<role>.command or DEVTEAM_AGENT_CMD.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from team import alarm, emulator, goals, scribe, scan, scheduler, shipper  # noqa: E402
from team import verify as _verify_env  # noqa: E402,F401 — importing it pins JAVA_HOME for every Gradle child
from team.core import (  # noqa: E402
    RunLog, TEAM_ROOT, agent_argv, load_json, now_iso, pipeline_dir, profile_of,
    resolve_model, resolve_project, role_cfg, run as sys_run, runtimes,
    save_json, save_state, state_of, today,
)

CORE_MOTION_TOKENS = scan.CORE_MOTION_TOKENS


def task_spec_path(project: Path, spec: str) -> Path:
    """Resolve a task-spec argument the way every doc names it.

    The runbook/README name specs project-relative (`.pipeline/tasks/<id>.json`),
    but a shell resolves that against the CWD — which for an orchestrator is the
    TEAM dir, not the project. A correct command then dies with a bare
    FileNotFoundError (observed live: a command was killed by its own documented
    path shape). Accept the documented shape: CWD first, then the project, then
    the team dir.
    """
    p = Path(spec)
    candidates = [p, project / spec, TEAM_ROOT / spec]
    # A bare task id is the shape every command PRINTS (`--task-id <id>`), while
    # the spec itself lives at <project>/.pipeline/tasks/<id>.json. Resolve that
    # documented pairing instead of killing the command on its own output
    # (observed live on `worktree-start`: the tree was prepared, then the probe
    # below raised SystemExit and the run died before printing WORKTREE_PATH).
    if "/" not in spec and "\\" not in spec:
        name = spec if spec.endswith(".json") else spec + ".json"
        candidates.append(project / ".pipeline" / "tasks" / name)
    for cand in candidates:
        if cand.exists():
            return cand
    tried = ", ".join(str(c) for c in candidates)
    raise SystemExit(f"task spec not found: {spec} (tried {tried})")


def language_conventions(project: Path) -> list[str]:
    """Convention sources for the coding agent: the team's universal
    android-code skill, plus any in-repo architecture/conventions doc.
    KMP (composeApp) projects additionally get the kmp-compose-multiplatform
    skill (Google-architecture-grounded) — KMP is not Android-idiom territory."""
    conv = [str(TEAM_ROOT / "skills" / "android-code" / "SKILL.md")]
    if (project / "composeApp").is_dir():
        conv.append(str(Path.home() / ".agents/skills/kmp-compose-multiplatform/SKILL.md"))
    for name in ("ARCHITECTURE.md", "AGENTS.md"):
        p = project / name
        if p.exists() and p.stat().st_size < 60_000:
            conv.append(str(p))
    return conv


# --------------------------------------------------------------------------- #
# onboarding: detect everything generic; write profile draft + starter state
# --------------------------------------------------------------------------- #

def cmd_onboard(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    pdir = pipeline_dir(project)
    pdir.mkdir(parents=True, exist_ok=True)

    # --- layout: standard Android (app/src/main) or KMP (composeApp) -----------
    kmp = False
    if not (project / "app/src/main/java").exists():
        kmp_srcs = [d for d in ("androidMain/kotlin", "commonMain/kotlin")
                    if any((project / "composeApp/src" / d).rglob("*.kt"))]
        if not kmp_srcs:
            raise SystemExit(f"v1 onboarding supports standard Android (app/src/main) "
                             f"or KMP (composeApp) layouts — got none in {project}")
        kmp = True
        module_src = project / "composeApp/src"
        # UI (Compose) lives in androidMain when present; commonMain is fallback
        src_leaf = kmp_srcs[0]
        src_tree = module_src / src_leaf

    # --- environment detection -------------------------------------------------
    remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=project,
                            capture_output=True, text=True).stdout.strip()
    repo_slug = remote.removeprefix("git@github.com:").removeprefix(
        "https://github.com/").removesuffix(".git")

    src_root = None
    gradle = project / "app" / "build.gradle"
    if not gradle.exists():
        cands = list(project.rglob("build.gradle.kts"))
        cands += [p for p in project.rglob("*.gradle*") if p.name in ("build.gradle", "build.gradle.kts")]
        gradle = next((g for g in cands if re.search(r"versionCode|versionName", g.read_text(errors="ignore"))), None)
    if kmp:
        pkg_paths = [p for p in src_tree.glob("*/*/*") if p.is_dir() and any(p.rglob("*.kt"))]
        pkg = pkg_paths[0].relative_to(src_tree) if pkg_paths else None
        src_root = (f"composeApp/src/{src_leaf}/" + pkg.as_posix()
                    if pkg else f"composeApp/src/{src_leaf}")
    else:
        pkg_paths = [p for p in (project / "app/src/main/java").glob("*/*/*") if p.is_dir()]
        src_root = "app/src/main/java"
        if pkg_paths:
            pkg = pkg_paths[0].relative_to(project / "app/src/main/java")
            src_root = "app/src/main/java/" + pkg.as_posix()

    # --- project source facts --------------------------------------------------
    from team import scan as tscan
    tree = tscan.origin_tree(project)
    kotlin = tree / src_root
    kt_files = list(kotlin.rglob("*.kt"))

    comps_dir = next((p for p in [
        kotlin / "common/ui/components", kotlin / "common/uicomponents",
        kotlin / "common/ui"] if (p / ".").exists() and any(p.glob("*.kt"))), None)

    theme_dir = next((p for p in [kotlin / "common/theme"] if p.exists()), None)

    # motion tokens = the app's own shared component names + universal Compose APIs
    tokens = list(CORE_MOTION_TOKENS)
    comps = []
    if comps_dir:
        for f in sorted(comps_dir.glob("*.kt")):
            for m in re.finditer(r"^\s*fun\s+([A-Z]\w+)", f.read_text(errors="ignore"), re.M):
                name = m.group(1)
                if name in (t for t in tokens):
                    continue
                if re.match(r"(Entrance|Settings|Animated|Press|Step|Icon|Badge|Stat|Card|Sheet|Chip|Pill|Bar|Glow)", name) or \
                   "Animated" in name or "Fade" in name:
                    tokens.append(name)
                    comps.append(name)
    tokens = sorted(set(tokens))

    # reference screen = the .kt file with the MOST distinct motion tokens
    ref_screen, ref_picker, best = None, None, -1
    for f in kt_files:
        text = f.read_text(errors="ignore")
        score = sum(1 for t in tokens if t in text)
        if score > best:
            best = score
            ref_screen = f.relative_to(tree).as_posix()
    if best > 0:
        for f in kt_files:
            text = f.read_text(errors="ignore")
            if "PickerSheet" in f.name or "Picker" in f.name:
                n = sum(1 for t in tokens if t in text)
                if n > 0:
                    ref_picker = f.relative_to(tree).as_posix()
                    break

    version_file = gradle.relative_to(project).as_posix()

    # CI workflow + trigger detection: prefer the version-bump shipper workflow,
    # else take the first workflow that exists; a tag-gated `on.push.tags`
    # trigger means delivery requires pushing the version tag, not just main.
    ci_workflow, ci_trigger = "ship-on-version-bump.yml", "bump"
    wf_dir = project / ".github/workflows"
    if wf_dir.is_dir():
        workflows = sorted(wf_dir.glob("*.yml")) + sorted(wf_dir.glob("*.yaml"))
        chosen = next((w for w in workflows if "ship-on-version-bump" in w.name),
                      workflows[0] if workflows else None)
        if chosen:
            ci_workflow = chosen.name
            if re.search(r"^\s*tags:\s*$", chosen.read_text(errors="ignore"), re.M) \
                    and not re.search(r"^\s*(branches|paths):\s*$", chosen.read_text(errors="ignore"), re.M):
                ci_trigger = "tag"
    module = version_file.split("/")[0] if kmp else "app"
    if kmp:
        frozen = [f"{module}/src/commonMain/**/common/**",
                  f"{module}/src/commonMain/**/domain/**",
                  f"{module}/src/iosMain/**",
                  f"{module}/src/androidMain/**/data/**",
                  version_file, ".github/workflows/**"]
        allowed = [f"{module}/src/androidMain/**/ui/**", f"{module}/src/androidMain/navigation/**",
                   f"{module}/src/commonMain/**/ui/events/**", f"{module}/src/androidMain/res/values*/*.xml"]
    else:
        frozen = [f"{module}/src/main/java/**/data/**", f"{module}/src/main/java/**/domain/**",
                  f"{module}/src/main/java/**/model/**", f"{module}/src/main/java/**/repository/**",
                  f"{module}/src/main/java/**/config/FeatureFlags.kt",
                  f"{module}/build.gradle"]
        allowed = [f"{module}/src/main/java/**/ui/**", f"{module}/src/main/java/**/theme/**",
                   f"{module}/src/main/res/values*/strings.xml"]

    # --- draft queue from discovery --------------------------------------------
    profile = {
        "name": project.name,
        # Data shape this profile conforms to. `devteam adapt` (step 0 of every
        # workflow run) stamps/upgrades it, so a project tracks the team's own
        # changes without anyone hand-editing profile.json.
        "profile_schema": 2,
        "repo_slug": repo_slug,
        "main_branch": "main",
        "src_root": src_root,
        "version_file": version_file,
        "tag_prefix": "v",
        "whatsnew_file": ("distribution/whatsnew/whatsnew-en-US"
                          if (project / "distribution/whatsnew/whatsnew-en-US").exists()
                          else None),
        # Play rejects a release note longer than this, and the pipeline only
        # REWRITES the note when the owner does not curate it by hand.
        "whatsnew_max_chars": 500,
        "whatsnew_curated": False,
        "ci_workflow": ci_workflow,
        "ci_trigger": ci_trigger,
        "java_home": _verify_env.JAVA_HOME,
        "verify": {"compile": f":{module}:compileDebugKotlin",
                   "test": f":{module}:testDebugUnitTest"},
        "frozen_paths": frozen,
        "allowed_paths": allowed,

        "shared_components_dir": (comps_dir.relative_to(tree).as_posix()
                                  if comps_dir else None),
        "components_dir": (comps_dir.relative_to(tree).as_posix()
                           if comps_dir else None),  # alias: prompts read this key
        "theme_dir": (theme_dir.relative_to(tree).as_posix() if theme_dir else None),
        "motion_tokens": tokens,
        "target_name_re": r"Screen|Sheet|Dialog|Menu|Banner|Overlay|Picker|Coach|Bar",
        "skip_name_re": r"^(Test|Theme|Color|Type|Preview|Demo|Token)",
        "pickers": None,
        "reference_screen": ref_screen,
        "reference_picker": ref_picker,
        "conventions": language_conventions(project),
        "targets": [],           # promoted from discovery below; prune freely
        "discovery_draft": [],
        "notes": "Review discovery_draft; hand-curate 'targets' (add risk overrides, "
                 "exclude dark flags) before first unattended run.",
    }
    profile_reference_fill(profile, project)
    save_json(pdir / "profile.json", profile)          # discovery reads the profile
    draft = scan.discover_surfaces(project)
    # v1: promote discovery directly into the working queue; the human prunes
    # dark features / sets risk overrides in profile['targets'] whenever.
    profile["targets"] = [dict(t) for t in draft]
    profile["discovery_draft"] = [dict(t) for t in draft]
    # THE PLATFORMS (owner approval 2026-12-07): a new app starts with its
    # clients declared — from the concept card's Platforms section when it has
    # one, else from the tree (root Android ships; anything else is never
    # `shipping` by default). A state the team cannot walk is declared dormant.
    try:
        from team import concept as concept_mod, platforms as plat_mod
        card = concept_mod.platforms(project)
        suggestion = plat_mod.suggest(project, profile)
        by_dir = {p["dir"]: (n, p) for n, p in suggestion.items()}
        for name, decl in card.items():
            directory = decl["dir"] if decl["dir"] or name == "android" else \
                next((p["dir"] for n, p in suggestion.items() if n == name), None)
            kind = (by_dir.get(directory or "", (None, {}))[1] or {}).get("kind")
            ok, msg = plat_mod.set_platform(profile, name, decl["state"],
                                            directory=directory, kind=kind)
            if not ok:
                plat_mod.set_platform(profile, name, "dormant", directory=directory, kind=kind)
                print(f"onboard: platform {name} declared dormant — {msg}")
        for name, plat in suggestion.items():
            if plat["dir"] not in {p["dir"] for p in plat_mod.declared(profile).values()} \
                    or not plat_mod.is_declared(profile):
                plat_mod.set_platform(profile, name, plat["state"], directory=plat["dir"],
                                      kind=plat["kind"])
        print("onboard: platforms — " + ", ".join(
            f"{n} {p['state']}" for n, p in plat_mod.declared(profile).items()))
    except Exception as exc:  # the default (one Android app) still holds
        print(f"onboard: platforms not declared ({exc}) — `devteam platform` later")
    save_json(pdir / "profile.json", profile)

    state = {"runs": [], "shipped": [], "remaining": [], "last_run": {},
             "created": now_iso(),
             # the current team's full state shape, so a fresh project never
             # starts out "needing adapt"
             "queue": [], "goal_log": [], "tree_changes": [], "alignment_log": []}
    save_json(pdir / "state.json", state)
    (pdir / "tasks").mkdir(parents=True, exist_ok=True)

    # keep local working tree clean: exclude pipeline dir repo-locally
    excl = project / ".git" / "info" / "exclude"
    excl.parent.mkdir(parents=True, exist_ok=True)
    text = excl.read_text() if excl.exists() else ""
    if ".pipeline/" not in text:
        excl.write_text(text + ("\n" if text and not text.endswith("\n") else "") + ".pipeline/\n")

    print(f"onboarded {project.name}:")
    print(f"  profile:     {pdir / 'profile.json'}")
    print(f"  repo slug:   {repo_slug}")
    print(f"  src root:    {src_root}")
    print(f"  refs:        screen={ref_screen}")
    print(f"               picker={ref_picker}")
    print(f"  components:  {len(comps)} motion-carrying shared components")
    print(f"  discovery:   {len(draft)} unanimated candidate surfaces")
    print("  review the draft (exclude dark features, set risk) then fill profile['targets']")


def profile_reference_fill(profile: dict, project: Path) -> None:
    """pickers key cleanup (kept for profile shape stability)."""
    profile.pop("pickers", None)


# outcome contract helpers — the orchestrator's duty is to relay, not remember:
# upgrades/capability-asks flagged by the research agents are printed BY CODE
# at record time; the run banner must quote what was printed.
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
    from team import asks as asks_mod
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
    from team import asks as asks_mod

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
    from team import asks as asks_mod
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
    from team import asks as asks_mod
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


def cmd_rc(args: argparse.Namespace) -> None:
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
    project = resolve_project(args.project)
    if bool(args.yes) == bool(args.no):
        raise SystemExit("pass exactly one of --yes / --no")
    if getattr(args, "critical", False) and args.no:
        raise SystemExit("--critical only applies to --yes — a --no call stays a veto")
    state = state_of(project)
    version = str(args.version or latest_shipped_version(state))
    if not version:
        raise SystemExit("no shipped version to answer for — pass --version <ver>")
    by = "owner" if args.owner else "agent"
    if args.yes and by != "owner":
        # Owner rule 2026-12-01: "yes, but the core action was not walked" is not a
        # call an agent may make. One app's v1.0.54 was called a candidate with
        # "not walked: share" in its note and went to production review anyway.
        from team import core_walk
        unproven = core_walk.release_refusal(project, version)
        if unproven:
            raise SystemExit(
                f"refused: {unproven}. Walk the core journeys on this build "
                f"(`devteam ux-flow {project.name}`) and call again, or record "
                f"`devteam rc {project.name} --version {version} --no --note \"…\"`; "
                "the owner may still call it with --owner")
    critical = bool(getattr(args, "critical", False)) and bool(args.yes)
    entry = {"version": version, "rc": bool(args.yes), "note": args.note or "",
             "why": args.note or "", "date": today(), "by": by}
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
    from team import publish as publish_mod, tree as tree_mod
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


# --------------------------------------------------------------------------- #
# orchestrator-facing deterministic commands
# --------------------------------------------------------------------------- #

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


def cmd_site(args: argparse.Namespace) -> int:
    """Build / serve the local report page (what shipped, what to test).

    Tailnet only: the page names commit hashes, file paths and unreleased work, so
    it binds a port for Tailscale to reach and never a public interface.
    """
    from team import report

    if args.status:
        st = report.status()
        if not st["built"]:
            print("site: never built — run: python3 cli.py site")
            return 1
        print(f"site: built {st['built']}")
        if st["stale"]:
            print("site: STALE — ledger changed since: " + ", ".join(st["stale"]))
            print("  fix: python3 cli.py site")
            return 1
        print("site: current")
        return 0

    if args.uninstall:
        return _site_launchd(install=False)

    res = report.build()
    print(f"site: {res['files']} page(s) for {len(res['apps'])} app(s) -> {res['dir']}")

    if args.install:
        return _site_launchd(install=True, port=args.port)

    if args.serve:
        return _site_serve(args.port)

    for target in _site_urls(args.port):
        print(f"  {target}")
    return 0


def _site_urls(port: int) -> list[str]:
    """The URLs this page answers on: loopback, the tailnet IP, and MagicDNS."""
    urls = [f"http://127.0.0.1:{port}/"]
    try:
        from team.core import run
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


def _site_serve(port: int) -> int:
    import functools, http.server, socketserver
    from team import report
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(report.SITE_DIR))
    class Quiet(handler.func):  # type: ignore[misc]
        def log_message(self, fmt, *a):
            pass
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("0.0.0.0", port), functools.partial(
            http.server.SimpleHTTPRequestHandler, directory=str(report.SITE_DIR))) as httpd:
        print(f"site: serving {report.SITE_DIR} on 0.0.0.0:{port} (tailnet only, Ctrl-C to stop)")
        for u in _site_urls(port):
            print(f"  {u}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nsite: stopped")
    return 0


def _site_launchd(install: bool, port: int = 8788) -> int:
    """A login-surviving server for the page, mirroring the nightly's plist shape."""
    import subprocess
    from pathlib import Path as _P
    label = "com.devteam.site"
    library = _P.home() / "Library" / "LaunchAgents"
    plist = library / f"{label}.plist"
    if not install:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"],
                       capture_output=True)
        if plist.exists():
            plist.unlink()
        print("site: service uninstalled")
        return 0
    cli = _P(__file__).resolve()
    library.mkdir(parents=True, exist_ok=True)
    logs = _P.home() / "Library" / "Logs"
    body = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>{cli}</string>
    <string>site</string><string>--serve</string><string>--port</string><string>{port}</string>
  </array>
  <key>WorkingDirectory</key><string>{cli.parent}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{logs}/devteam-site.log</string>
  <key>StandardErrorPath</key><string>{logs}/devteam-site.err.log</string>
</dict></plist>"""
    plist.write_text(body)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"site: launchd bootstrap failed: {(r.stderr or r.stdout).strip()[:200]}")
        return 1
    print(f"site: installed {label} (auto-starts at login, keeps serving on port {port})")
    for u in _site_urls(port):
        print(f"  {u}")
    return 0


def cmd_ci(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team import ci
    if getattr(args, "write", False):
        # A command that writes inside a project ends with a commit on a pushed
        # ref (AGENTS.md): the generated workflow is code, and a copy that exists
        # only on this disk is not the CI that will run. Snapshot first so only
        # the files THIS command wrote are committed, never a stale checkout's
        # copies of the other workflows.
        from team.publish import commit_paths, snapshot_paths
        baseline = snapshot_paths(project, [".github/workflows"])
        res = ci.write(project)
        if res["written"]:
            print(f"ci: wrote {res['workflow']} (trigger: {res['trigger']}, package: {res['package']})")
        else:
            print(f"ci: {res['workflow']} already matches the canonical template "
                  f"(trigger: {res['trigger']}, package: {res['package']})")
        for name in res["retired"]:
            print(f"  - retired .github/workflows/{name}")
        landed = commit_paths(
            project, [".github/workflows"],
            "chore(ci): regenerate the release workflow from the team template",
            log=print, baseline=baseline)
        if landed.get("pushed"):
            if landed.get("sha"):
                print(f"ci: committed → origin @ {landed['sha']}")
            else:
                print("ci: origin already carries these bytes")
        else:
            print(f"ci: NOT committed — {landed.get('why', 'unknown')} (next run retries)")
        return 0
    # The PRINTED copy is the file `--write` would write, byte for byte. `print`
    # appended a newline of its own, so `ci <project> > release.yml` produced a
    # workflow one byte longer than the renderer's — doctor then blocked the
    # project as DRIFTED from a template it matched (observed 2026-11-19: the
    # delivered file was one byte longer than the renderer's output).
    text = ci.render(project)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def cmd_worktree_prune(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    from team import worktrees
    res = worktrees.prune(project, apply=getattr(args, "yes", False),
                          force=getattr(args, "force", False), log=print,
                          force_live=getattr(args, "force_live", False))
    verb = "removed" if res["applied"] else "removable"
    print(f"\nWORKTREES — {len(res['removable'])} {verb} · {res['reclaimable_mb']} MB · "
          f"{len(res['kept'])} kept")
    for k in res["kept"]:
        print(f"  = {k['task']}: {k['reason']}")
    for t in res["parked"]:
        print(f"  ⏸ {t}: attempt preserved at origin (branch kept, tree dropped)")
    for f in res["failed"]:
        print(f"  ! {f['task']}: kept — {f['why']}")
    if not res["applied"] and res["removable"]:
        print("  (dry run — re-run with --yes to remove; unmerged work is parked "
              "to its branch first, never discarded)")
    print_page(project, "shows the queue", file=sys.stderr)


def _revamp_intent(*texts: str) -> bool:
    """True only when the words ASK for a rebuild, not when they mention one.

    2026-11-08: a P0 bugfix spec whose reason read "since the revamp deleted the
    screen-time code" matched the substring "revamp", so `worktree-start` wiped
    and archived the whole worktree it had just cut. A reference to a past or
    future revamp is narration; only an explicit rebuild phrase is a request.
    """
    blob = " ".join(t for t in texts if t).lower()
    blob = re.sub(r"\b(?:pre|post|non|anti)[- ]revamp\w*", " ", blob)
    blob = re.sub(r"\b(?:before|after|since|previous|last|old|current)\s+(?:the\s+)?revamp\b", " ", blob)
    return any(p in blob for p in _REVAMP_PHRASES)


# Phrases a request to rebuild actually uses. Deliberately narrow: a bare
# "revamp"/"rebuild" anywhere in prose is exactly the false positive above.
_REVAMP_PHRASES = (
    "rebuild from scratch", "rebuild from the ground up", "ground-up rebuild",
    "rebuild the app", "rebuild the ui", "rebuild the codebase", "rebuild this app",
    "revamp the app", "revamp the ui", "revamp this app", "full revamp", "ui revamp",
    "design revamp", "ground-up revamp", "complete redesign", "redesign from scratch",
    "delete the codebase", "delete codebase", "delete the ui", "delete ui",
    "purge the codebase", "purge codebase", "wipe the codebase", "start from scratch",
    "scrap the existing design", "scrap the design",
)


def cmd_worktree_start(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    if not args.task_id:
        raise SystemExit("--task-id required")
    from team.worktrees import prepare
    log = RunLog(project, "worktree-" + args.task_id)
    prepared = prepare(project, args.task_id, log)
    if not prepared:
        raise SystemExit("worktree prep failed (see log)")
    wt, base = prepared

    # CODE-ENFORCED PURGE FOR REVAMP / REBUILD TASKS
    is_revamp = any(k in args.task_id.lower() for k in ("revamp", "rebuild", "ground-up"))
    req_text = ""
    try:
        spec = task_spec_path(project, args.task_id)
        if spec and spec.is_file():
            task_data = json.loads(spec.read_text())
            kind = str(task_data.get("kind") or task_data.get("type") or "").lower()
            label = str(task_data.get("label", "")).lower()
            req_text = str(task_data.get("owner_request", "") or "")
            # A bugfix is never a rebuild, whatever its prose mentions.
            is_revamp = kind != "bugfix" and (
                is_revamp
                or kind == "revamp"
                or _revamp_intent(label, req_text)
            )
    except (Exception, SystemExit):
        # This lookup is a probe for the revamp purge, never a gate: a spec
        # this command cannot find must not kill a worktree it just prepared.
        pass

    # A restyle called "revamp" is not a licence to wipe the tree: the purge ran on
    # a look-only redesign (2026-12-17) and deleted build-logic and the test suites.
    # Purge only when the owner's own words ask for the code to be deleted/rebuilt.
    _purge_words = ("delete the codebase", "delete codebase", "from scratch", "entire codebase",
                    "full codebase", "all code", "delete ui", "delete the ui",
                    "recreate the ui", "recreate ui", "ui layer")
    if is_revamp and not any(k in req_text.lower() for k in _purge_words):
        is_revamp = False
    if is_revamp:
        from team import revamp
        is_ui_only = (
            any(k in req_text for k in ("ui layer", "delete ui", "delete the ui", "recreate the ui", "recreate ui"))
            and not any(k in req_text for k in ("delete codebase", "delete the codebase", "entire codebase", "full codebase", "all code"))
        )
        purged = revamp.purge_codebase(project, target_tree=wt, full_codebase=not is_ui_only, log=log)
        if purged:
            scope_str = "legacy UI source/test" if is_ui_only else "legacy source/test"
            log(f"revamp auto-purge: wiped and archived {len(purged)} {scope_str} files from worktree")
            print(f"REVAMP AUTO-PURGE: {len(purged)} {scope_str} files archived to .pipeline/archived_codebase and purged from worktree.")

    print(f"WORKTREE_PATH={wt}")
    print(f"WORKTREE_BRANCH=dt/{args.task_id}")
    print(f"WORKTREE_BASE={base}")
    # The instruction layer: one skill file and the task spec. No prompt, no
    # template, no second copy of rules a gate already enforces.
    skill = TEAM_ROOT / "skills" / "dev-team" / "references" / "develop.md"
    try:
        spec = task_spec_path(project, args.task_id)
    except SystemExit:
        spec = None
    print(f"DEVELOP_SKILL={skill}")
    design_blocked = False
    if spec:
        print(f"TASK_SPEC={spec}")
        # The design answer is a gate; say so BEFORE the developer starts, not at
        # verify time. A spec with no context block (an older spec) simply skips.
        try:
            data = json.loads(spec.read_text())
            design = ((data.get("context") or {}).get("design") or {})
            if design:
                print("DESIGN=" + str(design.get("state") or "unknown")
                      + (f" decision={design.get('decision')}" if design.get("decision") else "")
                      + (f" screen={design.get('screens_dir')}" if design.get("screens_dir") else ""))
                if design.get("blocked"):
                    design_blocked = True
                    print(f"DESIGN_BLOCKED={design.get('instruction')}")
                    print(f"DESIGN_COMMAND={design.get('command')}")
        except Exception as exc:
            print(f"DESIGN=unreadable ({exc})")
    if design_blocked:
        print("NEXT=run DESIGN_COMMAND first, record the answer with --record and "
              f"export the screen — THEN read {skill.name} and implement inside "
              "WORKTREE_PATH")
    else:
        print(f"NEXT=read {skill.name} and the task spec, then implement inside "
              f"WORKTREE_PATH — leave the work uncommitted; devteam verify decides")


def cmd_graph(args: argparse.Namespace) -> int:
    """One run as a graph (team/graph.py): code owns the order, AI fills the steps."""
    try:
        import langgraph  # noqa: F401
    except ImportError:
        venv = TEAM_ROOT / ".venv" / "bin" / "python"
        if not venv.exists() or Path(sys.prefix) == TEAM_ROOT / ".venv":
            raise SystemExit("LangGraph is not installed — run: python3.12 -m venv .venv && "
                             ".venv/bin/pip install -r requirements-graph.txt")
        os.execv(str(venv), [str(venv), str(TEAM_ROOT / "cli.py"), *sys.argv[1:]])
    from team import graph
    if args.map is not None:
        from team import graph_map
        print(graph_map.text(args.map))
        return 0
    if args.project == "new" or args.idea:
        return _graph_new(args)
    if args.diagram:
        print(graph.diagram())
        return 0
    if not args.project:
        raise SystemExit("devteam graph: <project> is required")
    project = resolve_project(args.project)
    if args.status:
        print(graph.status(project))
        return 0
    spec = str(task_spec_path(project, args.task_spec).resolve()) if args.task_spec else ""
    return graph.run(project, task_spec=spec, answer=args.answer or "", new=args.new,
                     stop_before=args.stop_before or "", unattended=args.unattended,
                     coder=args.coder or "", reviewer=args.reviewer or "",
                     request=args.request or "")


def _graph_new(args: argparse.Namespace) -> int:
    """`devteam graph new`: one sentence to an app, then its first regular run."""
    from team import graph, newapp
    if args.diagram:
        print(graph.diagram(newapp.FLOW))
        return 0
    if args.project not in (None, "new") or args.task_spec or args.request:
        raise SystemExit('a new app starts with: devteam graph new --idea "<the owner\'s words>"')
    home = newapp.HOME
    home.mkdir(parents=True, exist_ok=True)
    if args.status:
        print(graph.status(home, newapp.FLOW))
        return 0
    rc = graph.run(home, idea=args.idea or "", answer=args.answer or "", new=args.new,
                   stop_before=args.stop_before or "", unattended=args.unattended,
                   coder=args.coder or "", reviewer=args.reviewer or "",
                   ops_factory=newapp.NewOps, flow=newapp.FLOW)
    made = newapp.HOME_FILE(home)
    if rc or not made.is_file():
        return rc
    app = Path(json.loads(made.read_text())["app"])
    made.unlink()
    return graph.run(app, unattended=args.unattended, coder=args.coder or "",
                     reviewer=args.reviewer or "")


def cmd_connections(args: argparse.Namespace) -> int:
    """Every service an app is connected to, seen by code; --fix makes the ones it can."""
    project = resolve_project(args.project)
    from team import connections
    from team.core import git
    if args.fix:
        made = connections.fix(project)
        print("connected: " + (", ".join(made) or "nothing left that code can connect alone"))
    git(["fetch", "-q", "origin"], cwd=project, timeout=120)
    table = connections.rows(project)
    print(connections.as_json(table) if args.json else connections.text(project, table))
    return 0 if all(r["ok"] for r in table) else 1


def cmd_run_orchestrator(args: argparse.Namespace) -> int:
    """Boot the orchestrator: an agentic tool of the ENVIRONMENT's choosing,
    running with the dev-team skill. No vendor is baked in — the launch command
    comes from roles.orchestrator.command or DEVTEAM_AGENT_CMD."""
    project = resolve_project(args.project)
    cfg = role_cfg("orchestrator")
    log = RunLog(project, "orchestrator-" + today())
    # Emulator bookkeeping (run start): a baseline of what was ALREADY running,
    # so the run end stops only what this run started.
    emulator.record_baseline(project, log, reset=True)
    prompt = args.prompt or (
        "You are the dev-team orchestrator. Load and follow the dev-team skill in "
        "full. Run tonight's pipeline: status → asks → PLAN (the planner re-reads "
        "every signal and decides priority and which entries one run clubs into "
        "one release) → pick the run it handed over → worktree-start (it prints "
        "the tree, the task spec and the develop skill) → implement the task "
        "YOURSELF in that tree, following skills/dev-team/references/develop.md, "
        "then verify the worktree → release on green → record → "
        "autopromote --run --yes (the owner's recorded promotion asks: the "
        "per-app provision and the weekly rule that promotes when production is "
        "older than 7 days, read live from Play) → alarm. "
        "Do not spawn a developer subagent: the work is yours. "
        "Project: "
        f"{project.name} (absolute path: {project}). Report a compact summary of "
        "what shipped.")
    argv = agent_argv(cfg, prompt, "orchestrator")
    if not argv:
        raise SystemExit(
            "no orchestrator command — set roles.orchestrator.command in "
            "config/runtimes.json or export DEVTEAM_AGENT_CMD "
            "(e.g. '<your-tool> run --model {model} {prompt}')")
    print(f"orchestrator: {argv[0]} | model {resolve_model(cfg) or 'tool default'} "
          f"| project {project}", flush=True)
    # capture=False: the orchestrator's output streams to the caller's stdio
    # (launchd log) instead of being buffered until exit.
    r = sys_run(argv, None, timeout=args.timeout, capture=False)
    return r.returncode


def cmd_queue(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    state = state_of(project)
    action = getattr(args, "action", None)
    if action == "add":
        from team import queue as qmod
        if args.spec:
            entry = json.loads(Path(args.spec).read_text())
        else:
            if not args.label:
                raise SystemExit("queue add needs --spec or --label")
            entry = {"type": args.type or "feature", "label": args.label,
                     "target": args.target or "",
                     "reason": args.reason or "added by the orchestrator"}
            if args.risk:
                entry["risk"] = args.risk
            if getattr(args, "advances", None):
                entry["advances"] = args.advances
            if getattr(args, "effort_min", None) is not None:
                entry["effort_min"] = args.effort_min
        if args.supersedes:
            known = {qmod._norm(qmod.label_of(q)) for q in state.get("queue", [])}
            known |= {qmod._norm(q.get("id", "")) for q in state.get("queue", [])}
            unknown = [s for s in args.supersedes if qmod._norm(s) not in known]
            if unknown:
                raise SystemExit(f"--supersedes names not in the queue: {unknown} "
                                 "— judge only tasks that are actually queued")
            entry["supersedes"] = list(entry.get("supersedes") or []) + list(args.supersedes)
        # THE DOOR: no new queue entry in an app that has not decided its law.
        # `queue add` is the orchestrator's own hand — the one writer that could
        # bypass `admit`, `plan` and `brand` — so it is held to the same law.
        from team import law as law_mod
        if getattr(args, "law", None):
            ids = [p.strip().upper() for p in args.law.split(",") if p.strip()]
            unknown = [i for i in ids
                       if i not in {c["id"] for c in law_mod.clauses(project)}]
            if unknown:
                raise SystemExit(f"queue add refused — {', '.join(unknown)} is not "
                                 "in PRODUCT.md")
            entry["law"] = ",".join(ids)
            entry["law_effect"] = "obeys"
        block = law_mod.write_block(project, entry, profile_of(project))
        if block:
            raise SystemExit(
                f"queue add refused — {block}\n"
                f"  write PRODUCT.md with the owner (or record their waiver: "
                f'devteam law {project.name} --waive --requested-by "<their words>"), '
                "then re-read the request against a clause")
        block = qmod.add_task(state, entry, source="orchestrator",
                              position=args.position)
        save_state(project, state)
        print(block)
        print(json.dumps(state.get("queue", []), indent=2))
        from team import tree as tree_mod
        tree_mod.write(project)
        print_page(project, "shows the new queue item", file=sys.stderr)
        return
    if action == "verdict":
        mid = str(args.id or "").strip()
        if not mid or args.met not in ("yes", "no"):
            print("verdict needs --id <milestone> --met yes|no --evidence \"…\"")
            return 2
        if goals.milestone(profile, mid) is None:
            print(f"no such milestone: {mid}")
            return 2
        verdict = "done" if args.met == "yes" else "active"
        goals.record_verdict(state, mid, verdict,
                             str(args.evidence or ""), args.by or "agent",
                             project=project)
        save_state(project, state)
        print(f"verdict recorded: [{mid}] {'MET' if args.met == 'yes' else 'NOT MET'} — "
              f"{str(args.evidence or '')[:140]}")
        from team import tree as tree_mod
        tree_mod.write(project)
        return 0
    if action == "review":
        from team import queue as qmod
        print(qmod.review(state))
        return
    from team import queue as qmod
    queue = state.get("queue", [])
    if args.done:
        before = len(queue)
        # ONE writer owns state['queue'] (see queue.py): the pop goes through it
        # so the audit row and the reconcile cannot be forgotten here.
        popped = qmod.drop_task(
            state, args.done, source="orchestrator",
            reason="popped by hand (`queue --done`) — removed outside a plan review")
        queue = state.get("queue", [])
        if popped:
            save_state(project, state)
        print(f"queue: {len(queue)} left (popped '{args.done}')" if popped
              else f"'{args.done}' not found in queue — nothing popped")
        if popped:
            from team import tree as tree_mod
            tree_mod.write(project)
            print_page(project, "the queue changed")
    else:
        print(json.dumps(queue, indent=2))


def cmd_reconcile(args: argparse.Namespace) -> int:
    """THE PLAN HEALS ITSELF: drop the queue entries the ledgers already answer.

    The same pass `save_state` runs on every write, offered as a verb so a
    schedule or a watcher can sweep a project that nobody has written to. It is
    deterministic and idempotent and it never refuses: staleness is fixed here,
    never a reason to stop. Judgement (re-scoping, splitting, superseding by a
    newer change) stays with the planner — this only removes what the ledgers
    answer and collapses an exact duplicate.
    """
    from team import queue as queue_mod

    if getattr(args, "all", False):
        from team.report import projects as all_projects
        targets = all_projects()
        if not targets:
            print("reconcile --all: no onboarded projects found")
            return 0
    elif args.project:
        targets = [resolve_project(args.project)]
    else:
        print("reconcile: name a project (or --all)")
        return 2

    total = 0
    for project in targets:
        state = state_of(project)
        before = len(state.get("queue") or [])
        result = queue_mod.reconcile(state)
        if result["changed"] and not getattr(args, "dry_run", False):
            save_state(project, state)
        total += len(result["dropped"])
        head = ("  " if len(targets) == 1 or not result["changed"]
                else f"=== {project.name} ===\n  ")
        if result["dropped"]:
            lines = [f"{head}queue: dropped {len(result['dropped'])} — "
                     + ("would drop (dry run)" if getattr(args, "dry_run", False)
                        else "already answered by the ledgers")]
            lines += [f"    x {d['label']}  ({d['reason']})" for d in result["dropped"]]
            lines.append(f"    {result['kept']} still open (was {before})")
            print("\n".join(lines))
        elif len(targets) > 1:
            print(f"=== {project.name} ===\n  queue: clean — every entry is still open work")
        else:
            print(f"queue: clean — every one of the {result['kept']} entr"
                  f"{'y' if result['kept'] == 1 else 'ies'} is still open work")
    if len(targets) > 1:
        print(f"RECONCILE: {total} stale entr{'y' if total == 1 else 'ies'} "
              f"across {len(targets)} app(s)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    profile = profile_of(project)
    from team import verify as gates
    log = RunLog(project, "verify-" + today())
    tree = Path(args.worktree).resolve() if args.worktree else project
    if args.worktree:
        # The base the worktree was cut from, resolved UNAMBIGUOUSLY: `rev-parse
        # dt-base` resolves a TAG called dt-base in preference to the branch of the
        # same name, and a stale tag from an old run then diffs the worktree against
        # a months-old commit — so a frozen file nobody touched (app/build.gradle)
        # shows up as a violation and the run dies on a phantom. Ask for the branch
        # first; only fall back to the loose name when no such branch exists.
        base = ""
        for ref in ("refs/heads/dt-base", "dt-base^{commit}"):
            base = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref],
                                  cwd=tree, capture_output=True, text=True).stdout.strip()
            if base:
                break
    else:
        base = "HEAD"
    spec = None
    if getattr(args, "task_spec", None):
        sp = Path(args.task_spec)
        if not sp.is_absolute():
            sp = project / args.task_spec
        if sp.exists():
            import json as _json
            spec = _json.loads(sp.read_text())
    ok, failures = gates.verify_all(project, tree, base, log,
                                    gradle=not args.skip_gradle, spec=spec,
                                    walks=not getattr(args, "skip_walks", False))
    if getattr(args, "skip_walks", False):
        # A partial answer is never recorded: `release` must not read it as a PASS.
        print("GATES WITHOUT WALKS: " + ("PASS" if ok else "FAIL"))
        for f in failures:
            print(f)
        return 0 if ok else 1
    # The verdict is worth what it was measured on: record the tree it judged so
    # `release` can never read it against a tree that changed afterwards.
    try:
        _st = state_of(project)
        _st["last_verify"] = {"worktree": str(tree), "ok": bool(ok),
                              "fingerprint": gates.tree_fingerprint(tree),
                              "base": base, "at": now_iso(),
                              "gate": "verify-" + today(),
                              "failures": [str(f)[:300] for f in (failures or [])][:6]}
        save_state(project, _st)
    except Exception as e:  # never fail a gate run over its own bookkeeping
        log(f"verify: could not record the verdict ({e})")
    # Run-end emulator teardown: warn-only by owner decision (never flips the
    # gate). A skill asks an agent to stop its emulator; this is what holds when
    # it forgets — orphans are stopped and named in the run log. leak_check
    # emits through `log`, so there is no second print here.
    emulator.leak_check(project, log)
    print("VERIFY: PASS" if ok else "VERIFY: FAIL")
    for f in failures:
        print(f)
    return 0 if ok else 1


def cmd_emulators(args: argparse.Namespace) -> int:
    """Emulator lifecycle bookkeeping. `--record` at run start (snapshot what is
    already running), plain invocation at run end (stop anything that appeared
    since, warn-only). Never touches a pre-existing emulator."""
    project = resolve_project(args.project)
    log = RunLog(project, "emulators-" + today())
    if args.record:
        emulator.record_baseline(project, log, reset=args.reset)
        print("emulator baseline recorded")
        return 0

    clean, msg = emulator.leak_check(project)
    print(msg)
    return 0  # warn-only: a leak is hygiene debt, not a failed run


def cmd_release(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    log = RunLog(project, "release-" + today())
    worktree = Path(args.worktree).resolve()
    # ONE UNDELIVERED VERSION AT A TIME. A red run caused by GitHub Actions
    # billing leaves a tagged, verified version that never reached Play; the next
    # release must not mint another one on top of it, or a billed-out account
    # piles up tags nobody can install. The block clears itself the moment that
    # run is actually green (see shipper.pending_delivery).
    pending = shipper.pending_delivery(project, log)
    if pending:
        print(json.dumps({
            "delivered": False,
            "blocked_by": "pending_delivery",
            "version": pending.get("version"),
            "reason": pending.get("reason"),
            "next": ("fix GitHub Billing & plans and re-run that CI run "
                     "(`gh run rerun <id> --failed`), or declare a machine with "
                     "`devteam runner <project> --labels ...` so the SAME workflow "
                     "delivers from it (Play and the Firebase tester build are both "
                     "in that one run)"),
        }, indent=2))
        log(f"release refused: v{pending.get('version')} is released but not delivered "
            f"({pending.get('reason')}) — not allocating another version on top of it")
        return 1
    latest = shipper.remote_latest_version(project)
    if latest is None:
        raise SystemExit("no v* tags on origin; cannot compute next version")
    # IDEMPOTENT RE-RUN: a release whose CI watch outlived the caller's timeout gets
    # invoked a second time, and nothing used to notice the work was already pushed —
    # one change produced four bumps and four tags. If the worktree's tree is already
    # what origin/main holds, there is nothing to deliver.
    import subprocess as _sp
    wt_tree = _sp.run(["git", "rev-parse", "HEAD^{tree}"], cwd=worktree,
                      capture_output=True, text=True).stdout.strip()
    main_tree = _sp.run(["git", "rev-parse", "origin/" + profile_of(project)["main_branch"] + "^{tree}"],
                        cwd=project, capture_output=True, text=True).stdout.strip()
    # A HEAD tree only describes COMMITTED work. The developer (or the
    # orchestrator) may still hold the change uncommitted in the worktree, and
    # `git add -A` is what turns it into the release commit — comparing HEAD
    # alone called that "already shipped" and exited without releasing anything
    # (2026-10-31). Only a CLEAN worktree on the same tree is a no-op.
    wt_dirty = _sp.run(["git", "status", "--porcelain"], cwd=worktree,
                       capture_output=True, text=True).stdout.strip()
    if wt_tree and wt_tree == main_tree and not wt_dirty:
        print(json.dumps({"delivered": True, "already_shipped": True,
                          "version": ".".join(map(str, latest)),
                          "note": "worktree tree already equals origin/main — nothing to ship"}, indent=2))
        return 0
    # THE DECISION, BEFORE THE BUILD. The release-candidate call used to be
    # recorded only after CI had already delivered, which made it impossible to
    # put -rc in the name it was describing. It is asked here, where the agent
    # that wrote the change is holding the diff and the verify result.
    #
    # IT IS ASKED, NOT ANSWERED. Owner directive 2026-10-24: the judgement is the
    # agent's ("let llm decide this, ask this to llm only which made the changes,
    # that's it, no eval nothing"). `release` can only carry that agent's answer
    # when it is passed --rc; without it the run used to record a mechanical "NO"
    # whose note was the version's own derivation ("next patch after 1.0.38"), i.e.
    # a rule answering a question the contract reserves for a judgement. So an
    # unpassed --rc records NOTHING: the handover says NOT CALLED YET and the agent
    # records the call with `devteam rc`.
    rc_given = args.rc is not None
    is_rc = args.rc == "yes"
    task = json.loads(task_spec_path(project, args.task_spec).read_text())
    state = state_of(project)
    name, why = shipper.next_version_name(project, rc=is_rc)
    floor, floor_note = shipper.play_max_version_code(project)
    code = shipper.next_version_code(state, floor)
    log(f"versionCode floor: {floor_note}" + (f" (max {floor})" if floor else ""))
    log(f"version: {name} (code {code}) — {why}")
    if rc_given:
        log(f"release candidate: {'YES' if is_rc else 'NO'} (decided before the tag)")
    else:
        log("release candidate: NOT CALLED YET — nothing recorded; the agent that made "
            f"this change calls `devteam rc {project.name} --version {name} --yes|--no`")

    # THE VERIFY PRECONDITION. `devteam tools` promises this gate and the code
    # did not have it: an agent that skipped `verify` (or verified a different
    # tree) could release. One command clears it, so nothing here is negotiable.
    from team import verify as _verify_mod
    blockers = _verify_mod.release_blocker(state, worktree)
    if blockers:
        log("release: BLOCKED — " + blockers)
        print(json.dumps({"delivered": False, "version": name,
                          "error": "verify gate: " + blockers, "ci": {}}, indent=2))
        return 1

    # NO TEST GATE AT RELEASE EITHER. Tests are retired (owner policy
    # 2026-11-10): there is no suite to require in the diff, so this is not a
    # second answer for anything. What release still refuses on is the ux-flow
    # audit below — the one gate that proves a person can use the build.
    from team import verify as gates_mod
    _base = ""
    for _ref in ("refs/heads/dt-base", "dt-base^{commit}",
                 "origin/" + profile_of(project)["main_branch"]):
        _base = subprocess.run(["git", "rev-parse", "--verify", "--quiet", _ref],
                               cwd=worktree, capture_output=True, text=True).stdout.strip()
        if _base:
            break

    # THE CHANGE MUST HAVE BEEN RUN ON A DEVICE (owner rule 2026-11-20, narrowed
    # 2026-11-21: "wo ux flow run wala rule hata do … current change jo kiya hai wo
    # emulator pe run karne wala laga do"), and release is the second, unavoidable
    # answer for an agent that skipped `verify`. It reads the recorded walks, so it
    # is cheap; it refuses BEFORE the bump so a change nobody opened never becomes
    # a tag and a CI build. Walking every declared journey per build is NOT the
    # rule. No other audit gates a release: ux-audit, ux-video, storefront review
    # and design drift are advisory.
    if _base:
        _ok_flow, _flow_msg = gates_mod.flow_gate(
            project, worktree, task, gates_mod.changed_files(worktree, _base))
        if not _ok_flow:
            log("flow gate: BLOCKED — " + _flow_msg)
            print(json.dumps({"delivered": False, "version": name,
                              "error": "ux-flow gate: " + _flow_msg, "ci": {}},
                             indent=2))
            return 1

    # THE STORE-NOTE GATE, BEFORE THE BUMP. The note is the one part a user
    # sees; a build that would repeat the previous release's wording is refused
    # here, while the tree is still clean and the remedy (a `whatsnew` line in
    # the task spec) is one edit away. `verify` runs the same gate, so an agent
    # that skipped it gets the second, unavoidable answer here.
    ok_note, note_msg = shipper.whatsnew_gate(project, task, root=worktree, log=log)
    if not ok_note:
        log("whatsnew gate: BLOCKED — " + note_msg)
        print(json.dumps({"delivered": False, "version": name,
                          "error": "release note gate: " + note_msg, "ci": {}},
                         indent=2))
        return 1

    name = shipper.bump_version_file(worktree, name, log, floor_code=floor, code=code)
    shipper.write_whatsnew(worktree, task, log)
    shipper.write_tester_notes(worktree, task, name, code=code, log=log)

    # The call is recorded BEFORE the build, so the handover and the rc command
    # read one answer instead of two competing ones — and ONLY when the agent
    # actually gave one (see rc_given above). A mechanical "NO" here would put a
    # version-derivation string in the owner's handover attributed to the agent.
    if rc_given:
        state.setdefault("release_candidates", []).append({
            "version": name, "rc": is_rc,
            "note": args.note if hasattr(args, "note") and args.note else why,
            "why": args.note if hasattr(args, "note") and args.note else why,
            "date": today(), "by": "agent", "stage": "release", "code": code,
        })
    state["last_version_code"] = code
    save_state(project, state)

    res = shipper.push_and_deliver(project, worktree, task, name, log, code=code)
    print(json.dumps(res, indent=2))
    if res.get("ci_blocked_by_billing"):
        print("CI BLOCKED BY BILLING — GitHub Actions refused to start the jobs, so "
              "Play internal testing was NOT updated. Fix Billing & plans (spending "
              "limit / payment) and re-run the release. The tester build rides the "
              "same workflow's QA job, so it is missing too until that job runs.")
    return 0 if res.get("delivered") else 1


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
        from team import coverage as coverage_mod, scan as scan_mod
        from team.core import profile_of

        sig = coverage_mod.collect(scan_mod.origin_tree(project), profile_of(project))
        f = project / ".pipeline" / "research.json"
        data = json.loads(f.read_text())
        data.setdefault("signals", {})["coverage"] = sig
        data["coverage_refreshed_at"] = now_iso()
        f.write_text(json.dumps(data, indent=2) + "\n")
        print("coverage: " + coverage_mod.summary_line(sig))
    except Exception as e:  # never fail a record over a report line
        print(f"coverage: refresh skipped ({e})")


def cmd_record(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    state = state_of(project)
    # Read BEFORE this record appends its rows: the version the project had already
    # delivered is what tells a new BUILD from an ASSET-ONLY ship (see below).
    prev_version = latest_shipped_version(state)
    task = json.loads(task_spec_path(project, args.task_spec).read_text()) \
        if args.task_spec else {}
    entry = {"date": today(), "task_id": args.task or task.get("id", "?"),
             "result": args.result, "note": args.note or "",
             "finished": now_iso()}
    if args.result == "shipped":
        entry["version"] = args.version or ""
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
    if args.result == "shipped":
        label = task.get("surface", {}).get("label", args.task or "?")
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
        version_key = str(args.version or "?")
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
        from team import evidence as evidence_mod
        for row in rows:
            for t in row["targets"]:
                # A RELEASE'S COMMIT IS USUALLY THE BUMP, and a bump touches one
                # file: name the commit that actually carried this target, or the
                # evidence check calls the delivery a rumour (2026-11-22).
                row_commit = evidence_mod.commit_for_target(project, args.commit or "", t)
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
                    "target": t, "label": row["label"], "version": args.version or "?",
                    "version_code": state.get("last_version_code"),
                    "commit": row_commit, "date": today(),
                    "task_id": args.task or task.get("id", ""),
                    "advances": row["advances"]})
        state["last_success_date"] = today()
        state["last_run"] = {**entry, "pushed_sha": args.commit or ""}
    elif args.result in ("failed", "blocked") :
        state["last_run"] = entry
    state["remaining"] = [
        {k: t[k] for k in ("label", "paths", "risk") if k in t}
        for t in scan.scan_surfaces(project) if t["status"] == "unanimated"]
    save_state(project, state)
    if args.result == "shipped":
        # The tree just changed: re-measure before anything reads the old number.
        _refresh_coverage_signal(project)
    scribe.update(project)
    print(f"recorded: {entry['result']} {entry['task_id']}")
    _print_report_url(project)
    # A shipped run recorded WITHOUT its task-spec writes no shipped-ledger rows,
    # so the queue entry it delivered cannot later be recognised as delivered
    # (lesson 2026-10-18: exactly this let a delivered entry stay at the head of
    # the plan). Never silent — the orchestrator sees it where it happens.
    if args.result == "shipped" and not (task.get("surface", {}) or {}).get("targets"):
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
    if args.result == "shipped":
        asset_only = bool(args.version) and str(args.version) == prev_version
        if asset_only:
            print_asset_handover(project, task, str(args.version), str(args.commit or ""))
        else:
            print_release_handover(project, task,
                                  str(args.version or latest_shipped_version(state)),
                                  str(args.commit or ""))
        # The icon chain is a state machine with a `released` step; only a shipped
        # record knows a release happened, so this is where the step advances.
        # An artefact-only ship released nothing: the icon or the frames it wrote
        # go out with a build that has not been cut yet.
        if not asset_only:
            try:
                from team import brand_change

                brand_change.mark_released(project, str(args.version or ""), str(args.commit or ""))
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
        from team import closure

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
    from team import publish as publish_mod
    published = publish_mod.publish(project)
    print_page(project, "refreshed by this record", published=published)
    from team import checkout as checkout_mod
    print(checkout_mod.sync(project))
    # Housekeeping: a run's tree is a CACHE, never the record. `record` is the
    # moment a run ends, so it is the moment to reclaim the tree: merge what
    # landed, park what did not (commit + push its branch) and delete only what
    # is safe somewhere else. Applies to failed/blocked runs too — those are the
    # ones that used to leave a 230 MB tree nobody could ever delete.
    try:
        from team import worktrees
        ended = None
        if getattr(args, "task_spec", None):
            ended = Path(str(args.task_spec)).stem
        pruned = worktrees.prune(project, apply=True, ended=ended)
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


def _mail_owner_quietly(project: Path) -> None:
    """Deliver any NEW owner decision for this project; never raise, stdout stays
    machine-readable (`pick` prints JSON there)."""
    try:
        from team import mail as mail_mod
        sent = mail_mod.send_pending(project, quiet=True)
        if sent["status"] == "sent":
            print(f"mail: sent to {sent['to']} — the decision and its command",
                  file=sys.stderr)
        elif sent["status"] == "unconfigured" and sent["waiting"]:
            print(f"mail: NOT sent — {sent['waiting']} decision(s) waiting; {sent['why']}",
                  file=sys.stderr)
        elif sent["status"] == "error":
            print(f"mail: delivery failed — {sent['why']} (stays queued)",
                  file=sys.stderr)
    except Exception as exc:
        print(f"mail: skipped ({exc})", file=sys.stderr)


def cmd_pick(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    profile = profile_of(project)
    state = state_of(project)
    # The plan heals itself BEFORE it is read. `save_state` already reconciles on
    # every write, so this is the second belt: a state written by a bypass (a hand
    # edit, a newer command that saved differently) must not hand a delivered task
    # to a run. It never refuses the pick — a stale queue is dropped, not a reason
    # to stop.
    try:
        from team import queue as queue_mod
        healed = queue_mod.reconcile(state)
        if healed["changed"]:
            save_state(project, state)
            print(f"queue: reconciled — dropped {len(healed['dropped'])} entr"
                  f"{'y' if len(healed['dropped']) == 1 else 'ies'} the ledgers "
                  "already answer", file=sys.stderr, flush=True)
    except Exception as e:  # healing must never block a pick
        print(f"queue: reconcile skipped ({e})", file=sys.stderr, flush=True)
    seq = len(state.get("runs", [])) + 1
    # A dead session's leftovers are reclaimed by the NEXT run, not by the owner
    # remembering (`worktree-prune` is the manual form). Safe by construction:
    # a tree is only removed once its branch is at origin or its work landed.
    # stderr, because `pick` prints machine-readable JSON on stdout.
    try:
        from team import worktrees as worktrees_mod
        swept = worktrees_mod.prune(project, apply=True)
        if swept["removed"] or swept["parked"]:
            extra = (" · parked " + ", ".join(swept["parked"])) if swept["parked"] else ""
            print(f"worktrees: reclaimed {len(swept['removed'])} tree(s) "
                  f"(~{swept['reclaimable_mb']} MB){extra}",
                  file=sys.stderr, flush=True)
    except Exception as e:  # cleanup must never block a pick
        print(f"worktrees: prune skipped ({e})", file=sys.stderr, flush=True)
    # GOAL GATE — owner directive 2026-10-18 ("I should have been prompted to
    # provide long term goals. There should not be no goal-less mode"). A project
    # with no vision gets NO work picked: the run's terminal state is the OWNER
    # ASK, handed back as a distinct rc so the orchestrator must put the question
    # to the owner instead of building on an assumption nobody made.
    if goals.vision_required(profile):
        ask = goals.direction_ask(profile, state, project.name) or {}
        print(json.dumps({"pick": None, "goal_required": True, "owner_ask": ask,
                          "note": "no long-term goal — ask the owner for one sentence; "
                                  "nothing is picked or built until it is set"},
                         indent=2))
        print_owner_asks(project)
        print_page(project, "this project's plan (no goal yet)")
        _mail_owner_quietly(project)
        return 4
    # THE PRODUCT LAW — a run may not start against a product nobody has said
    # what it is (owner decision 2026-11-22: the law is mandatory, and the only
    # other legal state is the owner's written waiver). rc=5 so the orchestrator
    # can tell this apart from "no goal" (4) and "nothing to do" (2): the fix is
    # one owner sentence, not a plan.
    from team import law as law_mod
    law_status, law_note = law_mod.readiness(project, profile)
    if law_status == "blocked":
        print(json.dumps({
            "pick": None, "law_required": True,
            "question": "what is this product, in clauses that must always stay true?",
            "next": f'devteam law {project.name} --waive --requested-by "<owner words>"'
                    "  |  write PRODUCT.md with the owner",
            "note": law_note,
        }, indent=2))
        print_owner_asks(project)
        print_page(project, "this project declares no product law")
        _mail_owner_quietly(project)
        return 5
    # THE CHECK-UP (owner rule 2026-12-01, after one app shipped broken): until the app's core
    # journeys have passed once on a device, only the fixes the check-up queued
    # are built. rc=6: the next command is `devteam checkup <project>`.
    from team import core_walk
    head = (state_of(project).get("queue") or [None])[0]
    # THE STRATEGY (owner rule 2026-12-08): while a competitor-parity app's plan
    # is not yet rebuilt against the market, fixes keep shipping (pinned work and
    # bugfixes are moved to the head) and only new features wait. rc=7 only when
    # the queue holds nothing but feature work: the run re-plans instead.
    from team import strategy as strategy_mod
    rb = strategy_mod.rebuild_pick(project)
    if rb.get("moved"):
        print(f"strategy: parity rebuild owed — building the fix "
              f"'{rb['moved']}' while new features wait", file=sys.stderr, flush=True)
        head = (state_of(project).get("queue") or [None])[0]
    if not rb["ok"]:
        print(json.dumps({
            "pick": None, "strategy_rebuild_required": True,
            "stance": "parity",
            "next": f"devteam plan {project.name}",
            "note": "the plan must be rebuilt to competitor parity before new "
                    "features are built, and the queue holds no fix to build "
                    "meanwhile — re-plan (the result carries the parity matrix)",
        }, indent=2))
        return 7
    refusal = core_walk.pick_refusal(project, head)
    if refusal:
        print(json.dumps({"pick": None, "checkup_required": True, **refusal},
                         indent=2))
        return 6
    from team import scan
    from team.scan import next_task, scan_surfaces
    surfaces = scan_surfaces(project)
    unsup_only = (not any(s["status"] == "unanimated" and s.get("risk") != "supervised"
                          for s in surfaces)
                  and any(s.get("risk") == "supervised" and s["status"] == "unanimated"
                          for s in surfaces))
    task = next_task(project, seq, supervised=getattr(args, "supervised", False))
    if task is None and getattr(args, "auto_refill", False):
        from team import refill
        log = RunLog(project, "pick-refill-" + today())
        r = refill.auto_refill(project, log=log)
        if r.get("status") == "refilled":
            task = next_task(project, seq, supervised=getattr(args, "supervised", False))
    if task is not None and unsup_only and not getattr(args, "supervised", False):
        print(json.dumps({"pick": None,
                          "note": "only supervised tasks remain — needs a human present",
                          "would_be": task["id"]}, indent=2))
        return 3
    if task is None:
        print(json.dumps({"pick": None,
                          "note": "nothing actionable: all targets shipped/animated "
                                  "and no executable queue entry (motion/bugfix/feature)"},
                         indent=2))
        return 2
    pdir = pipeline_dir(project) / "tasks"
    pdir.mkdir(parents=True, exist_ok=True)
    # Carry the queue entry's dependency declaration into the task spec: the
    # verify gate REFUSES a new third-party dependency that the spec does not
    # declare, and the spec is what the gate reads. Without this copy the
    # declaration could never reach it and every dependency change would fail.
    label = (task.get("surface") or {}).get("label")
    # A QUEUED ENTRY MUST NAME ITS CLAUSE. `law.audit` reported this as a WARN;
    # here it is the refusal, at the only moment that costs anything — a run
    # about to write code. `release`/`store` are exempt (they deliver work that
    # named its clause at admission).
    picked = next((q for q in (state_of(project).get("queue") or [])
                   if q.get("label") == label), {})
    law_gap = law_mod.entry_block(project, picked, profile)
    if law_gap:
        print(json.dumps({
            "pick": None, "law_required": True, "would_be": task.get("id"),
            "label": label, "note": law_gap,
            "next": (f"devteam law {project.name} --cite '{label}' --law <Pn> "
                     '--why "<why it serves it>"   |   drop it'),
        }, indent=2))
        print_page(project, "the queue head names no product clause")
        return 5
    for entry in (state_of(project).get("queue") or []):
        if entry.get("label") == label and entry.get("dependencies_added"):
            task["dependencies_added"] = entry["dependencies_added"]
            break
    # The instruction layer (develop.md) tells the developer to read
    # context.goal/conventions/build/design/journeys. It must therefore be ON the
    # spec: the design answer is a gate, and the developer has to see the gate's
    # question before writing UI, not at verify time after inventing the screen.
    from team.spec import attach as attach_spec_context
    task = attach_spec_context(project, task)
    # The release gate asks the walk to SHOW the change (`verify` reads
    # walk.flows / walk.observables). Putting the empty field on the spec is what
    # makes the question visible at development time instead of at verify time,
    # after a walk that proved a different thing passed: the progress card shipped
    # unphotographed on 2026-11-21 because a green `search` walk was accepted as
    # evidence about a change the search journey never touches.
    task.setdefault("walk", {"flows": [], "observables": []})
    # WHICH CLIENTS THIS RUN IS FOR (owner approval 2026-12-07): the developer
    # builds and walks every platform named here; a browser client's walk is
    # matched against `walk.web_observables` (falls back to `observables`).
    # The clause this entry named at admission travels with the task: until
    # 2026-12-25 it stopped here, so nobody building or judging it knew the rule.
    if picked.get("law"):
        task["law"] = picked["law"]
    if picked.get("platforms"):
        task["platforms"] = list(picked["platforms"])
        if any(p != "android" for p in task["platforms"]):
            task["walk"].setdefault("web_observables", [])
    spec_path = pdir / f"{task['id']}.json"
    spec_path.write_text(json.dumps(task, indent=2) + "\n")
    run_info = task.get("run") or {"entries": 1,
                                   "effort_min": int(task.get("effort_min") or 0),
                                   "target_min": scan.RUN_TARGET_MIN}
    closes = [c.get("label") for c in (task.get("closes") or [])]
    # The run's shape is a FACT the orchestrator must relay, not a detail the
    # owner has to reconstruct from the queue: one release ships one run, so
    # "how much work is this run carrying" is the number that decides whether
    # the release paid for itself.
    thin = (run_info.get("entries", 1) == 1
            and (run_info.get("effort_min") or 0) < scan.RUN_TARGET_MIN)
    if thin:
        print(f"run: THIN — {run_info.get('effort_min')} min of executable work; a release "
              f"pays for itself at ~{scan.RUN_TARGET_MIN} min. The plan named no clubs and "
              f"no entry on the same milestone was available to carry with it.",
              file=sys.stderr, flush=True)
    else:
        print(f"run: {run_info['entries']} queue entr"
              f"{'y' if run_info['entries'] == 1 else 'ies'} · ~{run_info.get('effort_min')} min"
              + (" · clubbed: " + " | ".join(closes) if closes else ""),
              file=sys.stderr, flush=True)
    print(json.dumps({"pick": task, "spec": str(spec_path),
                      "run": {**run_info, "closes": closes, "thin": thin},
                      "worktree_cmd": f"python3 cli.py worktree-start {project.name} --task-id {task['id']}",
                      # The instruction layer is one file: the skill the coding
                      # agent reads before touching the tree. No prompt.
                      "develop_skill": str(TEAM_ROOT / "skills" / "dev-team"
                                           / "references" / "develop.md")},
                     indent=2))
    # The pick executes what the planner decided. Priority and batching are the
    # planner's calls (it sees every signal); this only says whether THIS run was
    # planned in this cycle, using the run number the plan was stamped with.
    from team import research as research_mod
    lv = state.get("plan_review") or {}
    if lv.get("for_run") != seq:
        print(f"note: {research_mod.plan_review_line(project)} — run {seq} was not "
              "planned in this cycle, so priority and clubbing are the previous "
              "plan's. Step 2 is `devteam plan <project>`.", file=sys.stderr)
        if thin:
            print("note: this run is THIN and unplanned — one small fix for a whole "
                  "release, with no planner decision behind it.", file=sys.stderr)
    # stdout above is a machine payload (the orchestrator parses it) — but the
    # run should also hand the owner the page. stderr, so the JSON stays clean.
    print_page(project, "the queue this pick came from", file=sys.stderr)
    return 0


def cmd_tree(args: argparse.Namespace) -> None:
    """Deterministic view of the goal tree: vision → goals → milestones → leaves."""
    from team import tree as tree_mod
    project = resolve_project(args.project)
    if args.html:
        tree_mod.write(project, open_after=args.open)
        print(tree_mod.url(project))
        return
    model = tree_mod.build(project)
    print(tree_mod.render_text(model))
    tree_mod.write(project, open_after=args.open)
    print_page(project, "add --open to open it in the browser")


def cmd_goal(args: argparse.Namespace) -> int:
    """The team CHANGES the tree; the owner reviews afterwards (never waits).

    Every change stores the whole goals block before/after, so `revert` is exact
    and the audit line is readable by a non-engineer."""
    from team.core import save_json
    project = resolve_project(args.project)
    profile, state = profile_of(project), state_of(project)
    action = args.action
    pfile = pipeline_dir(project) / "profile.json"

    if action == "log":
        entries = state.get("tree_changes") or []
        if not entries:
            print("the plan has never been changed since it was written")
            return 0
        for e in entries[-int(args.limit or 20):]:
            flag = "reverted" if e.get("reverted") else (
                "seen" if e.get("reviewed") else "TO REVIEW")
            print(f"  [{flag}] {str(e.get('at'))[:16]} {e.get('action')} "
                  f"'{e.get('node')}' — {e.get('why')}")
        return 0
    if action == "verdict":
        mid = str(args.id or "").strip()
        if not mid or args.met not in ("yes", "no"):
            print("verdict needs --id <milestone> --met yes|no --evidence \"…\"")
            return 2
        if goals.milestone(profile, mid) is None:
            print(f"no such milestone: {mid}")
            return 2
        verdict = "done" if args.met == "yes" else "active"
        goals.record_verdict(state, mid, verdict,
                             str(args.evidence or ""), args.by or "agent",
                             project=project)
        save_state(project, state)
        print(f"verdict recorded: [{mid}] {'MET' if args.met == 'yes' else 'NOT MET'} — "
              f"{str(args.evidence or '')[:140]}")
        from team import tree as tree_mod
        tree_mod.write(project)
        return 0
    if action == "review":
        n = 0
        for e in state.get("tree_changes") or []:
            if not e.get("reviewed"):
                e["reviewed"], n = True, n + 1
        save_state(project, state)
        print(f"marked {n} plan change(s) as seen")
        from team import tree as tree_mod
        tree_mod.write(project)   # the page's banner clears with the review
        print_page(project, "change notice cleared")
        return 0
    if action == "revert":
        entries = [e for e in (state.get("tree_changes") or [])
                   if not e.get("reverted") and e.get("goals_before") is not None]
        if not entries:
            raise SystemExit("nothing to revert — no plan change is outstanding")
        last = entries[-1]
        profile["goals"] = last.get("goals_before") or {}
        last["reverted"] = True
        goals.change(state, "reverted by owner", str(last.get("node")),
                     f"undo of: {last.get('action')} — {last.get('why')}",
                     before=last.get("after") or "", after=last.get("before") or "",
                     by="owner")
        state["tree_changes"][-1]["reviewed"] = True
        save_json(pfile, profile)
        save_state(project, state)
        from team import tree as tree_mod
        tree_mod.write(project)
        print(f"reverted: {last.get('action')} '{last.get('node')}' — the plan is "
              f"back to how it was before that change")
        print(f"  (it was made because: {last.get('why')})")
        print_page(project, "the page shows the restored plan")
        return 0

    # ---- mutating actions below: snapshot first, then mutate, then record ----
    before = json.loads(json.dumps(profile.get("goals") or {}))
    if not before.get("milestones") and action != "add":
        raise SystemExit("this project has no plan yet — the owner must state the "
                         "long-term goal first (devteam onboard / profile['goals'])")
    node_id = args.id or ""
    if (str(getattr(args, "status", "") or "").lower() == "done"
            and str(getattr(args, "by", "agent") or "agent") != "owner"):
        why = goals.core_done_refusal(project)
        if why:
            raise SystemExit(
                f"refused: '{node_id}' cannot be done while the app's core journeys "
                f"are not proven on a device — {why}. Walk them "
                f"(`devteam ux-flow {project.name}`), or the owner says so with --by owner")

    def _new_id(title: str) -> str:
        import re as _re
        slug = _re.sub(r"[^a-z0-9]+", "-", (title or "branch").lower()).strip("-")
        taken = {n["id"] for n in goals.nodes(profile)}
        base, i = (slug or "branch")[:40], 2
        while slug in taken:
            slug = f"{base}-{i}"
            i += 1
        return slug

    if action == "add":
        parent = args.parent or "vision"
        title = args.title or ""
        if not title:
            raise SystemExit("goal add needs --title (what this branch is for)")
        kind = args.kind or ("goal" if parent == "vision" else "subgoal")
        if parent == "vision" and kind != "goal":
            raise SystemExit("a branch directly under the vision is a GOAL (an end "
                             "the product must reach for users) — use --kind goal, "
                             "or add the milestone under an existing goal")
        new = {"id": args.id or _new_id(title), "kind": kind,
               "title": title, "decided_by": "agent" if args.by == "agent" else "owner",
               "why": (args.why or "")[:300], "status": args.status or "active"}
        if args.outcome:
            new["outcome"] = args.outcome
        if args.measure:
            new["measures"] = [{"text": m} for m in args.measure]
        if args.phase:
            new["phase"] = args.phase
        kids = goals.holder_list(profile, parent)
        if kids is None:
            raise SystemExit(f"no branch '{parent}' to add under "
                             f"(known: {[n['id'] for n in goals.nodes(profile)]})")
        kids.append(new)
        node_id = new["id"]

    elif action in ("park", "set-status"):
        st = args.status or ("parked" if action == "park" else "")
        raw, _parent = goals.raw_node(profile, args.id or "")
        if raw is None:
            raise SystemExit(f"no goal or sub-goal with id '{args.id}' "
                             f"(known: {[n['id'] for n in goals.nodes(profile)]})")
        if st not in ("active", "pending", "done", "parked", "proposed"):
            raise SystemExit("status must be one of: active, pending, done, "
                             "parked, proposed")
        if st == "proposed" and str(raw.get("decided_by") or "") != "agent":
            # 'proposed' only means something for agent-authored branches; keep
            # the distinction honest instead of silently accepting anything.
            raise SystemExit("'proposed' is for agent-authored branches; "
                             "owner-set goals use active/pending/done/parked")
        raw["status"] = st
        node_id = args.id

    elif action == "retire":
        raw, parent = goals.raw_node(profile, args.id or "")
        if raw is None:
            raise SystemExit(f"no goal or sub-goal with id '{args.id}'")
        kids = goals.holder_list(profile, parent or "vision") or []
        if raw in kids:
            kids.remove(raw)
        node_id = args.id

    elif action == "reparent":
        raw, parent = goals.raw_node(profile, args.id or "")
        if raw is None:
            raise SystemExit(f"no goal or sub-goal with id '{args.id}'")
        if goals.raw_node(profile, args.parent or "")[0] is None:
            raise SystemExit(f"no branch '{args.parent}' to move it under")
        kids = goals.holder_list(profile, parent or "vision") or []
        if raw in kids:
            kids.remove(raw)
        (goals.holder_list(profile, args.parent or "vision") or []).append(raw)
        node_id = args.id

    elif action == "phase":
        raw, _parent = goals.raw_node(profile, args.id or "")
        if raw is None:
            raise SystemExit(f"no goal or sub-goal with id '{args.id}'")
        if args.phase not in (1, 2):
            raise SystemExit("--phase must be 1 (launch) or 2 (after launch); a "
                             "feature with no phase is not buildable, so it "
                             "cannot be cleared")
        raw["phase"] = args.phase
        node_id = args.id

    elif action == "update":
        raw, _parent = goals.raw_node(profile, args.id or "")
        if raw is None:
            raise SystemExit(f"no goal or sub-goal with id '{args.id}'")
        if args.title:
            raw["title"] = args.title
        if args.outcome:
            raw["outcome"] = args.outcome
        if args.measure:
            # --measure replaces the whole list: a branch whose measures still
            # describe a retired feature is worse than no measures at all.
            raw["measures"] = [{"text": m} for m in args.measure]
        if args.status:
            raw["status"] = args.status
        node_id = args.id
    else:
        raise SystemExit("goal needs an action: add | park | set-status | retire | "
                         "reparent | phase | revert | review | log")

    after = profile.get("goals") or {}
    human = {"add": f"added under {args.parent or 'vision'}",
             "park": "set aside", "set-status": f"status → {args.status}",
             "retire": "removed from the plan",
             "reparent": f"moved under {args.parent}",
             "phase": f"phase → {args.phase}",
             "update": "restated"}.get(action, action)
    e = goals.change(state, human, node_id, args.why or "(no reason given)",
                     before="", after="", by=args.by)
    e["goals_before"], e["goals_after"] = before, after
    if action in ("park", "set-status", "update") and args.status:
        goals.record_status_verdict(
            state, node_id, str(args.status), args.why or "(no reason given)",
            by=args.by, project=project)
    save_json(pfile, profile)
    save_state(project, state)
    from team import tree as tree_mod
    tree_mod.write(project)
    print(f"plan changed: {human} '{node_id}' (why: {e['why']})")
    print("the owner will see this on the next status/page — no approval needed; "
          f"`devteam goal {project} revert` undoes it")
    print_page(project, "shows this change under the plan/goal it belongs to")
    return 0


def cmd_align(args: argparse.Namespace) -> int:
    """Does this serve a goal? The verdict comes from an agent; code records it."""
    from team import align as align_mod
    project = resolve_project(args.project)
    if args.apply:
        entry = align_mod.apply_file(project, Path(args.apply))
        print(align_mod.line(entry))
        if entry["verdict"] in ("against", "gap"):
            print("\nOWNER, THIS ONE NEEDS YOUR EYES — the team is not hiding it: "
                  + ("this spends time against a goal you set."
                     if entry["verdict"] == "against" else
                     "the work may be right but the plan has no place for it; "
                     "the team changed the tree and is telling you here."))
        from team import tree as tree_mod
        tree_mod.write(project)
        print_page(project, "refreshed by this alignment record")
        return 1 if entry["verdict"] == "against" else 0
    request = args.request or ""
    if not request:
        raise SystemExit("align needs the request to judge as text, e.g.\n"
                         "  devteam align <project> \"add a dark mode toggle\"")
    task = None
    if args.task_spec:
        task = json.loads(task_spec_path(project, args.task_spec).read_text())
    prompt = align_mod.alignment_prompt(project, request, task)
    side = pipeline_dir(project) / "alignment-prompt.txt"
    side.write_text(prompt + "\n")
    (pipeline_dir(project) / "alignment-request.txt").write_text(request.strip() + "\n")
    print(prompt)
    print(f"\n[written to {side} — hand it to your agent, then:\n"
          f" python3 cli.py align {project} --apply <the json it wrote>]")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    """THE PLANNER — one agent, one job, run by step 2 of EVERY run.

    It looks at where the work is heading against fresh data, changes the plan
    when the plan no longer matches reality, maintains the queue (nothing vanishes
    without a verdict), and hands this run its task: the head of the queue. Its
    verdicts are advisory and always shown; the owner reviews it afterwards, never
    before. Deterministic collectors plus ONE synthesis call — and code validates
    every word of the result before anything is applied.
    """
    from team import research, doctor
    from team.core import agent_argv, role_cfg
    project = resolve_project(args.project)
    log = RunLog(project, "plan-" + today())
    # Shape before readiness: the middle tier is code's job, so the doctor this
    # plan runs and the plan itself judge the SAME tree (no "blocked" line for a
    # gap the next command would have closed in a millisecond).
    from team import goals as goals_mod
    goals_mod.ensure_shape(project, log)
    # The market is read before the plan is (owner rule 2026-12-08): a parity
    # app's rivals are refreshed when their inventory is older than the rule's
    # max age, so the planner never plans against a stale market.
    from team import strategy as strategy_mod, rivals as rivals_mod
    if (not args.apply_result and strategy_mod.stance_of(project) == "parity"
            and rivals_mod.due(project) and rivals_mod.market_terms(project)):
        try:
            rivals_mod.refresh(project, log=log)
        except SystemExit as e:
            log(f"rivals: refresh failed ({e}) — the plan reads what is on file")
    doctor.run_doctor(project, log)
    # ONE agent owns the plan, and it must always be able to run. If this host has
    # no synthesis command configured, the hand-off IS the normal path: write the
    # prompt for the host's own native agent (never an error, never a failed run).
    can_spawn = bool(agent_argv(role_cfg("product_synthesis"), "x", "product_synthesis"))
    if not args.no_llm and not args.apply_result and not can_spawn:
        print("no synthesis command configured — handing the review to your own "
              "native agent (prompt written below)")
    applied = True
    try:
        if args.apply_result:
            research.research_apply_file(project, Path(args.apply_result), log)
        else:
            applied = research.research_run(project, log,
                                            use_llm=not args.no_llm and can_spawn,
                                            focus=getattr(args, "focus", None),
                                            max_effort=getattr(args, "max_effort", None))
    except SystemExit as e:
        code = e.code
        if code in (0, None):
            return 0
        # The plan still stands — show the owner where things are, say plainly
        # that this cycle changed nothing, and let the run continue to its ask.
        print(f"plan review could not finish ({e})")
        print()
        print(research.plan_report(project, applied=False))
        print_page(project, "unchanged — the planner could not finish")
        return 2 if code == 2 else 1
    if not applied:
        print("nothing applied yet — the planner's prompt is ready for an agent:")
        print(f"  {pipeline_dir(project) / 'research-prompt.txt'}")
        print(f"then: devteam plan {project.name} --apply-result <the json it wrote>")
        print()
    print(research.plan_report(project, applied=bool(applied)))
    if not applied:
        print_page(project, "nothing applied yet — this is the plan as it stands")
        return 0
    from team import publish as publish_mod, tree as tree_mod
    tree_mod.write(project)          # the page the owner opens, this cycle's plan
    published = publish_mod.publish(project)
    print_page(project, "rewritten by this plan review", published=published)
    return 0 if (state_of(project).get("queue") or []) else 2


def cmd_status(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    profile = profile_of(project)
    state = state_of(project)
    from team import retire as retire_mod
    if retire_mod.is_retired(project):
        print(f"== {profile['name']} ==")
        print(retire_mod.line(project))
        print("This app is retired: nothing is planned, built, released or promoted. "
              f"`devteam unretire {project.name} --requested-by \"<owner's words>\"` brings it back.")
        return
    surfaces = scan.scan_surfaces(project)
    print(f"== {profile['name']} ==")
    print(f"repo:       {profile['repo_slug']} (branch {profile['main_branch']})")
    # Which tree is authoritative. A stale/diverged checkout has twice produced a
    # confident wrong answer ("we ship red" while origin shipped cyan), so the
    # distance from the delivery ref is stated on every status, not discovered later.
    from team.core import git_ref_state
    ref = git_ref_state(project)
    if ref.get("error") or not ref.get("ref_sha"):
        print(f"delivery:   {ref['ref']} unknown ({ref.get('error') or 'no ref'}) — reads fall back to the checkout")
    elif ref["stale"] or ref["ahead"]:
        kind = "DIVERGED" if ref["diverged"] else ("STALE" if ref["stale"] else "unpushed")
        print(f"delivery:   {kind} — checkout {ref['head']} is {ref['ahead']} ahead / "
              f"{ref['behind']} behind {ref['ref']} @ {ref['ref_sha']}")
        print(f"            project code is read from {ref['ref']}; "
              f"run `git -C {project} rebase origin/{profile['main_branch']}` to sync")
    else:
        print(f"delivery:   checkout matches {ref['ref']} @ {ref['ref_sha']}")
    # Where the work is going (deterministic, LLM-free): vision → milestone →
    # queue. A project with no goal tree prints a one-line goal-less notice.
    print(goals.goal_block(profile, state))
    # Is the plan still built on what main serves? An owner can change the project
    # outside the pipeline at any time (that is allowed — `devteam replan` adopts
    # it); what must never happen is a plan silently followed against a main it
    # was not built from.
    base = str(state.get("plan_base_sha") or "")
    if base and ref.get("ref_sha") and not str(ref["ref_sha"]).startswith(base[:12]):
        print(f"plan base:  {base} — main has moved to {str(ref['ref_sha'])[:12]}; "
              f"run `devteam replan {profile['name']}` (it adopts, never reverts)")
        # The sha says the plan is old; the COMMITS say what it is old about. A run
        # that reads only the hash cannot tell a landed queue entry from a design
        # commit that needs follow-up work, so the drift line quotes the commits
        # the plan never saw (the same list `replan` adopts and the planner gets as
        # signals.repo.commits.since_plan_base).
        from team.core import commit_summary, recent_commits
        moved = recent_commits(project, ref=ref["ref"], since=base, limit=4)
        if moved:
            print(f"            since base: {commit_summary(moved, limit=4)}")
    elif base:
        print(f"plan base:  {base} (the delivery ref the plan was built from)")
    # The plan is reviewed by one agent on every run (step 2). Show when that
    # last happened, so a skipped review is visible instead of silent.
    from team import research as research_mod
    print(research_mod.plan_review_line(project))
    if state.get("queue"):
        from team import scan as scan_mod
        # Plain: group the queue by the goal it serves, by TITLE not id — the
        # owner should not have to hold the codes in their head. Any branch counts
        # (work may serve a sub-goal deeper in the tree), not just milestones.
        # A shipped entry STAYS in the queue on purpose (removing it is the
        # planner's verdict, so no task vanishes silently) and the picker skips
        # it — but reporting it as "waiting" tells the owner work is pending that
        # is already on internal testing, so it is counted out and named.
        delivered = [q for q in state["queue"]
                     if scan_mod.already_delivered(q, state)]
        groups: dict[str, int] = {}
        for q in state["queue"]:
            if scan_mod.already_delivered(q, state):
                continue
            key = str(q.get("advances") or "").strip()
            groups[key] = groups.get(key, 0) + 1
        parts = []
        for mid, n in groups.items():
            node = goals.find_node(profile, mid) if mid else None
            what = node["title"] if node else (
                "off-goal (declared)" if mid == "none" else
                ("no goal declared" if not mid else mid))
            parts.append(f"{n} serving \"{what}\"")
        line = f"queue:      {len(state['queue']) - len(delivered)} waiting"
        if parts:
            line += " — " + "; ".join(parts)
        if delivered:
            line += (" · " + str(len(delivered)) + " already delivered (skipped "
                     "by the picker, dropped by the next plan review): "
                     + ", ".join(f"\"{q['label']}\"" for q in delivered))
        print(line)
    flags = state.get("admit_log") or []
    if flags:
        last_flag = flags[-1]
        print(f"admit:      {len(flags)} request(s) FLAGGED — nothing queued; last: "
              f"\"{str(last_flag.get('question') or '')[:90]}\" "
              f"({last_flag.get('who')} decides)")
    # A decision the nightly hands back is worthless in a log nobody opens. Say
    # whether it has somewhere to go — and how many are waiting — on every status.
    try:
        from team import mail as mail_mod
        st = mail_mod.status()
        data = mail_mod.inbox(project)
        waiting = [r for r in data["items"] if not r["sent_at"]]
        if not st["configured"] and waiting:
            fix = ("`devteam mail connect`" if st.get("transport") == "gmail-api"
                   else "`devteam mail set --to you@example.com`")
            print(f"mail:       !! {len(waiting)} decision(s) need you and the channel "
                  f"is not ready — {fix}")
        elif st["configured"]:
            print(f"mail:       {st['to_masked']} · {len(waiting)} unsent / "
                  f"{len(data['items'])} open")
    except Exception:
        pass
    # THE PRODUCT LAW — cheap on purpose (clauses + readiness only; the full
    # citation audit is `devteam law`): status is read every run, and a gate
    # nobody can see is a gate nobody fixes.
    try:
        from team import law as law_mod
        declared = law_mod.clauses(project)
        law_status, law_note = law_mod.readiness(project, profile)
        if law_status == "blocked":
            print("law:        !! not declared — write PRODUCT.md with the owner, "
                  "or waive it (`devteam law <p> --waive --requested-by \"…\"`)")
        elif not declared:
            print("law:        not declared — waived by the owner")
        else:
            bare = [q for q in (state.get("queue") or [])
                    if not str(q.get("law") or "").strip()
                    and str(q.get("kind") or "") not in ("release", "store")]
            line = f"{len(declared)} clause(s)"
            line += (f" · !! {len(bare)} queued with no clause (pick refuses them)"
                     if bare else " · every queued task names one")
            print("law:        " + line)
    except Exception:
        pass
    # THE APP'S JOB, on a device (owner rule 2026-12-01). Every done milestone is
    # UNPROVEN while this line is red: "done" was once "the file exists".
    try:
        from team import core_walk
        print("core:       " + core_walk.summary_line(project).replace("core job: ", ""))
        if not core_walk.status(project)["ok"]:
            done = [mid for mid, st in goals.status_of(profile, state).items()
                    if st == "done" and goals.milestone(profile, mid)]
            if done:
                print(f"            {len(done)} milestone(s) marked done are UNPROVEN "
                      "until the core journeys pass")
    except Exception as exc:
        print(f"core:       could not be read ({exc})")
    # PARITY (owner approval 2026-12-07): printed only for an app with two or
    # more clients — a single-client app has nothing to compare.
    try:
        from team import parity as parity_mod
        line = parity_mod.summary_line(project)
        if line:
            print(line)
    except Exception as exc:
        print(f"parity:     could not be read ({exc})")
    try:
        from team import usage as usage_mod
        print("usage:      " + usage_mod.line(project))
        from team import strategy as strategy_mod, rivals as rivals_mod
        print("strategy:   " + strategy_mod.line(project))
        print("            " + rivals_mod.line(project))
    except Exception as exc:
        print(f"usage:      could not be read ({exc})")
    # A branch can look finished because its list is empty. Say which ones, so the
    # next task is the gap rather than the next feature (team/closure.py).
    try:
        from team import closure

        built_gaps = [r for r in closure.audit(project) if r["built"] and not r["complete"]]
        if built_gaps:
            names = ", ".join(f"\"{r['title'][:44]}…\"" for r in built_gaps[:2])
            print(f"closure:    {len(built_gaps)} built branch(es) with NO evidence "
                  f"({names}) — the gap is the next task; `devteam closure {profile['name']}`")
    except Exception:
        pass
    print(f"targets:    {len(profile['targets'])} shipped-do: "
          f"{sum(1 for s in surfaces if s['status'] == 'shipped')} "
          f"animated: {sum(1 for s in surfaces if s['status'] == 'animated')} "
          f"unanimated: {sum(1 for s in surfaces if s['status'] == 'unanimated')}")
    for s in surfaces:
        risk = s.get("risk", "safe")
        mark = {"shipped": "✓", "animated": "≈", "unanimated": "·"}[s["status"]]
        warn = "  ⚠ supervised-only" if risk == "supervised" and s["status"] == "unanimated" else ""
        print(f"  {mark} {s['label']:<34} {s['status']}{warn}")
    last = state.get("last_run", {})
    if last:
        print(f"last run:   {last.get('date')} → {last.get('result')} {last.get('note','')[:80]}")
    # Test coverage is a plan gate now (team/research.py), so the owner and the next
    # agent must be able to see the numbers the planner is judged on. The stored
    # number is a snapshot from the LAST plan review, so a shipped run makes it
    # visibly wrong (v3.13.74 took unit 41% → 82% and status still said 41% — below
    # floor). Re-measure structurally over the delivery tree when the scan worktree
    # is exactly at origin/main (cheap: no Gradle); fall back to the snapshot when
    # it is not, rather than reporting a number from a different revision.
    from team import coverage as coverage_mod
    cov = coverage_mod.stored(project)
    scan_tree = project / ".pipeline" / "scan"
    ref_sha = ref.get("ref_sha")
    if scan_tree.is_dir() and ref_sha:
        from team.core import git
        head = git(["rev-parse", "HEAD"], cwd=scan_tree, timeout=30)
        if head.returncode == 0 and head.stdout.strip().startswith(ref_sha):
            fresh = coverage_mod.collect(scan_tree, profile)
            if fresh.get("status") == "ok":
                cov = fresh
    if cov:
        print("coverage:   " + coverage_mod.summary_line(cov).removeprefix("coverage: "))
    # What the STORE says is not visible in git or CI: a delivery can be green and
    # still rejected by Play policy (2026-11-04). One line, with its age, so the
    # owner and the next agent know whether anyone has actually looked.
    from team import store_status as store_status_mod

    print(store_status_mod.line(project))
    # The shipped build's release-candidate call: stated by every
    # shipped run, so it must be visible here too — and visibly answered once the
    # owner has said so (an ask nobody can see the answer to repeats).
    rel = latest_shipped_version(state)
    if rel:
        verdict = rc_verdict(state, rel)
        if verdict:
            who = "your override" if verdict.get("by") == "owner" else "the agent that made it"
            print(f"last release: v{rel} — release candidate "
                  f"{'✅ yes' if verdict.get('rc') else 'no'} ({who}) — "
                  f"{verdict.get('why') or verdict.get('note') or ''}")
        else:
            print(f"last release: v{rel} — release-candidate call not recorded yet "
                  f"(`devteam rc {project.name} --yes|--no` records the making agent's call)")
    # The owner can make promotion a standing consequence of a delivered release
    # candidate instead of a per-launch word. An armed app is a fact the next
    # agent must see, because it is the one place the team ships by itself.
    try:
        from team import autopromote as autopromote_mod
        print(autopromote_mod.line(project))
    except Exception:
        pass
    r = subprocess.run(["git", "log", "--oneline", "-1"], cwd=project,
                       capture_output=True, text=True)
    print(f"local HEAD: {r.stdout.strip()}")
    # An open brand change is a run in progress: the next agent must see which
    # step is owed instead of re-deriving the chain from a skill (owner,
    # 2026-11-01). Reads the state file, prints the single next command.
    try:
        from team import brand_change as brand_mod
        bstate = brand_mod.state(project)
        if bstate and bstate.get("state") not in (None, "published"):
            info = brand_mod.status(project)
            print(f"brand:      open at '{bstate.get('state')}' — {info.get('label')}"
                  + (f"  ⚠ {len(info['issues'])} gate issue(s)" if info.get("issues") else ""))
            print(f"  next:     {info.get('next')}")
    except Exception:
        pass
    # Trees on disk are a cache; a stopped attempt is a BRANCH. Report both, so
    # a session that died mid-run is visible to the next agent instead of living
    # only as a 230 MB directory nobody lists.
    try:
        from team import worktrees as worktrees_mod
        wsum = worktrees_mod.summary(project)
        if wsum["count"] or wsum["parked"]:
            line = f"worktrees:  {wsum['count']} dev tree(s), {wsum['mb']} MB"
            if wsum["over_cap"]:
                line += (f"  ⚠ over the cap of {worktrees_mod.TREE_CAP} — "
                         f"`devteam worktree-prune {project.name} --yes`")
            print(line)
            for p in wsum["parked"]:
                where = "at origin" if p["at_origin"] else "LOCAL ONLY"
                print(f"  ⏸ parked  {p['branch']} @ {p['sha']} ({p['age_days']}d, "
                      f"{where}) — an attempt that never shipped")
    except Exception:
        pass
    # Read-only: status never migrates, but the owner must know the project is
    # behind the team (the workflow's own step 0 fixes it).
    try:
        from team import adapt as adapt_mod
        todo = adapt_mod.needed(project)
        if todo:
            print(f"\nADAPT NEEDED ({len(todo)}): " + "; ".join(todo[:3])
                  + f"\n  the workflow's first step fixes this: devteam adapt "
                    f"{project.name}")
    except Exception:
        pass
    # What the team changed about the plan since the owner last looked, and the
    # honest alignment verdicts (both advisory: nothing is silently blocked).
    for block in (goals.review_block(state), goals.alignment_block(state)):
        if block:
            print("\n" + block)
    # Every run starts here — so the page URL is printed on every run, even the
    # ones that change nothing (the tree is regenerated by adapt/record).
    print_page(project)


def cmd_scan(args: argparse.Namespace) -> None:
    cmd_status(args)


def cmd_poll(args: argparse.Namespace) -> None:
    project = resolve_project(args.project)
    logs = sorted((pipeline_dir(project) / "runs").glob("*.log"))
    if not logs:
        print("no run logs yet")
        return
    lines = logs[-1].read_text().splitlines()
    print("\n".join(lines[-args.tail:]))


def cmd_firebase(args: argparse.Namespace) -> int:
    """Declare an app's Firebase App Distribution target — the QA channel the
    release workflow ships the DEBUG apk to.

    This is a CONFIG fact with no other owner: the profile is written by the team
    (`firebase` here, `adapt` elsewhere), never by hand. The app id is the value
    Firebase Console shows for a registered Android app — the registered package
    must equal the profile's `ci.package_name`, or App Distribution refuses the
    apk with a package mismatch, so that is checked before anything is written.

    It also decides whether the QA job is RENDERED at all: `devteam ci <project>
    --write` omits it for a project with no `ci.firebase`.
    """
    from team.core import load_json, save_json

    project = resolve_project(args.project)
    pdir = pipeline_dir(project)
    profile = profile_of(project)
    ci = dict(profile.get("ci") or {})
    fb = dict(ci.get("firebase") or {})
    if args.app_id:
        fb["app_id"] = args.app_id.strip()
    if args.groups is not None:
        fb["groups"] = args.groups.strip()
    if not fb.get("app_id"):
        raise SystemExit("firebase needs --app-id (Firebase Console > App Distribution > app)")
    package = str(ci.get("package_name") or "").strip()
    app_id = str(fb["app_id"])
    ci["firebase"] = fb
    if args.debug_task:
        ci["debug_task"] = args.debug_task.strip()
    if args.debug_apk:
        ci["debug_apk"] = args.debug_apk.strip()
    profile["ci"] = ci
    conns = dict(profile.get("connections") or {})
    conn = dict(conns.get("firebase") or {})
    conn["app_id"] = app_id
    if args.project_id:
        conn["project_id"] = args.project_id.strip()
        num = app_id.split(":")[1] if app_id.count(":") >= 1 else ""
        if num.isdigit():
            conn["project_number"] = num
    conns["firebase"] = conn
    profile["connections"] = conns
    save_json(pdir / "profile.json", profile)
    print(f"firebase: {project.name} → app {app_id}"
          f", groups {fb.get('groups') or '— (console only)'}"
          f"{', project ' + conn.get('project_id', '') if conn.get('project_id') else ''}")
    if package:
        print(f"  registered package must be {package} — App Distribution refuses any other")
    print(f"  render it into CI now: devteam ci {project.name} --write "
          "(adds the debug→Firebase job)")
    return 0


def cmd_runner(args: argparse.Namespace) -> int:
    """Declare the machine a project's release workflow may build on.

    This is a CONFIG fact with no other owner — the profile is written by the
    team, never by hand — and it exists because GitHub can refuse to start a
    PAID job (a $0 Actions budget did exactly that on 2026-11-16) while leaving
    self-hosted jobs alone, since their minutes are not metered. With a machine
    declared, `release` re-dispatches the same workflow there and Play internal
    testing is updated by the real signed AAB instead of the run dying red.

    The labels must match what the runner registered itself with
    (`./config.sh --labels ...`); `self-hosted` is always implied by GitHub, so
    the conventional declaration is "self-hosted, macOS, ARM64, devteam".
    """
    from team.core import save_json
    from team import ci as ci_module

    project = resolve_project(args.project)
    pdir = pipeline_dir(project)
    profile = profile_of(project)
    ci = dict(profile.get("ci") or {})
    if args.clear:
        ci.pop("self_hosted", None)
        profile["ci"] = ci
        save_json(pdir / "profile.json", profile)
        print(f"runner: {project.name} — no machine declared; releases build on "
              f"{ci_module.CLOUD_RUNNER} only")
        return 0
    labels = [l.strip() for l in str(args.labels or "").split(",") if l.strip()]
    if not labels:
        raise SystemExit("runner needs --labels (the labels the runner registered with, "
                         "e.g. 'self-hosted,macOS,ARM64,devteam') or --clear")
    ci["self_hosted"] = labels
    profile["ci"] = ci
    save_json(pdir / "profile.json", profile)
    print(f"runner: {project.name} → {', '.join(labels)}")
    print(f"  workflow must be re-rendered to carry the selector: "
          f"devteam ci {project.name} --write")
    print(f"  and a runner with those labels must be online: "
          f"gh api repos/{profile.get('repo_slug', '<slug>')}/actions/runners")
    return 0


def cmd_schedules(args: argparse.Namespace) -> None:
    """Owner-visible schedule map: one run a day (from 02:00) for every registered app."""
    if getattr(args, "remove", None):
        project = resolve_project(args.remove)
        scheduler.uninstall_launchd(project.name)
        print(f"Removed nightly schedule for {project.name} (app remains in dev-team in manual mode).")
        return
    if getattr(args, "rebalance", False):
        jobs = scheduler.list_installed_jobs()
        before = {j["project"]: j["slots"] for j in jobs}
        plan = scheduler.rebalance([j["project"] for j in jobs if j["project"]])
        changed = [n for n, slots in plan.items() if before.get(n) != slots]
        print(f"Rebalanced {len(plan)} app(s): {scheduler.RUNS_PER_DAY} run(s)/day each "
              f"inside {scheduler.WINDOW_START_HOUR:02d}:00–"
              f"{scheduler.WINDOW_END_HOUR:02d}:00 "
              f"({len(changed)} schedule(s) updated).")
    jobs = scheduler.list_installed_jobs()
    if not jobs:
        print("no auto schedules registered — all projects run manually")
        return
    gap = scheduler.plan_gap_minutes(len(jobs))
    print(f"window {scheduler.WINDOW_START_HOUR:02d}:00–{scheduler.WINDOW_END_HOUR:02d}:00 · "
          f"{scheduler.RUNS_PER_DAY} run(s)/app/day · "
          f"{gap:.0f} min between consecutive machine-wide runs")
    if gap < scheduler.MIN_GAP_MIN:
        print(f"⚠ {len(jobs)} apps cannot all clear {scheduler.MIN_GAP_MIN} min; an "
              "overlapping run is skipped (tolerated — each app still gets its "
              "other runs that night).")
    live = scheduler.live_names([j["project"] for j in jobs if j["project"]])
    if live and not getattr(args, "rebalance", False):
        scheduler.assign_days(live)          # a new app gets its day; others keep theirs
    for job in sorted(jobs, key=lambda j: (j["project"] or j["label"]).lower()):
        slots = ", ".join(f"{h:02d}:{m:02d}" for h, m in job["slots"])
        ok = (len(job["slots"]) == scheduler.RUNS_PER_DAY
              and all(scheduler.in_window(h, m) for h, m in job["slots"]))
        name = job['project'] or job['label']
        _, why = scheduler.is_due(name) if job['project'] else (True, "")
        if job['project'] and not scheduler.live_names([name]):
            why = f"RETIRED — schedule left over; `devteam retire {name}` removes it"
        print(f"{'  ⚠' if not ok else '   '} {name:<18} {slots}  {why}")
        if job['project'] and name in live:
            g_ok, g_why = scheduler.gap_check(name)
            print(f"     {'⚠ ' if not g_ok else ''}{g_why}")
        if not ok:
            print(f"     needs {scheduler.RUNS_PER_DAY} runs inside the window — "
                  "`devteam schedules --rebalance` fixes it")
    if live:
        print("next 7 days (each app on its own day of the cycle):")
        for d, names in scheduler.week_map(live):
            print(f"    {d.strftime('%a %d %b')}  {', '.join(names) or '—'}")
    print("(default trigger is MANUAL; auto is opt-in per project via "
          "`devteam setup --schedule auto`; re-space everything with "
          "`devteam schedules --rebalance`)")


def cmd_due(args: argparse.Namespace) -> int:
    """Exit 0 when the app's nightly is due today, 3 when it is not (nightly.sh
    skips the orchestrator then), 4 when the app is retired (nightly.sh stops).
    `--mark` records today as its last run."""
    name = args.project
    from team.retire import is_retired, line as retired_line
    try:
        if is_retired(resolve_project(name)):
            print(f"{name}: {retired_line(resolve_project(name))}")
            return 4
    except SystemExit:
        pass
    if args.mark:
        scheduler.mark_run(name)
        print(f"{name}: last run recorded as today")
        return 0
    due, why = scheduler.is_due(name)
    print(f"{name}: {why}")
    return 0 if due else 3


def cmd_retire(args: argparse.Namespace) -> int:
    """Officially retire an app — see team/retire.py."""
    from team import retire
    project = resolve_project(args.project)
    if retire.is_retired(project):
        print(f"{project.name}: already {retire.line(project)}")
        return 0
    retire.retire(project, requested_by=args.requested_by, why=args.why or "")
    print(f"{project.name}: {retire.line(project)}")
    print("  auto-promotion off · nightly schedule removed · left out of digest, "
          "site, sweeps and schedules · per-app commands refuse it")
    return 0


def cmd_strategy(args: argparse.Namespace) -> int:
    """THE STRATEGY — passion project or competitor parity (team/strategy.py)."""
    from team import strategy
    project = resolve_project(args.project)
    if args.passion or args.parity:
        stance = "passion" if args.passion else "parity"
        strategy.set_stance(project, stance, requested_by=args.requested_by or "",
                            why=args.why or "")
    elif args.rebuild:
        if strategy.stance_of(project) != "parity":
            print(f"{project.name}: a passion project has no parity rebuild", file=sys.stderr)
            return 2
        strategy.open_rebuild(project, requested_by=args.requested_by or "")
    print(f"{project.name}: {strategy.line(project)}")
    rows = (strategy.parity_of(project).get("rows") or [])
    if args.show and rows:
        for r in rows:
            print(f"  [{r.get('ours','?'):8}] {r.get('feature','')} — "
                  f"{', '.join(map(str, r.get('competitors') or []))[:60]}"
                  + (f"  → {r.get('ref')}" if r.get("ref") else "")
                  + (f"  ({r.get('why')})" if r.get("ours") == "refused" else ""))
    if strategy.rebuild_due(project):
        print(f"  next: devteam plan {project.name}   (the result carries the parity matrix)")
    return 0


def cmd_unretire(args: argparse.Namespace) -> int:
    from team import retire
    project = resolve_project(args.project)
    if not retire.is_retired(project):
        print(f"{project.name}: not retired")
        return 0
    retire.unretire(project, requested_by=args.requested_by)
    print(f"{project.name}: back in the team. Its nightly is NOT reinstalled — "
          f"`devteam setup {project.name} --schedule auto` does that; auto-promotion "
          "stays off until `devteam autopromote --on`.")
    return 0


def cmd_capabilities(args: argparse.Namespace) -> int:
    """What the team can do, and whether THIS project is wired for it.

    A capability that lands as a new command is invisible to `adapt` (which
    compares data shape), so a project can run green for months without it. This
    is the table that says so out loud.
    """
    project = resolve_project(args.project)
    from team import capabilities as cap_mod
    rows = cap_mod.review(project)
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2))
        return 0
    print(f"== {project.name} ==")
    for r in rows:
        mark = {"ok": "✓", "n/a": "·"}.get(r["status"], "!")
        print(f"  {mark} {r['id']}: {r['status']} — {r['detail']}")
        if r["status"] not in ("ok", "n/a"):
            print(f"      what: {r['what']}")
            print(f"      why:  {r['why']}")
            print(f"      fix:  see `devteam adapt {project.name}` (it writes the "
                  f"ask and any draft) "
                  f"{'— owner-approved' if r['owner_approved'] else ''}")
    if all(r["status"] in ("ok", "n/a") for r in rows):
        print("  every capability the team ships is wired for this project")
    return 0 if all(r["status"] in ("ok", "n/a") for r in rows) else 1


def cmd_analytics(args: argparse.Namespace) -> int:
    """Does the app record what the PLANNER needs to decide where it goes?

    The gate `doctor` runs, on demand and in full: the declared contract, the
    delivered tree, and the property's own 30-day event table, side by side. A
    missing number is never reported as a zero — it is reported as a declaration
    gap, a code gap, or a live gap, because the fix for each is different.
    """
    project = resolve_project(args.project)
    from team import analytics as analytics_mod

    profile = profile_of(project)

    if args.draft:
        events, why = analytics_mod.live_events(project, profile)
        if events is None:
            print(f"analytics: cannot draft — {why}")
            return 1
        proposal = analytics_mod.draft(profile, events)
        dest = pipeline_dir(project) / "analytics-draft.json"
        save_json(dest, proposal)
        print(json.dumps(proposal, indent=2))
        print(f"\n== drafted from {len(events)} event names → {dest}")
        print("   confirm the words, then write it:")
        print(f"   python3 cli.py analytics {project.name} --declare {dest}")
        return 0

    if args.forget_ga4:
        pf, note = analytics_mod.forget_ga4(project)
        print(f"analytics: {note}")
        if pf is None:
            return 2
        print(f"   wrote {pf} — commit it; the profile is what `doctor` reads.")
        profile = profile_of(project)

    if args.declare:
        try:
            decl = json.loads(Path(args.declare).read_text())
        except (OSError, json.JSONDecodeError) as exc:
            print(f"analytics: cannot read {args.declare}: {exc}", file=sys.stderr)
            return 2
        if not isinstance(decl, dict) or decl.get("mode") not in ("measured", "none"):
            print("analytics: the declaration needs {\"mode\": \"measured\"|\"none\", …}",
                  file=sys.stderr)
            return 2
        pf = analytics_mod.write_declaration(project, decl)
        print(f"analytics: declared in {pf}")
        print("   commit it — the declaration is what `doctor` and the planner read.")

    result = analytics_mod.audit(project, profile, live=not args.no_live)
    if args.json:
        print(json.dumps(result, indent=2, default=list))
        return 0 if not result["blocked"] else 1

    print(f"== {project.name} — analytics contract ==")
    print(f"   delivery: {result['delivery_ref']}  ·  mode: {result['mode'] or 'UNDECLARED'}")
    tree = result["tree"]
    print(f"   tree: SDK {'✓' if tree.get('sdk') else '·'}  tracker "
          f"{'✓' if tree.get('tracker') else '·'}  billing "
          f"{'✓' if tree.get('billing') else '·'}")
    for c in result["checks"]:
        mark = {"ok": "✓", "blocked": "✗", "warn": "!", "unknown": "?"}[c["status"]]
        print(f"   {mark} {c['id']} — {c['detail']}")
        if c["status"] in ("blocked", "warn") and c.get("fix"):
            print(f"       fix: {c['fix']}")
    for line in result["findings"]:
        print(f"   · {line}")
    if result["blocked"]:
        tail = ("nothing may leave the device" if result["mode"] == "none"
                else "the planner would read a zero the app never recorded")
        print(f"\n   BLOCKED: {len(result['blocked'])} gap(s) — {tail}")
        return 1
    print("\n   the contract holds")
    return 0


def cmd_coverage(args: argparse.Namespace) -> int:
    """Unit and UI test coverage over the SHIPPED tree — the numbers the planner gates on.

    Deterministic and cheap: file-level reach of the test sets, with real JaCoCo line
    coverage substituted when the project already produces a report. Reads origin/main
    (the scan worktree), never the owner's checkout.
    """
    project = resolve_project(args.project)
    from team import coverage as coverage_mod
    from team import scan as scan_mod
    from team.core import profile_of
    tree = scan_mod.origin_tree(project)
    sig = coverage_mod.collect(tree, profile_of(project))
    if getattr(args, "json", False):
        print(json.dumps(sig, indent=2))
        return 0 if not sig.get("below_floor") else 1
    print(f"== {project.name} ==")
    print("  " + coverage_mod.summary_line(sig))
    for leg in ("unit", "ui"):
        d = sig.get(leg) or {}
        if d.get("missing_examples"):
            print(f"  {leg}: not reached by any test (e.g.) " + ", ".join(d["missing_examples"]))
    if sig.get("status") != "ok":
        print(f"  status: {sig.get('status')} — {sig.get('note')}")
    return 0 if not sig.get("below_floor") else 1


def cmd_ux_plan(args: argparse.Namespace) -> int:
    """Which screens need a UX audit — decided by fingerprints, not by calendar."""
    project = resolve_project(args.project)
    from team import ux_audit, ux_video
    p = ux_audit.plan(project)
    v = ux_video.plan(project)
    if getattr(args, "json", False):
        print(json.dumps({**p, "video": v}, indent=2))
        return 0
    print(f"== {project.name} ==")
    print(ux_audit.report(p))
    if v["rows"]:
        print(ux_video.report(v))
    return 0


def cmd_ux_video(args: argparse.Namespace) -> int:
    """Record declared flows on the app and react to the motion, not just the pixels."""
    project = resolve_project(args.project)
    log = RunLog(project, "ux-video-" + today())
    from team import ux_audit, ux_video
    res = ux_video.run(project, only=getattr(args, "flow", None),
                       everything=getattr(args, "all", False), log=log,
                       avd=getattr(args, "avd", None),
                       keep_emulator=getattr(args, "keep_emulator", False),
                       record_only=getattr(args, "record_only", False),
                       via=getattr(args, "via", "gemini"),
                       re_record=getattr(args, "re_record", False))
    for r in res["recorded"]:
        print(f"\n== recorded {r['flow']} — {r['seconds']}s, {r['bytes'] // 1024} KB ==")
        for a in r["actions"]:
            print(f"  · {a}")
        for d in r.get("dead_taps") or []:
            print(f"  ⚠ DEAD TAP — {d['action']}: the screen did not change")
        ins = r.get("insets") or {}
        if ins:
            hits = ins.get("collisions") or []
            print(f"  insets: status bar {ins.get('status_bar_px', 0)}px, nav bar "
                  f"{ins.get('nav_bar_px', 0)}px · "
                  + (f"{len(hits)} label(s) INSIDE the status bar: "
                     + ", ".join(h["label"] for h in hits[:3]) if hits else "no content collisions"))
    for r in res["reacted"]:
        print(f"\n== {r['id']} (surface {r['surface']}) — judged from {r.get('evidence','video')}"
              f" · {r['panels']} panels every {r['sample_every_s']:g}s ==")
        for x in r.get("reactions") or []:
            print(f"  {x.get('at', ''):6} {x.get('line', '')}")
        if r.get("premium"):
            print("  premium: " + " · ".join(
                t for t in (ux_audit.as_line(x) for x in r["premium"][:3]) if t))
        for g in r.get("gripes") or []:
            elem = f" [{g.get('element')}]" if g.get("element") else ""
            print(f"  {'🚨' if g['severity'] == 'P0_BLUNDER' else '⚠️ ' if g['severity'] == 'P1_DEGRADED' else '✦'} "
                  f"{g['id']} [{g['severity']}]{elem} {g['line']}")
        if r.get("verdict"):
            print(f"  verdict: {r['verdict']}")
    for s in res["skipped"]:
        print(f"~ skipped {s['id']}: {s['reason']}")
    for f in res["failed"]:
        print(f"✗ failed {f['id']}: {f['reason']}")
    if not res["recorded"] and not res["reacted"] and not res["skipped"] and not res["failed"]:
        print("nothing to record: every declared flow is current "
              "(recordings are only re-taken when their screens change)")
    print(f"\nflow(s) planned {res['planned']} · recorded {len(res['recorded'])} · "
          f"judged {len(res['reacted'])} · skipped {len(res['skipped'])} · "
          f"stored in .pipeline/ux_audit.json")
    return 1 if res["failed"] else 0


def cmd_flow_peer(args: argparse.Namespace) -> int:
    """The other reader, through the real API: accept, share, handover, return."""
    project = resolve_project(args.project)
    from team import flow_peer
    return flow_peer.main(project, args)


def cmd_digest(args: argparse.Namespace) -> int:
    """The owner's weekly page in an email: core job, users, shipped — per app."""
    from team import digest
    from team.report import projects
    apps = projects()
    if not getattr(args, "send", False):
        subject, body = digest.build(apps)
        print(subject)
        print()
        print(body)
        return 0
    try:
        res = digest.send(apps, force=getattr(args, "force", False),
                          dry_run=getattr(args, "dry_run", False))
    except Exception as exc:
        print(f"digest: not sent — {exc}")
        return 1
    print(f"digest: {res['status']}" + (f" — {res.get('subject') or res.get('why')}"))
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    """The usage check (owner rule 2026-12-01), and the owner's answer to it."""
    project = resolve_project(args.project)
    from team import usage
    if getattr(args, "continue_until", None):
        rec = usage.record_continue(project, args.continue_until,
                                    getattr(args, "requested_by", "") or "")
        print(f"usage: {project.name} continues until {rec['continue_until']} "
              f"(owner: {rec['requested_by'][:100]})")
        return 0
    c = usage.check(project)
    print(f"usage: {project.name} — {usage.line(project)}")
    if c["due"]:
        usage.ask_owner(project, c)
        print("  asked the owner: continue / rebuild / drop (mailed by the run's "
              "`mail send`); no new feature milestone opens until they answer")
    return 1 if c["due"] else 0


def cmd_checkup(args: argparse.Namespace) -> int:
    """The one-time core check-up: is the app's job done on a phone today?"""
    project = resolve_project(args.project)
    log = RunLog(project, "checkup-" + today())
    poster = (getattr(args, "camera_poster", None) or "").strip()
    if poster:
        os.environ["DEVTEAM_CAMERA_POSTER"] = str(Path(poster).expanduser())
    from team import core_walk
    res = core_walk.checkup(project, log=log, avd=getattr(args, "avd", None))
    core = res.get("core") or {}
    print(f"CHECKUP {project.name}: {res['status'].upper()}")
    for fid, why in (core.get("flows") or {}).items():
        print(f"  {'✓' if why == 'ok' else '✗'} {fid}: {why}")
    if res.get("why"):
        print(f"  {res['why']}")
    for label in res.get("queued") or []:
        print(f"  queued at the head: {label}")
    return 0 if res["status"] == "passed" else 1


def cmd_ux_flow(args: argparse.Namespace) -> int:
    """Goal-declared journeys, navigated by a vision model, judged as a person."""
    project = resolve_project(args.project)
    log = RunLog(project, "ux-flow-" + today())
    from team import ux_audit, ux_flow
    poster = (getattr(args, "camera_poster", None) or "").strip()
    if poster:
        os.environ["DEVTEAM_CAMERA_POSTER"] = str(Path(poster).expanduser())
        log(f"~ ux-flow: camera poster {Path(poster).expanduser()} (the emulator's "
            f"virtual-scene wall)")
    res = ux_flow.run(project, only=getattr(args, "flow", None), log=log,
                      avd=getattr(args, "avd", None),
                      keep_emulator=getattr(args, "keep_emulator", False),
                      max_steps=getattr(args, "max_steps", None),
                      via=getattr(args, "via", "api"),
                      replay=not getattr(args, "no_replay", False),
                      worktree=(Path(args.worktree).expanduser()
                                if getattr(args, "worktree", None) else None))
    if not res["planned"]:
        print(ux_flow.status_report(project))
        return 0
    for r in res["run"]:
        mark = "✅" if r["goal_reached"] else "❌"
        print(f"\n== {r['flow']} ({r['surface'] or 'no surface'}) — {mark} "
              f"{r['outcome']} in {len(r['steps'])} step(s) ==")
        print(f"  goal: {r['goal']}")
        for s in r["steps"]:
            print(f"  {s['n']:2}. {s['did']} → {s['then']}")
        for d in r.get("dead_taps") or []:
            print(f"  ⚠️  DEAD CONTROL — {d['label']!r} on {d['screen'] or 'screen'}")
        for c in r.get("crashes") or []:
            print(f"  🚨 CRASH — {c}")
        for x in r.get("reactions") or []:
            kind = f" [{x.get('kind')}]" if x.get("kind") else ""
            print(f"  {x.get('at', ''):8} {x.get('line', '')}{kind}")
            if x.get("still"):
                print(f"           frame: {x['still']}")
        if r.get("video"):
            print(f"  video: {r['video']}")
        if r.get("model_calls"):
            print(f"  model calls: {r['model_calls']}")
            cost = (r.get("model") or {}).get("cost") or {}
            rp = r.get("replay") or {}
            if cost or rp:
                print(f"  cost: {cost.get('text_calls', 0)} text + "
                      f"{cost.get('image_calls', 0)} image call(s), "
                      f"~{cost.get('est_in', 0)} input tokens · "
                      + ", ".join(f"{k}×{v}" for k, v in (cost.get('by_model') or {}).items())
                      + f" · replayed {rp.get('replayed_steps', 0)} step(s)"
                      + (f", diverged at {rp['diverged_at']}" if rp.get('diverged_at') else "")
                      + f" · judgement: {r.get('judged', '?')}")
        if r.get("premium"):
            print("  premium: " + " · ".join(
                t for t in (ux_audit.as_line(x) for x in r["premium"][:3]) if t))
        for d in r.get("defects") or []:
            elem = f" [{d.get('element')}]" if d.get("element") else ""
            print(f"  · {d.get('severity', '')}{elem} {d.get('line', '')}")
        if r.get("verdict"):
            print(f"  verdict: {r['verdict']}")
        if r.get("model_error"):
            print(f"  ~ the judge could not run: {r['model_error']}")
        if not r["goal_reached"] and r.get("reason"):
            print(f"  why it stopped: {r['reason']}")
    for f in res["failed"]:
        print(f"✗ failed {f['id']}: {f['reason']}")
    # THIS IS THE RELEASE AUDIT (owner policy 2026-11-10). A walk that stopped at
    # a wall is a failed audit, so it must leave a non-zero exit code behind —
    # the gate cannot be talked past by a fluent closing note.
    stuck = [r.get("flow") for r in res["run"] if not r.get("goal_reached")]
    # A BLOCKED WALK IS THE OWNER'S, NOT THE DEVELOPER'S. Say it in a block nobody
    # can mistake for a product verdict, and give the one action that unblocks it
    # (owner, 2026-11-10: "if ux flow get block it should let me know, I can help
    # unblock").
    owner_blocked = [r for r in res["run"] if r.get("unblock") and not r.get("goal_reached")]
    if owner_blocked:
        print("\n" + "=" * 70)
        print("🖐  NEEDS YOU — the ux-flow audit is BLOCKED, not failing")
        for r in owner_blocked:
            print(f"   {r.get('flow')}: {str(r.get('reason') or '')[:160]}")
            print(f"   unblock: {r['unblock']}")
        print("   When it is done, tell the agent (e.g. \"signed in\" / \"device ready\")")
        print("   and it re-walks the same journeys.")
        print("=" * 70)
    if stuck:
        print(f"\n✗ ux-flow audit NOT passed — {len(stuck)} journey(s) never reached "
              f"their goal: {', '.join(str(s) for s in stuck)}. Release refuses until "
              f"each walk reaches its goal.")
    print(f"\nflow(s) audited {len(res['run'])}/{res['planned']} · stored in "
          f".pipeline/ux_audit.json")
    if owner_blocked:
        return 2  # blocked on a human, distinct from "the app failed"
    return 1 if (res["failed"] or stuck) else 0


def cmd_ux_audit(args: argparse.Namespace) -> int:
    """One neutral first-use reaction over the screens this run actually touched."""
    project = resolve_project(args.project)
    log = RunLog(project, "ux-audit-" + today())
    from team import ux_audit
    res = ux_audit.run_audit(project, only_scene=getattr(args, "scene", None),
                             everything=getattr(args, "all", False),
                             capture_emulator=True, log=log,
                             avd=getattr(args, "avd", None),
                             device=not getattr(args, "no_device", False))
    if not res["targets"]:
        print("nothing to audit: no screen changed since its last audit "
              "(unchanged screens cost $0.00)")
        return 0
    for r in res["audited"]:
        print(f"\n== {r['label']} (scene {r['scene'] or '—'}) ==")
        for x in r.get("reactions") or []:
            print(f"  {x.get('at','')}  {x.get('line','')}")
        if r.get("premium"):
            print("  premium: " + " · ".join(
                t for t in (ux_audit.as_line(x) for x in r["premium"][:3]) if t))
        for g in r.get("gripes") or []:
            sev = g.get("severity", "")
            elem = f" [{g.get('element')}]" if g.get("element") else ""
            if sev == "P0_BLUNDER":
                print(f"  🚨 {g['id']} [P0 BLUNDER]{elem} {g['line']}")
            elif sev == "P1_DEGRADED":
                print(f"  ⚠️  {g['id']} [P1 DEGRADED]{elem} {g['line']}")
            else:
                print(f"  ✦ {g['id']} [{g.get('kind', 'polish')}]{elem} {g['line']}")
        if r.get("verdict"):
            print(f"  verdict: {r['verdict']}")
    for s in res["skipped"]:
        print(f"~ skipped {s['label']}: {s['reason']}")
    print(f"\naudited {len(res['audited'])}/{res['targets']} screen(s) · "
          f"stored in .pipeline/ux_audit.json")
    return 0 if res["audited"] or not res["targets"] else 1


def cmd_market(args: argparse.Namespace) -> int:
    """Tavily web & market research for an app thesis, feature, or design pattern."""
    project = resolve_project(args.project)
    log = RunLog(project, "market-" + today())
    from team import tavily
    query = (args.query or "").strip()
    if not query:
        profile = profile_of(project)
        query = (profile.get("goals") or {}).get("vision", "").strip()
        if not query:
            raise SystemExit("provide a query or topic, e.g.:\n"
                             f"  devteam market {project.name} \"competitor features\"")
    report = tavily.search_market(project, query, search_depth=args.depth,
                                  max_results=args.results, log=log)
    if report.get("status") == "error":
        print(f"ERROR: {report.get('error')}", file=sys.stderr)
        return 1
    print(f"\nMarket Research: {query}")
    if report.get("answer"):
        print(f"\nSummary:\n{report['answer']}\n")
    print(f"Sources ({report.get('results_count', 0)}):")
    for r in report.get("results", [])[:5]:
        print(f" - {r.get('title')}: {r.get('url')}")
    print(f"\nSaved to .pipeline/market/report.json (folded into research signals)")
    return 0


def cmd_design(args: argparse.Namespace) -> int:
    """RETIRED (owner directive 2026-11-09): docs/design.md is not a design source.

    The Stitch project and its exported screens are the only visual authority.
    Kept as a named function so an old script fails with a sentence, not a
    traceback.
    """
    print("`devteam design` is retired: there is no docs/design.md. The Stitch "
          "project + docs/stitch/screens/<id>/ are the design source.")
    return 0


def _design_task(project: Path, key: str) -> dict:
    """A task spec if it has been picked, else the queue entry with that label."""
    try:
        spec = task_spec_path(project, key)
    except SystemExit:
        spec = None
    if spec is not None and spec.is_file():
        return load_json(spec) or {}
    for q in state_of(project).get("queue") or []:
        if str(q.get("label") or "") == key:
            t = q.get("target")
            targets = t if isinstance(t, list) else ([t] if t else [])
            return {"surface": {"label": q.get("label"), "targets": targets},
                    "problem": q.get("problem"), "user_sees": q.get("user_sees"),
                    "reason": q.get("reason"), "done_when": q.get("done_when")}
    raise SystemExit(f"no task spec or queue entry named '{key}' "
                     f"(known: {[q.get('label') for q in state_of(project).get('queue') or []]})")


def cmd_design_system(args: argparse.Namespace) -> int:
    """The app's LOCAL design system — see team/design_system.py."""
    project = resolve_project(args.project)
    from team import design_system as ds, publish
    if args.export:
        wt_ = Path(args.worktree).resolve() if args.worktree else None
        r = ds.export(project, root=wt_)
        print(f"design-system: {r['components']} component(s), {r['colors']} colour(s), fonts {r['fonts'] or 'none named'} → {ds.SYSTEM_DIR}/")
        if args.commit:
            out = publish.commit_paths(project, [ds.SYSTEM_DIR + "/tokens.json", ds.SYSTEM_DIR + "/COMPONENTS.md",
                                                 ds.SYSTEM_DIR + "/README.md"],
                                       "design: export the local design system (tokens + component catalogue)")
            print("committed:", out)
    print(f"{project.name}: system paths {ds.system_paths(project) or 'none found'}; "
          f"exported {'yes' if ds.exported(project) else 'NO — run --export'}")
    if args.check:
        wt = Path(args.check).resolve()
        from team.designer import diff_ui_summary
        probs = ds.check_diff(project, wt, args.base, [f for f in subprocess.run(
            ["git", "diff", "--name-only", args.base], cwd=wt, capture_output=True, text=True).stdout.split() if f.endswith(".kt")])
        print("check:", "composed from the design system" if not probs else "\n  " + "\n  ".join(probs))
        return 1 if probs else 0
    return 0


def cmd_design_direction(args: argparse.Namespace) -> int:
    """One art direction per app — see team/design_direction.py."""
    project = resolve_project(args.project)
    from team import design_direction as dd
    from team.core import profile_root
    prof_path = profile_root(project) / ".pipeline" / "profile.json"
    if args.approve or args.redo:
        if not args.requested_by:
            raise SystemExit("--approve/--redo record the owner's judgement: pass --requested-by \"<their words>\"")
        prof = json.loads(prof_path.read_text())
        prof["design_direction"] = {
            "status": "approved" if args.approve else "redo",
            "requested_by": args.requested_by,
            "decided": __import__("datetime").date.today().isoformat(),
        }
        prof_path.write_text(json.dumps(prof, indent=2) + "\n")
    if args.init:
        f = project / dd.DIRECTION_FILE
        if f.exists():
            print(f"{dd.DIRECTION_FILE} exists — not overwritten")
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(dd.brief_skeleton(project))
            print(f"wrote {f} — fill every TODO, then commit it")
    st = dd.status(project)
    fp = dd.fingerprint(project)
    print(f"{project.name}: look status = {st.get('status', 'not judged')}")
    print(f"  accents {', '.join('#' + c for c in fp['accents'][:4]) or '—'} · fonts {', '.join(fp['fonts']) or 'none named'}")
    for c in dd.collisions(project):
        print(f"  ✗ resembles {c['project']}: {'; '.join(c['why'])}")
    for t in dd.ai_tells(project):
        print(f"  ✗ stock-AI default: {t}")
    ok, why = dd.brief_complete(project)
    print("  brief: " + ("complete" if ok else why))
    print(f"NEXT: " + ("nothing" if st.get("status") == "approved" else
          f"fill {dd.DIRECTION_FILE} (devteam design-direction {project.name} --init), then render 3 directions in Stitch and queue the redesign"))
    return 0


def cmd_design_consult(args: argparse.Namespace) -> int:
    """Ask the designer for ONE task, or record the answer it gave.

    The plan does not hardcode "ready/derive/needed": the developer asks, the
    designer reads the CURRENT Stitch project + docs/design.md, and the answer is
    cached against a fingerprint. If the design changes, the old answer is stale.
    """
    project = resolve_project(args.project)
    from team import designer
    task = _design_task(project, args.task)
    # The design gate judges the TASK WORKTREE (verify passes root=<worktree>),
    # and a project's checkout lags origin/main as a rule. Fingerprinting the
    # checkout therefore recorded an answer that verify always called "stale" —
    # the fix is to ask against the same tree the gate will read.
    root = Path(args.worktree).expanduser() if getattr(args, "worktree", None) else None

    if args.record:
        raw = sys.stdin.read() if args.record == "-" else Path(args.record).read_text()
        try:
            answer = json.loads(raw)
            rec = designer.record(project, task, answer, root=root)
        except Exception as exc:
            raise SystemExit(f"could not record the designer answer: {exc}")
        print(json.dumps(rec, indent=2))
        return 0

    if args.prompt:
        brief = designer.compile_brief(project, task, root=root)
        if args.json:
            print(json.dumps(brief, indent=2))
        else:
            print(brief["prompt"])
        return 0

    st = designer.status(project, task, root=root)
    if args.json:
        print(json.dumps(st, indent=2))
    else:
        print(designer.line(project, task))
        if st["state"] in ("pending", "stale"):
            print(f"  ask the designer: devteam design-consult {project.name} "
                  f"--task {args.task} --prompt")
            print(f"  then record:      devteam design-consult {project.name} "
                  f"--task {args.task} --record <answer.json>")
    return 0


def cmd_competition(args: argparse.Namespace) -> int:
    """Competitor research: earning rivals, their quoted features, how they move
    (team/rivals.py)."""
    project = resolve_project(args.project)
    log = RunLog(project, "competition-" + today())
    from team import competition, rivals
    if getattr(args, "apply_features", None):
        raw = rivals._extract_json(Path(args.apply_features).read_text())
        res = rivals.apply_features(project, raw, log=log)
    else:
        res = competition.research_competitors(
            project, term=getattr(args, "term", "") or "",
            force=getattr(args, "force", False), log=log,
            terms=getattr(args, "terms", None) or None)
    if res.get("status") == "prompt":
        print(f"no model configured — prompt written: {res['prompt']}")
        print(f"  {res['next']}")
        return 0
    print(rivals.line(project))
    for l in (json.loads((rivals.comp_dir(project) / "market.json").read_text()).get("rivals")
              if (rivals.comp_dir(project) / "market.json").exists() else [])[:rivals.TOP_N]:
        print(f"  • {l.get('title')} [{l['package']}] {l.get('installs_text')} · "
              f"{'IAP ' + (l.get('price_range') or '') if l.get('iap') else ''}"
              f"{' · ads' if l.get('ads') else ''} · score {l.get('score')}")
    ch = res.get("changes") or {}
    for r in ch.get("reopens_rebuild") or []:
        print(f"  ! market moved: {r}")
    return 0 if res.get("status") == "ok" else 1


def cmd_revamp(args: argparse.Namespace) -> int:
    """Coordinate full-spectrum app revamp, PRD re-imagination, and legacy codebase purging."""
    project = resolve_project(args.project)
    log = RunLog(project, "revamp-" + today())
    from team import revamp

    wt = Path(args.worktree) if getattr(args, "worktree", None) else None

    if getattr(args, "purge_ui", False):
        purged = revamp.purge_codebase(project, target_tree=wt, full_codebase=False, log=log)
        print(f"\nLegacy UI Purge Complete:")
        print(f"  Target: {wt or project}")
        print(f"  Archived UI Files: {len(purged)}")
        for p in purged[:15]:
            print(f"    - {p}")
        if len(purged) > 15:
            print(f"    ... and {len(purged) - 15} more files")
        return 0

    if getattr(args, "purge_codebase", False):
        purged = revamp.purge_codebase(project, target_tree=wt, full_codebase=True, log=log)
        print(f"\nLegacy Codebase Purge Complete:")
        print(f"  Target: {wt or project}")
        print(f"  Archived Code Files: {len(purged)}")
        for p in purged[:15]:
            print(f"    - {p}")
        if len(purged) > 15:
            print(f"    ... and {len(purged) - 15} more files")
        return 0

    res = revamp.run_revamp(
        project,
        focus=getattr(args, "focus", "") or "",
        target_tree=wt,
        force=not getattr(args, "no_force", False),
        log=log,
    )
    print(f"\nApp Revamp Architecture Ready:")
    print(f"  PRD: {res.get('prd')}")
    print(f"  Competition Recon: {res.get('competition')}")
    print(f"  Design System: {res.get('design')}")
    print(f"  Invalidated Stale Assets: {res.get('invalidated_assets')}")
    print(f"  Purged Legacy Code Files: {res.get('purged_legacy_code_count')}")
    print("\nNext Steps:")
    for ns in res.get("next_steps", []):
        print(f"  {ns}")
    return 0


def cmd_refill(args: argparse.Namespace) -> int:
    """Scan market/competitor horizon and refill the queue when active tasks are exhausted."""
    project = resolve_project(args.project)
    log = RunLog(project, "refill-" + today())
    from team import refill
    res = refill.auto_refill(project, topic=getattr(args, "topic", "") or "",
                             force=getattr(args, "force", False), log=log)
    if res.get("status") == "refilled":
        print(f"\nAutonomous Horizon Refilled:")
        print(f"  Milestone: {res.get('milestone')}")
        print(f"  Tasks Added: {res.get('tasks_added')}")
        print(f"  Active Queue Total: {res.get('total_queued')}")
        print_page(project, "horizon refilled")
        return 0
    elif res.get("status") == "not_needed":
        print("refill: queue already has actionable tasks (use --force to override)")
        return 0
    elif res.get("status") == "no_vision":
        print("refill: cannot formulate next horizon without profile.goals.vision set")
        return 1
    else:
        print(f"refill: status={res.get('status')}")
        return 1


def cmd_loop(args: argparse.Namespace) -> int:
    """Inspect and run autonomous workflow cycles back-to-back."""
    project = resolve_project(args.project)
    cycles = getattr(args, "cycles", 1) or 1
    auto_refill = not getattr(args, "no_auto_refill", False)
    log = RunLog(project, "loop-" + today())
    from team import refill, scan
    print(f"\n=== Autonomous Dev-Team Loop: {project.name} ({cycles} cycle{'s' if cycles > 1 else ''}) ===")

    for i in range(1, cycles + 1):
        print(f"\n--- Cycle {i}/{cycles} ---")
        # THE PLANNER DECIDES EVERY CYCLE. Clubbing and priority are its calls —
        # it is the only component that sees every signal — so the loop re-runs it
        # here instead of only refilling an empty queue. When no synthesis path is
        # configured the collection still happens and the prompt is written for
        # the host agent; `pick` then serves the queue as it stands.
        if not getattr(args, "no_plan", False):
            print("Plan review (priority + batching)...")
            try:
                from team import research as _research
                _research.research_run(project, log,
                                       use_llm=not getattr(args, "no_llm", False),
                                       focus=getattr(args, "focus", None))
            except SystemExit as e:
                print(f"  planner: {e}")
            except Exception as e:      # a planner failure must not kill delivery
                print(f"  planner: could not run ({e}) — the queue stands as planned")
        if auto_refill and refill.needs_refill(project):
            print("Queue empty — triggering auto-refill from market & competitor horizon...")
            r = refill.auto_refill(project, log=log)
            if r.get("status") == "refilled":
                print(f"  Refilled milestone: {r.get('milestone')} (+{r.get('tasks_added')} tasks)")
            else:
                print(f"  Refill result: {r.get('status')}")

        state = state_of(project)
        seq = len(state.get("runs", [])) + 1
        task = scan.next_task(project, seq, supervised=getattr(args, "supervised", False))
        if not task:
            print("No actionable tasks in queue. Cycle halted.")
            break
        print(f"Next Task: [{task.get('id')}] {task.get('surface', {}).get('label')}")
        from team import queue as _queue
        print(f"  Type: {task.get('type')} · Effort: {task.get('effort_min', _queue.DEFAULT_EFFORT_MIN)} min · Priority: {task.get('priority', '-')}")
        print(f"  Targets: {task.get('surface', {}).get('targets')}")
        print(f"  Worktree: dt/{task.get('id')}")

    return 0


def cmd_research(args: argparse.Namespace) -> int:
    """The planner's ENGINE, raw: collectors + one synthesis, or --apply-result.

    `devteam plan` is the same work with the owner-facing review block and the
    handover (the queue head). Use this one when you want the JSON back.
    """
    project = resolve_project(args.project)
    log = RunLog(project, "research-" + today())
    from team import research, doctor
    doctor.run_doctor(project, log)
    try:
        if args.apply_result:
            research.research_apply_file(project, Path(args.apply_result), log)
        else:
            research.research_run(project, log, use_llm=not args.no_llm,
                                  focus=getattr(args, "focus", None))
    except SystemExit as e:
        if e.code in (0, None):
            return 0
        print(str(e))
        return 2
    s = state_of(project)
    print(json.dumps({"queue": s.get("queue", []),
                      "insights": s.get("insights", {})}, indent=2))
    # stdout above is a machine payload (agents parse it) — the plan lines go to
    # stderr. Research refilled the queue, so the shared plan changed too.
    from team import publish as publish_mod
    published = publish_mod.publish(project)
    print_page(project, "refilled by this research", file=sys.stderr,
               published=published)
    return 0


def cmd_adapt(args: argparse.Namespace) -> int:
    """STEP 0 of any workflow: make the project match the CURRENT team.

    Deterministic, idempotent, never invents direction — a missing long-term goal
    comes back as an OWNER ASK, not as a drafted vision."""
    from team import adapt as adapt_mod
    project = resolve_project(args.project)
    res = adapt_mod.run(project, apply=not args.dry_run)
    print(adapt_mod.report(project, res, profile_of(project).get("name"),
                           dry=args.dry_run))
    if args.dry_run:
        print_page(project, "dry run — nothing written")
    else:
        # adapt is step 0 of every run, so even a run that does nothing else
        # leaves the published plan current.
        from team import publish as publish_mod
        published = publish_mod.publish(project)
        print_page(project, "regenerated now", published=published)
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    """Commit the plan mirror (docs/goals.html) and push it; report the hosted
    URL only once the page has been read back.

    Every run's bookkeeping (`record`, `research`, `adapt`) does this by itself;
    the command exists so the owner can put the current plan on the repo without
    waiting for a run. Best-effort by design — see team/publish.py."""
    from team import publish as publish_mod
    project = resolve_project(args.project)
    res = publish_mod.publish(project)   # renders the mirror from the live tree
    print(publish_mod.line(project, res))
    print_page(project, "the plan this publish committed", published=res)
    return 0 if res.get("pushed") else 1


def cmd_vision(args: argparse.Namespace) -> int:
    """The ONE thing only the owner writes: the long-term goal (tree root)."""
    from team.core import save_json
    project = resolve_project(args.project)
    profile, state = profile_of(project), state_of(project)
    text = (args.text or "").strip()
    if not text:
        raise SystemExit("vision needs the owner's sentence, e.g.\n"
                         "  devteam vision <project> \"what this app is for, "
                         "in one sentence\"")
    goals_block = profile.setdefault("goals", {})
    old = str(goals_block.get("vision") or "")
    if old == text:
        print("the goal is already exactly that — nothing changed")
        return 0
    goals_block["vision"] = text
    goals_block.setdefault("milestones", [])
    goals.change(state, "set the long-term goal", "vision", args.why or
                 "the owner wrote the goal the team works toward",
                 before=old or "(none)", after=text, by="owner")
    # The middle tier is STRUCTURE, so code supplies it the moment the owner
    # states the goal: a brand-new app plans against ends (experience →
    # retention → revenue) from its FIRST plan instead of against loose
    # features. No direction is invented here — only the shape under the sentence
    # the owner just wrote, and every move is recorded for review.
    before_tier = len(goals.goal_tier(profile))
    goals.ensure_goal_tier(profile)
    if len(goals.goal_tier(profile)) > before_tier:
        goals.change(state, "add", "goal tier",
                     "a new app gets the three ends the moment its goal exists, so "
                     "its first plan files milestones under what users need rather "
                     "than under loose features",
                     before="vision only", after="vision → goals → milestones",
                     by="agent")
    save_json(pipeline_dir(project) / "profile.json", profile)
    save_state(project, state)
    from team import tree as tree_mod
    tree_mod.write(project)
    print(f"the goal is now: {text}")
    if not goals.has_milestones(profile):
        print("  next: the team's job is to propose the milestones under the "
              "goals above (`devteam research`), not to ask you for them")
    print_page(project, "the goal is at the top")
    return 0


def cmd_asks(args: argparse.Namespace) -> int:
    """Review every open owner ask / agent flag against the tools this machine has.

    Deterministic by construction: the rule table in `team/asks.py` decides, not a
    model. An ask a browser or desktop driver can complete is AGENT WORK — the
    owner must never be handed it as a chore — and `--strict` exits non-zero while
    one remains, so a pipeline step can refuse to relay it as an ask.
    """
    project = resolve_project(args.project)
    from team import asks as asks_mod
    if args.selftest:
        failures = asks_mod.selftest()
        for f in failures:
            print(f"FAIL  {f}")
        print(f"selftest: {len(asks_mod.SELFTEST) - len(failures)}/{len(asks_mod.SELFTEST)} "
              "rule-table cases hold")
        return 1 if failures else 0
    rows = asks_mod.review_project(project, flags=_project_upgrades(project))
    if args.json:
        print(json.dumps(rows, indent=2))
        return 1 if (args.strict and any(r["verdict"] in ("agent", "mixed") for r in rows)) else 0
    print(asks_mod.render(rows))
    print()
    print(asks_mod.summary_line(rows))
    print_page(project)
    return 1 if (args.strict and any(r["verdict"] in ("agent", "mixed") for r in rows)) else 0


def cmd_keystore_backup(args: argparse.Namespace) -> int:
    """Copy the release signing keystore to the off-repo vaults, then prove it landed.

    `doctor` and `store-readiness` have always told the owner to run exactly this
    command when no off-repo backup exists — and for a while no such subcommand was
    wired, so the advice led to "invalid choice: 'keystore-backup'" and the warning
    could never clear. The check is presence-driven: a verified backup here clears
    the WARN on the next doctor/store-readiness read.
    """
    project = resolve_project(args.project)
    from team import keystore_backup
    res = keystore_backup.backup_keystore(project, github_vault_repo=args.github_vault)
    if not res.get("ok"):
        print(f"keystore-backup: FAILED — {res.get('error') or 'no backup destination available'}")
        return 1
    print(f"keystore-backup: {project.name} → {len(res['destinations'])} destination(s)")
    for dest in res["destinations"]:
        print(f"  · {dest}")
    cert = res.get("certificate") or {}
    if cert.get("sha256"):
        print(f"  certificate SHA-256: {cert['sha256']}")
    ok, detail = keystore_backup.verify_backup(project)
    print(f"keystore-backup: verify — {'verified' if ok else 'NOT verified'}: {detail}")
    return 0 if ok else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    log = RunLog(project, "doctor-" + today())
    # Adapt FIRST: the readiness check must measure the project against the team
    # it is actually being run by, not the one it was onboarded under.
    from team import adapt as adapt_mod
    try:
        res = adapt_mod.run(project, log)
        print(adapt_mod.report(project, res, profile_of(project).get("name")))
    except SystemExit:
        pass   # not onboarded at all — the doctor report below says so
    from team import doctor
    report = doctor.run_doctor(project, log)
    # Disk hygiene is readiness: an unattended pipeline that cannot reclaim its
    # own trees fills the machine, and truncated probes look like app failures.
    try:
        from team import worktrees as worktrees_mod
        wsum = worktrees_mod.summary(project)
        if wsum["count"]:
            note = f"doctor worktrees: {wsum['count']} dev tree(s), {wsum['mb']} MB"
            if wsum["over_cap"]:
                note += (f" — OVER CAP ({worktrees_mod.TREE_CAP}); run `devteam "
                         f"worktree-prune {project.name} --yes`")
            print(note)
        for p in wsum["parked"]:
            print(f"doctor parked: {p['branch']} @ {p['sha']} ({p['age_days']}d, "
                  f"{'at origin' if p['at_origin'] else 'LOCAL ONLY'})")
    except Exception:
        pass
    blocked = {a: r for a, r in report.items() if r["status"] == "blocked"}
    if blocked:
        # The verdict, not the addressee, decides who acts: an instrumented app's
        # analytics gap is app code, and printing "ASK OWNER" at it would relay a
        # chore the agent must do itself (guarantees 9).
        from team import asks as asks_mod
        prof = profile_of(project)
        for agent, r in blocked.items():
            for b in r["blocked"]:
                verdict = asks_mod.review(b["requirement"], b.get("fix", ""), prof)
                # Self-unblock (owner directive 2026-11-29): only a verdict with no
                # machine path reaches the owner. "mixed" is still the agent's job —
                # it drives, and the owner supplies one named thing at one point.
                if verdict["verdict"] == "agent":
                    label = f"DO IT (agent · {verdict.get('tool') or 'local'})"
                elif verdict["verdict"] == "mixed":
                    label = (f"DO IT (agent · {verdict.get('tool')}; owner supplies: "
                             + "; ".join(verdict.get("owner_input") or []) + ")")
                else:
                    label = "ASK OWNER"
                print(f"{label} ({agent}): {b['requirement']} → {b['fix']}")
        print_page(project)
        return 1
    print_page(project)
    return 0


def cmd_mail(args: argparse.Namespace) -> int:
    """THE OWNER'S INBOX — one email address, one message per decision, once.

    The nightly runs unwatched. This verb is how "the product itself should
    change" reaches the owner instead of a log: `set` once, then every gate that
    hands a call back is collected (`goal`, `admit`, owner-only `ask`, explicit
    `ask` proposal) and mailed as ONE digest, deduplicated in the ledger.

    A send that fails leaves the decision UNSENT — never "delivered" — so the
    next run retries it. `test` proves the relay before a real decision depends
    on it.
    """
    from team import mail as mail_mod

    action = (getattr(args, "action", "") or "status").strip()
    project = resolve_project(args.project) if getattr(args, "project", None) else None
    # `devteam mail <app>` is the shape people reach for; it means "inbox <app>".
    actions = {"status", "set", "connect", "test", "inbox", "send", "ask", "resolve"}
    if action not in actions:
        if project is None:
            project = resolve_project(action)
            action = "inbox"
        else:
            print(f"mail: unknown action {action!r} — use "
                  "set/connect/test/inbox/send/ask/resolve", file=sys.stderr)
            return 2

    if action == "connect":
        res = mail_mod.connect(port=getattr(args, "port", None)
                               or mail_mod.DEFAULT_OAUTH_PORT)
        if not res["ok"]:
            print(f"mail connect: {res['why']}", file=sys.stderr)
            return 1
        print()
        print(f"mail connect: authorised {res['account']} — scopes granted: "
              f"{res['scopes']}")
        print("  the refresh token is in the macOS Keychain; every run mints its "
              "own access token")
        print("  NEXT:     python3 cli.py mail test")
        return 0

    if action == "set":
        password = ""
        if getattr(args, "password_stdin", False):
            password = sys.stdin.readline().strip()
        enabled = None
        if getattr(args, "off", False):
            enabled = False
        elif getattr(args, "on", False):
            enabled = True
        res = mail_mod.set_config(
            to=getattr(args, "to", "") or "",
            from_=getattr(args, "sender", "") or "",
            provider=getattr(args, "provider", "") or "",
            host=getattr(args, "host", "") or "",
            port=getattr(args, "port", None),
            mode=getattr(args, "mode", "") or "",
            user=getattr(args, "user", "") or "",
            password=password,
            enabled=enabled,
            note=getattr(args, "note", "") or "",
            oauth_client_id=getattr(args, "oauth_client_id", "") or "",
            oauth_client_secret=getattr(args, "oauth_client_secret", "") or "",
        )
        if not res["ok"]:
            print(f"mail: {res['why']}", file=sys.stderr)
            return 2
        st = mail_mod.status(res["cfg"])
        print(mail_mod.format_status(st))
        print()
        print(f"  saved:    {res['path']} (0600)")
        if res["password_stored"] == "keychain":
            print("  password: stored in the macOS Keychain — not in any file")
        elif res["password_stored"] == "file":
            print("  password: stored in the local 0600 file — the Keychain was "
                  "unavailable; `DEVTEAM_SMTP_PASSWORD` overrides it")
        print()
        print(f"  NEXT:     python3 cli.py mail "
              f"{'connect' if st['transport'] == 'gmail-api' else 'test'}")
        return 0

    if action == "test":
        st = mail_mod.status()
        if not st["configured"]:
            print(mail_mod.format_status(st), file=sys.stderr)
            print("\nmail: nothing sent — set it up first", file=sys.stderr)
            return 1
        try:
            res = mail_mod.send(
                mail_mod.load_config(),
                "[dev-team] mail is configured",
                "This is the dev-team owner channel.\n\n"
                "From now on a decision that needs you — a missing goal, a request "
                "that contradicts the product law, or a data-driven proposal to "
                "change the product itself — arrives here once, with the command "
                "that answers it.\n\n"
                f"See what is open: devteam mail inbox <app>\n"
                "Mute it: devteam mail set --off\n",
            )
        except mail_mod.MailError as exc:
            print(f"mail: FAILED — {exc}", file=sys.stderr)
            return 1
        via = ("the Gmail API (official OAuth)" if res.get("transport") == "gmail-api"
               else f"{res['host']}:{res['port']}")
        print(f"mail: sent to {res['to']} via {via} — check the inbox")
        return 0

    if action == "ask":
        if project is None:
            print("mail ask: <project> is required", file=sys.stderr)
            return 2
        res = mail_mod.add_proposal(
            project,
            title=getattr(args, "title", "") or "",
            question=getattr(args, "question", "") or "",
            why=getattr(args, "why", "") or "",
            command=getattr(args, "command", "") or "",
            law=getattr(args, "law", "") or "",
        )
        if not res["ok"]:
            print(f"mail ask: {res['why']}", file=sys.stderr)
            return 2
        item = res["item"]
        print(f"mail ask: recorded {item['id']} — {item['title']}")
        if not getattr(args, "no_send", False):
            sent = mail_mod.send_pending(project)
            if sent["status"] == "sent":
                print(f"mail ask: delivered to {sent['to']}")
            elif sent["status"] == "unconfigured":
                print(f"mail ask: not delivered — {sent['why']}")
            elif sent["status"] == "error":
                print(f"mail ask: delivery FAILED — {sent['why']}", file=sys.stderr)
                return 1
        return 0

    if action == "resolve":
        if project is None or not getattr(args, "id", ""):
            print("mail resolve: <project> and --id are required", file=sys.stderr)
            return 2
        res = mail_mod.resolve(project, args.id)
        if not res["ok"]:
            print(f"mail resolve: {res['why']}", file=sys.stderr)
            return 2
        print(f"mail resolve: closed \"{res['title']}\"")
        return 0

    if action == "send":
        if project is not None:
            projects = [project]
        elif getattr(args, "all", False):
            from team.report import projects as all_projects
            projects = all_projects()
        else:
            print("mail send: name a <project>, or pass --all", file=sys.stderr)
            return 2
        rows, failed = [], 0
        for p in projects:
            res = mail_mod.send_pending(p, force=getattr(args, "force", False),
                                        dry_run=getattr(args, "dry_run", False))
            rows.append((p.name, res))
            if res["status"] == "error":
                failed += 1
        if getattr(args, "json", False):
            print(json.dumps({n: r for n, r in rows}, indent=2))
        else:
            for name, r in rows:
                if r["status"] == "sent":
                    print(f"mail: {name} — {r['sent']} decision(s) sent to {r['to']}")
                elif r["status"] == "nothing-new":
                    print(f"mail: {name} — nothing new")
                elif r["status"] == "dry-run":
                    print(f"mail: {name} — would send: {r.get('subject') or ''}")
                elif r["status"] == "unconfigured":
                    print(f"mail: {name} — {r['waiting']} decision(s) recorded, NOT sent "
                          f"({r['why']})")
                else:
                    print(f"mail: {name} — FAILED: {r['why']}", file=sys.stderr)
        return 1 if failed else 0

    # inbox / status
    if project is None:
        st = mail_mod.status()
        print(mail_mod.format_status(st))
        if getattr(args, "all", False):
            from team.report import projects as all_projects
            total = 0
            for p in all_projects():
                data = mail_mod.inbox(p)
                waiting = [r for r in data["items"] if not r["sent_at"]]
                total += len(waiting)
                if data["items"]:
                    print(f"  {p.name:<24} {len(waiting)} waiting · {len(data['items'])} open")
            if not total:
                print("  no open decisions")
        return 0
    data = mail_mod.inbox(project)
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2))
    else:
        print(mail_mod.format_inbox(data))
    return 0


def cmd_alarm(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    log = RunLog(project, "alarm-" + today())
    # The run's last step: anything pushed after `record` reaches the checkout too.
    from team import checkout as checkout_mod
    print(checkout_mod.sync(project))
    return alarm.check(project, log)


def cmd_setup(args: argparse.Namespace) -> None:
    problems = scheduler.env_checks()
    if problems:
        print("environment problems:")
        for p in problems:
            print("  - " + p)
        if args.strict:
            raise SystemExit(1)
    made, kept = scheduler.install_skill_symlinks()
    for m in made:
        print("skill linked: " + m)
    for k in kept:
        print("skill already present: " + k)
    project = resolve_project(args.project)
    if not (pipeline_dir(project) / "profile.json").exists():
        print("onboarding first...")
        cmd_onboard(argparse.Namespace(project=str(project)))
    if args.schedule == "manual":
        scheduler.uninstall_launchd(project.name)
        print(f"MANUAL mode installed for {project.name}: nothing scheduled (not part of nightly workflow).")
        print("  run it whenever with: 'follow the dev-team skill — MODE A run on "
              + project.name + "' in any agent session")
        print("  to enable auto later: devteam setup --project " + str(project)
              + " --schedule auto [--at HH:MM]")
        print("  current registered schedules:")
        for s in scheduler.list_installed_schedules():
            print(f"    - {s['label']}: {s['hour']:02d}:{s['minute']:02d}")
        return
    # opt-in auto: one interleaved run a day inside the owner's window.
    # An explicit --at anchors this app's runs and leaves the others alone.
    if args.at:
        slots = scheduler.propose_schedule(project.name, args.at)
        plist = scheduler.install_launchd(project.name, slots)
        print(f"AUTO schedule installed: {plist.stem} — "
              + ", ".join(f"{h:02d}:{m:02d}" for h, m in slots)
              + f" ({scheduler.RUNS_PER_DAY}x/day, anchored at {args.at})")
        close = [c for h, m in slots for c in scheduler.clashes(
            h, m, exclude=scheduler.project_label(project.name))]
        if close:
            near = ", ".join(sorted({f"{c['label']}@{c['hour']:02d}:{c['minute']:02d}"
                                     f" ({c['gap']} min)" for c in close}))
            print(f"  ⚠ close to {near}: the later run may be skipped (tolerated — "
                  "overlap is no longer fatal) or re-space with "
                  "`devteam schedules --rebalance`.")
    else:
        names = [j["project"] for j in scheduler.list_installed_jobs() if j["project"]]
        plan = scheduler.apply_plan(names + [project.name])
        slots = plan[project.name]
        job = next((j for j in scheduler.list_installed_jobs()
                    if j["project"] == project.name), None)
        plist = scheduler.plist_path(project.name,
                                     label=job["label"] if job else None)
        print(f"AUTO schedule installed: {plist.stem} — "
              + ", ".join(f"{h:02d}:{m:02d}" for h, m in slots)
              + f" ({scheduler.RUNS_PER_DAY}x/day)")
        print(f"  window {scheduler.WINDOW_START_HOUR:02d}:00–"
              f"{scheduler.WINDOW_END_HOUR:02d}:00, interleaved across "
              f"{len(plan)} app(s): {scheduler.plan_gap_minutes(len(plan)):.0f} min "
              "between consecutive machine-wide runs (overlap tolerated)")
    print("  disable with: launchctl bootout gui/$(id -u)/" + plist.stem)
    print(f"  manual-mode alternative remains possible anytime".strip())


def _shipped_tree_or_none(project: Path):
    """The origin/main worktree, for audits that must judge what is SHIPPED.

    The owner's checkout can lag origin/main or carry unrelated WIP; auditing it
    reports a blocker the released app does not have. Falls back to the checkout
    (returning None) when the worktree cannot be refreshed, e.g. offline.
    """
    try:
        from team import scan
        return scan.origin_tree(project)
    except Exception:
        return None


def cmd_store_readiness(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.store_readiness import (run_store_readiness_audit, format_readiness_report,
                                      generate_store_readiness_pack)
    if getattr(args, "generate", False):
        res = generate_store_readiness_pack(project)
        print(f"STORE-READINESS GENERATE: {res.get('summary', 'done')}")
        for item in res.get("generated", []):
            print(f"  + {item}")
        for req in res.get("orchestrator_requests", []):
            print(f"  * ORCHESTRATOR REQUEST ({req.get('tool')}): {req.get('action')}")
        print()
    if getattr(args, "score_assets", False):
        from team.asset_critic import review_store_assets, format_critic_report
        crit_rep = review_store_assets(project)
        print(format_critic_report(crit_rep))
        print()
    checks = run_store_readiness_audit(project, tree=_shipped_tree_or_none(project))
    report_text, is_ready = format_readiness_report(project, checks)
    print(report_text)
    return 0 if is_ready else 1


def _storefront_scenes_message(project, deliverables, baseline, frames: str) -> str:
    """Commit subject that says what THIS command actually wrote.

    The message used to be hardcoded to "storefront screenshots (compositions:
    builtin)", so a run that only locked an editorial review landed a commit
    claiming it built screenshots — history said a listing was composed when
    nothing was drawn (observed 2026-11-07). Derive the subject from the
    deliverable fingerprints instead of the command's name.
    """
    from team.publish import fingerprint

    wrote = [rel for rel in deliverables
             if baseline is None or rel not in baseline
             or fingerprint(project / rel) != baseline.get(rel)]
    if any(rel.startswith("distribution/listing") for rel in wrote):
        return f"store: storefront screenshots (compositions: {frames})"
    labels: list[str] = []
    if any(rel.endswith("storefront.json") for rel in wrote):
        labels.append("scene spec")
    if any(rel.endswith("storefront-direction.json") for rel in wrote):
        labels.append("direction")
    if any(rel.endswith("storefront-review.json") for rel in wrote):
        labels.append("editorial review")
    if any(rel.endswith("storefront-assets.json") for rel in wrote):
        labels.append("brand assets")
    if any(rel.endswith("storefront-frames.json") for rel in wrote):
        labels.append("frame compositions")
    return "store: storefront " + (", ".join(labels) or "decision")


def _render_tree_is_delivery(tree: Path) -> bool:
    """Whether a render tree describes the commit CI ships.

    A screenshot is a claim about the installed app, and `--tree` exists so a run
    can SEE its own pixels — not so those pixels can be published. A run worktree
    can sit exactly on origin/main and still carry the run's uncommitted app code,
    so the only test that means anything is "clean, and standing on origin/main".
    Without it, a `--tree` render published pictures of an unshipped build onto the
    store listing (seen 2026-11-20: three frames committed to main while the code
    that drew them was still uncommitted in a worktree).
    """
    def git_out(*argv: str) -> str:
        try:
            return subprocess.run(["git", "-C", str(tree), *argv],
                                  capture_output=True, text=True,
                                  timeout=60).stdout.strip()
        except Exception:
            return ""

    head = git_out("rev-parse", "HEAD")
    remote = git_out("rev-parse", "origin/main")
    dirty = git_out("status", "--porcelain", "--untracked-files=no")
    return bool(head) and head == remote and not dirty


def _carry_rendered_scenes(project: Path, tree: Path) -> int:
    """Copy this run's rendered scenes into the tree they were rendered FROM.

    `--tree` renders a run's own worktree so the run can see its pixels, and those
    pixels are NOT delivery evidence — they stay in that tree. Composing the
    frames from the checkout anyway wrote a picture of unshipped code into the
    owner's own listing and stamped its provenance in the checkout, while the tree
    a release actually merges kept the old block: the run's own render made the
    listing it shipped report "frames drawn from an older build" the moment the
    work landed (observed 2026-11-22, a store-readiness blocker cleared and
    re-created by the same command). Carrying the scenes across lets the frames
    compose inside the tree, where the pixels and their provenance belong.
    Returns how many files moved.
    """
    src = project / ".pipeline/storefront_scenes"
    dst = tree / ".pipeline/storefront_scenes"
    if not src.is_dir():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    moved = 0
    for f in src.iterdir():
        if f.is_file():
            shutil.copy2(f, dst / f.name)
            moved += 1
    return moved


def cmd_storefront_scenes(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team import storefront_preview as sp
    from team import storefront_brand as sbf
    from team import storefront_direction as sd
    from team import storefront_frames as sfr
    from team import storefront_review as sr
    from team.publish import commit_paths, snapshot_paths

    # The listing's own files. Their baseline is taken BEFORE any step runs, so the
    # commit at the end carries only what this command wrote — a checkout that is
    # behind origin publishes nothing of its own (its old bytes would be a revert).
    deliverables = [sp.SPEC_REL, sd.DIRECTION_REL, sr.REVIEW_REL, sbf.BRAND_REL,
                    sfr.REGISTRY_REL, sfr.FRAMES_DIR_REL, "distribution/listing"]
    baseline = snapshot_paths(project, deliverables)

    refresh = getattr(args, "refresh", False)
    if refresh:
        args.render = args.frame = True
    do_all = getattr(args, "all", False)
    if not any([do_all, getattr(args, "scaffold", False), getattr(args, "render", False),
                getattr(args, "frame", False), getattr(args, "status", False),
                getattr(args, "review", False), getattr(args, "frames", False),
                getattr(args, "design_frame", None), getattr(args, "adopt_frame", None),
                getattr(args, "vision_frame", None), getattr(args, "gemini_brief", False),
                getattr(args, "assign", None)]):
        do_all = True

    if do_all or getattr(args, "scaffold", False):
        spec_file_before = (project / sp.SPEC_REL).is_file()
        spec = sp.load_spec(project, create=True, save=not getattr(args, "dry_run", False))
        module = project / spec.get("module", "")
        if not module.is_dir():
            module = sp.find_compose_module(project)
            spec["module"] = module.name
        print(f"~ storefront spec: {sp.SPEC_REL} (narrative: {spec.get('narrative')})")
        if not spec.get("theme"):
            print("  ! no theme composable detected; scenes render with default Material colours")
        # Roborazzi renders from androidUnitTest and needs no AGP preview tooling;
        # wiring the screenshot plugin anyway leaves a broken screenshotTest variant
        # (KMP androidTarget) in the project for nothing.
        if spec.get("renderer") == "roborazzi":
            print("  = renderer roborazzi — androidUnitTest harness, no AGP preview wiring")
        else:
            for change in sp.ensure_tooling(project, module, dry_run=getattr(args, "dry_run", False)):
                print(f"  + wired {change}")
        harness = sp.write_harness(project, spec, force=getattr(args, "force", False),
                                   dry_run=getattr(args, "dry_run", False))
        print(f"  + harness {harness.relative_to(project)}")
        missing = sp.unbound_scenes(spec)
        if missing:
            print(f"  ! {len(missing)} scene(s) not bound to a composable in {sp.SPEC_REL}:")
            for m in missing:
                print(f"      - {m}")
            print(f"    set \"composable\" for each (e.g. \"CompressScreen(data = CompressUIData(Fixtures.report, "
                  f"CompressQuality.MEDIUM), isLoading = false, errorMessage = null, onEvent = {{}}, "
                  f"onPickFile = {{}}, onBack = {{}})\"), then re-run --render")
        if not spec_file_before:
            print(f"  ~ {sp.SPEC_REL} was created — edit the copy and fixtures, then re-run")

    if getattr(args, "review", False):
        from team import storefront_review as sr
        spec = sp.load_spec(project, create=False)
        if getattr(args, "apply", None):
            raw = json.loads(Path(args.apply).read_text())
            try:
                review = sr.normalize_review(spec, raw, source="orchestrator",
                                             model="orchestrator-authored")
            except ValueError as exc:
                print(f"  ✗ review rejected: {exc}")
                return 1
        elif getattr(args, "llm", False):
            review = sr.llm_review(project, spec)
        else:
            prompt_file = project / ".pipeline/storefront-review-prompt.txt"
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(sr.build_prompt(project, spec))
            print(f"~ editorial review prompt -> {prompt_file.relative_to(project)}")
            print("  the ORCHESTRATING LLM answers it, then applies the decision:")
            print(f"  devteam storefront-scenes {args.project} --review --apply <review.json>")
            print("  (or re-run with --llm when a reviewer model is configured)")
            return 0
        path = sr.save_review(project, review)
        print(sr.format_review(review))
        print(f"  saved -> {path.relative_to(project)}")

    render_tree: Path | None = None
    frame_root: Path = project
    if do_all or getattr(args, "render", False):
        print("~ rendering composables off-device (AGP layoutlib)")
        tree = None
        if getattr(args, "tree", None):
            # A RUN MUST BE ABLE TO SEE ITS OWN PIXELS. By default this renders the
            # delivery tree (correct: a screenshot is a claim about the shipped app),
            # and that default is why a polish run used to judge the PREVIOUS build:
            # its worktree was invisible to the renderer, so the evidence could only
            # be refreshed after the release that made it stale (2026-11-10). Pointing
            # the renderer at the run's own tree lets the loop render, react, fix and
            # re-render before anything ships. It is explicitly NOT delivery evidence:
            # once the work is on origin/main, re-render from the delivery tree.
            tree = Path(args.tree).expanduser().resolve()
            if not (tree / ".git").exists():
                print(f"  ✗ --tree {tree} is not a git tree (no .git)")
                return 2
            print(f"  DELIVERY: --tree {tree} — this render describes THAT tree, not "
                  f"the app CI ships; re-render from origin/main once it is merged")
        elif getattr(args, "from_checkout", False):
            tree = project
            print("  DELIVERY: --from-checkout — screenshots will describe the local "
                  "checkout, NOT the app CI ships")
        render_tree = tree
        res = sp.render_previews(project, log=print, tree=tree)
        if res.get("status") != "OK":
            print(f"  ✗ {res.get('status')}: {res.get('error')}")
            if res.get("missing"):
                print(f"    unbound: {', '.join(res['missing'])}")
            if res.get("stderr"):
                print(res["stderr"].strip()[-1500:])
            return 1
        print(f"  {res.get('count', len(res.get('scenes', [])))} scene(s) rendered -> .pipeline/storefront_scenes")

    if getattr(args, "assign", None):
        from team import storefront_frames as sfr
        for pair in args.assign:
            if "=" not in pair:
                print(f"  ✗ --assign expects SCENE=FRAME, got {pair!r}")
                return 1
            scene_id, frame = (p.strip() for p in pair.split("=", 1))
            sfr.assign(project, scene_id, frame or None)
            print(f"  {scene_id} -> {frame or 'builtin'}")

    if getattr(args, "design_frame", None):
        from team import storefront_frames as sfr
        spec = sp.load_spec(project, create=False)
        scenes = spec.get("scenes") or []
        want = getattr(args, "frame_scene", None)
        scene = next((s for s in scenes if str(s.get("id")) == str(want)), None) if want else None
        if scene is None and not want and scenes:
            scene = scenes[0]
        if scene is None:
            print(f"  ✗ no scene {want!r} in {sp.SPEC_REL}")
            return 1
        prompt = sfr.compile_prompt(project, scene, brief=getattr(args, "brief", "") or "",
                                    name=args.design_frame, scenes=scenes)
        out = project / ".pipeline" / f"storefront-frame-prompt-{sfr.slug(args.design_frame)}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(prompt)
        print(prompt)
        print(f"~ prompt -> {out.relative_to(project)}  (scene: {scene.get('id')})")
        print("  next: ask Stitch with this prompt, save the returned HTML, then")
        print(f"  devteam storefront-scenes {args.project} --adopt-frame {args.design_frame} "
              f"--frame-html <saved.html> --stitch-source <projects/…/screens/…>")

    if getattr(args, "adopt_frame", None):
        from team import storefront_frames as sfr
        html_arg = getattr(args, "frame_html", None)
        html_file = Path(html_arg).expanduser() if html_arg else None
        if not html_file or not html_file.is_file():
            print(f"  ✗ --adopt-frame needs --frame-html <path> (a saved Stitch HTML document)")
            return 1
        res = sfr.adopt(project, args.adopt_frame, html_file.read_text(),
                        source=getattr(args, "stitch_source", "") or "",
                        force=getattr(args, "force", False))
        if res.get("status") != "OK":
            print(f"ADOPT FRAME: {res.get('status')}")
            for issue in res.get("issues") or []:
                print(f"  ✗ {issue}")
            if res.get("error"):
                print(f"  ✗ {res['error']}")
            print("  the composition was NOT written; a frame that fails these checks crops or "
                  "misrepresents the app")
            return 1
        m = res.get("measured") or {}
        canvas = m.get("canvas") or [0, 0]
        slot = m.get("slot") or [0, 0, 0, 0]
        print(f"ADOPT FRAME: OK — {res['file']}")
        print(f"  canvas {canvas[0]}x{canvas[1]} · slot {slot[2]}x{slot[3]} at {slot[0]},{slot[1]}"
              f" · object-fit {m.get('fit')}")
        invented = res.get("invented") or []
        if invented:
            print(f"  ⚑ words the app's own copy never uses: {', '.join(invented[:14])}")
            print("    check each one: a poster may not advertise a feature the app does not have")
        print(f"  assign it: devteam storefront-scenes {args.project} --assign <scene>={args.adopt_frame}")

    if getattr(args, "vision_frame", None):
        from team import storefront_frames as sfr
        from team import vision_layout as vl
        spec = sp.load_spec(project, create=False)
        scenes = spec.get("scenes") or []
        want = getattr(args, "frame_scene", None)
        scene = next((s for s in scenes if str(s.get("id")) == str(want)), None) if want else None
        if scene is None and not want and scenes:
            scene = scenes[0]
        if scene is None:
            print(f"  ✗ no scene {want!r} in {sp.SPEC_REL}")
            return 1
        png = project / ".pipeline/storefront_scenes" / f"{scene.get('id')}.png"
        if not png.is_file():
            print(f"  ✗ no render at {png.relative_to(project)} — run --render first")
            return 1
        layout_file = getattr(args, "layout", None)
        if layout_file:
            layout = json.loads(Path(layout_file).read_text())
            print(f"~ layout from {layout_file}")
        else:
            print(f"~ asking the vision model to compose around {png.name}")
            layout = vl.propose(project, scene, png, brief=getattr(args, "brief", "") or "",
                                log=print)
        staged = project / ".pipeline/storefront_frames" / f"vision-{args.vision_frame}.html"
        backdrop = Path(args.backdrop).expanduser() if getattr(args, "backdrop", None) else None
        if backdrop and not backdrop.is_file():
            print(f"  ✗ no backdrop image at {backdrop}")
            return 1
        if backdrop:
            print(f"  backdrop: {backdrop.name} ({backdrop.stat().st_size // 1024} KB) — plate only, "
                  "the screenshot stays the real render")
        staged_path, plate = vl.render_to(project, scene, png, layout, staged, backdrop=backdrop)
        if plate and plate.get("removed"):
            box = plate.get("box") or [0, 0, 0, 0]
            print(f"  watermark removed at {box[0]},{box[1]} ({plate['boxSize'][0]}x{plate['boxSize'][1]} patch)")
        elif plate:
            print("  backdrop: no watermark detected")
        res = sfr.adopt(project, args.vision_frame, staged.read_text(),
                        source=f"vision:{vl.config()['model']}", force=getattr(args, "force", False))
        if res.get("status") != "OK":
            print(f"VISION FRAME: {res.get('status')}")
            for issue in res.get("issues") or []:
                print(f"  ✗ {issue}")
            if res.get("error"):
                print(f"  ✗ {res['error']}")
            return 1
        m = res.get("measured") or {}
        slot = m.get("slot") or [0, 0, 0, 0]
        print(f"VISION FRAME: OK — {res['file']}")
        print(f"  slot {slot[2]}x{slot[3]} at {slot[0]},{slot[1]} · object-fit {m.get('fit')}")
        for problem in res.get("invented") or []:
            print(f"  ⚑ {problem}")
        print(f"  layout JSON: re-run with --layout <file> to hand-tune and re-adopt")
        print(f"  assign it: devteam storefront-scenes {args.project} --assign {scene.get('id')}={args.vision_frame}")

    if getattr(args, "gemini_brief", False):
        from team import vision_layout as vl
        spec = sp.load_spec(project, create=False)
        scenes = spec.get("scenes") or []
        want = getattr(args, "frame_scene", None)
        scene = next((s for s in scenes if str(s.get("id")) == str(want)), None) if want else None
        text = vl.gemini_backdrop_prompt(project, scene, brief=getattr(args, "brief", "") or "")
        out = project / ".pipeline" / "gemini-backdrop-prompt.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        print("GEMINI (browser) BACKDROP PROMPT — paste this into a Gemini chat:")
        print("=" * 66)
        print(text)
        print("=" * 66)
        print(f"~ saved -> {out.relative_to(project)}")
        print("  then save the generated image and run:")
        print(f"  devteam storefront-scenes {args.project} --vision-frame <name> "
              f"--backdrop <saved.png> [--layout <layout.json>]")
        return 0

    if getattr(args, "frames", False):
        from team import storefront_frames as sfr
        print(sfr.format_status(sfr.status(project)))

    if do_all or getattr(args, "frame", False):
        print("~ compositing marketing frames (1080x1920, standard template)")
        if render_tree is not None and not _render_tree_is_delivery(render_tree):
            moved = _carry_rendered_scenes(project, render_tree)
            print(f"  = composing in {render_tree} ({moved} rendered scene(s) carried): "
                  f"a run's own pixels stay in its own tree")
            frame_root = render_tree
        res = sp.compose_frames(frame_root, log=print, force=getattr(args, "force", False),
                                tree=render_tree, refresh=refresh)
        if res.get("status") != "OK":
            print(f"  ✗ {res.get('error')}")
            return 1
        print(f"  {res.get('count', 0)} frame(s) -> distribution/listing/en-US/images/phoneScreenshots")
        # WHAT THIS PASS JUST DREW IS COMMITTED AS DRAWN. The baseline narrows the
        # commit to the paths this command changed, but a frame can come out
        # byte-equal to the lagging checkout's copy and still differ from the copy
        # on origin/main (a release renders the same screen in another session) —
        # the PNGs were then called "untouched" while `docs/storefront-frames.json`
        # shipped their NEW hashes, leaving main with a fresh provenance line over
        # older images and store-readiness blocked on "edited after it was drawn"
        # (2026-11-24). The frame pass wrote these paths, so none of them is skipped.
        if baseline is not None and not res.get("unchanged"):
            listing_rel = sfr.listing_dir(project).relative_to(project).as_posix()
            for rel in list(baseline):
                # A frame this pass DELETED stays in the baseline: that is
                # the only way commit_paths learns to remove it from origin.
                if ((rel.startswith(listing_rel) or rel == sfr.REGISTRY_REL)
                        and (project / rel).exists()):
                    baseline.pop(rel, None)

        from team import storefront_frames as sfr
        from team import storefront_template as stt
        due, why = stt.publish_due(sfr.load_registry(frame_root))
        print(f"  PLAY UPLOAD {'DUE' if due else 'NOT DUE'}: {why}"
              + (f" — devteam store-publish {args.project}" if due else ""))

    if getattr(args, "status", False) or do_all:
        st = sp.preview_status(frame_root if (do_all or getattr(args, "frame", False)) else project)
        print(f"\nSTOREFRONT PREVIEW STATUS: {st.get('provenance') or 'not rendered'}")
        print(f"  scenes:   {', '.join(st.get('scenes') or []) or '(none)'}")
        print(f"  rendered: {st.get('rendered', 0)}")
        if st.get("unbound"):
            print(f"  unbound:  {', '.join(st['unbound'])}")
        if st.get("reviewed"):
            print(f"  review:   {' -> '.join(st.get('review_order') or [])}")
            if st.get("review_cut"):
                print(f"  cut:      {', '.join(st['review_cut'])}")
        else:
            print("  review:   NONE — run --review (an LLM decides what ships and in what order)")
    # A command that writes inside a project ends committed: the store assets and
    # dotfiles this run produced are deliverables, and a listing that exists only in
    # this checkout is a rumour. `commit_paths` copies exactly these paths into an
    # origin-anchored worktree, so the owner's unrelated WIP is never swept in.
    wrote = any([do_all, getattr(args, "scaffold", False), getattr(args, "render", False),
                 getattr(args, "frame", False), getattr(args, "adopt_frame", None),
                 getattr(args, "assign", None), getattr(args, "review", False),
                 getattr(args, "vision_frame", None)])
    if wrote:
        if render_tree is not None and not _render_tree_is_delivery(render_tree):
            # The render was pointed at a tree that is not the delivery ref: those
            # pixels are the run's own, not what CI ships. They stay in that tree.
            print(f"  = NOT committed to origin/main: these frames were drawn from "
                  f"{render_tree}, which is not the delivery ref (dirty, or not on "
                  f"origin/main).")
            print(f"    re-render after the merge from the delivery tree: "
                  f"devteam storefront-scenes {args.project} --render --frame")
            return 0
        frames = ", ".join(sorted(sfr.load_registry(project)["assign"].values())) or "builtin"
        # The DECISIONS are deliverables too. They used to be left out of this list, so
        # a review or a direction could be locked, drive a render, and still exist only
        # in the checkout — the exact "rumour" rule 10 forbids.
        landed = commit_paths(
            project,
            deliverables,
            _storefront_scenes_message(project, deliverables, baseline, frames),
            log=print,
            baseline=baseline,
        )
        if not landed.get("pushed"):
            print(f"  ! not committed: {landed.get('why')}")

    return 0


def cmd_storefront_direction(args: argparse.Namespace) -> int:
    """Layer 1 of the asset pass: decide what the listing says, as a committed file."""
    import json as _json

    project = resolve_project(args.project)
    from team import storefront_direction as sd, storefront_preview as sp

    spec = sp.load_spec(project, create=False)

    if getattr(args, "seed", False):
        draft = sd.seed(project, spec)
        if getattr(args, "from_research", False):
            draft["evidence"] = sd.evidence_from_research(project)
        text = _json.dumps(draft, indent=2) + "\n"
        if getattr(args, "print", False):
            print(text)
            return 0
        if (project / sd.DIRECTION_REL).is_file():
            print(f"  ✗ {sd.DIRECTION_REL} already exists — edit it, or --apply a new one")
            return 1
        path = sd.save(project, draft)
        print(f"  + seeded {path.relative_to(project)}")
        print("  every judgement is blank on purpose: fill concept, audience, copy_angle, "
              "palette.emphasis, evidence, then --apply")
        return 0

    if getattr(args, "apply", None):
        raw = _json.loads(Path(args.apply).read_text())
        issues = sd.validate(raw, spec)
        if issues:
            print("DIRECTION: REJECTED")
            for issue in issues:
                print(f"  ✗ {issue}")
            return 1
        path = sd.save(project, raw)
        print(f"DIRECTION: LOCKED — {path.relative_to(project)} (concept: {raw.get('concept')})")
        return 0

    current = sd.load_raw(project)
    if current is None:
        print("DIRECTION: none — no " + sd.DIRECTION_REL)
        print(f"  → devteam storefront-direction {project.name} --seed")
        return 1
    issues = sd.validate(current, spec)
    if getattr(args, "json", False):
        print(_json.dumps({"ok": not issues, "issues": issues, "concept": current.get("concept")}, indent=2))
    else:
        print("DIRECTION: locked" if not issues else "DIRECTION: cannot drive a run")
        print(f"  concept: {current.get('concept') or '(empty)'}")
        print(f"  angles:  {len(current.get('copy_angle') or {})} scene(s), "
              f"evidence: {len(current.get('evidence') or [])}, "
              f"locked_by: {current.get('locked_by') or '(empty)'}")
        for issue in issues:
            print(f"  ✗ {issue}")
    return 1 if issues else 0


def cmd_takeover(args: argparse.Namespace) -> int:
    """The state join: what is true now, and what the next run must do."""
    import json as _json

    project = resolve_project(args.project)
    from team import takeover

    b = takeover.brief(project)
    if getattr(args, "json", False):
        print(_json.dumps(b, indent=2, default=str))
    else:
        print(takeover.format_brief(b))
    return 0


def cmd_gemini_auth(args: argparse.Namespace) -> int:
    """Manage or verify persistent Playwright login for Gemini image generation."""
    from team import gemini_browser

    ready, reason = gemini_browser.is_headless_ready()
    profile = gemini_browser.gemini_profile_dir()
    if getattr(args, "status", False):
        # Two different questions, and they used to be answered as one: a profile
        # DIRECTORY plus a Chrome binary is not a session. Reporting "ready" from
        # those let the owner read "signed in" while every run said SIGNED OUT
        # (observed 2026-11-23). Probe the session itself.
        print(f"GEMINI PLAYWRIGHT PROFILE: {profile}")
        print(f"  profile:    {'YES' if ready else 'NO'} ({reason})")
        if not ready:
            print("  signed in:  unknown — no profile to probe yet")
            print("  → initialize it once: devteam gemini-auth --force")
            return 1
        signed, why = gemini_browser.headless_signed_in(log=print)
        print(f"  signed in:  {'YES' if signed else 'NO'} ({why})")
        if not signed:
            print("  note: a paint run does not stop here — it delegates to the orchestrator's")
            print("        own browser tool (Claude in Chrome, or the host's built-in browser). Signing this")
            print("        profile in makes the run headless and leaves your tabs alone; it is not required for a paint to succeed.")
        return 0 if signed else 1
    if ready and not getattr(args, "force", False):
        signed, why = gemini_browser.headless_signed_in(log=print)
        if signed:
            print(f"Gemini Playwright profile is already authenticated at {profile}.")
            print("  pass --force to re-authenticate or re-open the browser.")
            return 0
        print(f"Gemini Playwright profile exists at {profile} but is SIGNED OUT.")
        print(f"  {why}")
        print("  → run `devteam gemini-auth --force` to open the sign-in window.")
        return 1
    print(f"Starting Gemini authentication flow for profile at {profile}...")
    ok = gemini_browser.auth_flow(log=print)
    return 0 if ok else 1


def cmd_storefront_status(args: argparse.Namespace) -> int:
    """Did the storefront pass finish, die, or never run — and may it ship?"""
    import json as _json

    project = resolve_project(args.project)
    from team import storefront_build as sb

    brief = sb.status(project)
    if getattr(args, "json", False):
        print(_json.dumps(brief, indent=2, default=str))
    else:
        print(sb.format_status(brief))
    return 0 if brief.get("publishable") else 1


def cmd_storefront_build(args: argparse.Namespace) -> int:
    """One command, one order, no skippable steps — see team/storefront_build.py."""
    project = resolve_project(args.project)
    from team.core import delivery_notice
    from team import storefront_build as sb
    from team import storefront_brand as sbf
    from team import storefront_direction as sd
    from team import storefront_frames as sfr
    from team import storefront_preview as sp
    from team import storefront_review as sr
    from team.publish import commit_paths, snapshot_paths

    # Taken BEFORE the pass opens a browser or renders anything: the commit at the
    # end must describe what this pass wrote, not whatever the checkout happens to
    # carry (a stale checkout's old copy of a decision file is a silent revert).
    deliverables = [sp.SPEC_REL, sd.DIRECTION_REL, sr.REVIEW_REL, sbf.BRAND_REL,
                    sfr.REGISTRY_REL, sfr.FRAMES_DIR_REL, "distribution/listing"]
    baseline = snapshot_paths(project, deliverables)

    print(delivery_notice(project))
    if getattr(args, "plan", False):
        choice = sb.resolve_path(frame=args.frame, plate=args.plate, gemini=args.gemini,
                                 layout=args.layout, frame_html=args.frame_html,
                                 builtin=args.builtin, poster=args.poster, why=args.why,
                                 owner_approved=getattr(args, "owner_approved", False))
        print(f"STOREFRONT BUILD PLAN: {'BLOCKED' if not choice['ok'] else 'OK'}")
        print(f"  path: {choice['path']}" + (f" ({', '.join(choice['flags'])})" if choice['flags'] else ""))
        if not choice["ok"]:
            print(f"  ✗ {choice['why']}")
            print(f"  → {choice['hint']}")
            return 1
        if choice["path"] == "code":
            print(f"  why: {choice['why']}")
        return 0
    choice = sb.resolve_path(frame=args.frame, plate=args.plate, gemini=args.gemini,
                             layout=args.layout, frame_html=args.frame_html,
                             builtin=args.builtin, poster=args.poster, why=args.why,
                             owner_approved=getattr(args, "owner_approved", False))
    # The run record is opened BEFORE anything renders and closed after the gates,
    # so a killed process (an agent that backgrounded this and ended its turn)
    # leaves "interrupted at step X" instead of no trace at all.
    sb.run_begin(project, choice.get("path") or "?", log=print)
    res: dict = {}
    try:
        res = sb.build(
            project, frame=args.frame, plate=args.plate, gemini=args.gemini,
            layout=args.layout, frame_html=args.frame_html, stitch_source=args.stitch_source,
            brief=args.brief, builtin=args.builtin, force=args.force,
            poster=args.poster, strict=args.strict, publish=False, why=args.why,
            owner_approved=getattr(args, "owner_approved", False),
            screens=getattr(args, "screens", "") or "", log=print,
        )
    finally:
        sb.run_end(project, res, log=print)
    # One machine-readable line: an orchestrator checks this, not the agent's prose.
    print("STOREFRONT BUILD JSON: " + json.dumps(
        {k: res.get(k) for k in ("status", "error", "frame", "score", "order", "chat")},
        default=str))
    if res.get("status") != "OK":
        print(f"STOREFRONT BUILD: {res.get('status')}")
        print(f"  ✗ {res.get('error')}")
        if res.get("hint"):
            print(f"  → {res['hint']}")
        return 1
    print(f"STOREFRONT BUILD: OK — composition {res.get('frame')}, critic {res.get('score')}/100")
    print(f"  order: {', '.join(res.get('order') or [])}")
    # The pass writes deliverables; a pass that ends with them uncommitted is not a
    # pass (rule 10). Committed here, after the critic gate, so only a listing that
    # actually passed the gate can land on main.
    # docs/storefront-assets.json is the PROVENANCE of the brand files this commit
    # carries. A pass that REUSES a banner adopted earlier (`--adopt feature=`) or a
    # Stitch icon must still publish that record: the baseline marks it "not written
    # by this command", so the listing image landed on origin without the provenance
    # that makes it shippable, and store-readiness reported source: none for an
    # approved asset (observed 2026-11-06). This pass certifies the brand gate, so it
    # always commits the record it certified.
    certified = {k: v for k, v in baseline.items() if k != sbf.BRAND_REL}
    landed = commit_paths(
        project,
        deliverables,
        f"store: storefront assets (composition: {res.get('frame')}, critic {res.get('score')})",
        log=print,
        baseline=certified,
    )
    if not landed.get("pushed"):
        print(f"  ! not committed: {landed.get('why')}")
    if args.publish:
        # Upload only AFTER the commit: a store upload must describe a revision, so
        # `publish_listing_assets` refuses a dirty asset tree (and it is right to).
        from team.play_listing import publish_listing_assets
        pub = publish_listing_assets(project, dry_run=False, log=print)
        print(f"  publish: {pub.get('status')} {pub.get('error') or ''}".rstrip())
    else:
        print(f"  next: devteam store-publish {args.project} --yes   (upload + commit the listing)")
    return 0


def cmd_docs_audit(args: argparse.Namespace) -> int:
    """The team's procedure documents must not state the same rule twice.

    `--fix` deletes the OLDER copy (git-blame order), because the newest commit is
    the source of truth; a contradiction is never auto-removed — the two sentences
    disagree, so somebody has to decide which one is right.
    """
    import json as _json

    from team import docaudit

    root = Path(__file__).resolve().parent
    scoped = getattr(args, "file", None)
    groups = docaudit.audit(root, files=scoped)
    if getattr(args, "new_only", False):
        from team.core import run as _run

        staged = [ln[3:] for ln in (_run(["git", "diff", "--cached", "--name-only"],
                                         root, timeout=60).stdout or "").splitlines() if ln]
        groups = docaudit.new_overlaps(root, groups, staged)
    exited = 0
    if getattr(args, "fix", False):
        doomed = docaudit.plan_removals(root, groups)
        removed = docaudit.apply_removals(root, doomed) if doomed else []
        for r in removed:
            print(f"  − {r['file']}:{r['line']}  {r['text']}")
        if removed:
            print(f"  removed {len(removed)} superseded statement(s); newest text kept")
        # Re-audit after removal. Contradictions always survive a fix, and anything
        # that survives besides them is a removal this tool refused to make — it
        # must still be reported, or "none" would be a lie.
        groups = docaudit.audit(root)
    if getattr(args, "rules", False):
        print(docaudit.format_rules(root))
        return 0
    if getattr(args, "update_baseline", False):
        path = docaudit.save_baseline(root, docaudit.audit(root))
        print(f"~ baseline -> {path.relative_to(root)} ({len(docaudit.audit(root))} known overlap(s))")
        return 0
    if getattr(args, "json", False):
        print(_json.dumps([
            {"kind": g.kind, "subject": g.subject,
             "keep": {"file": g.newest.file, "line": g.newest.line, "text": g.newest.text},
             "older": [{"file": m.file, "line": m.line, "text": m.text} for m in g.older]}
            for g in groups], indent=2))
    else:
        print(docaudit.format_report(root, groups))
    if groups and (getattr(args, "check", False) or not getattr(args, "fix", False)):
        exited = 1
    return exited


def cmd_store_assets(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.core import delivery_notice
    print(delivery_notice(project))
    if getattr(args, "generate", False):
        from team.marketing_asset_generator import generate_all_marketing_templates, render_storefront_assets
        print(f"~ synthesizing marketing storefront templates for {project.name}")
        generate_all_marketing_templates(project)
        print(f"~ rendering marketing storefront PNGs via headless Chrome")
        res = render_storefront_assets(project, log=print)
        print(f"  rendered {res.get('count', 0)} visual assets")
    elif getattr(args, "render_only", False):
        from team.marketing_asset_generator import render_storefront_assets
        print(f"~ rendering marketing storefront PNGs via headless Chrome")
        res = render_storefront_assets(project, log=print)
        print(f"  rendered {res.get('count', 0)} visual assets")

    from team.asset_critic import review_store_assets, format_critic_report
    report = review_store_assets(project)
    print(format_critic_report(report))
    return 0 if report.get("score", 0) >= 80 else 1


def cmd_storefront_brand(args: argparse.Namespace) -> int:
    """The listing's brand assets — icon and feature graphic — adopted, never generated."""
    project = resolve_project(args.project)
    from team.core import delivery_notice
    from team import storefront_brand as sbf
    from team.publish import commit_paths, snapshot_paths

    # The brand files ARE the listing's art plus the record of where it came from.
    # Neither used to be committed here: the record only reached origin if a later
    # `storefront-build` happened to write it, and when the build reused the banner
    # it explicitly skipped it — leaving an approved asset on origin with no
    # provenance (observed 2026-11-06). Snapshot first, commit what this command
    # wrote after the gate passes.
    deliverables = [sbf.BRAND_REL, "distribution/listing"]
    baseline = snapshot_paths(project, deliverables)

    print(delivery_notice(project))

    if getattr(args, "stitch_prompt", False):
        prompt = sbf.icon_stitch_prompt(project)
        out = project / ".pipeline/stitch-icon-prompt.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(prompt)
        print("STITCH ICON PROMPT — generate this in Stitch, then adopt the HTML:")
        print("=" * 66)
        print(prompt)
        print("=" * 66)
        print(f"~ saved -> {out.relative_to(project)}")
        print(f"  devteam storefront-brand {args.project} --adopt-stitch <saved.html> "
              f"--stitch-source <projects/…/screens/…>")
        return 0

    if getattr(args, "launcher", False):
        # The launcher is APP code with its own provenance contract
        # (docs/launcher-icon.json), so this delegates to the brand chain's one
        # implementation and STOPS: the task branch and `devteam release` own the
        # commit. Committing it here pushed provenance to main from a worktree
        # while the pixels stayed on a dt branch (seen 2026-11-08).
        from team import brand_change as bc

        play_icon = project / sbf.IMAGES_REL / sbf.FILES["icon"]
        design_html = project / sbf.ICON_HTML_REL
        if not play_icon.is_file():
            print("STOREFRONT BRAND: BLOCKED — no listing icon to derive the launcher from")
            print(f"  ✗ {play_icon} is missing — adopt the Stitch artboard first")
            return 1
        if not design_html.is_file():
            print("STOREFRONT BRAND: BLOCKED — the adopted artboard is not kept in the project")
            print(f"  ✗ {design_html} is missing — `--adopt-stitch` keeps it")
            return 1
        # The brief that produced the artboard is part of the claim `verify` reads.
        prompt_file = project / bc.PROMPT_REL
        if not prompt_file.is_file():
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(sbf.icon_stitch_prompt(project).strip() + "\n")
            print(f"  + recorded the icon brief at {bc.PROMPT_REL}")
        icon = ((sbf.load(project).get("assets") or {}).get("icon") or {})
        res = bc.apply_launcher(
            project, play_icon,
            str(getattr(args, "launcher_background", "") or "") or bc._edge_color(play_icon),
            stitch={"source": icon.get("source") or "stitch",
                    "screen": icon.get("stitch_source") or "",
                    "artboard": icon.get("html") or sbf.ICON_HTML_REL},
            design_html=design_html)
        print(f"  + launcher rendered from {play_icon.name} into "
              f"{len(res.get('densities') or {})} density(ies) "
              f"(provenance: {bc.LAUNCHER_REL})")
        print("  ~ NOT committed: launcher files are app code — commit them on the task "
              "branch and let `devteam release` land them")
        return 0

    if getattr(args, "adopt_stitch", None):
        res = sbf.adopt_stitch_icon(project, Path(str(args.adopt_stitch)).expanduser(),
                                    stitch_source=args.stitch_source or "",
                                    note=args.note or "")
        if res.get("status") != "OK":
            print(f"STOREFRONT BRAND: {res.get('status')}")
            print(f"  ✗ {res.get('error')}")
            if res.get("hint"):
                print(f"  → {res['hint']}")
            return 1
        print(f"  + adopted the Stitch design as {res['file']} (kept at {res['html']})")


    elif getattr(args, "adopt", None):
        kind, _, path = str(args.adopt).partition("=")
        if not kind.strip() or not path.strip():
            print("STOREFRONT BRAND: --adopt needs kind=path, e.g. --adopt icon=/tmp/icon.png")
            return 1
        res = sbf.adopt(project, kind.strip(), Path(path.strip().strip('"')), note=args.note or "")
        if res.get("status") != "OK":
            print(f"STOREFRONT BRAND: {res.get('status')}")
            print(f"  ✗ {res.get('error')}")
            if res.get("hint"):
                print(f"  → {res['hint']}")
            return 1
        print(f"  + recorded the owner's {res['kind']} ({res['file']})")

    print(sbf.format_status(project))
    issues = sbf.gate(project)
    if issues:
        return 1
    # Rule 10: a command that writes into a project ends with a commit on a pushed
    # ref. Committed only after the gate, so a listing that is not shippable cannot
    # land on main.
    landed = commit_paths(
        project, deliverables,
        "store: brand assets (icon/feature graphic + provenance)",
        log=print, baseline=baseline,
    )
    if not landed.get("pushed"):
        print(f"  ! not committed: {landed.get('why')}")
    return 0


def cmd_platform(args: argparse.Namespace) -> int:
    """Declare what each buildable unit IS: shipping | building | dormant | tool.

    Owner approval 2026-12-07. Shows the map (and the tree's suggestion) with no
    flag; `--set` and `--adopt` are the owner's act and need `--requested-by`.
    Making a client `shipping`/`building` also writes what a client needs: a
    build gate (`verify.tasks`) and its law surface (`law_bindings`).
    """
    project = resolve_project(args.project)
    from team import platforms as plat_mod
    from team.core import now_iso, profile_root, save_json, save_state, state_of

    profile = profile_of(project)
    if not args.set and not args.adopt:
        current = plat_mod.declared(profile)
        print(f"PLATFORMS — {project.name}"
              + ("" if plat_mod.is_declared(profile) else "  (implicit: one Android app)"))
        for name, p in current.items():
            print(f"  {name:<12} {p['state']:<9} dir={p['dir'] or '.'}  kind={p['kind'] or '?'}"
                  + (f"  law={p['binding']}" if p.get("binding") else "")
                  + (f"  walk={plat_mod.driver_for(p)}"
                     if plat_mod.driver_for(p) and p["state"] in plat_mod.CLIENT_STATES
                     else ""))
        missing = plat_mod.undeclared_units(project, profile)
        for u in missing:
            print(f"  ? {u['manifest']} ({u['kind']}) — no state declared")
        suggestion = plat_mod.suggest(project, profile)
        if suggestion != current:
            print("\n  suggested from the tree:")
            for name, p in suggestion.items():
                print(f"    {name:<12} {p['state']:<9} dir={p['dir'] or '.'}  kind={p['kind']}")
            print(f'\n  adopt it: devteam platform {project.name} --adopt --requested-by "<owner words>"')
        return 0
    if not (args.requested_by or "").strip():
        print("platform: a platform's state is the owner's decision — pass --requested-by "
              '"<their words>"', file=sys.stderr)
        return 2
    changes: list[str] = []
    if args.adopt:
        for name, p in plat_mod.suggest(project, profile).items():
            ok, msg = plat_mod.set_platform(profile, name, p["state"], directory=p["dir"],
                                            kind=p["kind"], binding=p.get("binding") or None)
            if not ok:
                print(f"platform: {msg}", file=sys.stderr)
                return 1
            changes.append(msg)
    if args.set:
        name, state = args.set
        ok, msg = plat_mod.set_platform(profile, name, state, directory=args.dir,
                                        kind=args.kind, binding=args.binding)
        if not ok:
            print(f"platform: {msg}", file=sys.stderr)
            return 1
        if args.serve:
            profile["platforms"][name]["serve"] = args.serve
        changes.append(msg)
    # What a client needs, written by the verb that makes it one.
    for name, p in plat_mod.clients(profile).items():
        if p["kind"] == "node" and not any(g["cwd"] == p["dir"] for g in plat_mod.gates(profile)):
            verify = profile.setdefault("verify", {})
            tasks = verify.get("tasks")
            if not isinstance(tasks, list) or not tasks:
                tasks = [g for g in plat_mod.gates(profile)]
                tasks = [{"label": "android", "cmd": g["cmd"], "cwd": "", "gradle": True}
                         for g in tasks if g["gradle"]] or tasks
            tasks.append({"label": name, "cmd": "npm ci --no-audit --no-fund && npm run build",
                          "cwd": p["dir"], "timeout": 900})
            verify["tasks"] = tasks
            changes.append(f"verify.tasks += {name} (npm run build in {p['dir']})")
        if p.get("binding") and p["dir"] and isinstance(profile.get("law_bindings"), dict):
            globs = profile["law_bindings"].setdefault(p["binding"], [])
            if f"{p['dir']}/**" not in globs:
                globs.append(f"{p['dir']}/**")
                changes.append(f"law_bindings.{p['binding']} += {p['dir']}/**")
    if args.dry_run:
        print("platform (dry run): " + "; ".join(changes))
        return 0
    save_json(profile_root(project) / ".pipeline/profile.json", profile)
    state = state_of(project)
    state.setdefault("platform_log", []).append(
        {"at": now_iso(), "requested_by": args.requested_by.strip(), "changes": changes})
    save_state(project, state)
    for c in changes:
        print(f"platform: {c}")
    print(f"NEXT: devteam parity {project.name}   (place every journey on its clients)")
    return 0


def cmd_parity(args: argparse.Namespace) -> int:
    """The journey × client grid: what each client carries, what it owes."""
    project = resolve_project(args.project)
    from team import parity as parity_mod
    root = Path(args.worktree).expanduser() if getattr(args, "worktree", None) else None
    g = parity_mod.grid(project, root=root)
    if args.json:
        print(json.dumps(g, indent=2, default=list))
        return 0
    print(parity_mod.format_grid(project, g))
    if not g["multi"]:
        print("\n  one client — nothing to compare. A second one is the owner's call: "
              f'devteam platform {project.name} --set <name> building --dir <dir> '
              '--requested-by "…"')
    return 1 if (g["multi"] and g["undecided"]) else 0


def cmd_web_walk(args: argparse.Namespace) -> int:
    """Walk one journey in a headless browser on a task tree (law 5, web)."""
    from team import web_walk
    if args.setup:
        ok, msg = web_walk.setup()
        print(f"web-walk: {msg}")
        return 0 if ok else 1
    project = resolve_project(args.project)
    if not args.flow:
        print("web-walk: --flow <journey id> is required", file=sys.stderr)
        return 2
    tree = Path(args.worktree).expanduser() if args.worktree else None
    result = web_walk.walk(project, args.flow, worktree=tree, platform=args.platform,
                           url=args.url)
    print(web_walk.format_result(result))
    print(f"\n  recorded: {web_walk.result_path(project, args.flow, result.get('platform') or 'web')}")
    return 0 if result.get("goal_reached") else 1


def cmd_admit(args: argparse.Namespace) -> int:
    """THE GATE: judge an owner request against the plan, then pin it (or flag it).

    The agent decides intent (`--kind`, `--advances`, `--why`, `--verdict`); this
    command decides the consequences and refuses a wrong statement. See
    team/admit.py for why the keyword classifier (`devteam route`) was retired.
    """
    project = resolve_project(args.project)
    from team.core import delivery_notice, save_state, state_of
    from team import admit as admit_mod

    print(delivery_notice(project))
    if args.clear:
        state = state_of(project)
        removed = len(state.get("admit_log") or [])
        state["admit_log"] = []
        save_state(project, state)
        print(f"admit: cleared {removed} recorded flag(s) — they no longer show in `status`")
        return 0
    if not args.query:
        print("admit: --query is required (the owner's words, verbatim)", file=sys.stderr)
        return 2
    res = admit_mod.admit(project, args.query, args.kind, args.advances,
                          args.why, args.verdict, dry_run=args.dry_run,
                          law=getattr(args, "law", "") or "",
                          whatsnew=getattr(args, "whatsnew", "") or "",
                          effect=getattr(args, "effect", "") or "",
                          platforms_arg=getattr(args, "platforms", "") or "",
                          parity_skip=getattr(args, "parity_skip", "") or "")
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(admit_mod.format_admit(res))
        if res.get("impact"):
            print()
            print(res["impact"])
    if res.get("verdict") == "flag":
        # A flag the OWNER decides is the one case a nightly must not leave in a
        # log: mail it once, through the recorded inbox (never raise, never mark
        # undelivered work as sent).
        try:
            from team import mail as mail_mod
            sent = mail_mod.send_pending(project, quiet=True)
            if sent["status"] == "sent":
                print(f"mail: sent to {sent['to']} — one message, with the command "
                      "that answers it", file=sys.stderr)
            elif sent["status"] == "unconfigured" and sent["waiting"]:
                print(f"mail: NOT sent — {sent['waiting']} decision(s) waiting; "
                      f"{sent['why']}", file=sys.stderr)
            elif sent["status"] == "error":
                print(f"mail: delivery failed — {sent['why']} (the ask stays "
                      "queued for the next run)", file=sys.stderr)
        except Exception as exc:      # the owner channel never breaks the gate
            print(f"mail: skipped ({exc})", file=sys.stderr)
    return 0 if (res.get("ok") or res.get("verdict") == "precheck") else 2


def cmd_closure(args: argparse.Namespace) -> int:
    """CLOSURE — is every 'done' backed by evidence, or is the list just empty?"""
    project = resolve_project(args.project)
    from team import closure

    rows = closure.audit(project, node_id=args.node)
    print(closure.format_audit(rows))
    if args.require and any(r["built"] and not r["complete"] for r in rows):
        print("\nclosure: FAIL — a node is built without evidence (see above)")
        return 1
    return 0


def cmd_replan(args: argparse.Namespace) -> int:
    """OUT-OF-BAND CHANGE → detect, adopt, adapt, re-plan. The plan moves, never the owner.

    `--all` sweeps every onboarded app: a team change to the plan FORMAT reaches
    each app on its next run anyway (adapt is deterministic, old queue entries are
    grandfathered), so the sweep is for the owner who does not want to wait for
    three nightly slots per app.
    """
    from team import replan as replan_mod
    from team.core import delivery_notice

    if args.all:
        from team.report import projects as all_projects

        apps = all_projects()
        if not apps:
            print("replan --all: no onboarded projects found")
            return 0
        rows, failed = [], 0
        for project in apps:
            log = RunLog(project, "replan-" + today())
            print(f"\n=== {project.name} ===")
            try:
                res = replan_mod.run(project, log, use_llm=not args.no_llm,
                                     apply=not args.dry_run)
            except Exception as e:      # one broken app must not stop the sweep
                failed += 1
                print(f"  replan: FAILED — {e}")
                rows.append((project.name, "FAILED", "", ""))
                continue
            rows.append((project.name, str(len(res["found"])),
                         res.get("base") or "—", res.get("head") or "—"))
        print("\nREPLAN SWEEP" + (" (dry run — nothing written)" if args.dry_run else ""))
        print(f"  {'app':<28} {'adopted':>7}  {'base':<12} head")
        for name, n, base, head in rows:
            print(f"  {name:<28} {n:>7}  {base:<12} {head}")
        print(f"  {len(rows)} app(s), {failed} failed"
              + ("  — re-run one with `devteam replan <app>`" if failed else ""))
        return 1 if failed else 0

    project = resolve_project(args.project)
    print(delivery_notice(project))
    log = RunLog(project, "replan-" + today())
    res = replan_mod.run(project, log, use_llm=not args.no_llm, apply=not args.dry_run)
    print(replan_mod.format_result(res, project.name))
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    """ONE PASS over the toolbox: every verb, what it writes, what it refuses."""
    from team import toolbox

    if args.json:
        print(json.dumps(toolbox.INVENTORY if args.all else
                         {r["verb"]: r for r in toolbox.for_agents()}, indent=2))
    else:
        print(toolbox.format_inventory(agent_only=not args.all))
    return 0


def _detail_from(args: argparse.Namespace) -> str | None:
    """The clause detail the owner supplied: `--detail` text or `--detail-file`.

    Returns None when neither was given (an amendment keeps the block it had),
    and "" when the owner explicitly emptied it (`--detail ""`).
    """
    inline = getattr(args, "detail", None)
    path = getattr(args, "detail_file", "") or ""
    if inline is not None and path:
        print("law: give the detail once — --detail \"…\" or --detail-file <path>",
              file=sys.stderr)
        raise SystemExit(2)
    if path:
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"law: cannot read --detail-file {path}: {exc}", file=sys.stderr)
            raise SystemExit(2)
    return inline


def cmd_law(args: argparse.Namespace) -> int:
    """LAW — the product's clauses, their citations, and the two owner acts.

    Declaring the law is mandatory (owner decision 2026-11-22); the only other
    legal state is an owner waiver in their own words. An amendment changes one
    clause's sentence and is likewise the owner's act — code writes down what
    they said, it never invents a clause. The audit itself is printed by every
    form, so the next command is always in front of the reader.
    """
    project = resolve_project(args.project)
    from team import law as law_mod
    from team.core import now_iso, pipeline_dir, profile_of, save_json, save_state, state_of

    if args.waive or args.unwaive:
        who = " ".join(str(args.requested_by or "").split())
        if args.waive and law_mod.path_of(project) is not None:
            print("law: this project DECLARES a law — a waiver is for running "
                  "without one. Amend the clause instead: devteam law <project> "
                  "--amend <Pn> --text \"…\" --requested-by \"…\"", file=sys.stderr)
            return 2
        if args.waive and not who:
            print('law: --waive needs the owner\'s own words: '
                  '--requested-by "<why they chose to run without a written law>"',
                  file=sys.stderr)
            return 2
        profile = profile_of(project)
        if args.unwaive:
            profile.pop(law_mod.WAIVER_KEY, None)
            save_json(pipeline_dir(project) / "profile.json", profile)
            print("law: waiver withdrawn — write PRODUCT.md before the next run")
        else:
            profile[law_mod.WAIVER_KEY] = {
                "waived": True, "requested_by": who, "at": now_iso(),
            }
            save_json(pipeline_dir(project) / "profile.json", profile)
            print(f'law: waiver recorded — "{who[:120]}"')

    if args.add:
        detail = _detail_from(args)
        binds = [part.strip().lower() for part in str(getattr(args, "binds", "") or "").split(",")
                 if part.strip()]
        ok, message = law_mod.add(project, args.add, args.text,
                                  args.requested_by, detail or "", binds)
        if not ok:
            print(f"law: {message}", file=sys.stderr)
            return 2
        state = state_of(project)
        state.setdefault("law_amendments", []).append({
            "at": now_iso(), "clause": str(args.add).upper(),
            "to": message, "requested_by": str(args.requested_by or ""),
            "effect": "declared",
        })
        save_state(project, state)
        print(f"law: declared {message}")
        print(f"  file: {law_mod.path_of(project)}")
        print(f"  next: cite {str(args.add).upper()} from the surface that renders "
              "it, then admit the work it justifies")

    if args.amend:
        detail = _detail_from(args)
        ok, message = law_mod.amend(project, args.amend, args.text,
                                    args.requested_by, detail)
        if not ok:
            print(f"law: {message}", file=sys.stderr)
            return 2
        state = state_of(project)
        state.setdefault("law_amendments", []).append({
            "at": now_iso(), "clause": str(args.amend).upper(),
            "to": message, "requested_by": str(args.requested_by or ""),
        })
        save_state(project, state)
        path = law_mod.path_of(project)
        print(f"law: amended {message}")
        if path is not None:
            print(f"  file: {path}")
        print("  next: cite the new sentence where it RENDERS, and change the "
              "code that relied on the old one — in this same branch")

    if getattr(args, "show", ""):
        ok, message = law_mod.show(project, args.show)
        print(message, file=sys.stdout if ok else sys.stderr)
        if not ok:
            return 2
        return 0

    # Naming a surface is part of declaring the law, and a wrong name must be
    # undoable by the same verb that wrote it: `--unbind NAME [GLOB]` drops one
    # glob, or the whole surface when no glob is given. Editing profile.json by
    # hand is never how a project decides what it is.
    if getattr(args, "unbind", None):
        profile = profile_of(project)
        mapping, dropped, problem = law_mod.unbind_surfaces(
            profile.get("law_bindings") or {}, args.unbind)
        if problem:
            print(f"law: {problem}", file=sys.stderr)
            return 2
        profile["law_bindings"] = mapping
        save_json(pipeline_dir(project) / "profile.json", profile)
        print("law: unbound " + "; ".join(dropped))

    # A PUBLISHED PAGE TREE IS A LAW SURFACE, and naming it is part of declaring
    # the law (the project publishes pages no clause knows otherwise). One name
    # may map to several globs; `binds:` in a clause then points at the name.
    if getattr(args, "bind", None):
        profile = profile_of(project)
        mapping, changed, problem = law_mod.bind_surfaces(
            profile.get("law_bindings") or {}, args.bind)
        if problem:
            print(f"law: {problem}", file=sys.stderr)
            return 2
        profile["law_bindings"] = mapping
        save_json(pipeline_dir(project) / "profile.json", profile)
        if changed:
            print("law: named surface(s) — " + "; ".join(changed))
        else:
            print("law: those surface(s) were already named (nothing changed)")

    if getattr(args, "cite", ""):
        ok, message = law_mod.cite(project, args.cite, getattr(args, "law", ""),
                                   getattr(args, "why", ""))
        if not ok:
            print(f"law: {message}", file=sys.stderr)
            return 2
        print(f"law: cited {message}")
        print("  next: `devteam pick <project>` can hand it to a run; the entry "
              "keeps the clause it now names")

    result = law_mod.audit(project)
    print(law_mod.format_audit(result))
    if result.get("present") and (result["orphans"] or result["unknown"]
                                  or result["tasks_without_law"]
                                  or result.get("unbound")
                                  or result.get("uncovered")):
        return 1
    if not result.get("present") and result.get("status") == "blocked":
        return 1
    return 0


def cmd_brand(args: argparse.Namespace) -> int:
    """Owner feedback → Stitch → app icon → Play icon → publish, one chain.

    Every step is a file or a hash; `verify` refuses an icon change whose design,
    prompt or provenance is not in the commit. See team/brand_change.py.
    """
    project = resolve_project(args.project)
    from team.core import delivery_notice
    from team import brand_change as bc

    print(delivery_notice(project))

    if getattr(args, "reset", False):
        path = project / bc.STATE_REL
        if path.is_file():
            path.replace(path.with_suffix(".bak.json"))
            print("brand: state cleared (kept as .pipeline/brand.bak.json)")
        return 0

    if getattr(args, "feedback", None):
        res = bc.intake(project, args.feedback)
        if res.get("status") != "OK":
            print(f"BRAND: {res.get('status')}")
            print(f"  ✗ {res.get('error')}")
            if res.get("hint"):
                print(f"  → {res['hint']}")
            return 1
        print(f"BRAND: queued '{res['label']}' at the head of the plan")
        print("  the brief Stitch will receive (locked in the commit with the design):")
        print("=" * 66)
        print(res["prompt"])
        print("=" * 66)
        print(f"  next: devteam worktree-start {project.name} --task-id <id>")
        print(f"        devteam brand {project.name} --design --worktree <WORKTREE_PATH>")
        return 0

    if getattr(args, "design", False):
        if not args.worktree:
            print("BRAND: --design writes the app icon, so it needs the task worktree")
            print(f"  → devteam worktree-start {project.name} --task-id <id>")
            print(f"    devteam brand {project.name} --design --worktree <WORKTREE_PATH>")
            return 1
        res = bc.design(project, Path(args.worktree).expanduser(),
                        from_file=getattr(args, "from_file", None),
                        stitch_source=getattr(args, "stitch_source", ""),
                        timeout=getattr(args, "timeout", 900), log=print)
        if res.get("status") != "OK":
            print(f"BRAND DESIGN: {res.get('status')}")
            print(f"  ✗ {res.get('error')}")
            if res.get("hint"):
                print(f"  → {res['hint']}")
            return 1
        print(f"  ✓ design {res['design']['sha256'][:16]}  play icon "
              f"{str((res.get('launcher') or {}).get('play_icon', {}).get('sha256', ''))[:16]}"
              f"  ground {res['background']}")
        print(f"  ✓ launcher: {', '.join(sorted(res['launcher']['densities']))}")
        print(bc.format_status(project, root=Path(args.worktree).expanduser()))
        return 0

    if getattr(args, "publish", False):
        res = bc.publish(project, yes=getattr(args, "yes", False), log=print)
        status = res.get("status")
        if status in ("BLOCKED", "ERROR"):
            print(f"BRAND PUBLISH: {status}")
            for b in res.get("blockers") or [res.get("error")]:
                if b:
                    print(f"  ✗ {b}")
            if res.get("hint"):
                print(f"  → {res['hint']}")
            return 1
        print(f"BRAND PUBLISH: {status} — {res.get('package')} ({res.get('locale')})")
        if status == "DRY-RUN":
            print("  nothing was written; re-run with --yes to upload and commit")
        return 0

    info = bc.status(project, root=Path(args.worktree).expanduser() if args.worktree else None)
    if getattr(args, "json", False):
        print(json.dumps(info, indent=2))
        return 0 if info.get("status") in ("OK", "NONE") else 1
    print(bc.format_status(project, root=Path(args.worktree).expanduser()
                           if args.worktree else None))
    return 0 if info.get("status") in ("OK", "NONE") else 1


def cmd_store_publish(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.core import delivery_notice
    from team.play_listing import publish_listing_assets
    print(delivery_notice(project))
    res = publish_listing_assets(project, dry_run=not getattr(args, "yes", False), log=print)
    status = res.get("status")
    if status in ("BLOCKED", "ERROR"):
        print(f"STOREFRONT PUBLISH: {status}")
        for b in res.get("blockers") or []:
            print(f"  ✗ {b}")
        if res.get("error"):
            print(f"  ✗ {res['error']}")
        if res.get("hint"):
            print(f"  → {res['hint']}")
        return 1
    print(f"STOREFRONT PUBLISH: {status} — {res.get('package')} ({res.get('locale')})")
    print(f"  order: {', '.join(res.get('order') or [])}")
    print(f"  score: {res.get('score')}")
    if status == "DRY-RUN":
        print("  nothing was written; re-run with --yes to upload and commit")
        return 0
    # What Play shows now is part of the project: the 30-day cadence reads it.
    from team import storefront_frames as sfr
    from team.publish import commit_paths
    commit_paths(project, [sfr.REGISTRY_REL], "store: record the published listing frames",
                 log=print)
    return 0


def cmd_store_status(args: argparse.Namespace) -> int:
    """What Play says about the last delivery — recorded so the planner can see it.

    The store is the one gate the pipeline cannot read from git or CI: a release
    can be green, uploaded and still rejected by policy (2026-11-04). This writes
    an explicitly aged snapshot; `research` injects it and treats a stale one as
    unknown rather than as approval.
    """
    project = resolve_project(args.project)
    from team import store_status as ss

    snapshot = {}
    if getattr(args, "sync", False):
        package = _package_of(project)
        if not package:
            print("STORE STATUS: no package id in the profile — cannot find the app in the console")
            return 1
        conn = ((profile_of(project).get("connections") or {}).get("play_store") or {})
        res = ss.sync(project, package, account=str(conn.get("developer") or ""))
        if res.get("status") != "OK":
            print(f"STORE STATUS: {res.get('status')} — {res.get('reason')}")
            print("  → record it by hand instead: devteam store-status <project> "
                  "--state rejected --note \"what Play said\"")
            return 1
        snapshot = res["snapshot"]
    elif getattr(args, "state", None) or getattr(args, "decision", ""):
        prev = ss.read(project)
        snapshot = ss.write(project, getattr(args, "state", None) or prev.get("state", "unknown"),
                            note=getattr(args, "note", "") or prev.get("note", ""),
                            location=getattr(args, "location", "") or prev.get("location", ""),
                            decision=getattr(args, "decision", "") or "",
                            source="agent")
    else:
        snapshot = ss.read(project)

    if getattr(args, "json", False):
        print(json.dumps(snapshot, indent=2))
        return 0
    if not snapshot:
        print("STORE STATUS: no snapshot recorded")
        print("  → devteam store-status <project> --sync   (reads Play Console in your browser)")
        return 0
    print(ss.line(project))
    for key in ("location", "version", "evidence", "source"):
        if snapshot.get(key):
            print(f"  {key}: {snapshot[key]}")
    if snapshot.get("stale"):
        print(f"  ⚠ older than {ss.MAX_HOURS:g}h — the planner must not read this as approval")
    return 0


def cmd_promote(args: argparse.Namespace) -> int:
    """The owner's one word, executed — and recorded as his word.

    Production used to be a console-only act. It is now a command because the
    owner asked for it (2026-11-05), and the command keeps the guarantees that
    made the old rule safe: it never runs as a side effect of anything, it only
    promotes a build that is already on internal, and it stores who asked, what
    note went out and which edit carried it.
    """
    project = resolve_project(args.project)
    from team.core import delivery_notice
    from team.promote import promote
    print(delivery_notice(project))
    res = promote(project, args.version, requested_by=args.requested_by,
                  notes_file=args.notes_file, dry_run=not getattr(args, "yes", False),
                  console=getattr(args, "console", False), log=print)
    status = res.get("status")
    if getattr(args, "json", False):
        print(json.dumps(res, indent=2))
        return 0 if status in ("promoted", "promoted-console", "already-promoted", "DRY-RUN") else 1
    if status in ("refused", "ERROR"):
        print(f"PROMOTE: {status} — {res.get('error')}")
        return 1
    if status == "already-promoted":
        print(f"PROMOTE: v{res.get('version')} is already on production — nothing sent")
        return 0
    print(f"PROMOTE: {status} — v{res.get('version')} ({', '.join(res.get('versionCodes') or [])})")
    print("  note:")
    for line in str(res.get("note") or "").splitlines():
        print(f"    {line}")
    if status == "DRY-RUN":
        print("  nothing was committed; re-run with --yes to send it for Play review")
        return 0
    print(f"  edit: {res.get('edit')} · read back: {res.get('read_back')}")
    if res.get("managed_publishing"):
        print("  ⚠ read back as DRAFT — managed publishing is ON: press Publish in Play "
              "Console, or the release waits there untouched")
    else:
        print("  → Google now reviews it; the console's Publishing overview shows the verdict")
    return 0


def cmd_autopromote(args: argparse.Namespace) -> int:
    """The owner's standing ask, recorded once per app — and then executed.

    Three jobs, one verb:
      * `--on` / `--off` write the provision (`.pipeline/profile.json` →
        `promote.after_ci`), `--on` only with the owner's own words;
      * no flags prints the state of the provision;
      * `--run` executes it now: newest shipped version, internal-track proof
        that CI delivered, an `rc --no` veto respected, then the ordinary
        `promote` path. The nightly runs the same command, so "after CI
        completes" does not depend on anyone remembering. The same run also
        executes the owner's team-wide weekly rule (`config/promote.json`):
        when production has not changed in more than 7 days — read live from
        Play, never from `state.json` — the newest release candidate goes out
        even for an app nobody armed. The same run also executes the 2026-11-25
        critical-fix rule: an RC marked `rc --yes --critical` goes out inside
        that week, carrying who marked it and why into the launch record.
    """
    project = resolve_project(args.project)
    from team import autopromote

    if args.on and args.off:
        raise SystemExit("pass exactly one of --on / --off")
    if args.on or args.off:
        block = autopromote.provision(project, on=bool(args.on),
                                      requested_by=args.requested_by,
                                      note=args.note)
        if args.on:
            print(f"autopromote: {project.name} is PROVISIONED — after CI puts a build on "
                  f"the internal track, the newest release candidate goes to production "
                  f"(owner: \"{block.get('requested_by')}\")")
            print(f"  runs from: the nightly, and `devteam autopromote {project.name} --run --yes`")
            print(f"  holds on:  an explicit `devteam rc {project.name} --no` for that version")
            print("  recorded:  .pipeline/profile.json (project state, ignored by git — "
                  "this machine's team runs from it)")
        else:
            print(f"autopromote: {project.name} is NOT provisioned — promotion is manual again")
        if args.json:
            print(json.dumps(block, indent=2))
        return 0

    if not args.run:
        print(autopromote.line(project))
        # The weekly rule's question is "when did production last change", and the
        # only honest answer is Play's — so ask live, here, once.
        try:
            from team.promote import production_now
            live = production_now(project)
            if live.get("date"):
                print(f"  weekly:   production v{live.get('version') or '?'} last changed "
                      f"{live.get('date')} ({live.get('days')} days ago, read live from Play)")
            else:
                print(f"  weekly:   production age UNKNOWN — {live.get('why') or 'Play did not answer'}")
        except Exception as e:      # a query command must not die on a network hiccup
            print(f"  weekly:   production age unavailable ({e})")
        state = state_of(project)
        target = autopromote.candidate(state)
        if target:
            call = autopromote.rc_call(state, target)
            verdict = ("called NOT a release candidate — VETOED"
                       if call is not None and not call.get("rc")
                       else "release candidate, CRITICAL FIX — eligible before the 7-day wait"
                       if call is not None and call.get("critical")
                       else "release candidate" if call is not None
                       else "no rc call recorded — the standing ask decides")
            print(f"  candidate: v{target} — {verdict}")
        else:
            print("  candidate: none — the ledger names no shipped version yet")
        return 0

    res = autopromote.run(project, version=args.version, yes=bool(args.yes), log=print)
    status = str(res.get("status") or "")
    if args.json:
        print(json.dumps(res, indent=2))
    if res.get("rule") == "weekly":
        prod = res.get("production_before") or {}
        print(f"AUTOPROMOTE: WEEKLY — production v{prod.get('version') or '?'} last changed "
              f"{prod.get('date') or '?'} ({prod.get('days')} days ago); the owner's "
              f"weekly rule promotes v{res.get('version')}")
    if status == "not-provisioned":
        print(f"AUTOPROMOTE: not provisioned — {res.get('error')}")
        return 1
    if status == "nothing-to-promote":
        print(f"AUTOPROMOTE: nothing to promote — {res.get('error')}")
        return 0
    if status == "already-promoted":
        print(f"AUTOPROMOTE: v{res.get('version')} is already on production — nothing sent")
        return 0
    if status == "held":
        print(f"AUTOPROMOTE: HELD — {res.get('error')}")
        return 0
    if status in ("refused", "ERROR"):
        print(f"AUTOPROMOTE: {status} — {res.get('error')}")
        return 1
    if status == "DRY-RUN":
        print(f"AUTOPROMOTE: dry run — v{res.get('version')} would go to production "
              f"({', '.join(res.get('versionCodes') or [])}); re-run with --yes")
        return 0
    print(f"AUTOPROMOTE: {status} — v{res.get('version')} "
          f"({', '.join(res.get('versionCodes') or [])})")
    if res.get("review_pending"):
        print("  ⚠ Play held the automatic review (open policy issue) — send it from "
              "Play Console → Publishing overview")
    elif res.get("managed_publishing"):
        print("  ⚠ read back as DRAFT — managed publishing is ON: press Publish in Play Console")
    else:
        print("  → Google now reviews it; the console's Publishing overview shows the verdict")
    return 0


def _package_of(project: Path) -> str:
    profile = profile_of(project)
    for conn in (profile.get("connections") or {}).values():
        if isinstance(conn, dict) and conn.get("package"):
            return str(conn["package"])
    # Not declared as a connection yet: the app id in the build file is the same
    # string Play knows it by, so read it rather than refusing to look.
    try:
        from team.store_readiness import _find_gradle_files, _strip_code_comments

        text = "\n".join(f.read_text(errors="ignore") for f in _find_gradle_files(project))
        m = re.search(r"applicationId\s*=?\s*[\"']([A-Za-z0-9._]+)[\"']",
                      _strip_code_comments(text))
        return m.group(1) if m else ""
    except Exception:
        return ""


def _upsert_stitch_manifest_entry(project: Path, root: Path, pid: str, entry: dict) -> None:
    """Insert or update one screen entry in docs/stitch/manifest.json and .pipeline copy."""
    out = root / "docs" / "stitch"
    out.mkdir(parents=True, exist_ok=True)
    mpath = out / "manifest.json"
    try:
        manifest = json.loads(mpath.read_text()) if mpath.is_file() else {}
    except Exception:
        manifest = {}
    screens = list(manifest.get("canonical_screens") or [])
    idx = next((i for i, s in enumerate(screens) if str(s.get("id")) == str(entry.get("id"))), None)
    if idx is not None:
        merged = {**screens[idx], **entry}
        screens[idx] = merged
    else:
        screens.append(entry)
    manifest["project"] = project.name
    manifest["project_id"] = pid
    manifest["synced_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    manifest["canonical_screens"] = screens
    payload = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    mpath.write_text(payload)
    if Path(root).resolve() == Path(project).resolve():
        p_copy = pipeline_dir(project) / "stitch_manifest.json"
        if p_copy.parent.is_dir():
            p_copy.write_text(payload)


def _load_stitch_manifest(root: Path) -> dict:
    mpath = root / "docs" / "stitch" / "manifest.json"
    try:
        return json.loads(mpath.read_text()) if mpath.is_file() else {}
    except Exception:
        return {}


def _write_stitch_manifest(project: Path, root: Path, manifest: dict) -> None:
    payload = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    out = root / "docs" / "stitch"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(payload)
    # The .pipeline mirror only belongs to the checkout that owns it: writing the
    # MAIN checkout's copy from a worktree run leaves an uncommitted file in a tree
    # nobody judged, which is the exact "exists only on this disk" defect.
    if Path(root).resolve() != Path(project).resolve():
        return
    p_copy = pipeline_dir(project) / "stitch_manifest.json"
    if p_copy.parent.is_dir():
        p_copy.write_text(payload)


def _retired_ids(manifest: dict) -> set[str]:
    """Every SCREEN id the ledger says is dead.

    A row spans a surface: `id` is the surface that survives, `stitch_id` is the
    dead screen. Reading `id` as dead too made a surface that had ever retired a
    duplicate (BookSwap's `library`) unresolvable — `stitch-adopt --onto library`
    skipped the canonical row and adopted onto the duplicate instead, and the
    ledger gate then saw the same id as both retired and canonical. Only a row
    with no `stitch_id` (an older single-id row) falls back to `id`.
    """
    dead: set[str] = set()
    for r in manifest.get("retired_screens") or []:
        stitch = str(r.get("stitch_id") or "").strip()
        v = stitch or str(r.get("id") or "").strip()
        if v:
            dead.add(v)
    return dead


def _render_retired_ledger(root: Path, manifest: dict) -> None:
    """Render RETIRED.md FROM the manifest: one copy of the truth, never two.

    The ledger used to be hand-appendable prose beside a manifest nobody
    reconciled with it, so BookSwap ended up with a dead id listed as canonical
    and a `replaced_by` pointing at a screen that was itself neither. A file
    that is rendered cannot disagree with its source.
    """
    ledger = root / "docs" / "stitch" / "RETIRED.md"
    retired = list(manifest.get("retired_screens") or [])
    if not retired:
        if ledger.is_file():
            ledger.unlink()
        return
    canonical = {str(s.get("stitch_id") or s.get("id"))
                 for s in manifest.get("canonical_screens") or []}
    lines = [
        "# Retired Stitch screens", "",
        "Rendered from `manifest.json` → `retired_screens` by `devteam stitch-retire`;",
        "do not hand-edit. Stitch has no delete-screen call, so a replaced screen stays",
        "in the project. These ids are dead: do not design against them, do not export",
        "them, do not restore them. A surface's OWN id is never retired — a new design",
        "is adopted onto it (see `devteam stitch-adopt`).", "",
        "| surface | retired stitch id | replaced by | when | reason |",
        "|---|---|---|---|---|",
    ]
    for r in sorted(retired, key=lambda r: str(r.get("retired_at") or "")):
        by = str(r.get("replaced_by") or "")
        mark = f"`{by}`" if by else "—"
        if by and by not in canonical:
            mark += " ⚠ not canonical"
        lines.append(f"| {r.get('id') or '—'} | `{r.get('stitch_id')}` | {mark} | "
                     f"{r.get('retired_at') or ''} | {r.get('reason') or ''} |")
    ledger.write_text("\n".join(lines) + "\n")


def _retire_stitch_screen(project: Path, root: Path, logical_id: str, old_stitch_id: str,
                          new_stitch_id: str, title: str, reason: str = "") -> dict:
    """Record a dead Stitch screen, and keep the manifest honest about it.

    Idempotent and chain-aware: retiring the same id twice adds no second row,
    and when a successor is itself superseded later, every row that pointed at
    it is re-pointed instead of leaving a dangling `replaced_by`.
    """
    import shutil as _sh

    manifest = _load_stitch_manifest(root)
    old = str(old_stitch_id or "").strip()
    new = str(new_stitch_id or "").strip()
    surf = str(logical_id or old)
    retired = list(manifest.get("retired_screens") or [])
    dropped: list[str] = []

    # 1. one row per dead id, and earlier links to this id now name its successor
    row = next((r for r in retired if str(r.get("stitch_id") or "") == old), None)
    if row is None:
        row = {"id": surf, "stitch_id": old, "title": title, "replaced_by": new,
               "retired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if reason:
            row["reason"] = reason
        retired.append(row)
    else:
        if new:
            row["replaced_by"] = new
        if reason:
            row["reason"] = reason
        row["title"] = row.get("title") or title
    if new:
        for r in retired:
            if (str(r.get("replaced_by") or "") == old
                    and str(r.get("stitch_id") or "") != old):
                r["replaced_by"] = new
    manifest["retired_screens"] = retired

    # 2. one canonical entry per surface: a retired id is never one of them
    dead = _retired_ids(manifest) | {old}
    keep: list[dict] = []
    for s in manifest.get("canonical_screens") or []:
        sid = str(s.get("id") or "")
        stitch = str(s.get("stitch_id") or sid)
        # The row is alive iff the screen it serves is alive. The SURFACE id may
        # legitimately equal a dead stitch id (a surface that was never adopted
        # keeps its historical id), so never test the surface id here.
        if stitch not in dead:
            keep.append(s)
            continue
        dropped.append(sid)
        stray = root / "docs" / "stitch" / "screens" / sid
        if stray.is_dir() and sid != surf:
            _sh.rmtree(stray, ignore_errors=True)
    manifest["canonical_screens"] = keep
    manifest["synced_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_stitch_manifest(project, root, manifest)
    _render_retired_ledger(root, manifest)
    return {"retired": old, "surface": surf, "replaced_by": new, "dropped_canonical": dropped}


def _resolve_stitch_screen_entry(project: Path, screen_ref: str, *,
                                 stitch_pid: str = "",
                                 include_retired: bool = False) -> dict | None:
    """Resolve a screen id or title from the manifest, then from live Stitch.

    A retired id is never resolvable: the ledger exists so that nobody designs
    against a dead copy, and a resolver that ignores it hands the dead copy back
    anyway (BookSwap's `dc488d60` was both retired and canonical for a day).
    """
    q = (screen_ref or "").strip().lower()
    if not q:
        return None
    for mpath in (project / "docs" / "stitch" / "manifest.json",
                  pipeline_dir(project) / "stitch_manifest.json"):
        if not mpath.is_file():
            continue
        try:
            manifest = json.loads(mpath.read_text())
        except Exception:
            continue
        screens = manifest.get("canonical_screens") or []
        dead = set() if include_retired else _retired_ids(manifest)
        for s in screens:
            sid = str(s.get("id") or "").lower()
            stitch = str(s.get("stitch_id") or "").lower()
            title = str(s.get("title") or "").lower()
            surface = str(s.get("surface") or "").lower()
            if (sid in dead) or (stitch and stitch in dead):
                continue
            if q == sid or q == stitch or q == title or q == surface or q in title:
                return s
    if stitch_pid:
        try:
            from team import stitch_mcp
            dead_live = set()
            if not include_retired:
                dead_live = _retired_ids(_load_stitch_manifest(project))
            for s in stitch_mcp.list_screens(stitch_pid):
                sid = str(s.get("name") or "").split("/")[-1]
                title = str(s.get("title") or "")
                if not include_retired and sid in dead_live:
                    continue
                if q == sid.lower() or q == title.lower() or q in title.lower():
                    return {"id": sid, "stitch_id": sid, "title": title,
                            "surface": s.get("surface") or "", "_raw": s}
        except Exception:
            pass
    return None


def cmd_stitch_prompt(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.design import compile_stitch_screen_prompt
    screen_type = getattr(args, "screen", "main")
    prompt = compile_stitch_screen_prompt(project, screen_type=screen_type,
                                          device=getattr(args, "device", "MOBILE"))
    print(f"STITCH MCP SCREEN PROMPT ({project.name.upper()} • {screen_type.upper()}):")
    print("=" * 65)
    print(prompt)
    print("=" * 65)
    return 0


def cmd_stitch_screen(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.design import compile_stitch_screen_prompt
    from team import stitch_mcp
    from team.design_validator import audit_design_drift, format_drift_report

    screen_type = getattr(args, "screen", "main")
    device = getattr(args, "device", "MOBILE")
    model_id = getattr(args, "model", "GEMINI_3_8_FLASH")
    force = getattr(args, "force", False)
    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project
    # A SCREEN IS ONLY AS PRECISE AS ITS PROMPT. `compile_stitch_screen_prompt`
    # takes a per-surface spec (zones, CTAs, context); without one it describes
    # the screen from the project's generic vision, and the model may answer for
    # a neighbouring surface (seen 2026-11-18: an onboarding request produced a
    # second shelf-scan screen, fidelity 100/100 against the wrong brief).
    spec = None
    spec_path = getattr(args, "spec", None)
    if spec_path:
        try:
            spec = json.loads(Path(spec_path).read_text())
        except (OSError, ValueError) as exc:
            print(f"  ✗ --spec is not readable JSON: {exc}")
            return 1
        if not isinstance(spec, dict):
            print("  ✗ --spec must be a JSON object ({title, context, zones, ctas, telemetry})")
            return 1
    prompt = compile_stitch_screen_prompt(project, screen_type=screen_type, spec=spec,
                                          device=device)

    profile = profile_of(project)
    design_cfg = profile.get("design") or {}
    stitch_pid = str(design_cfg.get("stitch_project_id") or "")
    design_system = str(design_cfg.get("design_system_id") or "") or None

    existing = _resolve_stitch_screen_entry(project, screen_type, stitch_pid=stitch_pid)
    existing_device = str((existing or {}).get("deviceType") or "").upper()
    if existing and existing_device and existing_device != str(device or "MOBILE").upper():
        # A screen for ANOTHER device is a different surface, not this one's draft.
        # Treating a title match across devices as the same surface is how a phone
        # "Wishes near you" was adopted onto the DESKTOP screen's id and overwrote
        # the export the web client is built from (2026-11-29).
        print(f"  ~ '{existing.get('title')}' is a {existing_device} screen; "
              f"generating a separate {str(device).upper()} screen")
        existing = None
    if existing and getattr(args, "generate", False) and not force:
        print(f"  ! Existing Stitch screen matches '{screen_type}': {existing.get('title')} (id: {existing.get('id')})")
        print("    Prefer a targeted in-place tweak instead of generating a new screen from scratch:")
        print(f"    python3 cli.py stitch-tweak {project.name} --screen-id {existing.get('id')} --change \"<your tweak>\"")
        print("    Pass --force if you genuinely want to generate a brand-new screen.")
        return 1

    if getattr(args, "generate", False):
        if not stitch_pid:
            print(f"  ✗ No stitch_project_id declared in {project.name}/.pipeline/profile.json under 'design'.")
            print("    Please set 'stitch_project_id' in profile.json first.")
            return 1
        clean_pid = stitch_pid.split("/")[-1]
        print(f"Generating Stitch screen '{screen_type}' for project {clean_pid} using {model_id}...")
        try:
            screen = stitch_mcp.generate_screen(
                clean_pid, prompt, device=device, model_id=model_id,
                design_system=design_system, log=print,
            )
            screens_dir = root / "docs" / "stitch" / "screens"
            if existing and str(existing.get("id") or ""):
                # --force on a surface that already exists: the new screen is a DRAFT
                # for that surface. Adopting it onto the surface's own id keeps one
                # entry per surface; exporting it as-is would mint a second canonical
                # row and leave the old screen dead with nobody recording it.
                draft = {"stitch_id": str(screen.get("name") or "").split("/")[-1],
                         "title": str(screen.get("title") or screen_type)}
                try:
                    _adopt_stitch_draft(project, root, clean_pid, draft, existing,
                                        reason=f"generate --force: {screen_type}")
                    print(f"  ✓ adopted the new screen onto surface {existing.get('id')} "
                          f"({existing.get('stitch_id')})")
                    entry = {"id": existing.get("id"), "stitch_id": existing.get("stitch_id"),
                             "title": existing.get("title") or screen_type,
                             "html": f"screens/{existing.get('id')}/index.html"}
                except Exception as exc:  # noqa: BLE001
                    print(f"  ! adopt failed ({str(exc)[:140]}); recording the new screen "
                          f"and retiring the replaced one")
                    entry = stitch_mcp.export_one_screen(
                        screen, screens_dir, log=print, title_hint=screen_type)
                    if entry:
                        _upsert_stitch_manifest_entry(project, root, clean_pid, entry)
                        _retire_stitch_screen(
                            project, root, str(existing.get("id")), str(existing.get("stitch_id")),
                            str(entry.get("stitch_id") or ""),
                            str(existing.get("title") or screen_type),
                            reason="generate --force (adopt unavailable)")
            else:
                entry = stitch_mcp.export_one_screen(
                    screen, screens_dir, log=print, title_hint=screen_type)
                if entry:
                    _upsert_stitch_manifest_entry(project, root, clean_pid, entry)
            if not entry:
                print("  ✗ Stitch returned a screen without a valid id.")
                return 1
            html_rel = entry.get("html")
            if html_rel:
                content = (root / "docs" / "stitch" / html_rel).read_text(errors="ignore")
                report = audit_design_drift(project, prompt_text=prompt, generated_content=content, screen_name=entry.get("title") or screen_type)
                print("\n" + format_drift_report(report))
                if report.get("verdict") == "FAIL":
                    print("  ✗ Generated screen drifted or violated craft rules.")
                    return 1
            print(f"✓ Exported screen + updated docs/stitch/manifest.json in {root}")
            return 0
        except stitch_mcp.StitchError as exc:
            print(f"STITCH GENERATION FAILED: {exc}")
            return 1
    else:
        out = project / f".pipeline/stitch-prompt-{screen_type}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(prompt)
        print(f"STITCH SCREEN PROMPT ({project.name.upper()} • {screen_type.upper()}):")
        print("=" * 65)
        print(prompt)
        print("=" * 65)
        print(f"~ prompt saved -> {out.relative_to(project)}")
        if existing:
            print(f"  NOTE: Existing screen '{existing.get('title')}' (id: {existing.get('id')}) already matches '{screen_type}'.")
            print(f"  Prefer tweaking it: python3 cli.py stitch-tweak {project.name} --screen-id {existing.get('id')} --change \"<tweak>\"")
        else:
            print("  To generate via Stitch MCP using Gemini 3.8 Flash, run:")
            print(f"  python3 cli.py stitch-screen {project.name} --screen {screen_type} --generate")
        return 0


def cmd_stitch_write(args: argparse.Namespace) -> int:
    """Put a screen's OWN html back on its own Stitch id, then export it.

    The inch Stitch leaves open: `edit_screens`/`generate_variants` sometimes
    answer with DOM operations and no htmlCode artifact, so there is nothing to
    export and the design gate refuses the tweak (`TWEAK_SCREEN DID NOT EXPORT A
    STITCH TWEAK`). The failure message told the agent to write the change into
    the screen's HTML "via stitch_mcp.update_screen_content" — which no agent
    could reach, because Stitch MCP is not their tool. This verb is that path:
    the agent authors the HTML, this writes it in place (the id survives, so
    nothing needs retiring) and exports the snapshot the gate reads.
    """
    from team import stitch_mcp

    project = resolve_project(args.project)
    profile = profile_of(project)
    clean_pid = str((profile.get("design") or {}).get("stitch_project_id") or "").split("/")[-1]
    if not clean_pid:
        print(f"  ✗ No stitch_project_id declared in {project.name}/.pipeline/profile.json under 'design'.")
        return 1

    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project

    entry = _resolve_stitch_screen_entry(project, str(args.screen), stitch_pid=clean_pid)
    repo_id = str((entry or {}).get("id") or args.screen).split("/")[-1]
    sid = str((entry or {}).get("stitch_id") or repo_id).split("/")[-1]
    title = str((entry or {}).get("title") or repo_id)

    html_path = Path(args.html)
    if not html_path.is_file():
        print(f"  ✗ {html_path} does not exist")
        return 1
    html = html_path.read_text(errors="ignore")
    if not html.strip():
        print(f"  ✗ {html_path} is empty — refusing to blank the screen")
        return 1
    png = Path(args.png).read_bytes() if getattr(args, "png", None) else None
    if png is None:
        # Writing the HTML alone leaves Stitch's OLD screenshot on the screen, and
        # the export below then downloads it byte-for-byte: the snapshot showed a
        # control the HTML had removed (2026-11-29, a header close button). The
        # new HTML's own render IS the screen, at the geometry of the snapshot it
        # replaces.
        import struct
        import tempfile
        old_png = root / "docs" / "stitch" / "screens" / repo_id / "screen.png"
        w, h = 780, 1768
        if old_png.is_file():
            head = old_png.read_bytes()[:24]
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
        with tempfile.TemporaryDirectory() as tmp:
            rendered = Path(tmp) / "screen.png"
            if stitch_mcp._render_html_png(html_path, rendered, w, h, log=print):
                png = rendered.read_bytes()
            else:
                print("  ! could not render the new HTML; Stitch keeps its old screenshot "
                      "— pass --png with the screen's picture")

    try:
        stitch_mcp.update_screen_content(clean_pid, sid, html=html, png=png)
    except stitch_mcp.StitchError as exc:
        print(f"STITCH WRITE FAILED: {exc}")
        return 1
    print(f"  ✓ wrote {len(html)} bytes onto {title} ({sid})"
          + (f" + {len(png or b'')} PNG bytes" if png else ""))

    if not getattr(args, "no_export", False):
        live = stitch_mcp.get_screen(clean_pid, sid)
        screens_dir = root / "docs" / "stitch" / "screens"
        exported = stitch_mcp.export_one_screen(live, screens_dir, log=print, logical_id=repo_id)
        if exported:
            exported["title"] = str(exported.get("title") or title)
            _upsert_stitch_manifest_entry(project, root, clean_pid, exported)
            print(f"  ✓ exported docs/stitch/screens/{repo_id} (index.html + screen.png)")
            _commit_stitch_docs(project, root,
                                f"design({repo_id}): the screen's own HTML, written back", 
                                getattr(args, "no_commit", False))
    return 0


def cmd_stitch_tweak(args: argparse.Namespace) -> int:
    """Apply a targeted in-place tweak to an existing Stitch screen rather than a full redesign."""
    project = resolve_project(args.project)
    from team.design import compile_stitch_tweak_prompt
    from team import stitch_mcp
    from team.design_validator import audit_tweak_drift, format_drift_report

    profile = profile_of(project)
    stitch_pid = str((profile.get("design") or {}).get("stitch_project_id") or "")
    clean_pid = stitch_pid.split("/")[-1]
    if not clean_pid:
        print(f"  ✗ No stitch_project_id declared in {project.name}/.pipeline/profile.json under 'design'.")
        return 1

    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project
    screen_ref = getattr(args, "screen_id", None) or getattr(args, "screen", None) or ""
    if not screen_ref:
        print("  ✗ Provide --screen-id <id> or --screen <title/id> to target an existing screen.")
        return 1

    entry = _resolve_stitch_screen_entry(project, screen_ref, stitch_pid=clean_pid)
    # Two ids on purpose: the repo id is stable across tweaks, the Stitch id is
    # what the API needs. edit_screens FORKS, so conflating them adds a second
    # copy of the same surface on every tweak.
    repo_id = str((entry or {}).get("id") or screen_ref).split("/")[-1]
    sid = str((entry or {}).get("stitch_id") or repo_id).split("/")[-1]
    screen_title = str((entry or {}).get("title") or repo_id)

    # Load baseline HTML locally first, else from Stitch
    baseline_path = root / "docs" / "stitch" / "screens" / repo_id / "index.html"
    if not baseline_path.is_file():
        baseline_path = project / "docs" / "stitch" / "screens" / repo_id / "index.html"
    baseline_html = baseline_path.read_text(errors="ignore") if baseline_path.is_file() else ""
    if not baseline_html and not getattr(args, "dry_run", False):
        try:
            live_screen = stitch_mcp.get_screen(clean_pid, sid)
            raw, mime = stitch_mcp.download(live_screen)
            if "html" in mime:
                baseline_html = raw.decode(errors="ignore")
            screen_title = str(live_screen.get("title") or screen_title)
        except Exception:
            pass

    change = str(getattr(args, "change", "") or "").strip()
    if not change:
        print("  ✗ Provide --change \"<surgical tweak instruction>\".")
        return 1

    preserve = list(getattr(args, "preserve", None) or [])
    tweak_prompt = compile_stitch_tweak_prompt(
        project,
        change,
        screen_title=screen_title,
        screen_id=sid,
        preserve=preserve,
        baseline_html=baseline_html,
    )

    if getattr(args, "dry_run", False):
        print(f"STITCH SURGICAL TWEAK PROMPT ({project.name.upper()} • {screen_title}):")
        print("=" * 65)
        print(tweak_prompt)
        print("=" * 65)
        return 0

    mode = getattr(args, "mode", "auto")
    device = getattr(args, "device", "MOBILE")
    model_id = getattr(args, "model", "GEMINI_3_8_FLASH")
    creative_range = getattr(args, "range", "REFINE")
    aspects = list(getattr(args, "aspects", None) or []) or None
    variants = int(getattr(args, "variants", 1) or 1)

    print(f"Tweaking Stitch screen '{screen_title}' ({sid}) via mode={mode}...", flush=True)
    updated_screens: list[dict] = []
    try:
        if mode == "refine":
            updated_screens = stitch_mcp.generate_variants(
                clean_pid, [sid], tweak_prompt,
                creative_range=creative_range, aspects=aspects,
                variant_count=variants, device=device, model_id=model_id, log=print,
            )
        else:
            try:
                updated_screens = stitch_mcp.edit_screens(
                    clean_pid, [sid], tweak_prompt,
                    device=device, model_id=model_id, log=print,
                )
            except stitch_mcp.StitchError as exc:
                if mode == "edit":
                    raise
                print(f"  ! edit_screens unavailable/failed ({str(exc)[:120]}); falling back to generate_variants(REFINE)...")
                updated_screens = stitch_mcp.generate_variants(
                    clean_pid, [sid], tweak_prompt,
                    creative_range="REFINE", aspects=aspects,
                    variant_count=1, device=device, model_id=model_id, log=print,
                )
    except stitch_mcp.StitchError as exc:
        print(f"STITCH TWEAK FAILED: {exc}")
        return 1

    if not updated_screens:
        print("  ✗ Stitch returned no updated screen.")
        return 1

    screens_dir = root / "docs" / "stitch" / "screens"
    best_screen = updated_screens[-1]
    exported = None
    surface_id = sid          # the id the surface MUST keep serving from
    adopted = False
    if not getattr(args, "no_export", False):
        for sc in updated_screens:
            ex = stitch_mcp.export_one_screen(sc, screens_dir, log=print, logical_id=repo_id)
            if ex:
                _upsert_stitch_manifest_entry(project, root, clean_pid, ex)
                exported = ex
        forked = str((exported or {}).get("stitch_id") or "")
        if sid and forked and forked != sid:
            if getattr(args, "fork", False):
                # legacy/opt-out: the fork becomes the surface and the old id dies
                _retire_stitch_screen(project, root, repo_id, sid, forked, screen_title,
                                      reason="stitch-tweak --fork")
                surface_id = forked
                print(f"  · fork kept as the surface ({forked}); {sid} retired")
            else:
                try:
                    _adopt_stitch_draft(
                        project, root, clean_pid,
                        {"stitch_id": forked, "title": screen_title},
                        {"id": repo_id, "stitch_id": sid, "title": screen_title},
                        reason=f"tweak: {change}"[:160])
                    adopted = True
                    print(f"  ✓ adopted {forked} onto surface {repo_id} ({sid}) — the "
                          f"surface id never moves, so nothing is retired")
                except Exception as exc:  # noqa: BLE001 - fall back, never lose the tweak
                    print(f"  ! adopt failed ({str(exc)[:140]}) — retiring the fork's "
                          f"predecessor instead")
                    _retire_stitch_screen(project, root, repo_id, sid, forked, screen_title,
                                          reason="adopt failed")
                    surface_id = forked
        if adopted:
            snap = root / "docs" / "stitch" / "screens" / repo_id / "index.html"
            new_html = snap.read_text(errors="ignore") if snap.is_file() else ""
        elif exported and exported.get("html"):
            new_html = (root / "docs" / "stitch" / exported["html"]).read_text(errors="ignore")
        else:
            raw, _ = stitch_mcp.download(best_screen)
            new_html = raw.decode(errors="ignore")
    else:
        raw, _ = stitch_mcp.download(best_screen)
        new_html = raw.decode(errors="ignore")

    report = audit_tweak_drift(
        project,
        baseline_html=baseline_html,
        tweaked_html=new_html,
        change_request=change,
        screen_name=str(best_screen.get("title") or screen_title),
        preserve=preserve,
    )
    print("\n" + format_drift_report(report))

    # One corrective pass. Stitch obeys about nine instructions in ten; the audit
    # now names the survivor, so a second edit can be issued against it alone.
    attempts = 1
    while (report.get("verdict") == "FAIL" and report.get("retry_prompt")
           and attempts < 2 and not getattr(args, "no_export", False)):
        target = str((exported or best_screen).get("stitch_id") or sid)
        print(f"  \u21bb corrective pass {attempts + 1} on {target}: "
              f"{str(report['retry_prompt'])[len('Keep layout, spacing, colours and components identical. Text only. '):][:120]}")
        try:
            corrected = stitch_mcp.edit_screens(
                clean_pid, [target], str(report["retry_prompt"]),
                device=device, model_id=model_id, log=print)
        except stitch_mcp.StitchError as exc:
            print(f"  ! corrective pass failed: {str(exc)[:140]}")
            break
        if not corrected:
            break
        for sc in corrected:
            ex = stitch_mcp.export_one_screen(sc, screens_dir, log=print, logical_id=repo_id)
            if ex:
                _upsert_stitch_manifest_entry(project, root, clean_pid, ex)
                exported = ex
        if adopted:
            # the correction forked too: fold it back onto the same surface id
            try:
                _adopt_stitch_draft(
                    project, root, clean_pid,
                    {"stitch_id": str(corrected[-1].get("name") or "").split("/")[-1]},
                    {"id": repo_id, "stitch_id": surface_id, "title": screen_title},
                    reason="corrective pass")
                snap = root / "docs" / "stitch" / "screens" / repo_id / "index.html"
                new_html = snap.read_text(errors="ignore") if snap.is_file() else ""
            except Exception as exc:  # noqa: BLE001
                print(f"  ! corrective adopt failed ({str(exc)[:120]}) — auditing the fork")
                raw, _ = stitch_mcp.download(corrected[-1])
                new_html = raw.decode(errors="ignore")
        else:
            raw, _ = stitch_mcp.download(corrected[-1])
            new_html = raw.decode(errors="ignore")
        report = audit_tweak_drift(
            project,
            baseline_html=baseline_html,
            tweaked_html=new_html,
            change_request=change,
            screen_name=str(corrected[-1].get("title") or screen_title),
            preserve=preserve,
        )
        print("\n" + format_drift_report(report))
        attempts += 1

    if not getattr(args, "no_export", False) and not getattr(args, "no_commit", False) and root == project:
        import subprocess as _sp
        _sp.run(["git", "add", "docs/stitch"], cwd=project)
        r = _sp.run(["git", "commit", "-m",
                     f"design(stitch): tweak {screen_title}", "--", "docs/stitch"],
                    cwd=project, capture_output=True, text=True)
        if r.returncode == 0:
            print("committed: docs/stitch (push it before a release)")

    return 1 if report.get("verdict") == "FAIL" else 0


def cmd_stitch_adopt(args: argparse.Namespace) -> int:
    """Adopt a reviewed draft screen onto a surface's own id — no fork, no retirement."""
    from team import stitch_mcp

    project = resolve_project(args.project)
    profile = profile_of(project)
    clean_pid = str((profile.get("design") or {}).get("stitch_project_id") or "").split("/")[-1]
    if not clean_pid:
        print(f"  ✗ No stitch_project_id declared in {project.name}/.pipeline/profile.json under 'design'.")
        return 1
    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project

    surface = _resolve_stitch_screen_entry(project, args.onto)
    if not surface or not str(surface.get("id") or ""):
        print(f"  ✗ '{args.onto}' is not a canonical surface in docs/stitch/manifest.json.")
        print("    Adopt needs the id that must SURVIVE. If the surface is new, run")
        print(f"    `devteam stitch-screen {project.name} --generate` once and adopt after that.")
        return 1
    draft = _resolve_stitch_screen_entry(project, args.draft, stitch_pid=clean_pid)
    if not draft:
        print(f"  ✗ No screen matches draft '{args.draft}' (manifest or live Stitch).")
        return 1

    try:
        res = _adopt_stitch_draft(project, root, clean_pid, draft, surface,
                                  reason=str(getattr(args, "why", "") or ""))
    except stitch_mcp.StitchError as exc:
        print(f"ADOPT FAILED: {exc}")
        return 1
    if res.get("draft") and res["draft"] != res.get("stitch_id"):
        print(f"  · draft {res['draft']} stays in the project as a draft — delete its "
              f"scratch project when it piles up; it is not a canonical surface")
    print(f"✓ adopted onto surface {res['surface']} (Stitch id {res['stitch_id']} kept): "
          f"{res['html_bytes']} html bytes" + (", screenshot replaced" if res["png"] else ""))
    _commit_stitch_docs(project, root, f"design(stitch): adopt draft onto {res['surface']}",
                        getattr(args, "no_commit", False))
    return 0


def cmd_stitch_retire(args: argparse.Namespace) -> int:
    """Record a dead Stitch screen: ledger row, no canonical row, no export."""
    project = resolve_project(args.project)
    profile = profile_of(project)
    clean_pid = str((profile.get("design") or {}).get("stitch_project_id") or "").split("/")[-1]
    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project

    entry = _resolve_stitch_screen_entry(project, args.screen, stitch_pid=clean_pid,
                                         include_retired=True)
    if not entry:
        print(f"  ✗ No screen matches '{args.screen}' (manifest or live Stitch).")
        return 1
    # `--stitch-id` names the exact dead id. It exists because a broken ledger can
    # carry the SAME id as both the surface and its dead screen (BookSwap: surface
    # dc488d60 lived on as stitch 4accc6eb while dc488d60 was the retired one).
    forced = str(getattr(args, "stitch_id", "") or "").split("/")[-1]
    stitch_id = forced or str(entry.get("stitch_id") or entry.get("id")).split("/")[-1]
    surface = str(entry.get("id") or stitch_id)
    title = str(entry.get("title") or "")
    replaced = str(getattr(args, "replaced_by", "") or "").split("/")[-1]
    if replaced and re.fullmatch(r"[0-9a-f]{32}", replaced):
        pass  # an explicit Stitch id — allowed, the ledger names ids, not titles
    elif replaced:
        target = _resolve_stitch_screen_entry(project, replaced)
        if not target:
            print(f"  ✗ --replaced-by '{replaced}' is not a canonical screen — retire or "
                  "adopt the successor first.")
            return 1
        replaced = str(target.get("stitch_id") or target.get("id")).split("/")[-1]
    why = str(getattr(args, "why", "") or "")

    print(f"retire {title or surface} ({stitch_id})" + (f" → replaced by {replaced}" if replaced else ""))
    if not getattr(args, "yes", False):
        print("  (dry run — nothing written. Re-run with --yes to record it: the ledger row"
              " is added, the canonical row and export directory for a dead id are dropped.)")
        return 0
    res = _retire_stitch_screen(project, root, surface, stitch_id, replaced, title, reason=why)
    print(f"✓ retired {res['retired']}"
          + (f", replaced by {res['replaced_by']}" if res["replaced_by"] else " (no successor)"))
    if res["dropped_canonical"]:
        print("  dropped from canonical + exports: " + ", ".join(res["dropped_canonical"]))
    _commit_stitch_docs(project, root, f"design(stitch): retire {res['retired']}",
                        getattr(args, "no_commit", False))
    return 0


def _commit_stitch_docs(project: Path, root: Path, message: str, no_commit: bool) -> None:
    if no_commit or root != project:
        return
    import subprocess as _sp
    _sp.run(["git", "add", "docs/stitch"], cwd=project)
    r = _sp.run(["git", "commit", "-m", message, "--", "docs/stitch"],
                cwd=project, capture_output=True, text=True)
    if r.returncode == 0:
        print("committed: docs/stitch (push it before a release)")


def _adopt_stitch_draft(project: Path, root: Path, clean_pid: str, draft: dict,
                        surface: dict, reason: str = "") -> dict:
    """Write a reviewed draft's HTML/screenshot onto its surface's own Stitch id.

    `edit_screens` and `generate_*` always return a NEW screen id, and Stitch has
    no delete-screen call — so "generate, review, keep" would leave one live
    screen per tweak forever (BookSwap: 51 live screens for 34 surfaces, 17 of
    them dead). Overwriting the surface id in place keeps ONE id per surface:
    the draft is the disposable thing, and nothing needs a retirement row.
    """
    import base64 as _b64

    from team import stitch_mcp

    draft_sid = str(draft.get("stitch_id") or draft.get("id") or "").split("/")[-1]
    surf_id = str(surface.get("id") or "").split("/")[-1]
    surf_sid = str(surface.get("stitch_id") or surf_id).split("/")[-1]
    if not draft_sid or not surf_sid:
        raise SystemExit("adopt needs both a draft screen id and a surface id")

    live = stitch_mcp.get_screen(clean_pid, draft_sid)
    html = ""
    html_name = str((live.get("htmlCode") or {}).get("name") or "")
    if html_name:
        html = str(stitch_mcp.call("download_file", {"name": html_name}).get("html") or "")
    if not html:
        raise SystemExit(f"draft {draft_sid} carries no HTML — nothing to adopt")
    png = None
    shot_name = str((live.get("screenshot") or {}).get("name") or "")
    if shot_name:
        raw = stitch_mcp.call("download_file", {"name": shot_name}).get("image") or ""
        if raw:
            png = _b64.b64decode(raw)

    stitch_mcp.update_screen_content(clean_pid, surf_sid, html=html, png=png)
    refreshed = stitch_mcp.export_one_screen(
        stitch_mcp.get_screen(clean_pid, surf_sid),
        root / "docs" / "stitch" / "screens", log=print, logical_id=surf_id)
    if refreshed:
        refreshed["title"] = str(surface.get("title") or refreshed.get("title") or "")
        _upsert_stitch_manifest_entry(project, root, clean_pid, refreshed)

    manifest = _load_stitch_manifest(root)
    adopted = list(manifest.get("adopted_drafts") or [])
    adopted.append({"draft_stitch_id": draft_sid, "adopted_into": surf_sid,
                    "surface": surf_id,
                    "title": str(live.get("title") or draft.get("title") or ""),
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    **({"why": reason} if reason else {})})
    manifest["adopted_drafts"] = adopted[-200:]
    _write_stitch_manifest(project, root, manifest)
    return {"surface": surf_id, "stitch_id": surf_sid, "draft": draft_sid,
            "html_bytes": len(html), "png": bool(png),
            "html": (refreshed or {}).get("html")}


def cmd_stitch_curate(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.design import curate_stitch_manifest
    from team import stitch_mcp

    screens: list[dict] = []
    if getattr(args, "screens_json", None) and Path(args.screens_json).is_file():
        raw = json.loads(Path(args.screens_json).read_text())
        screens = raw.get("screens", raw if isinstance(raw, list) else [])
    else:
        profile = profile_of(project)
        stitch_pid = str((profile.get("design") or {}).get("stitch_project_id") or "")
        if stitch_pid:
            try:
                screens = stitch_mcp.list_screens(stitch_pid)
            except stitch_mcp.StitchError as exc:
                print(f"  ! could not query live Stitch project ({exc}); falling back to local manifest/exports")
        if not screens:
            for mpath in (project / "docs" / "stitch" / "manifest.json",
                          pipeline_dir(project) / "stitch_manifest.json"):
                if mpath.is_file():
                    try:
                        screens = json.loads(mpath.read_text()).get("canonical_screens") or []
                        if screens:
                            break
                    except Exception:
                        pass
        if not screens and (project / "docs" / "stitch" / "screens").is_dir():
            for d in sorted((project / "docs" / "stitch" / "screens").iterdir()):
                if d.is_dir():
                    screens.append({"id": d.name, "title": d.name})

    manifest = curate_stitch_manifest(project, screens)
    print("STITCH CANVAS CURATION MANIFEST")
    print("=" * 60)
    print(f"PROJECT: {manifest.get('project')}")
    print(f"CANONICAL SCREENS ({manifest.get('screen_count')}):")
    for s in manifest.get("canonical_screens", []):
        print(f"  ✓ {str(s.get('id'))[:12]}: {s.get('title')}")
    print(f"\nCANDIDATES FOR CLEANUP / OBSOLETE ({manifest.get('stale_count')}):")
    for s in manifest.get("stale_screens", []):
        print(f"  ✗ {str(s.get('id'))[:12]}: {s.get('title')}")
    print("=" * 60)
    print(f"Saved canonical manifest to: {project}/docs/stitch/manifest.json")
    return 0


def cmd_validate_design(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.design import compile_stitch_screen_prompt
    from team.design_validator import audit_design_drift, audit_tweak_drift, format_drift_report

    screen_type = getattr(args, "screen", "main")
    content = ""
    resolved_path: Path | None = None
    resolved_title = screen_type
    target_file = getattr(args, "file", None)

    if target_file:
        p = Path(target_file)
        if p.is_file():
            resolved_path = p
            content = p.read_text(errors="ignore")
    else:
        entry = _resolve_stitch_screen_entry(project, screen_type)
        if entry:
            sid = str(entry.get("id") or "")
            resolved_title = str(entry.get("title") or sid or screen_type)
            cand = project / "docs" / "stitch" / "screens" / sid / "index.html"
            if cand.is_file():
                resolved_path = cand
                content = cand.read_text(errors="ignore")
        if not content:
            for candidate in (
                project / f".pipeline/stitch_screens/{screen_type}.html",
                project / f".pipeline/storefront_templates/{screen_type}.html",
                project / ".pipeline/storefront_templates/01_hero.html",
            ):
                if candidate.is_file():
                    resolved_path = candidate
                    content = candidate.read_text(errors="ignore")
                    break

    if not content.strip():
        print(f"  ✗ No exported Stitch HTML found for '{screen_type}' in {project.name}.")
        print("    Pass --file <path> or export screens via `devteam stitch-export`.")
        return 1

    change = getattr(args, "change", None)
    baseline_file = getattr(args, "baseline", None)
    if change or baseline_file:
        baseline_html = ""
        if baseline_file and Path(baseline_file).is_file():
            baseline_html = Path(baseline_file).read_text(errors="ignore")
        elif resolved_path is not None:
            import subprocess as _sp
            try:
                rel = resolved_path.resolve().relative_to(project.resolve()).as_posix()
                r = _sp.run(["git", "show", f"HEAD:{rel}"], cwd=project, capture_output=True, text=True)
                if r.returncode == 0:
                    baseline_html = r.stdout
            except Exception:
                pass
        report = audit_tweak_drift(
            project,
            baseline_html=baseline_html,
            tweaked_html=content,
            change_request=str(change or ""),
            screen_name=resolved_title,
        )
    else:
        prompt = ""
        prompt_file = getattr(args, "prompt_file", None)
        if prompt_file and Path(prompt_file).is_file():
            prompt = Path(prompt_file).read_text(errors="ignore")
        else:
            p_cand = project / f".pipeline/stitch-prompt-{screen_type}.txt"
            if p_cand.is_file():
                prompt = p_cand.read_text(errors="ignore")
        report = audit_design_drift(project, prompt_text=prompt, generated_content=content, screen_name=resolved_title)

    print(format_drift_report(report))
    return 0 if report.get("verdict") in ("PASS", "WARNING") else 1


def cmd_console(args: argparse.Namespace) -> int:
    project = resolve_project(args.project)
    from team.console import generate_console_setup_plan, generate_playwright_script
    if getattr(args, "script", False):
        print(generate_playwright_script(project))
        return 0

    plan = generate_console_setup_plan(project)
    print(f"GOOGLE PLAY CONSOLE SETUP PLAN: {plan.get('project')}")
    print("=" * 60)
    print("\n[STORE LISTING PAYLOAD]")
    sl = plan.get("store_listing", {})
    print(f"  Title:              {sl.get('title') or '(not set)'}")
    print(f"  Short description:  {sl.get('short_description') or '(not set)'}")
    print(f"  Full description:   {sl.get('full_description_length', 0)} chars")
    print(f"  Icon (512x512):     {'✓ Present' if sl.get('icon_present') else '✗ Missing'}")
    print(f"  Banner (1024x500):  {'✓ Present' if sl.get('feature_graphic_present') else '✗ Missing'}")
    print(f"  Screenshots:        {sl.get('screenshots_count', 0)} present")

    print("\n[MANDATORY APP CONTENT DECLARATIONS]")
    for dec in plan.get("declarations", []):
        mark = "✓" if dec.get("status") == "ready" else "!"
        print(f"  {mark} {dec.get('id'):<22}: {dec.get('value')}")

    print("\n[CLOSED TESTING REQUIREMENT]")
    ct = plan.get("closed_testing", {})
    print(f"  Track:        {ct.get('track')}")
    print(f"  Rule:         {ct.get('requirement')}")
    print(f"  Google Group: {ct.get('group_email')}")

    print("\n[AUTHENTICATION & OWNER INTERVENTION]")
    for act in plan.get("owner_actions", []):
        print(f"  {act.get('type')}: {act.get('title')}")
        print(f"    Trigger:     {act.get('trigger')}")
        print(f"    Instruction: {act.get('instruction')}")
    print("=" * 60)
    return 0


def cmd_ads(args: argparse.Namespace) -> int:
    """Paid acquisition for one app: plan first, then create — never the other way.

    The plan (docs/ads-plan.json) carries every judgement: who pays, how much a
    click may cost, which searches are worth buying, what the ad says. This
    command carries the mechanics and refuses to invent any of it.
    """
    import json as _json

    from team import ads

    project = resolve_project(args.project)

    def fail(message: str) -> int:
        print(f"ADS: {message}")
        return 1

    try:
        if getattr(args, "seed", False):
            if ads.plan_path(project).is_file():
                return fail(f"{ads.PLAN_REL} already exists — edit it, or --apply a new one")
            plan = ads.seed(project)
            path = ads.save(project, plan)
            print(f"  + seeded {path.relative_to(project)}")
            print("  app identity is read from the repo; every judgement is blank on purpose")
            print(f"  fill account/campaign/ad_groups/negatives, then: "
                  f"devteam ads {project.name} --check")
            return 0

        if getattr(args, "apply", None):
            raw = _json.loads(Path(args.apply).read_text())
            issues = ads.validate(raw)
            if issues:
                print("ADS PLAN: REJECTED")
                for issue in issues:
                    print(f"  ✗ {issue}")
                return 1
            path = ads.save(project, raw)
            print(f"ADS PLAN: LOCKED — {path.relative_to(project)} "
                  f"({raw['campaign']['name']})")
            return 0

    except ads.AdsError as exc:
        return fail(str(exc))

    if getattr(args, "images", False) or getattr(args, "push_images", False):
        from team import ads_images
        try:
            if getattr(args, "images", False):
                res = ads_images.generate(project, force=bool(getattr(args, "force", False)),
                                          log=print)
                print(f"ADS IMAGES: {len(res['shipped'])} shipped · {len(res['refused'])} refused "
                      f"(painted by {res['provider']})")
                for s_ in res["shipped"]:
                    print(f"  ✓ {s_['file']}  {s_['ratio']}  crop loss {s_['crop_loss']:.0%}")
                for r_ in res["refused"]:
                    print(f"  ✗ {r_['id']}: {r_['why']}")
                if not res["ocr"]:
                    print("  ! tesseract is not installed — the no-text check could not run; "
                          "open the preview before pushing")
                if res["preview"]:
                    print(f"  preview   {res['preview']}")
                    print("  commit distribution/ads/** — an image only on disk is not delivered")
                return 1 if res["refused"] else 0
            res = ads_images.push(project, campaign=getattr(args, "campaign", None),
                                  customer=getattr(args, "customer", None),
                                  replace=bool(getattr(args, "replace", False)),
                                  commit=bool(getattr(args, "commit", False)))
        except ads.AdsError as exc:
            return fail(str(exc))
        print(f"ADS IMAGES PUSH: {res['campaign']} ({res['customer']}) · {res['ads']} app ad(s) · "
              f"{', '.join(res['files'])}")
        print("  " + ("pushed " + str(len(res.get('assets', []))) + " asset(s)"
                      + (" — replaced the ad's images" if res["replace"] else "")
                      if res["status"] == "pushed" else "dry run — add --commit"))
        return 0

    if getattr(args, "sync", False):
        try:
            plan = ads.load_plan(project)
            res = ads.sync(project, plan, commit=bool(getattr(args, "commit", False)))
        except ads.AdsError as exc:
            return fail(str(exc))
        print(f"ADS SYNC: {res['name']} ({res['campaign_id']})")
        if not res["changes"]:
            print("  nothing to change — the live campaign already matches the plan")
        for change in res["changes"]:
            print(f"  {change}")
        for extra in res["extras"]:
            print(f"  ! {extra}")
        if res["status"] == "synced":
            path = ads.record(project, plan, res)
            print(f"  applied {res['operations']} change(s) · recorded {path.name}")
        else:
            print(f"  dry run — {res['operations']} change(s) would apply; add --commit")
        return 0

    if getattr(args, "status", False):
        try:
            st = ads.status(project)
        except ads.AdsError as exc:
            return fail(str(exc))
        if not st["exists"]:
            print(f"ADS: not created — '{st['name']}' does not exist in {st['customer_id']}")
            return 0
        print(f"ADS: {st['name']}")
        print(f"  campaign  {st['campaign_id']}  {st['status']} ({st['primary_status']})")
        print(f"  budget    ₹{st['daily_budget']:.0f}/day · account {st['customer_id']}")
        print(f"  built     {st['ad_groups']} ad groups · {st['ads']} ads · {st['keywords']} keywords")
        print(f"  serving   {st['impressions_30d']:,} impressions · "
              f"{st['clicks_30d']:,} clicks · ₹{st['cost_30d']:.0f} spent (last 30 days)")
        print(f"  keywords  {st['eligible_keywords']} eligible · "
              f"{st['below_first_page_bid']} below first-page bid · "
              f"{st['rarely_served']} rarely served")
        # Enabled is not serving. Zero impressions has exactly two in-account
        # causes the API can name; print the cause and exit non-zero so a
        # scripted check cannot read "ENABLED" as "running".
        if st["status"] == "ENABLED" and st["impressions_30d"] == 0:
            if st["below_first_page_bid"]:
                print(f"  ✗ NOT SHOWING — {st['below_first_page_bid']}/{st['keywords']} "
                      "keywords are below the first-page bid; the ad-group CPC bid "
                      "is too low for this market")
                return 1
            if st["rarely_served"]:
                print(f"  ✗ NOT SHOWING — {st['rarely_served']}/{st['keywords']} "
                      "keywords are rarely served: the targeted searches have "
                      "almost no volume in this geo/language")
                return 1
            print("  ! enabled with no impressions in 30 days and no keyword "
                  "blocker — check billing, account suspension, or that the "
                  "campaign was created moments ago")
        return 0

    plan = ads.load_plan(project)
    issues = ads.validate(plan)
    if getattr(args, "check", False):
        if issues:
            print("ADS PLAN: cannot create")
            for issue in issues:
                print(f"  ✗ {issue}")
            return 1
        print(f"ADS PLAN: valid — {plan['campaign']['name']} "
              f"(₹{plan['campaign']['daily_budget']:.0f}/day, "
              f"{len(plan['ad_groups'])} ad groups, "
              f"{sum(len(g['keywords']) for g in plan['ad_groups'])} keywords)")
        return 0

    if getattr(args, "start", False) or getattr(args, "pause", False):
        try:
            result = ads.set_status(project, enable=bool(args.start))
        except ads.AdsError as exc:
            return fail(str(exc))
        if result["status"] == "unchanged":
            print(f"ADS: '{result['name']}' is already {result['after']} — nothing changed")
            return 0
        path = ads.record(project, plan, result)
        print("=" * 60)
        print("ADS HANDOVER")
        print("=" * 60)
        print(f"  campaign   {result['campaign_id']}  {result['before']} → "
              f"{result['live_status']}")
        print(f"  budget     ₹{result['daily_budget']:.0f}/day · account {result['customer_id']}")
        print(f"  record     {path.relative_to(project)}")
        if args.start:
            print(f"  to stop    devteam ads {project.name} --pause")
        print("  note       spend starts on the next auction; ads already approved go live "
              "immediately, new ones wait for policy review")
        return 0

    if getattr(args, "create", False):
        if issues:
            print("ADS PLAN: cannot create")
            for issue in issues:
                print(f"  ✗ {issue}")
            return 1
        try:
            result = ads.create(project, plan, commit=bool(args.commit),
                                enable=bool(args.enable))
        except ads.AdsError as exc:
            return fail(str(exc))
        if result["status"] == "exists":
            camp = result["campaign"]
            print(f"ADS: already exists — {camp['id']} {camp['name']} ({camp['status']})")
            print("  nothing was created; edit campaign.name to build a second campaign")
            return 0
        if result["status"] == "dry_run":
            print(f"ADS DRY RUN: {result['name']} would be created in {result['customer_id']}")
            print(f"  {result['operations']} operations · status "
                  f"{'ENABLED' if result['enabled'] else 'PAUSED'} · nothing committed")
            print(f"  → devteam ads {project.name} --create --commit"
                  f"{' --enable' if result['enabled'] else ''}")
            return 0
        path = ads.record(project, plan, result)
        camp = next((r.get("resourceName") for r in result["responses"]
                     if "campaigns" in (r.get("resourceName") or "")), "")
        print("=" * 60)
        print("ADS HANDOVER")
        print("=" * 60)
        print(f"  campaign   {camp}  ({'ENABLED' if result['enabled'] else 'PAUSED'})")
        print(f"  account    {result['customer_id']} (₹{plan['campaign']['daily_budget']:.0f}/day)")
        print(f"  built      {len(plan['ad_groups'])} ad groups · "
              f"{sum(len(g['keywords']) for g in plan['ad_groups'])} keywords · "
              f"{result['operations']} operations")
        print(f"  record     {path.relative_to(project)}")
        if not result["enabled"]:
            print(f"  to start   devteam ads {project.name} --create --commit --enable"
                  f"  (or enable in the Ads UI)")
        print("  note       new ads sit in policy review for minutes to hours")
        return 0

    # Default: describe, do not act.
    exists = None
    try:
        exists = ads.find_campaign(str(plan["account"]["customer_id"]).replace("-", ""),
                                  plan["campaign"]["name"])
    except ads.AdsError as exc:
        print(f"  (live check skipped: {exc})")
    print(f"ADS PLAN: {plan['campaign']['name']}")
    print(f"  app       {plan['app'].get('title') or plan['app'].get('name')}"
          f"  {plan['app'].get('store_url', '')}")
    print(f"  account   {plan['account']['customer_id']}"
          f"  ₹{plan['campaign']['daily_budget']:.0f}/day  {plan['campaign']['currency']}"
          f"  geo {plan['campaign']['geo']['country']}"
          f"  lang {','.join(plan['campaign']['languages'])}")
    for group in plan["ad_groups"]:
        print(f"  group     {group['name']:34s} ₹{group['cpc_bid']:.0f} max cpc · "
              f"{len(group['keywords'])} kw · {len(group['headlines'])} h / "
              f"{len(group['descriptions'])} d")
    print(f"  guards    {len(plan['negatives'])} negatives")
    print(f"  live      {('campaign ' + exists['id'] + ' ' + exists['status']) if exists else 'not created yet'}")
    if issues:
        print("  cannot create yet:")
        for issue in issues:
            print(f"    ✗ {issue}")
        return 1
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="devteam")
    sub = ap.add_subparsers(dest="cmd", required=True)

    o = sub.add_parser("onboard");     o.add_argument("project"); o.set_defaults(fn=cmd_onboard)
    s = sub.add_parser("status");      s.add_argument("project"); s.add_argument("--skip-gradle", action="store_true"); s.set_defaults(fn=cmd_status)
    sc = sub.add_parser("scan");       sc.add_argument("project"); sc.add_argument("--skip-gradle", action="store_true"); sc.set_defaults(fn=cmd_scan)
    pk = sub.add_parser("pick"); pk.add_argument("project"); pk.add_argument("--supervised", action="store_true"); pk.add_argument("--auto-refill", action="store_true", help="synthesize next horizon and refill queue if empty"); pk.set_defaults(fn=cmd_pick)
    w = sub.add_parser("worktree-start"); w.add_argument("project"); w.add_argument("--task-id", required=True); w.set_defaults(fn=cmd_worktree_start)
    q = sub.add_parser("queue"); q.add_argument("project"); q.add_argument("--done")
    q.add_argument("action", nargs="?", choices=["add", "review"])
    q.add_argument("--spec"); q.add_argument("--type")
    q.add_argument("--label"); q.add_argument("--target"); q.add_argument("--reason")
    q.add_argument("--risk"); q.add_argument("--position", choices=["head", "tail"],
                                             default="head")
    q.add_argument("--advances", help="milestone id this task serves "
                                      "(profile.goals.milestones[].id)")
    from team import queue as _queue
    q.add_argument("--effort-min", type=int, default=None,
                   help=f"minutes of developer work for this entry "
                        f"(target {_queue.DEFAULT_EFFORT_MIN}, band "
                        f"{_queue.EFFORT_BAND[0]}-{_queue.EFFORT_BAND[1]})")
    q.add_argument("--supersedes", action="append", default=[])
    q.add_argument("--law", default=None,
                   help="PRODUCT.md clause(s) a NEW entry serves, e.g. P2 or P2,P16 "
                        "(with --reason saying why)")
    q.set_defaults(fn=cmd_queue)
    ro = sub.add_parser("run-orchestrator"); ro.add_argument("project"); ro.add_argument("--prompt"); ro.add_argument("--timeout", type=int, default=5400); ro.set_defaults(fn=cmd_run_orchestrator)
    v = sub.add_parser("verify");      v.add_argument("project"); v.add_argument("--worktree"); v.add_argument("--task-spec"); v.add_argument("--skip-gradle", action="store_true"); v.add_argument("--skip-walks", action="store_true", help="every gate except the device walks; never recorded, so it cannot unlock a release"); v.set_defaults(fn=cmd_verify)
    ci_p = sub.add_parser("ci", help="print or write the canonical release workflow (tag → AAB → Play internal)")
    ci_p.add_argument("project")
    ci_p.add_argument("--write", action="store_true", help="render .github/workflows/release.yml, retire the old workflows and set the profile trigger to tag")
    ci_p.set_defaults(fn=cmd_ci)
    st_ = sub.add_parser("site", help="build and serve the local report page: every app, "
                                      "what changed, what to test (tailnet only)")
    st_.add_argument("--port", type=int, default=8788)
    st_.add_argument("--serve", action="store_true", help="serve it (Ctrl-C to stop)")
    st_.add_argument("--install", action="store_true", help="install a launchd service so it keeps serving")
    st_.add_argument("--uninstall", action="store_true")
    st_.add_argument("--status", action="store_true", help="is the page current? exits 1 when stale")
    st_.set_defaults(fn=cmd_site)
    wp = sub.add_parser("worktree-prune", help="remove task worktrees whose work already landed (dry run unless --yes)")
    wp.add_argument("project")
    wp.add_argument("--yes", action="store_true", help="actually remove merged worktrees and their dt/ branches")
    wp.add_argument("--force", action="store_true", help="also remove merged worktrees that still have uncommitted work (this DISCARDS it)")
    wp.add_argument("--force-live", dest="force_live", action="store_true",
                    help="also act on a tree touched inside the settle window — a run may be using it "
                         "(lock state is not proof: an unlocked live tree is the incident this guards)")
    wp.set_defaults(fn=cmd_worktree_prune)
    gr = sub.add_parser("graph", help="one run as a graph: separate AIs write the test, the code "
                                      "and the review; code owns the order, the retry limits and "
                                      "the release-candidate call. Run it again to continue")
    gr.add_argument("project", nargs="?", help="an app, or `new` for one that does not exist yet")
    gr.add_argument("--idea", help="with `new`: the owner's words for the app, verbatim")
    gr.add_argument("--request", help="the owner's words for this app: judged against its rules, "
                                      "then built first")
    gr.add_argument("--task-spec", help="build this spec instead of planning and picking")
    gr.add_argument("--stop-before", help="stop before this step (e.g. release)",
                    choices=["plan", "pick", "worktree", "acceptance", "develop", "gates",
                             "review", "walk", "verify", "release", "finish",
                             "scaffold", "repo", "services", "firstbuild"])
    gr.add_argument("--answer", help="answer the question the run is waiting on ('stop' ends it)")
    gr.add_argument("--new", action="store_true", help="drop the open run and start another")
    gr.add_argument("--status", action="store_true", help="what each step did, and what is next")
    gr.add_argument("--diagram", action="store_true", help="print the graph as Mermaid")
    gr.add_argument("--map", nargs="?", const="", metavar="STEP",
                    help="every step, its parts, the data it reads and writes, what is missing; "
                         "or one step or component")
    gr.add_argument("--unattended", action="store_true",
                    help="nobody can answer: a question is mailed and the run ends blocked")
    gr.add_argument("--coder", choices=["claude-sub", "agy-sub", "opencode-sub"])
    gr.add_argument("--reviewer", choices=["claude-sub", "agy-sub", "opencode-sub"])
    gr.set_defaults(fn=cmd_graph)
    cn = sub.add_parser("connections", help="which services an app is connected to, seen by "
                                            "code, and who makes each missing one")
    cn.add_argument("project")
    cn.add_argument("--fix", action="store_true", help="make those that need only a setting")
    cn.add_argument("--json", action="store_true")
    cn.set_defaults(fn=cmd_connections)
    em = sub.add_parser("emulators");  em.add_argument("project"); em.add_argument("--record", action="store_true"); em.add_argument("--reset", action="store_true"); em.set_defaults(fn=cmd_emulators)
    r = sub.add_parser("release");     r.add_argument("project"); r.add_argument("--worktree", required=True); r.add_argument("--task-spec", required=True)
    r.add_argument("--rc", choices=["yes", "no"], default=None,
                   help="is this build a release candidate? Decided HERE, before the tag, "
                        "so the name can carry -rc.N (it used to be recorded after the build). "
                        "OMIT IT when the agent has not judged the build yet: no verdict is then "
                        "recorded, because the call belongs to the agent that made the change "
                        "(`devteam rc <project> --version <v> --yes|--no`) and a version-derived "
                        "note is not a judgement")
    r.set_defaults(fn=cmd_release)
    rec = sub.add_parser("record"); rec.add_argument("project")
    rec.add_argument("--task"); rec.add_argument("--task-spec"); rec.add_argument("--result", required=True,
              choices=["shipped", "failed", "blocked"])
    rec.add_argument("--note"); rec.add_argument("--version"); rec.add_argument("--commit")
    rec.set_defaults(fn=cmd_record)
    rcp = sub.add_parser("rc", help="record the release-candidate call for a shipped "
                                    "build — the LLM that made the change decides it")
    rcp.add_argument("project")
    rcp.add_argument("--version", help="defaults to the last shipped version")
    g = rcp.add_mutually_exclusive_group(required=True)
    g.add_argument("--yes", action="store_true", help="this build IS a release candidate")
    g.add_argument("--no", action="store_true", help="this build is NOT a release candidate")
    rcp.add_argument("--note", help="the agent's one line of why")
    rcp.add_argument("--critical", action="store_true",
                     help="with --yes: this build is a crucial fix and may go to production "
                          "before the 7-day weekly wait; who marked it and why are recorded "
                          "and carried into the launch")
    rcp.add_argument("--owner", action="store_true",
                     help="mark this as the owner's own call rather than the agent's")
    rcp.set_defaults(fn=cmd_rc)
    po = sub.add_parser("poll");       po.add_argument("project"); po.add_argument("--tail", type=int, default=60); po.set_defaults(fn=cmd_poll)
    fb = sub.add_parser("firebase",
                        help="declare the Firebase App Distribution target (app id + group) "
                             "the release workflow's QA job ships debug builds to")
    fb.add_argument("project")
    fb.add_argument("--app-id", help="Firebase Android app id (1:<number>:android:<hash>)")
    fb.add_argument("--groups", default=None, help="App Distribution group alias (e.g. qa)")
    fb.add_argument("--project-id", help="Firebase project id (used for the upload)")
    fb.add_argument("--debug-task", help="exact Gradle debug task for a flavored module")
    fb.add_argument("--debug-apk", help="path to the debug apk a distributed build produces")
    fb.set_defaults(fn=cmd_firebase)
    rn = sub.add_parser("runner",
                        help="declare the machine (self-hosted runner labels) a project's "
                             "release workflow may build on when GitHub refuses paid jobs")
    rn.add_argument("project")
    rn.add_argument("--labels", help="labels the runner registered with, comma separated "
                                     "(e.g. 'self-hosted,macOS,ARM64,devteam')")
    rn.add_argument("--clear", action="store_true", help="undeclare the machine")
    rn.set_defaults(fn=cmd_runner)
    a = sub.add_parser("alarm");       a.add_argument("project"); a.set_defaults(fn=cmd_alarm)
    ml = sub.add_parser("mail", help="the OWNER's inbox: one email address that a decision "
                                     "the pipeline hands back is delivered to (set/connect/"
                                     "test/inbox/send/ask/resolve)")
    ml.add_argument("action", nargs="?", default="status",
                    help="status | set | connect | test | inbox | send | ask | resolve "
                         "(a project name alone means `inbox <project>`)")
    ml.add_argument("project", nargs="?")
    ml.add_argument("--to", help="the owner's address that receives escalations")
    ml.add_argument("--from", dest="sender", help="From: (defaults to the SMTP user)")
    ml.add_argument("--provider", choices=sorted(("gmail", "icloud", "fastmail",
                                                 "outlook", "custom")),
                    help="preset for host/port/mode")
    ml.add_argument("--host"); ml.add_argument("--port", type=int)
    ml.add_argument("--mode", choices=["starttls", "ssl", "plain"])
    ml.add_argument("--user", help="SMTP login (defaults to --from/--to)")
    ml.add_argument("--password-stdin", action="store_true",
                    help="read the SMTP password from stdin; it goes to the Keychain")
    ml.add_argument("--oauth-client-id",
                    help="set: the Desktop-app OAuth client id (Google Cloud → Clients)")
    ml.add_argument("--oauth-client-secret",
                    help="set: the Desktop-app OAuth client secret (stored 0600)")
    ml.add_argument("--on", action="store_true", help="resume mail")
    ml.add_argument("--off", action="store_true", help="mute mail (asks still recorded)")
    ml.add_argument("--note", help="a line stored with the setup")
    ml.add_argument("--title", help="ask: the one-line subject of the proposal")
    ml.add_argument("--question", help="ask: what must be decided, in plain words")
    ml.add_argument("--why", help="ask: the evidence (analytics, reviews, a walk)")
    ml.add_argument("--command", help="ask: the command that records the owner's answer")
    ml.add_argument("--law", help="ask: the clause the proposal serves or amends")
    ml.add_argument("--id", help="resolve: the proposal id")
    ml.add_argument("--all", action="store_true", help="send/inbox: every onboarded app")
    ml.add_argument("--force", action="store_true", help="send: re-send even if already sent")
    ml.add_argument("--no-send", action="store_true", help="ask: record without mailing")
    ml.add_argument("--dry-run", action="store_true")
    ml.add_argument("--json", action="store_true")
    ml.set_defaults(fn=cmd_mail)
    rs = sub.add_parser("research");   rs.add_argument("project"); rs.add_argument("--no-llm", action="store_true")
    rs.add_argument("--apply-result", help="synthesis JSON produced by the host tool's native agent; applies through the same validation + goal gate")
    rs.add_argument("--focus", help="the owner's scoped review request for this cycle (e.g. 'review the existing UX'); injected into the prompt as a labelled block")
    rs.set_defaults(fn=cmd_research)
    m = sub.add_parser("market", help="run Tavily web & market research for an app thesis, feature, or design pattern")
    m.add_argument("project")
    m.add_argument("query", nargs="?", default="", help="topic, question or feature to research (defaults to project vision)")
    m.add_argument("--depth", choices=["basic", "advanced"], default="advanced")
    m.add_argument("--results", type=int, default=5)
    m.set_defaults(fn=cmd_market)
    rf = sub.add_parser("refill", help="scan market/competitor horizon and refill queue with next milestone tasks")
    rf.add_argument("project")
    rf.add_argument("--topic", help="optional topic or focus area (defaults to project vision)")
    rf.add_argument("--force", action="store_true", help="refill even if queue still has pending tasks")
    rf.set_defaults(fn=cmd_refill)
    lp = sub.add_parser("loop", help="autonomous multi-cycle runner with auto-refill")
    lp.add_argument("project")
    lp.add_argument("--cycles", type=int, default=1, help="number of cycles to execute (default: 1)")
    lp.add_argument("--supervised", action="store_true", help="allow picking supervised tasks")
    lp.add_argument("--no-auto-refill", action="store_true", help="do not auto-refill when queue empties")
    lp.add_argument("--no-plan", action="store_true",
                    help="skip the per-cycle plan review (priority + batching is then stale)")
    lp.add_argument("--no-llm", action="store_true",
                    help="collect signals and write the planner prompt instead of calling a model")
    lp.add_argument("--focus", help="scoped review request for this cycle's planner")
    lp.set_defaults(fn=cmd_loop)
    se = sub.add_parser("stitch-export",
                        help="download every Stitch screen (HTML + screenshot) into docs/stitch — the design spec")
    se.add_argument("project")
    se.add_argument("--no-commit", action="store_true")
    se.add_argument("--worktree",
                    help="export into this task worktree instead of the checkout (a run "
                         "must land the design spec in the tree it commits from)")
    se.set_defaults(fn=cmd_stitch_export)
    ds_ = sub.add_parser("design-system",
                         help="the app's local design system (tokens + component catalogue); design without a Stitch call")
    ds_.add_argument("project")
    ds_.add_argument("--export", action="store_true", help="write docs/design-system/ from the design module + brief")
    ds_.add_argument("--commit", action="store_true", help="with --export: commit it to origin/main")
    ds_.add_argument("--worktree", help="with --export: export from this task tree instead of the checkout")
    ds_.add_argument("--check", help="a task worktree: are its UI changes composed from the system?")
    ds_.add_argument("--base", default="origin/main")
    ds_.set_defaults(fn=cmd_design_system)
    dd_ = sub.add_parser("design-direction",
                         help="one art direction per app: identity, collisions, stock-AI defaults, the brief")
    dd_.add_argument("project")
    dd_.add_argument("--init", action="store_true", help="write the brief skeleton to fill in")
    dd_.add_argument("--approve", action="store_true", help="the owner approved this app's look as it is")
    dd_.add_argument("--redo", action="store_true", help="the owner judged this app's look bad: it needs a new direction")
    dd_.add_argument("--requested-by", help="the owner's words (required with --approve/--redo)")
    dd_.set_defaults(fn=cmd_design_direction)
    dc = sub.add_parser("design-consult",
                        help="ask the designer for one task; the answer is cached against the current Stitch state")
    dc.add_argument("project")
    dc.add_argument("--task", required=True, help="task id or queue label")
    dc.add_argument("--prompt", action="store_true", help="print the designer prompt")
    dc.add_argument("--record", help="path to the designer's JSON answer ('-' for stdin)")
    dc.add_argument("--json", action="store_true", help="machine-readable output")
    dc.add_argument(
        "--worktree",
        help="the task worktree whose docs/stitch the design gate will judge. The "
             "answer is fingerprinted against THIS tree, so a project whose checkout "
             "lags origin/main (the normal case) records against the manifest verify "
             "will read, instead of recording against a stale checkout and coming back "
             "'stale' no matter what the designer said")
    dc.set_defaults(fn=cmd_design_consult)
    comp = sub.add_parser("competition", help="run competitive recon on rivals, pricing models, and weakness analysis")
    comp.add_argument("project")
    comp.add_argument("--term", help="search term for competitor discovery (defaults to vision-derived domain)")
    comp.add_argument("--limit", type=int, default=5, help="number of competitors to analyze (default: 5)")
    comp.add_argument("--force", action="store_true", help="refresh even if the inventory is fresh")
    comp.add_argument("--terms", nargs="+", help="the market's Play search terms (saved to the profile)")
    comp.add_argument("--apply-features", help="apply a feature-inventory answer written by the host agent")
    comp.set_defaults(fn=cmd_competition)
    rvp = sub.add_parser("revamp", help="execute full-spectrum app revamp, PRD re-imagination, and legacy codebase purging")
    rvp.add_argument("project")
    rvp.add_argument("--focus", help="focus topic or domain thesis (defaults to app vision)")
    rvp.add_argument("--worktree", help="path to task worktree for isolated development / codebase purging")
    rvp.add_argument("--purge-ui", action="store_true", help="safely purge and archive obsolete legacy UI screens from worktree")
    rvp.add_argument("--purge-codebase", action="store_true", help="mechanically purge and archive all legacy Kotlin/Java application code and tests")
    rvp.add_argument("--no-force", action="store_true", help="do not force asset invalidation or doc re-synthesis")
    rvp.set_defaults(fn=cmd_revamp)
    pl = sub.add_parser("plan", help="THE PLANNER — step 2 of every run: review the plan "
                                     "against fresh data, maintain the tree and the queue, "
                                     "and hand this run its task (the queue head)")
    pl.add_argument("project")
    pl.add_argument("--no-llm", action="store_true",
                    help="stop after collection and write the prompt for the host "
                         "tool's own agent (then: --apply-result <json>)")
    pl.add_argument("--apply-result", help="planner JSON produced by the host tool's native agent")
    pl.add_argument("--focus", help="the owner's scoped review request for this cycle (e.g. 'review the existing UX'); injected into the prompt as a labelled block, so a focused review needs no hand-edited prompt")
    pl.add_argument("--max-effort", type=int, default=None,
                    help="extended effort ceiling in minutes (owner request to give a task more time / revamp in one go)")
    pl.set_defaults(fn=cmd_plan)
    do = sub.add_parser("doctor");     do.add_argument("project"); do.set_defaults(fn=cmd_doctor)
    kb = sub.add_parser(
        "keystore-backup",
        help="back up the release signing keystore to the off-repo vaults "
             "(Google Drive + ~/.config/devteam/keystores) and verify it — the "
             "exact command doctor/store-readiness print when no backup exists")
    kb.add_argument("project")
    kb.add_argument("--github-vault", help="optional private GitHub repo to hold the backup")
    kb.set_defaults(fn=cmd_keystore_backup)
    ak = sub.add_parser(
        "asks",
        help="review every open owner ask/flag: can the active host's browser control or desktop-use "
             "do it instead of the owner? (deterministic rule table, no model)")
    ak.add_argument("project")
    ak.add_argument("--json", action="store_true", help="machine payload, one row per ask")
    ak.add_argument("--strict", action="store_true",
                    help="exit 1 while any open ask is agent work (a step can refuse to relay it)")
    ak.add_argument("--selftest", action="store_true",
                    help="run the rule table's own fixed cases and exit non-zero on a misfile")
    ak.set_defaults(fn=cmd_asks)
    ad = sub.add_parser("adapt");      ad.add_argument("project")
    ad.add_argument("--dry-run", action="store_true",
                    help="report what would change without touching anything")
    ad.set_defaults(fn=cmd_adapt)
    pb = sub.add_parser("publish", add_help=True,
                        help="commit docs/goals.html and push it, then check the "
                             "GitHub Pages URL (every run's bookkeeping does this)")
    pb.add_argument("project")
    pb.set_defaults(fn=cmd_publish)
    vi = sub.add_parser("vision");     vi.add_argument("project")
    vi.add_argument("text", nargs="?", help="the owner's long-term goal, one sentence")
    vi.add_argument("--why", help="why the goal changed (optional)")
    vi.set_defaults(fn=cmd_vision)
    st = sub.add_parser("setup");  st.add_argument("--project", required=True)
    st.add_argument("--schedule", choices=["manual", "auto"], default="manual")
    st.add_argument("--at", default=None,
                    help=f"HH:MM anchor for the first of {scheduler.RUNS_PER_DAY} "
                         "nightly runs (default: the interleaved plan)")
    st.add_argument("--strict", action="store_true"); st.set_defaults(fn=cmd_setup)
    sch = sub.add_parser("schedules", help="list or manage registered nightly schedules")
    sch.add_argument("--remove", help="remove a project's nightly schedule, keeping it in manual mode")
    sch.add_argument("--rebalance", action="store_true",
                     help=f"re-space every installed app into {scheduler.RUNS_PER_DAY} "
                          f"run(s)/day inside "
                          f"{scheduler.WINDOW_START_HOUR:02d}:00–{scheduler.WINDOW_END_HOUR:02d}:00")
    sch.set_defaults(fn=cmd_schedules)
    du = sub.add_parser("due", help="is this app's nightly due today? (every_days in config/schedule.json)")
    du.add_argument("project")
    du.add_argument("--mark", action="store_true", help="record today as this app's last run")
    du.set_defaults(fn=cmd_due)
    rt = sub.add_parser("retire", help="officially retire an app (owner's words required)")
    rt.add_argument("project")
    rt.add_argument("--requested-by", required=True, help="the owner's own words")
    rt.add_argument("--why", help="one line: why the app is retired")
    rt.set_defaults(fn=cmd_retire)
    sg = sub.add_parser("strategy", help="what an app is FOR: competitor parity (default) "
                                         "or the owner's passion project")
    sg.add_argument("project")
    sg.add_argument("--passion", action="store_true",
                    help="mark it the owner's passion project (needs --requested-by)")
    sg.add_argument("--parity", action="store_true",
                    help="mark it a competitor-parity app (opens a rebuild)")
    sg.add_argument("--rebuild", action="store_true",
                    help="re-open the parity rebuild (the next plan redoes the matrix)")
    sg.add_argument("--show", action="store_true", help="print the parity matrix")
    sg.add_argument("--requested-by", default="", help="the owner's own words")
    sg.add_argument("--why", default="", help="one line")
    sg.set_defaults(fn=cmd_strategy)
    urt = sub.add_parser("unretire", help="bring a retired app back (owner's words required)")
    urt.add_argument("project")
    urt.add_argument("--requested-by", required=True, help="the owner's own words")
    urt.set_defaults(fn=cmd_unretire)
    cp = sub.add_parser(
        "capabilities",
        help="what the team can do, and whether this project is wired for it "
             "(a capability that landed as a new command is invisible to adapt)")
    cp.add_argument("project")
    cp.add_argument("--json", action="store_true")
    cp.set_defaults(fn=cmd_capabilities)
    an = sub.add_parser(
        "analytics",
        help="the declared analytics contract, checked against the delivered tree and "
             "the property's own 30-day event table — the gate that says whether the "
             "planner is reading the product or only its installs")
    an.add_argument("project")
    an.add_argument("--json", action="store_true")
    an.add_argument("--draft", action="store_true",
                    help="propose a declaration from the events the property already "
                         "records (.pipeline/analytics-draft.json — not written to profile)")
    an.add_argument("--declare", metavar="FILE",
                    help="write profile.analytics from a JSON file (the agent/owner confirms)")
    an.add_argument("--no-live", action="store_true",
                    help="check the declaration against the tree only (no GA4 read)")
    an.add_argument("--forget-ga4", action="store_true",
                    help="drop connections.ga4 for an app that must send nothing "
                         "(mode 'none' only) — a silent app must not declare a property")
    an.set_defaults(fn=cmd_analytics)
    cv = sub.add_parser("coverage", help="unit and UI test coverage over the shipped tree "
                                         "(the numbers the planner gates on)")
    cv.add_argument("project")
    cv.add_argument("--json", action="store_true")
    cv.set_defaults(fn=cmd_coverage)
    up = sub.add_parser("ux-plan", help="which screens need a UX audit now "
                                        "(fingerprint-driven; unchanged screens cost nothing)")
    up.add_argument("project"); up.add_argument("--json", action="store_true")
    up.set_defaults(fn=cmd_ux_plan)
    ua = sub.add_parser("ux-audit", help="one neutral first-use reaction over the screens "
                                         "this run touched (renders from the app itself)")
    ua.add_argument("project")
    ua.add_argument("--scene", help="audit one rendered scene id (docs/storefront.json)")
    ua.add_argument("--all", action="store_true", help="audit every screen with a render")
    ua.add_argument("--avd", help="AVD to boot when none is running")
    ua.add_argument("--no-device", action="store_true",
                    help="opt OUT of device evidence (not supported for a real audit: a "
                         "render cannot show keyboard/inset/network behaviour)")
    ua.set_defaults(fn=cmd_ux_audit)
    uv = sub.add_parser("ux-video", help="record declared journeys (docs/ux-flows.json) on a device "
                                         "and react to how they FEEL in motion, not just one still")
    uv.add_argument("project")
    uv.add_argument("--flow", help="record/re-act one flow id")
    uv.add_argument("--all", action="store_true", help="re-act every flow, including current ones")
    uv.add_argument("--avd", help="AVD to boot when none is running (default: the first installed)")
    uv.add_argument("--keep-emulator", action="store_true",
                    help="leave the emulator this command started running")
    uv.add_argument("--record-only", action="store_true", help="record, skip the reaction")
    uv.add_argument("--re-record", action="store_true",
                    help="re-record every declared flow (default: only new/stale ones)")
    uv.add_argument("--via", choices=["gemini", "api"], default="gemini",
                    help="who judges the motion: browser Gemini (default, same maker as the "
                         "store assets) or the vision API")
    uv.set_defaults(fn=cmd_ux_video)
    uf = sub.add_parser("ux-flow", help="drive goal-declared journeys on a device with a VISION "
                                        "model choosing each action, then judge whether a real "
                                        "user can complete them (no script: docs/ux-flows.json "
                                        "entries with a `goal` and no `steps`)")
    uf.add_argument("project")
    uf.add_argument("--flow", help="audit one goal-declared flow id")
    uf.add_argument("--avd", help="AVD to boot when none is running (default: the first installed)")
    uf.add_argument("--max-steps", type=int, default=None,
                    help=f"step budget for each flow (default: the flow's max_steps, else "
                         f"{10})")
    uf.add_argument("--keep-emulator", action="store_true",
                    help="leave the emulator this command started running")
    uf.add_argument("--worktree", metavar="PATH",
                    help="audit THIS task worktree instead of origin/main — the point is "
                         "to walk a change before it is merged (and before CI)")
    uf.add_argument("--via", choices=["api", "deterministic"], default="api",
                    help="api: a vision model navigates; deterministic: a flow that "
                         "declares assert_text is judged from the device's own "
                         "accessibility tree, with no model call")
    uf.add_argument("--no-replay", action="store_true",
                    help="ignore the journey's saved path and let the model choose every "
                         "step (a walk that reaches its goal still saves a new path)")
    uf.add_argument("--camera-poster", metavar="IMAGE",
                    help="put this image on the emulator's virtual-scene wall so a "
                         "camera-only journey (e.g. a shelf photo) has a real frame to "
                         "capture — an emulator has no shelf in front of it")
    uf.set_defaults(fn=cmd_ux_flow)
    cu = sub.add_parser("checkup", help="walk the app's CORE journeys on the delivered build: "
                                         "green records the baseline, red queues the fixes "
                                         "at the head (owner rule 2026-12-01)")
    cu.add_argument("project")
    cu.add_argument("--avd", help="AVD to boot when none is running")
    cu.add_argument("--camera-poster", metavar="IMAGE",
                    help="image on the emulator's virtual-scene wall for camera journeys")
    cu.set_defaults(fn=cmd_checkup)
    us = sub.add_parser("usage", help="is anyone using this app? after N weeks in production "
                                       "below the weekly-user line, no new feature "
                                       "milestone opens and the owner is asked continue / "
                                       "rebuild / drop (config/usage.json)")
    us.add_argument("project")
    us.add_argument("--continue-until", metavar="YYYY-MM-DD",
                    help="record the owner's answer: keep building until this date")
    us.add_argument("--requested-by", help="the owner's own words (required with "
                                           "--continue-until)")
    us.set_defaults(fn=cmd_usage)
    dg = sub.add_parser("digest", help="the weekly owner email across all apps: does the "
                                        "core job work on a phone, how many users, what "
                                        "shipped (prints; --send mails at most weekly)")
    dg.add_argument("--send", action="store_true", help="mail it (no-op within 7 days)")
    dg.add_argument("--force", action="store_true", help="send even if sent this week")
    dg.add_argument("--dry-run", action="store_true", help="build and stop before sending")
    dg.set_defaults(fn=cmd_digest)
    fp = sub.add_parser("flow-peer", help="drive the OTHER reader through the real API so "
                                          "one app can be walked through accept → number → "
                                          "handover → return (run twice, swapping which side is the app)")
    fp.add_argument("project")
    fp.add_argument("--with-reader", help="only act on offers whose counterpart is this user id "
                                          "(the reader seated in the app)")
    fp.add_argument("--peer-email", help="peer account email (or BOOKSWAP_PEER_EMAIL)")
    fp.add_argument("--peer-password", help="peer account password (or BOOKSWAP_PEER_PASSWORD)")
    fp.add_argument("--peer-token", help="peer access token instead of email/password")
    fp.add_argument("--phone", default="+91 90000 00002",
                    help="the number this peer shares for the offer")
    fp.add_argument("--create-offer", action="store_true",
                    help="first create an offer on --with-reader's shelf (app as receiver)")
    fp.add_argument("--exchange-mode", choices=["TEMPORARY", "PERMANENT"], default="TEMPORARY")
    fp.add_argument("--duration-days", type=int, default=21)
    fp.add_argument("--interval", type=float, default=3.0, help="seconds between polls")
    fp.add_argument("--timeout", type=int, default=300, help="give up after this many seconds")
    fp.add_argument("--max-actions", type=int, default=10)
    fp.add_argument("--expect-completed", action="store_true",
                    help="exit 0 only when a swap reaches COMPLETED")
    fp.add_argument("--once", action="store_true", help="one pass, then report")
    fp.add_argument("--api-url", help="override the API base read from the app")
    fp.add_argument("--json", action="store_true")
    fp.set_defaults(fn=cmd_flow_peer)
    tt = sub.add_parser("tree"); tt.add_argument("project")
    tt.add_argument("--html", action="store_true", help="write the html view and print its path")
    tt.add_argument("--open", action="store_true", help="open the html view in the browser")
    tt.set_defaults(fn=cmd_tree)
    g = sub.add_parser("goal")
    g.add_argument("project")
    g.add_argument("action", choices=["add", "park", "set-status", "retire",
                                      "reparent", "revert", "review", "log",
                                      "verdict", "phase", "update"])
    g.add_argument("--met", choices=["yes", "no"],
                   help="verdict: whether the milestone's measures are met NOW")
    g.add_argument("--evidence", help="verdict: the probe or artifact that decides it")
    g.add_argument("--id", help="the branch to change (see `goal log` / the tree page)")
    g.add_argument("--title", help="add: what this branch is for, in plain words")
    g.add_argument("--parent", help="add/reparent: vision or another branch id")
    g.add_argument("--kind", default=None,
                   choices=["goal", "subgoal", "milestone"])
    g.add_argument("--status", help="set-status: active|pending|done|parked|proposed")
    g.add_argument("--outcome", help="add: what will be true when this is done")
    g.add_argument("--phase", type=int, choices=[1, 2],
                   help="add/phase: which scope lane this feature ships in "
                        "(1 = launch, 2 = after launch); a feature with no phase "
                        "renders in an unbuildable lane")
    g.add_argument("--measure", action="append",
                   help="add: how we will know (repeatable, plain words)")
    g.add_argument("--why", help="the reason the team is changing the plan")
    g.add_argument("--by", default="agent", choices=["agent", "owner"])
    g.add_argument("--limit", type=int, default=20)
    g.add_argument("--last", action="store_true",
                   help="revert: undo the most recent change (the only mode)")
    g.set_defaults(fn=cmd_goal)
    al = sub.add_parser("align")
    al.add_argument("project")
    al.add_argument("request", nargs="?", help="the task or owner request to judge")
    al.add_argument("--task-spec", help="judge a picked task spec instead of free text")
    al.add_argument("--apply", help="apply a verdict JSON the agent wrote")
    al.set_defaults(fn=cmd_align)
    sr = sub.add_parser("store-readiness", help="audit project for Google Play Store launch readiness")
    sr.add_argument("project")
    sr.add_argument("--generate", action="store_true", help="generate missing storefront listing files, hosted privacy HTML, and starter assets")
    sr.add_argument("--score-assets", action="store_true", help="score visual storefront assets against ASO quality criteria")
    sr.set_defaults(fn=cmd_store_readiness)
    sa = sub.add_parser("store-assets", help="audit, generate, and score Google Play visual storefront assets (icon, feature graphic, screenshots)")
    sa.add_argument("project")
    sa.add_argument("--generate", action="store_true", help="synthesize marketing HTML templates and render PNG assets to distribution/listing/en-US/images")
    sa.add_argument("--render-only", action="store_true", help="render existing HTML templates to PNGs without regenerating templates")
    sa.set_defaults(fn=cmd_store_assets)
    sbr = sub.add_parser("storefront-brand",
                         help="the listing's brand assets: the Play icon (a Stitch design, "
                              "adopted) and the feature graphic (the owner's file, adopted)")
    sbr.add_argument("project")
    sbr.add_argument("--stitch-prompt", action="store_true",
                     help="print the icon prompt for Stitch and save it (the icon is a Stitch "
                          "design, never an image-model painting)")
    sbr.add_argument("--adopt-stitch", metavar="HTML",
                     help="adopt a Stitch HTML design as the Play icon: kept in "
                          "docs/storefront-icon.html, rendered at 512x512, provenance=stitch")
    sbr.add_argument("--stitch-source", default="", help="with --adopt-stitch: the Stitch screen "
                                                        "the design came from (provenance)")
    sbr.add_argument("--adopt", metavar="KIND=PATH",
                     help="record an OWNER-supplied file instead: icon=<png> | feature=<png> "
                          "(Play's exact dimensions required)")
    sbr.add_argument("--note", default="", help="why the owner supplied it (recorded)")
    sbr.add_argument("--launcher", action="store_true",
                     help="render the adopted icon artboard into the app's launcher "
                          "(raster mipmaps + adaptive foregrounds at every density) so the "
                          "icon a user taps IS the listing icon")
    sbr.add_argument("--launcher-background", default="",
                     help="with --launcher: the adaptive background colour (default: the "
                          "icon art's own corner pixel)")
    sbr.set_defaults(fn=cmd_storefront_brand)
    br = sub.add_parser("brand", help="OWNER brand feedback → Stitch artboard (from code) → app "
                                     "launcher icon → Play icon → release → publish, in one "
                                     "deterministic chain that verify refuses to skip")
    br.add_argument("project")
    br.add_argument("--feedback", metavar="TEXT",
                    help="the owner's words, verbatim: starts the change and queues the task")
    br.add_argument("--design", action="store_true",
                    help="generate the artboard in Stitch and write the app + listing icons "
                         "(run with --worktree, never in the checkout)")
    br.add_argument("--from", dest="from_file", metavar="SVG_OR_HTML",
                    help="adopt an existing Stitch artboard instead of calling Stitch")
    br.add_argument("--stitch-source", default="",
                    help="with --from: the Stitch screen the artboard came from (provenance)")
    br.add_argument("--worktree", help="the dt/<task> tree that receives the icon change")
    br.add_argument("--publish", action="store_true", help="commit the listing edit to Play")
    br.add_argument("--yes", action="store_true", help="with --publish: write to Play (default is a dry run)")
    br.add_argument("--status", action="store_true", help="where the chain stands (the default)")
    br.add_argument("--json", action="store_true", help="with --status: machine-readable")
    br.add_argument("--timeout", type=int, default=900, help="Stitch generation budget, seconds")
    br.add_argument("--reset", action="store_true",
                    help="clear an abandoned brand run deliberately (kept as a .bak file)")
    br.set_defaults(fn=cmd_brand)

    lw = sub.add_parser("law",
                        help="the product's own clauses (PRODUCT.md) and who cites "
                             "them; declaring one is mandatory unless the owner "
                             "waives it (`--waive --requested-by \"…\"`)")
    lw.add_argument("project")
    lw.add_argument("--waive", action="store_true",
                    help="record the owner's decision to run without a written law "
                         "(requires --requested-by, their own words)")
    lw.add_argument("--unwaive", action="store_true",
                    help="withdraw a recorded waiver (the law must be declared again)")
    lw.add_argument("--amend", metavar="Pn",
                    help="change one clause's sentence (owner's act; requires "
                         "--text and --requested-by)")
    lw.add_argument("--add", metavar="Pn", default="",
                    help="declare one NEW clause, sentence plus its detail "
                         "(owner's act; requires --text and --requested-by)")
    lw.add_argument("--show", metavar="Pn", default="",
                    help="print one clause as written — sentence and detail — and "
                         "what cites it")
    lw.add_argument("--text", default="", help="with --amend/--add: the one sentence")
    lw.add_argument("--detail", default=None,
                    help="with --amend/--add: the written spec under the sentence "
                         '(multi-line; --detail "" clears it)')
    lw.add_argument("--detail-file", default="",
                    help="with --amend/--add: read the detail from a file")
    lw.add_argument("--binds", default="",
                    help="with --add: the platforms it binds, e.g. app,web,backend")
    lw.add_argument("--requested-by", default="",
                    help="the owner's own words that justify a waiver or amendment")
    lw.add_argument("--cite", metavar="LABEL", default="",
                    help="tie an already-queued entry to the clause it serves "
                         "(needs --law and --why; only 'obeys' — a change to a "
                         "clause is a new request: use admit)")
    lw.add_argument("--law", default="", help="with --cite: the clause(s) it serves (Pn[,Pn])")
    lw.add_argument("--why", default="", help="with --cite: why the entry serves that clause")
    lw.add_argument("--bind", nargs=2, metavar=("NAME", "GLOB"), action="append",
                    help="name a law surface this project publishes, e.g. "
                         "--bind site 'docs/**' (required before a declared law can "
                         "pass with a page tree nobody named)")
    lw.add_argument("--unbind", nargs="+", metavar="NAME [GLOB]", action="append",
                    help="drop a glob from a named surface, or the whole surface "
                         "when no glob follows (the undo of --bind)")
    lw.set_defaults(fn=cmd_law)
    from team.admit import KINDS as _ADMIT_KINDS
    rt = sub.add_parser("admit",
                        help="THE GATE: judge one owner request against the plan, "
                             "then pin it at the queue head — or flag it and queue "
                             "nothing (nothing is executed without an 'aligned' verdict)")
    rt.add_argument("project")
    rt.add_argument("--query", help="the owner's words, verbatim (required unless --clear)")
    rt.add_argument("--kind", choices=sorted(_ADMIT_KINDS),
                    help="what kind of work this is (the agent decides; code validates)")
    rt.add_argument("--advances", default="", help="the milestone id this serves")
    rt.add_argument("--why", default="", help="one line: which outcome this serves")
    rt.add_argument("--verdict", choices=("aligned", "neutral", "against", "gap"),
                    help="the agent's alignment call; omit for the pre-check")
    rt.add_argument(
        "--law", default="",
        help="the product clause(s) this serves or amends (PRODUCT.md ids, e.g. "
             "P1,P4); required once a project declares a law")
    rt.add_argument(
        "--effect", choices=("obeys", "amends", "contradicts"),
        help="what this request does to the clause: serve it (obeys), change its "
             "words (amends), or go against it (contradicts — the owner decides; "
             "nothing is queued)")
    rt.add_argument(
        "--whatsnew", default="",
        help="public consumer-facing release note (Play Store What's New; no technical jargon)")
    rt.add_argument(
        "--platforms", default="",
        help="the clients this task is FOR, e.g. android,web (default: the clients "
             "the cited clause binds, else the phone). A bound client left out is "
             "parity debt: its counterpart task is queued at the tail")
    rt.add_argument(
        "--parity-skip", default="",
        help="the written reason a bound client is deliberately left out — no "
             "counterpart is queued")
    rt.add_argument("--dry-run", action="store_true",
                    help="run every check, queue nothing")
    rt.add_argument("--clear", action="store_true",
                    help="drop the recorded FLAGs (the owner answered or dismissed "
                         "them) — they would otherwise show in `status` forever")
    rt.add_argument("--json", action="store_true", help="machine-readable result")
    rt.set_defaults(fn=cmd_admit)
    pf = sub.add_parser("platform",
                        help="declare what each buildable unit IS — shipping | building | "
                             "dormant | tool (the owner's call; shows the map with no flag)")
    pf.add_argument("project")
    pf.add_argument("--set", nargs=2, metavar=("NAME", "STATE"),
                    help="declare one platform, e.g. --set web shipping")
    pf.add_argument("--dir", help="the platform's directory (default: keep; root for android)")
    pf.add_argument("--kind", help="gradle | node | swift | … (default: from the tree)")
    pf.add_argument("--binding", help="the law surface this client renders (law_bindings name)")
    pf.add_argument("--serve", help="dev-server command for the browser walk ({port} is filled)")
    pf.add_argument("--adopt", action="store_true",
                    help="declare the map suggested from the tree")
    pf.add_argument("--requested-by", default="", help="the owner's words (required to change)")
    pf.add_argument("--dry-run", action="store_true")
    pf.set_defaults(fn=cmd_platform)
    pa = sub.add_parser("parity",
                        help="the journey × client grid: what each client carries, what is "
                             "different by design, what is undecided, what is owed")
    pa.add_argument("project")
    pa.add_argument("--worktree", help="read the journeys a task tree declares")
    pa.add_argument("--json", action="store_true")
    pa.set_defaults(fn=cmd_parity)
    ww = sub.add_parser("web-walk",
                        help="walk one journey in a headless browser on a task tree, signed "
                             "in with the audit account against the real backend (law 5, web)")
    ww.add_argument("project", nargs="?", default="")
    ww.add_argument("--flow", help="the journey id (docs/ux-flows.json; needs web.steps)")
    ww.add_argument("--worktree", help="the task tree to serve (default: the project)")
    ww.add_argument("--platform", help="which browser client (default: the only one)")
    ww.add_argument("--url", help="walk an already-running page instead of serving the tree")
    ww.add_argument("--setup", action="store_true", help="install the browser walk driver")
    ww.set_defaults(fn=cmd_web_walk)
    tl = sub.add_parser("tools",
                        help="ONE PASS of the whole toolbox: every verb, what it "
                             "writes, what it refuses (read it before deciding a "
                             "sequence — the team does not route)")
    tl.add_argument("--all", action="store_true", help="include host plumbing")
    tl.add_argument("--json", action="store_true", help="machine-readable inventory")
    tl.set_defaults(fn=cmd_tools)
    rpl = sub.add_parser("replan",
                         help="an out-of-band change (owner edit, hand push): detect "
                              "it, ADOPT it (never revert), re-shape the project and "
                              "re-derive the queue — then stamp what the plan is built on")
    rpl.add_argument("project", nargs="?", help="omit with --all")
    rpl.add_argument("--all", action="store_true",
                     help="sweep every onboarded app (a plan-format change reaches "
                          "each app on its next run anyway; this is the now)")
    rpl.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    rpl.add_argument("--no-llm", action="store_true", help="collect and write the planner prompt instead")
    rpl.set_defaults(fn=cmd_replan)
    rec = sub.add_parser(
        "reconcile",
        help="heal the plan: drop the queue entries the ledgers already answer "
             "(the same pass save_state runs on every write; never refuses)")
    rec.add_argument("project", nargs="?", help="omit with --all")
    rec.add_argument("--all", action="store_true", help="sweep every onboarded app")
    rec.add_argument("--dry-run", action="store_true",
                     help="report what would be dropped, write nothing")
    rec.set_defaults(fn=cmd_reconcile)
    cl = sub.add_parser("closure",
                        help="CLOSURE: is a 'done' real? A branch whose tasks are all "
                             "delivered but whose measures have no evidence is a GAP — "
                             "the next task, not the next feature")
    cl.add_argument("project")
    cl.add_argument("--node", help="one branch by id")
    cl.add_argument("--require", action="store_true",
                    help="exit 1 when any built branch has no evidence (a step can refuse to move on)")
    cl.set_defaults(fn=cmd_closure)
    sb = sub.add_parser("storefront-build",
                        help="THE storefront asset pass: render, compose the designed frame, composite, gate, publish — in one deterministic order")
    sb.add_argument("project")
    sb.add_argument("--frame", default="auto",
                    help="frame name to adopt for every scene (default: auto — one frame per scene)")
    sb.add_argument("--screens", default="", metavar="DIR",
                    help="paint from screenshots CAPTURED on a device (one <scene-id>.png "
                         "per shipping scene in DIR) instead of the off-device composable "
                         "render — the seeded-reader path; poster only")
    sb.add_argument("--strict", action="store_true",
                    help="refuse an asset whose watermark heal cannot be proved clean "
                         "(default: heal best-effort, report it, and let the owner decide)")
    sb.add_argument("--poster", action="store_true",
                    help="THE rule's path, and the default: the signed-in image model paints "
                         "the WHOLE asset from the rendered screen, one prompt per scene "
                         "(browser; ChatGPT first, Gemini as fallback), then removes its "
                         "watermark and upscales to Play size")
    sb.add_argument("--plate", help="FALLBACK (needs --why): backdrop plate PNG painted by Gemini or another image model")
    sb.add_argument("--gemini", action="store_true", help="FALLBACK (needs --why): paint the backdrop plate in Gemini through the owner's Chrome")
    sb.add_argument("--layout", help="layout JSON from a previous run (re-run deterministically instead of asking the model)")
    sb.add_argument("--frame-html", help="Stitch-authored frame HTML to adopt instead of composing with the vision model")
    sb.add_argument("--stitch-source", default="", help="with --frame-html: the Stitch screen it came from")
    sb.add_argument("--brief", default="", help="composition brief handed to the vision model / plate prompt")
    sb.add_argument("--builtin", action="store_true",
                    help="FALLBACK (needs --why): ship the plain builtin template deliberately")
    sb.add_argument("--owner-approved", action="store_true", dest="owner_approved",
                    help="FALLBACK consent: the OWNER said the listing may be composed by code "
                         "instead of painted. Required by every code path together with --why; "
                         "recorded in docs/storefront-frames.json and checked by store-publish")
    sb.add_argument("--why", default="",
                    help="FALLBACK reason, required by every code-composed path (--builtin, "
                         "--gemini, --plate, --frame-html, --layout, --frame): what must stay "
                         "pixel-crisp and why the poster cannot do it. Recorded and gated at publish.")
    sb.add_argument("--publish", action="store_true", help="upload + commit the listing after the gates pass")
    sb.add_argument("--force", action="store_true", help="replace an existing composition")
    sfs = sub.add_parser("storefront-status",
                         help="what the storefront pass last did (finished / interrupted / never ran) "
                              "and whether the listing may ship — read from files, not from a report")
    sfs.add_argument("project")
    sfs.add_argument("--json", action="store_true")
    sfs.set_defaults(fn=cmd_storefront_status)
    gma = sub.add_parser("gemini-auth",
                         help="authenticate or check persistent headless Playwright for Gemini asset generation")
    gma.add_argument("--status", action="store_true", help="check status of persistent profile and prerequisites")
    gma.add_argument("--force", action="store_true", help="force re-authentication even if profile already exists")
    gma.set_defaults(fn=cmd_gemini_auth)
    sb.add_argument("--plan", action="store_true",
                    help="print which composition path this run would take (poster vs a fallback "
                         "and its reason) and exit — nothing is rendered or painted")
    sb.set_defaults(fn=cmd_storefront_build)
    sd = sub.add_parser("storefront-direction",
                        help="the direction layer: what the listing is trying to say, decided before anything is drawn")
    sd.add_argument("project")
    sd.add_argument("--seed", action="store_true",
                    help="write a valid skeleton from the spec + brand tokens (judgements deliberately empty)")
    sd.add_argument("--apply", metavar="JSON", help="validate an authored direction and save it")
    sd.add_argument("--check", action="store_true", help="validate the current file (exit 1 when it cannot drive a run)")
    sd.add_argument("--from-research", action="store_true",
                    help="with --seed: carry evidence pointers from .pipeline/research.json")
    sd.add_argument("--print", action="store_true", help="with --seed: print the skeleton instead of writing it")
    sd.add_argument("--json", action="store_true")
    sd.set_defaults(fn=cmd_storefront_direction)
    tk = sub.add_parser("takeover",
                        help="where this project stands, from state alone — and the ONE next command")
    tk.add_argument("project")
    tk.add_argument("--json", action="store_true", help="machine-readable brief")
    tk.set_defaults(fn=cmd_takeover)
    da = sub.add_parser("docs-audit",
                        help="find the team's own docs stating the same requirement twice; newest wins, older copy removed")
    da.add_argument("--fix", action="store_true",
                    help="remove the older copy of every overlap (contradictions are reported, never removed)")
    da.add_argument("--check", action="store_true",
                    help="exit non-zero when any overlap exists (the pre-commit hook's mode)")
    da.add_argument("--file", action="append",
                    help="scope to a doc (repeatable); a duplicate only counts when both copies are in scope")
    da.add_argument("--json", action="store_true", help="machine-readable report")
    da.add_argument("--rules", action="store_true",
                    help="rule coverage: which rules are code, which are still only prose, and what would retire each")
    da.add_argument("--new-only", action="store_true",
                    help="only overlaps this commit introduces (what the pre-commit hook blocks on)")
    da.add_argument("--update-baseline", action="store_true",
                    help="record the current overlaps as known (after resolving one)")
    da.set_defaults(fn=cmd_docs_audit)
    sfp = sub.add_parser("storefront-scenes",
                         help="render REAL app composables to Play screenshots via Compose preview (no emulator)")
    sfp.add_argument("project")
    sfp.add_argument("--scaffold", action="store_true", help="create docs/storefront.json + Kotlin preview harness and wire the Gradle plugin")
    sfp.add_argument("--render", action="store_true", help="render the harness off-device into .pipeline/storefront_scenes")
    sfp.add_argument("--frame", action="store_true", help="composite marketing frames into distribution/listing/en-US/images/phoneScreenshots")
    sfp.add_argument("--refresh", action="store_true", help="the standard listing update: render the delivery ref and redraw ONLY if a framed screen or word changed; says whether Play is due")
    sfp.add_argument("--frames", action="store_true", help="list adopted frame compositions and their scene assignments")
    sfp.add_argument("--design-frame", metavar="NAME",
                     help="compile the Stitch prompt for a new frame composition (writes .pipeline/storefront-frame-prompt-NAME.txt)")
    sfp.add_argument("--brief", metavar="TEXT", help="with --design-frame: the composition brief (layout idea, focal point, mood)")
    sfp.add_argument("--frame-scene", metavar="ID", help="with --design-frame: author the frame around this scene's copy (default: first scene)")
    sfp.add_argument("--vision-frame", metavar="NAME",
                     help="let the configured VISION LLM read the render and compose the layout, then verify + adopt it as a frame")
    sfp.add_argument("--backdrop", metavar="PNG",
                     help="with --vision-frame: a backdrop plate painted by Gemini (browser) or another image model, used behind the phone")
    sfp.add_argument("--gemini-brief", action="store_true",
                     help="print the paste-ready Gemini (browser) prompt for a backdrop plate, then stop")
    sfp.add_argument("--layout", metavar="PATH",
                     help="with --vision-frame: render from a hand-edited layout JSON instead of asking the model")
    sfp.add_argument("--adopt-frame", metavar="NAME",
                     help="verify a Stitch-authored HTML poster and commit it as docs/frames/NAME.html")
    sfp.add_argument("--frame-html", metavar="PATH", help="with --adopt-frame: the saved Stitch HTML file")
    sfp.add_argument("--stitch-source", metavar="URL", help="with --adopt-frame: the Stitch screen/file it came from (provenance)")
    sfp.add_argument("--assign", metavar="SCENE=FRAME", action="append",
                     help="with --frame: render SCENE inside FRAME (use builtin to revert)")
    sfp.add_argument("--review", action="store_true",
                     help="editorial pass: an LLM decides which scenes ship and in what order "
                          "(paywall/purchase surfaces are always cut); written to docs/storefront-review.json")
    sfp.add_argument("--llm", action="store_true", help="with --review: call the configured reviewer model")
    sfp.add_argument("--apply", metavar="JSON",
                     help="with --review: apply an orchestrator-authored review JSON instead of calling a model")
    sfp.add_argument("--all", action="store_true", help="scaffold, render and frame in one pass (default)")
    sfp.add_argument("--status", action="store_true", help="show scene bindings and provenance")
    sfp.add_argument("--force", action="store_true", help="overwrite the harness and existing framed screenshots")
    sfp.add_argument("--dry-run", action="store_true", help="print Gradle wiring changes without writing them")
    sfp.add_argument("--tree", metavar="PATH",
                     help="render this tree (e.g. a dt/<task> worktree) instead of the "
                          "delivery ref — so a run can react to its own pixels before "
                          "release; NOT delivery evidence, re-render from origin/main "
                          "after the merge")
    sfp.add_argument("--from-checkout", action="store_true",
                     help="render the local checkout instead of origin/main (screenshots then describe unshipped code)")
    sfp.set_defaults(fn=cmd_storefront_scenes)
    spb = sub.add_parser("store-publish",
                         help="upload the reviewed listing assets to Play in editorial order (dry run unless --yes)")
    spb.add_argument("project")
    spb.add_argument("--yes", action="store_true", help="actually upload and commit the listing edit")
    spb.set_defaults(fn=cmd_store_publish)
    sts = sub.add_parser("store-status",
                         help="record what Play says about the last delivery (policy state), "
                              "read from the console through the browser; the planner reads it")
    sts.add_argument("project")
    sts.add_argument("--sync", action="store_true",
                     help="read Play Console in the owner's browser and record what it says")
    sts.add_argument("--state", help="record a state directly: " +
                     ", ".join(__import__("team.store_status", fromlist=["STATES"]).STATES))
    sts.add_argument("--note", default="", help="one line of context (what Play said, in its words)")
    sts.add_argument("--location", default="", help="where Play found it (e.g. 'App icon (en-US)')")
    sts.add_argument("--decision", default="",
                     help="the judgement taken about it (kept across re-syncs): "
                          "e.g. 'do not resubmit the rejected build; ship the fixed one'")
    sts.add_argument("--json", action="store_true", help="print the recorded snapshot as JSON")
    sts.set_defaults(fn=cmd_store_status)
    prm = sub.add_parser("promote",
                         help="send a build that is already on an internal track to "
                              "production, on the owner's explicit word (sends for Play review)")
    prm.add_argument("project")
    prm.add_argument("--version", required=True,
                     help="the version name already live on the internal track (e.g. 1.0.12)")
    prm.add_argument("--notes-file", default=None,
                     help="release note to publish (default: the repo's whatsnew file)")
    prm.add_argument("--requested-by", required=True,
                     help="the owner's own words asking for this launch — recorded with the edit")
    prm.add_argument("--yes", action="store_true",
                     help="actually commit the production release (dry run without it)")
    prm.add_argument("--console", action="store_true",
                     help="record a promotion already sent from Play Console (the API "
                          "service account cannot write production); refuses unless the "
                          "production track reads back holding this build")
    prm.add_argument("--json", action="store_true", help="machine-readable result")
    prm.set_defaults(fn=cmd_promote)
    apm = sub.add_parser("autopromote",
                         help="provision an app to promote its newest release candidate to "
                              "production once CI has put it on internal (OWNER ONLY); "
                              "--run executes it now, and the nightly does too")
    apm.add_argument("project")
    apm.add_argument("--on", action="store_true",
                     help="arm the provision (requires --requested-by)")
    apm.add_argument("--off", action="store_true",
                     help="disarm it — promotion goes back to being manual")
    apm.add_argument("--requested-by", default="",
                     help="the owner's own words asking for this standing promotion — "
                          "stored with the flag and with every launch it causes")
    apm.add_argument("--note", default="", help="one line of context stored with the change")
    apm.add_argument("--run", action="store_true",
                     help="execute the provision now (what the nightly runs)")
    apm.add_argument("--version", default="",
                     help="with --run: name the version instead of taking the newest shipped one")
    apm.add_argument("--yes", action="store_true",
                     help="with --run: actually commit the production release (dry run without it)")
    apm.add_argument("--json", action="store_true", help="machine-readable result")
    apm.set_defaults(fn=cmd_autopromote)
    ads_p = sub.add_parser("ads",
                           help="paid acquisition: plan (docs/ads-plan.json) then create — "
                                "dry run unless --commit, PAUSED unless --enable")
    ads_p.add_argument("project")
    ads_p.add_argument("--seed", action="store_true",
                       help="write docs/ads-plan.json with the app's identity and blank judgements")
    ads_p.add_argument("--apply", metavar="FILE",
                       help="validate an authored plan and lock it into docs/ads-plan.json")
    ads_p.add_argument("--check", action="store_true",
                       help="validate the locked plan against Google's limits (no API call)")
    ads_p.add_argument("--create", action="store_true",
                       help="create the campaign from the plan (dry run unless --commit)")
    ads_p.add_argument("--sync", action="store_true",
                       help="apply the locked plan to the live campaign — budget, ad-group "
                            "bids, missing keywords, missing geo (dry run unless --commit)")
    ads_p.add_argument("--commit", action="store_true",
                       help="actually create it / apply the sync")
    ads_p.add_argument("--enable", action="store_true",
                       help="create it ENABLED (default: PAUSED, ready to start)")
    ads_p.add_argument("--status", action="store_true",
                       help="what the plan's campaign looks like live: status, budget, counts")
    ads_p.add_argument("--start", action="store_true",
                       help="enable the plan's existing campaign (spends its daily budget)")
    ads_p.add_argument("--pause", action="store_true",
                       help="pause the plan's existing campaign again")
    ads_p.add_argument("--images", action="store_true",
                       help="Gemini paints the ad pictures (no text in them), code crops each to "
                            "its exact ratio, refuses a cut-off or lettered one, writes "
                            "distribution/ads/preview.png (add --force to repaint)")
    ads_p.add_argument("--force", action="store_true", help="with --images: repaint even if cached")
    ads_p.add_argument("--push-images", action="store_true",
                       help="upload distribution/ads pictures to the live App ad "
                            "(dry run unless --commit; --replace swaps its current images)")
    ads_p.add_argument("--replace", action="store_true",
                       help="with --push-images: replace the ad's current images")
    ads_p.add_argument("--campaign", help="with --push-images: campaign name (default: the plan's)")
    ads_p.add_argument("--customer", help="with --push-images: 10-digit customer id (default: the plan's)")
    ads_p.set_defaults(fn=cmd_ads)
    cs = sub.add_parser("console", help="plan or drive Google Play Console setup")
    cs.add_argument("project")
    cs.add_argument("--script", action="store_true", help="output automated Playwright JS script")
    cs.set_defaults(fn=cmd_console)
    stp = sub.add_parser("stitch-prompt", help="compile specific, pre-locked, anti-generic screen prompt for Stitch MCP")
    stp.add_argument("project")
    stp.add_argument("--screen", default="main", help="screen name or target label (e.g. main, detail, settings)")
    stp.add_argument("--device", default="MOBILE", help="target device: MOBILE, DESKTOP, TABLET")
    stp.set_defaults(fn=cmd_stitch_prompt)
    sscr = sub.add_parser("stitch-screen", help="generate a new Stitch screen (when no existing screen covers the surface)")
    sscr.add_argument("project")
    sscr.add_argument("--screen", default="main", help="screen name or target label")
    sscr.add_argument("--device", default="MOBILE", help="target device: MOBILE, DESKTOP, TABLET")
    sscr.add_argument("--model", default="GEMINI_3_8_FLASH", help="model ID (default: GEMINI_3_8_FLASH)")
    sscr.add_argument("--generate", action="store_true", help="call Stitch MCP to generate screen and export into docs/stitch")
    sscr.add_argument("--force", action="store_true", help="generate even if an existing screen matches")
    sscr.add_argument("--spec", help="JSON spec for THIS surface ({title, context, zones[], ctas[], telemetry}) — "
                                    "the prompt compiler has always accepted one; without it the screen is described "
                                    "from the project's generic context and can drift to a neighbouring surface")
    sscr.add_argument("--worktree", help="optional worktree path to write docs/stitch into")
    sscr.set_defaults(fn=cmd_stitch_screen)
    stw = sub.add_parser("stitch-tweak", help="apply a surgical in-place tweak to an existing Stitch screen instead of a full redesign")
    stw.add_argument("project")
    stw.add_argument("--screen-id", help="Stitch screen id to edit")
    stw.add_argument("--screen", help="screen title/id substring to resolve from docs/stitch/manifest.json")
    stw.add_argument("--change", required=True, help="surgical tweak instruction (what to change; everything else is preserved)")
    stw.add_argument("--preserve", action="append", default=[], help="explicit control/section to preserve (repeatable)")
    stw.add_argument("--mode", choices=("auto", "edit", "refine"), default="auto",
                     help="auto (edit_screens then REFINE fallback), edit (edit_screens only), or refine (generate_variants REFINE)")
    stw.add_argument("--range", choices=("REFINE", "EXPLORE", "REIMAGINE"), default="REFINE",
                     help="creativeRange when --mode refine is used (default: REFINE)")
    stw.add_argument("--aspects", nargs="*", choices=("LAYOUT", "COLOR_SCHEME", "IMAGES", "TEXT_FONT", "TEXT_CONTENT"),
                     help="variant aspects to adjust when --mode refine is used")
    stw.add_argument("--variants", type=int, default=1, help="variant count 1-5 when --mode refine is used (default: 1)")
    stw.add_argument("--device", default="MOBILE", help="target device: MOBILE, DESKTOP, TABLET, AGNOSTIC")
    stw.add_argument("--model", default="GEMINI_3_8_FLASH", help="model ID (default: GEMINI_3_8_FLASH)")
    stw.add_argument("--fork", action="store_true",
                     help="legacy: keep the forked screen as the surface and retire the old id "
                          "(default is to adopt the result back onto the surface's own id)")
    stw.add_argument("--dry-run", action="store_true", help="print the compiled surgical tweak prompt without calling Stitch")
    stw.add_argument("--no-export", action="store_true", help="skip exporting updated screen to docs/stitch")
    stw.add_argument("--no-commit", action="store_true", help="skip auto-committing docs/stitch")
    stw.add_argument("--worktree", help="optional worktree path to write docs/stitch into")
    stw.set_defaults(fn=cmd_stitch_tweak)
    swr = sub.add_parser(
        "stitch-write",
        help="write a screen's own HTML (and optional PNG) back in place, then export the snapshot")
    swr.add_argument("project")
    swr.add_argument("--screen", required=True,
                     help="screen title/id to resolve from docs/stitch/manifest.json")
    swr.add_argument("--html", required=True,
                     help="file holding the screen's complete new HTML")
    swr.add_argument("--png", help="optional file holding the screen's new screenshot")
    swr.add_argument("--no-export", action="store_true",
                     help="update Stitch only; do not write docs/stitch")
    swr.add_argument("--no-commit", action="store_true", help="skip auto-committing docs/stitch")
    swr.add_argument("--worktree", help="optional worktree path to write docs/stitch into")
    swr.set_defaults(fn=cmd_stitch_write)
    scur = sub.add_parser("stitch-curate", help="inventory and curate Stitch canvas screens into canonical manifest vs stale candidate screens")
    scur.add_argument("project")
    scur.add_argument("--screens-json", help="path to raw Stitch list_screens JSON dump")
    scur.set_defaults(fn=cmd_stitch_curate)
    sad = sub.add_parser("stitch-adopt",
                         help="adopt a reviewed draft screen onto a surface's own Stitch id (no fork, nothing to retire)")
    sad.add_argument("project")
    sad.add_argument("--draft", required=True, help="draft screen id or title (the new design)")
    sad.add_argument("--onto", required=True, help="canonical surface id or title (the id that must survive)")
    sad.add_argument("--why", help="one line recorded in the manifest")
    sad.add_argument("--no-commit", action="store_true", help="do not auto-commit docs/stitch")
    sad.add_argument("--worktree", help="optional worktree path to write docs/stitch into")
    sad.set_defaults(fn=cmd_stitch_adopt)
    sre = sub.add_parser("stitch-retire",
                         help="record a dead Stitch screen: ledger row, no canonical row, no export")
    sre.add_argument("project")
    sre.add_argument("--screen", required=True, help="screen id, surface id or title to retire")
    sre.add_argument("--replaced-by", help="the canonical screen that took over (id or title)")
    sre.add_argument("--stitch-id", help="retire this exact Stitch id (for a broken ledger where the "
                                        "surface id and the dead id are the same string)")
    sre.add_argument("--why", help="one line recorded in RETIRED.md")
    sre.add_argument("--yes", action="store_true", help="actually write it (otherwise a dry run)")
    sre.add_argument("--no-commit", action="store_true", help="do not auto-commit docs/stitch")
    sre.add_argument("--worktree", help="optional worktree path to write docs/stitch into")
    sre.set_defaults(fn=cmd_stitch_retire)
    vd = sub.add_parser("validate-design", help="audit Stitch-generated or tweaked screens for drift, overstepping, and misses")
    vd.add_argument("project")
    vd.add_argument("--screen", default="main", help="screen id, title, or target label to audit")
    vd.add_argument("--file", help="path to generated screen HTML, DOM, or text file")
    vd.add_argument("--prompt-file", help="optional path to compiled Stitch prompt to verify CTAs/telemetry against")
    vd.add_argument("--baseline", help="optional baseline HTML path to audit tweak preservation against")
    vd.add_argument("--change", help="optional tweak request to audit preservation + realization against")
    vd.set_defaults(fn=cmd_validate_design)

    args = ap.parse_args()
    _refuse_retired(args)
    sys.exit(args.fn(args) or 0)


def _refuse_retired(args: argparse.Namespace) -> None:
    """A retired app (team/retire.py) is not worked on: every per-app command
    except the few that look at it or bring it back refuses here, in one place."""
    from team import retire
    name = getattr(args, "project", None)
    if not isinstance(name, str) or not name or \
            getattr(args.fn, "__name__", "") in retire.ALLOWED_WHEN_RETIRED:
        return
    try:
        project = resolve_project(name)
    except BaseException:
        return
    if retire.is_retired(project):
        raise SystemExit(f"{project.name}: {retire.line(project)}. Nothing runs on a "
                         f"retired app — `devteam unretire {project.name} "
                         "--requested-by \"<owner's words>\"` brings it back.")


def cmd_stitch_export(args: argparse.Namespace) -> int:
    """Export every Stitch screen (HTML + screenshot) into the project.

    There is no docs/design.md (owner directive 2026-11-09): the Stitch screen is
    the design spec, so it must exist in the repo where a worktree, a diff and a
    render comparison can all reach it.
    """
    project = resolve_project(args.project)
    profile = profile_of(project)
    pid = ((profile.get("design") or {}).get("stitch_project_id") or "").split("/")[-1]
    if not pid:
        raise SystemExit("no design.stitch_project_id in .pipeline/profile.json")
    from team import stitch_mcp
    from team import designer
    # WHICH TREE OWNS THE EXPORT. The design spec is committed project content, so
    # a run must be able to write it into its own worktree: exporting into the
    # checkout instead puts the artefact in a tree nobody commits from and leaves
    # main without a ledger (the defect that made the design agent BLOCKED). The
    # .pipeline mirror is skipped for a worktree by _write_stitch_manifest.
    wt = getattr(args, "worktree", None)
    root = Path(wt).resolve() if wt else project
    out = root / "docs" / "stitch"
    print(f"exporting Stitch project {pid} → {out}")
    prev = designer.ledger(project, root=root)
    retired = _retired_ids(prev)
    canon = prev.get("canonical_screens") or []
    live = {str(s.get("name") or "").split("/")[-1]: s for s in stitch_mcp.list_screens(pid)}
    if canon:
        # A project can hold screens its LISTING does not enumerate (they exist, but
        # no canvas instance names them — seen on 2026-11-12: list_screens answered
        # 5 while Setup and History still answered get_screen by id). Asking for
        # each recorded id directly is what keeps those surfaces in the spec: without
        # it the export called them "gone from Stitch" and quietly shipped a ledger
        # with no Setup or History design.
        missing = [e for e in canon
                   if str(e.get("stitch_id") or e.get("id")).split("/")[-1] not in live]
        resolved = 0
        for entry in missing:
            sid = str(entry.get("stitch_id") or entry.get("id")).split("/")[-1]
            try:
                screen = stitch_mcp.get_screen(pid, sid)
            except stitch_mcp.StitchError as exc:
                print(f"  ! surface {entry.get('id')} → {sid} did not answer: {exc}")
                continue
            if screen:
                live[sid] = screen
                resolved += 1
        if resolved:
            print(f"  ~ Stitch's listing omitted {len(missing)} recorded screen(s); "
                  f"resolved {resolved} by id from the ledger")
    refusal = designer.empty_export_refusal(prev, len(live))
    if refusal:
        print(refusal)
        return 1
    if canon:
        # REFRESH WHAT IS ALREADY THE SPEC. Exporting every live screen would
        # resurrect the forks this ledger just retired (BookSwap: 51 live screens
        # for 34 surfaces, and a plain re-export made all 51 canonical again).
        keep: list[dict] = []
        for entry in canon:
            sid = str(entry.get("stitch_id") or entry.get("id")).split("/")[-1]
            screen = live.get(sid)
            if not screen:
                print(f"  ! surface {entry.get('id')} → {sid} is gone from Stitch; row kept as-is")
                keep.append(entry)
                continue
            ex = stitch_mcp.export_one_screen(screen, out / "screens", log=print,
                                              logical_id=str(entry.get("id")))
            keep.append({**entry, **(ex or {})})
        known = {str(e.get("stitch_id") or e.get("id")) for e in canon}
        unsurfaced = [sid for sid in live if sid not in known and sid not in retired]
        if unsurfaced:
            print(f"  · {len(unsurfaced)} live screen(s) are neither canonical nor retired — "
                  "left OUT of the spec:")
            for sid in unsurfaced[:8]:
                print(f"    {sid}  {live[sid].get('title') or ''}")
            print("    adopt one onto a surface (`devteam stitch-adopt --draft <id> --onto <surface>`) "
                  "or record it dead (`devteam stitch-retire`)")
        manifest = {**prev, "project": project.name, "project_id": pid,
                    "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "canonical_screens": keep,
                    # The count is DERIVED, never carried over: a ledger that says
                    # "6 surfaces" over 4 rows is the same class of lie as a stale
                    # canonical row, and a reader trusts the number.
                    "screen_count": len(keep)}
    else:
        manifest = stitch_mcp.export_screens(pid, out / "screens", log=print)
        manifest["retired_screens"] = prev.get("retired_screens") or []
    _write_stitch_manifest(project, root, manifest)
    _render_retired_ledger(root, manifest)
    print(f"manifest: {out / 'manifest.json'} ({len(manifest['canonical_screens'])} surface(s))")
    if not args.no_commit:
        import subprocess as _sp
        # The commit lands in the tree that OWNS the export: a worktree run commits
        # on dt/<task-id> (release puts it on main); the checkout commits on main.
        _sp.run(["git", "add", "docs/stitch"], cwd=root)
        r = _sp.run(["git", "commit", "-m",
                     "design(stitch): export the screen set as the design spec",
                     "--", "docs/stitch"],
                    cwd=root, capture_output=True, text=True)
        if r.returncode == 0:
            print(f"committed in {root}: docs/stitch + manifest (push it before a release)")
        else:
            print("nothing to commit (or commit refused): " + (r.stderr or "").strip()[:160])
    return 0


if __name__ == "__main__":
    main()
