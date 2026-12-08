"""Competitor research — the seam other gates read.

The engine is team/rivals.py (owner rule 2026-12-08): live Play search across
the app's market terms, rivals ranked by evidence of earning, a feature
inventory whose every row is quoted from a rival's own listing, release notes or
emulator walk, and dated snapshots diffed into changes. This module keeps the
entry point (`research_competitors`), the app's own package (never a rival), and
the document audit `store-readiness` runs. Nothing here invents a competitor.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .core import RunLog, now_iso, pipeline_dir, profile_of, save_json

COMPETITION_DOC_REL = "docs/COMPETITION_RESEARCH.md"


def resolve_recon_bin() -> str | None:
    """Locate the recon executable on the host machine."""
    cand = shutil.which("recon")
    if cand:
        return cand
    home = Path.home()
    for p in [
        home / "recon-agent/.venv/bin/recon",
        home / ".venv/bin/recon",
        Path("/usr/local/bin/recon"),
    ]:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _own_package(project: Path) -> str:
    """The app's own applicationId — it can never be its own competitor."""
    profile = profile_of(project)
    candidates = ["app/build.gradle", "app/build.gradle.kts",
                  str(profile.get("version_file") or "")]
    for rel in candidates:
        if not rel:
            continue
        gradle = project / rel
        if not gradle.is_file():
            continue
        m = re.search(r'applicationId\s*(?:=\s*|\(\s*|\s+)["\']([^"\']+)["\']',
                      gradle.read_text())
        if m:
            return m.group(1)
    return ""


def research_competitors(project: Path,
                         term: str = "",
                         limit: int = 5,
                         force: bool = False,
                         log: RunLog | None = None,
                         terms: list[str] | None = None) -> dict[str, Any]:
    """Competitor research — delegated to team/rivals.py (owner rule 2026-12-08).

    The old body padded the list with invented apps and scraped "features" out of
    search snippets; it is gone. A fresh inventory is reused unless `force`.
    """
    from . import rivals
    if terms:
        _save_terms(project, terms)
    if not force and not rivals.due(project):
        inv = rivals.inventory_of(project)
        return {"status": "ok", "cached": True, "term": ", ".join(rivals.market_terms(project)),
                "count": len(inv.get("rivals") or []), "doc": str(project / COMPETITION_DOC_REL),
                "summary": rivals.line(project), "competitors": []}
    res = rivals.refresh(project, terms=[term] if term and not terms else None, log=log)
    passed, summary, _ = verify_competition_research(project) if res.get("status") == "ok" else (False, "", [])
    return {**res, "term": ", ".join(rivals.market_terms(project) or [term]),
            "count": len(res.get("rivals") or []), "doc": str(project / COMPETITION_DOC_REL),
            "summary": summary or res.get("next", ""), "competitors": []}


def _save_terms(project: Path, terms: list[str]) -> None:
    prof = profile_of(project)
    prof["market_terms"] = [t.strip() for t in terms if t.strip()]
    prof.pop("market_term", None)
    from .core import profile_root
    save_json(profile_root(project) / ".pipeline/profile.json", prof)


def verify_competition_research(project: Path,
                               tree: Path | None = None) -> tuple[bool, str, list[str]]:
    """Deterministically audit competition research artifacts for store readiness.

    `project` is the owner's checkout (it holds `.pipeline/`, machine-local).
    `tree` is where the DOCUMENT is read from: a caller that knows the delivery
    ref must pass it. The checkout drifts (seen: a release that shipped
    docs/COMPETITION_RESEARCH.md to origin/main still read BLOCKED here because
    the checkout was one commit behind), and a readiness gate that grades the
    wrong tree reports a blocker the shipped app does not have.

    Returns:
        (passed: bool, summary: str, details: list[str])
    """
    base = tree if (tree is not None and Path(tree).is_dir()) else project
    doc_path = base / COMPETITION_DOC_REL
    report_path = pipeline_dir(project) / "competitors" / "report.json"
    details = []

    if not doc_path.is_file():
        return False, "Missing docs/COMPETITION_RESEARCH.md", ["File does not exist"]

    text = doc_path.read_text(encoding="utf-8", errors="ignore")
    if len(text.strip()) < 1000:
        details.append(f"Content too short ({len(text)} chars, expected >= 1000)")

    # Must cover at least 5 competitors with package names
    packages = re.findall(r"`([a-zA-Z0-9._]{5,50})`", text)
    unique_pkgs = set(p for p in packages if "." in p)
    if len(unique_pkgs) < 5:
        details.append(f"Only {len(unique_pkgs)} unique competitor packages cited (minimum 5 required)")

    # Must include monetization / pricing analysis
    if not any(k in text.lower() for k in ["pricing", "monetization", "subscription", "freemium", "paywall"]):
        details.append("Missing monetization / pricing analysis")

    # Must include comparison matrix
    if "|" not in text or "competitor" not in text.lower():
        details.append("Missing tabular competitor comparison matrix")

    # Pipeline signals report check
    if not report_path.is_file():
        details.append("Missing .pipeline/competitors/report.json data seam")

    passed = len(details) == 0
    summary = (
        f"Verified {len(unique_pkgs)} competitors documented in {COMPETITION_DOC_REL}"
        if passed
        else f"Incomplete competition research: {'; '.join(details)}"
    )
    return passed, summary, details
