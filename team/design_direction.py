"""DESIGN DIRECTION — one art direction per app, and a refusal to look like another app.

Why (owner, 2026-12-15): *"the UI looks AI … it produced the same UI design
for my apps"*. Root causes found in the code: every app was mapped onto one of ~6
keyword-matched archetype palettes, Stitch got the tokens as prose with no registered
design system, and the default look (neon accent on near-black, tracked mono-caps
labels, pill-badge spam, decorative captions) is the stock AI look.

What this module owns, all of it deterministic and project-generic:
  * `profile["design_direction"]` — {"status": "approved"|"redo"|"set", ...}. The OWNER
    judged the look of each app; `approved` apps are left alone, `redo` apps must get a
    new written direction before further UI work, `set` means a direction was written.
  * `docs/DESIGN_DIRECTION.md` — the brief (who, where, mood, references, what it must
    NOT look like) that is injected into every Stitch prompt as the authority.
  * `fingerprint()` / `collisions()` — the palette+type identity of each app, and which
    OTHER app it resembles. `verify` refuses a UI diff for an app that collides.
  * `ai_tells()` — the stock-AI defaults, found in the app's own design doc.
"""
from __future__ import annotations

import colorsys
import os
import re
from pathlib import Path
from typing import Any

from .core import DELIVERY_REF, PROJECTS_BASES, git, profile_of

DIRECTION_FILE = "docs/DESIGN_DIRECTION.md"
STATUSES = ("approved", "redo", "set")

# Fonts that are the model's defaults; a distinctive pair is required instead.
DEFAULT_FONTS = {"inter", "roboto", "open sans", "lato", "arial", "system", "sans-serif"}
MONO_FONTS = {"jetbrains mono", "space mono", "roboto mono", "ibm plex mono", "fira code"}

_HEX = re.compile(r"#([0-9A-Fa-f]{6})\b")
_FONT_NAMES = [
    "Anton", "Barlow Condensed", "Barlow", "Syne", "Inter", "Roboto", "Open Sans", "Lato",
    "Plus Jakarta Sans", "Space Grotesk", "JetBrains Mono", "Manrope", "Outfit", "Geist",
    "DM Sans", "DM Serif Display", "Fraunces", "Newsreader", "Playfair Display", "Sora",
    "Space Mono", "IBM Plex Sans", "IBM Plex Mono", "Work Sans", "Poppins", "Montserrat",
    "Bricolage Grotesque", "Instrument Serif", "Archivo", "Oswald", "Bebas Neue", "Rubik",
]


def design_doc(project: Path) -> Path | None:
    for rel in ("docs/DESIGN.md", "docs/design.md"):
        p = project / rel
        if p.is_file():
            return p
    return None


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _sat_val(h: str) -> tuple[float, float, float]:
    r, g, b = _rgb(h)
    hh, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    return hh * 360, s, v


def _read_doc(root: Path, rel: str) -> str:
    """Read `rel` from `DELIVERY_REF` when `root` is a checkout with that ref, else disk."""
    p = root / rel
    if (root / ".git").is_dir() and git(["rev-parse", "--verify", DELIVERY_REF], cwd=root, timeout=15).returncode == 0:
        r = git(["show", f"{DELIVERY_REF}:{rel}"], cwd=root, timeout=15)
        return r.stdout if r.returncode == 0 else ""
    return p.read_text(errors="ignore") if p.is_file() else ""


def fingerprint(project: Path) -> dict[str, Any]:
    """Palette + type identity read from the app's own design doc (no network)."""
    text = ""
    doc_name = ""
    for rel in ("docs/DESIGN.md", "docs/design.md"):
        candidate = _read_doc(project, rel)
        if candidate:
            text = candidate
            doc_name = rel  # exported into the app: never a path on this disk
            break
    colors: list[str] = []
    for m in _HEX.finditer(text):
        c = m.group(1).upper()
        if c not in colors and c not in ("FFFFFF", "000000"):
            colors.append(c)
    fonts = [f for f in _FONT_NAMES if re.search(r"\b" + re.escape(f) + r"\b", text)]
    # Saturated colours are the accents; they carry the app's identity.
    accents = [c for c in colors if _sat_val(c)[1] > 0.45 and _sat_val(c)[2] > 0.45]
    dark = [c for c in colors if _sat_val(c)[2] < 0.25]
    # Determine whether the app's default canvas is dark: prefer an explicit
    # `canvas` declaration in the design doc, else judge the leading color so
    # a light-mode app with dark ink is never misclassified as dark-canvas.
    canvas_m = re.search(r"(?im)^.*?\bcanvas\b[^\n]*?#([0-9A-Fa-f]{6})\b", text)
    if canvas_m:
        dark_canvas = _sat_val(canvas_m.group(1).upper())[2] < 0.25
    elif colors and _sat_val(colors[0])[2] > 0.75 and _sat_val(colors[0])[1] < 0.25:
        dark_canvas = False
    else:
        dark_canvas = bool(dark)
    return {"doc": doc_name, "colors": colors, "accents": accents,
            "dark_canvas": dark_canvas, "fonts": fonts}


def _near(a: str, b: str, tol: int = 40) -> bool:
    return sum(abs(x - y) for x, y in zip(_rgb(a), _rgb(b))) <= tol


def _resembles(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    """Why two fingerprints look alike (empty = distinct)."""
    why: list[str] = []
    shared = [c for c in a["accents"] if any(_near(c, d) for d in b["accents"])]
    if len(shared) >= 2:
        why.append("shares accent colours " + ", ".join("#" + c for c in shared[:3]))
    elif shared and a["dark_canvas"] and b["dark_canvas"]:
        why.append("same accent " + "#" + shared[0] + " on a dark canvas")
    fonts = [f for f in a["fonts"] if f in b["fonts"] and f.lower() not in DEFAULT_FONTS]
    if len(fonts) >= 2:
        why.append("same typefaces " + ", ".join(fonts[:3]))
    return why


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return str(a.resolve()).lower() == str(b.resolve()).lower()


def other_projects(project: Path) -> list[Path]:
    out: list[Path] = []
    seen: list[Path] = [project]
    for base in PROJECTS_BASES:
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for cand in entries:
            try:
                if (cand / ".pipeline" / "profile.json").exists() and not any(_same_dir(cand, s) for s in seen):
                    seen.append(cand)
                    out.append(cand)
            except OSError:
                continue
    return out


def collisions(project: Path, tree: Path | None = None) -> list[dict[str, Any]]:
    mine = fingerprint(tree or project)
    if not mine["colors"]:
        return []
    found = []
    for other in other_projects(project):
        if (profile_of(other) or {}).get("retired"):
            continue
        why = _resembles(mine, fingerprint(other))
        if why:
            found.append({"project": other.name, "why": why})
    return found


def ai_tells(project: Path) -> list[str]:
    """The stock-AI defaults, read from the app's own design doc."""
    fp = fingerprint(project)
    tells: list[str] = []
    neon = [c for c in fp["accents"] if _sat_val(c)[1] > 0.85 and _sat_val(c)[2] > 0.85]
    if neon and fp["dark_canvas"]:
        tells.append("neon accent " + "#" + neon[0] + " on a near-black canvas")
    low = {f.lower() for f in fp["fonts"]}
    if low & MONO_FONTS:
        tells.append("a monospace face for labels/pills (" + ", ".join(sorted(low & MONO_FONTS)) + ")")
    if fp["fonts"] and low <= DEFAULT_FONTS:
        tells.append("only default fonts (" + ", ".join(fp["fonts"]) + ")")
    if not fp["fonts"]:
        tells.append("no typeface named — the model will pick its default")
    return tells


def status(project: Path) -> dict[str, Any]:
    d = (profile_of(project) or {}).get("design_direction")
    return d if isinstance(d, dict) else {}


def brief_text(project: Path, tree: Path | None = None) -> str:
    root = tree or project
    return _read_doc(root, DIRECTION_FILE).strip()


def avoid_list(project: Path) -> str:
    """Prompt block: what this app must NOT resemble (the other apps + AI tells)."""
    lines = []
    for other in other_projects(project):
        fp = fingerprint(other)
        if fp["accents"]:
            lines.append(f"{other.name}: accents {', '.join('#' + c for c in fp['accents'][:3])}"
                         + (f", fonts {', '.join(fp['fonts'][:2])}" if fp["fonts"] else ""))
    block = [
        "=== SECTION 6: THIS APP HAS ITS OWN LOOK — NEVER THE STOCK AI LOOK ===",
        "- NOT neon accents on near-black; NOT tracked monospace caps for every label;",
        "  NOT pill-badge spam; NOT decorative captions that describe the graphics.",
        "- Pair ONE distinctive display face with a refined body face; never Inter/Roboto/system.",
        "- One dominant colour, one sharp accent, real atmosphere (texture, depth) — not flat fills.",
    ]
    if lines:
        block.append("- It must NOT resemble these sibling apps (different palette AND type):")
        block += ["  * " + ln for ln in lines]
    return "\n".join(block)


def brief_skeleton(project: Path) -> str:
    prof = profile_of(project) or {}
    name = prof.get("name") or project.name
    vision = ((prof.get("goals") or {}).get("vision") or "").strip()
    return f"""# {name} — art direction (the brief every screen must obey)

> Written before any Stitch call. Stitch screens are generated against THIS, not
> against a template. Fill every line; a line left as TODO fails `devteam design-direction`.

- **Who uses it, where, doing what:** TODO  (vision: {vision or 'TODO'})
- **The one feeling:** TODO  (a single mood, e.g. "sunlit and decisive", not a list of adjectives)
- **Display typeface + body typeface:** TODO  (never Inter/Roboto/system; no monospace labels)
- **Dominant colour + one sharp accent (hex, with the job of each):** TODO
- **Light or dark, and why:** TODO
- **Signature move (the one thing a screenshot is recognised by):** TODO
- **Three real reference apps/brands and what to take from each:** TODO
- **Must NOT look like (this app's own list, beyond the shared bans):** TODO
- **Motion/atmosphere (texture, depth, one micro-interaction):** TODO
"""


def brief_complete(project: Path, tree: Path | None = None) -> tuple[bool, str]:
    t = brief_text(project, tree=tree)
    if not t:
        return False, f"{DIRECTION_FILE} is missing"
    if "TODO" in t:
        return False, f"{DIRECTION_FILE} still has TODO lines"
    return True, ""


def gate(project: Path, ui_changed: bool, spec: dict | None,
         worktree: Path | None = None) -> tuple[bool, str]:
    """`verify` gate. Only a UI diff is judged; an `approved` app is never refused."""
    if not ui_changed:
        return True, "no UI change"
    st = status(project)
    if st.get("status") == "approved":
        return True, "look approved by the owner"
    sp = spec or {}
    # A task id carries the "dt-" prefix and the queue label survives in surface.label, so the
    # redesign test reads all three spellings (a "dt-revamp-…" task was refused as a non-redesign).
    _names = [str(sp.get("id") or ""), str((sp.get("surface") or {}).get("label") or "")]
    is_redesign = bool(sp.get("design_direction")) or str(sp.get("type") or "") == "revamp" \
        or any(n.removeprefix("dt-").startswith("revamp-") for n in _names)
    if st.get("status") == "redo" and not is_redesign:
        ok, why = brief_complete(project, tree=worktree)
        if not ok:
            return False, ("this app's look was judged bad by the owner and has no art direction yet "
                           f"({why}). Run `devteam design-direction {project.name}` — UI work waits for it, "
                           "or carry `\"design_direction\": true` on the redesign task itself")
    col = collisions(project, tree=worktree)
    if col and not is_redesign:
        c = col[0]
        return False, (f"this app's palette/type looks like {c['project']} ({'; '.join(c['why'])}) — "
                       f"every app needs its own look: `devteam design-direction {project.name}`")
    return True, "own look"
