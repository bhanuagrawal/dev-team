"""Vision-directed storefront layouts — the model composes, deterministic code paints.

Why this exists
---------------
Asking an image model for a finished poster repaints the app screenshot: a phone
showing a UI nobody shipped, in a listing that claims to show the app. Even with
"keep it pixel-identical" in the prompt, a diffusion model redraws type. That is
unauditable — you can only look at it and hope.

A *vision* model does not have that problem because it never paints. It reads the
screenshot we already render (so it knows the real accent, the density, whether
the screen is a list or a canvas) and answers with a LAYOUT: numbers. This module
turns that layout into the same contract the Stitch path adopts — a 1620x3200
document with a 1080x2400 `img#devteam-screen` and `data-slot` copy markers — so
the real screenshot is composited at 1:1 by us, never by a model.

The result is code, not a picture:
  screenshot -> vision model -> layout.json -> renderer -> HTML -> verifier -> PNG

Every layout is inspectable and editable before it ships (`--layout`), re-renders
byte-identically, and is refused by the same guards as any other frame: slot size,
nothing drawn over the screen, no letterboxing. The model cannot smuggle a
resampled screenshot or a fake UI past `storefront_frames.adopt`.

Model access comes from the VISION_LLM_* variables in the environment (provider,
base URL, model, key-variable name and extra headers), which is how this machine
already configures its vision model.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .storefront_frames import (
    CANVAS_H,
    CANVAS_W,
    SCREEN_H,
    SCREEN_W,
    SCREEN_ID,
    TEXT_SLOTS,
    capabilities,
    allowed_numbers,
    product_name,
)

MARKER = "devteam vision-layout"

# The bezel the renderer draws around the screen, in px on every side. The screen
# must stop this far from the canvas edge or the phone is cropped by the frame.
BEZEL_PAD = 22

# The only schema a model may answer with. Everything is a number or a colour, so
# the renderer never has to interpret prose, and a hand-edit is obviously wrong.
LAYOUT_KEYS = ("canvas", "phone", "badge", "headline", "sub", "chips", "palette")


# --------------------------------------------------------------------------- #
# model access (OpenAI-compatible; configured by VISION_LLM_*)
# --------------------------------------------------------------------------- #
def config(role: str = "") -> dict[str, Any]:
    """Resolve the vision model from the environment, falling back to the chat one.

    `role` picks a model per job, so the cheap decision and the expensive one do
    not have to share a model: "nav" (which control to touch next) reads
    VISION_NAV_MODEL, "judge" (what a person would think of the journey) reads
    VISION_JUDGE_MODEL. Each falls back to VISION_LLM_MODEL, so nothing changes
    until a role model is set.
    """
    key_var = os.environ.get("VISION_LLM_API_KEY_ENV") or os.environ.get("LLM_API_KEY_ENV") or ""
    key = os.environ.get(key_var, "") if key_var else ""
    headers = {"Content-Type": "application/json", "User-Agent": "devteam/1.0"}
    try:
        headers.update(json.loads(os.environ.get("VISION_LLM_HEADERS_JSON") or "{}"))
    except Exception:
        pass
    role_var = {"nav": "VISION_NAV_MODEL", "judge": "VISION_JUDGE_MODEL"}.get(role, "")
    model = ((os.environ.get(role_var) if role_var else "")
             or os.environ.get("VISION_LLM_MODEL") or os.environ.get("LLM_MODEL") or "")
    return {
        "provider": (os.environ.get("VISION_LLM_PROVIDER") or "").strip(),
        "base_url": (os.environ.get("VISION_LLM_BASE_URL")
                     or os.environ.get("LLM_BASE_URL") or "").rstrip("/"),
        "model": model.strip(),
        "role": role,
        "key": key,
        "key_env": key_var,
        "headers": headers,
    }


def shrink(png: Path, width: int) -> tuple[Path, str, Path | None]:
    """A smaller copy of a screenshot for the model: (path, mime, temp to delete).

    A phone capture is 1080 px wide; the model reads a 540 px JPEG of the same
    screen just as well when it only has to pick the next control, for roughly
    half the image tokens. The full-size PNG stays on disk as the evidence.
    Anything that cannot be shrunk (no `sips`, a failed conversion, a width of
    0, an image already narrower) goes to the model as it is.
    """
    if width <= 0 or not png.is_file():
        return png, "image/png", None
    try:
        head = png.read_bytes()[:24]
        import struct
        if head[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">I", head[16:20])[0] <= width:
            return png, "image/png", None
    except OSError:
        return png, "image/png", None
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    out = Path(tmp)
    try:
        r = subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "70",
                            "--resampleWidth", str(width), str(png), "--out", str(out)],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return out, "image/jpeg", out
    except (OSError, subprocess.SubprocessError):
        pass
    out.unlink(missing_ok=True)
    return png, "image/png", None


def _data_uri(png: Path, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(png.read_bytes()).decode()


# $HOME folders a venv never lives in, and that block a headless scan: macOS
# guards these behind a privacy (TCC) prompt.
_NEVER_SCAN = frozenset({"Library", "Applications", "Desktop", "Documents",
                         "Downloads", "Movies", "Music", "Pictures", "Public"})


def image_tokens(image: Path | None) -> int:
    """Claude's own rule of thumb for an image: width x height / 750 tokens, after
    the image is fitted inside 1568 px on its long edge. 0 when there is none."""
    if not image or not image.is_file():
        return 0
    try:
        r = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(image)],
                           capture_output=True, text=True, timeout=30)
        dims = dict(re.findall(r"pixel(Width|Height):\s*(\d+)", r.stdout))
        w, h = int(dims["Width"]), int(dims["Height"])
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        return 0
    scale = min(1.0, 1568 / max(w, h))
    return int((w * scale) * (h * scale) / 750)


def _sdk_python() -> str:
    """A python that can import claude_agent_sdk (the nightly's own may not)."""
    import sys

    python = None
    cache = Path.home() / ".cache" / "devteam" / "sdk-python"

    def _candidates():
        # Lazily, cheapest first. `Path.home().glob("*/.venv*/...")` scanned
        # every top-level folder of $HOME up front, including a symlinked cloud
        # mount (~/Google Drive), and a ux-flow walk hung there for 25 minutes
        # before its first vision call (2026-11-29). Symlinks and the macOS
        # privacy-protected folders are never scanned: opening ~/Documents from a
        # headless process waits on a permission prompt nobody can click. The
        # answer is cached.
        env = os.environ.get("DEVTEAM_SDK_PYTHON", "").strip()
        if env:
            yield env
        if cache.is_file():
            yield cache.read_text().strip()
        yield sys.executable
        home = Path.home()
        try:
            entries = sorted(os.scandir(home), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in _NEVER_SCAN:
                continue
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                for venv in sorted(Path(entry.path).glob(".venv*")):
                    py = venv / "bin" / "python"
                    if py.is_file():
                        yield str(py)
            except OSError:
                continue

    for cand in _candidates():
        if not cand:
            continue
        try:
            probe = subprocess.run([cand, "-c", "import claude_agent_sdk"],
                                   capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0:
            python = cand
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(cand)
            except OSError:
                pass
            break
    if not python:
        raise SystemExit("claude_agent_sdk nahi mila (claude-sub vision ke liye chahiye)")
    return python



def _claude_vision_via_sdk_venv(cfg: dict[str, Any], prompt: str, png: Path | None,
                                mime: str = "image/png") -> tuple[str, dict[str, Any]]:
    """Nightly runs on system python (no SDK); run the SDK call in an app venv.

    Reversible by design: this branch only exists for `VISION_LLM_PROVIDER=claude-sub`.
    Switching vision back to an HTTP provider skips it entirely.
    """
    import tempfile

    python = _sdk_python()
    script = (
        "import sys, json, pathlib; "
        "sys.path[:0] = [str(pathlib.Path.home() / 'dev-team'), "
        "               str(pathlib.Path.home() / 'agentconfig')]; "
        "from team.vision_layout import ask; "
        "img = pathlib.Path(sys.argv[3]) if sys.argv[3] else None; "
        "text, meta = ask(json.loads(sys.argv[1]), sys.argv[2], img, mime=sys.argv[5]); "
        "pathlib.Path(sys.argv[4]).write_text(json.dumps({'text': text, 'meta': meta}))"
    )
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as fh:
        out = Path(fh.name)
    try:
        proc = subprocess.run(
            [python, "-c", script, json.dumps(cfg), prompt, str(png or ""), str(out), mime],
            capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise SystemExit("claude vision failed: "
                             + (proc.stderr.strip()[-400:] or proc.stdout.strip()[-400:]))
        data = json.loads(out.read_text())
        return str(data.get("text") or ""), dict(data.get("meta") or {})
    finally:
        out.unlink(missing_ok=True)


def ask(cfg: dict[str, Any], prompt: str, image: Path | None, *, mime: str = "image/png",
        timeout: int = 240) -> tuple[str, dict[str, Any]]:
    """One model call, metered: (text, meta).

    `image=None` is a text-only call — the cheap way to choose the next control
    when the screen's own accessibility tree already names everything on it.
    `meta` carries what the call cost: the model that answered, input/output
    tokens when the backend reports them, the image bytes sent and the time.
    """
    import time
    t0 = time.monotonic()
    meta: dict[str, Any] = {"role": cfg.get("role") or "", "model": cfg.get("model") or "",
                            "image_bytes": (image.stat().st_size if image else 0),
                            "mime": mime if image else "", "in": 0, "out": 0,
                            # The subscription backend reports input tokens without
                            # the cached part, so a call reads as "2 tokens in".
                            # This estimate is what the call actually carried.
                            "est_in": len(prompt) // 4 + image_tokens(image)}

    def done(text: str) -> tuple[str, dict[str, Any]]:
        meta["ms"] = int((time.monotonic() - t0) * 1000)
        return text, meta

    # Subscription CLI backends (agy-sub, claude-sub, opencode-sub) all share
    # the same `llm_backends` seam — no base URL, API key or HTTP proxy.
    try:
        from llm_backends import get_chat, ask_vision_sync, ask_sync, is_subscription_backend
    except ImportError:
        import sys
        sys.path.insert(0, str(Path.home() / "agentconfig"))
        from llm_backends import get_chat, ask_vision_sync, ask_sync, is_subscription_backend

    if is_subscription_backend(cfg["provider"]):
        provider = cfg["provider"]
        if provider == "claude-sub":
            try:
                import claude_agent_sdk  # noqa: F401  (nightly/system python may lack it)
            except ImportError:
                text, child = _claude_vision_via_sdk_venv(cfg, prompt, image, mime)
                for k in ("model", "in", "out"):
                    if child.get(k):
                        meta[k] = child[k]
                return done(text)
        # Each subscription backend takes its model from <name>-config/models.json
        # by role (vision / vision_nav), never from agentconfig.env's VISION_LLM_MODEL.
        sdk_role = {"nav": "vision_nav"}.get(cfg.get("role") or "", "vision")
        chat = get_chat(sdk_role, backend=provider)
        reply = (ask_vision_sync(chat, prompt, image, mime=mime) if image
                 else ask_sync(chat, prompt))
        usage = getattr(reply, "usage", None)
        meta["model"] = getattr(reply, "model", "") or meta["model"]
        meta["in"] = int(getattr(usage, "prompt_tokens", 0) or 0)
        meta["out"] = int(getattr(usage, "completion_tokens", 0) or 0)
        return done(reply.text)
    if not cfg["base_url"] or not cfg["model"] or not cfg["key"]:
        raise SystemExit(
            "no vision model configured: set VISION_LLM_BASE_URL, VISION_LLM_MODEL and "
            "VISION_LLM_API_KEY_ENV in the environment")
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if image:
        content.append({"type": "image_url", "image_url": {"url": _data_uri(image, mime)}})
    body = {
        "model": cfg["model"],
        "temperature": 0.2,
        "messages": [{"role": "user", "content": content}],
    }
    headers = dict(cfg["headers"])
    headers["Authorization"] = f"Bearer {cfg['key']}"
    req = urllib.request.Request(f"{cfg['base_url']}/chat/completions",
                                 data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"vision model failed ({exc.code}): {detail}")
    except Exception as exc:
        raise SystemExit(f"vision model failed: {exc}")
    usage = data.get("usage") or {}
    meta["in"] = int(usage.get("prompt_tokens") or 0)
    meta["out"] = int(usage.get("completion_tokens") or 0)
    meta["model"] = str(data.get("model") or meta["model"])
    try:
        return done(data["choices"][0]["message"]["content"])
    except Exception:
        raise SystemExit(f"unexpected vision response: {json.dumps(data)[:400]}")


def _call(cfg: dict[str, Any], prompt: str, png: Path, timeout: int = 240) -> str:
    """The unmetered form every older caller uses: the reply text only."""
    return ask(cfg, prompt, png, timeout=timeout)[0]


def _json_block(text: str) -> dict[str, Any]:
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    raw = fenced.group(1) if fenced else text
    start = raw.find("{")
    if start < 0:
        raise SystemExit(f"vision model returned no JSON object: {text[:300]}")
    # THE FIRST OBJECT, not the last brace. A reply that carries the answer and
    # then a second object (or a trailing fragment) used to fail as "Extra data"
    # and killed a whole journey (2026-11-11: first-run-new-user aborted at step 2
    # and the returning reader's session was never created).
    try:
        obj, _end = json.JSONDecoder().raw_decode(raw[start:])
        if isinstance(obj, dict):
            return obj
        raise ValueError(f"top-level JSON is {type(obj).__name__}, not an object")
    except Exception as exc:
        try:
            return json.loads(raw[start:raw.rfind("}") + 1])
        except Exception:
            raise SystemExit(f"vision model returned invalid JSON: {exc}")


# --------------------------------------------------------------------------- #
# the prompt
# --------------------------------------------------------------------------- #
def build_prompt(project: Path, scene: dict[str, Any], brief: str = "") -> str:
    from .design import extract_design_tokens
    from .marketing_asset_generator import app_accent

    tokens = extract_design_tokens(project)
    accent = app_accent(project) or tokens.get("primary_accent")
    has, has_not = capabilities(project)
    numbers = allowed_numbers(project)

    return f"""You are art-directing ONE Google Play store screenshot for {product_name(project)}.

The image attached is the REAL app screen that will appear in this poster. Read it:
note its background colour, its accent colour, whether it is a list, a canvas, a
form or a dashboard, and where the visual weight sits. Design the poster AROUND
this screen — you are not drawing it and must not describe changes to it.

Return ONLY a JSON object, no prose, with exactly this shape:

{{
  "canvas": {{"w": {CANVAS_W}, "h": {CANVAS_H}}},
  "phone":  {{"x": <int>, "y": <int>}},
  "badge":  {{"x": <int>, "y": <int>, "size": <int 20-34>, "align": "left"|"center", "color": "accent"|"muted"}},
  "headline": {{"x": <int>, "y": <int>, "size": <int 72-120>, "maxWidth": <int>, "align": "left"|"center", "lines": <int 1-3>}},
  "sub":    {{"x": <int>, "y": <int>, "size": <int 28-40>, "maxWidth": <int>, "align": "left"|"center"}},
  "chips":  [{{"x": <int>, "y": <int>, "side": "left"|"right"}}],
  "palette": {{"background": "<hex>", "accent": "{accent}", "text": "<hex>", "muted": "<hex>"}}
}}

Hard rules, checked by a program after you answer:
- The phone screen is EXACTLY {SCREEN_W}x{SCREEN_H} and it is placed at phone.x, phone.y.
  So {SCREEN_W} must fit in {CANVAS_W} and {SCREEN_H} in {CANVAS_H}: the phone can be at
  most {CANVAS_W - SCREEN_W}px from the left edge and {CANVAS_H - SCREEN_H}px from the top.
- NO text block and NO chip may overlap the phone rectangle. Everything is laid out
  beside or above it. Overlapping the screen hides the app you are advertising.
- The headline is the hero: size 72-120, and maxWidth must be wide enough for the
  words to break at spaces (roughly 8px of width per font-size point per word).
- Every block's x is the LEFT edge of that block's box, and x + maxWidth must stay
  within {CANVAS_W} — copy that runs off the canvas is cropped in the store listing.
  align only positions the text INSIDE the box; it never moves the box.
- Use the accent from the screenshot for accents; use the project's {tokens.get("headline_font")}
  for the headline and {tokens.get("body_font")} for body copy.

Store listing facts — do not invent beyond these:
{chr(10).join("- " + c for c in has) or "- (none)"}
Never imply: {", ".join(has_not) or "nothing"}. Never print a number outside: {", ".join(numbers) or "none"}.

This scene's copy:
  badge:    {scene.get("badge") or ""}
  headline: {scene.get("headline") or ""}
  sub:      {scene.get("sub") or ""}

Composition direction:
{brief.strip() or "Take a position: an asymmetric composition where the headline owns the space the phone does not."}
"""


# --------------------------------------------------------------------------- #
# layout -> HTML (the renderer is the only thing that draws pixels)
# --------------------------------------------------------------------------- #
def _num(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(round(float(value)))
    except Exception:
        return default
    return max(lo, min(hi, n))


def normalize(layout: dict[str, Any], tokens: dict[str, str]) -> dict[str, Any]:
    """Clamp a model's numbers into the canvas, and snap the phone onto the slot.

    Called before rendering and before validation: the model is asked for a legal
    layout, but a layout that is merely *almost* legal is cheaper to clamp than to
    re-ask for, and the verifier still refuses anything that is wrong.
    """
    phone = layout.get("phone") or {}
    # The bezel is drawn 22px outside the screen, so the screen must stop 22px short
    # of the edge or the phone is cropped by the canvas.
    px = _num(phone.get("x"), 270, BEZEL_PAD, CANVAS_W - SCREEN_W - BEZEL_PAD)
    py = _num(phone.get("y"), 800, 0, CANVAS_H - SCREEN_H)

    out: dict[str, Any] = {"canvas": {"w": CANVAS_W, "h": CANVAS_H},
                           "phone": {"x": px, "y": py}}
    for key, default_size, lo, hi in (("badge", 26, 18, 40), ("headline", 92, 60, 140),
                                      ("sub", 34, 24, 44)):
        block = layout.get(key) or {}
        mw = _num(block.get("maxWidth"), 620, 240, CANVAS_W - 40)
        align = "center" if str(block.get("align")) == "center" else "left"
        x = _num(block.get("x"), 80, 0, CANVAS_W - 40)
        # The box is painted from its LEFT edge, and it must fit: a 1420px headline
        # at x=810 ran 610px past the right edge and shipped a store screenshot whose
        # first words were cropped, because the old clamp only bounded x, never x+width.
        # A model (or a hand-edit) answering a CENTRED block gives that block's centre,
        # which is the same number only when the block is as wide as the canvas — so an
        # overflowing centred block is re-read as a centre instead of being pushed right.
        if align == "center" and x + mw > CANVAS_W:
            x = int(round(x - mw / 2))
        out[key] = {
            "x": max(0, min(x, CANVAS_W - mw)),
            "y": _num(block.get("y"), 240, 0, CANVAS_H - 120),
            "size": _num(block.get("size"), default_size, lo, hi),
            "maxWidth": mw,
            "align": align,
        }
    chips = []
    for chip in (layout.get("chips") or [])[:3]:
        chips.append({"x": _num(chip.get("x"), 80, 0, CANVAS_W - 220),
                      "y": _num(chip.get("y"), 2000, 0, CANVAS_H - 80)})
    out["chips"] = chips

    palette = layout.get("palette") or {}
    def colour(name: str, fallback: str) -> str:
        value = str(palette.get(name) or "")
        return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else fallback
    out["palette"] = {
        "background": colour("background", tokens.get("surface_base", "#0D0D0D")),
        "accent": colour("accent", tokens.get("primary_accent", "#E8442A")),
        "text": colour("text", "#FFFFFF"),
        "muted": colour("muted", "#9A9A9A"),
    }
    return out


def overlaps_phone(layout: dict[str, Any]) -> list[str]:
    """Text blocks that sit on the screenshot — refused before rendering, so the
    reason names the block instead of a rendered rectangle."""
    px, py = layout["phone"]["x"], layout["phone"]["y"]
    bad = []
    for key in ("badge", "headline", "sub"):
        block = layout[key]
        if (block["x"] < px + SCREEN_W and block["x"] + block["maxWidth"] > px
                and block["y"] < py + SCREEN_H and block["y"] + block["size"] * 3 > py):
            bad.append(key)
    for i, chip in enumerate(layout["chips"]):
        if (chip["x"] < px + SCREEN_W and chip["x"] + 220 > px
                and chip["y"] < py + SCREEN_H and chip["y"] + 60 > py):
            bad.append(f"chip{i + 1}")
    return bad


def _stack_text(L: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
    """Flow the copy: the model sets where the column starts and how big each
    element is; the renderer decides y, because only it knows how the text wrapped.

    Letting the model place all three y-values is what produced a sub-headline
    sitting exactly on the headline's last line — a class of bug no prompt fixes,
    because the model cannot measure the font it never renders.
    """
    import math

    def lines(text: str, size: int, width: int) -> int:
        chars = max(8, int(width / (size * 0.52)))
        return max(1, math.ceil(len(text or "") / chars))

    badge, head, sub = L["badge"], L["headline"], L["sub"]
    y = badge["y"]
    badge["y"] = y
    y += int(badge["size"] * 2.0)
    head["y"] = y
    y += int(lines(scene.get("headline") or "", head["size"], head["maxWidth"])
              * head["size"] * 1.08) + int(head["size"] * 0.34)
    sub["y"] = y
    return L


def backdrop_css(backdrop: Path | None) -> str:
    """A generated backdrop as a full-bleed plate.

    This is where an image model is allowed to contribute: it paints a texture
    nothing has to be true about. It is never allowed near the screenshot, because
    every image model repaints app UI (observed: a Gemini poster whose cards,
    spacing and supporting line all differed from the render it was given).
    """
    if backdrop is None or not backdrop.is_file():
        return ""
    import base64 as _b64
    data = _b64.b64encode(backdrop.read_bytes()).decode()
    return ("position:absolute;inset:0;background:"
            "url(data:image/png;base64," + data + ") center/cover no-repeat;")


def _font_stack(name: str, kind: str) -> str:
    """A webfont WITH a fallback that keeps the poster's voice.

    Chrome captures the frame when the document loads, and a Google Font that has
    not arrived by then is silently replaced by the browser's default — observed as
    a serif hero headline beside two sans-serif ones in the same listing, from a
    single failed font fetch. The fallback is a similar face, never `serif`.
    """
    name = (name or "").strip().strip("'\"")
    if not name:
        return {"mono": "ui-monospace, SFMono-Regular, monospace",
                "display": "'Arial Narrow', Impact, Haettenschweiler, sans-serif",
                "body": "system-ui, -apple-system, Arial, sans-serif"}[kind]
    tail = {"mono": "ui-monospace, SFMono-Regular, monospace",
            "display": "'Arial Narrow', Impact, Haettenschweiler, sans-serif",
            "body": "-apple-system, system-ui, Arial, sans-serif"}[kind]
    return f"'{name}', {tail}"


def render_html(project: Path, scene: dict[str, Any], screen_png: Path,
                layout: dict[str, Any], backdrop: Path | None = None) -> str:
    from .design import extract_design_tokens
    tokens = extract_design_tokens(project)
    L = normalize(layout, tokens)
    L = _stack_text(L, scene)
    p = L["palette"]
    ph = L["phone"]
    label_font = _font_stack(tokens.get("label_font", ""), "mono")
    body_font = _font_stack(tokens.get("body_font", ""), "body")
    head_font = _font_stack(tokens.get("headline_font", ""), "display")
    chips = "".join(
        f'<span data-slot="chip" style="position:absolute;left:{c["x"]}px;top:{c["y"]}px;'
        f'font-family:{label_font};font-size:20px;'
        f'letter-spacing:.14em;text-transform:uppercase;color:{p["accent"]};'
        f'border:1px solid {p["accent"]}55;padding:8px 14px;border-radius:6px">'
        f'{c.get("text", "")}</span>'
        for c in L["chips"])

    def block(key: str, tag: str, weight: int, family: str, transform: str = "") -> str:
        b = L[key]
        return (f'<{tag} data-slot="{key}" style="position:absolute;left:{b["x"]}px;top:{b["y"]}px;'
                f'width:{b["maxWidth"]}px;font-size:{b["size"]}px;font-weight:{weight};'
                f'line-height:1.06;text-align:{b["align"]};'
                f'font-family:{family};{transform}">{scene.get(key) or ""}</{tag}>')

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<!-- {MARKER}: layout from the vision model, pixels from this renderer -->
<link href="https://fonts.googleapis.com/css2?family=Anton&family=Barlow+Condensed:wght@400;600&family=Inter:wght@400;600&family=Space+Grotesk:wght@700&family=JetBrains+Mono:wght@500;700&display=swap" rel="stylesheet">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: {CANVAS_W}px; height: {CANVAS_H}px; overflow: hidden; }}
  .poster-canvas {{ position: relative; width: {CANVAS_W}px; height: {CANVAS_H}px;
    background: {p["background"]}; color: {p["text"]};
    font-family: {body_font}; }}
  .aura {{ position: absolute; left: {ph["x"] - 260}px; top: {ph["y"] - 260}px;
    width: {SCREEN_W + 520}px; height: {SCREEN_H + 520}px; border-radius: 50%;
    background: radial-gradient(circle, {p["accent"]}22 0%, transparent 62%); }}
  .bezel {{ position: absolute; left: {ph["x"] - 22}px; top: {ph["y"] - 22}px;
    width: {SCREEN_W + 44}px; height: {SCREEN_H + 44}px; border-radius: 76px;
    background: linear-gradient(180deg, #232323, #111); padding: 22px;
    box-shadow: 0 40px 90px rgba(0,0,0,.85), 0 0 0 1px #ffffff14; }}
  #devteam-screen {{ display: block; width: {SCREEN_W}px; height: {SCREEN_H}px;
    object-fit: none; border-radius: 56px; }}
</style></head>
<body><div class="poster-canvas">
  {('<div class="plate" style="' + backdrop_css(backdrop) + '"></div>') if backdrop else '<div class="aura"></div>'}
  {block("badge", "span", 700, label_font, "letter-spacing:.16em;text-transform:uppercase;")}
  {block("headline", "h1", 700, head_font)}
  {block("sub", "p", 400, body_font)}
  {chips}
  <div class="bezel"><img id="{SCREEN_ID}" width="{SCREEN_W}" height="{SCREEN_H}"
    src="data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='{SCREEN_W}' height='{SCREEN_H}'><rect width='{SCREEN_W}' height='{SCREEN_H}' fill='%23101010'/></svg>"
    alt="app screenshot"></div>
</div></body></html>"""


# --------------------------------------------------------------------------- #
# entry point used by the CLI
# --------------------------------------------------------------------------- #
def propose(project: Path, scene: dict[str, Any], screen_png: Path,
            brief: str = "", log: Any = None) -> dict[str, Any]:
    from .design import extract_design_tokens
    cfg = config()
    if log:
        log(f"  vision model: {cfg['model']} @ {cfg['base_url']}  (screenshot: {screen_png.name})")
    raw = _call(cfg, build_prompt(project, scene, brief), screen_png)
    layout = normalize(_json_block(raw), extract_design_tokens(project))
    bad = overlaps_phone(layout)
    if bad:
        raise SystemExit("the vision model placed " + ", ".join(bad)
                         + " over the screenshot — re-run, or edit the layout with --layout")
    if log:
        log(f"  layout: phone at {layout['phone']['x']},{layout['phone']['y']}"
            f" · headline {layout['headline']['size']}px at {layout['headline']['x']},{layout['headline']['y']}")
    return layout


def prepare_backdrop(backdrop: Path) -> dict[str, Any]:
    """Every image model stamps its mark somewhere. Strip it before it can ship.

    Not optional and not a warning: a vendor watermark on a store listing is an
    advert on the owner's product. `plate_clean` heals the corner and proves the
    mark is gone; a plate it cannot clean is refused rather than shipped.
    """
    from .plate_clean import clean
    info = clean(backdrop)
    if info.get("status") == "REJECTED":
        raise SystemExit(f"backdrop refused: {info.get('error')}")
    if info.get("status") != "OK":
        raise SystemExit(f"backdrop could not be checked: {info.get('error')}")
    info["source"] = str(backdrop)
    return info


def render_to(project: Path, scene: dict[str, Any], screen_png: Path,
              layout: dict[str, Any], out_html: Path,
              backdrop: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    from .storefront_frames import _set_screen_src, guard_slot
    plate = None
    if backdrop is not None:
        plate = prepare_backdrop(backdrop)
        backdrop = Path(plate["file"])
    html = guard_slot(_set_screen_src(
        render_html(project, scene, screen_png, layout, backdrop),
        screen_png.resolve().as_uri()))
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html)
    return out_html, plate


# --------------------------------------------------------------------------- #
# the browser step: Gemini paints a plate, never the screen
# --------------------------------------------------------------------------- #
def gemini_backdrop_prompt(project: Path, scene: dict[str, Any] | None = None,
                           brief: str = "", direction: str = "") -> str:
    """The exact text to paste into Gemini (browser) for a backdrop plate.

    Gemini in the browser is the only image model this machine can reach for free,
    and it is genuinely good at one job: an atmospheric plate. It is not allowed
    the screen — it repaints app UI, and its output is 572x1024, which is a
    background at 2.8x upscale, not a screenshot.

    The plate is soft light and glow, so upscaling costs nothing visible; the
    phone, the copy and the screenshot are all drawn by the renderer at full size.
    """
    from .design import extract_design_tokens
    tokens = extract_design_tokens(project)
    base = tokens.get("surface_base", "#0D0D0D")
    accent = tokens.get("primary_accent", "#E8442A")
    focus = brief.strip() or "lower right"
    # The glow is the BRAND's glow. It used to be the literal words "deep-red",
    # which was one project's palette baked into a generic prompt: every other app
    # got a red halo under its teal/purple/blue accent (observed on a teal app).
    return (
        f"Create a plain vertical BACKGROUND PLATE, 9:16 portrait, for a Google Play "
        f"store screenshot of {product_name(project)}. Fill the whole frame with a "
        f"near-black background ({base}), one subtle radial glow in the brand accent "
        f"({accent}) towards the {focus}, soft diagonal light streaks from the opposite "
        f"corner, very fine film grain and a faint vignette. The accent colour is {accent}.\n\n"
        "It must be completely empty: NO text, NO letters, NO phone, NO app interface, "
        "NO icons, NO logos, NO sparkles, NO products. Just an abstract dark backdrop. "
        "Keep the bottom-right corner plain and dark.\n\n"
        "The output is used as a plate behind a phone mockup drawn by code, so it only "
        "needs to read as light and texture — it never contains the app."
        + (f"\n\nDIRECTION (from docs/storefront-direction.json): {direction}" if direction.strip() else "")
    )
