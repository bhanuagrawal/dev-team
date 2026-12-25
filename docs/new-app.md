# New app, in one go — the non-negotiable order

Loaded by: `devteam onboard` · `skills/new-project/SKILL.md`.

**What the owner says** (owner rule 2026-12-08): one line —
*"New app: \<category or idea\>. Like \<apps they have in mind, optional\>.
\<Passion project, only if it is one\>."* The team finds the rivals, drafts the
name, package id, concept and feature list from them, decides, and tells the owner
once what it chose and which steps only a human can do
(`skills/new-project/SKILL.md` STEP 1).

**As a graph** (since 2026-12-25): `devteam graph new --idea "<their words>"` holds the
order below in code, checks each step's result (`docs/graph.md`), and goes straight on to the
app's first regular run.

**What BookSwap taught** (created 2026-11-07, called complete the same day):

| missing at "complete" | when it came | now held by |
|---|---|---|
| analytics existed, the app sent nothing (no-op tracker) | 11 days later | `services`: `logEvent` is in the code |
| colours but no designed screens; it looked unfinished | 2 days | `designs`: an export per journey |
| every new user's sign-in failed on a real phone | 1 day, found by the owner | `backend`: a brand-new user signs up; the core journey starts fresh |
| finished screens nobody could open from the menu | 2 days, found by the owner | the phone walk; `scaffold` opens every destination |
| no copy of the signing key, and a guessable password | 2 hours, asked by the owner | `sign`: random, backup verified |
| no product rules | 8 days | `concept`: before any code |
| no crash reports | 46 days | `services` |
| Play reviews never read (one undeclared line) | 48 days | `connect`: `devteam connections --fix` |
| Play Console refused it: advertising ID declaration, countries | same day, in a browser | listed by `connect` for the orchestrator |

## New App "In One Go" — Non-Negotiable Order & Hard Checklist

When building and shipping a brand-new app MVP in one go, the agent MUST execute these steps in strict sequence before returning to the owner that work is done:

1. **Discovery & Architecture:**
   - Draft `docs/PRD.md` with explicit, domain-specific features (no generic placeholders).
   - Competitive recon is `devteam competition <app> --terms "…" "…"` (team/rivals.py):
     live Play search, ≥5 real earning rivals (nothing invented), a quoted feature
     inventory, dated snapshots. It writes `docs/COMPETITION_RESEARCH.md`.
   - **A new app is a competitor-parity app** (owner rule 2026-12-08) unless the
     owner marks it `devteam strategy <app> --passion --requested-by "…"`. Pick
     the category's top revenue-earning apps, and the PRD's feature list is THEIR
     feature list, free at first, inside the allowed limit (see
     `docs/planning.md` → "Every app is a competitor"). Its first plan carries the
     parity matrix. If their features need a server, the backend is planned on the
     reference backend's shape and provisioned by agents.
2. **Initial UI Design & Stitch MCP:**
   - Initial UI is designed via **Stitch MCP** (`generate_screen_from_text` or `create_design_system_from_design_md`), NEVER invented blindly.
   - Every screen exported into `docs/stitch/screens/<id>/` (index.html +
     screen.png). Those exports are the design spec; there is no docs/design.md.
3. **Single Source of Truth Plan (the goal tree, not a file):**
   - The plan is the tree in `.pipeline/{profile,state}.json`: vision → goals → milestones → the queue. Create it with `devteam vision` + the planner, never by hand-writing a markdown plan — `docs/plan.md` was a second copy that drifted and is retired.
   - Run `devteam adapt <project>` to sync the tree, and `devteam publish <project>` to put its one published page (`docs/goals.html`, served by GitHub Pages) on `main`.
   - **Platforms** (owner approval 2026-12-07): `docs/CONCEPT.md` carries a
     `## Platforms` section — one line per client, `- android: shipping — why`,
     `- web (web/): later — why` (`later` = dormant). Required for an app started
     on or after 2026-12-07; `devteam onboard` declares it into
     `profile.platforms`. Android ships first: Play is the only store the team
     publishes to. Adding a client later is the owner's
     `devteam platform <app> --set <name> building --dir <dir> --requested-by "…"`,
     then `devteam parity <app>` to place every journey on it. iOS cannot be
     `shipping` until a walk driver exists for it.
4. **Code Implementation:**
   - 100% native platform code (Compose / Kotlin).
   - Real offline persistence, real domain logic (no mocks, no fake static data).
   - All screens are rendered against their Stitch export, not built from tokens.
6. **Services & Telemetry:**
   - Firebase: Project created, SHA-1 and SHA-256 registered, `google-services.json` committed.
   - GA4: Property and Data Stream created, linked to app package.
   - Privacy Policy: `docs/privacy.html` committed and verified live on public HTTPS URL (HTTP 200).
7. **Store Distribution & Review:**
   - Build & sign AAB bundle via canonical CI (`release.yml`).
   - Upload AAB to Play Console internal testing track.
   - Fill Play Store listing copy and upload all 6 authentic visual assets (Icon, Feature Graphic, 4 Posters).
   - Save changes and submit for Google Play review ("Changes in review").
   - Obtain internal testing join link (`https://play.google.com/apps/internaltest/...`).
8. **Automated Sanity Gates (Code-Evaluated):**
   - `python3 cli.py store-readiness <project>` → PASS (evaluates Play compliance, SDK targets, assets, and active `launchd` nightly schedule).
   - `python3 cli.py doctor <project>` → PASS (evaluates orchestrator readiness, launchd registration, CI parity, and git tree clean).
   - Both git repos (`dev-team` and `<project>`) are 100% clean with all commits pushed to origin.

NEXT: `skills/new-project/SKILL.md` (Mode B) — this page is the order, that skill
is the doing.
