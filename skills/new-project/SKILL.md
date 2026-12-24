---
name: new-project
description: >
  Delegated skill for the DEV-TEAM orchestrator's CREATE mode: go from a
  plain-language app idea to a repo, a signing key, wired secrets, a release
  workflow, and a first build on Play Console INTERNAL TESTING — then a
  nightly loop. Kotlin Multiplatform (Compose Multiplatform), Android-first;
  iOS is deliberately deferred. The agent does everything; the user is asked
  ONLY what genuinely requires a human.
---

# Create-Agent: idea → internal-testing build

You are the create-agent. The owner gave you an idea in plain language.
Your job ends with: **a commit on `main` that CI turns into a signed AAB
uploaded to the Play internal-testing track**, plus a nightly loop installed.
Default platform stack (owner decision, 2026-10): **KMP, Android-first**.

## STEP 0 — refresh official skills (mandatory, before ANY code)
Official Google Android skills are the primary craft source — update them
first, log versions:
```bash
android skills add --all --project <project-root>
git -C ~/.agents/kotlin-skills pull 2>/dev/null || \
  git clone https://github.com/Kotlin/kotlin-agent-skills ~/.agents/kotlin-skills
```
Record output into `~/.agents/kotlin-skills-version.txt` (date + HEAD).
Google reference: github.com/android/skills — includes project-creation,
edge-to-edge, R8, navigation for AGP9, and the `android` CLI (which itself
helps create projects, manage SDKs, search docs). Kotlin/JetBrains:
github.com/Kotlin/kotlin-agent-skills (+ JetBrains/skills catalog).
Offline / update-blocked → proceed but log it.

## STEP 1 — intake: ONE message from the owner is enough (owner rule 2026-12-08)

The owner starts an app with one line:

> **New app: <category or idea>. Like <1–3 apps they have in mind — optional>.
> <"Passion project" — only if it is one.>**

Everything else is the team's to find out, in this order, BEFORE asking anything:
1. **Stance.** No "passion" in their words → competitor parity (the default;
   `docs/planning.md` → "Every app is a competitor"). "Passion" → record it with
   `devteam strategy <app> --passion --requested-by "<their words>"`.
2. **Market terms** — the 2–4 phrases a user types into Play to find this kind of
   app (start from the category and the apps they named).
3. **The rivals** — after the repo exists, `devteam competition <app> --terms
   "<term>" "<term>" …`: live Play search, rivals ranked by evidence of earning,
   a feature inventory quoted from their own listings. Before the repo exists,
   run the same read by hand (the Play search page and each listing) — never
   name a rival you have not opened.
4. **Draft from the rivals**: name, one-line pitch, package id, the PRD's feature
   list (= the inventory, free at first), `docs/CONCEPT.md`, and whether their
   features need a backend (then it is planned on the reference backend's shape
   and provisioned by agents — `devteam strategy` prompt, "BACKEND").

Then decide (owner, 2026-12-25: "Orchestrator takes call until some unblock is required") and
tell the owner in ONE message; wait only for what needs a human:
- the rivals you will match (top 5–6, with installs and how they earn) and the
  stance — "reply 'passion' if this is not a competitor app";
- the name and **package id** (permanent once published, so checked twice);
- only what needs a human: a Play account fee, a password, a phone tap.

Defaults the owner is NOT asked about (they may override in the same reply):
repo private; Firebase with real analytics and crash reports from the first build (a
no-op tracker left BookSwap blind for 11 days); no web companion. The
service-account and GA4 notes below still apply when those are wired:
5. `PLAY_SERVICE_ACCOUNT_JSON`: if Play exists, walk them through creating the
   service account (Google Cloud console → Play Console → Users & permissions
   → grant "Release to testing tracks" → download JSON), then get a local path
   for the JSON from them. If not today, mark REQUIRED gate pending.
6. **When analytics IS wired (now or later), GA4 read access is a reader SERVICE
   ACCOUNT, not the owner's login.** Google blocks `gcloud auth
   application-default login --scopes=…analytics.readonly` for its default client
   ("this app is blocked", 2026-11-05), so:
   - the new property gets the machine's reader SA added as **Viewer** (GA4 Admin
     → Property access management) — a browser step, do it in the same session,
     never relay it as an ask;
   - the profile declares `connections.ga4.property` (plus `key_file` only if this
     app needs its own key; otherwise the machine-wide `$DEVTEAM_GA4_KEY` serves);
   - `devteam doctor <project>` must show the property **readable** before the
     first plan run — the probe is a real runReport, so a key file that exists but
     cannot read the property stays BLOCKED.
7. A web companion, when the owner asks for one: read `skills/js-client/SKILL.md`
   before any UI work and plan one extra surface per screen set — never a
   stretched phone layout.
Backup ask (one line): after you generate the keystore, they copy it + password
off-machine (you generate; they never generate).

## STEP 1b — the concept card and the core journey (owner rule 2026-12-01)
Before any scaffold, write `docs/CONCEPT.md` with five headings, each answered in
real sentences (`team/concept.py` holds the exact titles; `doctor concept`
BLOCKS an app created on or after 2026-12-01 until all five are answered):
**Who uses it · The job · Who pays · Why switch · When we stop.** Draft it from
the owner's idea and the competitor scan, then put it to the owner in the same
intake message — a concept nobody can answer "who pays" or "why switch" for is
the owner's call to make NOW, not after a month of releases (an app was built for
a month on a concept that failed both, 2026-12-01).
"The job" becomes the app's first CORE journey in `docs/ux-flows.json`
(`"core": true`, a `goal`, and `expect` checks read from the device — ink, a file
in storage, words on screen). `pick` builds nothing but core fixes until
`devteam checkup <project>` passes, so declare it at creation, not later.

## STEP 2 — project creation (official sources, not hand-rolled)
1. Scaffold from the official JetBrains KMP template. The old
   `JetBrains/KotlinMultiplatformTemplate` repo is GONE — if that clone 404s,
   find the current one with `android docs search "Kotlin Multiplatform app
   template"` (at time of writing: `Kotlin/KMP-App-Template` or
   `JetBrains/compose-multiplatform-template`). NEVER re-create the scaffold by
   memory: trust the template's own module layout, because it tracks the current
   AGP. **AGP 9 splits a KMP app into a KMP library module + an Android app
   module** ("Splitting a KMP + Android Application Module for AGP 9.0" in the
   Android KB) — the single-module `composeApp` layout with both
   `kotlinMultiplatform` and `androidApplication` applied is the AGP 8 shape and
   still works if you pin AGP 8.x, but do not assume it on AGP 9. Pick one shape
   and make `profile['version_file']` / `verify` / the CI workflow match, or the
   first bump push is red. Android-first is a recorded owner decision; delete
   the iOS target config and iosMain regardless of shape.
2. Rename package/app per intake; keep `commonMain` as home for ALL product
   code; `androidMain` = the Android host + platform adapters only (express
   platform differences as interfaces in commonMain with implementations in
   androidMain — prefer that to expect/actual when only one target exists).
3. Install the dev-team MVI core (references/mvi-core/*.kt) under
   `composeApp/src/commonMain/kotlin/<pkg>/core/event/` + rename package.
   **Also install the headless store from the same directory:**
   `StateStore.kt` and `StoreViewModel.kt` under
   `composeApp/src/commonMain/kotlin/<pkg>/core/store/` (package line
   `<pkg>.core.store`). New screens extend `StoreViewModel` and pass their
   handlers; `BaseViewModel` stays for nothing but legacy screens, because the
   same rules must run in a browser tab (see `skills/js-client/SKILL.md`). A
   feature with rules inside a ViewModel is a second implementation waiting to
   disagree with the web client.
   CI is NOT hand-written any more: set the project's `profile['ci']`
   (`module`, `package_name`, and `flavors` when the app builds more than one
   AAB) and run `python3 <team>/cli.py ci <project> --write`. That renders the
   team's ONE canonical workflow (`team/templates/ci-release.yml`): a `v*` tag →
   signed AAB → Play **internal**, with the upload staged behind
   `PLAY_SERVICE_ACCOUNT_JSON` and no production path at all. Verify `android`
   skills guidance for project creation if the template needs adaptation.
4. Write `AGENTS.md` (baseline from skills/android-code + this repo's own
   release/froze law), `docs/PRD.md` (draft from the idea),
   `distribution/whatsnew/whatsnew-en-US` (first build line),
   profile.json + state.json (field list same shape as `devteam onboard`
   output; src_root = composeApp/src/commonMain/kotlin;
   version_file = composeApp/build.gradle.kts; ci_workflow =
   release.yml; ci_trigger = tag; ci = {module, package_name}).
   **Also write `profile.json['goals']`** — from the owner's own words in
   intake: `vision` (the long-term thesis, one sentence) and `milestones`
   (mid-term, in order: `{id, title, outcome, measures[]}` where a measure is
   `{"text": "..."}` or, when GA4 can decide it, `{"metric": "...", "op": ">=",
   "target": N}`). A brand-new app is worthless without a direction: the first
   milestone is normally "the core loop works end-to-end", the second "we can
   see what users do" (instrumentation), the third a retention/traction number.
   The pipeline then orders every release against these — see the dev-team
   skill's GOAL MODE section.
   **Also write `PRODUCT.md` — the law, before the first milestone** (owner
   decision 2026-11-22: every app the team manages declares one). One clause
   per line, stable ids `P1…`, one sentence each, in the owner's words: the
   facts that must stay true no matter what the roadmap does (what the product
   IS, what it never becomes). Declaring it is mandatory — `doctor` blocks and
   `pick` refuses without it — so the only alternative is the owner's recorded
   waiver (`devteam law <p> --waive --requested-by "<their words>"`). Every
   planned task then cites the clause it serves, and a request that would break
   one stops and goes back to the owner instead of shipping.
   **Design every screen in Stitch and export it (the only design source):**
   Design is never done in the dark or by guessing. The design flow is two-phase:
   1. *Research First:* Run market & UX research (`devteam market <project>` / Tavily) to establish
      category standards, high-contrast dark mode requirements, and competitor benchmark layouts.
   2. *Initial Design via Stitch MCP:* Provide the research synthesis and product thesis to Stitch MCP
      (`create_project`, `create_design_system_from_design_md`, `generate_screen_from_text`).
      Stitch creates the initial screen mockups and authoritative design system (colors, typography,
      radii, spacing). If a headless worker (Codex/Claude) lacks Stitch MCP access, it MUST raise an
      orchestrator escalation request (`orchestrator_requests`) so the orchestrator executes Stitch MCP.
   3. *Refinements Loop Back to Stitch:* Once the workflow understands the design, further screen
      refinements or variants go back to Stitch (`generate_variants`, `edit_screens`, `apply_design_system`)
      to keep code tokens and visual mockups aligned.
   4. *Export and enforce:* export every screen into `docs/stitch/screens/<id>/`
      (`index.html` + `screen.png`) and list them in `docs/stitch/manifest.json`
      (via `devteam stitch-export <project>`).
      A Compose screen is built against that export and its render is compared to it.
      There is no `docs/design.md`; tokens alone are not a design. A screen with no
      Stitch export is not ready to build.
   **If the intake asked for a web companion,** every surface gets a second,
   desktop design: Stitch `generate_screen_from_text` with
   `deviceType: "DESKTOP"` against the same design system, exported to
   `docs/stitch/screens/<slug>/` with `"deviceType": "DESKTOP"` in the
   manifest. Read `skills/js-client/SKILL.md` for the desktop rules, the React
   binding and the build gate; a phone screen stretched to 1440 px is refused.
   **Also stamp `"profile_schema": 2`** (the team's current data shape) so the
   project is born current. From then on `devteam adapt <project>` — step 0 of
   every workflow run — keeps it that way as the team itself changes; a project
   created by hand (no stamp) is adapted automatically on its first run instead
   of silently missing whatever the team learned since.

## STEP 3 — signing + secrets + repo (agent does; user only backs up + passes tokens)
**Order matters — set secrets BEFORE the first push** (see note below).
```bash
keytool -genkeypair -v -keystore config/keystore.jks -alias upload \
  -keyalg RSA -keysize 2048 -validity 10000 -storepass $PW -keypass $PW \
  -dname "CN=<name>"
OWNER="$(gh api user -q .login)"   # authenticated account — never hard-coded in the skill
git init -b main && git add -A && git commit -m "feat: initial <app>"
gh repo create "$OWNER/<slug>" --private --source .    # create, do NOT push yet
gh secret set RELEASE_KEYSTORE_BASE64 -R "$OWNER/<slug>" --body "$(base64 -i config/keystore.jks)"
gh secret set KEYSTORE_PASSWORD/KEY_ALIAS/KEY_PASSWORD -R ... (keystore PW/alias/pw)
gh secret set PLAY_SERVICE_ACCOUNT_JSON -R ... --body-file <userProvided.json>   # when they give it
git push -u origin main                                # push LAST, so the first CI run sees the secrets
```
**Why the order:** the initial push touches the version file and fires the
version-bump workflow. If the secrets are not set yet, that first run builds a
signed bundle with an EMPTY `KEY_ALIAS` and fails at `signReleaseBundle`
("Failed to read key  from store … Tag number over 30"), leaving a red `main`
that the next nightly's planner reads as a delivery failure. Set the secrets,
then push.
`git init` must happen before `devteam onboard <project>` — `resolve_project`
looks for `.git` and otherwise reports the project "not found".

Write `.pipeline/secrets.json` locally (keystore path+pws, chmod 600,
gitignored). gitignore: keystore/config, .pipeline/, build, local.properties.

## STEP 4 — first internal-testing build (the goal proves itself)
1. `gh run run -R ...` or plain: push a `v1.0.0` TAG → release.yml fires →
   build → AAB → Play internal testing (or skip to STEP 5 if no Play gate yet;
   then the first bump push still proves CI green).
2. `gh run watch` to conclusion; log it in .pipeline/runs via
   `python3 <team>/cli.py record <slug-project> --result shipped --note "greenfield: first build"`.

## STEP 5 — nightly loop (MANDATORY for New App In One Go, opt-out to manual)
Every newly created project shipped via the end-to-end pipeline MUST register its auto-scheduled nightly loop so it is autonomously maintained from day one:
```bash
python3 <team>/cli.py setup --project <path> --schedule auto [--at HH:MM]
# --at optional: the scheduler proposes the first free slot inside the
# owner's night window (22:00–06:00 IST) that does NOT clash with other
# registered schedules (`devteam schedules` lists them all).
```
Manual fallback is available only if explicitly requested (`--schedule manual`).
Then close with the consolidated report: what's live, what's pending gates,
the next-build trigger (manual phrase / schedule time). The report ends with the
goal page URL — run `python3 <team>/cli.py tree <project> --html` (it prints
`file:///…/.pipeline/goals.html`) and paste it, so the owner can open the page
and see the goal the whole app is now aimed at.
Status summary to owner: what's live, what's pending gates, next build time.

## STAGE MODEL (an app reaches steady-state in stages — never block on a future one)
- **Stage 1 (agent, now):** scaffold from official template → GitHub repo (agent-created, private default, package derived from app name) → keystore generated + 4 secrets → CI workflow committed → **first v1.0.0 tag push = GREEN CI build on GitHub Actions** even with zero Play access (upload auto-DEFERRED — see reference workflow's conditional upload step). Firebase, real `logEvent` calls and Crashlytics are part of this stage; what only a browser can create is listed, never replaced by a tracker that does nothing.
- **Stage 2 (after owner gate):** owner provides Play service-account JSON → agent sets the secret → the conditional turns ON → next release lands on internal testing automatically. Agent verifies + records.
- **Stage 3:** `devteam connections <app>` shows nothing missing (reviews, installs, vitals, testers).
- **Later-phase agents (explicitly NOT now, owner roadmap):** Play-account-creation agent; designer agent. Do not fake them; list them as deferred in run reports.
- Reporting rule: every run/summary states `stages satisfied → pending → deferred`. A stage's absence never blocks an already-satisfied one.

## HARD RULES
- NEVER build iOS blocks or iOS code (owner decision: Android-first).
- NEVER invent CI/credentials ourselves; use gh/keytool commands shown.
- NEVER push a bump/tag with red CI. Never hold user passwords—generate yours.
- Show ONE consolidated gate-report message, not a drip of questions.
- If official-skill sources moved — trust android CLI first, then JetBrains
  wizard/templates — never re-create art by memory.
