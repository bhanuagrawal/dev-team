"""Shipper — generic. Version bump + whatsnew + commit + push origin main.
CI (owned by the project, not this team) then delivers to the Play
internal-testing track. Production promotion is never a side effect of this
path. The ONE owner-facing release question it raises is "is this build a
release candidate?": it is asked, recorded and shown. The answer is not a
launch request by itself — an app must be armed with `devteam autopromote --on`
before the team executes a promotion automatically, and an `rc --no` vetoes
that version.

All project facts come from profile.json: version file, tag scheme, repo slug,
whatsnew path (and whether the owner curates those notes by hand), and the
allowed release-note length. The version bump regexes are the ONLY
project-shaped code here and they read the actual file rather than assuming its
shape.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .core import (read_delivery_file, state_of, RunLog, git, profile_of, run,
                   target_items, target_matches)


SEMVER_RX = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z][0-9A-Za-z.\-]*))?$")


def _parse_version(s: str) -> tuple[int, int, int] | None:
    """The numeric triple of a version name, prerelease suffix ignored.

    `1.0.9-rc.1` is (1, 0, 9): the suffix is a CHANNEL, and it must never leak
    into the arithmetic that builds a versionCode.
    """
    parsed = parse_version_name(s)
    return parsed[:3] if parsed else None


def parse_version_name(s: str) -> tuple[int, int, int, str] | None:
    """(major, minor, patch, prerelease) — prerelease is "" for a final build."""
    m = SEMVER_RX.match(str(s or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), m.group(4) or "")


def _pre_index(pre: str) -> int:
    """`rc.3` / `rc3` / `rc-3` → 3; anything unrecognised → 0."""
    m = re.search(r"(\d+)$", pre or "")
    return int(m.group(1)) if m else 0


def remote_latest_release(project: Path) -> dict | None:
    """The highest version tag on origin, prerelease-aware.

    Ordering is SemVer's: a prerelease sorts BELOW its own final version
    (`1.0.9-rc.2 < 1.0.9`), and above any earlier final. Getting this wrong is
    how a chain of rc builds makes the next release compute the wrong number.
    """
    prefix = profile_of(project).get("tag_prefix", "v")
    r = git(["ls-remote", "--tags", "origin", f"refs/tags/{prefix}*"],
            cwd=project, timeout=60)
    if r.returncode != 0:
        return None
    rx = rf"refs/tags/{re.escape(prefix)}(\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z][0-9A-Za-z.\-]*)?)$"
    found: list[dict] = []
    for name in re.findall(rx, r.stdout, re.M):
        parsed = parse_version_name(name)
        if not parsed:
            continue
        major, minor, patch, pre = parsed
        found.append({"version": name, "major": major, "minor": minor,
                      "patch": patch, "pre": pre, "pre_index": _pre_index(pre)})
    if not found:
        return None
    # Final > prerelease for the same triple; then compare the triple.
    return max(found, key=lambda v: (v["major"], v["minor"], v["patch"],
                                     v["pre"] == "", v["pre_index"]))


def remote_latest_version(project: Path) -> tuple[int, int, int] | None:
    latest = remote_latest_release(project)
    return None if latest is None else (latest["major"], latest["minor"], latest["patch"])


def next_version_name(project: Path, rc: bool) -> tuple[str, str]:
    """(version_name, why) for the next build — the ONE place that decides it.

    `rc=True` continues (or opens) a prerelease chain for the next patch:
    1.0.8 → 1.0.9-rc.1 → 1.0.9-rc.2. `rc=False` closes an open chain with its
    final version (1.0.9), or starts a fresh patch when there is no chain open.
    """
    latest = remote_latest_release(project)
    if latest is None:
        raise SystemExit("no version tags on origin; cannot compute the next version")

    if latest["pre"]:
        triple = f"{latest['major']}.{latest['minor']}.{latest['patch']}"
        if rc:
            nxt = latest["pre_index"] + 1
            return (f"{triple}-rc.{nxt}",
                    f"continues the open rc chain ({latest['version']} → -rc.{nxt})")
        return (triple, f"closes the open rc chain {latest['version']} as its final build")

    triple = f"{latest['major']}.{latest['minor']}.{latest['patch'] + 1}"
    if rc:
        return (f"{triple}-rc.1", f"opens an rc chain after {latest['version']}")
    return (triple, f"next patch after {latest['version']}")


def next_version_code(state: dict, play_floor: int = 0) -> int:
    """The next versionCode: monotonic, independent of the version NAME.

    A prerelease and its eventual final are different uploads and Play refuses a
    reused code, so the code cannot be derived from the semver triple alone.
    It is the highest of: what Play holds (floor), what the ledger last used.
    """
    used = 0
    for row in state.get("shipped") or []:
        code = row.get("version_code")
        if isinstance(code, int) and code > used:
            used = code
        triple = _parse_version(str(row.get("version") or ""))
        if triple:
            used = max(used, triple[0] * 10000 + triple[1] * 100 + triple[2])
    last = state.get("last_version_code")
    if isinstance(last, int) and last > used:
        used = last
    return max(play_floor, used) + 1


def play_max_version_code(project: Path) -> tuple[int, str]:
    """Highest versionCode Play already has for this app, or (0, why-not).

    The tag stack in git says what the TEAM released; Play says what the STORE
    accepted. Those can differ (a build uploaded outside the pipeline, a CI run
    that died after upload), and Play rejects a duplicate or lower versionCode
    with a hard failure at the very end of a release. So the store is the floor
    for the next code; it is read with the service account the project already
    declares for vitals/reviews, and a missing key simply means "no floor" —
    a release must never depend on a third party being reachable.
    """
    from .research import _play_get, _play_token
    profile = profile_of(project)
    conns = profile.get("connections") or {}
    for key in ("play_vitals", "play_reviews"):
        conf = conns.get(key) or {}
        pkg = conf.get("package")
        if not pkg:
            continue
        token, why = _play_token(conf, "https://www.googleapis.com/auth/androidpublisher", project)
        if not token:
            return 0, f"{key}: {why}"
        api = "https://androidpublisher.googleapis.com/androidpublisher/v3"
        edit = _play_get(f"{api}/applications/{pkg}/edits", project, token, body={})
        edit_id = edit.get("id")
        if not edit_id:
            return 0, f"{key}: could not open an edit ({edit.get('_error') or 'no id'})"
        try:
            bundles = _play_get(f"{api}/applications/{pkg}/edits/{edit_id}/bundles", project, token)
            codes = [int(b.get("versionCode", 0)) for b in (bundles.get("bundles") or [])]
            return (max(codes), f"{pkg} on Play") if codes else (0, f"{pkg}: no bundles uploaded")
        finally:
            # discard the edit: an uncommitted edit is a stray, and committing it
            # would be a write where a read was intended
            from .core import run
            run(["curl", "-s", "-X", "DELETE", "-H", f"Authorization: Bearer {token}",
                 f"{api}/applications/{pkg}/edits/{edit_id}"], project, timeout=60)
    return 0, "no Play connection declared"


def bump_version_file(worktree: Path, new, log: RunLog,
                      floor_code: int = 0, code: int | None = None) -> str:
    """Write `new` (a version NAME string) + its versionCode into the version file.

    The name is written verbatim, so `1.0.9-rc.1` is a legal release: the
    prerelease suffix is a channel marker, and only the numeric triple feeds the
    fallback code. `code` (when given) wins outright — `release` allocates it
    monotonically so a prerelease and its final never share a Play versionCode.
    """
    profile = profile_of(worktree)
    gf = worktree / profile["version_file"]
    text = gf.read_text()
    name = str(new).strip()
    triple = _parse_version(name)
    if triple is None:
        raise SystemExit(f"not a version name: {name!r} (expected MAJOR.MINOR.PATCH[-prerelease])")
    explicit_code = code is not None
    code = code if code is not None else triple[0] * 10000 + triple[1] * 100 + triple[2]
    if floor_code >= code and not explicit_code:
        # Play already holds this code (or a higher one) — the upload would be
        # rejected as "version code already used".
        code = floor_code + 1
        log(f"versionCode floor from Play: {floor_code} -> using {code}")

    # Generic: bump whichever versionName/versionCode constants exist in the file
    # (Android Gradle convention used by this project; CI parses them back).
    # versionName may be 1-3 segments (some projects use "1.4", most "1.2.3");
    # always write major.minor.patch — CI computes the code from the same scheme.
    new_text, n_name = re.subn(
        r'(versionName[\s\S]{0,70}?["\'])(\d+(?:\.\d+){0,2}(?:-[0-9A-Za-z][0-9A-Za-z.\-]*)?)(["\'])',
        rf"\g<1>{name}\g<3>", text, count=1)

    if profile.get("version_code_bump") == "increment":
        # Some projects encode info in the versionCode beyond the semver value —
        # a per-flavor minSdk prefix (so Play routes each device to the right
        # bundle) is one example. Overwriting those with the single semver `code`
        # would collapse two flavors onto one code, so bump EVERY versionCode
        # literal by +1 instead (profile-driven; default stays the semver
        # overwrite below).
        new_text, n_code = re.subn(
            r'(versionCode[^\n]{0,30}?[?:=\s])(\d+)(\s*\)?)',
            lambda m: f"{m.group(1)}{int(m.group(2)) + 1}{m.group(3)}",
            new_text)
        if n_name != 1:
            log(f"FATAL: could not bump versionName in {profile['version_file']} — refusing to ship")
            raise SystemExit("version bump failed — inspect the version file")
        if n_code:
            log(f"{bump_version_file.__name__}: bumped {n_code} versionCode(s) by +1")
        else:
            log(f"{bump_version_file.__name__}: WARNING no versionCode literal bumped "
                "(version_code_bump=increment)")
        gf.write_text(new_text)
        return name

    new_text, n_code = re.subn(
        r'(versionCode[^\n]{0,70}?[?:=\s])(\d+)(\s*\)?)',
        rf"\g<1>{code}\g<3>", new_text, count=1)
    if n_name != 1:
        log(f"FATAL: could not bump versionName in {profile['version_file']} — refusing to ship")
        raise SystemExit("version bump failed — inspect the version file")
    if n_code == 1:
        log(bump_version_file.__name__ + ": also bumped versionCode")
    gf.write_text(new_text)
    return name


# Play Console rejects a release note longer than this (per locale). It is a
# hard store limit, not a style choice — the reference CI workflow carries the
# same number as a guard step, and this is the copy the pipeline writes.
WHATS_NEW_MAX_CHARS = 500

# A "what's new" entry is a storefront blurb, not the task title: the first
# clause of the label is the user-facing gist, and the whole line stays short so
# the note has room for a second bullet inside the cap above.
_WHATS_NEW_LABEL_CHARS = 60


def whatsnew_max_chars(profile: dict) -> int:
    """The allowed length of a release note, per project (default 500)."""
    try:
        n = int(profile.get("whatsnew_max_chars") or WHATS_NEW_MAX_CHARS)
    except (TypeError, ValueError):
        n = WHATS_NEW_MAX_CHARS
    return n if n > 0 else WHATS_NEW_MAX_CHARS


def _short_label(label, limit: int = _WHATS_NEW_LABEL_CHARS) -> str:
    """An internal task label as a storefront phrase.

    Labels are written for the pipeline, not for a user: they run to 200+ chars
    and often carry the mechanism after a separator ("One result surface for all
    five jobs: a shared ResultCard + action stack showing …"). Shipping the raw
    label put that whole sentence in front of users. Take the first clause and
    cut on a word boundary.

    The label's own casing is KEPT: lowercasing the first letter to fit a
    mid-sentence slot turned "PDF-Kit: home identity" into "pDF-Kit", and a
    mangled product name in a store listing is worse than a capital letter after
    a colon. The templates below label the line instead of embedding it.
    """
    raw = re.sub(r"\s+", " ", str(label or "").strip())
    text = _first_clause(label)
    # A label with no separator is already a single clause. Cutting it at a
    # width is not shortening a mechanism tail — it is truncating a complete
    # sentence, which `label_was_truncated` then reads as a fragment and
    # replaces with the generic "under-the-hood" note (v1.0.18 shipped that
    # for a 93-char, perfectly readable label). Keep it whole here; the store's
    # real cap is enforced by _trim_whatsnew afterwards.
    if not re.search(r"[—–:|]", raw):
        return text or "the app"
    if len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0]
        text = _strip_dangling(cut or text[:limit])
    return text or "the app"


def _first_clause(label) -> str:
    """The label up to its first separator, whitespace-collapsed."""
    text = re.split(r"\s*[—–:|]\s*", str(label or "").strip())[0].strip()
    return re.sub(r"\s+", " ", text)


# A word that cannot end a sentence: cutting a label at a width and leaving one
# of these behind ships copy like "Fixed: Pin the untested spine and the
# paywall's honesty a" (v3.13.74 did exactly this — the article was part of the
# next noun, which the cut had removed).
_DANGLING_TAIL = {
    "a", "an", "the", "and", "or", "but", "nor", "of", "to", "for", "with",
    "in", "on", "at", "by", "from", "into", "onto", "over", "under", "as",
    "than", "that", "which", "while", "when", "its", "their", "his", "her",
}


def _strip_dangling(text: str) -> str:
    """Drop trailing separators and any function word left with no noun after it."""
    out = str(text or "").rstrip(" ,;.-")
    while out:
        head, _, last = out.rpartition(" ")
        if last.lower() not in _DANGLING_TAIL:
            break
        out = head
    return out.rstrip(" ,;.-")


def label_was_truncated(label, limit: int = _WHATS_NEW_LABEL_CHARS) -> bool:
    """True when the derived storefront phrase is not the label's own clause.

    A truncated label is a fragment ("…the paywall's honesty"), and a fragment
    is not a release note: the templates below fall back to the honest generic
    note instead of shipping a sentence that stops mid-thought.

    A label with no separator was never cut: it is one complete clause, however
    long, and `_short_label` keeps it whole. Only a mechanism label (one that a
    separator trims to its first clause) can leave a fragment.
    """
    raw = re.sub(r"\s+", " ", str(label or "").strip())
    if not re.search(r"[—–:|]", raw):
        return False
    return len(_first_clause(label)) > limit


# A router/queue label is an identifier ("visual-complete-the-testing-and-2026-11-05"),
# not store copy. Deriving the note from one put that slug in front of testers.
_INTERNAL_LABEL_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){2,}$")
_INTERNAL_KIND_PREFIXES = ("feature-", "bugfix-", "visual-", "brand-", "store-",
                           "release-", "direction-")

_UNDER_THE_HOOD_NOTE = (
    "✓ Reliability and performance improvements across your library and discovery\n"
    "✓ Everything you already use keeps working smoothly\n"
)

# A queue label may be perfectly readable English and still be pipeline
# vocabulary: v1.5.40 shipped the play note "Fixed: Every declared screen is
# rendered and its honest states are asserted", which tells a user nothing about
# what changed and exposes the team's own test machinery. A note is judged by a
# different standard from a label, so the derived line is checked for engineering
# terms the storefront must never carry; a hit falls back to the honest generic
# note, and a task spec that wants specific user copy supplies the `whatsnew`
# field (which always wins).
_INTERNAL_COPY_RE = re.compile(
    r"\b("
    r"declared|assertion|assertions|asserted|asserts?|composables?|harness|"
    r"tests?|scenes?|renders?|rendered|rendering|unit[- ]tests?|instrumented|"
    r"roborazzi|robolectric|coverage|refactor(?:ed|ing)?|codegen|"
    r"gradle|kotlin|versionCode|version code|api level|lint|"
    r"smoke tests?|test suite|test file|diff|"
    r"analytics|telemetry|trackers?|funnels?|lifecycle|"
    r"apis?|endpoints?|backends?|servers?|"
    r"viewmodels?|repository|repositories|dao|database|sqlite|sql|schema|migrations?|room|"
    r"oauth|tokens?|jwt|credentials?|payloads?|http|rest|json|urls?|"
    r"bugfix|features?|worktrees?|branches|repos?|pipelines?|ci|pr|pull request|git|commits?|"
    r"crashes?|exceptions?|null pointer|npe|stack trace|handlers?|callbacks?|"
    r"kmp|sdks?|dependencies|dependency|wiring|dispatch(?:ed|er|es)?|"
    r"singletons?|impl|interfaces?|enums?"
    r")\b",
    re.IGNORECASE,
)


def _clean_consumer_copy(text: str) -> str:
    """Format an internal-ish phrase into clean consumer language if possible."""
    t = (text or "").strip()
    # Strip pipeline prefixes
    t = re.sub(r"^(dt[-_]|parked/)+", "", t, flags=re.I)
    t = re.sub(r"^(bugfix|feature|visual|revamp|motion|brand|store)[-_]+", "", t, flags=re.I)
    # Strip trailing date or hash or counter
    t = re.sub(r"[-_]\d{4}[-_]\d{2}[-_]\d{2}.*$", "", t)
    t = re.sub(r"[-_][0-9a-f]{7,}.*$", "", t)
    t = re.sub(r"[-_]\d{2,4}$", "", t)
    t = t.replace("-", " ").replace("_", " ").strip()
    if t:
        return t[0].upper() + t[1:]
    return ""


def _is_internal_copy(text: str) -> bool:
    """True when a derived note line describes the pipeline, not the product."""
    raw = str(text or "")
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    return bool(_INTERNAL_COPY_RE.search(raw) or _INTERNAL_COPY_RE.search(split))


def _is_internal_label(label: str) -> bool:
    """True when `label` is an internal identifier rather than user-facing copy."""
    text = (label or "").strip()
    if not text or " " in text:
        return False
    if text.startswith(_INTERNAL_KIND_PREFIXES):
        return True
    return bool(_INTERNAL_LABEL_RE.match(text))


def _trim_whatsnew(text: str, max_chars: int) -> tuple[str, bool]:
    """Clamp a note to the allowed length, cutting on a line boundary when the
    note is bulleted so no bullet is lost mid-word. Returns (text, trimmed)."""
    if len(text) <= max_chars:
        return text, False
    body = text[:max_chars]
    lines = body.rstrip().splitlines()
    if len(lines) > 1:
        lines = lines[:-1] or [body]
        kept = "\n".join(lines)
        return kept + "\n", True
    cut = body.rsplit(" ", 1)[0] if " " in body else body
    return cut.rstrip() + "\n", True


def _whatsnew_text(task: dict, max_chars: int = WHATS_NEW_MAX_CHARS) -> str:
    """Honest Play release notes per task TYPE, within the store's length limit.

    The motion template used to be written for every release, so a feature or
    bugfix release claimed "No functional changes — all existing features behave
    exactly as before" (false, and exactly backwards for a behaviour change).
    A spec may supply an explicit `whatsnew` string; otherwise this per-type
    default is used. Everything is clamped to `max_chars`, because Play rejects
    an over-long note and a rejected upload is a failed release.
    """
    explicit = (task.get("whatsnew") or "").strip()
    if explicit:
        text = explicit if explicit.endswith("\n") else explicit + "\n"
    else:
        # Check if user_sees is available and clean of engineering words
        user_sees = (task.get("user_sees") or "").strip()
        if user_sees and not _is_internal_copy(user_sees):
            clean_sees = user_sees.rstrip(". ") + "."
            text = (f"✓ {clean_sees}\n"
                    "✓ Everything you already use keeps working smoothly\n")
        else:
            raw_label = (task.get("surface", {}) or {}).get("label") or task.get("label") or ""
            cleaned = _clean_consumer_copy(raw_label)
            label = _short_label(cleaned or raw_label)
            ttype = task.get("type", "motion")
            if _generic_note_reason(task) or not cleaned or _is_internal_copy(label):
                # An id — or a sentence about declared screens, scenes and assertions,
                # or a label cut to a fragment — is not a release note: say what
                # actually changed for the user instead of printing the pipeline's
                # own vocabulary.
                text = _UNDER_THE_HOOD_NOTE
            elif ttype == "motion":
                text = (f"✓ Polished: {label}\n"
                        "✓ No functional changes — everything works exactly as before\n")
            elif ttype == "bugfix":
                text = (f"✓ Fixed: {label}\n"
                        "✓ Nothing else changed — everything you already use behaves the same way\n")
            else:
                # feature / anything else that changes behaviour: never claim "no changes"
                text = (f"✓ New in this update: {label}\n"
                        "✓ Everything you already use keeps working the same way\n")
    return _trim_whatsnew(text, max_chars)[0]


def _normalize_task(task) -> dict:
    """A task spec dict, or a bare label string (legacy caller shape)."""
    if isinstance(task, str):
        return {"type": "motion", "surface": {"label": task}}
    return task if isinstance(task, dict) else {}


def _generic_note_reason(task) -> str | None:
    """Why this task's DERIVED note falls back to the generic under-the-hood copy.

    None when the note can be derived from the label (or the spec carries an
    explicit `whatsnew`). Shared by `_whatsnew_text` (which ships the fallback)
    and `write_whatsnew` (which must SAY it did), because on 2026-11-10 those two
    disagreed: a label that read "stop rendering a Drag button beside Preview"
    tripped the engineering-vocabulary filter, the release shipped "Under-the-hood
    reliability and performance improvements" for a release that visibly changed a
    screen, and the run log only printed a character count — so nobody knew the
    note said nothing until the build was already on the internal track.
    """
    task = _normalize_task(task)
    if _explicit_whatsnew(task):
        return None
    surface = task.get("surface", {}) or {}
    label = _short_label(surface.get("label"))
    if _is_internal_label(label):
        return "the task label is a pipeline id, not store copy"
    if _is_internal_copy(label):
        return "the task label uses engineering words"
    if label_was_truncated(surface.get("label")):
        return "the task label would ship as a truncated fragment"
    return None


def _explicit_whatsnew(task) -> str:
    return (str(_normalize_task(task).get("whatsnew") or "")).strip()


def whatsnew_preview(project: Path, task, root: Path | None = None) -> str:
    """Exact note a release WOULD ship for `task`, without writing anything.

    Three sources, one order:
      1. an explicit per-release `whatsnew` in the task spec — always wins,
         including on an owner-curated project (the spec is this release's
         authored copy, not the boilerplate template the curation protects
         against);
      2. on a curated project with no authored copy, the file on disk
         (`root`, the worktree when the caller has one);
      3. otherwise the per-type template.

    Split out of `write_whatsnew` so the release gate can judge the note
    BEFORE anything is written or bumped: a blocked release must leave the
    tree exactly as clean as it found it.
    """
    profile = profile_of(project)
    rel = profile.get("whatsnew_file")
    if not rel:
        return ""
    if profile.get("whatsnew_curated") and not _explicit_whatsnew(task):
        wf = Path(root or project) / rel
        return wf.read_text() if wf.exists() else ""
    return _whatsnew_text(_normalize_task(task), whatsnew_max_chars(profile))


def _ledger_rows_by_version(state: dict) -> list[tuple[str, list[dict]]]:
    """(version, its ledger rows) in the order the ledger first names them.

    A release appends ONE ROW PER TOUCHED PATH, and each row carries the commit
    that PATH's change landed on — the rows of one version are not all the bump
    (a code file can be recorded at the task commit, the note at the bump commit).
    """
    rows: dict[str, list[dict]] = {}
    order: list[str] = []
    for entry in state.get("shipped") or []:
        if not isinstance(entry, dict):
            continue
        version = str(entry.get("version") or "")
        if not version:
            continue
        if version not in rows:
            rows[version] = []
            order.append(version)
        rows[version].append(entry)
    return [(v, rows[v]) for v in order]


def shipped_notes(project: Path, rel: str, limit: int = 2) -> list[tuple[str, str]]:
    """(version, committed note) for the most recent distinct SHIPPED versions,
    newest first. The ledger, not tags: a tag is pushed before CI runs, so a
    tag whose upload failed never reached a user and must not count as "the
    store's current text".

    The note is read from the row that COVERS it (`rel` itself, or the glob the
    release recorded for it), not from whatever row was written last: the note
    lands with the bump, while a code row can name the task commit that predates
    it. Reading the newest row reported a fresh note as a repeat — on
    2026-11-24 v1.0.91-rc.1's own note was compared against v1.0.90's because
    the last row for the version named `a0d8979` (the task commit) while the
    note landed in `13ca10f` (the bump), so `store-readiness` called a correct
    release note a BLOCKER.
    """
    state = state_of(project)
    out: list[tuple[str, str]] = []
    for version, rows in reversed(_ledger_rows_by_version(state)):
        covering = [r for r in rows if target_matches(rel, [r.get("target")])]
        for entry in reversed(covering or rows):
            commit = str(entry.get("commit") or "")
            if not commit:
                continue
            r = git(["show", f"{commit}:{rel}"], cwd=project, timeout=60)
            if r.returncode != 0 or not r.stdout.strip():
                continue
            out.append((version, r.stdout))
            break
        if len(out) >= limit:
            break
    return out


def previous_shipped_note(project: Path, rel: str) -> tuple[str, str]:
    """(version, committed note) of the last release that actually SHIPPED."""
    tail = shipped_notes(project, rel, limit=1)
    if tail:
        return tail[0]
    # No usable ledger row (fresh clone, a project that records by hand): fall
    # back to the latest tag, which is still a real user-visible release.
    latest = remote_latest_release(project)
    if latest:
        prefix = profile_of(project).get("tag_prefix", "v")
        r = git(["show", f"{prefix}{latest['version']}:{rel}"], cwd=project, timeout=60)
        if r.returncode == 0 and r.stdout.strip():
            return latest["version"], r.stdout
    return "", ""


def whatsnew_gate(project: Path, task, root: Path | None = None,
                  log: RunLog | None = None) -> tuple[bool, str]:
    """Refuse a release whose store note would repeat the previous one verbatim,
    or contains internal engineering vocabulary.

    THE DEFECT THIS CLOSES:
    1. A stale note: one project shipped 28 consecutive releases behind a single note.
    2. A technical note: release notes generated for Google Play carried internal engineering
       jargon (e.g. 'Standardized AnalyticsTracker', 'OAuthCallbackHandler', 'Room migration').
       Play Store 'What's new' is public copy for everyday users; technical detail belongs in
       tester notes for Firebase App Distribution.
    """
    profile = profile_of(project)
    rel = profile.get("whatsnew_file")
    if not rel:
        return True, "no release-note file declared"
    note = whatsnew_preview(project, task, root=root).strip()
    if not note:
        return False, (f"'{rel}' is empty — Play will show no release note for this "
                       "build. Write this release's line into the task spec's "
                       '"whatsnew" field (or the note file) before releasing.')

    if _is_internal_copy(note):
        split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", note)
        hits = sorted({m.group(0).lower() for m in _INTERNAL_COPY_RE.finditer(f"{note} {split}")})
        return False, (
            f"release note contains technical engineering vocabulary ({', '.join(hits[:6])!r}) — "
            "Google Play 'What's new' is public consumer copy. Describe the user experience or benefit, "
            f"not internal code or architecture. Edit '{rel}' or the task spec's 'whatsnew' field."
        )

    prev_version, prev_note = previous_shipped_note(project, rel)
    if prev_note.strip() and prev_note.strip() == note:
        return False, (
            f"this release's note is identical to the one shipped in v{prev_version} — "
            "the store would show the previous release's words again. Give this release "
            f'its own line in the task spec\'s "whatsnew" field (or edit {rel}) and re-run. '
            "A curated note is the owner's last word, not a frozen one.")
    detail = (f"differs from v{prev_version}'s note" if prev_note.strip()
              else "no previous shipped note to compare")
    if log:
        log(f"whatsnew gate: ok — {detail}")
    return True, detail


def write_tester_notes(worktree: Path, task: dict, version: str, code: int | None = None,
                       log: RunLog | None = None) -> str:
    """Write rich, detailed release notes for QA and internal testers to distribution/tester-notes.md.

    This is the counterpart to the public Play Store What's New:
    - Play Store note: public, non-technical, consumer benefits, length-capped.
    - Firebase App Distribution: detailed change, problem statement, acceptance checklist,
      modified surfaces, test affordances.
    """
    task = _normalize_task(task)
    surface = task.get("surface", {}) or {}
    label = surface.get("label") or task.get("label") or task.get("id") or "release"
    ttype = task.get("type") or "change"
    advances = task.get("advances") or "none"
    problem = (task.get("problem") or task.get("reason") or "").strip()
    user_sees = (task.get("user_sees") or "").strip()
    done_when = task.get("done_when") or []
    if isinstance(done_when, str):
        done_when = [done_when]
    areas = whatsnew_test_areas(task)

    code_str = f" ({code})" if code else ""
    lines = [
        f"# Build v{version}{code_str} — Tester Notes",
        "",
        "### Overview",
        f"- **Task**: `{label}`",
        f"- **Kind**: `{ttype}`",
        f"- **Advances**: `{advances}`",
    ]
    if problem:
        lines.extend(["", "### Problem / Intent", f"{problem}"])
    if user_sees:
        lines.extend(["", "### User Impact", f"{user_sees}"])

    if done_when:
        lines.extend(["", "### Verification Checklist (Done When)"])
        for item in done_when:
            lines.append(f"- [ ] {item}")

    if areas:
        lines.extend(["", "### Modified Surfaces", ", ".join(f"`{a}`" for a in areas)])

    whatsnew = _explicit_whatsnew(task)
    if whatsnew:
        lines.extend(["", "### Public Store Note (Play Store)", f"> {whatsnew}"])

    lines.extend([
        "",
        "### Test Affordances",
        "- Test-only affordances enabled (email/password sign-in, seeded readers, mock backend).",
        "",
    ])

    content = "\n".join(lines)
    dest_dir = worktree / "distribution"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "tester-notes.md"
    dest_file.write_text(content)
    if log:
        log(f"tester notes: written {len(content)} chars to distribution/tester-notes.md for Firebase App Distribution")
    return content


def write_whatsnew(worktree: Path, task, log: RunLog | None = None) -> str | None:
    """Write the release note for `task`. Accepts a task spec dict, or a bare
    label string (legacy caller shape → motion template). Returns what the file
    now holds (None when the project ships no note).

    A project whose profile sets `whatsnew_curated` owns these notes by hand: the
    pipeline never invents the boilerplate template for it. It DOES write an
    explicit per-release `whatsnew` from the task spec — that is this release's
    authored copy, and refusing it is what froze one project's note for 28
    releases. `whatsnew_gate` runs before this, so the note only lands when it
    differs from the last shipped one.
    """
    task = _normalize_task(task)
    profile = profile_of(worktree)
    wf_rel = profile.get("whatsnew_file")
    if not wf_rel:
        return None
    wf = worktree / wf_rel
    if not wf.exists():
        return None
    explicit = _explicit_whatsnew(task)
    if profile.get("whatsnew_curated") and not explicit:
        text = wf.read_text()
        if log:
            log(f"whatsnew: '{wf_rel}' is owner-curated and this spec carries no "
                f"authored note — kept as-is ({len(text)} chars)")
        return text
    if profile.get("whatsnew_curated") and log:
        log(f"whatsnew: owner-curated project, but this spec carries an explicit "
            f"note — writing the release's own copy")
    cap = whatsnew_max_chars(profile)
    text = _whatsnew_text(task, cap)
    if log:
        reason = _generic_note_reason(task)
        if reason:
            log(f"whatsnew: {reason} — shipping the GENERIC under-the-hood note, "
                "which tells a user nothing; put the user-facing line in the task "
                "spec's (or queue entry's) `whatsnew`")
    if log:
        raw = _whatsnew_text(task, 10 ** 9)
        if len(raw) > cap:
            log(f"whatsnew: trimmed {len(raw)} → {len(text)} chars (limit {cap})")
        else:
            log(f"whatsnew: {len(text)}/{cap} chars")
    wf.write_text(text)
    return text


def whatsnew_read(project: Path, commit: str = "") -> str:
    """The release note that actually SHIPPED for `commit` (the committed copy,
    not whatever is in a working tree), so a run report quotes the real note.
    Falls back to the project's own file, then to ''."""
    rel = profile_of(project).get("whatsnew_file")
    if not rel:
        return ""
    if commit:
        r = git(["show", f"{commit}:{rel}"], cwd=project, timeout=60)
        if r.returncode == 0:
            return r.stdout
    # No commit given (e.g. `devteam rc` after the worktree is gone): the SHIPPED
    # copy lives at origin/main. Reading the owner's checkout instead quotes a
    # note from however many commits ago it was last pulled — on 2026-10-30 a
    # shipped note was reported as the previous release's "maintenance release".
    shipped = read_delivery_file(project, rel, fallback_to_checkout=False)
    if shipped:
        return shipped
    p = Path(project) / rel
    return p.read_text() if p.exists() else ""


def whatsnew_test_areas(task: dict, limit: int = 6) -> list[str]:
    """Human-readable places this release changed, for the run report's manual
    test list. Derived from the task's target paths — never invented: a glob
    shows as the folder it covers, a file as its own name, and the common
    directory prefix is dropped so the list reads as 'feature/split/…'.

    A spec's `targets` is sometimes a LIST holding one comma-joined string (the
    queue stores `target` that way and `pick` wraps it), so each item is split
    again on commas — a path can never contain one, but a joined list always
    does."""
    raw_items: list[str] = []
    targets = (task.get("surface", {}) or {}).get("targets") or task.get("target") or []
    for item in target_items(targets):
        raw_items.extend(p.strip() for p in item.split(",") if p.strip())
    items: list[str] = []
    for raw in raw_items:
        t = raw.rstrip("/")
        if t.endswith("/**"):
            t = t[:-3]
        if t and t not in items:
            items.append(t)
    if len(items) > 1:
        prefix = os.path.commonprefix(items).rsplit("/", 1)[0]
        if prefix:
            items = [i[len(prefix) + 1:] if i.startswith(prefix + "/") else i for i in items]
    return [i[3:] if i.startswith("**/") else i for i in items][:limit]


def bump_subject(task: dict, new_version: str) -> str:
    """Commit subject for the version-bump commit, named for the task's real
    kind. It used to say "... motion" for every release, so a feature or bugfix
    release mislabelled history (`git log`) even though the Play release notes
    were already type-aware."""
    label = (task.get("surface", {}) or {}).get("label") or "app"
    kind = task.get("type", "motion")
    return f"chore: bump version to {new_version} for {str(label).lower()} {kind} (dev-team)"


def push_and_deliver(project: Path, worktree: Path, task: dict, new_version: str,
                     log: RunLog, max_retries: int = 3, code: int | None = None) -> dict:
    """Push the release commit/tag and monitor CI until it succeeds.

    A retry RE-RUNS THE SAME WORKFLOW for the SAME version. It used to re-bump the
    version on every attempt, which is the worst of both worlds: a flaky upload
    could ship `1.0.10` when the artifact that was tested and reviewed was
    `1.0.9`, and the version you approved never existed in the store. A version
    is fixed by its release commit; if the run cannot be re-run, the honest
    answer is "fix it and release again", which allocates a new version openly
    instead of silently.
    """
    profile = profile_of(project)
    branch = profile["main_branch"]
    # What a self-hosted dispatch should build: the version TAG when delivery
    # is tag-gated (the tag carries the release), otherwise the main branch.
    dispatch_ref = str(profile.get("main_branch") or "main")
    run_id: str | None = None
    last_error = ""
    ci: dict = {}

    for attempt in range(1, max_retries + 1):
        if attempt > 1:
            if not run_id:
                return {"delivered": False, "version": new_version,
                        "error": "CI failed and the run id is unknown — cannot re-run; "
                                 "fix the cause and release again (a new version is allocated openly)",
                        "ci": {}}
            # A billed-out account fails every re-run the same way: re-running it
            # twice cost ~2 minutes per release (2026-11-30) before the fallback
            # below ran. Ask first; a billing block goes straight to the
            # self-hosted dispatch.
            try:
                blocked, _why = billing_blocked(project, run_id, log)
            except Exception:  # an unreadable annotation is not a verdict — retry as before
                blocked = False
            if blocked:
                log(f"CI run {run_id} was refused by GitHub Actions billing — "
                    "skipping re-runs, going to the self-hosted runner")
                break
            log(f"retry {attempt}/{max_retries}: re-running CI run {run_id} for v{new_version} "
                "(same version, same commit)")
            rr = run(["gh", "run", "rerun", str(run_id), "-R", profile["repo_slug"]],
                     project, timeout=120)
            if rr.returncode != 0:
                detail = (rr.stdout + rr.stderr)[-160:]
                # A RUN THAT IS STILL IN PROGRESS CANNOT BE RE-RUN, and that refusal is
                # not a delivery verdict. On 2026-11-20 a tag-gated run was still
                # "running" when the retry fired (its jobs had not even started), so
                # the release returned `undelivered` on the spot — and the
                # billing-blocked fallback below never ran, while the same workflow
                # then delivered from the self-hosted machine when dispatched by hand.
                # Wait for the run that is already there; only a finished, failed run
                # is a reason to give up on this version.
                if "already running" in detail.lower():
                    log(f"CI run {run_id} is still running — waiting for it instead of re-running it")
                    ci = await_ci(project, {"commit": _pushed_sha(worktree), "run_id": str(run_id)})
                    if ci.get("conclusion") == "success":
                        return {"delivered": True, "commit": _pushed_sha(worktree),
                                "version": new_version, "ci": ci}
                last_error = f"could not re-run CI run {run_id}: {detail}"
                log(last_error)
                break
            ci = await_ci(project, {"commit": _pushed_sha(worktree), "run_id": str(run_id)})
            if ci.get("conclusion") == "success":
                return {"delivered": True, "commit": _pushed_sha(worktree),
                        "version": new_version, "ci": ci}
            continue

        # An untracked file in the worktree is staged by `git add -A` and rides
        # into the release commit. A crashed or interrupted developer session can
        # leave scratch files behind (a stray `.diskprobe` was found this way), and
        # scope_check cannot catch them: it blocks FROZEN paths, and a stray file is
        # under no path at all. A file INSIDE the task's allow-list is the task's own
        # new source (a new test, a new composable) and is expected — warning about
        # those drowned the real signal: a run whose whole deliverable was seven new
        # files warned that all seven "belong to no task". So classify first, and be
        # loud only about what is outside the allow-list.
        untracked = [f for f in git(["ls-files", "--others", "--exclude-standard"],
                                    cwd=worktree).stdout.splitlines() if f.strip()]
        targets = (task.get("surface", {}) or {}).get("targets")
        outside = [f for f in untracked if not target_matches(f, targets)]
        inside = [f for f in untracked if target_matches(f, targets)]
        if outside:
            shown = ", ".join(outside[:8]) + (" …" if len(outside) > 8 else "")
            log(f"WARNING: {len(outside)} untracked file(s) OUTSIDE the task's allow-list "
                f"will be committed with this change — check they are not scratch left by a "
                f"crashed session: {shown}")
        if inside:
            log(f"  {len(inside)} new file(s) inside the task's allow-list → committed with the change")

        git(["add", "-A"], cwd=worktree)
        rc = git(["commit", "-m", bump_subject(task, new_version)], cwd=worktree)
        if rc.returncode != 0:
            # A RETRY AFTER A REJECTED PUSH FINDS THE BUMP ALREADY COMMITTED. The
            # first attempt writes the version bump and then loses the push race;
            # the second attempt has a clean tree, `git commit` says "nothing to
            # commit" and the release died with "bump commit failed" even though
            # the version was sitting in HEAD, ready to push (2026-11-11).
            dirty = git(["status", "--porcelain"], cwd=worktree).stdout.strip()
            head_note = git(["log", "-1", "--format=%s"], cwd=worktree).stdout.strip()
            if dirty:
                return {"delivered": False, "error": "bump commit failed", "ci": {}}
            log(f"nothing to commit — the bump is already in HEAD ({head_note[:70]}); "
                f"pushing it instead of re-bumping")

        sha = git(["rev-parse", "HEAD"], cwd=worktree).stdout.strip()
        log(f"pushing {sha[:8]} → origin {branch} "
            "(CI → build → internal testing)")
        r = git(["push", "origin", f"HEAD:{branch}"], cwd=worktree, timeout=180)
        if r.returncode != 0:
            log("push rejected — remote moved since base; rebasing")
            git(["fetch", "origin"], cwd=project, timeout=120)
            rb = git(["rebase", f"origin/{branch}"], cwd=worktree, timeout=180)
            if rb.returncode != 0:
                git(["rebase", "--abort"], cwd=worktree)
                return {"delivered": False, "error": "push rejected and rebase failed", "ci": {}}
            r = git(["push", "origin", f"HEAD:{branch}"], cwd=worktree, timeout=180)
            if r.returncode != 0:
                return {"delivered": False, "error": "push failed twice", "ci": {}}
        log("pushed to origin main")
        # The rebase REWROTE the commit: `sha` was read before the push, so a
        # rejected push left it pointing at a commit that no longer exists and
        # `await_ci` then waited 30 minutes for a CI run that could never appear
        # (observed 2026-11-04: the run was green, the release hung). Re-read it
        # from the tree that was actually pushed.
        sha = git(["rev-parse", "HEAD"], cwd=worktree).stdout.strip() or sha
        # Tag-gated CI: some projects release on `v*` tags only — the bump push
        # alone would never deliver. Push the version tag when profile says so.
        if profile.get("ci_trigger", "bump") == "tag":
            tag = f'{profile.get("tag_prefix", "v")}{new_version}'
            r = git(["tag", tag], cwd=worktree)
            if r.returncode != 0:
                log(f"tag {tag} not created locally (may already exist)")
            else:
                r = git(["push", "origin", tag], cwd=worktree, timeout=120)
                if r.returncode == 0:
                    log(f"pushed tag {tag} → CI (tag-gated delivery)")
                    dispatch_ref = tag
                else:
                    log(f"tag push failed: {(r.stdout + r.stderr)[-200:]}")
        ci = await_ci(project, {"commit": sha})
        run_id = str(ci.get("run_id") or "") or None

        if ci.get("conclusion") == "success":
            return {"delivered": True, "commit": sha, "version": new_version,
                    "code": code, "ci": ci}

        if attempt < max_retries:
            log(f"CI {ci.get('conclusion', 'unknown')} on attempt {attempt}/{max_retries} — retrying")
        else:
            log(f"CI failed after {max_retries} attempts — giving up")

    result = {"delivered": False, "error": last_error or f"CI failed after {max_retries} attempts",
              "ci": ci, "commit": sha, "version": new_version}
    # A RED RUN IS NOT ALWAYS A CODE FAILURE (owner directive 2026-11-16). When
    # GitHub refuses to start the jobs because the account cannot pay for
    # minutes, retrying three times re-proves the same thing and the run ends
    # with testers holding nothing.
    #
    # THE ONLY ANSWER TO A BILLED-OUT ACCOUNT IS THE SAME WORKFLOW ON A MACHINE
    # GITHUB DOES NOT METER (owner directive 2026-11-16). Re-dispatching it with
    # `runner=local` delivers the real signed AAB to Play internal testing AND the
    # debug APK to the project's Firebase group, because both jobs are in that one
    # workflow. There is deliberately no second, local-only channel: it could only
    # ever reach testers, and three releases ended up tagged-but-undelivered
    # because a green side channel made the gap look smaller than it was.
    try:
        blocked, why = billing_blocked(project, ci.get("run_id"), log)
        if blocked:
            rid = dispatch_local_run(project, dispatch_ref, log)
            if rid:
                again = await_ci(project, {"commit": sha, "run_id": rid}, log)
                if again.get("conclusion") == "success":
                    log("delivered on the self-hosted runner — Play internal testing updated")
                    return {"delivered": True, "commit": sha, "version": new_version,
                            "code": code, "ci": again, "rail": "self-hosted"}
                log("the self-hosted run did not deliver either")
            result["ci_blocked_by_billing"] = True
            result["error"] = ("CI could not start: GitHub Actions billing "
                               f"({why}) — Play internal testing was NOT updated"
                               + ("" if profile.get("ci", {}).get("self_hosted")
                                  else "; declare ci.self_hosted to deliver from this machine"))
            log(result["error"])
    except SystemExit as e:  # a failed dispatch must not mask the CI verdict
        log(f"self-hosted dispatch failed: {e}")
        result["self_hosted_error"] = str(e)
    return result


# The exact words GitHub puts on a run whose jobs never started because the
# account cannot pay for minutes. Matched case-insensitively; both phrases are
# emitted today, and a subset match is enough to name the cause rather than
# guess it.
BILLING_SIGNS = (
    "recent account payments have failed",
    "spending limit needs to be increased",
    # 2026-11-17: GitHub refuses the job with this annotation when a plan's
    # included Actions minutes are exhausted. It is the same cause as the two
    # above (the account cannot pay for the job), and a run that never started
    # can only be carried by the same workflow on a self-hosted runner.
    "actions budget is preventing further use",
)


def _job_annotations(project: Path, slug: str, rid: str) -> list[str]:
    """Every annotation message GitHub attached to a run's own jobs.

    `gh run view` prints a run's annotations in some gh versions and silently
    omits them in others (seen 2026-11-19: `gh run view` showed a red run with a
    blank job, while the check-run carried "The job was not started because an
    Actions budget is preventing further use"). A run whose jobs never started
    has no log at all, so the annotations endpoint is the only place the cause
    is always stated — but it is the second opinion, never the only one.

    Best-effort by design: an unreadable answer is [], because a dispatch must
    never fire on a guess.
    """
    r = run(["gh", "api", f"repos/{slug}/actions/runs/{rid}/jobs"],
            project, timeout=90)
    if r.returncode != 0:
        return []
    try:
        jobs = (json.loads(r.stdout or "{}") or {}).get("jobs") or []
    except (ValueError, AttributeError):
        return []
    messages: list[str] = []
    for job in jobs:
        jid = str((job or {}).get("id") or "").strip()
        if not jid:
            continue
        a = run(["gh", "api", f"repos/{slug}/check-runs/{jid}/annotations"],
                project, timeout=90)
        if a.returncode != 0:
            continue
        try:
            items = json.loads(a.stdout or "[]")
        except ValueError:
            continue
        for item in items if isinstance(items, list) else []:
            message = str((item or {}).get("message") or "").strip()
            if message:
                messages.append(message)
    return messages


def billing_blocked(project: Path, run_id: str | None,
                    log: RunLog | None = None) -> tuple[bool, str]:
    """Is the CI run red because GitHub refused to bill for the job?

    Reads the run's own annotations — the only place GitHub states the cause —
    and returns (blocked, the line that says so). A missing run id or an
    unreadable run answers False: a dispatch must never fire on a guess.

    Two sources, in order: the run view (one call, which carries the annotation
    text on most gh versions) and then the jobs' check-run annotations (where it
    is always present, and the only place it exists for a run whose jobs never
    started).
    """
    rid = str(run_id or "").strip()
    if not rid:
        return (False, "")
    profile = profile_of(project)
    slug = str(profile.get("repo_slug") or "")
    r = run(["gh", "run", "view", rid, "-R", slug], project, timeout=90)
    text = ((r.stdout or "") + (r.stderr or "")).lower()
    if r.returncode != 0:
        return (False, "")
    for sign in BILLING_SIGNS:
        if sign in text:
            if log:
                log("CI is blocked by GitHub Actions billing — this is not a code failure")
            return (True, sign)
    if slug:
        annotations = " \n ".join(_job_annotations(project, slug, rid)).lower()
        for sign in BILLING_SIGNS:
            if sign in annotations:
                if log:
                    log("CI is blocked by GitHub Actions billing — this is not a code failure")
                return (True, sign)
    return (False, "")


def dispatch_local_run(project: Path, ref: str, log: RunLog | None = None) -> str:
    """Ask the SAME workflow to build on the project's declared machine.

    Returns the new run id, or "" when this cannot help: no `ci.self_hosted`
    labels declared, a project copy rendered before TEMPLATE_VERSION 3 (no
    `runner` input to set), or gh refusing the dispatch. Silence would be worse
    than a wasted call — every reason is logged, and the caller falls through to
    the tester channel either way.
    """
    profile = profile_of(project)
    ci = profile.get("ci") or {}
    if not ci.get("self_hosted"):
        return ""
    slug = str(profile.get("repo_slug") or "")
    wf = _workflow(profile)
    if not slug or not ref:
        return ""
    before = {str(e.get("databaseId") or "") for e in _ci_runs(project, slug, wf, how=12)}
    r = run(["gh", "workflow", "run", wf, "-R", slug, "--ref", ref,
             "-f", "runner=local"], project, timeout=120)
    if r.returncode != 0:
        detail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        if log:
            log("could not dispatch a self-hosted release"
                + (f": {detail[-1][:200]}" if detail else "")
                + " (a workflow rendered before TEMPLATE_VERSION 3 has no runner input)")
        return ""
    # The dispatch answers with nothing, so the run has to be found: it is the
    # newest run this repository did not have a moment ago.
    for _ in range(12):
        time.sleep(5)
        for entry in _ci_runs(project, slug, wf, how=12):
            rid = str(entry.get("databaseId") or "")
            if rid and rid not in before:
                if log:
                    log(f"dispatched CI run {rid} on the self-hosted runner for {ref}")
                return rid
    return ""


def version_code_in(text: str) -> int | None:
    """The versionCode literal a Gradle version file carries, or None.

    The SAME reading the CI template does, so the pipeline and the workflow
    cannot disagree about which build a commit describes: the last standalone
    number on a `versionCode` line, ignoring digits inside identifiers
    (`versionCodeOverride`, `minSdk`) and the other terms of an expression. A
    file that mentions `versionCode` on an earlier line without a literal (an
    override expression, a comment) does not hide the assignment below it.
    """
    codes: list[str] = []
    for line in text.splitlines():
        if "versionCode" not in line:
            continue
        codes += re.findall(r"(?<![\w.])(\d+)(?![\w.])", line)
    return int(codes[-1]) if codes else None


def version_code_at(project: Path, sha: str) -> int | None:
    """The versionCode the COMMIT `sha` stamped, or None when it cannot be read.

    Read from the commit, not the working tree: the whole point is to ask what
    the tagged release says, and a checkout may have moved on (or be dirty).
    """
    profile = profile_of(project)
    r = git(["show", f"{sha}:{profile['version_file']}"], cwd=project)
    if r.returncode != 0:
        return None
    return version_code_in(r.stdout or "")


def pending_delivery(project: Path, log: RunLog | None = None) -> dict | None:
    """The last released version, WHEN IT IS NEITHER ON PLAY NOR DELIVERED BY CI.

    Derived from the store, git and GitHub — never from remembered state — so it
    cannot outlive the condition it describes: the moment that version is
    delivered the answer is None and the next release proceeds normally. A red
    run for any OTHER reason is not returned: that is an ordinary failure to fix
    and re-release.
    """
    profile = profile_of(project)
    latest = remote_latest_release(project)
    if not latest:
        return None
    tag = f"{profile.get('tag_prefix', 'v')}{latest['version']}"
    sha = git(["rev-parse", f"{tag}^{{commit}}"], cwd=project).stdout.strip()
    if not sha:
        return None
    # THE STORE IS THE AUTHORITY when we are about to refuse. A version Play
    # already holds is delivered no matter WHICH runner carried it: a
    # self-hosted fallback, a re-run, or an upload made outside CI. Keying only
    # on "a green run for the tag's commit" left a delivered version blocking the
    # next release forever — observed 2026-11-16: GitHub refused every hosted job
    # for billing, the stranded v1.0.71 was uploaded to `internal` from the
    # owner's Mac, and Play reported versionCode 10113 while this said "pending".
    # Asked only here, so the ordinary green path never pays for a store call.
    for entry in _ci_runs(project, profile.get("repo_slug", ""), _workflow(profile)):
        if str(entry.get("headSha") or "") != sha:
            continue
        if entry.get("conclusion") == "success":
            return None
        rid = str(entry.get("databaseId") or "")
        blocked, why = billing_blocked(project, rid, log)
        if not blocked:
            return None
        code = version_code_at(project, sha)
        if code:
            floor, where = play_max_version_code(project)
            if floor >= code:
                if log:
                    log(f"v{latest['version']} is already on Play (versionCode {code}, "
                        f"store at {floor} — {where}) — nothing pending")
                return None
        return {"version": latest["version"], "run_id": rid, "commit": sha,
                "reason": "github_actions_billing", "evidence": why}
    return None


def _workflow(profile: dict) -> str:
    return str(profile.get("ci_workflow") or profile.get("ci", {}).get("workflow") or "release.yml")


def _pushed_sha(worktree: Path) -> str:
    return git(["rev-parse", "HEAD"], cwd=worktree).stdout.strip()


def _ci_runs(project: Path, slug: str, wf: str, how: int = 8) -> list[dict]:
    import json
    r = run(["gh", "run", "list", "-R", slug, "--workflow", wf, "-L", str(how),
             "--json", "databaseId,status,conclusion,headSha"], project, timeout=60)
    if r.returncode != 0:
        return []
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def await_ci(project: Path, target, log: RunLog | None = None,
             max_wait_s: int = 1800) -> dict:
    """Wait for the CI run for `target`; return its conclusion AND its run id.

    `target` is a commit sha (string) or {"commit": sha, "run_id": id}. The run id
    matters because a retry re-runs that exact run instead of minting a new
    version, so it is returned on every completed answer.
    """
    if isinstance(target, str):
        target = {"commit": target}
    sha = str(target.get("commit") or "")
    want_run = str(target.get("run_id") or "")
    profile = profile_of(project)
    slug = profile["repo_slug"]
    wf = profile["ci_workflow"]
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        for e in _ci_runs(project, slug, wf):
            run_id = str(e.get("databaseId") or "")
            if want_run and run_id != want_run:
                continue
            if not want_run and sha and e.get("headSha") != sha:
                continue
            if e.get("status") != "completed":
                continue
            if log:
                log(f"CI {(sha or run_id)[:8]}: {e.get('conclusion')} — internal testing "
                    + ("updated" if e.get("conclusion") == "success" else "NOT updated"))
            return {"status": "completed", "conclusion": e.get("conclusion"),
                    "run_id": run_id}
        time.sleep(60)
    if log:
        log("CI still running — alarm will reconcile later")
    return {"status": "pending"}
