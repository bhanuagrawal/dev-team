# Why the apps look "AI", and what to change (research, 2026-12-15)

Owner report: Paddle's UI looks AI-made, and Paddle, FieldCert, BookSwap and
MindfulLauncher come out looking alike.

## What the team does today (evidence)
- `team/design.py` maps every app onto one of ~6 hard-coded ARCHETYPES by keyword
  match (palette, fonts, aesthetic). Different apps land on the same template.
  Paddle and FieldCert share accents #FF3D71 / #FFB703 on a near-black canvas.
- The Stitch call gets those tokens as prose in the prompt. The designer consult
  prints `Design system: (not registered)` for Paddle: no Stitch design system /
  DESIGN.md is registered, so each screen is re-derived from scratch.
- The prompt's own "anti-AI" list is generic and its default look is the stock
  one: dark canvas, neon green accent, tracked mono-caps labels, pill badges,
  invented captions ("THE NET BETWEEN THE TEAMS"). That is the AI look.
- Stitch is asked for ONE screen at a time with surgical tweaks, so no whole-app
  identity is ever decided.

## What the research says (sources are practitioner posts plus Google's own skill)
1. Stitch's consistency lever is a project-level DESIGN.md (visual theme, colour
   roles with names + hex + purpose, typography, component styling, layout) that
   every screen prompt must obey. Google ships a `design-md` skill for it
   (github.com/google-labs-code/stitch-skills). Name colours descriptively and say
   what each is for; add explicit "never" rules (no new accents, shadows, radii).
2. Generic prompt in, generic UI out, even with a DESIGN.md. Start from a real,
   distinct reference direction and adapt it; name sections in prompts.
3. Anthropic's frontend-design guidance: the model drifts to "on-distribution"
   defaults. Counter with a committed point of view per product: pick one
   distinctive display face plus a refined body face (ban Inter/Roboto/system),
   one dominant colour with one sharp accent, atmosphere instead of flat fills.
   That skill is written for web; mobile-specific guidance is thin.
4. Tool landscape: Stitch = design-first exploration; v0 = React code; Figma Make =
   stays in Figma. None of these targets Compose directly.

## Options
A. Fix the Stitch workflow (cheap, do first). One art direction per app, written
   as a DESIGN.md + registered Stitch design system, generated from a per-app
   brief (who, where used, mood, 2-3 real reference apps, what it must NOT look
   like). Retire the shared ARCHETYPES palettes. Generate the whole app's key
   screens in one pass, then review as a set. Add a cross-app guard: `verify`
   refuses a palette/typography fingerprint that matches another app's.
B. Claude designs directly (strong fit for our stack). Claude can write Compose
   from the art direction, and can render HTML mockups (artifact) to iterate
   quickly; use the frontend-design discipline above (committed direction, banned
   defaults) and screenshot the emulator render to self-critique. Stitch becomes
   one input, not the source of truth.
C. Hybrid (recommended): Claude writes the art-direction brief and DESIGN.md per
   app (with banned-defaults), Stitch generates exploration screens against the
   registered design system, Claude implements in Compose and critiques the
   emulator screenshot against the brief. Owner is asked only to pick between
   2-3 rendered directions for an app, once.

## Paddle specifically
Drop: neon green on black, tracked mono labels everywhere, pill badge spam,
decorative captions. Candidate directions (rendered before choosing):
 1. Daylight court: warm off-white, court-blue and ball-yellow, big humanist
    numerals, readable in sun (fits "scores mid-rally outdoors").
 2. Scoreboard print: bold condensed numerals on a matte single-colour field,
    almost no chrome, a single accent.
 3. Court-line graphic: the court's own lines as the layout, two team colours.

## Next commands
- `devteam design-direction <project>` (to build): brief -> DESIGN.md -> 3 rendered
  options -> register in Stitch -> verify fingerprint guard.
