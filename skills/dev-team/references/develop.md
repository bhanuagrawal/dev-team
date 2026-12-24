# Develop — the only instruction a coding agent gets

Loaded by: `worktree-start` (its `DEVELOP_SKILL=` line) · `pick` (`develop_skill`) ·
`references/nightly-run.md` step 6.

There is no prompt and no template. Two things define this task: the spec file
(`TASK_SPEC`) and this page. Everything else is a gate, and the gates are code.

## Where you are

You are in a throwaway tree at `WORKTREE_PATH`, cut from `origin/main` on branch
`dt/<task-id>`. Nothing you do here is the record: `devteam release` is what puts
work on `main`, and `origin/dt/<task-id>` is where an unfinished attempt is parked.

Work **in that tree** for everything — edits, `git`, greps, builds, relative paths.
The project checkout is the owner's and is not yours, even when it is the same app.

## What you are building

Read `TASK_SPEC` first. It is data, not advice:

- `problem`, `done_when`, `user_sees`, `not_in_scope` — what this task is for and
  where it stops. `done_when` is the acceptance bar; nothing else widens scope.
- `surface.targets` — where to look first.
- `context.goal` — the milestone and its outcome. Serve it with a smaller change
  rather than a bigger one that also "helps".
- `context.conventions` — files to read before writing code (style law, project
  idioms, architecture). A path marked `SKIP: not found` does not exist; do not
  hunt for it.
- `docs/DESIGN_DIRECTION.md` (when the project has one) — the app's art direction and the
  authority for every visual choice: palette, typefaces, signature move, what it must NOT look
  like. Where it differs from `docs/DESIGN.md` or a Stitch screen, the direction wins and the
  design doc is updated in the same change. Never fall back to a neon-on-dark, mono-caps,
  pill-badge default. `devteam design-direction <project>` lists what still reads as stock.
- `docs/design-system/` (when exported) — the app's local tokens and component catalogue.
  Stitch stays the design authority for anything that changes how a screen LOOKS. A change that
  only re-composes existing components (design answer `local_system`) is built from the catalogue
  with no Stitch call; no hard-coded colours/fonts, no raw Material widgets. A diff that changes the
  design module or the art direction re-exports it: `devteam design-system <project> --export --worktree <tree>`.
- `context.build.compile` — the command that must be green when you finish.
- `context.design` — whether this task needs a design answer, which Stitch screen
  already covers the surface, and how to get one if it does not. UI written with
  no recorded answer is refused by the gate.
- `context.journeys` — the user flows that must still work afterwards.

Match the nearest existing feature: state holder, DI, navigation, error handling,
design tokens. Copy the project's idiom; do not introduce a second one.

## Hard rules

1. **Do not commit, do not push, do not bump a version.** Leave the work
   uncommitted in the tree; the pipeline commits after its own gates pass.
2. **Never change a pin, wrapper, SDK level or plugin to work around a problem
   that only exists in your local environment.** A missing build cache is not a
   reason to move the project. Report it instead.
3. **Retire what you replace.** A screen or route this task replaces is removed in
   the same change; leaving the old surface alive beside the new one is an
   incomplete task, not a cautious one.
4. **A mockup's copy is not data.** Numbers, ranks, badges and names in a design
   are placeholders: render values the app actually holds, or drop the element.
   An invented statistic shipped as if it were recorded is a truth defect.
5. **Never stop an emulator you did not start.** If you need one, start it through
   `with-emulator <avd> -- <command...>` (teardown is guaranteed by an EXIT trap);
   if you start one by hand, stop it before you finish.
6. **Do not widen the diff.** No drive-by reformatting, no unrelated renames, no
   "while I was here" refactors. The reviewer reads the diff, not your intent.
7. **A browser/desktop client task reads `skills/js-client/SKILL.md` first.** Its
   rules live in a headless `StateStore` (never a ViewModel), it talks only to the
   app's real backend (no PostgREST, no fixtures), and its surfaces are Stitch
   `DESKTOP` exports, not a stretched phone layout.
8. **No unit tests, no UI tests** (retired by the owner, 2026-11-10; said again
   2026-12-24: a test written by the author of the code only agrees with the author).
   Do not write, edit or run them. Delete an old one only when a signature you
   changed stops it compiling, and say so; one that merely expects the old text stays. The proof is the walk on a phone.

## Done

- `context.build.compile` runs green, in this tree.
- Every journey in `context.journeys` can still be walked on this change.
- **The task spec says what the walk had to SEE.** Fill `walk.observables` with
  the words that can only be on screen if this change runs (a row's label, the
  sentence it added, the heading it must draw) and, when one journey opens it,
  `walk.flows` with that journey's id. `ux-flow` records every step's on-screen
  text and `verify` refuses a walk that never showed them — a green walk over a
  journey that does not touch this code is not evidence (2026-11-21: a `search`
  walk passed while the progress card was never on screen). Walks run against
  the real backend and sign in with the audit account in
  `.pipeline/audit-account.json` (gitignored; `DEVTEAM_AUDIT_EMAIL` /
  `DEVTEAM_AUDIT_PASSWORD` win); there is no fixture backend to walk against.
- **Every client in the spec's `platforms` is walked.** The emulator walk speaks
  only for the phone's files. For a browser client: the journey lists it in
  `platforms` and declares `web.steps` (`signin`, `click`, `fill`, `wait`) and
  `web.done_when`; run `devteam web-walk <project> --worktree <tree> --flow <id>`
  and fill `walk.web_observables` when the page's words differ from the phone's.
  A client the spec leaves out that the cited clause binds is owed — `admit`
  already queued its counterpart; do not build it in this run.
- For a UI task: the change matches the exported screen in
  `docs/stitch/screens/<id>/` (layout, type, spacing, imagery), not a token
  description of it.
- For a web client task: `./scripts/web-check.sh` is green (tokens in sync, law
  tests, `tsc --noEmit`, `vite build`) and the changed components match
  `docs/stitch/screens/web-*/`.
- Then stop. `devteam verify` decides — run it, read the refusal, fix it, up to
  two iterations.

## Stuck

If the task cannot be done — a missing design answer, a credential, a device that
will not boot, a contradiction in the spec — write `PIPELINE_BLOCKER.md` in the
tree root with the single question a human must answer, and stop without guessing.
A blocker is a valid outcome; an invented workaround is not.

## Report

When you finish, say what changed and what you could not do. Files touched, the
verify result, anything the owner has to know. A few lines, no essay.

NEXT: `devteam verify <project> --worktree <WORKTREE_PATH> --task-spec <TASK_SPEC>`
