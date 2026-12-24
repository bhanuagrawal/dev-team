# The graph: one run where the author does not mark its own work

Loaded by: `devteam graph` · `devteam tools`.
On trial since 2026-12-24 (owner: *"the reviewers and the coding agent should be
different because they are biased"*, *"Start with the graph"*). The nightlies do
not use it yet; `docs/loop.md` is still the normal run.

```bash
devteam graph <project>                        # start, or continue where it stopped
devteam graph <project> --stop-before release  # everything except shipping
devteam graph <project> --task-spec <id>       # this task, no planning
devteam graph <project> --status               # each step, its result, what is next
devteam graph <project> --answer "<text>"      # answer its question ("stop" ends it)
devteam graph --diagram                        # the picture, drawn from the code
```

## Who does what

| step | done by | on failure |
|---|---|---|
| preflight | code asks every AI for one word | a dead one is skipped; all dead = nothing starts |
| plan, pick, worktree | the existing verbs; one planner call | the previous queue stands |
| acceptance | the reviewer's AI, from the task and the law, **before any code** | one correction, then another AI |
| develop | the coding AI, a full session in the worktree | another AI takes over if it did nothing |
| gates | `verify --skip-walks` | back to develop |
| review | a fresh session that sees the diff and never the author's reasoning | `fix` goes back, `block` asks a person |
| walk | `ux-flow`, judged by the reviewer's AI where it can see pictures | back to develop; a broken phone stops the run |
| verify, release, record | the existing verbs, unchanged | back to develop, or `failed` |

The release-candidate call belongs to the coder, who made the change (owner,
2026-10-24). A yes is held back only by an objection from somebody else: no `ship`, a
finding above low, a review by the coder's own vendor, or a change nobody saw on a phone.

## The yes/no decisions (code asks; the rule is recorded)

| question | yes when | then |
|---|---|---|
| start: run today? | started by hand, or it is the app's run day (every 3 days) | no: only the production question; retired: nothing |
| blockers: is the project healthy? | `doctor` runs, and `asks` lists items a machine can do | a 20-minute shell session; the rest is listed |
| market: research the rivals? | the app competes and the research is over 30 days old | `competition` |
| milestone: is it finished? | none is open, or one that waited for user numbers is due to be judged | plan, which opens the next one and mails you |
| planning: plan at all? | the last run failed or noticed another problem, nothing ready is queued, somebody outside the team changed main, the research is new, or the plan is over 7 days old. Your own request at the head: no | plan; otherwise straight to pick |
| screens: look at the app first? | planning, and a screen's look or behaviour changed | `ux-audit`, then plan |
| data: what can the planner read? | always collected before a plan | Google Analytics, crash data, reviews, installs, rivals, market, screens, commits; a source not connected is named and never blocks |
| pick: check-up first? | the core journeys never passed on a phone | `checkup`, once, then pick again |
| pick: plan after all? | nothing can be built, or the parity plan is owed | plan, then pick again |
| pick: a person needed? | only supervised work is left | asks you; unattended: no work |
| look: design first? | a screen changes and its design is not answered | a design session, then the acceptance test |
| rules: does the task name a product rule? | it names clauses `PRODUCT.md` has | build it; no: blocked, also for a task you name by hand |
| obeys: does the change keep every rule? | the reviewer judged each clause by name and none is broken | go on; no: back to the coder with the rule |
| moved: did main change meanwhile? | main gained commits since the task began | rebase, then the walk |
| release: repair the delivery? | pushed, the build went red, and it is not a bill | plan again, at most twice |
| assets: update the Play pictures? | a build shipped and `storefront-scenes --refresh` says due | `store-publish` |
| production: promote? | a release candidate exists and production is over 7 days old, the fix is marked critical, or the app is armed | `autopromote --run --yes` |

The 7-day plan age is `plan_max_age_days` in `config/graph.json`. The usage rule (too few
weekly users: no new milestone, ask the owner) is held by the plan gate itself.
The production question is asked after every run, shipped or not. A failure in these
last steps is listed as "still open"; it never turns a shipped build into a failed one.
The reviewer marks a bugfix critical; code only listens when the build is a candidate.

## What code holds, so no prompt has to

- The order is the `EDGES` table in `team/graph.py`. The limits are `max_tries` in
  `config/graph.json`: two fixes per kind of failure, four in all.
- After every coding session the walk fields and the journeys it is judged on are
  put back as the acceptance step wrote them. A coder who thinks the test is wrong
  may dispute it once; the second time a person is asked.
- The coder writes no tests. Unit and UI tests it adds or edits are undone after its
  session; it may only delete one that no longer compiles. Proof is the phone walk.
- The coder starts lean (shell and file tools, no skills or connectors: 10k tokens at
  the first turn instead of 47k), and `run.log` prints the tokens of every AI step.
- A look too close to another app's, which would refuse any screen change, is told to
  the coder and the reviewer before the first line of code.
- An unreadable verdict is a dead tool, never a `ship`.
- State is saved after each step (`.pipeline/graph/`). A run that stops pushes its
  work to `dt/<task-id>`, and the same command continues at the step that stopped.
  A release that was already pushed is waited for, never pushed again.
- Exit codes: 0 shipped (or stopped where asked) · 1 failed · 2 no work · 3 waiting
  for a person · 4 blocked · 5 a tool is down, run it again.

## Limits

Phone tasks only: a task that also names a browser client is refused. The reviewer
reads the diff with 20 lines around each change, not the whole project.
Browser chores from `asks`, a first set of store pictures and a listing below the standard
are listed as still open, not done here. Owner mail and the digest stay with the nightly.

NEXT: `devteam graph <project> --stop-before release`
