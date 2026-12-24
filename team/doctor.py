"""Doctor: validates each agent's setup requirements against the PROJECT'S
OWN declared connections (profile) + machine environment. Team code never
knows where credentials live — profiles do; doctor only checks them.

Per agent: READY | BLOCKED(reason) | NOT-CONFIGURED(agent optional for this
project). BLOCKED reasons are phrased as one precise ask for the owner.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .core import (
    PROJECTS_BASES, ROLE_ENV, TEAM_ROOT, agent_argv, now_iso, profile_of,
    resolve_model, role_env, run, runtimes, save_state, state_of,
)


def _has(p: str | Path) -> bool:
    return bool(p) and Path(str(p)).expanduser().exists()


def _model_fix(role: str, cfg: dict) -> str:
    """The right fix when a role's model check fails.

    A role model is usually a TOKEN ('llm' | 'thinker') that resolves from an
    environment variable (~/agentconfig/agentconfig.env). When the token is set
    but its env var is unset, advising "set roles.<role>.model in runtimes.json"
    sends the owner to edit the one file that is already correct — and the
    failure then reads as if the model being CONFIGURED were the problem. Name
    the real cause instead."""
    token = (cfg or {}).get("model", "") or ""
    env = ROLE_ENV.get(token)
    if env and not role_env(env):
        return (f"the '{role}' model is the token '{token}', which resolves from "
                f"${env} — that variable is not in this process's environment: "
                f"run `llmctl publish` to push the session, or export "
                f"{env}=<provider>/<model>. If it was switched recently this "
                f"process predates the change — restart it.")
    if not token:
        return f"set roles.{role}.model in runtimes.json"
    return (f"model token '{token}' does not resolve — check that ${env or 'the env'} "
            f"is exported") if env else f"set roles.{role}.model in runtimes.json"


def agent_requirements(profile: dict, project: Path) -> dict[str, list[tuple[str, bool, str]]]:
    conns = profile.get("connections", {})
    rt = runtimes()["roles"]

    ga4 = conns.get("ga4")
    ga4_checks: list[tuple[str, bool, str]] = []
    if ga4:
        from . import ga4 as ga4_mod
        prop = str(ga4.get("property") or "")
        key = ga4_mod.key_path(ga4.get("key_file"))
        ga4_checks.append(("connections.ga4.property declared", bool(prop),
                           "add the GA4 property id"))
        if key:
            ga4_checks.append((f"GA4 reader key readable ({key.name})", True, ""))
        # A declaration is READY only if the property can actually be read: the
        # old check proved "gcloud can mint a token", which stayed green while
        # every report returned 403 (or while the login Google now blocks was the
        # only advice). A real runReport is the only honest gate.
        probe = ga4_mod.probe(project, ga4)
        ga4_checks.append((f"GA4 property {prop or '?'} answers a report with the "
                           f"declared credential", bool(probe.get("ok")),
                           ga4_mod.fix_for(project.name, ga4, probe)))
        ga4_checks.append(("gcloud CLI available", bool(shutil.which("gcloud")),
                           "install the gcloud SDK (the GA4 collector mints service-account tokens through it)"))

        # Code-level tracking: verify the app actually calls analytics,
        # not just bundling the SDK in Gradle while remaining dark (2026-11-18).
        # SUPERSEDED 2026-11-22: "a source file contains logEvent" was satisfied
        # by a single no-op call, so every app passed while the planner read
        # installs instead of the product (one app: 715 first opens and a single
        # completed job; another: a paywall and no purchase event).
        # The contract in team/analytics.py checks a DECLARATION against the
        # delivered tree and the property's own event table.
        try:
            from . import analytics as analytics_mod
            events = None
            if probe.get("ok"):
                events, _why = analytics_mod.live_events(project, profile)
            res = analytics_mod.audit(project, profile, events=events, live=False)
            ga4_checks += analytics_mod.doctor_checks(res)
        except Exception as e:  # a broken audit must be visible, never fatal
            ga4_checks.append((f"analytics contract readable: {e}", False,
                               "fix team/analytics.py — the audit crashed"))

    # Play Console connections (vitals + reviews): declared per project, and the
    # COLLECTOR is what silences the upgrade ask — so verify the key file and the
    # package id here, not just that the block exists (lesson 2026-10-22).
    play_checks: list[tuple[str, bool, str]] = []
    for key, label in (("play_vitals", "Play vitals"), ("play_reviews", "store reviews")):
        conf = conns.get(key)
        if not conf:
            continue
        play_checks += [
            (f"{label}: connections.{key}.key_file exists", _has(conf.get("key_file", "")),
             f"place the Play service-account JSON at connections.{key}.key_file"),
            (f"{label}: connections.{key}.package declared", bool(conf.get("package")),
             f"add the Play package id to connections.{key}.package"),
        ]
    if play_checks and not any(n == "gcloud CLI available" for n, _, _ in ga4_checks):
        play_checks.append(("gcloud CLI available", bool(shutil.which("gcloud")),
                            "install the gcloud SDK (both Play collectors mint tokens through it)"))

    dev = rt.get("developer", {})
    dev_argv = agent_argv(dev, "x") or []
    dev_bin = dev_argv[0] if dev_argv else ""
    from .verify import JAVA_HOME as _VERIFIED_JAVA_HOME, _java_major
    java_ok = _has(profile.get("java_home")) or (
        _has(_VERIFIED_JAVA_HOME) and 17 <= _java_major(_VERIFIED_JAVA_HOME) <= 23
    )
    dev_checks = [
        ("developer model configured", bool(resolve_model(dev)),
         _model_fix("developer", dev)),
        (f"headless agent command available ({dev_bin})" if dev_bin
         else "headless agent command not set — native subagents are the primary path",
         bool(shutil.which(dev_bin)) if dev_bin else True,
         f"install '{dev_bin}' on PATH, or drop the command and use native subagents"),
        ("java_home exists", java_ok, "set profile.java_home"),
    ]

    ship_checks = [
        ("gh authenticated", run(["gh", "auth", "status"], None, timeout=60).returncode == 0,
         "run: gh auth login"),
        ("origin reachable",
         run(["git", "-C", str(project), "ls-remote", "--heads", "origin"],
             project, timeout=60).returncode == 0,
         "check git remote / network"),
    ]

    syn = rt.get("product_synthesis", {})
    synthesis_checks = [
        ("product_synthesis model configured", bool(resolve_model(syn)),
         _model_fix("product_synthesis", syn)),
    ]

    from . import scheduler
    is_manual = profile.get("schedule") == "manual"
    sched_installed = scheduler.is_project_scheduled(project.name)
    sched_loaded = scheduler.is_project_loaded(project.name) if sched_installed else False
    if is_manual:
        sched_checks = [("nightly schedule: explicit manual mode declared", True, "")]
    else:
        sched_checks = [
            ("nightly schedule registered in launchd", sched_installed,
             f"run `devteam setup --project {project.name} --schedule auto` (or declare 'schedule': 'manual' in .pipeline/profile.json)"),
            ("nightly launchd job loaded and active", sched_loaded,
             f"launchd job for {project.name} is not loaded. Run: `devteam setup --project {project.name} --schedule auto`"),
        ]
        # Every app must hold RUNS_PER_DAY slots inside the owner's 02:00–11:00
        # window. Machine-wide spacing matters more now: the run lock skips an
        # overlapping app rather than deferring it, and with a single daily run
        # a skip costs the app its whole day (owner directive 2026-11-15).
        job = next((j for j in scheduler.list_installed_jobs()
                    if j["label"] == scheduler.project_label(project.name)
                    or j["project"] == project.name), None)
        slots = job["slots"] if job else []
        expected = f"{scheduler.RUNS_PER_DAY} run(s)/day ({scheduler.WINDOW_START_HOUR:02d}:00–{scheduler.WINDOW_END_HOUR:02d}:00)"
        ok = (len(slots) == scheduler.RUNS_PER_DAY
              and all(scheduler.in_window(h, m) for h, m in slots))
        detail = (", ".join(f"{h:02d}:{m:02d}" for h, m in slots) if slots
                  else "no slots registered")
        if job:
            g_ok, g_why = scheduler.gap_check(project.name)
            sched_checks.append((f"runs keep their cycle ({g_why})", g_ok,
                                 "a run day was missed twice or ran off its day — "
                                 "`devteam schedules` shows the map; "
                                 "`devteam schedules --rebalance` re-deals the days"))
        sched_checks.append((
            f"nightly runs {expected}", ok,
            "" if ok else
            (f"re-register: `devteam setup --project {project.name} --schedule auto` "
             f"(or `devteam schedules --rebalance`); found {detail}")))

    store_readiness_checks = [
        ("manifest detectable", bool(list(project.glob("**/AndroidManifest.xml"))),
         "ensure project contains AndroidManifest.xml"),
        ("gradle configuration detectable", bool(list(project.glob("*build.gradle*")) or list(project.glob("*/*build.gradle*"))),
         "ensure build.gradle or build.gradle.kts exists"),
    ]

    from . import competition, tavily
    has_recon = bool(competition.resolve_recon_bin()) or tavily.is_available()
    comp_checks = [
        ("competitor recon engine available (recon / tavily)", has_recon,
         "install recon-agent at ~/recon-agent or set TAVILY_API_KEY in environment"),
    ]

    return {
        "orchestrator": dev_checks + synthesis_checks + sched_checks,
        "developer": dev_checks,
        "research-agent": ga4_checks + play_checks + synthesis_checks + comp_checks,
        "release-agent": ship_checks + synthesis_checks,
        "alarm-agent": ship_checks[:1],
        "store-readiness-agent": store_readiness_checks,
        # Owner rule 2026-12-08: parity apps plan against the market
        "strategy": _strategy_checks(project),
    }


def _strategy_checks(project: Path) -> list[tuple[str, bool, str]]:
    try:
        from . import strategy
        return strategy.doctor_checks(project)
    except Exception as e:  # a broken check reports, never crashes doctor
        return [("strategy readable", False, str(e))]


def _pipeline_json_check(project: Path) -> list[tuple[str, bool, str]]:
    """Every `.pipeline/*.json` is load-bearing (profile, state, tasks) and a
    malformed one silently breaks doctor/pick/verify — so parse them FIRST and
    report the exact file, instead of dying with a JSON traceback three frames
    deeper (lesson 2026-10-16 #46)."""
    checks: list[tuple[str, bool, str]] = []
    for p in sorted((project / ".pipeline").glob("*.json")):
        ok = True
        try:
            json.loads(p.read_text())
        except Exception:
            ok = False
        checks.append((f"{p.name} parses as JSON", ok,
                       f"repair malformed JSON in {p.name}"))
    return checks


# Words that are ordinary product/Android vocabulary. They cannot identify a project on
# their own ('a launcher-style rival' is generic prose), so they are not searched as
# tokens — the project's DISTINCTIVE words are, and the full name always matches.
GENERIC_TOKENS = {
    "launcher", "player", "coach", "tracker", "notes", "tasks", "list", "pdf", "kit",
    "app", "apps", "android", "studio", "focus", "pause", "calm", "daily", "habit",
    "routine", "budget", "wallet", "news", "music", "photos", "maps", "social", "video",
    "score", "court", "board", "media", "clean", "split", "merge", "convert", "share",
    "image", "images", "document", "documents", "file", "files", "text", "notes",
    "field", "cert", "certificate", "audit", "trade", "check", "inspection",
    "book", "books", "swap", "read", "reader",
}


def _name_tokens(name: str) -> set[str]:
    """The distinctive words of a project name, e.g. 'X Y Launcher' -> {'x','y'}."""
    words = re.findall(r"[A-Z]?[a-z]{2,}|[A-Z]{2,}(?![a-z])", name or "")
    return {w.lower() for w in words if len(w) >= 4}


def _distinctive_tokens(names: set[str]) -> set[str]:
    toks: set[str] = set()
    for n in names:
        toks |= _name_tokens(n)
    return toks - GENERIC_TOKENS


def _find_name_hits(text: str, names: set[str]) -> list[str]:
    """Project references present in `text` — full names AND distinctive name words.

    Matching only the full name let a project-keyed branch through untouched: code read
    a branch tested one lowercase word of the project's name while the registered name
    was the full CamelCase form, so a 300-line project-specific screenshot template sat
    inside the team's generic generator and every gate stayed green (2026-10-30). A
    distinctive word of the name identifies the project just as well as the full name,
    in any casing.
    """
    low = text.lower()
    hits = {n for n in names if n and n.lower() in low}
    for tok in _distinctive_tokens(names):
        if re.search(rf"\b{re.escape(tok)}\b", low):
            hits.add(tok)
    return sorted(hits)


def _registered_project_names() -> set[str]:
    """Every project this machine knows about — read from the projects' own
    profiles, never hard-coded (the team is project-independent)."""
    names: set[str] = set()
    for base in PROJECTS_BASES:
        try:
            children = base.iterdir()
        except Exception:
            continue
        for d in children:
            prof = d / ".pipeline" / "profile.json"
            if not prof.exists():
                continue
            try:
                n = json.loads(prof.read_text()).get("name")
            except Exception:
                n = None
            if n:
                names.add(str(n))
    return names


def _team_generic_check() -> list[tuple[str, bool, str]]:
    """INVARIANT: dev-team code/skills carry ZERO project references — a project's
    quirks live in that project's `.pipeline/profile.json`, never in team code.
    Greps the team's own code/skills for every registered project's name, with no
    exemption: there is no log file a project may be named in either."""
    names = _registered_project_names()
    if not names:
        return []
    files = [TEAM_ROOT / "cli.py", TEAM_ROOT / "README.md"]
    for pat in ("team/**/*.py", "prompts/**/*.md", "scripts/**/*.sh",
                "config/**/*.json", "skills/**/*.md"):
        files += [p for p in TEAM_ROOT.glob(pat)
                  if "__pycache__" not in p.parts]
    hits: list[str] = []
    for p in sorted(set(files)):
        try:
            found = _find_name_hits(p.read_text(errors="ignore"), names)
        except Exception:
            continue
        if found:
            hits.append(f"{p.relative_to(TEAM_ROOT)}: {', '.join(found)}")
    return [("team code/skills contain no project references", not hits,
             "move project-specific facts into that project's .pipeline/profile.json "
             "(never into team code). Offenders: " + "; ".join(hits))]


# The day the merge rule was recorded. A branch older than this may be superseded,
# so it is the owner's to triage and no unattended run merges it by itself.
_MERGE_RULE_SINCE = "2026-12-10"


def _unmerged_team_work(root: Path = TEAM_ROOT) -> list[tuple[str, str]]:
    """Team fixes that exist but are not live: commits on a branch (local or at
    origin) whose patch is not in origin/main. A rebased or cherry-picked copy
    already on main does not count. Reads local refs only, never the network."""
    import subprocess

    def lines(*args: str) -> list[str]:
        r = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                           text=True, timeout=60)
        return r.stdout.split("\n") if r.returncode == 0 else []

    refs = lines("for-each-ref", "--no-merged=origin/main", "--format=%(refname:short)",
                 "refs/heads", "refs/remotes/origin")
    found: dict[str, tuple[int, str]] = {}
    for ref in filter(None, refs):
        n = sum(1 for c in lines("cherry", "origin/main", ref) if c.startswith("+"))
        if n:
            name = ref.removeprefix("origin/")
            day = "".join(lines("log", "-1", "--format=%cs", ref))
            found[name] = max((n, day), found.get(name, (0, "")))
    return [(day, f"{name} ({n} commit(s), {day})")
            for name, (n, day) in sorted(found.items())]


def run_doctor(project: Path, log) -> dict:
    # Load-bearing JSON first: never let a hand-edited profile/state blow up as
    # an opaque traceback. Report it as a first-class BLOCKED requirement.
    json_checks = _pipeline_json_check(project)
    bad_json = [(r, fix) for r, ok, fix in json_checks if not ok]
    for r, fix in bad_json:
        log(f"doctor pipeline-files: BLOCKED — {r} ({fix})")

    try:
        profile = profile_of(project)
    except Exception as e:  # profile itself unreadable → say so precisely
        log(f"doctor: FATAL — cannot load profile.json: {e}")
        blocked = ([{"requirement": r, "fix": fix} for r, fix in bad_json]
                   or [{"requirement": "profile.json loads", "fix": str(e)}])
        return {"pipeline-files": {"status": "blocked", "blocked": blocked,
                                   "checks_passed": 0}}
    reqs = agent_requirements(profile, project)
    report: dict[str, dict] = {}
    for agent, checks in reqs.items():
        if not checks:
            report[agent] = {"status": "not-configured", "blocked": [], "checks_passed": 0}
            log(f"doctor {agent}: not-configured (optional for this project)")
            continue
        missing = [(r, fix) for r, ok, fix in checks if not ok]
        report[agent] = {
            "status": "ready" if not missing else "blocked",
            "blocked": [{"requirement": r, "fix": fix} for r, fix in missing],
            "checks_passed": len(checks) - len(missing),
        }
        log(f"doctor {agent}: {report[agent]['status']}"
            + (" — " + "; ".join(r for r, _ in missing) if missing else ""))

    report["pipeline-files"] = {
        "status": "ready" if not bad_json else "blocked",
        "blocked": [{"requirement": r, "fix": fix} for r, fix in bad_json],
        "checks_passed": len(json_checks) - len(bad_json),
    }

    # Team-genericness invariant: dev-team code must never name a project.
    generic_checks = _team_generic_check()
    for r, ok, fix in generic_checks:
        if not ok:
            log(f"doctor team-generic: BLOCKED — {r} ({fix})")
    if generic_checks:
        report["team-generic"] = {
            "status": "ready" if all(ok for _, ok, _ in generic_checks) else "blocked",
            "blocked": [{"requirement": r, "fix": fix}
                        for r, ok, fix in generic_checks if not ok],
            "checks_passed": sum(1 for _, ok, _ in generic_checks if ok),
        }

    # A team fix left on a branch is not live: every other run keeps hitting the
    # bug (owner, 2026-12-10: "any fix that is done should get merged").
    try:
        unmerged = _unmerged_team_work()
        fresh = [b for day, b in unmerged if day >= _MERGE_RULE_SINCE]
        older = [b for day, b in unmerged if day < _MERGE_RULE_SINCE]
        fix = "merge into the team's main and push: git merge <branch>; git push origin main"
        report["team-merged"] = {
            "status": "ready" if not unmerged else "warn",
            # Never in "blocked": those become the APP's owner asks and mail.
            "blocked": [], "unmerged": fresh,
            "checks_passed": 0 if fresh else 1,
        }
        if fresh:
            log(f"doctor team-merged: WARN — {len(fresh)} finished team fix(es) not on "
                f"main. DO IT (agent · shell): {fix}")
            for b in fresh:
                log(f"doctor team-merged:   · {b}")
        else:
            log("doctor team-merged: ready — no team fix left behind since "
                + _MERGE_RULE_SINCE)
        if older:
            log(f"doctor team-merged: backlog — {len(older)} branch(es) older than the "
                "rule; the owner triages them, a run does not merge them")
    except Exception as e:  # never hide the report behind a git hiccup
        log(f"doctor team-merged: could not check ({e})")

    # The TOOLBOX is the agent's one-pass inventory of every verb (2026-11-09).
    # A command that exists in cli.py but not in the inventory is invisible work
    # — the same failure `capabilities.py` exists to stop — so code compares both
    # directions and BLOCKS instead of trusting whoever added the parser.
    try:
        from . import toolbox as toolbox_mod
        problems = toolbox_mod.drift() + toolbox_mod.page_drift()
        checks = [("every cli.py verb has a toolbox row (and every docs page a "
                   "pointer; no dead link)" if not problems
                   else "the toolbox has drifted: " + "; ".join(problems[:3]),
                   not problems,
                   "describe the verb / page in team/toolbox.py, or delete the row")]
        bad = [(r, fix) for r, ok, fix in checks if not ok]
        report["toolbox"] = {
            "status": "ready" if not bad else "blocked",
            "blocked": [{"requirement": r, "fix": fix} for r, fix in bad],
            "checks_passed": len(checks) - len(bad),
        }
        for r, fix in bad:
            log(f"doctor toolbox: BLOCKED — {r} ({fix})")
        if not bad:
            log(f"doctor toolbox: ready ({len(toolbox_mod.INVENTORY)} verbs, "
                "the inventory matches the parser)")
    except Exception as e:  # an inventory check must never hide the report
        report["toolbox"] = {"status": "blocked",
                             "blocked": [{"requirement": "toolbox loads", "fix": str(e)}],
                             "checks_passed": 0}
        log(f"doctor toolbox: BLOCKED — {e}")

    # The design MCP is a REMOTE server loaded once per catalog rebuild. When it
    # blips, the host silently serves a tool set with no stitch.* and the run
    # reads as "Stitch is broken" (seen 2026-11-10). Probe it here so a dead MCP
    # is reported rather than discovered halfway through a design task.
    try:
        from . import designer as designer_mod, stitch_mcp
        n = stitch_mcp.ping()
        mismatch = designer_mod.manifest_project_mismatch(project)
        design_cfg = profile_of(project).get("design") or {}
        pid = str(design_cfg.get("stitch_project_id") or "").strip()
        has_ui = bool(profile_of(project).get("targets"))
        manifest_exists = (project / "docs" / "stitch" / "manifest.json").is_file()
        if mismatch:
            report["design"] = {
                "status": "blocked",
                "tools": n,
                "blocked": [{"requirement": "Stitch manifest matches profile stitch_project_id",
                             "fix": mismatch}],
                "fix": mismatch,
            }
            log(f"doctor design: BLOCKED — {mismatch}")
        elif has_ui and not pid:
            # The UI design gate refuses a screen the project cannot point at a
            # Stitch design. An MCP that answers while no project is registered
            # used to read as "ready" (2026-11-12: a UI task reached its design
            # step and found the project existed but had never been declared or
            # exported), so say what is missing BEFORE the run reaches the gate.
            fix = ("declare profile.design.stitch_project_id (find the live project "
                   "with the Stitch MCP list_projects tool) and run "
                   f"`devteam stitch-export {project.name}` — the design gate refuses "
                   "a UI diff with no exported screen")
            report["design"] = {
                "status": "blocked",
                "tools": n,
                "blocked": [{"requirement": "a Stitch project registered for a UI app",
                             "fix": fix}],
                "fix": fix,
            }
            log(f"doctor design: BLOCKED — no design.stitch_project_id on a project "
                f"with UI targets; the design gate will refuse UI work")
        elif pid and not manifest_exists:
            fix = (f"run `devteam stitch-export {project.name}` — the design gate needs "
                   "docs/stitch/manifest.json + screens/<id>/ exported before UI code")
            report["design"] = {
                "status": "blocked",
                "tools": n,
                "blocked": [{"requirement": "the Stitch screens exported as the design spec",
                             "fix": fix}],
                "fix": fix,
            }
            log(f"doctor design: BLOCKED — stitch_project_id is set but "
                "docs/stitch/manifest.json is missing")
        else:
            report["design"] = {"status": "ready", "tools": n}
            log(f"doctor design: ready (Stitch MCP answers, {n} tools)")
    except Exception as e:  # noqa: BLE001 - a probe must never hide the report
        fix_msg = ("check network / the MCP url + key; "
                   "scripted design work can also use team.stitch_mcp directly")
        report["design"] = {
            "status": "blocked",
            "blocked": [{"requirement": "Stitch MCP reachable", "fix": fix_msg}],
            "fix": fix_msg,
            "error": str(e)[:160],
        }
        log(f"doctor design: BLOCKED — Stitch MCP did not answer ({str(e)[:120]}); "
            "the host's tool catalog will be missing stitch.* this turn — use "
            "`python3 -c \"from team import stitch_mcp; stitch_mcp.ping()\"` to check")

    # The project's CI is GENERATED from the team template (AGENTS.md #4). A copy
    # that disagrees with its generator is a workflow nobody reviewed, and the next
    # `ci --write` silently rewrites it — so the drift is invisible without this.
    try:
        from . import ci as ci_mod
        from .core import read_delivery_file
        # THE DELIVERY REF, NOT THE CHECKOUT. CI runs the workflow that is on
        # `origin/main`; the working tree drifts behind it by design (68 commits
        # once produced a confident wrong answer), and gating on a stale copy
        # reports drift that no commit can fix.
        delivered = read_delivery_file(project, ci_mod.WORKFLOW_REL)
        template_problems = ci_mod.self_check()
        template_ok = not template_problems
        if delivered is None:
            same = False
            checks = [("the canonical workflow exists", False,
                       f"run: devteam ci {project.name} --write")]
        else:
            same = delivered == ci_mod.render(project)
            checks = [("the workflow matches the team template" if same else
                       "the workflow has DRIFTED from the team template", same,
                       f"run: devteam ci {project.name} --write (the project copy is generated, "
                       f"never hand-edited)")]
        # The generated copy can only be as good as its generator: a template that
        # computes the version with shell arithmetic (or names a placeholder nobody
        # fills) is a TEAM bug that every project would inherit. Reported once, here,
        # instead of as N mysterious project drifts.
        checks.insert(0, ("the CI template is internally sound" if template_ok
                          else "the CI template is internally sound: " + "; ".join(template_problems),
                          template_ok, "fix team/templates/ci-release.yml (see ci.self_check())"))
        bad = [(r, fix) for r, ok, fix in checks if not ok]
        report["ci"] = {
            "status": "ready" if not bad else "blocked",
            "blocked": [{"requirement": r, "fix": fix} for r, fix in bad],
            "checks_passed": len(checks) - len(bad),
        }
        for r, fix in bad:
            log(f"doctor ci: BLOCKED — {r} ({fix})")
        if not bad:
            log("doctor ci: ready (workflow is the rendered template)")
    except SystemExit as exc:  # profile cannot render CI at all
        report["ci"] = {"status": "blocked", "blocked": [{"requirement": "ci renders", "fix": str(exc)}],
                        "checks_passed": 0}
        log(f"doctor ci: BLOCKED — {exc}")

    # The plan's SHAPE is code-evaluated, not prose: vision → goals → milestones.
    # A flat tree means a FEATURE stands where a GOAL should (bedtime grayscale,
    # notification shielding) and no goal number can gate the next one. The fix
    # is one deterministic command, so this blocks rather than warns.
    try:
        from . import goals as goals_mod
        gaps = goals_mod.tree_gaps(profile)
        why = (gaps[0] + (f" (and {len(gaps) - 1} more)" if len(gaps) > 1 else "")
               ) if gaps else ""
        checks = [("the plan has a middle tier (vision → goals → milestones)"
                   if not gaps else "the plan has no middle tier: " + why,
                   not gaps,
                   f"run: devteam adapt {project.name}   (re-shapes the tree "
                   f"deterministically; it never invents the vision)")]
        bad = [(r, fix) for r, ok, fix in checks if not ok]
        report["goals"] = {
            "status": "ready" if not bad else "blocked",
            "blocked": [{"requirement": r, "fix": fix} for r, fix in bad],
            "checks_passed": len(checks) - len(bad),
        }
        for r, fix in bad:
            log(f"doctor goals: BLOCKED — {r} ({fix})")
        if not bad:
            log("doctor goals: ready (vision → goals → milestones)")
    except Exception as e:  # a check must never hide the report
        log(f"doctor goals: could not check ({e})")

    # Release signing keystore: check that an off-repo backup exists in Google Drive or local vault
    try:
        from . import keystore_backup
        has_backup, detail = keystore_backup.verify_backup(project)
        if has_backup:
            log("doctor signing-keystore: ready (off-repo backup verified)")
        else:
            log(f"doctor signing-keystore: WARN — {detail} (run: python3 cli.py keystore-backup {project.name})")
    except Exception as e:
        log(f"doctor signing-keystore: WARN — verification error: {e}")

    # Nothing may exist only on this disk (AGENTS.md). `status` reports the same
    # set: it is the detection half of the rule — the writer commits or parks
    # its own work, the team never commits the owner's WIP for them.
    try:
        from .core import checkout_dirty
        dirty = checkout_dirty(project)
        if dirty:
            shown = ", ".join(dirty[:6]) + (" …" if len(dirty) > 6 else "")
            log(f"doctor uncommitted: WARN — {len(dirty)} file(s) in the checkout "
                f"exist only on this disk: {shown}")
            # A WARN, not a block: the checkout is the owner's, and their WIP is
            # theirs to commit. What the pipeline must never do is ADD to it.
            report["uncommitted"] = {
                "status": "warn",
                "blocked": [],
                "checks_passed": 0,
                "note": ("commit it (or park it on a dt/* branch) — a change that "
                         "exists only here is lost with this machine/session"),
            }
    except Exception as e:  # a check must never hide the report
        log(f"doctor uncommitted: could not check ({e})")

    # An owner ask a machine can do is not an ask — it is work the pipeline owes.
    # Deterministic rule table (team/asks.py): the same text on the same machine
    # always yields the same verdict, and the evidence names the binary/config that
    # decided tool availability. WARN, never block: resolving it may need the
    # owner's 2FA tap, but the ask must never be relayed to them as a chore.
    try:
        from . import asks as asks_mod
        rows = asks_mod.review_project(project)
        agentish = [r for r in rows if r["verdict"] in ("agent", "mixed")]
        if agentish:
            log(f"doctor asks: WARN — {asks_mod.summary_line(rows)}")
            for r in agentish[:5]:
                log(f"  · {r['title'][:72]} → {r['tool']}"
                    f" ({'available' if r['available'] else 'tool not started'})")
            report["asks"] = {"status": "warn", "blocked": [], "checks_passed": 0,
                              "note": asks_mod.summary_line(rows)}
        elif rows:
            log(f"doctor asks: ready — {asks_mod.summary_line(rows)}")
            report["asks"] = {"status": "ready", "blocked": [], "checks_passed": 1}
    except Exception as e:  # a review must never hide the report
        log(f"doctor asks: could not review ({e})")

    # A decision handed back to the owner is only useful if it can REACH them.
    # WARN, never block: an unset address does not break the product, but the next
    # nightly that refuses on a product question must not disappear into a log.
    # (owner ask 2026-11-22: "I might lose the fact that you need my input")
    try:
        from . import mail as mail_mod
        st = mail_mod.status()
        waiting = [r for r in mail_mod.inbox(project)["items"] if not r["sent_at"]]
        if st["configured"]:
            note = (f"{len(waiting)} waiting to be delivered" if waiting
                    else "every open decision has been delivered")
            via = "Gmail API" if st.get("transport") == "gmail-api" else st.get("host", "")
            log(f"doctor mail: ready — escalations go to {st['to_masked']} "
                f"via {via} ({note})")
            report["mail"] = {"status": "ready", "blocked": [], "checks_passed": 1,
                              "note": note}
        else:
            note = f"{st['why']}" + (f" · {len(waiting)} waiting" if waiting else "")
            fix = ("`devteam mail connect`" if st.get("transport") == "gmail-api"
                   else "`devteam mail set --to you@example.com`")
            log(f"doctor mail: WARN — {note} — set the channel with {fix}")
            report["mail"] = {"status": "warn", "blocked": [], "checks_passed": 0,
                              "note": note}
    except Exception as e:  # the owner channel must never hide the report
        log(f"doctor mail: could not check ({e})")

    # Capability parity: a feature the team ships but this project cannot use is
    # invisible without this. The polish audit landed as a command, `adapt` could
    # not see it (its test is data shape, and this added no key), and this check is
    # the one that would have named it. WARN, never block: the project still
    # ships, it just cannot tell polished work from new surface area.
    try:
        from . import capabilities as cap_mod
        rows = cap_mod.review(project, profile, state_of(project))
        cap_bad = [r for r in rows if r["status"] not in ("ok", "n/a")]
        for r in cap_bad:
            log(f"doctor capabilities: WARN — {r['id']}: {r['detail']} "
                f"({cap_mod.summary_line(rows)})")
        if cap_bad:
            report["capabilities"] = {
                "status": "warn", "blocked": [],
                "checks_passed": len(rows) - len(cap_bad),
                "note": cap_mod.summary_line(rows) + " — `devteam capabilities "
                        f"{project.name}` explains each one",
            }
        else:
            report["capabilities"] = {"status": "ready", "blocked": [],
                                      "checks_passed": len(rows)}
            log(f"doctor capabilities: ready — {cap_mod.summary_line(rows)}")
    except Exception as e:  # a check must never hide the report
        log(f"doctor capabilities: could not check ({e})")

    # TESTS ARE RETIRED (owner policy 2026-11-10: unit first, then UI tests too).
    # There is no test posture and no coverage floor to report — the release gate
    # is the ux-flow audit above, and code is gated by compile. Kept as one line so
    # a reader of the doctor report is not left wondering where the numbers went.
    report["tests"] = {"status": "ready", "blocked": [], "checks_passed": 1,
                       "note": "tests are retired — compile + the ux-flow audit are the gates"}

    # DEVICE WALKS (owner rule 2026-11-20, narrowed 2026-11-21): the release gate
    # needs the change you made walked on an emulator — not every declared journey
    # re-walked on every build. doctor still names a journey whose last walk did
    # not reach its goal, because that is evidence about the app, but it is a WARN
    # and nothing here gates; a walk stopped on something only a human can clear is
    # named as the owner's in one line.
    try:
        from . import ux_flow
        rows = ux_flow.declared(project)
        if rows:
            problems = ux_flow.audit_problems(project)
            if problems:
                log(f"doctor ux-flow: WARN — {len(problems)}/{len(rows)} declared "
                    f"journey(s) do not pass the release audit: "
                    + "; ".join(f"{p['id']} ({p['why']})" for p in problems[:3]))
                report["ux-flow"] = {
                    "status": "warn", "blocked": [],
                    "checks_passed": len(rows) - len(problems),
                    "note": ("a journey's last walk did not reach its goal — walk it "
                             f"with `devteam ux-flow {project.name}` and fix what "
                             "stopped it; the release gate needs the change you made "
                             "walked, not every journey re-walked every build"),
                }
            else:
                report["ux-flow"] = {"status": "ready", "blocked": [],
                                     "checks_passed": len(rows)}
                log(f"doctor ux-flow: ready — {len(rows)} declared journey(s) reached "
                    f"their goal on the last walk")
            blocked = ux_flow.active_block(project)
            if blocked:
                log(f"doctor ux-flow: NEEDS YOU — {blocked['flow']} is blocked, not "
                    f"failing. {blocked['ask']}")
    except Exception as e:  # a check must never hide the report
        log(f"doctor ux-flow: could not check ({e})")

    # TESTER CHANNEL — the QA job inside the release workflow.
    #
    # The same run that ships the AAB to Play also ships a DEBUG apk to Firebase
    # App Distribution, but only when the profile declares `ci.firebase` (that
    # fact decides whether the job is rendered at all). A project without one
    # builds the apk as a workflow artifact and notifies nobody. WARN, never
    # block: Play delivery is unaffected, and a project may legitimately have no
    # testers.
    try:
        from .ci import firebase_config
        fb = firebase_config(profile)
        if fb:
            report["tester-channel"] = {"status": "ready", "blocked": [],
                                        "checks_passed": 1,
                                        "note": f"app {fb['app_id']} groups {fb['groups'] or '—'}"}
            log(f"doctor tester-channel: ready — the release run ships the debug apk "
                f"to Firebase app {fb['app_id']} groups {fb['groups'] or '—'}")
        else:
            report["tester-channel"] = {
                "status": "warn", "blocked": [], "checks_passed": 0,
                "note": ("no ci.firebase declared: the QA job is not rendered, so "
                         "testers are never notified — set it with "
                         f"`devteam firebase {project.name} --app-id <id> --groups qa`, "
                         f"then `devteam ci {project.name} --write`"),
            }
            log("doctor tester-channel: WARN — no ci.firebase app declared; the debug "
                "build stays a workflow artifact and nobody is notified. Run: devteam "
                f"firebase {project.name} --app-id <id> --groups qa, then devteam ci "
                f"{project.name} --write")
    except Exception as e:  # a check must never hide the report
        log(f"doctor tester-channel: could not check ({e})")

    # The report page answers "what shipped, what do I test?" on the owner's phone.
    # Every ledger write rebuilds it (`core.save_state`), so a page older than the
    # ledger means a rebuild FAILED or a writer bypassed the ledger — and the page
    # keeps reading as current while it describes an older release. Checked BEFORE
    # this run's own state write (itself a rebuild), so the warn names exactly what
    # the last reader was shown; a successful run clears it.
    # A SHIPPED TASK MUST BE BACKED BY A COMMIT. The ledger used to record a
    # label and nothing else; a task was "shipped" with acceptance lines that
    # were plainly false, three times in one day. This does not judge the work —
    # it refuses an entry whose commit is missing or touches none of its target.
    try:
        from . import evidence as evidence_mod
        bad = evidence_mod.shipped_without_evidence(project)
        if bad:
            report["shipped-evidence"] = {
                "status": "warn", "blocked": [],
                "checks_passed": 0,
                "note": ("; ".join(f"{b['label']} — {b['why']}" for b in bad[:3])
                         + " — a shipped entry is a rumour until its commit shows the work"),
            }
            log(f"doctor shipped-evidence: WARN — {len(bad)} shipped entr(ies) have no "
                "commit under their target: "
                + ", ".join(b["label"] for b in bad[:3]))
        else:
            report["shipped-evidence"] = {"status": "ready", "blocked": [], "checks_passed": 1}
            log("doctor shipped-evidence: ready — every shipped entry's commit touches its target")
    except Exception as e:  # a check must never hide the report
        log(f"doctor shipped-evidence: could not check ({e})")

    # THE PLAN IS A VIEW TOO. Every state write reconciles the queue and every
    # pick re-checks it, so this should always be clean; when it is not, a writer
    # bypassed `save_state` and the owner is about to read a plan that claims
    # work already on internal testing. Reported as a WARN, never BLOCKED: a
    # stale plan is healed on the next write, and stopping the machine over it
    # would be the one thing this check must never do.
    try:
        from . import queue as queue_mod
        stale = queue_mod.stale(state_of(project))
        if stale:
            report["queue"] = {
                "status": "warn", "blocked": [], "checks_passed": 0,
                "note": ("; ".join(f"{d['label']} — {d['reason']}" for d in stale[:3])
                         + " — the next state write (or `devteam reconcile`) drops them"),
            }
            log(f"doctor queue: WARN — {len(stale)} entr"
                f"{'y' if len(stale) == 1 else 'ies'} the ledgers already answer: "
                + ", ".join(d["label"] for d in stale[:3]))
        else:
            report["queue"] = {"status": "ready", "blocked": [], "checks_passed": 1}
            log("doctor queue: ready — every queued entry is still open work")
    except Exception as e:  # a check must never hide the report
        log(f"doctor queue: could not check ({e})")

    try:
        from . import report as report_mod
        st = report_mod.status()
        if not st["built"]:
            log("doctor report-page: WARN — the report page was never built")
            report["report-page"] = {
                "status": "warn", "blocked": [], "checks_passed": 0,
                "note": "run: python3 cli.py site",
            }
        elif st["stale"]:
            log(f"doctor report-page: WARN — built {st['built']} but the ledger moved "
                f"since: {', '.join(st['stale'])}")
            report["report-page"] = {
                "status": "warn", "blocked": [], "checks_passed": 0,
                "note": ("a ledger write rebuilds the page, so this is a rebuild that "
                         "failed — see that command's stderr; fix: python3 cli.py site"),
            }
        else:
            report["report-page"] = {"status": "ready", "blocked": [], "checks_passed": 1}
            log(f"doctor report-page: ready (built {st['built']})")
    except Exception as e:  # a check must never hide the report
        log(f"doctor report-page: could not check ({e})")

    # EVERY BUILDABLE UNIT HAS A GATE (2026-11-18). A second client (BookSwap's
    # `web/`) merged with its own build and its own copy of a product rule while
    # `verify` ran Gradle alone. The inventory is derived from the tree; the
    # refusal is diff-scoped in `verify`, so doctor only WARNS here — a directory
    # this diff never opens must not stop the machine, but it must be visible.
    try:
        from . import platforms as platforms_mod
        inventory = platforms_mod.report(project, profile)
        ungated = inventory["ungated"]
        if ungated:
            lines = "; ".join(
                f"{u['manifest']} ({u['kind']}) has no gate" for u in ungated[:4]
            )
            report["platforms"] = {
                "status": "warn",
                "blocked": [],
                "checks_passed": len(inventory["units"]) - len(ungated),
                "note": (lines + " — declare verify.tasks so every platform is built, "
                         "or `verify` will refuse the first diff that opens it"),
            }
            log(f"doctor platforms: WARN — {lines}")
        else:
            report["platforms"] = {
                "status": "ready",
                "blocked": [],
                "checks_passed": len(inventory["units"]),
            }
            log(f"doctor platforms: ready ({len(inventory['units'])} unit(s), each gated)")
    except Exception as e:  # an inventory check must never hide the report
        log(f"doctor platforms: could not check ({e})")

    # PLATFORM STATES AND PARITY (owner approval 2026-12-07). A unit with no
    # declared state, a shipping client nothing can walk, a journey no one has
    # placed on a client, a client CI never builds — WARN, never block: the
    # refusal is `verify`'s, on the diff that opens the gap.
    try:
        from . import ci as ci_mod
        from . import parity as parity_mod
        notes = parity_mod.doctor_findings(project)
        notes += ci_mod.platform_job_findings(project)
        if notes:
            report["parity"] = {"status": "warn", "blocked": [], "checks_passed": 0,
                                "note": "; ".join(notes[:4])}
            for n in notes[:6]:
                log(f"doctor parity: WARN — {n}")
        else:
            report["parity"] = {"status": "ready", "blocked": [], "checks_passed": 1}
            log("doctor parity: ready — every unit has a state, every journey a platform")
    except Exception as e:  # a parity check must never hide the report
        log(f"doctor parity: could not check ({e})")

    # THE CONCEPT and THE CORE JOB (owner rule 2026-12-01, after one app shipped broken): does
    # anyone need this app, and does its one job work on a phone?
    try:
        from . import concept as concept_mod, core_walk
        gaps = concept_mod.missing_for(project, state_of(project))
        if gaps:
            fix = (f"answer {', '.join(gaps)} in {concept_mod.REL} (who uses it, the job, "
                   "who pays, why switch, when we stop)")
            if concept_mod.required(state_of(project)):
                report["concept"] = {"status": "blocked", "checks_passed": 0,
                                     "blocked": [{"requirement": "the concept card is "
                                                  "answered", "fix": fix}], "note": fix}
                log("doctor concept: BLOCKED — " + fix)
            else:
                report["concept"] = {"status": "ready", "blocked": [], "checks_passed": 0,
                                     "note": fix}
                log("doctor concept: WARN — " + fix)
        else:
            report["concept"] = {"status": "ready", "blocked": [], "checks_passed": 5}
            log("doctor concept: ready — the five questions are answered")
        log("doctor core: " + core_walk.summary_line(project).replace("core job: ", ""))
    except Exception as e:  # a check must never hide the report
        log(f"doctor concept: could not check ({e})")

    # THE LAW — is the product law DECIDED, alive, cited and obeyed? Declaring
    # the law is mandatory (owner decision 2026-11-22): a managed app with no
    # PRODUCT.md is BLOCKED, and the only other legal state is an owner waiver in
    # their own words (`devteam law <p> --waive --requested-by "…"`). Once
    # declared, three failures: a clause nothing cites (dead law), a citation of
    # a clause that does not exist (fiction), a queued task with no clause (work
    # with no reason in the product).
    try:
        from . import law as law_mod
        ledger = law_mod.audit(project)
        if not ledger["present"]:
            if ledger.get("waived"):
                report["law"] = {"status": "ready", "blocked": [], "checks_passed": 0,
                                 "note": ledger.get("note") or "law waived by the owner"}
                log("doctor law: ready — " + (ledger.get("note") or "waived"))
            else:
                fix = ledger.get("note") or "write PRODUCT.md with the owner"
                report["law"] = {
                    "status": "blocked", "checks_passed": 0,
                    "blocked": [{"requirement": "the product law is declared "
                                                "(PRODUCT.md, ids P1…)", "fix": fix}],
                    "note": fix,
                }
                log("doctor law: BLOCKED — " + fix)
        else:
            problems = []
            if ledger["orphans"]:
                problems.append(f"{len(ledger['orphans'])} clause(s) nothing cites: "
                                + ", ".join(ledger["orphans"]))
            if ledger["unknown"]:
                problems.append(f"citation(s) of unknown clause(s): "
                                + ", ".join(ledger["unknown"]))
            if ledger["tasks_without_law"]:
                problems.append(f"{len(ledger['tasks_without_law'])} queued task(s) "
                                "name no clause: "
                                + ", ".join(ledger["tasks_without_law"][:3]))
            if ledger.get("unbound"):
                problems.append(
                    f"{len(ledger['unbound'])} clause binding(s) uncited: "
                    + ", ".join(f"{b['clause']}→{b['binding']}" for b in ledger["unbound"][:4])
                )
            if ledger.get("uncovered"):
                problems.append(
                    f"{len(ledger['uncovered'])} published page tree(s) no clause knows: "
                    + ", ".join(f"{u['root']}/ ({u['pages']} pages)"
                                for u in ledger["uncovered"][:3])
                )
            if problems:
                report["law"] = {
                    "status": "warn", "blocked": [],
                    "checks_passed": len(ledger["clauses"]) - len(ledger["orphans"]),
                    "note": ("; ".join(problems) + " — cite the clause where it is "
                             "implemented, or re-admit the task with --law <Pn>; "
                             "`devteam law <project>` lists the clauses"),
                }
                log(f"doctor law: WARN — " + "; ".join(problems))
            else:
                report["law"] = {"status": "ready", "blocked": [],
                                 "checks_passed": len(ledger["clauses"])}
                log(f"doctor law: ready — {len(ledger['clauses'])} clause(s), each cited")
    except Exception as e:  # a check must never hide the report
        log(f"doctor law: could not check ({e})")

    try:
        state = state_of(project)
        state["doctor"] = {"generated_at": now_iso(), "report": report}
        save_state(project, state)
    except Exception as e:  # a broken state.json must not hide the report
        log(f"doctor: could not persist report (state.json unreadable: {e})")
    return report
