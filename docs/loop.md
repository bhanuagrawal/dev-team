# The loop — how a run goes

Loaded by: `devteam tools` · `devteam status`.
Read this when you are about to run work, not when you are choosing it.

**Changed something outside the pipeline?** (a file in the checkout, a commit
pushed by hand, a design doc, a screen) — run `devteam replan <project>`. It
detects what moved, **adopts it (never reverts the owner's work)**, re-shapes the
project and re-derives the queue, then stamps the delivery sha the new plan is
built from. `devteam status` prints `plan base:`; when main has moved past it,
that line names `replan` — a plan is never followed against a main it was not
built from — and the line under it quotes the **commits** that moved it
(`since base: <sha> <subject>; …`). A sha says the plan is old; the commits say
what it is old *about*, and they are the same list `replan` adopts and the
planner receives as `signals.repo.commits.since_plan_base` — the commits that
landed after the queue was derived, each of which must be reconciled (already
landed → drop/supersede the entry; a committed spec → the follow-up task; a fix
→ do not file the bug it removed). Nothing is deleted: every adoption is logged
in `state.adoptions` and every queue verdict in `state.queue_events`.

**A team change to the plan format is the same problem** (2026-11-09: a task is a
mini-PRD — `problem`, `done_when`, `user_sees`, `not_in_scope`). Each app picks it
up on its next run — `adapt` at step 0 is deterministic, and old queue entries are
grandfathered so the rule cannot stall a run it did not plan. To do it now instead
of waiting for two nightly slots per app: `devteam replan --all --dry-run` shows
every app, what it would adopt and whether its tasks are still on the older shape;
drop `--dry-run` to sweep for real (`--no-llm` = shape only, the planner finishes
next run).

## The steps by hand (only an app on the old night, or the owner's "do it by hand")

Everything else is one command, `devteam graph` (`docs/graph.md`). `worktree-start` and
`release` refuse outside it (`team/doors.py`).

```bash
cd ~/dev-team
python3 cli.py tools                  # ONE PASS: every verb, what it writes, what it refuses
python3 cli.py status  <project>      # queue, delivery state, goal
python3 cli.py adapt   <project>     # make the project match the current team
python3 cli.py admit   <project> --query "<the owner's words>" \
        --kind <kind> --advances <milestone> --why "<one line>" --verdict aligned \
        --law <Pn> --effect obeys
#   → OK: pinned at the HEAD of the queue (execute it now — it is top priority).
#   → FLAG: nothing queued — reply to whoever the block names and STOP.
#     An app with no `PRODUCT.md` (and no owner waiver) flags here, and so does
#     `--effect contradicts`: the owner reads the clause and decides. `amends` is
#     recorded, never queued. `pick` re-checks the clause and exits 5 without it.
python3 cli.py asks    <project>     # review every open ask/flag: can a machine do it?
python3 cli.py plan    <project>     # planner maintains the queue (runs every cycle)
python3 cli.py pick    <project>     # the queue head → task spec + worktree command
python3 cli.py worktree-start <project> --task-id <id>
#   → prints WORKTREE_PATH, WORKTREE_BASE, TASK_SPEC, DEVELOP_SKILL and DESIGN.
#     `pick` now writes the spec's `context` block (goal, conventions, build,
#     design, journeys) from the same sources the gates read, so the developer
#     sees the design question BEFORE writing UI. `worktree-start` prints
#     DESIGN=<state>; when it is `pending`/`stale` it also prints
#     DESIGN_BLOCKED + DESIGN_COMMAND and its NEXT line is the design step, not
#     the code step. The `verify` design gate is still the hard stop — and it is
#     DIFF-based, so a task whose targets merely sit under `src/main/java`
#     (a proof/test-only task, a repository or PDF change) is not classed as UI
#     when the files it names carry no UI structure.
#     Read `skills/dev-team/references/develop.md` and the task spec, then
#     implement inside WORKTREE_PATH — YOU do the work in this session, not a
#     subagent. The spec is data (goal, focus paths, conventions, build command,
#     design answer, journeys); the skill is procedure. There is no prompt and no
#     template: anything a gate already enforces is not restated in prose.
#   A task whose spec names a browser client in `platforms` is walked THERE too:
python3 cli.py web-walk <project> --worktree <wt> --flow <journey>   # browser twin of ux-flow
#   (journeys carry `platforms` and `web.steps`; `devteam parity <project>` shows
#   which client carries which journey — docs/guarantees.md item 12)
python3 cli.py verify  <project> --worktree <wt> --task-spec .pipeline/tasks/<id>.json
python3 cli.py release <project> --worktree <wt> --task-spec .pipeline/tasks/<id>.json
python3 cli.py record  <project> --result shipped --task-spec <spec> --version <v> --commit <sha> --note "<one line>"
#   --commit is the ref the run finished on (usually the version bump). Each
#   ledger row names the commit that actually carried its target, so
#   `doctor shipped-evidence` can see the work under the path it claims.
python3 cli.py rc      <project> --version <v> --yes|--no --note "<one line>"
python3 cli.py alarm   <project>
```

**The team is a toolbox; you are the resolver.** `devteam tools` lists every verb
(what it writes, what it refuses) — read it once, then decide the sequence. There
is no route table to look for. `devteam admit` is the only way a request becomes
work: **OK** → pinned at the head of the queue (top priority, execute now);
**FLAG** → nothing queued; reply to whoever the block names and stop.

**Verify reads the same commits.** `verify` judges the diff against the worktree's
base, so when main has moved since that base it prints `base: WARN` and names the
commits it did **not** judge. That is not a gate failure — `release` rebases a
rejected push — but the PASS describes an older tree: rebase in the worktree and
re-run the diff-scoped checks, or, when the commits changed the *queue* rather
than the code under test, `replan` instead of shipping the stale head.

Report the outcome banner with the `RELEASE HANDOVER` block (store note + owner
checklist + release-candidate call) and the two page URLs `record` prints.

## What lands where — and what the owner is never asked to hold

The trigger for `main` is **the gates passed**, not "a human is about to look".

| state of the work | where it goes | human needed? |
|---|---|---|
| finished, `verify` PASS | `main` (project) / a commit on `main` (this repo) | no |
| stopped mid-flight (verify FAIL, blocker) | committed + pushed to `dt/<task-id>`, tree pruned, attempt listed as `⏸ parked` | no |
| stopped for an owner ask | same as above, **plus** `record --result blocked --note "<the question>"` | yes — the ask itself |
| a DEBUG build for testers | Firebase App Distribution, same tag as the release — the `debug-to-firebase` job inside the SAME workflow (rendered only when `profile.ci.firebase` is declared). Its upload is a `npx firebase-tools` run step, so it works on a hosted or a macOS runner, and a failed upload names itself in the run instead of leaving the job green | no |
| the app is armed for promotion (owner ask `devteam autopromote --on`) | once CI has put the newest release candidate on `internal`, `devteam autopromote <project> --run --yes` promotes it. The nightly runs the same command; an agent that watches CI go green on an armed app runs it too. An explicit `rc --no` on that version holds it | no — the provision IS the ask |
| production older than 7 days (owner ask 2026-11-24) | the same `devteam autopromote <project> --run --yes` also executes the team-wide weekly rule (`config/promote.json`): the newest release candidate goes out when production has not changed in more than 7 days. The age is read **live from Play** (production track + the listing's own "Updated on" line), never from `state.json`; an `rc --no` still holds it and an unknown age is not treated as fresh | no — the rule IS the ask |
| a crucial fix inside the 7 days (owner ask 2026-11-25) | mark the release candidate explicitly: `devteam rc <project> --yes --critical --note "<why>"` (add `--owner` when the owner made the call). The same `autopromote --run` then promotes it before the week is up, carrying who marked it and why into `requested_by` and the audit row. No keyword guessing from commits; a later `rc` call without `--critical` clears the marker, `rc --no` still vetoes, and an unknown Play age still holds | no — the recorded marker IS the ask |
| CI cannot start (GitHub Actions billing) | `release` re-dispatches the SAME workflow on the machine the project declares (`ci.self_hosted`) — GitHub does not meter self-hosted runners, so Play internal testing is updated by the real signed AAB **and** the QA job notifies testers, both from that one run. With no machine declared the release is NOT delivered and says so. The next `release` REFUSES to allocate another version while that one is undelivered (it clears itself when **Play holds that versionCode**, whichever runner carried it, or when that run goes green) | only to change the billing settings — delivery does not need a human |
| a project with no tester channel | `devteam firebase <project> --app-id <id> --groups qa` declares it (the app id is Firebase Console → App Distribution; the registered package must equal `ci.package_name`), then `devteam ci <project> --write` renders the QA job. `doctor` WARNs while it is missing: without it the debug apk stays a workflow artifact and nobody is notified | no — one-time setup |

**Standing up the machine that carries it.** A self-hosted runner is only as
configured as its own `.env`: a fresh one copied from another project carries
the other project's identity and no Android SDK path, so the first release dies
in the build step with `SDK location not found` while `Set up job` and the
Gradle setup both print success (observed 2026-11-17 on the first run after a
runner was registered from a copy). `./config.sh` does not write `.env` — put
`ANDROID_HOME` and `ANDROID_SDK_ROOT` in `~/.devteam-runners/<app>/.env` (another
runner's `.env` is the template), then `./svc.sh stop && ./svc.sh start` so the
service re-reads it, and re-dispatch. It is machine config, never a code defect:
the repo needs no change, and the failed run's log says which step to look at.

A project with NO runner at all gets one the same way every other app did, and
the whole trip is three commands plus the declaration:

```bash
mkdir -p ~/.devteam-runners/<app> && rsync -a --exclude '_work' --exclude '.runner' \
    --exclude '.credentials*' --exclude '_diag' --exclude '.service' --exclude '.path' \
    ~/.devteam-runners/<another-app>/ ~/.devteam-runners/<app>/
printf 'ANDROID_HOME=%s\nANDROID_SDK_ROOT=%s\n' "$ANDROID_HOME" "$ANDROID_HOME" \
    > ~/.devteam-runners/<app>/.env
cd ~/.devteam-runners/<app> && ./config.sh --unattended --replace \
    --url https://github.com/<owner>/<repo> \
    --token "$(gh api -X POST repos/<owner>/<repo>/actions/runners/registration-token --jq .token)" \
    --name <app>-mac --labels self-hosted,macOS,ARM64,devteam --work _work \
  && ./svc.sh install && ./svc.sh start
devteam runner <app> --labels self-hosted,macOS,ARM64,devteam
devteam ci <app> --write          # the template carries the selector only when declared
```

The copy is only the runner BINARY: `.runner`/`.credentials*`/`.service`/`.path`
describe the other repo and make `./config.sh` answer "already configured", so
they must stay behind. `gh api repos/<owner>/<repo>/actions/runners` must say
`online` before the dispatch can land (observed 2026-11-17, ZenListKMP: the
whole trip took one run and unblocked a version that had been tagged but
undelivered for a day).

Nothing about a finished change needs a human in the loop; the human only enters
for a launch, and a launch is one of exactly two recorded asks: `devteam promote`
(one named version) or an app the owner armed with `devteam autopromote --on
--requested-by "<their words>"`, which promotes the newest release candidate
after CI has delivered it to `internal` — an explicit `rc --no` on that version
still vetoes it. Neither is raised by an agent, and CI never promotes. The human
also enters for a `risk: supervised` task, a missing direction, or a blocker.
Never leave a run paused with a dirty worktree: commit, push, then ask. A
differential that only exists on this disk is not work, it is a rumour.

**A command that writes inside a project must end with a commit on a pushed ref.**
That includes ad-hoc commands (asset regeneration, harness scaffolding, listing
edits), not just the release loop — they are the ones that used to leave tracked
files modified in the checkout with no commit behind them. A store upload must
describe a commit: `store-publish` refuses a dirty asset tree rather than putting
frames on Play that exist in no revision.

**Generated artefacts are deliverables, and a batch of work is not one release.**
A Stitch screen export (`docs/stitch/**`), a regenerated store asset, or a report
page is committed in the same turn it is produced — an ignored path in the commit
command is a failed commit, not a finished one; read back `git log` on the remote.
When a run builds a set of screens on one branch and deliberately does **not**
release it yet, every finished screen is still committed and pushed to
`dt/<task-id>`, and the report names that ref and its commit. "It is on the
branch, not on `main`" is a complete answer only when the branch is at origin and
the report says so; an unreleased branch is not an uncommitted one.

**Cross-repo changes land in dependency order.** A change that touches both this
repo and a project: (1) commit and push the team-general fix here, (2) regenerate
the project's CI from the template (`devteam ci <project> --write`), (3) release
the project. The project's `release.yml` is generated by the template, so landing
the project side first ships CI that no longer matches its generator — and the
next `ci --write` silently rewrites it.

6. **Cleanup is part of the run.** `devteam pick` and `record` prune
   automatically; `devteam worktree-prune <project>` is the manual form (dry run
   by default). A tree is removed when its work is safe **somewhere else**: its
   commits landed on `origin/main`, or (for an unfinished attempt) they were
   committed and pushed to `dt/<task-id>` first — the branch is kept, the tree
   goes. Uncommitted work is parked, never discarded; `--force` is the only way
   to drop it and is never implied. After a run, a repo should hold `main` +
   `.pipeline/scan` + `.pipeline/publish` worktrees only. A tree locked by a run
   (`worktree-start` locks it) is left alone while it looks live — locked and
   touched inside the settle window (`DEVTEAM_WORKTREE_SETTLE_MIN`, 30 min) — so
   a dead session is reclaimed by the next `pick`, not by the owner's memory.
7. **A worktree is never the record of anything.** Work is closed when `main`
   contains it or `origin` holds its branch. An unfinished attempt lives as a
   parked branch (`dt/<task-id>`, or `dt/parked/<task-id>-<sha>` when a re-run
   needs the name back), is listed by `devteam status` as `⏸ parked`, and is
   resumed by checking that branch out into a worktree — never by hoping a
   directory survived. `record --result blocked` before any owner ask: the ask
   names the branch.

## Two-reader flows — one UI, one API peer

A swap needs two readers, and a second emulator/browser is the expensive way to
get one. `devteam flow-peer <project> --with-reader <app-reader-id> --peer-email …`
seats the other reader through the real public API: it accepts, shares a number
for that offer, confirms the handover and confirms the return. Walk the app for
the reader on screen; the peer does the other side. Run it twice, swapping which
side is the app, to cover both UI positions:

```bash
python3 cli.py flow-peer BookSwapKMP --with-reader <app-user-id>         --peer-email peer@example.test --peer-password '…' --expect-completed
python3 cli.py flow-peer BookSwapKMP --with-reader <app-user-id>         --peer-email peer@example.test --peer-password '…' --create-offer         --exchange-mode TEMPORARY --duration-days 7 --expect-completed
```

It acts only on offers whose counterpart is `--with-reader`, refuses without a
credential or a filter, and logs every action under `.pipeline/runs/`. This is
the half that lets the accepted-offer loop be audited end to end; `ux-flow`
still walks the app's own three journeys.

### What a walk costs, and how it stays cheap

A walk reports its own bill (`cost:` in the summary, `model.cost` in
`result.json`). Three things keep it small, all from the environment:

| setting | default | what it does |
|---|---|---|
| models: Claude path (`VISION_LLM_PROVIDER=claude-sub`) | `~/agentconfig/claude-config/models.json` | role `vision_nav` picks the next control, role `vision` judges; `agentconfig.env` is never read for the model |
| models: HTTP path — `VISION_NAV_MODEL` / `VISION_JUDGE_MODEL` | `VISION_LLM_MODEL` | the same split for an OpenAI-compatible provider |
| `VISION_NAV_MODE` | `text-first` | a step whose controls are named is chosen from the screen's words; `look`, `done` and `stuck` are confirmed with the screenshot. `image` restores a picture every step |
| `VISION_NAV_IMAGE_WIDTH` / `VISION_JUDGE_IMAGE_WIDTH` | `540` / `0` | the picture the model gets is shrunk (0 = full size); the full PNG stays as evidence |
| `DEVTEAM_UX_REPLAY` (or `ux-flow --no-replay`) | on | a journey that reached its goal under a judge saves `ux_flows/<id>/path.json`; the next walk replays it by control label, and the model takes over only where the screen differs |

A replay that runs the whole path, over screens whose words match what the judge
last saw, carries that judgement (its findings stay open) and costs no call at
all. Different screens are judged again. Credentials are saved as the field
they fill, never as a value.

## Watching a nightly run — one session per app, and the way back to OpenCode

On its run day an app gets an orchestrator session that drives `devteam graph <App> --night`
(`docs/graph.md` → "The orchestrator"); on other days the graph runs alone and there is no
session. `devteam graph <App> --status` shows every step. An app whose profile says
`"runner": "session"` still gets the old written procedure.

The six nightly runs (launchd `com.devteam.nightly.<app>` → `scripts/nightly.sh
<App>`) pick their host from **one** variable, `LLM_BACKEND`, published by
agentconfig (`~/agentconfig/select.json` → `python3 ~/agentconfig/llmctl.py render`):

| `LLM_BACKEND` | `DEVTEAM_RC_MODE` | what you see |
|---|---|---|
| `claude-sub` | `session` (default) | each run is its own background Remote Control session, **`dev-team <App> <date>`**, in claude.ai/code and the Claude mobile app (owner, 2026-11-29: *"I would like a experience where I see a session of each workflow run in claude like i used to be in opencode"*) |
| `claude-sub` | `peer` | the old single shared session (`scripts/rc-server.sh`, `.pipeline/rc-peer.json`) — every app in one conversation |
| `claude-sub` | `0` | headless `claude -p`; nothing to watch |
| anything else | — | **OpenCode**: `opencode run --title "dev-team <App> <date>"`, a session per run in OpenCode, exactly as before Claude |

How the `session` mode behaves:
- started with `claude --bg --remote-control "<name>" -n "<name>"
  --permission-mode bypassPermissions "<prompt>"`; `logs/launchd.log` records the
  short id and the session URL (`=== session URL: … ===`).
- finished when the run touches `logs/rc-done-<App>-<date>.flag`, or the
  session's turn has ended (`claude agents --json` → `state: done`) for three
  polls; the 90-minute watchdog stops it. Then emulator teardown, autopromote,
  alarm and mail run as always.
- the session stays alive after the run so it can be read and steered from the
  phone; the **next** run of the same app stops it (the transcript stays).
- if the session cannot start, the night still runs headless and the log says
  `session start failed`.
- unattended by construction (verified under launchd 2026-11-29): bypass mode
  for tool approvals; `AskUserQuestion`, `EnterPlanMode` and `ExitPlanMode` are
  denied and an appended system note says nobody answers live, so owner
  decisions go through `asks`/`mail` instead of a prompt that waits all night.
- needs `"skipDangerousModePermissionPrompt": true` in `~/.claude/settings.json`
  (the one-time bypass-mode acceptance; set 2026-11-29) — without it `--bg`
  refuses bypass mode and every night falls back to headless.
- is started from `~/dev-team` (already trusted): a `--bg` session in an
  untrusted folder is refused with "Workspace not trusted", and launchd can
  start the script in `/`.
- the one step no agent can do: the first time a session is opened at
  claude.ai/code or in the app it may ask **"Sign in again to verify your
  device"** — tap Sign in, once per device.

**Switching back to OpenCode** (nothing in this repo changes):

```bash
# ~/agentconfig/select.json: "backend": "openai-compat"   (was "claude-sub")
python3 ~/agentconfig/llmctl.py render   # live-checks, rewrites agentconfig.env, publishes to launchd
launchctl getenv LLM_BACKEND         # must no longer print claude-sub
```

The next nightly takes the OpenCode branch (`OPENCODE_ORCHESTRATOR_*` model from
agentconfig) and you watch it in OpenCode as before. Optional tidy-up, only once
you are sure: `launchctl bootout gui/$(id -u)
~/Library/LaunchAgents/com.devteam.rc-server.plist` stops the shared
Remote Control session (it serves only `peer` mode). Coming back to Claude is
the same two commands with `"claude-sub"`.

## Done means

`verify` PASS (which includes the mandatory **ux-flow audit**: the change you
made was walked on this diff, the walk reached its goal, and it showed the
words the task declared — walks run against the real backend with the audit
account in `.pipeline/audit-account.json`) → `release` delivered (CI green, internal
testing updated) → `record` + `rc` + `alarm` printed → the run's
`autopromote --run` (the per-app provision and the owner's weekly rule) printed
its decision → worktrees pruned → the report quotes the
handover, the flags and the page URLs. Nothing sits uncommitted anywhere:
`devteam doctor <project>` prints no `uncommitted: WARN` line, and `status`
shows no `⏸ parked` attempt the report failed to mention.

NEXT: `devteam admit <project> --query "<the owner's words>" ... --law <Pn> --effect obeys`
— a request becomes work only there, tied to a clause. Refused? `docs/planning.md`.
