# The graph: one run where the author does not mark its own work

Loaded by: `devteam graph` · `devteam tools`.
Since 2026-12-24 (owner: *"the reviewers and the coding agent should be different because
they are biased"*, *"Start with the graph"*). Every app's nightly uses it since 2026-12-25
(*"Move them now"*). `"runner": "session"` in an app's `.pipeline/profile.json` brings back its
old night (`docs/loop.md`).

```bash
devteam graph <project>                        # start, or continue where it stopped
devteam graph <project> --stop-before release  # everything except shipping
devteam graph <project> --request "<words>"    # the owner asked for this: judge it, build it first
devteam graph new --idea "<words>"             # an app that does not exist yet
devteam graph <project> --task-spec <id>       # this task, no planning
devteam graph <project> --status               # each step, its result, what is next
devteam graph <project> --watch                # the run live, until it stops; only looks
devteam graph <project> --answer "<text>"      # answer its question ("stop" ends it)
devteam graph --diagram                        # the picture, drawn from the code
```

## The map: every step, opened

`devteam graph --map` prints every component, its steps and what is **missing**;
`devteam graph --map <step>` prints one step: its parts in order, who does each, the data
it reads and writes, and where each result leads. Read the step's map before you answer
its question or repair it. The text is `config/graph-map.json`; the order comes from the
code, and `tests/test_graph_map.py` fails when the two disagree, so a new step, route or
command is mapped in the same commit. When you build something listed under `missing`,
delete its row. `python3 -m team.graph_map > page.html` draws the whole map.

## One main graph, graphs inside it

The main graph has eleven components (`GROUPS` in `team/graph.py`): new, begin, health, planner,
picker, build, prove, deliver, store, launch, close. Each is a graph of its own, except close,
which is one step. All share one state and one saved position, so a run that stops continues at
the step it was on, however deep.

**A component does not know what comes after it** (owner, 2026-12-25). It is entered only at its
one or two doors and left only with a named outcome: `ok`, `fix`, `stop` and a few more. Inside a
component, `EDGES` says where each result goes, and `">fix"` leaves it with `fix`. The main graph
decides what an outcome opens: `EXITS`. The doors are worked out from `EXITS`, never listed. Each
component's question has only its own ways back (`ASKS`). `tests/test_graph.py` fails on an
outcome, a door or a route nothing uses. A run waits by step name, so never rename or remove a
step while a run is stopped at it.

**A question inside an inner graph.** The step pauses there. LangGraph carries the question
up to whoever started the main graph; no inner graph talks to the owner. `--answer` goes back
down to the step that asked, and nothing before it runs again. A new node that is itself
complex becomes a graph by getting its own entry in `GROUPS`; its questions need nothing extra.

**Where this is going (owner, 2026-12-25): one graph to run, no other commands.** Every
command goes. `commands` in `config/graph-map.json` names the step that takes over each one
(`devteam graph --map <step>` prints it), and a test fails when a command has no destination.
The planner graph is done: its steps call `team/planner.py` directly through `Ops.call`, which
keeps the output in the run's log. When you touch another step, do the same; delete the
command once nothing calls it, the nightly included. Add no new command.

`kind` in the map: **graph** repeats or waits, **chain** is a fixed order.

## The orchestrator

Whoever drives the graph: Claude, OpenCode, Antigravity, or a person. Owner, 2026-12-25:
*"Orchestrator takes call until some unblock is required"*; *"ask human is basically asking
orchestrator, orchestrator may or may not choose to involve human."*

The graph has one place that asks (`ask`, and `confirm` for a new app), and it asks the
orchestrator. Its job:

1. **Start the right one, in the owner's own words.** A new app: `new --idea`. Something
   they want in an app: `--request`. Otherwise plain `graph <project>`.
2. **Answer the question** (exit code 3) with `--answer`: look for the real cause first, then
   decide it yourself. A blocked coder, a reviewer's objection and a step that is out of tries
   all ask. A question names its answers; three work everywhere or where it says so: `stop`
   drops the task, `owner: <the one thing>` is for money, a password or code, a legal tick or a
   hand on their own phone, and `retry` does the step again. The product rules stand: change
   the work, never the rule.
3. **Unblock.** Do the browser work a run lists as "still open" and prove it with
   `devteam connections <project>`.
4. **Run it again** on exit code 5, and on 6: a session's command follows the run for two
   minutes at a time (`team/night.py`), and 6 means it is still working. It continues at the step that stopped.
   **Between two calls, say in one or two plain sentences what just happened** (owner, 2026-12-26:
   *"so that I can also not in a black box"*). The command prints it: each step, each command the
   coding AI runs, each tap of a walk (`team/watch.py`).
5. **Report** the outcome, the version, what was decided and how to undo it.

It never debugs an app instead of starting a run, skips, repeats or reorders a step, edits code beside a run, or calls `release` or
`promote` itself. If a step is wrong, the step is fixed in `team/graph.py`.

**Looking back** (`team/learn.py`, the component before the close). Every run that executed ends by
asking the orchestrator: how did it do, and does something need to change? It says smooth or rough, and what
took longest; most runs need nothing. The orchestrator reads the log, decides itself, and only involves the
owner (`owner:`) in extreme cases, answering `nothing`, `team`, `app` or `owner` with the reason. Capped at
`max_tries.learn` (1) reflection/pipeline-fix cycle per run and `max_tries.learn_fixes` (2) fix rounds inside it.
For `team` the graph's coder changes this repository in a copy, every test runs,
a fresh reviewer session reviews it, and it is live from the next run (owner, 2026-12-26: *"let
pipeline fixes go live by themselves"*). A change to a lock, a limit or an existing test, or
one that checks less, is kept on its branch until the owner says yes.

**At night** `scripts/nightly.sh` opens an orchestrator session on the app's run day, or when a
run stopped half way, in whichever tool is set (Claude, OpenCode, Antigravity). It drives
`devteam graph <app> --night` (`team/night.py`): the run is a process of its own, and the command
follows it for up to nine minutes at a time. Exit code 6 means still working: same command again.
It ends the report when the command ends with 0, 1, 2 or 4; on 5 it runs it once more, unless
tonight's time is used up. After `night_minutes` (`config/graph.json`) no long step is started, so
the next app gets its turn; a release already begun is followed to its end.

On any other day no AI is started: `--unattended` does only production, the alarm and the mail.
The same command ends a night whose session died or left a question open. Then nobody drives, and
an AI that is not the coder answers questions about the work, twice a run at most.

## A new app (`team/newapp.py`)

| step | done by | code goes on only when |
|---|---|---|
| idea | AI turns one sentence into name, package id, job, search terms | the name, package id and repository are free |
| rivals | code, live from Google Play | at least 5 real apps; else other terms, once |
| concept | AI: concept card, product rules, core journey, feature list | all five questions answered, 3 rules, a journey that starts as a new user, features traced to rivals |
| confirm | the orchestrator: yes, stop, or what to change | yes. Nothing exists outside this machine before it |
| scaffold | AI, from the official template | it has the agreed shape and compiles |
| designs | AI, in Stitch | every place a journey visits has its exported screen |
| repo, sign | code | private repository, random key, backup verified, secrets before the first push |
| services | AI: Firebase, analytics, crash reports | measured; what needs a browser is handed on |
| server? backend | AI, only when the core job needs one | a public https address answers |
| firstbuild | code tags v1.0.0 | GitHub's own build is green |
| connect | code | every connection is counted; the open ones are listed |

Then the app's first regular run starts. "Passion project" counts only when the owner says
it. A step already finished is not done twice.

## Who does what

| step | done by | on failure |
|---|---|---|
| preflight | code asks every AI for one word | a dead one is skipped; all dead = nothing starts |
| data, think, judge, save | `team/planner.py`; one planner call, one correction | the previous queue stands |
| pick | `team/picker.py`: the first task that can be built, plus the ones the plan joined to it | the run stops and says why |
| worktree | `work.worktree`: a fresh tree of main, and one of the app's server when the profile names it | the run stops and says why |
| acceptance | the reviewer's AI, from the task and the law, **before any code** | one correction, then another AI |
| develop | the coding AI, a full session in the worktree | another AI takes over if it did nothing |
| gates | `work.gates`: every gate but the walks, and the server's own check. An app with a store-picture scene test also has its unit test sources compiled | back to develop |
| review | a fresh session that sees the diff and never the author's reasoning | `fix` goes back, `block` asks the orchestrator |
| walk | `work.walk`: the phone, judged by the reviewer's AI where it can see pictures, and the website in a browser | back to develop; a broken phone or browser stops the run |
| verify | `work.gates` with the walks: the full check, recorded with the exact tree | back to develop |
| release | `team/release.py`: refuse, then version, main, wait for GitHub | verify once more, or `failed` |
| finish | `team/ledger.py`: the run's row, what shipped, the handover | the run stops |

The release-candidate call belongs to the coder, who made the change (owner,
2026-10-24). A yes is held back only by an objection from somebody else: no `ship`, a
finding above low, or a change nobody saw on a phone.

After the build, `team/store_page.py` and `team/launch.py` do the work, and `wrapup` leaves the
report in `.pipeline/runs/<date>-report-<run>.md` and mails it: the handover, what is still open,
what was decided for the owner, and the way the run went.

## The yes/no decisions (code asks; the rule is recorded)

| question | yes when | then |
|---|---|---|
| preflight: did the owner ask for something? | `--request` | the reviewer's AI says what it is, `admit` queues it first; one that breaks a rule stops with that rule |
| start: run today? | started by hand, or it is the app's run day (every 3 days) | no: only the production question; retired: nothing |
| blockers: is the project healthy? | `doctor` runs, and `asks` lists items a machine can do | a 20-minute shell session; the rest is listed |
| market: research the rivals? | the app competes and the research is over 30 days old | `competition` |
| milestone: is it finished? | none is open, or one that waited for user numbers is due to be judged | plan, which opens the next one and mails you |
| trouble: did something go wrong? | phones crash or freeze, the release build is red, a screen is broken, Play rejected the app, or a finished goal is unproven, and the last plan did not know it | plan, whatever its age |
| planning: plan at all? | the last run failed or noticed another problem, nothing ready is queued, somebody outside the team changed main, the research is new, or the plan is over 7 days old. Your own request at the head: no | plan; otherwise straight to pick |
| screens: look at the app first? | planning, and a screen's look or behaviour changed | `ux-audit`, then plan |
| data: what can the planner read? | always collected before a plan | Google Analytics, crash data, reviews, installs, rivals, market, screens, commits; a source not connected is named and never blocks; one that needed only a setting is connected first |
| pick: check-up first? | the core journeys never passed on a phone | `checkup`, once, then pick again |
| pick: plan after all? | nothing can be built, or the parity plan is owed | plan, then pick again |
| pick: a person needed? | only supervised work is left | asks the orchestrator; unattended: no work |
| look: design first? | a screen changes and its design is not answered | a design session, then the acceptance test |
| rules: does the task name a product rule? | it names clauses `PRODUCT.md` has | build it; no: blocked, also for a task you name by hand |
| live: did the server change? | its copy differs from its main, or a deploy is still owed | `deploy`: database files wait for a hand, then main, then live, then ask the live server; no: go on |
| obeys: does the change keep every rule? | the reviewer judged each clause by name and none is broken | go on; no: back to the coder with the rule |
| moved: did main change meanwhile? | main gained commits since the task began | rebase, then the walk |
| release: repair the delivery? | pushed, the build went red, and it is not a bill | plan again, at most twice |
| assets: update the Play pictures? | a build shipped and a drawn picture visibly changed, at most every 30 days | upload, then read back |
| assets: was the page ever written? | main lacks the scenes, the direction or the order. Yes: go on | no: the coder writes it, code renders every screen, the reviewer orders them; once per run |
| look over: may the first pictures go up? | an AI that can see refuses none | upload; no: listed, with the reason |
| production: promote? | a release candidate exists and production is over 7 days old, the fix is marked critical, or the app is armed | `team/autopromote.py` sends it |
| launched: is it live, and well? | the public Play page shows the version; then 3 days without a crash alarm | written down once. Not live after 3 days: asks the orchestrator to look in Play Console. Rejected or crashing, and no plan knows it: one more run at once |

The 7-day plan age is `plan_max_age_days` in `config/graph.json`. The usage rule (too few
weekly users: no new milestone, ask the owner) is held by the plan gate itself.
The production question is asked after every run, shipped or not. A failure in these
last steps is listed as "still open"; it never turns a shipped build into a failed one.
The reviewer marks a bugfix critical; code only listens when the build is a candidate.

## What code holds, so no prompt has to

- The order is the tables `EDGES`, `ASKS` and `EXITS` in `team/graph.py`. The limits are `max_tries` in
  `config/graph.json`: two fixes per kind of failure, four in all.
- **The server** (`team/server.py`) is a second tree at `<worktree>/.server`, on the same branch
  name in its own repository. It goes live before the phone is walked, because the walk uses the
  real one, so a change may only add: installed versions keep calling it. The profile's `backend`
  names `repo`, `deploy`, `check` and `cloud_project`. A deploy runs from a clean copy of the
  server's main (`.pipeline/server-main`), never from the owner's checkout. Its `check` refuses
  only failures main does not have. Unfinished work stays pushed on `dt/<task>` there.
- **A website of the app** is walked when the task names it or the change touched it. The coder
  writes the way there (`web.steps` on the exam's journey); the words that must appear are the
  exam's. A client neither a phone nor a browser here can open is refused before any work.
- A joined task is carried whole (`closes` on the spec): its problem, rules, clients, libraries and
  `done_when` reach the exam, the coder and the reviewer, and the exam must show each one on
  screen. One without a rule, not buildable now, or for other clients is left in the queue.
- After every coding session the walk fields and the journeys it is judged on are
  put back as the acceptance step wrote them. A coder who thinks the test is wrong
  may dispute it once; the second time the orchestrator is asked.
- The coder writes no tests. Unit and UI tests it adds or edits are undone after its
  session; it may only delete one that no longer compiles. Proof is the phone walk.
- Every AI runs through its own command (`claude -p`, `agy -p`, `opencode run`), never an SDK.
  A reviewer, tester or planner only answers: it has no tools at all. A coder has a shell, the
  files of its tree and the team's own tools; the owner's skills, connectors and browser are kept
  out (10k tokens at the first turn instead of 47k).
- The team's tools are in `team/tools.py`, served over MCP: `rules`, `compile`, `check`, the design
  ones, and one of `finish`, `ask` or `dispute` to end. `JOBS` there says which job gets which.
- An orchestrator's answer goes back into the conversation that asked. A fix round starts a new,
  short one. `run.log` prints the real tokens of every AI step.
- A look too close to another app's, which would refuse any screen change, is told to
  the coder and the reviewer before the first line of code.
- An unreadable verdict is a dead tool, never a `ship`.
- State is saved after each step (`.pipeline/graph/`). A run that stops pushes its
  work to `dt/<task-id>`, and the same command continues at the step that stopped.
  A release that was already pushed is waited for, never pushed again.
- Exit codes: 0 shipped (or stopped where asked) · 1 failed · 2 no work · 3 a question
  for the orchestrator · 4 blocked · 5 a tool is down, run it again.

## Limits

The reviewer reads the diff with 20 lines around each change, not the whole project. An iOS
task is refused. Browser chores from `asks` are listed as still open, not done here.

NEXT: `devteam graph <project> --stop-before release`
