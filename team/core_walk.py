"""Core journeys: the app's job, done on a device, with a result a machine checks.

WHY THIS EXISTS (owner, 2026-12-01, after one app shipped broken)
----------------------------------------------------
One app shipped 54 releases while its signature pad, its camera and its photo
burst did not work. Every gate was green, because every gate asked the wrong
question:

  * a milestone closed on "the file exists" — `BurstRecorder.kt` was the evidence
    that photo burst shipped, and nobody ever took a burst;
  * a walk passed when it REACHED a screen — the sign-off journey's goal was to
    see the signature blocks, never to sign;
  * the walk pre-granted the camera permission, so the one prompt the app never
    asked a real user for could not be missed by the walk either;
  * only the changed screen was re-walked, so the app's own job was never
    re-checked across 54 releases.

So an app declares its CORE journeys (`"core": true` in `docs/ux-flows.json`, 1-3
of them: the job a user installs it for) and each core journey carries `expect`:
results read from the device, not from a model's description of a picture.

    {"id": "sign-the-certificate", "core": true, "surface": "inspection detail",
     "goal": "... draw a signature on the pad and confirm it ...",
     "expect": [{"kind": "ink"},
                {"kind": "files", "path": "files/signatures", "suffix": ".png"}]}

Kinds (all deterministic):
  ink    — a `draw` step on this walk left visible marks on its FIRST stroke
           (pixels in the drawn area changed by at least `min`, default 0.4%).
           A pad that only paints after the next touch fails here.
  files  — at least `min_new` (default 1) new files under `path` in the app's own
           storage, read with `run-as` before and after the walk (debug builds).
           A photo that never landed, a report never written, fail here.
  text   — every string in `all` was on screen during the walk.

A core walk never pre-grants a permission: the user it stands for was never
granted anything either. A core journey's walk is evidence for a BUILD: it is
recorded with the commit it installed, and `status()` answers for a release
commit only when nothing but version/store/doc files moved between the two.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

DEFAULT_INK = 0.004
EXPECT_KINDS = ("ink", "files", "text")

# Files a release run moves without changing what the app does: store copy, docs,
# pipeline state. A walk on the tree before them is a walk on the shipped build.
_INERT = re.compile(r"^(docs/|distribution/|fastlane/|\.pipeline/|\.github/|README|CHANGELOG|PRODUCT\.md)")
_VERSION_FILES = re.compile(r"(^|/)(build\.gradle(\.kts)?|gradle\.properties|libs\.versions\.toml|version\.properties)$")
_VERSION_LINE = re.compile(r"version(Code|Name)|VERSION_(CODE|NAME)|appVersion", re.I)


# --------------------------------------------------------------------------- #
# the spec
# --------------------------------------------------------------------------- #
def is_core(flow: dict) -> bool:
    return bool((flow or {}).get("core"))


def core_flows(project: Path, root: Path | None = None) -> list[dict]:
    from . import ux_flow
    return [f for f in ux_flow.declared(project, root=root) if is_core(f)]


def spec_problems(flow: dict) -> list[str]:
    """What makes a declared core journey unable to prove anything."""
    fid = flow.get("id")
    out = []
    expects = flow.get("expect") or []
    if not expects:
        out.append(f"core journey '{fid}' declares no `expect`: reaching a screen is "
                   "not evidence that the job works")
    for e in expects:
        kind = str((e or {}).get("kind") or "")
        if kind not in EXPECT_KINDS:
            out.append(f"core journey '{fid}': unknown expect kind {kind!r}")
        if kind == "files" and not str(e.get("path") or "").strip():
            out.append(f"core journey '{fid}': a files expect needs `path`")
        if kind == "text" and not (e.get("all") or []):
            out.append(f"core journey '{fid}': a text expect needs `all`")
    return out


# --------------------------------------------------------------------------- #
# device evidence
# --------------------------------------------------------------------------- #
def _adb(serial: str, args: list[str], timeout: int = 60, binary: bool = False):
    # The same adb the walker uses (resolved from the SDK, not PATH: a nightly's
    # PATH has no platform-tools).
    from .ux_video import _adb as adb_call
    return adb_call(serial, args, timeout=timeout, binary=binary)


def list_files(serial: str, pkg: str, path: str) -> set[str] | None:
    """Names under `path`; None when unreadable.

    A relative path is the app's own storage (`files/…`, read with run-as); an
    absolute one is shared storage an app writes through MediaStore
    (`/sdcard/Documents/…`), read as the shell user.
    """
    if path.strip().startswith("/"):
        import shlex
        r = _adb(serial, ["shell", f"ls -1 {shlex.quote(path.strip())}"], timeout=30)
    else:
        rel = path.strip().strip("/")
        r = _adb(serial, ["shell", "run-as", pkg, "ls", "-1", rel], timeout=30)
    out = (r.stdout or "").strip()
    err = (r.stderr or "")
    if "No such file" in out + err:
        return set()
    if r.returncode != 0:
        return None
    return {line.strip() for line in out.splitlines() if line.strip()}


def snapshot(serial: str, pkg: str, flow: dict) -> dict:
    """Before the walk: what the app's storage already holds, per files-expect."""
    snap: dict = {}
    for e in flow.get("expect") or []:
        if str((e or {}).get("kind")) == "files" and e.get("path"):
            snap[str(e["path"])] = list_files(serial, pkg, str(e["path"]))
    return snap


def screenshot_png(serial: str, dest: Path) -> bool:
    r = _adb(serial, ["exec-out", "screencap", "-p"], timeout=45, binary=True)
    if r.returncode != 0 or not r.stdout:
        return False
    dest.write_bytes(r.stdout)
    return True


def _gray_crop(png: Path, box: tuple[int, int, int, int]) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not png.is_file():
        return None
    x1, y1, x2, y2 = box
    w, h = max(2, x2 - x1), max(2, y2 - y1)
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(png),
                        "-vf", f"crop={w}:{h}:{x1}:{y1},format=gray",
                        "-f", "rawvideo", "-"], capture_output=True, timeout=60)
    return r.stdout if r.returncode == 0 and r.stdout else None


def changed_fraction(before: Path, after: Path,
                     box: tuple[int, int, int, int]) -> float | None:
    """Share of pixels in `box` that visibly changed between two screenshots."""
    a, b = _gray_crop(before, box), _gray_crop(after, box)
    if a is None or b is None or len(a) != len(b) or not a:
        return None
    moved = sum(1 for p, q in zip(a, b) if abs(p - q) > 48)
    return moved / len(a)


def draw(serial: str, target: dict, work: Path, step: int) -> dict:
    """Draw like a person signing: two strokes, the first measured on its own.

    The first stroke is the one a broken pad drops (one app painted it only
    when the next touch forced a redraw), so its ink is recorded alone.
    """
    box = target.get("box") or (0, 0, 0, 0)
    x1, y1, x2, y2 = (int(v) for v in box)
    if x2 - x1 < 40 or y2 - y1 < 40:
        return {"ok": False, "why": "the control is too small to draw on",
                "ink_first": None, "ink_total": None}
    ix1, ix2 = x1 + (x2 - x1) // 6, x2 - (x2 - x1) // 6
    iy1, iy2 = y1 + (y2 - y1) // 4, y2 - (y2 - y1) // 4
    work.mkdir(parents=True, exist_ok=True)
    before, first, after = (work / f"draw-{step:02d}-{n}.png" for n in ("0", "1", "2"))
    screenshot_png(serial, before)
    mid = (ix1 + ix2) // 2
    _adb(serial, ["shell", "input", "swipe", str(ix1), str(iy2), str(mid), str(iy1),
                  "350"], timeout=30)
    time.sleep(0.8)
    screenshot_png(serial, first)
    _adb(serial, ["shell", "input", "swipe", str(mid), str(iy1), str(ix2),
                  str((iy1 + iy2) // 2), "350"], timeout=30)
    time.sleep(0.8)
    screenshot_png(serial, after)
    ink_first = changed_fraction(before, first, (x1, y1, x2, y2))
    ink_total = changed_fraction(before, after, (x1, y1, x2, y2))
    return {"ok": True, "ink_first": ink_first, "ink_total": ink_total,
            "box": [x1, y1, x2, y2], "frames": [str(before), str(first), str(after)]}


def evaluate(serial: str, pkg: str, flow: dict, snap: dict, steps: list[dict],
             seen_texts: dict) -> list[dict]:
    """After the walk: each expect, checked on the device, with what was read."""
    out = []
    blob = " ".join(" ".join(str(t).split()).lower()
                    for texts in (seen_texts or {}).values() for t in texts)
    for e in flow.get("expect") or []:
        kind = str((e or {}).get("kind") or "")
        if kind == "ink":
            need = float(e.get("min") or DEFAULT_INK)
            draws = [s for s in steps if s.get("action") == "draw"]
            firsts = [s.get("ink_first") for s in draws if s.get("ink_first") is not None]
            if not draws:
                out.append({"kind": kind, "ok": False,
                            "detail": "the walk never drew: no stroke was made"})
            elif not firsts:
                out.append({"kind": kind, "ok": False,
                            "detail": "the drawn area could not be measured"})
            else:
                best = max(firsts)
                out.append({"kind": kind, "ok": best >= need,
                            "detail": (f"first stroke changed {best:.2%} of the pad "
                                       f"(needs {need:.2%})"
                                       + ("" if best >= need else
                                          " — the stroke did not appear while drawing"))})
        elif kind == "files":
            path = str(e.get("path") or "")
            need = int(e.get("min_new") or 1)
            suffix = str(e.get("suffix") or "")
            before = snap.get(path)
            now = list_files(serial, pkg, path)
            if before is None or now is None:
                out.append({"kind": kind, "ok": False,
                            "detail": f"could not read {path} in the app's storage "
                                      "(run-as needs a debuggable build)"})
                continue
            new = sorted(n for n in now - before if n.endswith(suffix))
            out.append({"kind": kind, "ok": len(new) >= need,
                        "detail": f"{len(new)} new file(s) in {path}"
                                  + (f" ({', '.join(new[:3])})" if new else "")
                                  + f" — needs {need}"})
        elif kind == "text":
            want = [str(x) for x in e.get("all") or []]
            missing = [w for w in want if " ".join(w.split()).lower() not in blob]
            out.append({"kind": kind, "ok": not missing,
                        "detail": ("all on screen" if not missing else
                                   "never on screen: " + "; ".join(missing))})
        else:
            out.append({"kind": kind, "ok": False, "detail": "unknown expect kind"})
    return out


# --------------------------------------------------------------------------- #
# build evidence: is THIS release covered by a passing core walk?
# --------------------------------------------------------------------------- #
def _git(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, timeout=120)


def work_tree_hash(tree: Path) -> str:
    """A git tree id for the files on disk in `tree`, uncommitted edits included.

    A task walk installs the worktree as it stands — the change is not committed
    until `release` — so HEAD alone does not name the build that was walked.
    Written through a throwaway index, so the tree's own index is untouched; the
    object lands in the repository's shared store, where `release` can diff it.
    """
    import os
    import tempfile
    tree = Path(tree)
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        head = subprocess.run(["git", "read-tree", "HEAD"], cwd=str(tree), env=env,
                              capture_output=True, text=True, timeout=120)
        if head.returncode != 0:
            return ""
        add = subprocess.run(["git", "add", "-A"], cwd=str(tree), env=env,
                             capture_output=True, text=True, timeout=300)
        if add.returncode != 0:
            return ""
        out = subprocess.run(["git", "write-tree"], cwd=str(tree), env=env,
                             capture_output=True, text=True, timeout=120)
        return (out.stdout or "").strip() if out.returncode == 0 else ""


def same_build(repo: Path, walked: str, release: str,
               walked_tree: str = "", keep=None) -> tuple[bool, str]:
    """True when `release` is what was walked plus only version/store/doc moves.

    `walked_tree` (the files on disk when the walk installed them) wins over the
    commit: a task walk happens before its change is committed.

    `keep(path) -> bool` narrows "app files" to ONE platform's files (owner
    approval 2026-12-07): a browser-only diff does not unwalk the APK, and a
    Kotlin diff does not unwalk the website. Without it every file counts —
    exactly the single-platform behaviour.
    """
    if not release or not (walked or walked_tree):
        return False, "no build recorded for the walk"
    if walked_tree:
        base = walked_tree
    else:
        if walked == release or release.startswith(walked) or walked.startswith(release):
            return True, "same commit"
        kind = _git(repo, ["cat-file", "-t", release]).stdout.strip()
        if kind == "commit":
            anc = _git(repo, ["merge-base", "--is-ancestor", walked, release])
            if anc.returncode != 0:
                return False, f"walked {walked[:8]}, which is not part of {release[:8]}"
        base = walked
    diff = _git(repo, ["diff", "--name-only", base, release])
    if diff.returncode != 0:
        return False, f"cannot compare the walked build with {release[:8]}"
    names = diff.stdout.split()
    walked = base
    moved = [n for n in names if not _INERT.match(n) and (keep is None or keep(n))]
    for name in list(moved):
        if _VERSION_FILES.search(name):
            diff = _git(repo, ["diff", "-U0", walked, release, "--", name]).stdout
            lines = [l for l in diff.splitlines()
                     if l[:1] in "+-" and not l.startswith(("+++", "---"))]
            if lines and all(_VERSION_LINE.search(l) for l in lines):
                moved.remove(name)
    if moved:
        return False, f"{len(moved)} app file(s) changed after the walk ({moved[0]}…)"
    return True, "only version/store/doc files moved since the walk"


def phone_scope(project: Path, flows: list[dict]):
    """(the phone's core flows, keep) on a multi-platform app.

    The emulator proves the phone's core journeys, on the phone's own files: a
    journey that lists its platforms and leaves the phone out is not the
    phone's to prove, and a browser-only diff does not unwalk the APK (owner
    approval 2026-12-07). Without a platform map nothing changes: every core
    flow, every file.
    """
    try:
        from . import platforms as plat_mod
        from .core import profile_of
        profile = profile_of(project)
        if not plat_mod.is_declared(profile):
            return flows, None
        phone = next((n for n, p in plat_mod.clients(profile).items()
                      if plat_mod.driver_for(p) == "emulator"), None)
        if not phone:
            return flows, None
        mine = [f for f in flows if phone in (f.get("platforms") or [phone])]
        return mine, (lambda path: plat_mod.owned_by(profile, phone, path))
    except Exception:  # an unreadable profile keeps the single-platform rule
        return flows, None


def _result(project: Path, fid: str) -> dict:
    from . import ux_flow
    p = ux_flow.run_dir(project) / ux_flow._slug(fid) / "result.json"
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def walk_ok(data: dict) -> tuple[bool, str]:
    if not data:
        return False, "never walked"
    if data.get("crashes"):
        return False, "the walk crashed the app"
    if not data.get("goal_reached"):
        return False, f"did not reach the goal ({data.get('outcome') or '?'})"
    expects = data.get("expects")
    if expects is None:
        return False, "walked before core checks existed — no result was checked"
    bad = [e for e in expects if not e.get("ok")]
    if bad:
        return False, "; ".join(f"{e.get('kind')}: {e.get('detail')}" for e in bad)
    return True, "every result checked on the device"


def status(project: Path, release_commit: str | None = None) -> dict:
    """{declared, ok, problems[], flows{id: why}} for the app's core journeys.

    With `release_commit`, a passing walk counts only when it walked that build.
    """
    flows, keep = phone_scope(project, core_flows(project))
    res: dict = {"declared": len(flows), "ok": False, "problems": [], "flows": {}}
    if not flows:
        res["problems"].append("no core journey declared — the app's job is never "
                               "checked on a device (docs/ux-flows.json, \"core\": true)")
        return res
    for f in flows:
        fid = str(f["id"])
        why = spec_problems(f)
        if why:
            res["flows"][fid] = why[0]
            res["problems"].append(why[0])
            continue
        data = _result(project, fid)
        ok, detail = walk_ok(data)
        if ok and release_commit:
            same, how = same_build(project, str(data.get("commit") or ""), release_commit,
                                   str(data.get("tree") or ""), keep=keep)
            if not same:
                ok, detail = False, f"walked another build: {how}"
        res["flows"][fid] = "ok" if ok else detail
        if not ok:
            res["problems"].append(f"{fid}: {detail}")
    res["ok"] = not res["problems"]
    return res


def commit_of(state: dict, version: str, repo: Path | None = None) -> str:
    """The release commit of `version`.

    The release TAG is the build CI shipped, so it wins. The ledger is the
    fallback, and it is not one row per release: `record` writes one row per
    target, and a target the diff never touched carries the last commit that
    touched THAT file — an older release's. Taking the newest row's commit made
    `rc` judge v1.5.44 against v1.5.43's commit (2026-12-01) whenever such a
    target was listed last. So among the version's rows, the commit that
    descends from all the others is the release; only without a repo does the
    newest row decide.
    """
    if repo is not None:
        for tag in (f"v{version}", str(version)):
            r = _git(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}"])
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
    commits: list[str] = []
    for row in reversed(state.get("shipped") or []):
        if str(row.get("version") or "") == str(version) and row.get("commit"):
            if str(row["commit"]) not in commits:
                commits.append(str(row["commit"]))
    if not commits:
        return ""
    if repo is not None and len(commits) > 1:
        for c in commits:
            if all(o == c or _git(repo, ["merge-base", "--is-ancestor", o, c]).returncode == 0
                   for o in commits):
                return c
    return commits[0]


def release_refusal(project: Path, version: str) -> str | None:
    """Why `version` may not be called a release candidate or promoted, or None.

    Owner rule 2026-12-01: a build reaches users only when the app's core
    journeys passed, results checked, on THAT build. The owner's own word
    (`devteam promote`, `rc --owner`) is not held by this."""
    from .core import state_of
    commit = commit_of(state_of(project), version, project)
    if not commit:
        return f"the ledger names no release commit for v{version}"
    s = status(project, commit)
    if s["ok"]:
        return None
    return (f"v{version}'s core journeys are not proven on that build: "
            + "; ".join(s["problems"][:3]))


def baseline_passed(project: Path) -> bool:
    """True once every core journey has passed on some build (the check-up)."""
    from .core import state_of
    return bool(((state_of(project).get("core")) or {}).get("baseline_passed_at"))


def note_baseline(project: Path) -> bool:
    """Record the check-up as passed when the core journeys are green now."""
    from .core import now_iso, save_state, state_of
    if not status(project)["ok"]:
        return False
    st = state_of(project)
    core = st.setdefault("core", {})
    if not core.get("baseline_passed_at"):
        core["baseline_passed_at"] = now_iso()
        save_state(project, st)
    return True


def verify_gate(project: Path, worktree: Path) -> tuple[bool, str]:
    """The release gate: every core journey passed, results checked, on THIS tree.

    Owner rule 2026-12-01: the changed screen is not enough — the app's job is
    re-walked for every build that can reach a user. A walk on an earlier tree
    still counts when only version/store/doc files moved since.
    """
    flows, keep = phone_scope(project, core_flows(project, root=worktree))
    if not flows:
        return False, ("no core journey declared in docs/ux-flows.json — declare the "
                       "1-3 journeys a user installs the app for (\"core\": true, with "
                       "`expect`), then walk them")
    tree = work_tree_hash(worktree)
    if not tree:
        return False, "could not fingerprint the worktree to match it with a walk"
    bad = []
    for f in flows:
        fid = str(f["id"])
        spec = spec_problems(f)
        if spec:
            bad.append(spec[0])
            continue
        data = _result(project, fid)
        ok, detail = walk_ok(data)
        if ok:
            same, how = same_build(project, str(data.get("commit") or ""), tree,
                                   str(data.get("tree") or ""), keep=keep)
            if not same:
                ok, detail = False, f"walked another build ({how})"
        if not ok:
            bad.append(f"{fid}: {detail}")
    if bad:
        return False, ("the app's core journeys are not proven on this build — "
                       + "; ".join(bad[:3])
                       + f" — walk them: devteam ux-flow {project.name} --worktree "
                         f"{worktree} (each core flow, or all of them)")
    return True, f"{len(flows)} core journey(s) pass on this build, results checked"


CHECKUP_SOURCE = "core-checkup"


def checkup_entry(project: Path, flow: dict, why: str) -> dict:
    """The bugfix a failed core journey becomes: pinned, at the head, sized."""
    from . import goals, law as law_mod
    from .core import profile_of, state_of
    profile, state = profile_of(project), state_of(project)
    act = goals.active_milestone(profile, state)
    clauses = [str(c) for c in (flow.get("law") or [])]
    if not clauses:
        declared = law_mod.clauses(project)
        clauses = [declared[0]["id"]] if declared else []
    fid = str(flow["id"])
    return {
        "type": "bugfix",
        "label": f"The core job works on a phone: {fid}",
        "target": str(flow.get("target") or flow.get("surface") or "app"),
        "effort_min": 180,
        "priority": 1,
        "reason": f"core journey '{fid}' failed on the delivered build: {why}",
        "problem": f"A user cannot do what the app is for: {why}",
        "done_when": [f"`devteam ux-flow {project.name} --flow {fid}` reaches its goal "
                      "and every expect passes on the device",
                      str(flow.get("goal") or "")[:300]],
        "whatsnew": "Fixes the main task in the app so it works the first time.",
        "advances": act["id"] if act else "none",
        "law": clauses,
        "law_effect": "obeys",
        "walk": {"flows": [fid], "observables": []},
        "pinned": True,
        "source": CHECKUP_SOURCE,
    }


def checkup(project: Path, log=None, avd: str | None = None) -> dict:
    """The one-time check-up (owner rule 2026-12-01): walk the core journeys on
    the delivered build; green records the baseline, red queues the fixes."""
    from . import queue as qmod, ux_flow
    from .core import save_state, state_of
    say = log or (lambda *_: None)
    flows = core_flows(project)
    if not flows:
        return {"status": "undeclared",
                "why": "no core journey declared in docs/ux-flows.json"}
    bad_specs = [p for f in flows for p in spec_problems(f)]
    if bad_specs:
        return {"status": "bad-spec", "why": "; ".join(bad_specs)}
    ux_flow.run(project, log=say, avd=avd, core_only=True)
    s = status(project)
    if s["ok"]:
        note_baseline(project)
        say(f"checkup: {project.name} — every core journey passes; baseline recorded")
        return {"status": "passed", "core": s}
    state = state_of(project)
    queued, unwalked = [], []
    have = {str(q.get("label") or "") for q in state.get("queue") or []}
    for f in flows:
        why = s["flows"].get(str(f["id"]))
        if why in (None, "ok"):
            continue
        data = _result(project, str(f["id"]))
        if (not data or data.get("outcome") == "error" or data.get("blocked_on")
                or not data.get("steps")):
            # The TOOL failed (no device, no adb, a driver error, a wall only a
            # person can pass): that is not the app failing, and it must never
            # become a product bugfix at the head of the queue.
            unwalked.append(f"{f['id']}: {data.get('reason') or why}")
            continue
        entry = checkup_entry(project, f, why)
        if entry["label"] in have:
            continue
        qmod.add_task(state, entry, source=CHECKUP_SOURCE, position="head")
        queued.append(entry["label"])
    save_state(project, state)
    for label in queued:
        say(f"checkup: queued at the head — {label}")
    for line in unwalked:
        say(f"checkup: could not walk (not an app failure) — {line}")
    return {"status": "failed" if queued else "incomplete", "core": s,
            "queued": queued, "unwalked": unwalked,
            "why": ("; ".join(unwalked) if unwalked and not queued else "")}


def pick_refusal(project: Path, head: dict | None) -> dict | None:
    """Until the check-up passes, only its own fixes may be built."""
    if not core_flows(project):
        return {"why": "no core journey declared — declare 1-3 in docs/ux-flows.json "
                       "(\"core\": true, with `expect`) before more work is built",
                "next": f"edit docs/ux-flows.json, then devteam checkup {project.name}"}
    if baseline_passed(project) or note_baseline(project):
        return None
    if head and str(head.get("source") or "") == CHECKUP_SOURCE:
        return None
    return {"why": "the app's core journeys have not passed on a device yet — the "
                   "check-up comes before any feature",
            "next": f"devteam checkup {project.name}"}


def summary_line(project: Path, release_commit: str | None = None) -> str:
    s = status(project, release_commit)
    if not s["declared"]:
        return "core job: NOT DECLARED — " + s["problems"][0]
    if s["ok"]:
        return f"core job: ✅ {s['declared']} core journey(s) pass on the device"
    return "core job: ❌ " + " | ".join(s["problems"][:3])
