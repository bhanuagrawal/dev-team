"""One deterministic command for the whole storefront asset pass.

Why this exists
---------------
The pass used to be four prose steps an agent had to remember and chain by hand:
render → review → compose the frame (Stitch or the vision model, with a plate from
Gemini) → composite → publish. Every step was documented somewhere, and an agent
that skipped one still produced a plausible-looking result: the release shipped
the BUILTIN frame template while the contract required a composed one, because
nothing in the pipeline demanded it.

This module is that demand. It runs the steps in the only order that works, and it
REFUSES to continue when an input the workflow requires is missing — a missing
plate or a missing editorial review is a stop, never a silent default.

Determinism
-----------
Two inputs really are nondeterministic — the vision model's layout and Chrome's
font/antialiasing timing — so "byte-identical every run" is not on offer. What is
on offer, and what this command enforces:

  * one entry point: there is no way to run the steps out of order or partially;
  * the layout is SAVED and reused (`--layout` or the saved copy), so a re-run
    re-adopts the same composition instead of asking a model again;
  * the plate is SAVED and reused, so a re-run does not repaint the art;
  * the builtin template requires an explicit `--builtin` (it is never a fallback),
    and the command says so in its summary when it was chosen;
  * every refusal names the exact command that unblocks it.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any


# Play allows 2-8 phone screenshots. The owner's rule is stricter: a listing needs at
# least four, because two frames cannot show what the app is, how it works, that it
# works, and who is in control — the last of those was the frame that was missing
# when the listing shipped three.
MIN_SCREENSHOTS = 4


def _say(log, text: str) -> None:
    if log:
        log(text)


def _fail(status: str, error: str, hint: str = "") -> dict[str, Any]:
    return {"status": status, "error": error, "hint": hint}


def rank_prefixed(name: str) -> bool:
    """True for a file this pipeline names (`01_hero.png`), never for a hand-added one."""
    import re

    return bool(re.match(r"^\d{2,}_[A-Za-z0-9_-]+\.(png|jpg|jpeg)$", name))


def _saved(project: Path, name: str, suffix: str) -> Path:
    return project / ".pipeline/storefront_frames" / f"{suffix}-{name}.json"


def gemini_plate(project: Path, name: str, prompt: str, log=None) -> Path | None:
    """Ask Gemini (browser) for the backdrop plate and save the PNG.

    The browser runs via headless Playwright or the active agent host's browser
    control (Antigravity browser subagent, Claude browser control, or OpenCode
    browser-control): no API key, no image model that repaints the app. The
    generated image is a PLATE only — soft light behind the phone — which is why
    its 572x1024 output is fine.

    Best-effort by design: Gemini's web UI is not a stable API, so a failure here
    is a clear message with the manual path (`--plate <saved.png>`), never a
    half-composed frame.
    """
    out = project / ".pipeline/storefront_frames" / f"plate-{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file():
        _say(log, f"  plate: reusing {out.name} ({out.stat().st_size // 1024} KB)")
        return out
    script = f"""
    const out = {json.dumps(str(out))};
    const pages = context.pages().filter(p => p.url().includes("gemini.google.com"));
    const page = pages[0] || await context.newPage();
    if (!pages.length) await page.goto("https://gemini.google.com/app", {{ waitUntil: "domcontentloaded" }});
    await page.bringToFront();
    // Only an image that was NOT on the page before the prompt counts as painted.
    // The old loop took the page's LAST blob image, which a resumed conversation
    // already had — so a chat with an earlier plate satisfied it instantly and the
    // run reported "Gemini painted" without anything being generated.
    const before = new Set(await page.locator("img[src^='blob:'], img[src^='data:image']")
      .evaluateAll(els => els.map(e => e.getAttribute("src"))));
    const composer = page.locator("rich-textarea [contenteditable='true'], [contenteditable='true']").first();
    await composer.click();
    await composer.fill({json.dumps(prompt)});
    await page.waitForTimeout(400);
    await page.keyboard.press("Enter");
    const start = Date.now();
    let src = null;
    while (Date.now() - start < 180000) {{
      const srcs = await page.locator("img[src^='blob:'], img[src^='data:image']")
        .evaluateAll(els => els.map(e => e.getAttribute("src")));
      const fresh = srcs.filter(s => s && !before.has(s));
      if (fresh.length) {{ src = fresh[fresh.length - 1]; break; }}
      await page.waitForTimeout(2000);
    }}
    if (!src) return {{ ok: false, error: "no NEW image appeared after the prompt" }};
    const data = await page.evaluate(async (src) => {{
      const img = new Image();
      img.src = src;
      await img.decode();
      const c = document.createElement("canvas");
      c.width = img.naturalWidth; c.height = img.naturalHeight;
      c.getContext("2d").drawImage(img, 0, 0);
      return {{ data: c.toDataURL("image/png"), w: c.width, h: c.height }};
    }}, src);
    const b64 = data.data.split(",")[1];
    fs.writeFileSync(out, Buffer.from(b64, "base64"));
    return {{ ok: true, path: out, w: data.w, h: data.h }};
    """
    try:
        from . import gemini_browser

        res = gemini_browser.execute(script, timeout=420, log=log)
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        return None
    if res.returncode != 0:
        return None
    try:
        payload = json.loads(res.stdout)
    except Exception:
        return None
    if not (payload.get("ok") and payload.get("value", {}).get("ok")):
        return None
    if out.is_file() and out.stat().st_size > 10_000:
        _say(log, f"  plate: Gemini painted {out.name} ({out.stat().st_size // 1024} KB)")
        return out
    return None


def _frame_name(scene: dict[str, Any]) -> str:
    """The poster a scene gets when it authors its own: its id without the rank.

    One frame per scene is the default because each scene argues something
    different (direction `copy_angle`) and a plate is prompted per argument.
    Sharing one poster across a listing was observed: three screenshots, one
    Gemini prompt, the same backdrop behind a calm home screen, a pause and a
    dashboard.
    """
    from .storefront_frames import slug

    base = re.sub(r"^\d+[-_\s]+", "", str(scene.get("id") or ""))
    return slug(base or scene.get("id") or "frame")


def _compose_scene(project: Path, scene: dict[str, Any], name: str, *,
                   direction, sd, sfr, sp, vl, plate: str | None, gemini: bool,
                   layout: str | None, brief: str, force: bool, log) -> dict[str, Any]:
    """Plate → layout → adopt for ONE scene. Returns {} on success, a refusal otherwise."""
    png = project / ".pipeline/storefront_scenes" / f"{scene['id']}.png"
    if not png.is_file():
        return _fail("ERROR", f"no render at {png.relative_to(project)}")
    plate_path = Path(plate).expanduser() if plate else None
    if plate_path and not plate_path.is_file():
        return _fail("BLOCKED", f"no plate at {plate_path}")
    if not plate_path:
        saved = project / ".pipeline/storefront_frames" / f"plate-{name}.png"
        if saved.is_file():
            plate_path = saved
    if not plate_path and gemini:
        prompt = vl.gemini_backdrop_prompt(
            project, scene, brief=brief, direction=sd.plate_brief(direction, scene))
        (project / ".pipeline").mkdir(parents=True, exist_ok=True)
        (project / ".pipeline" / f"gemini-backdrop-{name}.txt").write_text(prompt)
        plate_path = gemini_plate(project, name, prompt, log=log)
    if not plate_path:
        return _fail(
            "BLOCKED", f"no backdrop plate for frame '{name}' ({scene.get('id')})",
            f"the poster is a designed deliverable, not the builtin default: pass --gemini "
            f"to paint one in the browser (Gemini) per scene, or "
            f"`devteam storefront-scenes {project.name} --gemini-brief --frame-scene "
            f"{scene.get('id')}` and save it to "
            f".pipeline/storefront_frames/plate-{name}.png, or --builtin to ship the plain "
            f"template deliberately")
    _say(log, f"  {scene.get('id')}: plate {plate_path.name} "
              f"({plate_path.stat().st_size // 1024} KB) -> frame:{name}")
    layout_path = Path(layout) if layout else _saved(project, name, "layout")
    if layout_path and layout_path.is_file():
        payload = json.loads(layout_path.read_text())
        _say(log, f"  {scene.get('id')}: layout reusing {layout_path.name} (deterministic re-run)")
    else:
        _say(log, f"  {scene.get('id')}: layout from the vision model")
        framed_brief = sd.layout_brief(direction, scene)
        if brief.strip():
            framed_brief += "\nExtra brief: " + brief.strip()
        payload = vl.propose(project, scene, png, brief=framed_brief, log=log)
        layout_path = _saved(project, name, "layout")
        layout_path.parent.mkdir(parents=True, exist_ok=True)
        layout_path.write_text(json.dumps(payload, indent=2) + "\n")
        _say(log, f"  layout saved -> {layout_path.relative_to(project)} (hand-editable)")
    staged = project / ".pipeline/storefront_frames" / f"vision-{name}.html"
    staged_path, cleaned = vl.render_to(project, scene, png, payload, staged, backdrop=plate_path)
    if cleaned and cleaned.get("removed"):
        box = cleaned.get("box") or [0, 0, 0, 0]
        _say(log, f"  plate watermark healed at {box[0]},{box[1]}")
    adopted = sfr.adopt(project, name, staged_path.read_text(),
                        source=f"vision:{vl.config()['model']}", force=force)
    if adopted.get("status") != "OK":
        return _fail(adopted.get("status", "ERROR"),
                     "; ".join(adopted.get("issues") or []) or "adopt refused")
    sfr.assign(project, str(scene["id"]), name)
    return {}


def _record_composition(project: Path, path: str, why: str = "", flags: list[str] | None = None,
                        chat: str | None = None, watermark: dict[str, dict[str, Any]] | None = None,
                        painted: int | None = None, owner_approved: bool = False,
                        painter: str | None = None,
                        grade: dict[str, Any] | None = None, log=None) -> None:
    """Write HOW the listing's frames were made into the frames registry.

    A listing that reaches Play must be able to say whether the image model
    painted it or code composed it, and — for code — who decided that and why.
    Without this record the two paths are indistinguishable afterwards, which is
    exactly how a fallback shipped as if it were the rule's path.
    """
    from . import storefront_frames as sfr
    from .core import now_iso

    registry = sfr.load_registry(project)
    previous = registry.get("composition") or {}
    # A run that REUSES cached posters painted nothing, so it has no chat of its
    # own: dropping the link to the chat that did paint them destroyed the only
    # provenance the listing had (observed 2026-11-01 — the record went from the
    # real chat URL to ""). A new chat wins; otherwise the old one stands.
    registry["composition"] = {
        "path": path,
        "flags": flags or [],
        "why": (why or "").strip(),
        "chat": chat or previous.get("chat") or "",
        # WHICH signed-in model painted the frames (chatgpt | gemini). The record
        # must not claim Gemini after the owner asked for ChatGPT first — the
        # provenance of a model-painted listing is a fact about the file on disk.
        "painter": painter or previous.get("painter") or "",
        "painted": painted if painted is not None else previous.get("painted", 0),
        "watermark": watermark or {},
        # Code composition is the exception, and the exception is the owner's to
        # grant. Recording it here (not only in the command line) is what lets the
        # publish gate and `devteam asks` see whether consent exists.
        "owner_approved": bool(owner_approved),
        # The tone map applied on the way to Play: without it "why does this frame
        # look different from the poster in .pipeline" has no answer on disk.
        "grade": grade or {},
        "at": now_iso(),
    }
    # The two records must not disagree about how the frames were made: a poster
    # listing has no code-composed frame assignments, so a stale `assign` (left by
    # an earlier code run) is cleared rather than left to contradict `path`.
    if path == "poster":
        registry["assign"] = {}
    sfr.save_registry(project, registry)
    if log:
        log(f"  composition path: {path}" + (f" ({', '.join(flags)})" if flags else "")
            + (f" — why: {why.strip()}" if (why or "").strip() else "")
            + (" — owner approved" if owner_approved else ""))


RUN_STATE_REL = ".pipeline/storefront_run.json"


def _state_path(project: Path) -> Path:
    return project / RUN_STATE_REL


def _read_state(project: Path) -> dict[str, Any]:
    import json as _json

    try:
        return _json.loads(_state_path(project).read_text()) or {}
    except Exception:
        return {}


def _write_state(project: Path, record: dict[str, Any]) -> None:
    import json as _json

    path = _state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json.dumps(record, indent=2) + "\n")


def _pid_alive(pid: int) -> bool:
    import os as _os

    if pid <= 0:
        return False
    try:
        _os.kill(pid, 0)
        return True
    except OSError:
        return False


def run_begin(project: Path, path: str, log=None) -> dict[str, Any]:
    """Open a run record, and SAY SO when the previous one died mid-flight.

    A long command has no way to tell "still painting" from "the process is
    gone": an agent that started this in the background and ended its turn left
    no trace, and the next reader could not tell a killed run from one that never
    began (observed 2026-11-01 — a subagent reported "build is running" and the
    process was already dead). The record names the pid and the step, so the next
    invocation — or `devteam storefront-status` — can see the interruption and
    resume, instead of guessing.
    """
    import os as _os

    from .core import now_iso

    previous = _read_state(project)
    if previous.get("status") == "running" and not _pid_alive(int(previous.get("pid") or 0)):
        previous["status"] = "interrupted"
        previous["interrupted_at"] = now_iso()
        _write_state(project, previous)
        if log:
            log(f"! the previous storefront run died at step '{previous.get('step')}' "
                f"(started {previous.get('started_at')}, pid {previous.get('pid')} is gone) "
                f"— nothing was published; a re-run continues from the caches")
    record = {"pid": _os.getpid(), "status": "running", "path": path, "step": "start",
              "started_at": now_iso()}
    _write_state(project, record)
    return previous


def run_step(project: Path, step: str) -> None:
    """Mark progress, so an interrupted run names the step it died on."""
    record = _read_state(project)
    if record.get("status") != "running":
        return
    record["step"] = step
    _write_state(project, record)


def run_end(project: Path, result: dict[str, Any] | None, log=None) -> None:
    from .core import now_iso

    record = _read_state(project)
    record.update({
        "status": "ok" if (result or {}).get("status") == "OK" else "failed",
        "finished_at": now_iso(),
        "result": {k: (result or {}).get(k) for k in
                   ("status", "error", "score", "frame", "order", "chat")},
    })
    _write_state(project, record)


def resolve_path(*, frame: str = "auto", plate: str | None = None, gemini: bool = False,
                 layout: str | None = None, frame_html: str | None = None,
                 builtin: bool = False, poster: bool = False, why: str = "",
                 owner_approved: bool = False) -> dict[str, Any]:
    """Which composition path this run takes — and whether the choice is legal.

    ONE definition, used by the build and by `--plan`, so "what will this do?"
    and "what did it do?" can never disagree. The rule's path is the poster:
    Gemini paints the whole asset from the real render, one prompt per scene.
    Everything else is a fallback for type that must stay pixel-crisp, and a
    fallback is a DECISION: it carries a reason, it is recorded, and publish
    refuses one without it. This used to be the other way round — no flag fell
    through to the code path, which then asked the caller to pick between
    --plate, --gemini and --builtin; a run picked one, and four code-composed
    frames shipped as if they were the poster (observed 2026-11-01).
    """
    flags: list[str] = []
    if builtin:
        flags.append("--builtin")
    if gemini:
        flags.append("--gemini")
    if plate:
        flags.append("--plate")
    if frame_html:
        flags.append("--frame-html")
    if layout:
        flags.append("--layout")
    if frame and frame not in ("", "auto"):
        flags.append(f"--frame {frame}")
    fallback = bool(flags)
    if fallback and poster:
        return {"ok": False, "path": "code", "flags": flags,
                "why": "--poster and a code-composed frame are exclusive",
                "hint": f"asked for both: --poster and {', '.join(flags)}. The poster IS the "
                        "marketing image; a code-composed frame replaces it. Pick one."}
    if fallback and not why.strip():
        return {"ok": False, "path": "code", "flags": flags,
                "why": "a code-composed frame needs a stated reason",
                "hint": "the rule's path is --poster (Gemini paints the whole asset from the "
                        "app's own render). A code-composed frame — " + ", ".join(flags) + " — "
                        "is the exception for type that must stay pixel-crisp, so it needs "
                        "--why \"<what must be crisp and why the poster cannot do it>\". The "
                        "reason is recorded and the publish gate reads it."}
    # WHICH PATH IS BETTER-LOOKING IS NOT THE AGENT'S CALL. The owner prefers the
    # painted listing (2026-11-04: "its quality is 100x better") and an agent had
    # switched the whole listing to code-composed frames on its own judgement, so
    # the exception is now an OWNER decision that has to be stated in the command.
    # A reason is not an approval: --why explains, --owner-approved records consent.
    if fallback and not owner_approved:
        return {"ok": False, "path": "code", "flags": flags,
                "why": "a code-composed frame needs the OWNER's decision, not the agent's",
                "hint": ("Ask the owner first: \"the painted listing is the rule's path, and "
                         "these frames would be drawn by code instead (" + ", ".join(flags) +
                         ") — do you want that?\" Only with a yes may the run add "
                         "--owner-approved; the approval is recorded in "
                         "docs/storefront-frames.json and store-publish refuses a "
                         "code-composed listing without it.")}
    return {"ok": True, "path": "code" if fallback else "poster", "flags": flags,
            "why": why.strip(), "hint": ""}


def build(project: Path, *, frame: str = "auto", plate: str | None = None,
          gemini: bool = False, layout: str | None = None,
          frame_html: str | None = None, stitch_source: str = "",
          brief: str = "", builtin: bool = False, force: bool = False,
          poster: bool = False, strict: bool = False, publish: bool = False,
          why: str = "", owner_approved: bool = False, screens: str = "",
          log=None) -> dict[str, Any]:
    from . import asset_critic, storefront_brand as sbf
    from . import storefront_direction as sd, storefront_frames as sfr
    from . import storefront_preview as sp, storefront_review as sr, vision_layout as vl

    # 0 — WHICH PATH (see resolve_path): poster by default, fallback only with a reason.
    choice = resolve_path(frame=frame, plate=plate, gemini=gemini, layout=layout,
                          frame_html=frame_html, builtin=builtin, poster=poster, why=why,
                          owner_approved=owner_approved)
    if not choice["ok"]:
        return _fail("BLOCKED", choice["why"], choice["hint"])
    fallback_flags = choice["flags"]
    poster = choice["path"] == "poster"
    if poster and log:
        log("~ composition: --poster (the signed-in image model paints each frame from "
            "the real render; ChatGPT first, Gemini as fallback)")

    # 1 — the spec is the project's, and it must exist before anything renders.
    spec_file = project / sp.SPEC_REL
    if not spec_file.is_file():
        return _fail("BLOCKED", f"no {sp.SPEC_REL}",
                     f"devteam storefront-scenes {project.name} --scaffold")
    # The RENDER comes from origin/main, so the copy, the order and the direction
    # must come from the same bytes. Reading them from the checkout let a checkout
    # two commits behind supply scene copy that the render had already renamed —
    # four fresh renders combined with posters painted from the old words, and the
    # run reporting success (observed 2026-11-04). A checkout is a cache, never
    # the source of what a listing says.
    tree = sp._delivery_tree(project, log=log)
    spec_source = tree if (tree / sp.SPEC_REL).is_file() else project
    if spec_source is tree and spec_source != project:
        local = spec_file.read_bytes()
        if local != (tree / sp.SPEC_REL).read_bytes():
            _say(log, f"~ spec: reading {sp.SPEC_REL} from origin/main (the checkout copy "
                      "differs and is not what this render describes)")
    spec = sp.load_spec(spec_source, create=False)
    scenes = spec.get("scenes") or []

    # 2 — an editorial review decides order and cuts. No review, no listing.
    review = sr.load_review(spec_source, spec)
    if not review:
        return _fail("BLOCKED", "no editorial review",
                     f"devteam storefront-scenes {project.name} --review --apply <review.json>")

    # 2a — how many frames ship. This is a gate, not advice: a run that would ship
    # fewer than MIN_SCREENSHOTS stops before it renders anything.
    shipping = [s for s in sr.ordered_scenes(spec, review)]
    if len(shipping) < MIN_SCREENSHOTS:
        cut = ", ".join(sorted(sr.rejected_ids(review))) or "none"
        return _fail(
            "BLOCKED",
            f"{len(shipping)} screenshot(s) ship, the listing needs at least {MIN_SCREENSHOTS}",
            f"add scene(s) to {sp.SPEC_REL} (id, badge, headline, sub, composable), re-run "
            f"`devteam storefront-scenes {project.name} --scaffold --render`, then record a review "
            f"that keeps them: `devteam storefront-scenes {project.name} --review --apply <json>` "
            f"(currently cut: {cut})")

    # 2b — the DIRECTION: what the listing is trying to say. Without it the poster
    # is undirected (a generic plate plus whatever the model proposes first), and
    # there is nothing to review the result against.
    direction = sd.load(spec_source, spec)
    if direction is None:
        raw = sd.load_raw(spec_source)
        if raw is None:
            return _fail("BLOCKED", "no listing direction",
                         f"devteam storefront-direction {project.name} --seed, fill the judgements "
                         f"(concept, audience, copy_angle, palette.emphasis, evidence), then "
                         f"--apply <file>")
        return _fail("BLOCKED", "the listing direction cannot drive a run",
                     "; ".join(sd.validate(raw, spec)[:3]))
    _say(log, f"~ direction: {direction.get('concept')}")

    # 3 — render the app's own composables (from origin/main, never a mock) —
    # unless the run supplies DEVICE captures, which are the same screens as the
    # device drew them (owner request 2026-11-17: seeded reader, live data).
    if screens:
        if not poster:
            return _fail("BLOCKED", "--screens feeds the poster path only",
                         "captured screens are the model's input; the code-composed paths "
                         "need the off-device render — drop --screens or the fallback flags")
        _say(log, f"~ render: device captures from {screens} (no off-device render)")
        rendered = sp.adopt_device_screens(project, shipping, Path(screens), log=log)
    else:
        run_step(project, "render")
        _say(log, "~ render: the app's own composables (origin/main)")
        rendered = sp.render_previews(project, log=log, tree=tree)
    if rendered.get("status") != "OK":
        return _fail(rendered.get("status", "ERROR"), rendered.get("error", "render failed"),
                     rendered.get("hint", ""))

    # 4 — the POSTER path: Gemini paints the whole asset from the real render.
    # This is the owner's chosen shape: the preview screen goes IN as an attachment
    # and the marketing image comes OUT, per scene, one prompt each.
    if poster:
        run_step(project, "poster")
        from . import storefront_poster as spt
        from . import storefront_review as sr
        ordered = sr.ordered_scenes(spec, review)
        listing = project / "distribution/listing/en-US/images/phoneScreenshots"
        listing.mkdir(parents=True, exist_ok=True)
        made = spt.generate_all(project, ordered, direction, log=log, extra=brief, force=force)
        if made.get("status") != "OK":
            missing = made.get("scene") or "<scene>"
            return _fail(
                made.get("status", "ERROR"), made.get("error", "posters not generated"),
                f"repaint ONE frame without spending the others: delete "
                f".pipeline/storefront_posters/poster-{missing}.png and its .json, then "
                f"re-run — every other frame is reused from cache; or drop a finished "
                f"image at .pipeline/storefront_posters/poster-{missing}.png")
        if log and not made.get("painted"):
            log(f"  poster: reused {len(ordered)} cached frame(s) — nothing was painted this run")
        if log and made.get("chat"):
            log(f"  chat: {made['chat']}")
        written = []
        watermark: dict[str, dict[str, Any]] = {}
        for rank, scene in enumerate(ordered, 1):
            poster_file = made["posters"].get(scene["id"])
            if not poster_file:
                return _fail("ERROR", f"no poster for {scene['id']}")
            # The heal is best-effort by default and REFUSING is the caller's choice
            # (`--strict`): the detector is a heuristic on a painted image, and a
            # false accusation used to throw away a good frame — a whole repaint out
            # of a daily image quota (observed 2026-11-04). The verdict is recorded
            # per frame either way, and the run says so in the log, so the owner is
            # never asked to trust a "healed" that was not measured.
            cleaned = spt.clean_poster(Path(poster_file), strict=strict)
            if cleaned.get("status") != "OK":
                return _fail(cleaned.get("status", "ERROR"),
                             cleaned.get("error", "the model's watermark could not be removed"),
                             "a vendor mark must not ship on the listing")
            if log:
                marker = "✓" if cleaned.get("verified", True) else "⚠"
                log(f"  {scene['id']}: {marker} watermark healed at {cleaned.get('box')} "
                    f"(residual {cleaned.get('residual')})"
                    + ("" if cleaned.get("verified", True) else
                       " — could not be proved clean; look at the corner, "
                       "or re-run with --strict to refuse outright"))
            watermark[str(scene["id"])] = {
                "verified": bool(cleaned.get("verified")),
                "residual": cleaned.get("residual"),
                "corner_mark": cleaned.get("corner_mark"),
            }
            name = f"{rank:02d}_{sr._slug(str(scene['id']))}.png"
            grade = spt.grade_of(spec)
            sized = spt.to_play_size(Path(cleaned.get("file") or poster_file), listing / name,
                                     grade=grade)
            if sized.get("status") != "OK":
                return _fail("ERROR", sized.get("error", "upscale failed"))
            if log:
                log(f"  ✓ {name} (Gemini {sized.get('upscaled_from')} -> Play {sized.get('size')})")
            written.append(name)
        # A frame the review no longer ships must LEAVE the listing. The code-composed
        # path does this; the poster path used to append, so a re-ordered review left
        # the old rank+slug files behind and they were uploaded as extra screenshots
        # (observed: six frames on Play for a four-frame review, and the critic still
        # said 95/100 because it only checks order, not extras).
        stale = [p for p in listing.glob("*.png")
                 if p.name not in written and rank_prefixed(p.name)]
        for p in stale:
            p.unlink()
        if stale and log:
            log("  − removed superseded frame(s): " + ", ".join(sorted(p.name for p in stale)))
        # THE LISTING CARRIES ITS OWN PROVENANCE ON THIS PATH TOO. `verify`,
        # `store-publish` and `store-readiness` all read `listing_freshness`, which
        # compares the PNGs on disk against a recorded block; only the code-composed
        # path recorded one. So a painted set shipped while the registry still
        # described the previous contactsheet listing, and the gate refused it as
        # "edited after it was drawn" at Play's size (observed 2026-11-18). Recorded
        # only after every frame was written, so a partial pass stamps nothing.
        recorded = sfr.record_listing(project, tree=tree)
        if log:
            log(f"  = listing provenance recorded ({len(recorded.get('files') or [])} "
                f"frame(s), {recorded.get('app_version') or 'version?'} @ "
                f"{str(recorded.get('ref_sha') or '')[:7]})")
        # The icon and the banner are brand assets too: the icon is an adopted
        # Stitch design and the banner is the owner's file — the team generates
        # neither (owner, 2026-11-23), and the gate refuses anything else.
        brand = sbf.ensure(project, log=log)
        if brand.get("status") != "OK":
            return _fail(brand.get("status", "ERROR"), brand.get("error", "brand assets failed"),
                         brand.get("hint", ""))

        report = asset_critic.review_store_assets(project)
        score = report.get("score", 0)
        _say(log, f"  critic: {score}/100")
        if report.get("hard_fail") or score < 80:
            return _fail("BLOCKED", f"critic {score}/100", "; ".join(report.get("issues") or [])[:400])
        out = {"status": "OK", "score": score, "frame": "painted-poster",
               "painter": made.get("painter"),
               "concept": direction.get("concept"),
               "order": [s["id"] for s in ordered],
               "screenshots": written, "chat": made.get("chat")}
        _record_composition(project, "poster", chat=made.get("chat"), log=log,
                            watermark=watermark, painted=made.get("painted"),
                            painter=made.get("painter"),
                            grade=spt.grade_of(spec))
        if publish:
            from .play_listing import publish_listing_assets
            out["publish"] = publish_listing_assets(project, dry_run=False, log=log)
        return out

    # 4b — the PLATE path: Gemini paints the backdrop, code draws phone and copy.
    if frame_html:
        _say(log, f"~ composition: adopting Stitch HTML ({Path(frame_html).name})")
        adopted = sfr.adopt(project, frame, Path(frame_html).read_text(), source=stitch_source, force=force)
        if adopted.get("status") != "OK":
            return _fail(adopted.get("status", "ERROR"), "; ".join(adopted.get("issues") or []) or "adopt refused")
    elif builtin:
        _say(log, "~ composition: BUILTIN template (explicit --builtin; not a designed frame)")
        for scene in scenes:
            sfr.assign(project, scene["id"], None)
    else:
        hero = scenes[0] if scenes else None
        if not hero:
            return _fail("BLOCKED", "no scenes in the spec")
        png = project / ".pipeline/storefront_scenes" / f"{hero['id']}.png"
        if not png.is_file():
            return _fail("ERROR", f"no render at {png.relative_to(project)}")
        plate_path = Path(plate).expanduser() if plate else None
        if plate_path and not plate_path.is_file():
            return _fail("BLOCKED", f"no plate at {plate_path}")
        if not plate_path and gemini:
            prompt = vl.gemini_backdrop_prompt(
                project, hero, brief=brief, direction=sd.plate_brief(direction, hero))
            plate_path = gemini_plate(project, frame, prompt, log=log)
            if not plate_path:
                return _fail("BLOCKED", "Gemini (browser) produced no usable plate",
                             f"generate the plate manually from `devteam storefront-scenes "
                             f"{project.name} --gemini-brief`, save it, then re-run with --plate <png>")
        if not plate_path:
            saved_plate = project / ".pipeline/storefront_frames" / f"plate-{frame}.png"
            if saved_plate.is_file():
                plate_path = saved_plate
            else:
                return _fail(
                    "BLOCKED", "no backdrop plate for the frame",
                    "the poster is a designed deliverable, not the builtin default: pass "
                    f"--plate <png>, or --gemini to paint one in the browser (Gemini), or "
                    "--builtin to ship the plain template deliberately")
        _say(log, f"~ composition: plate {plate_path.name} ({plate_path.stat().st_size // 1024} KB)")
        layout_path = Path(layout) if layout else _saved(project, frame, "layout")
        if layout_path and layout_path.is_file():
            payload = json.loads(layout_path.read_text())
            _say(log, f"~ layout: reusing {layout_path.name} (deterministic re-run)")
        else:
            _say(log, "~ layout: asking the vision model to compose (numbers, not pixels)")
            framed_brief = sd.layout_brief(direction, hero)
            if brief.strip():
                framed_brief += "\nExtra brief: " + brief.strip()
            payload = vl.propose(project, hero, png, brief=framed_brief, log=log)
            layout_path.parent.mkdir(parents=True, exist_ok=True)
            layout_path.write_text(json.dumps(payload, indent=2) + "\n")
            _say(log, f"  layout saved -> {layout_path.relative_to(project)} (hand-editable)")
        staged = project / ".pipeline/storefront_frames" / f"vision-{frame}.html"
        staged_path, cleaned = vl.render_to(project, hero, png, payload, staged, backdrop=plate_path)
        if cleaned and cleaned.get("removed"):
            box = cleaned.get("box") or [0, 0, 0, 0]
            _say(log, f"  plate watermark healed at {box[0]},{box[1]}")
        adopted = sfr.adopt(project, frame, staged_path.read_text(),
                            source=f"vision:{vl.config()['model']}", force=force)
        if adopted.get("status") != "OK":
            return _fail(adopted.get("status", "ERROR"),
                         "; ".join(adopted.get("issues") or []) or "adopt refused")
        for scene in scenes:
            sfr.assign(project, scene["id"], frame)

    # 5 — composite the reviewed order into Play-ready PNGs.
    run_step(project, "composite")
    _say(log, "~ composite: the reviewed order into phoneScreenshots")
    framed = sp.compose_frames(project, log=log, force=force)
    if framed.get("status") != "OK":
        return _fail(framed.get("status", "ERROR"), framed.get("error", "composite failed"))

    # 6 — the critic is a gate, not a score to admire.
    run_step(project, "gate")
    report = asset_critic.review_store_assets(project)
    score = report.get("score", 0)
    _say(log, f"  critic: {score}/100")
    if report.get("hard_fail") or score < 80:
        return _fail("BLOCKED", f"critic {score}/100" + (" (hard fail)" if report.get("hard_fail") else ""),
                     "; ".join(report.get("issues") or [])[:400])

    out = {"status": "OK", "score": score, "frame": "builtin" if builtin else frame,
           "concept": direction.get("concept"),
           "order": [s["id"] for s in sr.ordered_scenes(spec, review)]}
    _record_composition(project, "code", why=why, flags=fallback_flags,
                        owner_approved=owner_approved, log=log)
    if publish:
        from .play_listing import publish_listing_assets
        out["publish"] = publish_listing_assets(project, dry_run=False, log=log)
    return out


def status(project: Path) -> dict[str, Any]:
    """What the storefront pass last did — and whether the listing may ship.

    The answer an orchestrator needs after handing this to another agent: did a
    run finish, did one die mid-flight, which path made the frames, and would
    publish accept them. Read from files, never from a report.
    """
    from . import storefront_brand as sbf, storefront_frames as sfr

    state = _read_state(project)
    running = state.get("status") == "running" and _pid_alive(int(state.get("pid") or 0))
    # A record that says "running" with a dead pid is not running: it is the trace
    # of a process that was killed (an agent that backgrounded the run and ended
    # its turn). Reporting it as "running" is how a dead run looked alive.
    raw_status = state.get("status") or "none"
    if raw_status == "running" and not running:
        raw_status = "interrupted"
    comp = (sfr.load_registry(project).get("composition") or {})
    listing = sfr.listing_dir(project)
    shots = sorted(p.name for p in listing.glob("*.png")) if listing.is_dir() else []

    blockers: list[str] = []
    if not comp:
        blockers.append("no recorded composition path for the listing frames")
    elif comp.get("path") != "poster" and not str(comp.get("why") or "").strip():
        blockers.append("frames are code-composed with no recorded reason")
    elif comp.get("path") == "poster":
        marks = comp.get("watermark") or {}
        if not marks:
            blockers.append("the poster record carries no watermark verdict")
        else:
            bad = [sid for sid, m in marks.items() if not (m or {}).get("verified")]
            if bad:
                blockers.append("unproven watermark heal: " + ", ".join(sorted(bad)))
    try:
        blockers.extend(sbf.gate(project))
    except Exception:
        blockers.append("brand provenance could not be read")
    # Do the shipped frames still describe the build a user installs? Printed
    # either way, because "the run finished" and "the pictures are current" are
    # different questions and the second one is what a store upload is asking.
    fresh_ok, fresh_why = sfr.listing_freshness(project)
    if not fresh_ok:
        blockers.append(fresh_why)

    return {
        "run": {
            "status": ("running" if running else raw_status),
            "step": state.get("step"),
            "path": state.get("path"),
            "started_at": state.get("started_at"),
            "finished_at": state.get("finished_at"),
            "interrupted_at": state.get("interrupted_at"),
            "pid": state.get("pid"),
            "result": state.get("result") or {},
        },
        "composition": comp,
        "screenshots": shots,
        "freshness": {"ok": fresh_ok, "detail": fresh_why},
        "publishable": not blockers,
        "blockers": blockers,
    }


def format_status(brief: dict[str, Any]) -> str:
    run = brief.get("run") or {}
    comp = brief.get("composition") or {}
    lines = [
        "STOREFRONT STATUS",
        f"  last run:    {run.get('status')}"
        + (f" at step '{run.get('step')}'" if run.get("status") in ("running", "interrupted") else "")
        + (f" — started {run.get('started_at')}" if run.get("started_at") else ""),
        f"  path:        {comp.get('path') or '(none recorded)'}"
        + (f" · painted {comp.get('painted')}" if comp.get("painted") is not None else "")
        + (f" · {comp.get('chat')}" if comp.get("chat") else ""),
    ]
    marks = comp.get("watermark") or {}
    if marks:
        bad = [sid for sid, m in marks.items() if not (m or {}).get("verified")]
        lines.append(f"  watermark:   {len(marks) - len(bad)}/{len(marks)} proved clean"
                     + (f" — UNPROVEN: {', '.join(sorted(bad))}" if bad else ""))
    lines.append(f"  screenshots: {len(brief.get('screenshots') or [])} on disk")
    fresh = brief.get("freshness") or {}
    if fresh:
        lines.append("  freshness:   " + ("CURRENT — " if fresh.get("ok") else "STALE — ")
                     + str(fresh.get("detail") or ""))
    lines.append("  publishable: " + ("YES" if brief.get("publishable") else "NO"))
    for b in brief.get("blockers") or []:
        lines.append(f"    ✗ {b}")
    return "\n".join(lines)
