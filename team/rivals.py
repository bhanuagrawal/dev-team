"""RIVALS — who the competitors are, what they give, and how they move.

Owner rule 2026-12-08 (team/strategy.py): a parity app gives everything the top
revenue-earning apps in its category give. That rule is only as good as the
answer to three questions, and the old engine answered none of them honestly
(it padded the list with invented apps, read "features" out of search-snippet
sentences, and never looked again once a document existed):

1. WHO — Google Play search for every term the app's market is known by
   (``profile.market_terms``), read live from play.google.com. Each candidate's
   own listing is read: installs, review count, rating, in-app purchases, price
   range, ads, last update, description, "What's new". Ranking is by evidence of
   EARNING (in-app purchases / paid / ads, then installs, then reviews) — never
   by search position alone, and never padded: fewer than MIN_RIVALS real apps
   is a refusal.
2. WHAT — one model call turns the listings (+ the emulator crawls `recon`
   left in ``competitors/crawl/<package>/``) into a feature inventory. Every
   feature carries evidence QUOTES, and code checks each quote is a verbatim
   substring of the text the model was given; a feature with no surviving
   quote is dropped. The model also marks off-category apps, which are dropped.
   Ids are kept stable across refreshes (the previous inventory is in the
   prompt).
3. HOW THEY MOVE — every refresh writes ``competitors/snapshots/<date>.json``
   and diffs it against the last one (version notes, price range, installs,
   paid/ads flags, new or dropped features) into ``competitors/changes.json``.
   A new feature that ≥2 rivals give, or a feature that moved behind a paywall,
   re-opens the parity rebuild (strategy.open_rebuild), so the plan follows the
   market instead of a snapshot of it. A refresh is due every
   ``config/strategy.json → research_max_age_days``.

Files (all under ``<project>/.pipeline/competitors/``): market.json (the scan),
features.json (the inventory), snapshots/, changes.json, features-prompt.txt
(when no model is configured: the host agent answers it and applies with
``devteam competition <app> --apply-features <file>``).
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .core import now_iso, pipeline_dir, profile_of, run, save_json

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
PLAY = "https://play.google.com/store"
MIN_RIVALS = 5
TOP_N = 6
SCAN_PER_TERM = 15
SHORTLIST = 16
DESC_CHARS = 2000
CRAWL_CHARS = 1500

Fetch = Callable[[str], str]


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="ignore")


def comp_dir(project: Path) -> Path:
    return pipeline_dir(Path(project)) / "competitors"


def _rule() -> dict:
    from . import strategy
    return strategy.rule()


def max_age_days() -> int:
    try:
        return int(_rule().get("research_max_age_days") or 30)
    except Exception:
        return 30


# --------------------------------------------------------------------------- #
# WHO — search + listings
# --------------------------------------------------------------------------- #
def market_terms(project: Path) -> list[str]:
    prof = profile_of(Path(project))
    terms = [str(t).strip() for t in (prof.get("market_terms") or []) if str(t).strip()]
    one = str(prof.get("market_term") or "").strip()
    if one and one not in terms:
        terms.insert(0, one)
    return terms


def search_ids(html_text: str) -> list[str]:
    ids: list[str] = []
    for m in re.finditer(r"/store/apps/details\?id=([\w.]+)", html_text):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    return ids


def _text(html_text: str) -> str:
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html_text, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    return html.unescape(re.sub(r"\s+", " ", t)).strip()


def _num(s: str) -> float:
    s = s.replace(",", "").strip().rstrip("+")
    mult = {"K": 1e3, "M": 1e6, "B": 1e9}.get(s[-1:].upper(), 1)
    try:
        return float(s[:-1] if mult != 1 else s) * mult
    except ValueError:
        return 0.0


def parse_listing(package: str, page: str) -> dict[str, Any]:
    """The facts a Play details page states about itself."""
    t = _text(page)
    out: dict[str, Any] = {"package": package}
    m = re.search(r'<meta property="og:title" content="([^"]*)"', page)
    title = html.unescape(m.group(1)) if m else ""
    out["title"] = re.sub(r"\s*-\s*Apps on Google Play\s*$", "", title).strip() or package
    m = re.search(r'href="/store/apps/dev(?:eloper)?\?id=[^"]+"[^>]*>(?:<[^>]+>)*([^<]+)<', page)
    out["developer"] = html.unescape(m.group(1)).strip() if m else ""
    m = re.search(r"([\d.,]+[KMB]?\+)\s*Downloads", t)
    out["installs_text"] = m.group(1) if m else ""
    out["installs"] = _num(m.group(1)) if m else 0.0
    m = re.search(r"([\d.,]+[KMB]?)\s*reviews", t)
    out["reviews"] = _num(m.group(1)) if m else 0.0
    m = re.search(r"\b([1-5]\.\d)\s*star", t)
    out["rating"] = float(m.group(1)) if m else None
    out["iap"] = "In-app purchases" in t
    out["ads"] = "Contains ads" in t
    m = re.search(r"(\$[\d.,]+\s*-\s*\$[\d.,]+)\s*per item", t)
    out["price_range"] = m.group(1).replace(" ", "") if m else ""
    if out["price_range"]:
        out["iap"] = True
    m = re.search(r'itemprop="price" content="([\d.]+)"', page)
    out["price"] = float(m.group(1)) if m else 0.0
    m = re.search(r"Updated on\s*([A-Z][a-z]{2} \d{1,2}, \d{4})", t)
    out["updated_on"] = m.group(1) if m else ""
    m = (re.search(r'data-g-id="description"[^>]*>(.*?)</div>', page, re.S)
         or re.search(r'itemprop="description"[^>]*>(.*?)</div>', page, re.S))
    desc = m.group(1) if m else ""
    if not desc:
        m = re.search(r'<meta name="description" content="([^"]*)"', page)
        desc = m.group(1) if m else ""
    desc = html.unescape(re.sub(r"<br\s*/?>", "\n", desc))
    out["description"] = re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", desc)).strip()
    i = max(t.find("What’s new"), t.find("What's new"))
    wn = ""
    if i >= 0:
        wn = t[i + 10:i + 600]
        wn = re.split(r"\s(?:flag Flag as inappropriate|App support|Similar apps|"
                      r"More by|Ratings and reviews)\b", wn)[0].strip()
    out["whats_new"] = wn
    out["earning"] = bool(out["iap"] or out["ads"] or out["price"] > 0)
    return out


def earn_score(l: dict) -> float:
    """Evidence of revenue, as far as a public listing shows it."""
    base = math.log10(max(float(l.get("installs") or 0), 1.0))
    base += 0.5 * math.log10(max(float(l.get("reviews") or 0), 1.0))
    if l.get("iap") or (l.get("price") or 0) > 0:
        base += 3.0
    if l.get("ads"):
        base += 1.0
    hi = re.findall(r"\$([\d.]+)", str(l.get("price_range") or ""))
    if hi:
        base += min(float(hi[-1]), 100.0) / 50.0
    return round(base, 3)


def scan(project: Path, terms: list[str], *, fetch: Fetch = _fetch,
         own: str = "", log: Callable[[str], None] | None = None) -> dict:
    """Search every term, read every candidate's listing, rank by earning."""
    seen: dict[str, dict] = {}
    for term in terms:
        url = f"{PLAY}/search?q={urllib.parse.quote(term)}&c=apps&hl=en_US&gl=US"
        try:
            ids = search_ids(fetch(url))[:SCAN_PER_TERM]
        except Exception as e:
            if log:
                log(f"  search '{term}' failed: {e}")
            continue
        if log:
            log(f"  '{term}': {len(ids)} apps")
        for rank, pkg in enumerate(ids):
            if pkg == own:
                continue
            hit = seen.setdefault(pkg, {"package": pkg, "terms": [], "best_rank": rank})
            hit["terms"].append(term)
            hit["best_rank"] = min(hit["best_rank"], rank)
    listings: list[dict] = []
    for pkg, hit in seen.items():
        try:
            l = parse_listing(pkg, fetch(f"{PLAY}/apps/details?id={pkg}&hl=en_US&gl=US"))
        except Exception as e:
            if log:
                log(f"  listing {pkg} unreadable: {e}")
            continue
        l.update(terms=hit["terms"], best_rank=hit["best_rank"])
        l["score"] = earn_score(l)
        listings.append(l)
    listings.sort(key=lambda l: (-l["score"], l["best_rank"]))
    return {"at": now_iso(), "terms": terms, "scanned": len(listings),
            "candidates": listings}


# --------------------------------------------------------------------------- #
# WHAT — the feature inventory
# --------------------------------------------------------------------------- #
def crawl_text(project: Path, package: str) -> str:
    d = comp_dir(project) / "crawl" / package
    parts: list[str] = []
    try:
        s = json.loads((d / "summary.json").read_text())
        parts.append(str(s.get("summary") or ""))
    except Exception:
        pass
    try:
        labels: list[str] = []
        for line in (d / "screens.jsonl").read_text().splitlines():
            for lab in (json.loads(line).get("labels") or []):
                if lab not in labels:
                    labels.append(str(lab))
        parts.append(" | ".join(labels))
    except Exception:
        pass
    return " ".join(p for p in parts if p)[:CRAWL_CHARS]


def sources_for(project: Path, shortlist: list[dict]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for l in shortlist:
        src = {"listing": str(l.get("description") or "")[:DESC_CHARS],
               "whats_new": str(l.get("whats_new") or "")}
        c = crawl_text(project, l["package"])
        if c:
            src["crawl"] = c
        out[l["package"]] = src
    return out


def previous_features(project: Path) -> dict:
    try:
        return json.loads((comp_dir(project) / "features.json").read_text())
    except Exception:
        return {}


def features_prompt(project: Path, shortlist: list[dict],
                    sources: dict[str, dict[str, str]]) -> str:
    prof = profile_of(Path(project))
    prev = previous_features(project).get("features") or []
    apps = []
    for l in shortlist:
        apps.append({"package": l["package"], "title": l.get("title"),
                     "installs": l.get("installs_text"), "in_app_purchases": l.get("iap"),
                     "price_range": l.get("price_range"), "ads": l.get("ads"),
                     "sources": sources.get(l["package"], {})})
    prev_lines = "\n".join(f"  {f.get('id')}: {f.get('name')}" for f in prev[:120]) or "  (none)"
    return f"""You are building a competitor FEATURE INVENTORY for the app "{prof.get('name')}".
Its goal: {(prof.get('goals') or {}).get('vision', '')}
Its market: {', '.join(market_terms(project))}

Below are the top revenue-earning Play Store apps found for that market, each with
the text of its own listing ("listing"), its latest release notes ("whats_new")
and, where available, what an emulator walk of the app saw ("crawl").

{json.dumps(apps, indent=1)}

Task:
1. "off_category": packages that are NOT the same kind of product as this app
   (a different job for the user) — they will be dropped.
2. "features": every distinct user-facing feature the remaining apps give. One
   row per feature (merge the same feature across apps). For each:
   - "id": reuse the id from the PREVIOUS INVENTORY below when it is the same
     feature; otherwise a new short snake_case id prefixed "cf_".
   - "name": the feature in plain words; "area": a short grouping.
   - "competitors": the packages that give it.
   - "paid": true when the evidence says it is behind a purchase/subscription.
   - "needs_backend": true when it needs a server (accounts, cross-device sync,
     sharing between users, social/feeds, server-side AI, cloud backup).
   - "evidence": [{{"package": "...", "source": "listing|whats_new|crawl",
     "quote": "<a VERBATIM substring of that source, 4-160 chars>"}}] — copied
     exactly; a quote that is not found in the text is discarded with its feature.
   Do not invent features the text does not state.

PREVIOUS INVENTORY (keep these ids stable):
{prev_lines}

Output STRICT JSON only:
{{"off_category": ["<package>"], "features": [{{"id": "cf_...", "name": "...", "area": "...",
  "competitors": ["<package>"], "paid": false, "needs_backend": false,
  "evidence": [{{"package": "...", "source": "listing", "quote": "..."}}]}}]}}
"""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def check_features(raw: dict, sources: dict[str, dict[str, str]]) -> dict:
    """Keep only what the given text supports. Quotes are verified verbatim
    (whitespace/case-insensitive); a feature with no surviving quote is dropped."""
    off = {str(p) for p in (raw.get("off_category") or [])}
    kept: list[dict] = []
    dropped: list[str] = []
    seen_ids: set[str] = set()
    for f in raw.get("features") or []:
        if not isinstance(f, dict) or not str(f.get("name") or "").strip():
            continue
        ev = []
        for e in f.get("evidence") or []:
            if not isinstance(e, dict):
                continue
            pkg, src, q = str(e.get("package")), str(e.get("source")), str(e.get("quote") or "")
            text = (sources.get(pkg) or {}).get(src, "")
            if pkg in off or len(q.strip()) < 4 or _norm(q) not in _norm(text):
                continue
            ev.append({"package": pkg, "source": src, "quote": q.strip()})
        comps = sorted({e["package"] for e in ev}
                       | {str(c) for c in (f.get("competitors") or [])
                          if str(c) in sources and str(c) not in off})
        if not ev:
            dropped.append(str(f.get("name")))
            continue
        fid = re.sub(r"[^a-z0-9_]", "_", str(f.get("id") or "").lower()).strip("_")
        if not fid or fid in seen_ids:
            fid = "cf_" + hashlib.sha1(_norm(f["name"]).encode()).hexdigest()[:8]
        seen_ids.add(fid)
        kept.append({"id": fid, "name": str(f["name"]).strip(),
                     "area": str(f.get("area") or "").strip(),
                     "competitors": comps, "paid": bool(f.get("paid")),
                     "needs_backend": bool(f.get("needs_backend")), "evidence": ev})
    kept.sort(key=lambda f: (-len(f["competitors"]), f["area"], f["name"]))
    return {"off_category": sorted(off), "features": kept, "unsupported": dropped}


def _extract_json(raw: str) -> dict:
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON object in the model output")
    return json.loads(raw[a:b + 1])


def ask_model(prompt: str, log: Callable[[str], None] | None = None) -> dict | None:
    from .core import agent_argv, role_cfg
    argv = agent_argv(role_cfg("product_synthesis"), prompt, "product_synthesis")
    if not argv:
        return None
    if log:
        log(f"  feature inventory via {Path(argv[0]).name}")
    r = run(argv, None, timeout=900)
    if r.returncode != 0:
        raise SystemExit("rivals: the model failed: " + ((r.stdout or "") + (r.stderr or ""))[-400:])
    return _extract_json(r.stdout or "")


# --------------------------------------------------------------------------- #
# HOW THEY MOVE — snapshots and changes
# --------------------------------------------------------------------------- #
SNAP_KEYS = ("title", "installs_text", "reviews", "rating", "iap", "ads",
             "price_range", "price", "updated_on", "whats_new")


def snapshot(market: dict, inventory: dict) -> dict:
    apps = {}
    for l in market.get("rivals") or []:
        apps[l["package"]] = {k: l.get(k) for k in SNAP_KEYS}
        apps[l["package"]]["description_sha"] = hashlib.sha1(
            str(l.get("description") or "").encode()).hexdigest()[:12]
    feats = {f["id"]: {"name": f["name"], "competitors": f["competitors"],
                       "paid": f["paid"]} for f in inventory.get("features") or []}
    return {"at": market.get("at") or now_iso(), "apps": apps, "features": feats}


def diff(prev: dict, cur: dict) -> dict:
    out: dict[str, Any] = {"since": prev.get("at"), "at": cur.get("at"),
                           "apps_added": [], "apps_dropped": [], "app_changes": [],
                           "features_added": [], "features_dropped": [],
                           "went_paid": [], "went_free": [], "reopens_rebuild": []}
    pa, ca = prev.get("apps") or {}, cur.get("apps") or {}
    out["apps_added"] = sorted(set(ca) - set(pa))
    out["apps_dropped"] = sorted(set(pa) - set(ca))
    for pkg in sorted(set(pa) & set(ca)):
        moved = {k: [pa[pkg].get(k), ca[pkg].get(k)]
                 for k in (*SNAP_KEYS, "description_sha")
                 if pa[pkg].get(k) != ca[pkg].get(k)}
        if moved:
            out["app_changes"].append({"package": pkg, "changed": moved})
    pf, cf = prev.get("features") or {}, cur.get("features") or {}
    for fid in sorted(set(cf) - set(pf)):
        out["features_added"].append({"id": fid, **cf[fid]})
        if len(cf[fid].get("competitors") or []) >= 2:
            out["reopens_rebuild"].append(f"new feature '{cf[fid]['name']}' "
                                          f"({len(cf[fid]['competitors'])} rivals)")
    for fid in sorted(set(pf) - set(cf)):
        out["features_dropped"].append({"id": fid, **pf[fid]})
    for fid in sorted(set(pf) & set(cf)):
        if cf[fid].get("paid") and not pf[fid].get("paid"):
            out["went_paid"].append(fid)
            out["reopens_rebuild"].append(f"'{cf[fid]['name']}' moved behind a paywall")
        if pf[fid].get("paid") and not cf[fid].get("paid"):
            out["went_free"].append(fid)
    return out


def _latest_snapshot(project: Path, before: str = "") -> dict:
    d = comp_dir(project) / "snapshots"
    for p in sorted(d.glob("*.json"), reverse=True) if d.exists() else []:
        if before and p.stem >= before:
            continue
        try:
            return json.loads(p.read_text())
        except Exception:
            continue
    return {}


# --------------------------------------------------------------------------- #
# the whole refresh
# --------------------------------------------------------------------------- #
def refresh(project: Path, *, terms: list[str] | None = None, fetch: Fetch = _fetch,
            log: Callable[[str], None] | None = None,
            model: Callable[[str], dict | None] | None = None) -> dict:
    project = Path(project)
    terms = [t for t in (terms or market_terms(project)) if t]
    if not terms:
        raise SystemExit(
            f"rivals: {project.name} declares no market terms — set them once: "
            f"devteam competition {project.name} --terms \"<term>\" \"<term>\" … "
            "(the words a user types into Play to find this kind of app)")
    from .competition import _own_package
    if log:
        log(f"~ rivals: scanning Play for {terms}")
    market = scan(project, terms, fetch=fetch, own=_own_package(project), log=log)
    earning = [l for l in market["candidates"] if l["earning"]]
    shortlist = (earning or market["candidates"])[:SHORTLIST]
    if len(shortlist) < MIN_RIVALS:
        raise SystemExit(f"rivals: only {len(shortlist)} real apps found for {terms} "
                         f"(need {MIN_RIVALS}) — add better --terms; nothing is invented")
    sources = sources_for(project, shortlist)
    prompt = features_prompt(project, shortlist, sources)
    cdir = comp_dir(project)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "features-prompt.txt").write_text(prompt)
    save_json(cdir / "market.json", {**market, "shortlist": [l["package"] for l in shortlist]})
    raw = (model or (lambda p: ask_model(p, log)))(prompt)
    if raw is None:
        return {"status": "prompt", "prompt": str(cdir / "features-prompt.txt"),
                "next": f"answer it, then: devteam competition {project.name} "
                        "--apply-features <answer.json>"}
    return apply_features(project, raw, log=log)


def apply_features(project: Path, raw: dict, log: Callable[[str], None] | None = None) -> dict:
    project = Path(project)
    cdir = comp_dir(project)
    market = json.loads((cdir / "market.json").read_text())
    by_pkg = {l["package"]: l for l in market["candidates"]}
    shortlist = [by_pkg[p] for p in market.get("shortlist") or [] if p in by_pkg]
    sources = sources_for(project, shortlist)
    inv = check_features(raw, sources)
    rivals = [l for l in shortlist if l["package"] not in set(inv["off_category"])][:TOP_N]
    if len(rivals) < MIN_RIVALS:
        raise SystemExit(f"rivals: {len(rivals)} same-category earning apps after the "
                         f"off-category cut (need {MIN_RIVALS}) — widen --terms")
    keep = {l["package"] for l in rivals}
    for f in inv["features"]:
        f["competitors"] = [c for c in f["competitors"] if c in keep]
        f["evidence"] = [e for e in f["evidence"] if e["package"] in keep]
    inv["features"] = [f for f in inv["features"] if f["evidence"]]
    market["rivals"] = rivals
    save_json(cdir / "market.json", market)
    inventory = {"at": now_iso(), "rivals": [l["package"] for l in rivals],
                 "features": inv["features"], "off_category": inv["off_category"],
                 "unsupported": inv["unsupported"]}
    save_json(cdir / "features.json", inventory)
    snap = snapshot(market, inventory)
    day = snap["at"][:10]
    prev = _latest_snapshot(project, before=day)
    (cdir / "snapshots").mkdir(exist_ok=True)
    save_json(cdir / "snapshots" / f"{day}.json", snap)
    changes = diff(prev, snap) if prev else {"since": None, "at": snap["at"],
                                             "first_snapshot": True, "reopens_rebuild": []}
    save_json(cdir / "changes.json", changes)
    _write_legacy_report(project, market, inventory)
    from . import strategy
    if changes.get("reopens_rebuild") and strategy.stance_of(project) == "parity":
        strategy.open_rebuild(project, requested_by="market moved: "
                              + "; ".join(changes["reopens_rebuild"])[:300])
    if log:
        log(f"✓ rivals: {len(rivals)} earning rivals, {len(inventory['features'])} features "
            f"({len(inv['unsupported'])} unsupported dropped)"
            + (f"; market moved → rebuild re-opened" if changes.get("reopens_rebuild") else ""))
    return {"status": "ok", "rivals": inventory["rivals"],
            "features": len(inventory["features"]), "changes": changes}


def _write_legacy_report(project: Path, market: dict, inventory: dict) -> None:
    """Keep the seams other gates read (report.json, docs/COMPETITION_RESEARCH.md)."""
    cdir = comp_dir(project)
    rivals = market.get("rivals") or []
    top = rivals[0] if rivals else {}
    save_json(cdir / "report.json", {
        "updated_at": inventory["at"], "term": ", ".join(market.get("terms") or []),
        "competitor": {"package": top.get("package"), "title": top.get("title"),
                       "rating": top.get("rating")},
        "listing": {"installs_text": top.get("installs_text"),
                    "pricing": top.get("price_range") or ("ads" if top.get("ads") else "")},
        "features": {"source": "rivals", "features": [
            {"area": f["area"], "feature": f["name"]} for f in inventory["features"]]},
        "competitors_count": len(rivals),
        "competitors": [{k: l.get(k) for k in ("package", "title", "developer", "installs_text",
                                               "reviews", "rating", "iap", "ads",
                                               "price_range", "updated_on", "score")}
                        for l in rivals],
    })
    from .competition import COMPETITION_DOC_REL
    lines = [f"# Competition research — {profile_of(project).get('name')}", "",
             f"Refreshed {inventory['at'][:10]} by `devteam competition` from live Google Play "
             f"listings for: {', '.join(market.get('terms') or [])}. Ranked by evidence of "
             "earning (in-app purchases / paid / ads, installs, reviews). Features are "
             "quoted from each rival's own listing, release notes or an emulator walk.", "",
             "## Competitors (pricing and monetization)", "",
             "| competitor | package | installs | reviews | rating | monetization | updated |",
             "|---|---|---|---|---|---|---|"]
    for l in rivals:
        money = ", ".join(x for x in [("IAP " + l["price_range"]) if l.get("price_range") else
                                      ("IAP" if l.get("iap") else ""),
                                      "ads" if l.get("ads") else "",
                                      f"${l['price']}" if l.get("price") else ""] if x) or "free"
        lines.append(f"| {l.get('title')} | `{l['package']}` | {l.get('installs_text')} | "
                     f"{int(l.get('reviews') or 0)} | {l.get('rating') or ''} | {money} | "
                     f"{l.get('updated_on')} |")
    lines += ["", "## Feature matrix", "",
              "| feature | area | competitors | paid | backend |", "|---|---|---|---|---|"]
    for f in inventory["features"]:
        lines.append(f"| {f['name']} | {f['area']} | {len(f['competitors'])} | "
                     f"{'yes' if f['paid'] else ''} | {'yes' if f['needs_backend'] else ''} |")
    root = Path(project)
    (root / COMPETITION_DOC_REL).parent.mkdir(parents=True, exist_ok=True)
    (root / COMPETITION_DOC_REL).write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
# what the rest of the team reads
# --------------------------------------------------------------------------- #
def inventory_of(project: Path) -> dict:
    return previous_features(project)


def age_days(project: Path) -> float | None:
    at = str(inventory_of(project).get("at") or "")
    if not at:
        return None
    try:
        t = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - t).total_seconds() / 86400


def due(project: Path) -> bool:
    a = age_days(project)
    return a is None or a > max_age_days()


def signal(project: Path) -> dict:
    """The planner's view: the inventory (bounded) and what moved last refresh."""
    inv = inventory_of(project)
    if not inv:
        return {"status": "none", "reason": "no feature inventory — devteam competition <app>"}
    try:
        changes = json.loads((comp_dir(project) / "changes.json").read_text())
    except Exception:
        changes = {}
    try:
        market = json.loads((comp_dir(project) / "market.json").read_text())
    except Exception:
        market = {}
    return {
        "status": "ok", "at": inv.get("at"), "age_days": round(age_days(project) or 0, 1),
        "rivals": [{k: l.get(k) for k in ("package", "title", "installs_text", "reviews",
                                          "iap", "ads", "price_range", "updated_on")}
                   for l in market.get("rivals") or []],
        "features": [{"id": f["id"], "name": f["name"], "area": f["area"],
                      "rivals": len(f["competitors"]), "paid": f["paid"],
                      "needs_backend": f["needs_backend"]}
                     for f in (inv.get("features") or [])[:150]],
        "changes": {k: changes.get(k) for k in ("since", "apps_added", "apps_dropped",
                                                "features_added", "went_paid",
                                                "reopens_rebuild") if changes.get(k)},
    }


def line(project: Path) -> str:
    inv = inventory_of(project)
    if not inv:
        return "rivals: none on file — devteam competition " + Path(project).name
    a = age_days(project) or 0
    stale = " · STALE" if a > max_age_days() else ""
    return (f"rivals: {len(inv.get('rivals') or [])} earning apps, "
            f"{len(inv.get('features') or [])} features · {a:.0f}d old{stale}")
