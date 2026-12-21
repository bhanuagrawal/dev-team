# The Play listing — assets are deliverables

Loaded by: `devteam storefront-build` / `store-publish` (their refusal prints it).

**The standard path (owner, 2026-12-10: industry-standard assets that follow the
app, without churn):** `devteam storefront-scenes <project> --refresh`. It frames
the app's real renders with `team/storefront_template.py` (1080x1920, the app's
palette and display font) and replaces the older builtin layout.

- The set must pass `lint`: 4+ frames, headline at most 6 words / 34 characters,
  subline at most 70, no two frames of the same screen. Aim for five: the thing
  only this app does first, then the daily screen, setup, proof, control.
- Per scene in `docs/storefront.json`: `headline`, `sub`, `highlight`, `layout`
  (`hero` | `device` | `zoom`) and, for zoom, `focus` [x, y, width, height] as
  fractions of the screen.
- Redraw only when a framed screen visibly changed or the words/art did. Upload
  only when due: at once for a new frame, otherwise at most every 30 days. The
  first set in a new look is shown to the owner before it is uploaded.

The painted poster below stays available (`storefront-build --poster`) when the
owner asks for it; it is no longer needed to keep a listing current.

5. **Store assets are deliverables.** Screenshots come from the app's own
   composables (`devteam storefront-scenes`), never from hand-drawn HTML. A
   generated artefact a user reads (store note, screenshots, release text) needs
   the consumer's constraints and an owner who can overwrite it. The real render is
   the **input** to the marketing image: `storefront-build --poster` attaches the
   scene's rendered screen and has **the owner's signed-in image model paint the
   whole asset in the browser, one prompt per scene** (Gemini first, then ChatGPT
   — owner directive 2026-11-23, superseding 2026-11-17's ChatGPT-first order —
   and **no fallback**: when neither paints, the step stops, the attempt is
   recorded in `.pipeline/image-escalation.json`, and the owner is emailed), then
   strips its watermark and upscales to a size Play accepts. The
   **frame recipe is the app's own**: `docs/storefront-direction.json` carries a
   required `composition` (where the device sits, where the copy goes, what fills
   the rest), and the prompt quotes it instead of a team-wide layout — a shared
   layout is what made every app's listing the same poster with different words.
   `DEVTEAM_IMAGE_PROVIDERS` overrides the painter order for one run.
   The heal is strict: the corner the prompt keeps plain is
   re-checked as a contract, a frame whose corner still shows the model's mark is
   refused (never shipped with a warning), and the verdict is recorded per frame
   and re-read at publish. The prompt also asks the model to match the frames it
   has already painted in that chat — a soft instruction, not a gate. `--poster` is the DEFAULT of `storefront-build`: a
   code-composed frame (`--builtin`, `--gemini`/`--plate`, `--frame-html`,
   `--layout`, `--frame`) is a fallback and must carry `--why "<what must stay
   pixel-crisp>"`; the reason is recorded in `docs/storefront-frames.json` and
   `store-publish` refuses a listing whose frames are code-composed without one,
   or that has no recorded composition path at all (`storefront-build --plan`
   prints the path a run would take, without painting anything). A long pass keeps
   a run record (`.pipeline/storefront_run.json`: pid, step, verdict), so a run an
   agent backgrounded and abandoned reads as `interrupted at step '<x>'` rather
   than vanishing; `devteam storefront-status <project>` is how anyone — owner or
   orchestrator — checks what actually happened, and `store-publish` refuses an
   interrupted run outright. Never take an agent's word that a long command
   finished: read that record. The two other brand assets follow the same rule with
   different makers: the **icon is a Stitch design**, adopted from the artboard it
   returns (`storefront-brand --stitch-prompt` → `--adopt-stitch`), and the **feature
   graphic is the owner's own file** (`--adopt feature=<png>`) — the team does not
   paint or render a banner (owner, 2026-11-23: "sirf feature graphics banner nahi
   banwana … ye dev team ke code se hi hatado"). A listing whose icon or banner
   has no recorded provenance is refused, not graded. The code-rendered poster stays for work whose type must be
   pixel-crisp: Stitch (`--design-frame`/`--adopt-frame`), the vision model
   (`--vision-frame`), or a Gemini backdrop plate (`--gemini`/`--backdrop`) with
   every letter drawn by us. An image model repaints what it is shown, so a painted
   poster is a **depiction** of the app, never proof of it — say so, and never let
   a frame assert a feature or number the app does not have.
   A listing ships **at least four** phone screenshots (`storefront-build` refuses
   fewer): two cannot show what the app is, how it works, that it works, and who is
   in control — and the control frame is the one that went missing when three shipped.
   When the listing must show what a real reader sees, `storefront-build --screens
   <dir>` paints from screenshots captured on a device as a seeded reader (one
   `<scene-id>.png` per scene; provenance `device_capture`, no cap) instead of the
   off-device composable render. A missing capture is refused, never substituted.
   What the listing SAYS is decided before anything is drawn, in
   `docs/storefront-direction.json` (concept, per-frame argument, palette emphasis,
   frame `composition`, evidence) — a direction without its own composition is refused.
   Publishing a listing is a **browser** step, not an API call: the Play API uploads and
   commits an edit, but permissions ("Manage store presence") and **Managed publishing** are
   console-only, so `store-publish` ends in Play Console through the orchestrator's own browser tool and nothing
   is called live from an API answer.

5. **Storefront Brand & Marketing Posters (Rule 5):**
   - App Icon (512x512): Created by Stitch MCP (`storefront-brand --stitch-prompt` → adopt).
   - Feature Graphic (1024x500): Supplied by the owner and recorded with `storefront-brand --adopt feature=<png>`. The team does not generate it (owner, 2026-11-23).
   - Phone Screenshots (minimum 4): Rendered from real app composables via `storefront-scenes` → painted posters by the owner's signed-in image model, Gemini first (`storefront-build`).
   - Zero procedural HTML mocks or cross-app template leakage. Critic score ≥ 90/100 [Grade A].

NEXT: `devteam storefront-direction <project>` before anything is drawn; `--plan`
shows the path a build would take without painting.

## Ad pictures (Google Ads)

`devteam ads <project> --images` — the pictures an App campaign needs are painted by the
owner's signed-in **Gemini** (same painter and order as the listing: `paint_batch`), never
drawn by the Ads UI's auto-generator and never by hand. The brief tells the model to leave
every edge empty and to draw **no text at all** (an ad's words are the plan's headlines
and descriptions, not pixels). Code then centre-crops each picture to its placement —
1.91:1 (1200×628), 1:1 (1200×1200), 4:5 (1200×1500) — and **refuses** one whose crop
would cut away more than 30%, one under 600px, and, where `tesseract` exists, one that
still reads as words. Output: `distribution/ads/*.png`, `manifest.json` and
`preview.png` (open it before pushing; **commit `distribution/ads/**`**). Scenes come from
`docs/ads-plan.json` → `assets.images` (`[{id, kind: landscape|square|portrait, scene}]`),
else from the listing copy.

`--push-images [--replace] [--campaign NAME --customer ID]` uploads them as image assets
and attaches them to the campaign's App ad — dry run unless `--commit`; `--replace` swaps
the ad's current images for the new set (how a bad set leaves).
