"""Ads images: Gemini paints the picture, deterministic code sizes and judges it.

Why this exists
---------------
`ads.py` only ever carried TEXT (keywords, headlines, sitelinks). The pictures an
App campaign needs were made by hand or by whatever the Ads UI auto-generated, and
shipped with letters melted into them and the subject cut off at the edge
(owner, 2026-12-13: "badly cropped, absurd text"). Nothing checked them.

The split is the same as the storefront's:

    Gemini (signed-in browser, via storefront_poster.paint_batch)
        paints ONE clean picture per placement. It is told, in words a model can
        follow, to leave every edge empty and to draw NO text at all.
    this module
        crops that picture to the placement's exact ratio (centre, never a stretch),
        refuses one whose shape would lose too much to the crop, refuses one that
        still reads as words, and writes a contact sheet a person can open.

Type never comes from the model. An ad's words are the ad's text (headlines and
descriptions in the plan); the picture carries none, which is also what Google's
own asset guidance asks for.

Placements (Google App campaigns):  1.91:1 · 1:1 · 4:5.
No project name appears here: the app is read from its own repo, the scenes from
`docs/ads-plan.json` → `assets.images` when the plan names them.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .ads import AdsError, app_meta, plan_path
from .core import load_json, save_json

OUT_REL = "distribution/ads"

# id -> (width, height, label). Recommended sizes for App campaign image assets.
SPECS: dict[str, tuple[int, int, str]] = {
    "landscape": (1200, 628, "1.91:1"),
    "square": (1200, 1200, "1:1"),
    "portrait": (1200, 1500, "4:5"),
}

# A model's picture is never exactly the asked ratio. The crop may take at most this
# share of its area; more than that and the subject was composed for another shape,
# so the run repaints instead of shipping a cut-off picture.
MAX_CROP_LOSS = 0.30
# Below this a placement would be an upscale the Ads UI itself warns about.
MIN_SHORT_SIDE = 600
EDGE_TRIM = 0.04   # share trimmed off every edge before the ratio crop

NO_TEXT = (
    "ABSOLUTELY NO TEXT of any kind: no letters, numbers, words, captions, signs, "
    "logos, watermarks, app screens or UI. Book covers and spines are plain colour "
    "or abstract pattern — never a title. If a sign or label would appear, leave it "
    "blank or out of frame."
)


def _default_scenes(meta: dict[str, str]) -> list[dict[str, str]]:
    """Scenes when the plan does not name any: derived from the listing copy only."""
    what = meta.get("short") or meta.get("title") or meta.get("name") or "the app"
    base = f"The idea of the app: {what}. Show people using the idea in daily life, outdoors, natural light."
    return [{"id": k, "kind": k, "scene": base} for k in SPECS]


def scenes(project: Path) -> list[dict[str, str]]:
    meta = app_meta(project)
    plan = load_json(plan_path(project), default=None) or {}
    named = ((plan.get("assets") or {}).get("images") or [])
    out: list[dict[str, str]] = []
    for item in named:
        kind = str(item.get("kind") or "").strip()
        if kind not in SPECS:
            raise AdsError(f"assets.images: kind '{kind}' is not one of {sorted(SPECS)}")
        out.append({"id": str(item.get("id") or kind), "kind": kind,
                    "scene": str(item.get("scene") or "").strip()})
    return out or _default_scenes(meta)


# Gemini paints a few shapes only. Ask for the one nearest each placement so the
# exact-ratio crop trims a sliver, not a third of the picture.
ASK_SHAPE = {"landscape": "a wide 16:9 landscape image",
             "square": "a perfectly square 1:1 image",
             "portrait": "a tall 3:4 portrait image"}


def prompt_for(meta: dict[str, str], scene: dict[str, str]) -> str:
    w, h, ratio = SPECS[scene["kind"]]
    title = meta.get("title") or meta.get("name") or "the app"
    return (
        f"Paint ONE advertising picture for the mobile app \"{title}\". "
        f"Scene: {scene['scene']} "
        f"Make it {ASK_SHAPE[scene['kind']]} (it will be cropped to {ratio}), a single clear subject, real and warm, "
        "not a collage, not a poster, not a mockup. "
        "COMPOSE FOR A CROP: keep everything important inside the central 70% of the "
        "frame with a calm, empty margin on every side, so no face, hand, book or "
        "object touches or crosses an edge and nothing is cut off. "
        f"{NO_TEXT} "
        "The attached image is the app's icon: take only its colour palette and mood, "
        "do not copy or place it in the picture."
    )


def _size(path: Path) -> tuple[int, int] | None:
    from PIL import Image

    try:
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def _fit(raw: Path, out: Path, w: int, h: int) -> dict[str, Any]:
    """Centre-crop to the exact ratio, then resize. Never stretches."""
    from PIL import Image

    with Image.open(raw) as im:
        im = im.convert("RGB")
        # Gemini stamps a small sparkle in a corner; an ad must not carry it. The
        # brief already keeps the subject out of the outer margin, so trim it away.
        tx, ty = round(im.width * EDGE_TRIM), round(im.height * EDGE_TRIM)
        im = im.crop((tx, ty, im.width - tx, im.height - ty))
        sw, sh = im.size
        target = w / h
        if sw / sh > target:           # too wide: trim the sides
            cw, ch = round(sh * target), sh
        else:                          # too tall: trim top and bottom
            cw, ch = sw, round(sw / target)
        loss = 1 - (cw * ch) / (sw * sh)
        left, top = (sw - cw) // 2, (sh - ch) // 2
        im = im.crop((left, top, left + cw, top + ch)).resize((w, h), Image.LANCZOS)
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out, "PNG", optimize=True)
    return {"source": [sw, sh], "crop_loss": round(loss, 3)}


def _reads_as_words(path: Path) -> list[str]:
    """Words of 3+ letters OCR finds. No tesseract -> no evidence, not a pass claim."""
    exe = shutil.which("tesseract")
    if not exe or os.environ.get("DEVTEAM_POSTER_OCR", "").strip().lower() in ("off", "0", "no"):
        return []
    try:
        res = subprocess.run([exe, str(path), "stdout"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return []
    # bytes, decoded leniently: a tesseract that chokes on a path echoes binary on
    # stderr, and that must read as "no words", never crash the run.
    return re.findall(r"[A-Za-z]{3,}", (res.stdout or b"").decode("utf-8", "replace"))


def _contact_sheet(files: list[tuple[str, Path]], out: Path) -> Path:
    from PIL import Image, ImageDraw

    pad, height = 24, 420
    thumbs = []
    for label, p in files:
        with Image.open(p) as im:
            im = im.convert("RGB")
            tw = round(im.width * height / im.height)
            thumbs.append((label, im.resize((tw, height), Image.LANCZOS)))
    width = sum(t.width for _, t in thumbs) + pad * (len(thumbs) + 1)
    sheet = Image.new("RGB", (width, height + pad * 3), "#f2f2f2")
    draw, x = ImageDraw.Draw(sheet), pad
    for label, t in thumbs:
        sheet.paste(t, (x, pad * 2))
        draw.text((x, pad // 2), label, fill="#222")
        x += t.width + pad
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "PNG")
    return out


def generate(project: Path, *, force: bool = False, log=None) -> dict[str, Any]:
    """Paint, crop, judge. Returns what shipped and what was refused, and why."""
    from .storefront_poster import _prompt_sha, paint_batch

    meta = app_meta(project)
    icon = project / "distribution/listing/en-US/images/icon.png"
    if not icon.is_file():
        raise AdsError("no distribution/listing/en-US/images/icon.png — Gemini needs the "
                       "app's icon as its colour reference")
    isz = _size(icon)
    ar = (isz[0] / isz[1]) if isz else 1.0

    out_dir = project / OUT_REL
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    jobs, todo = [], []
    for sc in scenes(project):
        prompt = prompt_for(meta, sc)
        raw = raw_dir / f"{sc['id']}.png"
        side = raw.with_suffix(".json")
        sha = _prompt_sha(prompt)
        cached = (not force and raw.is_file()
                  and (load_json(side, default={}) or {}).get("prompt_sha") == sha)
        todo.append((sc, raw, cached))
        if not cached:
            jobs.append({"out": str(raw), "src": str(icon), "prompt": prompt, "ar": ar,
                         "sidecar": str(side), "sha": sha,
                         "source_sha": hashlib.sha256(icon.read_bytes()).hexdigest()[:16]})
    painted: dict[str, Any] = {"ok": True, "provider": "cache"}
    if jobs:
        painted = paint_batch(jobs, log=log)
        if not painted.get("ok"):
            raise AdsError("Gemini did not paint the ad images: "
                           + str(painted.get("error") or painted.get("script_invalid")
                                 or "; ".join(painted.get("attempts") or []) or "unknown"))

    shipped: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for sc, raw, _ in todo:
        w, h, ratio = SPECS[sc["kind"]]
        fin = out_dir / f"{sc['id']}-{w}x{h}.png"
        info = {"id": sc["id"], "kind": sc["kind"], "ratio": ratio, "file": str(fin.relative_to(project))}
        rs = _size(raw)
        if not rs or min(rs) < MIN_SHORT_SIDE:
            refused.append({**info, "why": f"painted {rs} — under {MIN_SHORT_SIDE}px on the short side"})
            continue
        fit = _fit(raw, fin, w, h)
        info.update(fit)
        if fit["crop_loss"] > MAX_CROP_LOSS:
            fin.unlink(missing_ok=True)
            refused.append({**info, "why": f"fitting it to {ratio} would cut away "
                            f"{fit['crop_loss']:.0%} of the picture (max {MAX_CROP_LOSS:.0%}) — repaint"})
            continue
        words = _reads_as_words(fin)
        if words:
            fin.unlink(missing_ok=True)
            refused.append({**info, "why": f"the picture carries text ({' '.join(words[:6])}) — repaint"})
            continue
        shipped.append(info)

    sheet = None
    if shipped:
        sheet = _contact_sheet([(f"{s['kind']} {s['ratio']}", project / s["file"]) for s in shipped],
                               out_dir / "preview.png")
    save_json(out_dir / "manifest.json", {
        "painter": painted.get("provider"), "shipped": shipped, "refused": refused,
        "tesseract": bool(shutil.which("tesseract"))})
    return {"shipped": shipped, "refused": refused, "preview": sheet,
            "provider": painted.get("provider"), "ocr": bool(shutil.which("tesseract"))}


# ───────────────────────────── upload to the live ad ─────────────────────────────
def push(project: Path, *, campaign: str | None, customer: str | None,
         replace: bool, commit: bool) -> dict[str, Any]:
    """Upload the shipped pictures as image assets and attach them to the app ad.

    Dry run unless `commit`. `replace` swaps the ad's current images for the new
    set (how the bad ones leave); without it the new ones are added.
    """
    import base64

    from . import ads

    manifest = load_json(project / OUT_REL / "manifest.json", default=None)
    if not manifest or not manifest.get("shipped"):
        raise AdsError(f"nothing to upload — run: devteam ads {project.name} --images")
    plan = load_json(plan_path(project), default={}) or {}
    cid = str(customer or (plan.get("account") or {}).get("customer_id") or "").replace("-", "")
    name = campaign or (plan.get("campaign") or {}).get("name")
    if not (cid.isdigit() and len(cid) == 10) or not name:
        raise AdsError("name the account and campaign: --customer 1234567890 --campaign '<name>'")
    safe = name.replace("'", "\\'")
    rows = ads.gaql(cid, "SELECT ad_group_ad.ad.resource_name, ad_group_ad.ad.app_ad.images, "
                         "campaign.advertising_channel_type FROM ad_group_ad "
                         f"WHERE campaign.name = '{safe}' AND ad_group_ad.status != 'REMOVED'")
    app_ads = [r for r in rows if (r.get("adGroupAd", {}).get("ad", {}).get("appAd") is not None)]
    if not app_ads:
        raise AdsError(f"'{name}' has no App ad in {cid} — pictures attach to App ads only")
    files = [project / s["file"] for s in manifest["shipped"]]
    res = {"campaign": name, "customer": cid, "files": [f.name for f in files],
           "ads": len(app_ads), "replace": replace, "status": "dry-run"}
    if not commit:
        return res
    tok = ads.token()
    created = []
    for i, f in enumerate(files):
        op = {"operations": [{"create": {
            "name": f"{project.name}-{f.stem}",
            "type": "IMAGE",
            "imageAsset": {"data": base64.b64encode(f.read_bytes()).decode()}}}]}
        r = ads._post(f"customers/{cid}/assets:mutate", op, tok)
        created.append(r["results"][0]["resourceName"])
    for row in app_ads:
        ad = row["adGroupAd"]["ad"]
        keep = [] if replace else [i.get("asset") for i in (ad.get("appAd", {}).get("images") or [])]
        images = [{"asset": a} for a in keep + created]
        ads._post(f"customers/{cid}/ads:mutate", {"operations": [{
            "update": {"resourceName": ad["resourceName"], "appAd": {"images": images}},
            "updateMask": "appAd.images"}]}, tok)
    res.update(status="pushed", assets=created)
    return res
