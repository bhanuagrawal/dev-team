"""The listing's standard frame: real app pixels inside an art-directed template.

Owner, 2026-12-10: "Play Store assets ... are not up to the industry standard
... they are not static as our app changes, and also not too frequent changes."

Three things follow, and each one is code here:

- INDUSTRY STANDARD: one short headline readable in a search-result thumbnail,
  the app's own palette and type, a large device or a zoomed piece of the real
  screen, every frame a different screen. `lint` refuses a set that breaks this.
- NOT STATIC: the frame is deterministic HTML around the app's own render, so a
  redraw costs nothing and needs no browser session or image model.
- NOT TOO FREQUENT: `redraw_reason` redraws only when a framed screen visibly
  changed or the words/art direction did; `publish_due` holds the upload for
  PUBLISH_COOLDOWN_DAYS unless a new frame appeared.

Law-neutral and generic: every colour, font, word and crop comes from the project.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from .pngcmp import decode_png

TEMPLATE_VERSION = 2
W, H = 1080, 1920
COMPOSITION = "template"
HEADLINE_MAX_WORDS, HEADLINE_MAX_CHARS, SUB_MAX_CHARS = 6, 34, 70
MIN_FRAMES = 4
GRID_W, GRID_H = 36, 80
# A cell moved when its grey level moved this far; a screen moved when this share
# of cells did. A ticking clock or a date moves about 2% of a screen.
CELL_DELTA, CHANGED_SHARE, SAME_SCREEN_SHARE = 24, 0.05, 0.02
PUBLISH_COOLDOWN_DAYS = 30
LAYOUTS = ("hero", "device", "zoom")


# ---------------------------------------------------------------- screen prints

def screen_print(png: Path) -> str:
    """A small greyscale grid of a render, as hex — what "did it change" compares."""
    w, h, px = decode_png(png)
    cells = []
    for gy in range(GRID_H):
        for gx in range(GRID_W):
            x0, x1 = gx * w // GRID_W, (gx + 1) * w // GRID_W
            y0, y1 = gy * h // GRID_H, (gy + 1) * h // GRID_H
            total = n = 0
            for y in range(y0, y1, 4):
                for x in range(x0, x1, 4):
                    r, g, b = px[y * w + x][:3]
                    total += (r * 299 + g * 587 + b * 114) // 1000
                    n += 1
            cells.append(total // max(n, 1))
    return bytes(cells).hex()


def changed_share(a: str, b: str) -> float:
    x, y = bytes.fromhex(a or ""), bytes.fromhex(b or "")
    if not x or len(x) != len(y):
        return 1.0
    return sum(abs(i - j) > CELL_DELTA for i, j in zip(x, y)) / len(x)


# ---------------------------------------------------------------------- rules

def lint(scenes: list[dict[str, Any]], prints: dict[str, str]) -> list[str]:
    """Why this set is below the listing standard (empty = it meets it)."""
    problems = []
    if len(scenes) < MIN_FRAMES:
        problems.append(f"{len(scenes)} frame(s); a listing needs at least {MIN_FRAMES}")
    for s in scenes:
        sid, head = s.get("id"), str(s.get("headline") or "").strip()
        if not head:
            problems.append(f"{sid}: no headline")
        elif len(head) > HEADLINE_MAX_CHARS or len(head.split()) > HEADLINE_MAX_WORDS:
            problems.append(f"{sid}: headline '{head}' is unreadable in a thumbnail (max "
                            f"{HEADLINE_MAX_WORDS} words / {HEADLINE_MAX_CHARS} characters)")
        if len(str(s.get("sub") or "")) > SUB_MAX_CHARS:
            problems.append(f"{sid}: subline over {SUB_MAX_CHARS} characters")
    ids = [str(s.get("id")) for s in scenes if str(s.get("id")) in prints]
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if changed_share(prints[a], prints[b]) < SAME_SCREEN_SHARE:
                problems.append(f"{a} and {b} show the same screen — a frame must show "
                                "something the others do not")
    return problems


# ------------------------------------------------------------------ art + draw

def _mix(a: str, b: str, share: float) -> str:
    """`share` of colour b over colour a."""
    x, y = (bytes.fromhex(c.lstrip("#")) for c in (a, b))
    return "#" + "".join(f"{round(i + (j - i) * share):02X}" for i, j in zip(x, y))

def _lum(hex_colour: str) -> float:
    def lin(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _hex(value: Any, default: str) -> str:
    v = str(value or "").strip()
    return v if re.fullmatch(r"#[0-9A-Fa-f]{6}", v) else default


def art_of(project: Path) -> dict[str, str]:
    """Palette from the locked direction (else the app's accent), type from the app."""
    palette: dict[str, Any] = {}
    f = project / "docs/storefront-direction.json"
    if f.is_file():
        try:
            palette = json.loads(f.read_text()).get("palette") or {}
        except Exception:
            palette = {}
    from .marketing_asset_generator import app_accent
    accent = _hex(palette.get("accent"), _hex(app_accent(project), "#2F5D50"))
    base = _hex(palette.get("base"), "#F6F4EF")
    fonts = sorted(p for p in project.glob("*/src/*/res/font/*.[ot]tf")
                   if "build" not in p.parts)
    return {"accent": accent, "base": base,
            "font": fonts[0].resolve().as_uri() if fonts else ""}


def signature(scenes: list[dict[str, Any]], art: dict[str, str]) -> str:
    """Everything but the app's pixels that decides what the frames look like."""
    keys = ("id", "headline", "sub", "highlight", "layout", "field", "focus")
    data = [TEMPLATE_VERSION, art["accent"], art["base"], Path(art["font"]).name,
            [[s.get(k) for k in keys] for s in scenes]]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()[:16]


def _headline(text: str, highlight: str) -> str:
    out = escape(text)
    mark = escape(highlight or "")
    return out.replace(mark, f"<em>{mark}</em>", 1) if mark else out


def render_html(scene: dict[str, Any], rank: int, img_uri: str,
                art: dict[str, str], screen_size: tuple[int, int]) -> str:
    """One 1080x1920 frame. The screen shown is always the render, never redrawn."""
    layout = scene.get("layout") if scene.get("layout") in LAYOUTS else (
        "hero" if rank == 1 else "device")
    if layout == "zoom" and not scene.get("focus"):
        layout = "device"
    field = scene.get("field") or ("accent" if rank == 1 else "base")
    bg = art["accent"] if field == "accent" else art["base"]
    ink = max(("#FFFFFF", "#161A18"), key=lambda c: contrast(c, bg))
    if field == "accent":
        mark = _mix(art["accent"], ink, .72)        # a tint of the ink, not a link
    else:
        mark = art["accent"] if contrast(art["accent"], bg) >= 3 else ink
    head = str(scene.get("headline") or "")
    size = 118
    sw, sh = screen_size
    face = (f"@font-face{{font-family:brand;src:url('{art['font']}');}}" if art["font"] else "")

    def device(width: int, top: int, extra: str = "") -> str:
        inner = width - 32
        return (f'<div class="device" style="width:{width}px;left:{(W - width) // 2}px;'
                f'top:{top}px;{extra}"><div class="screen" style="width:{inner}px;'
                f'height:{inner * sh // sw}px"><img src="{img_uri}" width="{inner}">'
                '</div></div>')

    if layout == "zoom":
        fx, fy, fw, fh = (float(v) for v in scene["focus"])
        card_w = 960
        k = card_w / (fw * sw)
        card_h = int(fh * sh * k)
        top = 600 + max(0, (H - 600 - 80 - card_h) // 2)
        body = (
            f'<div class="card" style="top:{top}px;left:{(W - card_w) // 2}px;'
            f'width:{card_w}px;height:{card_h}px"><img src="{img_uri}" '
            f'style="width:{int(sw * k)}px;margin:{-int(fy * sh * k)}px 0 0 '
            f'{-int(fx * sw * k)}px"></div>')
    elif layout == "hero":
        top = 640
        body = device(860, top)
    else:
        top = 600
        body = device(800, top)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
{face}
*{{margin:0;padding:0;box-sizing:border-box}}
body{{width:{W}px;height:{H}px;overflow:hidden;position:relative;background:{bg};color:{ink};
 font-family:-apple-system,'Inter',Roboto,sans-serif;text-align:center}}
header{{position:absolute;top:104px;left:70px;right:70px}}
h1{{font-family:brand,Georgia,serif;font-weight:700;font-size:{size}px;line-height:1.04;
 letter-spacing:-1.5px;text-wrap:balance}}
h1 em{{font-style:normal;color:{mark}}}
p{{font-size:44px;line-height:1.3;font-weight:500;margin-top:30px;opacity:.86;text-wrap:balance}}
.device{{position:absolute;background:#121413;border-radius:84px;padding:16px;
 box-shadow:0 50px 110px rgba(0,0,0,.30),0 0 0 2px rgba(255,255,255,.18)}}
.screen{{border-radius:68px;overflow:hidden}}
.screen img,.card img{{display:block}}
.card{{position:absolute;overflow:hidden;border-radius:56px;background:{art['base']};
 box-shadow:0 44px 100px rgba(0,0,0,.34),0 0 0 3px rgba(0,0,0,.06)}}
</style></head><body>
<header><h1>{_headline(head, str(scene.get('highlight') or ''))}</h1><p>{escape(str(scene.get('sub') or ''))}</p></header>
{body}
<script>/* a long title gets smaller until the words end above the phone */
const h = document.querySelector('h1'), box = document.querySelector('header');
let size = {size};
const fit = () => {{ while (box.getBoundingClientRect().bottom > {min(top, 700) - 28} && size > 64)
  h.style.fontSize = (size -= 4) + 'px'; }};
fit(); document.fonts.ready.then(fit);
</script>
</body></html>"""


# ---------------------------------------------------------- when to redraw/ship

def redraw_reason(registry: dict[str, Any], prints: dict[str, str], sig: str,
                  files_present: bool) -> str:
    """Why the frames must be drawn again, or "" when what is shipped still holds."""
    block = registry.get("listing") or {}
    if (registry.get("composition") or {}).get("path") != COMPOSITION:
        return "the shipped frames were not drawn by the standard template"
    if not files_present:
        return "a recorded frame is missing"
    if block.get("art_sha") != sig:
        return "the words, order or art direction changed"
    old = block.get("screens") or {}
    if set(old) != set(prints):
        return "the set of framed screens changed"
    for sid, now in prints.items():
        share = changed_share(old[sid], now)
        if share >= CHANGED_SHARE:
            return f"screen {sid} visibly changed ({share:.0%} of it)"
    return ""


def publish_due(registry: dict[str, Any], now: datetime | None = None) -> tuple[bool, str]:
    """Whether the drawn frames should replace the ones on Play yet."""
    block = registry.get("listing") or {}
    published = registry.get("published") or {}
    if not block.get("screens"):
        return False, "no template frames drawn"
    if not published:
        # Somebody has to look at a new look; every refresh after it is routine.
        return False, "first set from this template: it is looked at before it goes up"
    if published.get("art_sha") == block.get("art_sha") and all(
            changed_share((published.get("screens") or {}).get(k, ""), v) < CHANGED_SHARE
            for k, v in block["screens"].items()):
        return False, "Play already shows these frames"
    new = sorted(set(block["screens"]) - set(published.get("screens") or {}))
    if new:
        return True, "a new frame: " + ", ".join(new)
    now = now or datetime.now(timezone.utc)
    age = (now - datetime.fromisoformat(published["at"])).days
    if age >= PUBLISH_COOLDOWN_DAYS:
        return True, f"frames changed and the listing is {age} days old"
    return False, (f"frames changed, but the listing is only {age} days old "
                   f"(held until {PUBLISH_COOLDOWN_DAYS})")


def mark_published(registry: dict[str, Any]) -> dict[str, Any]:
    block = registry.get("listing") or {}
    if block.get("screens"):
        registry["published"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "art_sha": block.get("art_sha"),
                                 "screens": block["screens"]}
    return registry
