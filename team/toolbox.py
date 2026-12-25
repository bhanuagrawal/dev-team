"""TOOLBOX — the whole set of verbs, in one pass.

Why this exists (2026-11-09, owner directive)
---------------------------------------------
The team's public surface is ~60 commands, and the only way to learn it was to
read `cli.py --help` (grouped by nothing) or to be told a sequence by a file that
had to be kept in sync with the code. Both drift: `capabilities.py` exists
because a whole command landed and no project ever heard of it.

So the inventory is DATA, and it is complete by construction: `doctor` compares
it against the parser (`sub.add_parser("…")` in cli.py) and BLOCKS on any verb
present in one and missing from the other. Adding a command without describing it
is therefore impossible, and deleting one without its row is too.

The agent's rule (see skills/dev-team/SKILL.md, "FIRST ACTION"): read this list
once — `devteam tools` — then decide the sequence itself. The team does not route;
it reports what it can do, what each verb writes, and what each verb refuses.
`refuses` is the important column: it is why a sequence cannot go wrong quietly.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

CLI_PY = Path(__file__).resolve().parent.parent / "cli.py"

# phase → the order an agent usually needs them in. Not a pipeline: a set.
PHASES = [
    ("orient", "where everything stands (read-only unless noted)"),
    ("plan", "the plan: the goal tree, the queue, market signal"),
    ("build", "one task: spec, worktree, code, UX"),
    ("deliver", "gates and delivery to internal testing"),
    ("assets", "the Play listing: icon, frames, screenshots, copy"),
    ("ops", "the machine around the project (CI, schedules, console, reports)"),
    ("internal", "host plumbing — an agent does not call these directly"),
]

# (verb, phase, what it is for, what it writes, what makes it refuse, agent-facing)
_RAW: list[tuple[str, str, str, str, str, bool]] = [
    # ---- orient ------------------------------------------------------------ #
    ("status", "orient", "delivery ref, plan, queue, store, last run — one block",
     "nothing", "nothing (read-only)", True),
    ("tools", "orient", "THIS inventory: every verb, what it writes, what it refuses",
     "nothing", "nothing (read-only)", True),
    ("takeover", "orient", "the same facts joined, ending in ONE next command",
     "nothing", "nothing (read-only)", True),
    ("scan", "orient", "surface inventory of the delivery ref",
     ".pipeline/scan worktree", "nothing", True),
    ("tree", "orient", "the plan as a tree (vision → goals → milestones → queue)",
     "nothing; --open writes .pipeline/goals.html", "no vision", True),
    ("doctor", "orient", "every gate the team can check, as READY/BLOCKED",
     ".pipeline/runs/ log", "never — it reports", True),
    ("capabilities", "orient", "each team capability, checked against this project",
     ".pipeline/targets-draft.json (owner approves)", "nothing", True),
    ("analytics", "orient", "does the app record what the PLANNER needs — the declared "
     "contract (activation / completion / features / money) checked against the delivered "
     "tree and the property's own 30-day event table; `--draft` proposes one, `--declare` writes it",
     "profile.analytics (--declare); .pipeline/analytics-draft.json (--draft)",
     "an undeclared contract (blocked); a declared event absent from the delivery ref; a "
     "declared event with 0 users while the app has traffic", True),
    ("adapt", "orient", "bring the project up to the current team (shape, tree, CI)",
     "profile/state shape, .pipeline/*", "a project it cannot read", True),
    ("coverage", "orient", "unit + UI coverage against the 100% floor",
     "nothing", "nothing", True),
    ("law", "orient", "the product's own clauses (PRODUCT.md) — one sentence each, plus an indented detail block where the sentence needs a screen-level spec — who cites them, whether the surface a diff opens still cites them; the owner acts (--waive, --amend, --add, --show), and --cite which ties an already-queued entry to the clause it serves",
     "profile.json law_waiver; PRODUCT.md (--amend, --add); state law_amendments, law_citations",
     "an undeclared law (exit 1); a waiver, amendment or new clause with no --requested-by owner words; an --add of an id that already exists; a --cite of a label not in the queue, a clause not declared, an effect other than obeys, or no --why", True),
    ("asks", "orient", "review every open ask/flag and say who can do it (rule table)",
     "nothing; --strict exits 1 while an ask is agent work",
     "nothing — it reports", True),
    ("ux-plan", "orient", "which screens need a UX audit now",
     "nothing", "no declared targets", True),
    ("storefront-status", "orient", "what the last storefront run actually did",
     "nothing", "nothing", True),
    # ---- plan -------------------------------------------------------------- #
    ("plan", "plan", "THE PLANNER: reconcile the queue against signal and the tree",
     "state.queue, goal log, .pipeline/research.json", "no vision; flat tree", True),
    ("replan", "plan", "an OUT-OF-BAND change (the owner edited or pushed by hand) or a "
                       "team change to the plan FORMAT: detect → adopt (never revert) → "
                       "adapt → re-plan; the drift quotes the last few COMMITS since the "
                       "plan base, not just a sha; `--all` sweeps every app",
     "state.adoptions, state.plan_base_sha, queue, profile shape",
     "a broken app is reported and the sweep continues; a planner refusal is reported", True),
    ("research", "plan", "the planner's engine, raw: collectors + one synthesis",
     ".pipeline/research.json", "no synthesis path (still collects)", True),
    ("market", "plan", "Tavily market/competitor research for a thesis or feature",
     ".pipeline/market/*", "no Tavily key", True),
    ("competition", "plan", "the market, live from Google Play: rivals ranked by evidence of "
                            "earning, their feature inventory (every row quoted from their own "
                            "listing / release notes / emulator walk), dated snapshots and what "
                            "moved; --terms sets the market, --apply-features takes a host answer",
     ".pipeline/competitors/{market,features,changes}.json, snapshots/, docs/COMPETITION_RESEARCH.md; "
     "profile.market_terms (--terms)",
     "no market terms; fewer than 5 real earning rivals (nothing is invented)", True),
    ("refill", "plan", "refill an empty queue from the milestone horizon",
     "state.queue", "no active milestone", True),
    ("queue", "plan", "queue add/drop/focus, one entry at a time",
     "state.queue", "no goal tree (needs --advances)", True),
    ("reconcile", "plan", "heal the plan: drop the queue entries the ledgers already "
                          "answer (runs inside every save_state and before every pick; "
                          "`--all` sweeps, `--dry-run` reports)",
     "state.queue, state.queue_events", "nothing — a stale plan is dropped, never a "
                                        "reason to stop", True),
    ("vision", "plan", "set THE one-sentence goal (owner's words)",
     "profile.goals.vision", "never — the owner is the authority", True),
    ("goal", "plan", "change the goal tree below the vision, with a logged why",
     "profile.goals, goal log", "removing the vision", True),
    ("align", "plan", "ask whether a request serves a goal; apply the answer",
     "state goal log (on --apply)", "nothing", True),
    ("admit", "plan", "THE GATE: judge an owner request against the plan, pin it "
                      "at the head — or flag it and queue nothing",
     "state.queue only when the verdict is 'aligned'; admit log otherwise",
     "unknown kind, unknown/done/parked milestone, unmet earlier goal, no --why, "
     "no vision, no --verdict", True),
    ("retire", "plan", "officially retire an app: auto-promotion off, nightly removed, "
                       "left out of digest/site/sweeps; per-app commands refuse it",
     "profile.retired (with the owner's words), schedule", "no --requested-by", True),
    ("strategy", "plan", "what an app is FOR: competitor parity (default — every feature "
                         "the top earning rivals give, free at first, within the allowed "
                         "limit) or the owner's passion project; --show prints the parity matrix",
     "profile.strategy (owner's words); state.strategy_rebuild",
     "--passion/--parity with no --requested-by", True),
    ("unretire", "plan", "undo `retire` — the app is managed again",
     "profile.retired removed", "no --requested-by", True),
    ("platform", "plan", "declare what each buildable unit IS to the product: "
                         "shipping | building | dormant | tool (owner's call)",
     "profile.platforms (+ verify.tasks / law_bindings for a new client), state "
     "platform log", "no --requested-by; `shipping` for a kind nothing can walk; a "
     "directory another platform owns", True),
    ("parity", "orient", "the journey × client grid: on every client, different by "
                         "design (reason written), undecided, owed",
     "nothing", "nothing — exits 1 while a multi-client app has undecided journeys",
     True),
    ("closure", "plan", "is a 'done' real? A branch whose tasks are all delivered but "
                        "whose measures have no evidence is a GAP — the next task, not "
                        "the next feature",
     "nothing; --require exits 1 instead of reporting",
     "nothing — it reports", True),
    ("loop", "plan", "N cycles of plan review + refill, printing each next task "
                     "(inspection — the agent executes)",
     ".pipeline/runs/ log", "nothing", True),
    # ---- build ------------------------------------------------------------- #
    ("pick", "build", "the queue head → task spec + worktree command",
     ".pipeline/tasks/<id>.json", "empty queue; queue not planned since admission", True),
    ("worktree-start", "build", "cut dt/<task-id> from origin/main, lock it, and "
                                "print the tree + task spec + the develop skill",
     ".pipeline/worktrees/<id>", "dirty or unknown task id", True),
    ("verify", "build", "the gate: team-generic, localization, brand, design, "
                        "store/stitch/storefront, the ux-flow audit, compile — plus "
                        "WARN when main's commits moved past the worktree's base",
     ".pipeline/runs/ log, verify id", "any gate red", True),
    ("worktree-prune", "build", "remove trees whose work is safe elsewhere",
     "worktree registry", "uncommitted work (parks it instead)", True),
    ("stitch-export", "build", "download every Stitch screen (HTML + screenshot) into docs/stitch — the design spec",
     "docs/stitch/**, .pipeline/stitch_manifest.json", "no stitch_project_id; Stitch unavailable", True),
    ("design-consult", "build", "ask the designer for ONE task — MANDATORY before UI: "
                                "no UI code without a design, so find it (reuse/tweak a "
                                "project screen) or get it created (consult → record → "
                                "export); the answer is cached against the current "
                                "Stitch/manifest fingerprint",
     ".pipeline/design_consult.json", "unknown task; bad answer JSON; a UI diff with no "
                                      "recorded answer (verify refuses)", True),
    ("design-system", "build", "the app's LOCAL design system: tokens + component catalogue exported from its design "
                               "module and brief, so a UI change composes from them with NO Stitch call; `--check` "
                               "judges a worktree's UI diff (no hard-coded colours/fonts, no raw Material widgets)",
     "docs/design-system/** (--export), a commit with --commit", "a diff with hard-coded colours/fonts or raw "
                                                                   "Material imports; verify refuses a local_system "
                                                                   "answer with no exported system", True),
    ("design-direction", "build", "one art direction per app: show its palette/type identity, which OTHER app it "
                                  "resembles and which stock-AI defaults it carries; `--init` writes the brief to fill, "
                                  "`--approve` / `--redo` record the owner's judgement of the look",
     "docs/DESIGN_DIRECTION.md (--init), profile.design_direction", "an unknown status; --approve/--redo with no "
                                                                      "--requested-by; verify refuses a UI diff on a "
                                                                      "colliding or un-redecided look", True),
    ("revamp", "build", "PRD re-imagination and legacy purge (destructive; Stitch holds the visual spec)",
     "docs/PRD.md, code (with --purge-codebase)",
     "a purge outside a worktree; no PRD source", True),
    ("ux-audit", "build", "one neutral first-use reaction over the real screens",
     ".pipeline/ux_audit.json", "no emulator", True),
    ("ux-video", "build", "record declared journeys on a device",
     ".pipeline/ux_video/*", "no declared flows; no emulator", True),
    ("ux-flow", "build", "THE release audit: drive goal-declared journeys with a "
                         "vision model; every walk must reach its goal (a camera-only "
                         "journey gets a real frame from --camera-poster on the emulator's "
                         "virtual-scene wall)",
     ".pipeline/ux_flows/*", "a journey not walked on this diff; a walk that did not "
                             "reach its goal; no emulator", True),
    ("graph", "build", "one whole run as a graph: probe the AIs, plan, pick, acceptance test "
                       "by one AI, code by another, review by a third session, walk, verify, "
                       "release; continues where it stopped. --request \"<owner words>\" judges a "
                       "request and builds it first; `graph new --idea \"<owner words>\"` makes a "
                       "new app; questions go to the orchestrator who drives it; --map [step] "
                       "explains every step, its data and what is missing",
     ".pipeline/graph/*, then whatever each verb it calls writes; new: a private repository, "
     "a signing key, a Firebase project, a schedule",
     "no AI answers; a source of failures out of tries; a task for a browser client; a step of "
     "a new app whose result code cannot see", True),
    ("connections", "read", "every service an app is connected to, seen by code (analytics that "
                            "really receives, crashes, Play listing, reviews, installs, testers, "
                            "signing backup) and who makes each missing one",
     "--fix: profile.connections for Play, the Play upload secret", "nothing", True),
    ("web-walk", "build", "the browser twin of ux-flow: serve the task tree's web client, "
                          "sign in with the audit account against the real backend, run "
                          "the journey's declared web.steps, record every screen's words",
     ".pipeline/ux_flows/@<platform>/<flow>/*",
     "no browser platform declared; journey not on that platform; no web.steps", True),
    ("checkup", "build", "walk the app's CORE journeys (results checked on the device) "
                         "on the delivered build; green records the baseline, red queues "
                         "the fixes at the head — pick builds nothing else until it passes",
     ".pipeline/ux_flows/*, state core.baseline_passed_at, queue",
     "no core journey declared; a core journey with no expect", True),
    ("usage", "plan", "is anyone using it? past N weeks in production below the "
                      "weekly-user line, no new feature milestone opens and the owner "
                      "is asked continue / rebuild / drop",
     "state usage (owner's answer), mail proposal",
     "--continue-until without the owner's words", True),
    ("digest", "deliver", "the weekly owner email: per app, does the core job work on a "
                          "phone, how many users, what shipped, what waits on the owner",
     "~/.config/devteam/digest.json (last sent), one email",
     "mail not configured (prints instead)", True),
    ("flow-peer", "build", "drive the OTHER reader through the real API so one app "
                           "can be walked through accept → number → handover → return",
     ".pipeline/runs/flow-peer-*.log", "no peer credential; no --with-reader; no "
                                       "available app listing for --create-offer", True),
    # ---- deliver ----------------------------------------------------------- #
    ("release", "deliver", "version bump → signed AAB → CI → internal testing",
     "version file, tag, CI run, state", "verify not run for this worktree", True),
    ("record", "deliver", "close the ledger: result, note, handover copy",
     "state, .pipeline/runs/*-handover-*.md, the checkout (fast-forward only)",
     "no task spec", True),
    ("rc", "deliver", "record the release-candidate call (yes/no + note)",
     "state", "no shipped release", True),
    ("alarm", "deliver", "print what is still open (asks, parked, dirty refs)",
     "the checkout (fast-forward only)", "nothing", True),
    ("poll", "deliver", "tail the last run log",
     "nothing", "nothing", True),
    ("firebase", "deliver",
     "declare the App Distribution target (app id + group) the release workflow's QA job ships the "
     "debug apk to — one per app, written by the team, never hand-edited; also decides whether "
     "that job is rendered",
     ".pipeline/profile.json (ci.firebase, connections.firebase)",
     "no --app-id", True),
    ("promote", "deliver", "send an internal-track build to production (OWNER ONLY)",
     "Play review, state", "version not on an internal track; no --requested-by", True),
    ("autopromote", "deliver",
     "provision an app to promote its newest release candidate to production once CI has put it "
     "on internal — recorded from the owner's words, executed by the nightly and on demand; the "
     "same run also applies the team-wide weekly rule (production older than 7 days, read LIVE "
     "from Play, never from state.json) and the critical-fix rule (an RC marked `rc --yes "
     "--critical` goes out inside that week); an explicit `rc --no` vetoes that version",
     ".pipeline/profile.json (promote.after_ci), config/promote.json (weekly + critical rules), Play review, state",
     "--on with no --requested-by", True),
    ("ci", "deliver", "print or write the canonical release workflow",
     ".github/workflows/release.yml (with --write)", "no profile", True),
    ("runner", "deliver",
     "declare the machine (self-hosted runner labels) the release workflow may build on "
     "when GitHub refuses its paid jobs — the run then delivers the real AAB to Play",
     ".pipeline/profile.json (ci.self_hosted)", "no --labels and no --clear", True),
    # ---- assets ------------------------------------------------------------ #
    ("storefront-direction", "assets", "decide what the listing SAYS, before drawing",
     "docs/storefront-direction.json", "no locked concept", True),
    ("storefront-scenes", "assets", "render REAL composables to screenshots; --refresh redraws the standard listing frames only when a framed screen or word changed",
     ".pipeline/storefront_scenes/*", "no scenes in the app", True),
    ("storefront-build", "assets", "render → compose → heal → gate, one order",
     ".pipeline/storefront_posters/*, docs/storefront-frames.json",
     "no locked direction; fewer than four scenes; an interrupted earlier run", True),
    ("store-publish", "assets", "upload the reviewed listing and read it back",
     "Play listing, state", "dirty asset tree; interrupted run; no provenance", True),
    ("store-status", "assets", "record what Play says about the last delivery",
     "state", "nothing", True),
    ("store-readiness", "assets", "Play launch compliance: SDK, assets, schedule",
     "nothing (audits)", "never — it reports", True),
    ("store-assets", "assets", "audit/generate/score icon + screenshots (the banner is the owner's file)",
     "distribution/listing/**", "no base assets", True),
    ("storefront-brand", "assets", "the Play icon (Stitch) and banner (owner) — adopted, never generated",
     "distribution/listing/**, docs/storefront-assets.json", "no adopted design", True),
    ("brand", "assets", "owner feedback → Stitch icon → app → listing, one chain",
     "mipmaps, docs/storefront-icon*, docs/launcher-icon.json",
     "an earlier brand change is still unpublished", True),
    ("gemini-auth", "assets", "sign the browser in to Gemini for the paint step",
     "browser session", "no headless profile or host browser control", True),
    ("stitch-prompt", "assets", "compile a project-generic, anti-generic screen prompt for Stitch MCP",
     "nothing (prints prompt)", "unknown project", True),
    ("stitch-screen", "assets", "generate a new Stitch screen and export to docs/stitch (refuses if screen exists unless --force)",
     "docs/stitch/**, .pipeline/stitch_manifest.json (with --generate)", "existing screen matches without --force; no MCP connection", True),
    ("stitch-tweak", "assets", "apply a surgical in-place tweak to an existing Stitch screen (edit_screens / REFINE variants)",
     "docs/stitch/**, .pipeline/stitch_manifest.json", "no stitch_project_id; missing screen/change; tweak overstepped", True),
    ("stitch-write", "assets",
     "write a screen's own HTML (and optional PNG) back onto its Stitch id, then export the snapshot — the path when edit_screens persists no artifact",
     "docs/stitch/**, .pipeline/stitch_manifest.json",
     "no stitch_project_id; unknown screen; missing/empty html file", True),
    ("stitch-adopt", "assets", "adopt a reviewed draft Stitch screen onto a surface's own id (no fork, nothing to retire)",
     "docs/stitch/**, .pipeline/stitch_manifest.json", "unknown surface; draft carries no HTML; no stitch_project_id", True),
    ("stitch-retire", "assets", "record a dead Stitch screen: ledger row, no canonical row, no export (dry run without --yes)",
     "docs/stitch/manifest.json, RETIRED.md, .pipeline/stitch_manifest.json",
     "unknown screen; --replaced-by is not canonical", True),
    ("stitch-curate", "assets", "curate Stitch canvases into a canonical manifest vs stale candidates",
     "docs/stitch/manifest.json, .pipeline/stitch_manifest.json", "unknown project", True),
    ("validate-design", "assets", "audit Stitch screens or tweaks for drift, overstepping, and misses",
     "nothing", "no exported screen HTML found; drift/overstepping FAIL", True),
    # ---- ops --------------------------------------------------------------- #
    ("site", "ops", "build/serve the report page for every app",
     "site/", "nothing", True),
    ("schedules", "ops", "register or inspect the nightly launchd jobs",
     "launchd plists", "macOS only", True),
    ("console", "ops", "plan or drive Google Play Console setup",
     "Play console, state", "no browser session", True),
    ("ads", "ops", "paid acquisition: plan then create (paused); --images has Gemini paint the ad pictures (no text, exact-ratio crops, preview sheet), --push-images attaches them to the App ad",
     "docs/ads-plan.json, distribution/ads/**, Play", "no account; no --commit", True),
    ("publish", "ops", "publish the goal page to GitHub Pages",
     "docs/goals.html, gh-pages", "no vision", True),
    ("docs-audit", "ops", "find the team's docs stating one rule twice",
     "docs (with --fix)", "nothing", True),
    ("onboard", "ops", "create a project's .pipeline profile from its layout",
     ".pipeline/profile.json", "unknown layout", True),
    ("keystore-backup", "ops", "back up the release keystore off-repo and verify it",
     "Google Drive + ~/.config/devteam/keystores", "no backup destination", True),
    ("mail", "ops", "the OWNER's inbox: set one email address and every decision the "
                    "pipeline hands back (goal missing, request contradicts the law, a "
                    "data-driven proposal to change the product) is mailed once with the "
                    "command that answers it — set/connect/test/inbox/send/ask/resolve",
     "config/mail.local.json (0600; on Google the OAuth client only); the OAuth refresh "
     "token in the Keychain `dev-team-mail-oauth` (or an SMTP password in "
     "`dev-team-mail`); project state.mail (sent ledger + explicit proposals)",
     "`send` without a recipient or an authorisation (the ask is recorded, never lost); `ask` "
     "without --title and --question; `resolve` of a derived ask (answer its source)",
     True),
    # ---- internal ---------------------------------------------------------- #
    ("due", "internal", "is this app's nightly due today? exit 0 due, 3 not due, 4 "
                        "retired (nightly.sh reads it); --mark records today's run",
     "state last nightly run (on --mark)", "nothing", False),
    ("run-orchestrator", "internal", "spawn a host agent with a prompt",
     "—", "—", False),
    ("setup", "internal", "install the team's own prerequisites",
     "shell profile", "—", False),
    ("emulators", "internal", "record/reset the emulator baseline",
     ".pipeline/emulators.baseline.json", "—", False),
]

INVENTORY: dict[str, dict[str, Any]] = {}


def _row(verb: str, phase: str, what: str, writes: str, refuses: str,
         agent: bool = True) -> None:
    INVENTORY[verb] = {"verb": verb, "phase": phase, "what": what,
                       "writes": writes or "—", "refuses": refuses or "—",
                       "agent": bool(agent)}


for _item in _RAW:
    _row(*_item)


# The team's own docs, and what each page is for. This is the POINTER CHAIN: the
# front page (AGENTS.md) links a page, a command prints it when it matters, and
# `doctor` refuses an orphan page (a page no command names) or a dead row (a row
# whose file is gone). Prose that nobody is pointed at is prose that rots.
PAGES: list[tuple[str, str]] = [
    ("docs/loop.md", "running work: the commands, what lands where, cleanup, done"),
    ("docs/graph.md", "one run with a separate tester, coder and reviewer (`devteam graph`)"),
    ("docs/planning.md", "choosing work: the plan's shape and its gate"),
    ("docs/store.md", "anything the Play listing shows"),
    ("docs/guarantees.md", "a gate refused, or you are fixing the team itself"),
    ("docs/new-app.md", "starting an app from an idea"),
    ("docs/mail.md", "a decision needs the owner, or setting up their email"),
]

TEAM_ROOT = CLI_PY.parent


def page_drift() -> list[str]:
    """Orphan pages and dead rows, in both directions.

    The same rule for the skill's references: a reference file nobody points at
    is a page an agent will never read (2026-11-09, the pointer chain)."""
    declared = {p for p, _ in PAGES}
    on_disk = {str(p.relative_to(TEAM_ROOT)) for p in (TEAM_ROOT / "docs").glob("*.md")}
    out = []
    for page in sorted(on_disk - declared):
        out.append(f"'{page}' exists but no command names it — add a PAGES row "
                   f"(team/toolbox.py) and print it where it matters")
    for page in sorted(declared - on_disk):
        out.append(f"'{page}' is named in PAGES but the file is gone — fix the pointer")
    skill = TEAM_ROOT / "skills/dev-team"
    if skill.is_dir():
        front = (skill / "SKILL.md")
        text = front.read_text() if front.is_file() else ""
        for ref in sorted((skill / "references").glob("*.md")) if (skill / "references").is_dir() else []:
            if f"references/{ref.name}" not in text:
                out.append(f"'references/{ref.name}' is not named in SKILL.md — "
                           f"add it to the Pages table or delete the file")
    return out


def format_pages() -> list[str]:
    lines = ["", "PAGES — each ends with the ONE next command:", ""]
    for page, when in PAGES:
        lines.append(f"  {page:<22} {when}")
    return lines


def commands_in_cli() -> list[str]:
    """Every verb the parser registers. The source is the authority, not this file.

    Multi-line registrations exist (`sub.add_parser(` then the name on the next
    line — keystore-backup, asks), so the whitespace between the call and the
    literal is part of the pattern. A single-line-only regex silently missed two
    live verbs the first time this check was written (2026-11-09)."""
    try:
        src = CLI_PY.read_text()
    except OSError:
        return []
    return re.findall(r'sub\.add_parser\(\s*["\']([a-z0-9-]+)["\']', src)


def drift() -> list[str]:
    """Verbs present in one place and missing from the other — in both directions."""
    declared = set(INVENTORY)
    parsed = set(commands_in_cli())
    out = []
    for verb in sorted(parsed - declared):
        out.append(f"'{verb}' exists in cli.py but has no toolbox row — describe it "
                   f"in team/toolbox.py (what it writes, what it refuses)")
    for verb in sorted(declared - parsed):
        out.append(f"'{verb}' has a toolbox row but no cli.py command — delete the row")
    return out


def for_agents() -> list[dict[str, Any]]:
    return [INVENTORY[v] for v in INVENTORY if INVENTORY[v]["agent"]]


def format_inventory(agent_only: bool = True) -> str:
    rows = for_agents() if agent_only else list(INVENTORY.values())
    lines = [
        "THE TOOLBOX — every verb the team can run",
        "=" * 78,
        "Read this once, then decide the sequence yourself. The team does not route.",
        "`refuses` is the column that matters: a step cannot fail quietly.",
        "",
    ]
    for phase, meaning in PHASES:
        group = [r for r in rows if r["phase"] == phase]
        if not group:
            continue
        lines.append(f"{phase.upper()} — {meaning}")
        for r in group:
            lines.append(f"  {r['verb']:<20} {r['what']}")
            lines.append(f"  {'':<20} writes:  {r['writes']}")
            lines.append(f"  {'':<20} refuses: {r['refuses']}")
        lines.append("")
    lines.append(f"{len(rows)} verbs. Full inventory (incl. host plumbing): devteam tools --all")
    lines.append("A request is not work until `devteam admit` pins it at the queue head.")
    lines.extend(format_pages())
    return "\n".join(lines)
