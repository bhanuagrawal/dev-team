# dev-team — working guidelines

This repo IS the pipeline. Every app on this machine is driven from here, by
whichever agent you are (OpenCode, Antigravity, headless). This page is the front
door — the detail lives in `docs/*.md`, one page per job, and each page ends with
the ONE next command. `devteam tools` is the index of what the team can do.

## Start here

**An issue, a wish or "run workflow" for an app is a graph run. That is the whole job.**

```bash
cd ~/dev-team
python3 cli.py graph <project> --request "<the owner's words, verbatim>"   # an issue or a wish
python3 cli.py graph <project>                                             # "run workflow": the plan's next task
python3 cli.py graph <project> --answer "<your decision>"                  # it asked you something
```

A run takes long, so the command comes back about every two minutes with what the run did: exit
code 6 means still working, and plain `graph <project>` follows it. **Each time, tell the owner in
one or two plain sentences what just happened**, then follow it again: a run is never a black box
(owner, 2026-12-26). `graph <project> --watch` shows it live in a terminal. You are the orchestrator: start it, answer it, report it (`docs/graph.md` → "The
orchestrator"). **Do not look for the cause, open the app's code to fix it, or make a branch**:
finding and fixing the cause is the coder's step inside the graph, and somebody else reviews it.
`release` and `worktree-start` refuse outside a run, and git refuses app code on `main`
(`team/doors.py`); only the owner's "do it by hand" lifts that, with their words in it.
(Started by the graph, with a prompt that names your one step? Do that step; this is for the
session above it.) A question ("why is search slow?") needs no run: read `origin/main`, answer, change nothing.
A change to this repo itself is not app work: make it here (law 6).

**The product law is declared, not remembered.** Every managed app has a
`PRODUCT.md` (mandatory unless the owner waives it in their words); `devteam law
<project>` shows it, `doctor` blocks without it, and `pick` refuses a queued task
that names no clause. A clause is one sentence plus, where the sentence needs it,
an indented **detail block** that spells out what it means on a screen — the
sentence is what a report quotes, the detail is what an implementation follows
(`devteam law <project> --show P16`). Never build work you cannot tie to a
clause — and never change a clause yourself: `devteam law <project> --amend Pn
--text "…" --detail "…" --requested-by "<owner words>"` is the owner's act, and
`--add Pn --text "…" --detail-file spec.md --requested-by "…"` declares a new one.

**Every app is a competitor unless the owner calls it a passion project**
(owner rule 2026-12-08). A parity app plans everything the top revenue-earning
apps in its category give, free at first, inside the allowed limit (features and
flows yes; names, artwork, text, content, code never), and builds the backend
they need on the reference backend's shape. `devteam strategy <project>` shows
the stance; `pick` rc=7 means only feature work is left while the plan still owes its parity rebuild (fixes keep shipping meanwhile) — re-plan
(`docs/planning.md` → "Every app is a competitor").

`devteam tools` is the index of every other verb, for reading and for repairs.

## The standing delegation — the team decides (owner, 2026-12-10)

*"Everything is your to decide, (dev team to decide) unless it leads to a
deduction of money from my accounts."*

- **Decide, do, then tell.** Product direction, PRODUCT.md clauses, goals,
  pricing, design, store listing, releases, promotion, accepting or dropping a
  request: the team decides, acts, and reports what it decided, why, and how to
  undo it. Where a verb asks for `--requested-by`, quote the sentence above and
  its date. Wherever another page says "the owner decides" or "ask the owner",
  this rule answers it.
- **Ask first only for money leaving the owner's accounts:** ads, paid APIs or
  cloud tiers, raising a billing or spending limit, any purchase.
- A step only a person can physically take (password, card, 2FA tap, a purchase
  test on their own phone) is still mailed — as that one step, not a decision.
- A decision is not a licence to skip a gate: verify, walks, law citations and
  the listing standard apply as before.

## The six laws

1. **Never edit project code on `main`.** Every task runs in
   `.pipeline/worktrees/<task-id>` on branch `dt/<task-id>`, cut from
   `origin/main`; the branch is pushed to origin at creation, so the tree is only
   a cache. `release` is what puts work on `main`.
2. **Read project code from the delivery ref, not the checkout.** `origin/main` is
   what CI ships; the checkout drifts (68 commits behind, twice producing a
   confident wrong answer). `devteam status` prints `DELIVERY:` on every run.
3. **Production is a verb — and only the owner's word makes it one.**
   `devteam promote <project> --version <v> --requested-by "<the owner's words>"
   --yes` launches one build. When the owner asks the team to do it every time,
   `devteam autopromote <project> --on --requested-by "<their words>"` records a
   per-app provision: the newest release candidate is promoted once CI has put
   it on the internal track, and an explicit `rc --no` on that version vetoes it.
   The owner's third ask is the team-wide weekly rule (2026-11-24): *"on every
   workflow run, check since when we promote a release candidate to prod, if its
   been more than 7 days, also promote to prod"* — recorded in
   `config/promote.json`, executed by the same `autopromote --run` the nightly
   already calls, for every app whether or not it was armed. Its age is read
   LIVE from Google Play (production track + the listing's own "Updated on"
   line) — **never from `state.json` or any cache** — and an unknown age holds
   rather than guesses. Never by `release`, `record`, `loop` or CI, and never
   raised by an agent without one of those recorded asks.
4. **Nothing remains uncommitted, ever.** Every change ends in a commit on a
   pushed ref before your turn ends. "Clean tree" is not the test — **"does this
   exist anywhere but this disk"** is. Work you did not write (the owner's WIP) is
   reported, never committed on their behalf.
5. **Nothing ships unwalked — the change you made runs on a device first.**
   Owner rule 2026-11-20: *"jo banaya hai usko emulator pe test karo, fir
   release"*, narrowed on 2026-11-21: *"wo ux flow run wala rule hata do … current
   change jo kiya hai wo emulator pe run karne wala laga do"*. `verify` and
   `release` refuse a code change with no walk newer than the file you changed,
   and a walk that stopped at a wall. They do **not** require every journey in
   `docs/ux-flows.json` to be re-walked on every build: the walk that watched the
   change is the evidence, and a journey last walked on an older build is
   information, not a refusal. A walk is not tied to a commit id (a rebase
   rewrites every sha without changing a pixel), but it is recorded with the
   tree's `HEAD` so the handover names the build a person opened. **The walk
   runs against the real backend the app ships with** (owner, 2026-11-21: *"drop
   the mock server and use the real server and the test accounts"*), signing in
   with the audit account from `.pipeline/audit-account.json` (gitignored;
   `DEVTEAM_AUDIT_EMAIL` / `DEVTEAM_AUDIT_PASSWORD` win) — never a frozen
   fixture. A fixture in a spelling or a shape production never sends is a
   fixture that hides the bug, and the progress card was "verified" against one
   that answered a completed task with no plan.
   A diff that changes how the app searches, locates a reader, or reads its own
   profile is a diff that gets opened on a phone before it gets a version code.
   **And the walk has to show the change**: the task names, in `walk.observables`,
   words that can only be on screen if this diff runs (and may pin the journey in
   `walk.flows`). The walk records every step's on-screen text from the
   accessibility tree, so `verify` matches the claim against what the walk saw —
   a green walk that never reached the change is refused, which is how "no
   message visible on app until feed arrived" (2026-11-21) gets caught next time:
   a `search` walk passed while the progress card was never on screen, because
   search submits over REST and only the feed's turn goes through A2A.
   Full text: `docs/guarantees.md` item 8.
   **Amended by the owner 2026-12-01** (*"Go for everything you have proposed"*,
   after an app shipped 54 releases with a signature pad and a camera that did
   not work): the changed screen is not enough. Every app declares 1-3 **core
   journeys** — the job a user installs it for — in `docs/ux-flows.json`
   (`"core": true`) with `expect` checks read from the device (ink on the first
   stroke, a new file in the app's storage, words on screen), and **every build
   that can reach a user re-walks them** (`verify` core gate). A core walk is
   granted no permission in advance. Until an app's core journeys have passed
   once, `pick` returns rc=6 and builds only the fixes `devteam checkup` queued.
   An agent may not record a milestone done, call a release candidate, or
   auto-promote while they are unproven on that build — "done" means the job was
   done on a phone, never "the file exists". The owner's own word is not held.
   A usage check rides on it (`config/usage.json`): 8 weeks in production below 20
   weekly users opens no new feature milestone and asks the owner continue /
   rebuild / drop — the 2026-11-29 "never run out of work" rule stops there. A
   new app writes `docs/CONCEPT.md` (who uses it, the job, who pays, why switch,
   when we stop) before it is built, and `devteam digest` mails the owner every
   app's core job, users and shipped work once a week.
6. **Commit every artefact, and say which ref holds it.** Code is not the only
   thing a run produces; the rent is paid per artefact, in the same turn:
   - a finished task on a worktree branch → commit **and push** `dt/<task-id>`
     even when it is not released. *Unreleased is not uncommitted.* The report
     names the ref (`main` or `dt/<task-id>`) and its commit: "done" on a branch
     nobody pushed is a rumour.
   - a generated design spec, screen export, store asset, listing copy or report
     page → commit it in the project (`docs/stitch/**`, `distribution/**`,
     `docs/**`). A generated artefact that exists only on disk is not a
     deliverable, and an ignored path is not an excuse.
   - work you are abandoning, or a tree you are about to prune → commit and push
     it to its branch first; never delete the only copy.
   - a fix, rule, gate or pipeline change in this repo → commit, **merge into
     `main` and push** in the same turn (owner, 2026-12-10: *"any fix that is
     done should get merged"*). No asking and no waiting on a branch; this
     overrides a session's default of never pushing `main`, for this repo only
     (app code still ships through `release`). Made in a worktree (isolation)?
     Merge from the main checkout, then check the fix works there.
     `devteam doctor` prints `team-merged: WARN` for every branch left behind.
   A command that writes into a project is not finished when it prints; it is
   finished when `git log` on the remote shows the commit. A dirty worktree, or a
   branch that is not at origin, is a failed run even when the code is "done".

## Pages — read the one the command names

| page | read it when | loader |
|---|---|---|
| `docs/loop.md` | running work: the commands, what lands where, cleanup, "done" | `devteam tools` / `status` |
| `docs/graph.md` | running a task, a request or a new app in an order code owns, and what the orchestrator does around it | `devteam graph` |
| `docs/planning.md` | choosing work: the plan's shape, its gate, and the product law | `devteam tree` / `doctor` / `law` |
| `docs/store.md` | anything the Play listing shows | `storefront-build` / `store-publish` refusal |
| `docs/guarantees.md` | a gate refused, or you are fixing the team itself | `devteam verify` refusal / `doctor` |
| `docs/new-app.md` | starting an app from an idea | `devteam onboard` / `skills/new-project` |
| `docs/mail.md` | a decision needs the owner, or setting up their email | `devteam mail` / `doctor mail: WARN` |

A page no command names is a page nobody reads: `devteam doctor` blocks an orphan
page or a dead link, so the map above cannot rot.

## Where things live

| what | where |
|---|---|
| team code | `~/dev-team/{cli.py,team/,skills/,prompts/,config/,docs/}` |
| canonical CI | `team/templates/ci-release.yml` (project copies are generated) |
| project state | `<project>/.pipeline/{profile,state}.json` — never hand-edited |
| task specs | `<project>/.pipeline/tasks/<id>.json` |
| run logs · handover copy | `<project>/.pipeline/runs/` · `<date>-handover-v<version>.md` |
| store scene spec | `<project>/docs/storefront.json` |
| rendered scenes | `<project>/.pipeline/storefront_scenes/` |
| owner email (recipient + OAuth client) | `config/mail.local.json` (0600, gitignored; the OAuth refresh token in the Keychain) |
| report page (all apps) | `~/dev-team/site/` — `devteam site` builds, `--serve` serves |

## Done means

The app's core journeys pass on the build (`status` prints `core: ✅`) →
`verify` PASS → `release` delivered → `record` + `rc` printed → the run's
`autopromote --run` (per-app provision + the weekly rule, decided from live Play
data) printed its decision → `alarm` printed → the project's checkout caught up
(`record` and `alarm` print `checkout: …`; owner, 2026-12-25 — fast-forward only,
and a `NOT updated` line goes in the report with its reason) → worktrees pruned → the report
quotes the handover and the page URLs. No `uncommitted: WARN` from `doctor`, no
`⏸ parked` attempt the report forgot.
