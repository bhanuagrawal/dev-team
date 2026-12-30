"""Flows, driven by a vision model that decides where to go — not by a script.

WHY THIS EXISTS
---------------
`ux-audit` judges one still per screen and `ux-video` replays a DECLARED action
list. Both are only as good as their author: a still cannot show that the app
opens on the wrong screen, and a scripted flow cannot discover a path nobody
wrote down. The failures that matter most are exactly the ones nobody scripted —
"there is no sign-in", "the first run dead-ends", "this button does nothing".

So this pass gives the flow a GOAL in plain words and lets a vision model use the
app like a person: look at the screen, choose one action, see what happened,
repeat — then judge the journey. It is the same shape as the recon agent's
navigator, with one difference that matters: here the model is auditing OUR app,
so a wall is a finding, not an obstacle to route around.

What stays deterministic (the model judges, code executes and proves):
  * tappables come from the accessibility tree, so every tap is explainable and
    the model never invents a coordinate;
  * each action is bracketed by two screen fingerprints — a tap that leaves the
    screen identical is a DEAD CONTROL at P1, not a step that "worked";
  * the crash buffer is read after every step (a flow can finish and still have
    killed the app on its last frame);
  * the step budget and the wall-clock cap are enforced; a run that loops on one
    screen stops and says so instead of burning tokens;
  * a still per step is kept on disk, so a claim is reproducible after the fact.

A flow is declared in `docs/ux-flows.json` with a `goal` and NO `steps`:

    {"id": "new-user", "surface": "Discovery", "fresh": true,
     "goal": "install for the first time, get through whatever the app asks
              for, and reach the neighbourhood feed", "max_steps": 8}

    {"id": "search", "surface": "Discovery",
     "goal": "describe a book in your own words and get copies in YOUR area"}

Every walk runs against the REAL backend the app ships with and signs in with
the audit account at `<project>/.pipeline/audit-account.json`
(`DEVTEAM_AUDIT_EMAIL` / `DEVTEAM_AUDIT_PASSWORD` win when set). The frozen
fixture is gone (owner, 2026-11-21: *"drop the mock server and use the real
server and the test accounts"*): a fixture in a spelling production never sends
is a fixture that hides the bug, and the progress card was "verified" against
one that answered a shape production never sends.

`ux-video` keeps owning flows that DO declare steps (a recording is evidence of a
specific journey); this pass owns the ones that only declare what should be true.

Gripes land in `.pipeline/ux_audit.json` on the flow's surface — the same
inventory the planner already reads — with `source: flow` and an id derived from
the complaint, and a re-run that no longer reproduces one marks it `gone`.

Nothing here is committed: `.pipeline/` is machine-local, by contract.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from .core import now_iso, pipeline_dir, save_json

FLOWS_REL = "docs/ux-flows.json"
RUN_DIR = "ux_flows"
DEFAULT_STEPS = 10
MAX_STEPS_CAP = 40  # the most a journey may ask for; `review.acceptance_prompt` offers no more
DEFAULT_SECONDS = 240
RUBRIC = "ux-flow-v1"

# Chrome that is never a decision: a flow that "advances" by tapping the system
# back button has not learned anything about the app.
IGNORE_LABELS = {"back", "navigate up", "close", "cancel", "ok", "done", "skip"}

# How many tappable controls the vision model is shown at once. High enough for a
# full phone screen of named controls (a feed measured 66); blank containers only
# take the room that is left.
_TAP_CAP = 80

DECIDE_PROMPT = """You are using a mobile app like a real person, to check ONE journey works.

App: {app}
Journey: {flow}
Goal: {goal}
Step {step} of {max_steps}.
Already done: {history}
Already filled: {filled}
{screen}
{credentials}
{seeing}

Tappable:
{targets}
{dead}
Choose the SINGLE next action that moves a real user closest to the goal:
  type    — index + field ("email" or "password"): put the journey's credential in
            that field. When PROFILE values are listed below, field may also be
            "name", "handle" or "phone" for a shelf-onboarding or swap form. ONLY
            when those values are listed below; if they are not, a text field is a
            wall for you, not a dead control — choose stuck.
            index + text ("added this week"): put those exact WORDS in that field.
            Use this for a search box or any field that is not asking for your
            credentials — the words a person would type, taken from the goal.
  submit  — press the keyboard's search/enter key after typing, when the field
            sends nothing by itself (a search box usually needs this)
  tap     — an index from the list above
  scroll  — "down" or "up": reach content below or above the fold. The screenshot
            shows only the visible part of a screen; a request or continue control
            is often further down, and a screen is not a dead end until it has been
            scrolled.
  wait    — "seconds": 2 to 15, when the screen is finishing something ON ITS OWN
            and there is nothing to tap yet: a countdown, a breath, a spinner, a
            line that says it is loading or finishing. Nothing is touched; you
            look again when the time has passed and then decide. This is the right
            action for a timer, never stuck — a screen that will advance itself is
            not a wall.
  draw    — index of a drawing area (a signature pad, a canvas): draw on it like a
            person signing. Use this when the goal asks to sign or draw.
  back    — leave a screen that cannot progress this journey
  done    — the goal is reached on this screen
  stuck   — the app blocks a person here (say what is missing), or the journey
            cannot continue from this screen at all

Never repeat an action that already did nothing on this screen. Never tap a
destructive or payment control.
{reaction}
Reply with JSON only, no prose, no code fences:
  {{"action": "tap", "index": 2, "why": "one short line",
    "reaction": {{"line": "one short line, first person", "kind": "confusing|broken|slow|good"}}}}
  {{"action": "type", "index": 4, "field": "email", "why": "one short line"}}
  {{"action": "type", "index": 7, "text": "added this week",
    "why": "the sentence the journey is about"}}
  {{"action": "submit", "why": "run the search"}}
  {{"action": "type", "index": 6, "field": "name", "why": "one short line"}}
  {{"action": "scroll", "direction": "down", "why": "one short line"}}
  {{"action": "wait", "seconds": 7, "why": "the breath is still counting down"}}
  {{"action": "draw", "index": 5, "why": "sign on the pad"}}
  {{"action": "back", "why": "one short line"}}
  {{"action": "done", "why": "what proves the goal is reached"}}
  {{"action": "stuck", "why": "what a person would be unable to do here"}}
"""

# What the writer of a journey is told the walker above can do: a step outside these
# actions is one no walk can ever take.
WALKER_LIMITS = """The walker sees one app and can only: tap a control, type into a field, press the
keyboard's search/enter key, scroll up or down, wait, draw on a drawing area, go back,
and answer a permission prompt or file picker the app opens. It CANNOT change the phone's
settings (light/dark theme, font size, language, clock, network), rotate, long-press,
double-tap, drag or swipe sideways, or use the home screen, notifications or another app."""

# What the model is told it is looking at. With a screenshot, the picture is the
# screen; without one (the cheap, text-first step), the screen's own words are.
SEEING_IMAGE = """The screenshot IS the current screen. The list below is what is tappable on it
(read from the app's accessibility tree — tap by INDEX, never invent a place)."""

SEEING_TEXT = """No screenshot this step: the screen is described by its own words, read from
the app's accessibility tree, top to bottom:
{words}
The list below is what is tappable on it — tap by INDEX, never invent a place.
If these words are not enough to choose safely (a picture, a canvas, a layout you
would need to SEE), answer {{"action": "look", "why": "one short line"}} and you
will be shown the screenshot."""

# Only asked for when the model SEES the screen: a reaction to a picture it was not
# shown would be invented. The judge still reacts to every frame afterwards.
REACTION_ASK = """
ALSO, while you are here: when THIS screen made you hesitate — a label you had to
guess, something that looked broken, a wait that felt wrong, a screen that felt
unfinished — add one short line in the first person as "reaction" (see the shape
below). Only when it is true; omit it when the step was obvious. This is the note
a person would say out loud as they go, and it is read at the exact step it
happened instead of being reconstructed later.
"""

JUDGE_PROMPT = """You just watched a first-time user try ONE journey in a mobile app.

App: {app}
Journey: {flow}
Goal: {goal}
Outcome: {outcome}
What happened, step by step:
{history}

What the user said as they went (their own words, at that step):
{notes}

The attachment is a contact sheet of the screens that appeared, in order
(left to right, top to bottom). Judge the JOURNEY, not only the pixels:
- did a real person reach the goal? if not, exactly where did it break?
- a control that was tapped and visibly did nothing
- a screen that cannot be left, a dead end, a blank or unstyled state
- friction a person would complain about: unexplained asks, a step that exists
  for no reason, copy that does not say what happens
- a crash, an ANR, or the app leaving itself

Name the screen or step each defect is on. Never invent what you cannot see: if
the evidence does not show a problem, say nothing about it.

Return ONLY this JSON:
{{
  "reactions": [{{"at": "step 2", "line": "what the user would think out loud",
                  "kind": "clear|confusing|broken|slow|premium"}}],
  "defects": [{{"line": "exact description of the defect", "element": "the control or screen",
                "kind": "flow|ui|ux", "severity": "P0_BLUNDER|P1_DEGRADED|P2_POLISH"}}],
  "premium": ["what genuinely works well in this journey"],
  "goal_reached": true,
  "verdict": "one sentence: does this journey work for a real user"
}}
"""


# --------------------------------------------------------------------------- #
# the spec: goal-declared flows only
# --------------------------------------------------------------------------- #
def flows_path(project: Path) -> Path:
    return project / FLOWS_REL


def load_spec(project: Path) -> dict:
    p = flows_path(project)
    if not p.is_file():
        return {"flows": []}
    try:
        data = json.loads(p.read_text())
    except Exception:
        return {"flows": []}
    return data if isinstance(data, dict) else {"flows": []}


def declared(project: Path, root: Path | None = None) -> list[dict]:
    """Flows this pass owns: a goal, and no scripted steps.

    [root] is the tree being AUDITED. A run against a worktree must walk the
    journeys that branch declares, not the ones the checkout happens to hold —
    the checkout lags main, so a branch that fixes a goal's wording or raises its
    step budget had its own audit ignore the change (2026-11-10).
    """
    out = []
    spec_root = Path(root) if root else _delivery_root(project)
    for f in load_spec(spec_root).get("flows") or []:
        if not isinstance(f, dict) or not str(f.get("id") or "").strip():
            continue
        if not str(f.get("goal") or "").strip():
            continue
        out.append(f)
    return out


def _delivery_root(project: Path) -> Path:
    """The tree the journeys are declared in: the DELIVERY ref, not the checkout.

    The checkout lags main (it is the owner's, and stays where they left it), so
    reading the spec from it walked an older step budget and an older goal than the
    build under audit (2026-11-11). Falls back to the checkout only when the
    delivery tree cannot be read.
    """
    try:
        from . import scan as scan_mod
        tree = scan_mod.origin_tree(project)
        if tree.is_dir() and (Path(tree) / FLOWS_REL).is_file():
            return Path(tree)
    except Exception:
        pass
    return project


def run_dir(project: Path) -> Path:
    return pipeline_dir(project) / RUN_DIR


def record_path(project: Path) -> Path:
    return run_dir(project) / "run.json"


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", str(text)).strip("-") or "flow"


def _write_record(project: Path, rec: dict) -> None:
    """The run record: a long pass an agent abandons must read as interrupted,
    not vanish (AGENTS.md rule 5)."""
    run_dir(project).mkdir(parents=True, exist_ok=True)
    save_json(record_path(project), {**rec, "at": now_iso(), "pid": os.getpid()})


def read_record(project: Path) -> dict:
    p = record_path(project)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# screen -> tappables (deterministic, from the accessibility tree)
# --------------------------------------------------------------------------- #
_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _node_text(attrs: dict, key: str) -> str:
    """One node's label, XML-unescaped and whitespace-collapsed.

    A uiautomator dump is XML, so a screen that reads "EVAPORATOR & REFRIGERATION"
    arrives as "EVAPORATOR &amp; REFRIGERATION". Escaping at the source meant an
    observable containing `&` or a quote could never match what the walk recorded
    (2026-11-24: the checklist walk recorded the category band escaped and the
    change read as unwalked). Unescape where the attribute is read, so the model's
    prompt, the step record and `verify` all see the words a person sees.
    """
    return " ".join(html.unescape(attrs.get(key) or "").split())


def tappables(xml: str, pkg: str = "") -> list[dict]:
    """Every node a person could plausibly touch, with the point to touch.

    Compose does not reliably set `clickable` in a uiautomator dump, so a node
    counts when it carries a label (text/content-desc) or is clickable; the tap
    point is the centre of its bounds.
    """
    out = []
    for m in re.finditer(r"<node\b[^>]*>", xml):
        attrs = dict(re.findall(r'([\w:-]+)="([^"]*)"', m.group(0)))
        if pkg and attrs.get("package") and attrs["package"] != pkg:
            continue
        label = _node_text(attrs, "text") or _node_text(attrs, "content-desc")
        clickable = attrs.get("clickable") == "true"
        if not label and not clickable:
            continue
        b = _BOUNDS.match(attrs.get("bounds", ""))
        if not b:
            continue
        x1, y1, x2, y2 = (int(v) for v in b.groups())
        if x2 - x1 < 8 or y2 - y1 < 8:
            continue
        if label.strip().lower() in IGNORE_LABELS:
            continue
        cls = str(attrs.get("class") or "")
        out.append({"label": label[:60], "x": (x1 + x2) // 2, "y": (y1 + y2) // 2,
                    "box": (x1, y1, x2, y2),
                    "clickable": clickable,
                    "package": str(attrs.get("package") or ""),
                    # A field that takes focus without repainting the screen is not a
                    # dead control; only a person can fill it, so the journey stops there.
                    "editable": ("EditText" in cls) or attrs.get("focusable") == "true"
                                and attrs.get("clickable") != "true"})
    # A label that appears twice (a card and its text) is one decision.
    seen, uniq = set(), []
    for t in out:
        key = (t["label"].lower(), t["y"] // 40)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    # Reading order, top to bottom. The old cap of 14 was hit by the filter chips
    # alone on a feed, so a real button below the fold never reached the vision
    # model and the journey "stopped" at a control it could not see (2026-11-10:
    # Request Borrow on a book card). A list that hides a tappable control is a
    # false audit, so the cap is high enough to include a full mobile screen.
    uniq.sort(key=lambda t: (t["y"], t["x"]))
    # A blank clickable container must never push a NAMED control out of the list.
    # A feed screen exposed 66 named controls plus 8 blank ones; the cap of 40
    # cut the list at the book cards and the bottom dock (My Shelf, Passport)
    # never reached the model, which then guessed at unlabelled coordinates and
    # "closed" a sheet it had never opened (2026-11-12, shelf-photo-to-library).
    # Named controls come first; blanks only fill what is left.
    named = [t for t in uniq if t["label"].strip()]
    blank = [t for t in uniq if not t["label"].strip()]
    kept = named[:_TAP_CAP]
    kept += blank[:max(0, _TAP_CAP - len(kept))]
    kept.sort(key=lambda t: (t["y"], t["x"]))
    return kept


# A SYSTEM FILE PICKER is another app's window, and for some apps it is the only
# door there is: a PDF tool has nothing to show until a document is chosen, so
# every journey starts in DocumentsUI. `tappables(..., pkg)` filters to the app's
# own package, which left the walk holding an empty list while `one-page.pdf` sat
# plainly on screen; the model answered the only index a person could invent ("tap
# index 0") and the pass ended as a driver error instead of a product verdict
# (2026-11-24, an app whose only way in is the document picker: the tool's own
# journey ended as a driver error while the file it needed sat on screen). So when
# the app's own window exposes
# nothing to tap, the walk reads the picker's window instead. The package list is
# deliberate: a walk may step into the document provider the app opened, never
# into whatever else the phone happens to be showing.
_PICKER_PKGS = ("com.google.android.documentsui", "com.android.documentsui",
                "com.google.android.providers.media.module",
                "com.android.providers.media.module",
                # The windows an app opens for a person and that a person answers:
                # the runtime permission prompt and the camera. A core walk is not
                # pre-granted anything (2026-12-01: one app never asked for the
                # camera, and a walk that granted it in advance could not notice).
                "com.google.android.permissioncontroller",
                "com.android.permissioncontroller",
                "com.android.camera2", "com.android.camera",
                "com.google.android.GoogleCamera")


def picker_targets(xml: str) -> list[dict]:
    """The tappables of a document/photo picker the app itself opened."""
    return [t for t in tappables(xml) if t.get("package") in _PICKER_PKGS]


def _pick_field(targets: list[dict], role: str) -> int | None:
    """The index of the editable field that plays `role`, by label then by order.

    Compose does not always expose a text field's label, so the SECOND editable
    control on a sign-in screen is the password even when it is unlabelled —
    trusting the model's index typed the password into the email box (seen
    2026-08-11 style: the field showed "audit-pass-123" and submit silently did
    nothing because the email was never valid).
    """
    fields = [i for i, t in enumerate(targets) if t.get("editable")]
    def labelled(i: int) -> bool:
        lab = (targets[i].get("label") or "").lower()
        keys = ("email", "mail") if role == "email" else (
            "pass", "secret") if role == "password" else ()
        return bool(keys) and any(k in lab for k in keys)
    named = [i for i in fields if labelled(i)]
    if named:
        return named[0]
    if role == "email":
        return fields[0] if fields else None
    if role == "password":
        return fields[1] if len(fields) > 1 else (fields[0] if fields else None)
    if role == "name":
        return fields[0] if fields else None
    if role == "handle":
        return fields[1] if len(fields) > 1 else (fields[0] if fields else None)
    if role == "phone":
        return fields[0] if fields else None
    return fields[0] if fields else None


def _label_list(targets: list[dict]) -> str:
    if not targets:
        return "  (nothing tappable is exposed — this screen may be blank, a canvas,\n" \
               "   or a system dialog)"
    lines = []
    for i, t in enumerate(targets):
        mark = "" if t["clickable"] else "  (labelled, not marked clickable)"
        lines.append(f"  {i}: {t['label'] or '(unlabelled control)'}{mark}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# the loop
# --------------------------------------------------------------------------- #
def _clear_and_type(serial: str, target: dict, value: str) -> None:
    """Tap a field, clear existing text cleanly, let the IME drain, then type.

    Queuing 60 backspaces directly before `input text` lets Compose TextField's
    async InputConnection interleave deletes with the new characters (observed
    2026-12-30: 'Hawks' became 'Haw' and then 'Hasw').
    """
    _adb(serial, ["shell", "input", "tap", str(target["x"]), str(target["y"])],
         timeout=30)
    time.sleep(0.4)
    # Select-all (Ctrl+A) + single Delete avoids queuing dozens of backspaces.
    selected = _adb(serial, ["shell", "input", "keycombination", "113", "29"],
                    timeout=15)
    if selected is not None and getattr(selected, "returncode", 1) == 0:
        _adb(serial, ["shell", "input", "keyevent", "67"], timeout=15)
    else:
        existing_len = len((target.get("label") or "").strip())
        deletes = min(60, max(existing_len + 2, 12))
        _adb(serial, ["shell", "input", "keyevent", "123"], timeout=15)
        _adb(serial, ["shell", "input", "keyevent", *(["67"] * deletes)], timeout=60)
    # Let the IME/Compose InputConnection finish processing the clear before typing.
    time.sleep(0.35)
    _adb(serial, ["shell", "input", "text", value.replace(" ", "%s")], timeout=30)
    time.sleep(0.6)


def _adb(serial: str, args: list[str], timeout: int = 60, binary: bool = False):
    from .ux_video import _adb as adb_call
    return adb_call(serial, args, timeout=timeout, binary=binary)


def _start_video(serial: str, seconds: int) -> "subprocess.Popen | None":
    """Record the journey. Evidence a human can review without re-running it."""
    from .emulator import ADB
    try:
        return subprocess.Popen(
            [ADB, "-s", serial, "shell", "screenrecord", "--time-limit",
             str(max(15, int(seconds) + 20)), "/sdcard/ux-flow.mp4"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return None


def _stop_video(serial: str, dest: Path) -> str:
    """Stop the recording, pull it beside the stills, return its path or ""."""
    try:
        _adb(serial, ["shell", "pkill", "-INT", "screenrecord"], timeout=20)
        time.sleep(1.2)
        _adb(serial, ["pull", "/sdcard/ux-flow.mp4", str(dest)], timeout=120)
        _adb(serial, ["shell", "rm", "-f", "/sdcard/ux-flow.mp4"], timeout=20)
    except Exception:
        return ""
    return str(dest) if dest.is_file() and dest.stat().st_size > 0 else ""


def _screenshot(serial: str, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = _adb(serial, ["exec-out", "screencap", "-p"], timeout=60, binary=True)
    data = r.stdout if isinstance(r.stdout, bytes) else (r.stdout or "").encode()
    if data.startswith(b"\x89PNG"):
        dest.write_bytes(data)
        return True
    return False


def _declares_internet(root: Path) -> bool | None:
    """Whether the app at `root` asks Android for network access.

    `None` when there is no manifest to read (not an Android project, or a tree
    this pass cannot see) — then the caller keeps its ordinary rule. `False` is
    a positive statement: every manifest in the tree omits INTERNET, so the
    build has no network capability at all and ships no backend to sign in to.
    """
    manifests: list[Path] = []
    try:
        for path in root.rglob("AndroidManifest.xml"):
            rel = path.relative_to(root).as_posix()
            if (rel.startswith(".") or "/." in rel or "/build/" in rel
                    or rel.startswith("build/") or "/node_modules/" in rel):
                continue
            manifests.append(path)
            if len(manifests) >= 40:
                break
    except OSError:
        return None
    if not manifests:
        return None
    for path in manifests:
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        if "android.permission.INTERNET" in text:
            return True
    return False


def audit_account(project: Path, root: Path | None = None) -> dict:
    """The real-backend account every walk signs in with.

    Read from `<project>/.pipeline/audit-account.json` (gitignored: it is a
    credential, not project state) or from `DEVTEAM_AUDIT_EMAIL` /
    `DEVTEAM_AUDIT_PASSWORD`. No fallback account is compiled in, and there is no
    fixture backend to fall back to: a walk that cannot sign in has not verified
    the change.

    ONE APP HAS NOTHING TO SIGN IN TO. A build whose manifests declare no
    INTERNET permission cannot reach a backend (an app that stores to Room and
    exports a PDF on the device is one), so demanding an account there would be
    asking for a door production does not have — the same error as a fixture
    backend, pointing the other way. The walk then runs offline and says so; the
    app's own code is still the thing on screen. A tree with no manifest at all is
    not a claim about the network and keeps the ordinary refusal.
    """

    data: dict = {}
    path = project / ".pipeline" / "audit-account.json"
    try:
        if path.is_file():
            data = json.loads(path.read_text())
    except Exception as exc:
        raise SystemExit(f"ux-flow: {path} is not readable JSON ({exc})")
    email = str(os.environ.get("DEVTEAM_AUDIT_EMAIL") or data.get("email") or "").strip()
    password = str(os.environ.get("DEVTEAM_AUDIT_PASSWORD") or data.get("password") or "")
    if not email or not password:
        if _declares_internet(Path(root) if root else project) is False:
            return {"email": "", "password": "", "profile": {},
                    "offline": True}
        raise SystemExit(
            "ux-flow: no audit account — walks run against the real backend and need "
            "one. Put {\"email\": \"…\", \"password\": \"…\"} in "
            f"{path} (gitignored), or export DEVTEAM_AUDIT_EMAIL and "
            "DEVTEAM_AUDIT_PASSWORD. There is no mock backend any more.")
    return {"email": email, "password": password,
            "profile": dict(data.get("profile") or {})}


def _launch(serial: str, pkg: str, flow: dict | None = None) -> None:
    """Open the app the way a reader does — no base URL, no seated reader.

    An audit runs against the backend the build ships with, so there is nothing
    to point anywhere: the app's own origin answers. Signing in is the walk's
    own work (the debug build's email/password door), using the audit account.

    A journey that begins OUTSIDE the app (an "Open with" file, a deep link, a
    share-sheet hand-off) cannot be reached through the launcher. A flow may
    declare `launch_command`: a list of raw `adb` arguments that put the app in
    that journey's starting state. It is generic (no app name in team code) and
    runs instead of the monkey launch; the rest of the walk is unchanged. A
    malformed command is refused rather than silently falling back to the
    launcher, because a walk that started on the wrong screen proves nothing.
    """
    command = (flow or {}).get("launch_command")
    if command is not None:
        if (not isinstance(command, list) or not command
                or not all(isinstance(x, str) for x in command)):
            raise SystemExit(
                "ux-flow: launch_command must be a non-empty list of adb arguments")
        _adb(serial, command, timeout=45)
        return
    _adb(serial, ["shell", "monkey", "-p", pkg, "-c",
                  "android.intent.category.LAUNCHER", "1"], timeout=45)


def _settle(serial: str, pkg: str, timeout: float = 12.0,
            seen: list[str] | None = None) -> tuple[bool, float]:
    """Wait for the launch screen to become the app's own, tappable UI.

    A screenshot taken 1.6s after `am start` catches the splash on a slow boot and
    the model then judges a logo as the product ("nothing is loading or tappable")
    — a false P0 that hides the real one. "Settled" is: the focused window belongs
    to the app AND the accessibility tree exposes at least one label. A flow that
    never settles is a genuine finding, returned as settled=False with the wait.

    [seen] collects every word that appeared while the app was opening. A screen a
    reader sees for two seconds on the way in — the agent's progress card, a
    "refreshing" line — is gone before the first step is judged, and a walk that
    cannot record it cannot prove the change that draws it (2026-11-21).
    """
    from .ux_video import _ui_xml
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        time.sleep(0.7)
        if not _window_title(serial, pkg):
            continue
        xml = _ui_xml(serial)
        if seen is not None:
            for text in _screen_texts(xml, pkg):
                if text not in seen:
                    seen.append(text)
        if tappables(xml, pkg):
            return True, time.monotonic() - t0
    return False, time.monotonic() - t0


_BUSY_WORDS = ("loading", "please wait", "searching", "just a moment",
               "sending your", "reading your library")

def _wait_past_busy(serial: str, timeout: float = 10.0,
                    seen: list[str] | None = None, pkg: str = "") -> None:
    """A spinner is a STATE, not a verdict — wait for it before judging.

    The walk screenshots at the top of every step, so a tap that starts a fetch was
    photographed 0.5s later: the model saw "Loading book details from catalog…",
    found nothing to tap, and declared the screen a dead end while the detail
    actually renders in ~2s (confirmed by hand, 2026-11-10). Waiting for the app
    to stop saying it is busy is deterministic and costs nothing when it is not.

    [seen] collects what passed while we waited. The agent's progress card is a
    two-second screen *during* a fetch — the same class of evidence `_settle`
    keeps on the way in — so a walk that only read the tree after the wait would
    report a feed that was never bare (2026-11-21).
    """
    from .ux_video import _ui_xml
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        xml = _ui_xml(serial) or ""
        if seen is not None:
            for text in _screen_texts(xml, pkg):
                if text not in seen:
                    seen.append(text)
        if not any(w in xml.lower() for w in _BUSY_WORDS):
            return
        time.sleep(0.8)


_SCREEN_SIZE: dict[str, tuple[int, int]] = {}

def _screen_size(serial: str) -> tuple[int, int]:
    """The device's pixel size, asked once — a swipe needs real coordinates."""
    kept = _SCREEN_SIZE.get(serial)
    if kept:
        return kept
    r = _adb(serial, ["shell", "wm", "size"], timeout=30)
    text = (r.stdout or "") if isinstance(r.stdout, str) else ""
    for token in text.replace("Physical size:", " ").replace("Override size:", " ").split():
        if "x" in token:
            try:
                w, h = token.split("x")[:2]
                size = (int(w), int(h))
            except Exception:
                continue
            _SCREEN_SIZE[serial] = size
            return size
    return (1080, 2400)


_WALL_WORDS = re.compile(
    r"password|passcode|sign[ -]?in|log[ -]?in|e-?mail|captcha|verification|\botp\b|card number",
    re.I)


def _is_a_persons_wall(texts: list[str]) -> bool:
    """True when the words on screen ask for something only a person holds.

    A focusable control is not a wall by itself: a slider counts as "editable", so a
    walker lost on an editor screen was reported as `needs_credentials` (2026-12-25).
    """
    return any(_WALL_WORDS.search(t) for t in texts)


def _screen_texts(xml: str, pkg: str = "") -> list[str]:
    """Every word that was actually on screen, from the accessibility tree.

    This is the walk's deterministic record of what it SAW: a screenshot needs a
    model to read it, but the dump is the same text a screen reader gets. `verify`
    matches a task's declared observable against this, so "the walk showed the
    change" stops being a judgement call about a picture.
    """
    seen: list[str] = []
    for m in re.finditer(r"<node\b[^>]*>", xml or ""):
        attrs = dict(re.findall(r'([\w:-]+)="([^"]*)"', m.group(0)))
        if pkg and attrs.get("package") and attrs["package"] != pkg:
            continue
        for key in ("text", "content-desc"):
            value = _node_text(attrs, key)
            if value and value not in seen:
                seen.append(value[:160])
    return seen[:200]


def _watch_screen(serial: str, pkg: str, seen: list[str],
                  stop: threading.Event) -> None:
    """Keep the screen's words while the model is deciding.

    The model call is the longest silence in a walk (~8s), and it is exactly when
    a live turn draws its progress: the plan arrives, rows tick, the card
    collapses into the finished feed. A recorder that only reads the tree at the
    step boundary samples the before and after and misses the change (2026-11-21:
    the progress card was on screen for seconds and never in a recorded step).
    Sampling here is deterministic — same accessibility tree, no model — and
    costs no wall-clock time because it runs beside the request.
    """
    from .ux_video import _ui_xml
    while not stop.is_set():
        try:
            for text in _screen_texts(_ui_xml(serial), pkg):
                if text not in seen:
                    seen.append(text)
        except Exception:
            pass
        stop.wait(0.8)


def _window_title(serial: str, pkg: str) -> str:
    """The focused activity's short name — never a fragment of it.

    The old pattern let a greedy class match eat the ident and captured one
    trailing LETTER, so a finding read "tapping 'x' on y does nothing" (seen
    2026-11-08). Take the component after the package, then its last segment.
    """
    r = _adb(serial, ["shell", "dumpsys", "window"], timeout=60)
    text = r.stdout or ""
    for line in text.splitlines():
        if "mCurrentFocus" not in line or pkg not in line:
            continue
        m = re.search(rf"{re.escape(pkg)}/([\w.$]+)", line)
        if not m:
            return "app"
        short = m.group(1).rsplit(".", 1)[-1]
        return short if len(short) >= 3 else "app"
    if "Application Not Responding" in text or " isn't responding" in text:
        return "ANR dialog"
    return ""


def _ask(cfg, prompt: str, png: Path | None, calls: list | None = None, *,
         step: int = 0, purpose: str = "", width: int = 0) -> dict:
    """One model decision. A model failure is loud, never a silent guess.

    `png=None` asks without a picture. `width` shrinks the picture the model gets
    (the full-size frame stays on disk as evidence). Every call is appended to
    `calls` with what it cost, so a walk reports its own bill.
    """
    from . import vision_layout
    image, mime, tmp = (vision_layout.shrink(png, width) if png else (None, "", None))
    try:
        raw, meta = vision_layout.ask(cfg, prompt, image, mime=mime or "image/png")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    if calls is not None:
        calls.append({**meta, "step": step, "purpose": purpose})
    return vision_layout._json_block(raw)


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name) or default).strip())
    except ValueError:
        return default


def _cost(calls: list[dict]) -> dict:
    """The walk's bill, from its own call log."""
    by_role: dict[str, int] = {}
    for c in calls:
        key = f"{c.get('role') or 'default'}:{c.get('model') or '?'}"
        by_role[key] = by_role.get(key, 0) + 1
    return {
        "calls": len(calls),
        "image_calls": sum(1 for c in calls if c.get("image_bytes")),
        "text_calls": sum(1 for c in calls if not c.get("image_bytes")),
        "by_model": by_role,
        "est_in": sum(int(c.get("est_in") or 0) for c in calls),
        "out": sum(int(c.get("out") or 0) for c in calls),
        "ms": sum(int(c.get("ms") or 0) for c in calls),
    }


# --------------------------------------------------------------------------- #
# replay: a journey that passed is walked again from its own path, no model
# --------------------------------------------------------------------------- #
PATH_FILE = "path.json"
# How alike a replayed screen must read to the one the judge last saw before
# its judgement is carried instead of asked again (share of stable words).
CARRY_SIMILARITY = 0.9
# How much of the saved goal screen must be back before a replay calls it done.
DONE_SIMILARITY = 0.7


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).lower()


def _stable(texts: list[str]) -> set[str]:
    """The words of a screen that describe the UI, not today's data: anything
    with a digit (a count, a time, a version) changes run to run and is dropped."""
    return {_norm(t)[:120] for t in texts or []
            if _norm(t) and len(_norm(t)) > 1 and not re.search(r"\d", t)}


def _likeness(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / max(1, len(a | b))


def _goal_key(flow: dict) -> str:
    return hashlib.sha1(str(flow.get("goal") or "").encode()).hexdigest()[:12]


def load_path(out_dir: Path, flow: dict) -> dict | None:
    """The saved path of this journey, if it is still the same journey."""
    try:
        data = json.loads((out_dir / PATH_FILE).read_text())
    except (OSError, ValueError):
        return None
    if data.get("goal_key") != _goal_key(flow) or not data.get("steps"):
        return None
    return data


def _save_path(out_dir: Path, flow: dict, steps: list[dict],
               seen_texts: dict[int, list[str]], verdict: dict, commit: str,
               frames: dict[int, set[str]] | None = None) -> bool:
    """Keep the path a JUDGED walk took to its goal, so the next walk can replay it.

    Only steps that moved the journey are kept, by the control's LABEL (an index
    shifts when a list grows); credentials are kept as the field they fill, never
    as a value. A path with an unlabelled tap cannot be replayed and is not saved.
    """
    kept = []
    for entry in steps:
        rep = entry.get("replay")
        if not rep:
            continue
        if rep.get("action") in ("tap", "draw") and not str(rep.get("label") or "").strip():
            return False
        n = int(entry.get("n") or 0)
        kept.append({**rep,
                     "texts": sorted(_stable(entry.get("texts") or
                                             seen_texts.get(n, [])))[:120],
                     # The screen as it stood when it was photographed: what the
                     # judge saw. Unlike `texts` (everything that flickered past
                     # while the model thought), it does not depend on how long a
                     # step took, so a fast replay can be compared with it.
                     "frame": sorted((frames or {}).get(n) or [])[:120]})
    if not kept or kept[-1].get("action") != "done":
        return False
    (out_dir / PATH_FILE).write_text(json.dumps({
        "flow": str(flow.get("id")), "goal_key": _goal_key(flow), "commit": commit,
        "saved_at": now_iso(), "steps": kept,
        # What the judge said about THESE screens: carried to a replay that shows
        # the same screens again, instead of asking the same question twice.
        "judgement": {k: verdict.get(k) for k in
                      ("verdict", "reactions", "defects", "premium", "goal_reached")},
    }, indent=2) + "\n")
    return True


def _replay_decision(planned: dict, targets: list[dict], texts: list[str],
                     flow: dict, saved_done: list[str]) -> dict | None:
    """The saved step, placed on THIS screen — or None when the screen differs."""
    action = planned.get("action")
    if action == "tap":
        want = _norm(planned.get("label"))
        for i, t in enumerate(targets):
            if _norm(t.get("label")) == want:
                return {"action": "tap", "index": i, "why": "replayed"}
        return None
    if action == "type":
        want = _norm(planned.get("label"))
        idx = next((i for i, t in enumerate(targets)
                    if want and _norm(t.get("label")) == want), None)
        return {"action": "type", "field": planned.get("field") or "",
                "text": planned.get("text") or "", "index": idx, "why": "replayed"}
    if action == "done":
        asserted = [_norm(x) for x in (flow.get("assert_text") or []) if _norm(x)]
        blob = "\n".join(_norm(t) for t in texts)
        if asserted:
            ok = all(a in blob for a in asserted)
        else:
            want = set(saved_done)
            ok = bool(want) and len(want & _stable(texts)) / len(want) >= DONE_SIMILARITY
        return {"action": "done", "why": "replayed: the goal screen is back"} if ok else None
    if action in ("scroll", "wait", "submit", "back"):
        return {**{k: v for k, v in planned.items() if k != "texts"}, "why": "replayed"}
    if action == "draw":
        want = _norm(planned.get("label"))
        for i, t in enumerate(targets):
            if want and _norm(t.get("label")) == want:
                return {"action": "draw", "index": i, "why": "replayed"}
        return None
    return None


def _sheet(stills: list[Path], out: Path) -> Path | None:
    """Tile the step stills into one image the judge can read in order."""
    ffmpeg = __import__("shutil").which("ffmpeg")
    if not ffmpeg or not stills:
        return stills[-1] if stills else None
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = 3
    rows = max(1, (len(stills) + cols - 1) // cols)
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{p.resolve()}'\nduration 1\n" for p in stills))
    vf = (f"scale=360:-1,tile={cols}x{rows}:padding=6:margin=6:color=0x101418")
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-vf", vf, "-frames:v", "1", str(out)],
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0 or not out.is_file():
        return stills[-1]
    return out


def _deterministic_decision(flow: dict, texts: list[str], step: int) -> dict:
    """Judge a declared screen from the accessibility tree, with no model call.

    A journey that needs no navigation can be proven without a vision model: the
    words on the device are stronger evidence than a picture a model describes.
    A flow opts in with `assert_text`; nothing reaches `done` until every declared
    fact is read from the screen. This is an additive mode, never the default.
    """
    wanted = [str(x) for x in (flow.get("assert_text") or []) if str(x).strip()]
    if not wanted:
        raise SystemExit(
            f"ux-flow: --via deterministic needs assert_text on flow {flow['id']}")
    seen = " ".join(" ".join(str(t).split()).lower() for t in texts)
    missing = [w for w in wanted if " ".join(w.split()).lower() not in seen]
    if not missing:
        return {"action": "done",
                "why": "the screen itself states: " + "; ".join(wanted),
                "reaction": {"line": "The declared facts are on screen: "
                             + ", ".join(wanted), "kind": "clear"}}
    if step < 3:
        return {"action": "wait", "seconds": 3,
                "why": "waiting for the declared facts to appear on screen"}
    return {"action": "stuck",
            "why": "the screen never showed: " + "; ".join(missing)}


def audit_flow(project: Path, flow: dict, serial: str, log=None,
               max_steps: int | None = None, via: str = "api",
               commit: str = "", replay: bool = True) -> dict:
    """Drive one goal-declared journey and judge what a person would hit."""
    from . import emulator, ux_video, vision_layout

    fid = str(flow["id"])
    goal = str(flow.get("goal") or "").strip()
    cap = int(max_steps or flow.get("max_steps") or DEFAULT_STEPS)
    cap = max(2, min(cap, MAX_STEPS_CAP))
    limit_s = int(flow.get("seconds") or max(DEFAULT_SECONDS, 20 * cap))  # a step takes 10 to 15 s
    deadline = time.monotonic() + limit_s
    pkg = ux_video.package_name(project)
    app = flow.get("app") or project.name
    # Two jobs, two models: choosing the next control is cheap work, judging the
    # journey is not (each falls back to VISION_LLM_MODEL until set).
    nav_cfg = vision_layout.config("nav")
    judge_cfg = vision_layout.config("judge")
    nav_width = _env_int("VISION_NAV_IMAGE_WIDTH", 540)
    judge_width = _env_int("VISION_JUDGE_IMAGE_WIDTH", 0)
    text_first = (os.environ.get("VISION_NAV_MODE") or "text-first").strip().lower() != "image"
    replay = replay and (os.environ.get("DEVTEAM_UX_REPLAY") or "1").strip() != "0"

    out_dir = run_dir(project) / _slug(fid)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("step-*.png"):
        old.unlink()
    saved = load_path(out_dir, flow) if replay and via != "deterministic" else None

    ux_video._wake(serial)
    blocked = emulator.unblock_screen(serial)
    if blocked:
        raise SystemExit(f"ux-flow: {blocked}")
    _adb(serial, ["logcat", "-b", "crash", "-c"], timeout=30)
    _adb(serial, ["shell", "am", "force-stop", pkg], timeout=30)
    if flow.get("fresh"):
        cleared = _adb(serial, ["shell", "pm", "clear", pkg], timeout=60)
        word = ((cleared.stdout or "") if isinstance(cleared.stdout, str) else "").strip()
        if not word.lower().startswith("success"):
            raise SystemExit(f"ux-flow: could not clear app data for '{pkg}' (flow is "
                             f"declared fresh) — got {word or 'no answer'}")
    # A fresh flow clears app data; a runtime grant must be re-asserted before
    # the app asks for it, or the audit meets a system dialog it cannot tap.
    # A CORE journey stands for a real user, who was granted nothing: the app has
    # to ask, and the walk answers the system prompt like a person would.
    from . import core_walk
    core = core_walk.is_core(flow)
    if not core:
        for permission in ("android.permission.CAMERA",):
            _adb(serial, ["shell", "pm", "grant", pkg, permission], timeout=30)
    else:
        for permission in ("android.permission.CAMERA",):
            _adb(serial, ["shell", "pm", "revoke", pkg, permission], timeout=30)
        for permission in (flow.get("grant") or []):
            _adb(serial, ["shell", "pm", "grant", pkg, str(permission)], timeout=30)
    expect_snapshot = core_walk.snapshot(serial, pkg, flow) if flow.get("expect") else {}
    _launch(serial, pkg, flow)
    opening_texts: list[str] = []
    settled, waited = _settle(serial, pkg, seen=opening_texts)
    if not settled:
        # ONE retry, with room. A cold start right after `pm clear` on a headless
        # emulator outlasts the 12s cap often enough that judging it produced a
        # false "the app never opened" (2026-11-10, the third flow of a run). The
        # second attempt is the same launch; only the patience changes.
        if log:
            log(f"~ ux-flow: '{fid}' did not settle in {waited:.1f}s — relaunching once")
        _launch(serial, pkg, flow)
        settled, waited = _settle(serial, pkg, timeout=30.0, seen=opening_texts)
    if not settled:
        blocked = emulator.unblock_screen(serial)
        if blocked:  # locked while the app was opening: the launch proves nothing
            raise SystemExit(f"ux-flow: {blocked}")
    if log:
        log(f"~ ux-flow: '{fid}' launch screen settled after {waited:.1f}s"
            + ("" if settled else " — THE APP NEVER LEFT ITS LAUNCH SCREEN"))

    steps: list[dict] = []
    stills: list[Path] = []
    if not settled:
        still = out_dir / "step-01.png"
        _screenshot(serial, still)
        stills.append(still)
        result = {
            "flow": fid, "surface": str(flow.get("surface") or ""), "goal": goal,
            "outcome": "stuck",
            "reason": (f"the app never left its launch screen: no tappable UI from "
                       f"{pkg} after {waited:.0f}s"),
            "steps": [{"n": 1, "did": "waited for the app to open",
                       "then": f"still no app UI after {waited:.0f}s",
                       "screen": "", "action": "stuck"}],
            "dead_taps": [], "crashes": [], "goal_reached": False,
            "verdict": f"the journey never starts: the app does not open in {waited:.0f}s",
            "reactions": [], "premium": [], "defects": [], "model_error": "",
            "stills": [str(p) for p in stills], "sheet": str(still),
            "rubric": RUBRIC, "at": now_iso(),
        }
        (out_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        _write_record(project, {"flow": fid, "step": 1, "state": "done",
                                "outcome": "stuck", "goal_reached": False,
                                "verdict": result["verdict"]})
        return result

    video_path = out_dir / "video.mp4"
    _start_video(serial, limit_s)

    tried: dict[str, set[str]] = {}
    filled: set[str] = set()
    frame_digests: list[str] = []
    calls: list[dict] = []
    replaying = saved is not None
    cursor = replayed = marked = 0
    frames: dict[int, set[str]] = {}
    diverged_at: int | None = None
    likeness_min = 1.0
    from_replay = False
    if replaying and log:
        log(f"~ ux-flow: '{fid}' replays its saved path ({len(saved['steps'])} step(s), "
            f"saved {str(saved.get('saved_at'))[:10]}) — the model steps in only "
            "where the screen differs")
    step_no = 0
    live_reactions: list[dict] = []
    seen_texts: dict[int, list[str]] = {}
    typed = 0
    outcome = "budget"
    reason = ""
    crashes: list[str] = []
    dead: list[dict] = []
    _write_record(project, {"flow": fid, "step": 0, "verdict": "", "state": "running"})

    for step in range(1, cap + 1):
        step_no = step
        for entry in steps[marked:]:
            entry["replayed"] = from_replay
        marked = len(steps)
        if replaying and steps and steps[-1].get("replayed") and (
                steps[-1].get("dead") or "did not" in str(steps[-1].get("then"))
                or str(steps[-1].get("did") or "").startswith("could not")):
            # The saved step ran and did nothing this time: the app moved on.
            replaying, diverged_at = False, step - 1
            if log:
                log(f"~ ux-flow: '{fid}' replay diverged at step {step - 1} "
                    "(the saved step had no effect) — the model takes over")
        if time.monotonic() > deadline:
            outcome, reason = "timeout", f"the {limit_s}s cap was reached"
            break
        if step > 1:
            # Never photograph a spinner and call it the product. What passed while
            # the app was busy still counts as seen — the progress card lives there.
            seen_texts[step] = []
            _wait_past_busy(serial, seen=seen_texts[step], pkg=pkg)
        blocked = emulator.unblock_screen(serial)
        if blocked:
            outcome, reason = "error", blocked
            break
        still = out_dir / f"step-{step:02d}.png"
        if not _screenshot(serial, still):
            outcome, reason = "error", "could not capture the screen"
            break
        # EVIDENCE HYGIENE: an unchanged frame is the same evidence twice. Keep
        # one copy instead of storing a duplicate the judge must read again.
        digest = hashlib.sha1(still.read_bytes()).hexdigest()
        if stills and digest == frame_digests[-1]:
            still.unlink(missing_ok=True)
            still = stills[-1]
        else:
            stills.append(still)
            frame_digests.append(digest)
        if step > 1:
            crash = ux_video._crash_line(serial, pkg)
            if crash:
                crashes.append(crash)
                outcome, reason = "crashed", crash
                break
        xml = ux_video._ui_xml(serial)
        frames[step] = _stable(_screen_texts(xml, pkg))
        targets = tappables(xml, pkg)
        in_picker = False
        if not targets:
            shown = picker_targets(xml)
            if shown:
                targets, in_picker = shown, True
        # The screen's own words, deterministically — what `verify` matches a
        # task's declared observable against.
        for text in _screen_texts(xml, pkg):
            if text not in seen_texts.setdefault(step, []):
                seen_texts[step].append(text)
        if step == 1 and opening_texts:
            # What the app showed on the way in counts: the progress card lives
            # for seconds, and a walk that only looks after the turn has ended
            # would report a screen that was never bare.
            seen_texts[step] = opening_texts + [t for t in seen_texts[step]
                                                if t not in opening_texts]
        screen = _window_title(serial, pkg)
        if in_picker and not screen:
            owner_pkg = str((targets[0] if targets else {}).get("package") or "")
            screen = ("system permission prompt" if "permissioncontroller" in owner_pkg
                      else "camera" if "camera" in owner_pkg.lower()
                      else "system file picker")
        if log and any(x.get("editable") for x in targets):
            log("~ ux-flow: fields on this screen: " + ", ".join(
                f"{i}:{t['label'] or '(unlabelled)'}" for i, t in enumerate(targets)
                if t.get("editable")))
        history = ("\n".join(f"  {s['n']}. {s['did']} → {s['then']}" for s in steps)
                   or "  (nothing yet)")
        # Keyed by what the screen shows: the window name is the same on every
        # screen of a one-activity app, so a no-op tap on the current tab banned
        # that tab everywhere.
        here = "\n".join([screen, *sorted(
            frames[step] | _stable([t["label"] for t in targets]))])
        dead_line = ""
        if tried.get(here):
            dead_line = ("Already tried on this screen with no visible change (do NOT "
                         "repeat): " + ", ".join(sorted(tried[here])) + "\n")
        creds = flow.get("credentials") or {}
        profile = flow.get("profile") or {}
        credentials = ("CREDENTIALS for this journey: email and password are available — "
                       "use action type with field=email/password, then the app's sign-in "
                       "control. Do NOT create a new account: the audit account already "
                       "exists, so sign in to it.\n"
                       if creds.get("email") and creds.get("password") else
                       "CREDENTIALS: none. You cannot sign in or create an account: a "
                       "text field is where a human takes over.\n")
        if profile.get("name") or profile.get("handle"):
            credentials += (
                "PROFILE values for a shelf-onboarding form: "
                + ", ".join(f"{k}={v}" for k, v in profile.items() if v)
                + " — use action type with field=name/handle.\n"
            )
        screen_line = f"Screen: {screen}" if screen else ""
        if in_picker:
            screen_line += ("\nThe app's SYSTEM FILE PICKER is open on top of it — this "
                            "list is the chooser's own, so tap the file the goal names.")
        words = ("\n".join(f"  {t}" for t in seen_texts.get(step, [])[:120])
                 or "  (the screen exposes no words)")

        def _prompt(with_image: bool) -> str:
            return DECIDE_PROMPT.format(
                app=app, flow=fid, goal=goal, step=step, max_steps=cap,
                history=history, filled=(", ".join(sorted(filled)) or "(none yet)"),
                screen=screen_line,
                credentials=credentials,
                seeing=(SEEING_IMAGE if with_image else SEEING_TEXT.format(words=words)),
                reaction=(REACTION_ASK if with_image else ""),
                targets=_label_list(targets), dead=dead_line)

        # 1) REPLAY: the path a judged walk took, placed on this screen by label.
        decision = None
        from_replay = False
        if replaying:
            planned = saved["steps"][cursor] if cursor < len(saved["steps"]) else None
            if planned is not None:
                likeness_min = min(likeness_min, _likeness(
                    set(planned.get("frame") or planned.get("texts") or []),
                    frames.get(step) if planned.get("frame") else
                    _stable(seen_texts.get(step, []))))
                decision = _replay_decision(planned, targets, seen_texts.get(step, []),
                                            flow, saved["steps"][-1].get("texts") or [])
            if decision is None:
                replaying, diverged_at = False, step
                if log:
                    log(f"~ ux-flow: '{fid}' replay diverged at step {step} "
                        f"({(planned or {}).get('action', 'path ended')} "
                        f"{(planned or {}).get('label') or ''}".rstrip()
                        + " not found on this screen) — the model takes over")
            else:
                from_replay = True
                cursor += 1
                replayed += 1
        stop = threading.Event()
        watcher = threading.Thread(target=_watch_screen,
                                   args=(serial, pkg, seen_texts[step], stop),
                                   daemon=True)
        watcher.start()
        try:
            if decision is not None:
                pass
            elif via == "deterministic":
                decision = _deterministic_decision(flow, seen_texts[step], step)
            else:
                # 2) TEXT FIRST: a screen whose controls are named is chosen from
                # its words alone. A step that needs the picture says "look", and
                # the two verdicts that end a walk (done, stuck) are always
                # confirmed with eyes.
                labelled = sum(1 for t in targets if str(t.get("label") or "").strip())
                if text_first and not in_picker and labelled >= 3:
                    try:
                        decision = _ask(nav_cfg, _prompt(False), None, calls,
                                        step=step, purpose="nav-text")
                    except SystemExit:
                        decision = None
                    if decision is not None and str(decision.get("action") or "").strip(
                            ).lower() in ("look", "stuck", "ask", "done"):
                        decision = None
                # 3) WITH EYES: the (shrunk) screenshot.
                if decision is None:
                    decision = _ask(nav_cfg, _prompt(True), still, calls,
                                    step=step, purpose="nav-image", width=nav_width)
        finally:
            stop.set()
            watcher.join(timeout=6)
        live = decision.get("reaction")
        if isinstance(live, dict) and str(live.get("line") or "").strip():
            if log:
                log(f"~ ux-flow: '{fid}' step {step} — "
                    f"\"{str(live['line']).strip()[:160]}\" "
                    f"({str(live.get('kind') or 'confusing')})")
            live_reactions.append({
                "at": f"step {step}",
                "line": str(live["line"]).strip()[:240],
                "kind": str(live.get("kind") or "confusing").strip().lower()[:16],
                "screen": _window_title(serial, pkg),
                "still": str(still),
            })
        action = str(decision.get("action") or "").strip().lower()
        _write_record(project, {"flow": fid, "step": step, "verdict": "",
                                "state": "deciding", "action": action})

        if action == "done":
            outcome, reason = "done", str(decision.get("why") or "")
            steps.append({"n": step, "did": "reached the goal", "then": reason,
                          "screen": screen, "action": "done",
                          "replay": {"action": "done"}})
            break
        if action in ("stuck", "ask"):
            # A wall is not a defect: with no credentials the agent cannot sign in,
            # the same way it cannot pay or pass a CAPTCHA. Say so, and do not let a
            # judge turn "I have no password" into "the app is broken".
            needs_a_person = (
                not (flow.get("credentials") or {}).get("password")
                and any(x.get("editable") for x in targets)
                and _is_a_persons_wall(_screen_texts(xml, pkg)))
            outcome = "needs_credentials" if needs_a_person else "stuck"
            reason = str(decision.get("why") or "")
            steps.append({"n": step, "did": "stopped", "then": reason,
                          "screen": screen, "action": "stuck"})
            break
        if action == "wait":
            # A screen that advances ITSELF is not a wall. The first breath of a
            # fresh install is seven seconds of countdown with nothing to touch,
            # and the walker had no action for it, so it chose `stuck` and the
            # journey was recorded as the app failing (2026-11-22, twice: once
            # as a premature `done`, then as a stuck timer). Waiting is a step:
            # look again afterwards and decide on what the screen became.
            try:
                seconds = float(decision.get("seconds") or 5)
            except (TypeError, ValueError):
                seconds = 5.0
            seconds = max(1.0, min(seconds, 15.0))
            if log:
                log(f"~ ux-flow: '{fid}' step {step} — waiting {seconds:.0f}s for "
                    f"the screen to finish on its own")
            time.sleep(seconds)
            steps.append({"n": step, "did": f"waited {seconds:.0f}s",
                          "then": "let the screen finish on its own",
                          "screen": screen, "action": "wait",
                          "replay": {"action": "wait", "seconds": seconds}})
            continue

        if action == "scroll":
            direction = str(decision.get("direction") or "down").strip().lower()
            w, hh = _screen_size(serial)
            x = w // 2
            if direction == "up":
                y0, y1 = int(hh * 0.35), int(hh * 0.80)
            else:
                y0, y1 = int(hh * 0.80), int(hh * 0.35)
            _adb(serial, ["shell", "input", "swipe", str(x), str(y0), str(x), str(y1),
                          "400"], timeout=45)
            time.sleep(0.9)
            steps.append({"n": step, "did": f"scrolled {direction}",
                          "then": "the screen moved", "screen": screen,
                          "action": "scroll",
                          "replay": {"action": "scroll", "direction": direction}})
            continue

        if action == "submit":
            # The keyboard's own "go/search" key. A search box that has text but
            # nothing pressed shows no results, and the walker had no way to press
            # it — the `search` walk typed its sentence and then judged a blank
            # screen as the app refusing to search (2026-11-20).
            _adb(serial, ["shell", "input", "keyevent", "66"], timeout=30)
            time.sleep(1.6)
            steps.append({"n": step, "did": "pressed the keyboard's search key",
                          "then": "the field submitted", "screen": screen,
                          "action": "submit", "replay": {"action": "submit"}})
            continue

        if action == "draw":
            idx = decision.get("index")
            if not isinstance(idx, int) or not (0 <= idx < len(targets)):
                outcome, reason = "error", f"draw needs a listed index, got {idx!r}"
                break
            target = targets[idx]
            drew = core_walk.draw(serial, target, out_dir, step)
            ink = drew.get("ink_first")
            then = (drew.get("why") if not drew.get("ok") else
                    "the first stroke could not be measured" if ink is None else
                    f"first stroke changed {ink:.2%} of the area"
                    + ("" if ink >= core_walk.DEFAULT_INK else
                       " — NOTHING APPEARED while drawing"))
            if log:
                log(f"~ ux-flow: '{fid}' step {step} — drew on "
                    f"{target.get('label') or 'the drawing area'}: {then}")
            steps.append({"n": step,
                          "did": f"drew on {target.get('label') or 'the drawing area'!r}",
                          "then": then, "screen": screen, "action": "draw",
                          "ink_first": ink, "ink_total": drew.get("ink_total"),
                          "replay": {"action": "draw", "label": target.get("label") or ""}})
            continue

        if action == "back":
            _adb(serial, ["shell", "input", "keyevent", "4"], timeout=30)
            time.sleep(1.0)
            steps.append({"n": step, "did": "pressed back", "then": "left the screen",
                          "screen": screen, "action": "back",
                          "replay": {"action": "back"}})
            continue
        if action == "type":
            typed += 1
            field = str(decision.get("field") or "").strip().lower()
            literal = str(decision.get("text") or "").strip()
            creds = flow.get("credentials") or {}
            profile = flow.get("profile") or {}
            value = literal or creds.get(field) or profile.get(field) or ""
            idx = _pick_field(targets, field)
            if idx is None and value:
                # A search bar on a Compose feed is one control that OPENS a field:
                # it is not editable until it is tapped, so no field is listed on
                # this screen. A person taps it and then types; the model named the
                # control's index in the same action, so do exactly that and look
                # again. (Without this the walker could not search at all and
                # called the app's search bar broken — 2026-11-20.)
                maybe = decision.get("index")
                if isinstance(maybe, int) and 0 <= maybe < len(targets):
                    opener = targets[maybe]
                    _adb(serial, ["shell", "input", "tap",
                                  str(opener["x"]), str(opener["y"])], timeout=30)
                    time.sleep(1.4)
                    opened = tappables(ux_video._ui_xml(serial), pkg)
                    idx = _pick_field(opened, field)
                    if idx is None:
                        # Nothing appears as a field: type into whatever has focus.
                        # The screen is checked afterwards — text that never showed
                        # is a dead control, not a success.
                        _adb(serial, ["shell", "input", "text",
                                      value.replace(" ", "%s")], timeout=30)
                        time.sleep(0.6)
                        shown = value[:4].lower() in (ux_video._ui_xml(serial) or "").lower()
                        steps.append({"n": step, "did": f"tapped {opener['label']!r} and "
                                                        f"typed {value[:24]!r}",
                                      "then": ("the text appeared" if shown else
                                               "nothing appeared — the control does not "
                                               "take text"),
                                      "screen": screen, "action": "type"})
                        if not shown:
                            dead.append({"step": step, "label": opener["label"],
                                         "screen": screen})
                            _adb(serial, ["shell", "input", "keyevent", "4"], timeout=30)
                        else:
                            steps[-1]["replay"] = {"action": "type", "field": field,
                                                   "text": literal,
                                                   "label": opener["label"]}
                            filled.add(f"text@{maybe}")
                            _adb(serial, ["shell", "input", "keyevent", "4"], timeout=30)
                        continue
                    targets = opened
            if not isinstance(idx, int) or not (0 <= idx < len(targets)) or not value:
                # An action the DEVICE cannot perform is not the app failing: there
                # is no editable field on this screen (or no such credential), so
                # nothing was typed. Say so and let the model look again — it used
                # to end the whole walk on the first such choice.
                attempts = tried.setdefault("__type__", set())
                attempts.add(f"{field}:{len(attempts)}")
                if len(attempts) >= 3:
                    outcome, reason = "stuck", (
                        "three attempts to type found no editable field")
                    break
                steps.append({"n": step, "did": f"could not type {field!r}",
                              "then": "this screen exposes no editable field — nothing "
                                      "happened", "screen": screen, "action": "type"})
                continue
            target = targets[idx]
            label = (target["label"] or "").strip()
            # The field's own label can be empty in a Compose dump, so trust the
            # model's declared field when it names a credential we actually hold.
            # A LITERAL has its own name, keyed by the field, so "type the sentence
            # in the search box" cannot be mistaken for a credential and cannot
            # collide with one (2026-11-20: the search walk typed the audit's
            # email into the search field because that was all it could type).
            role = (f"text@{idx}" if literal else
                    field if field in creds or field in profile else
                    "email" if any(k in label.lower() for k in ("email", "mail"))
                    else "password" if any(k in label.lower() for k in ("pass", "secret"))
                    else "field")
            if role in filled or typed > len(creds) + len(profile) + 3:
                # Typing again APPENDS: the field read "…testaudit-pass-123" and the
                # sign-in then failed for a reason the app never caused.
                outcome, reason = "error", (
                    f"the model tried to fill the {role} field again (already filled: "
                    f"{', '.join(sorted(filled)) or 'none'})")
                break
            _clear_and_type(serial, target, value)
            # A password field masks what it took, by design: the dump shows dots,
            # not the value, so "the text is not on screen" would report a working
            # field as a DEAD CONTROL on every real sign-in (2026-11-21).
            masked = (role == "password" or
                      any(k in (target["label"] or "").lower()
                          for k in ("pass", "secret")))
            accepted = masked or value[:4].lower() in (ux_video._ui_xml(serial) or "").lower()
            what = f"{value[:24]!r}" if literal else f"the {field}"
            steps.append({"n": step, "did": f"typed {what} into "
                                            f"{target['label'] or 'the field'}",
                          "then": ("the field accepted it" if accepted else
                                   "the field did not show the text"),
                          "screen": screen, "action": "type"})
            if not accepted:
                dead.append({"step": step, "label": target["label"],
                             "screen": screen})
            else:
                # A credential is kept as the FIELD it fills, never its value.
                steps[-1]["replay"] = {"action": "type", "field": field,
                                       "text": literal, "label": target["label"]}
            filled.add(role)
            # The keyboard covers the submit control on a 6.4" phone; close it so the
            # next decision sees the screen a person would see after typing.
            _adb(serial, ["shell", "input", "keyevent", "4"], timeout=30)
            time.sleep(0.4)
            continue

        index = decision.get("index")
        if action != "tap":
            outcome, reason = "error", f"the model answered {json.dumps(decision)[:120]}"
            break

        if not isinstance(index, int) or not (0 <= index < len(targets)):
            outcome, reason = "error", f"tap index {index!r} is not a listed target"
            break
        target = targets[index]
        before = ux_video._screen_sig(serial)
        _adb(serial, ["shell", "input", "tap", str(target["x"]), str(target["y"])],
             timeout=30)
        time.sleep(1.4)
        after = ux_video._screen_sig(serial)
        is_dead = bool(before and after and before == after) and not target.get("editable")

        entry = {"n": step, "did": f"tapped {target['label'] or '(unlabelled)'}",
                 "then": ("nothing changed — DEAD CONTROL" if is_dead else
                          ("focus moved into a text field" if target.get("editable")
                           else "the screen changed")),
                 "screen": screen, "action": "tap", "label": target["label"],
                 "dead": is_dead}
        if not is_dead:
            entry["replay"] = {"action": "tap", "label": target["label"]}
        steps.append(entry)
        if is_dead:
            dead.append({"step": step, "label": target["label"], "screen": screen})
            tried.setdefault(here, set()).add(target["label"] or "(unlabelled)")
        after_crash = ux_video._crash_line(serial, pkg)
        if after_crash:
            crashes.append(after_crash)
            outcome, reason = "crashed", after_crash
            break

    for entry in steps[marked:]:
        entry["replayed"] = from_replay
    if outcome == "budget":
        reason = f"{cap} step(s) used without reaching the goal"
    _write_record(project, {"flow": fid, "step": len(steps), "state": "judging",
                            "verdict": ""})

    # The judge reads the journey, not one frame.
    sheet_path = _sheet(stills, out_dir / f"{_slug(fid)}-trajectory.png")
    verdict = {"goal_reached": outcome == "done", "verdict": "", "reactions": [],
               "defects": [], "premium": []}
    judged = "none"
    if via == "deterministic":
        # The accessibility tree is the evidence; no model is asked to describe a
        # picture it cannot verify. An opt-in flow declared the facts up front.
        verdict["goal_reached"] = outcome == "done"
        verdict["verdict"] = (
            "The screen itself stated every declared fact on the device: "
            + "; ".join(str(x) for x in (flow.get("assert_text") or []))
            if outcome == "done" else
            f"the declared facts never appeared on screen: {reason}")
    elif outcome == "error":
        # The DRIVER failed (a malformed decision, a tap it could not place). Asking
        # the judge to describe a journey that never happened produced invented
        # P0s from a single screenshot, so the error is reported as itself.
        verdict["verdict"] = f"the audit could not drive this journey: {reason}"
    elif (saved is not None and diverged_at is None and outcome == "done"
          and steps and all(e.get("replayed") for e in steps)
          and likeness_min >= CARRY_SIMILARITY
          and str((saved.get("judgement") or {}).get("verdict") or "").strip()):
        # Same path, same screens (by their own words) as the walk the judge last
        # read: its judgement stands, and its findings stay open rather than being
        # retired by a walk that asked nobody.
        verdict = {**{k: v for k, v in (saved.get("judgement") or {}).items()
                      if v is not None}, "goal_reached": True}
        judged = f"carried from the judged walk of {str(saved.get('saved_at'))[:10]}"
    elif sheet_path is not None:
        history = "\n".join(f"  {s['n']}. {s['did']} → {s['then']}" for s in steps)
        try:
            judged = "model"
            notes = "".join(
                f"  {r['at']} ({r.get('screen') or 'screen'}): {r['line']} [{r['kind']}]\n"
                for r in live_reactions) or "  (no note taken during the walk)\n"
            verdict = _ask(judge_cfg, JUDGE_PROMPT.format(
                app=app, flow=fid, goal=goal, outcome=outcome, history=history,
                notes=notes),
                Path(sheet_path), calls, step=0, purpose="judge", width=judge_width)
        except SystemExit as exc:      # a model failure is recorded, never faked
            verdict["error"] = str(exc)[:200]

    # Each step carries the words that were on screen at it, so a walk is a record
    # of what it SAW, not only of what it tapped.
    for entry in steps:
        entry.setdefault("texts", seen_texts.get(int(entry.get("n") or 0), []))
    path_saved = False
    if (judged == "model" and outcome == "done" and via != "deterministic"
            and not verdict.get("error")):
        path_saved = _save_path(out_dir, flow, steps, seen_texts, verdict, commit,
                                frames=frames)
    cost = _cost(calls)
    if log:
        log(f"~ ux-flow: '{fid}' model: {cost['calls']} call(s) "
            f"({cost['text_calls']} text, {cost['image_calls']} image; "
            + ", ".join(f"{k}×{v}" for k, v in cost["by_model"].items())
            + f") ~{cost['est_in']} input tokens; replayed {replayed}/{len(steps)} step(s)"
            + (f", diverged at step {diverged_at}" if diverged_at else "")
            + f"; judgement: {judged}" + ("; path saved" if path_saved else ""))

    # The results a machine reads off the device: ink on the pad, a file in the
    # app's storage, words on screen. A goal "reached" with a failed expect is a
    # journey that LOOKED done and did not do the job.
    if flow.get("expect"):
        expects = (core_walk.evaluate(serial, pkg, flow, expect_snapshot, steps, seen_texts)
                   if outcome == "done" else
                   [{"kind": "walk", "ok": False,
                     "detail": f"the walk did not finish ({outcome})"}])
    else:
        expects = None
    if log and expects:
        for e in expects:
            log(f"~ ux-flow: '{fid}' expect {e['kind']}: "
                f"{'ok' if e['ok'] else 'FAILED'} — {e['detail']}")

    result = {
        "flow": fid,
        "core": core,
        "expects": expects,
        # WHAT was walked. Without this a green walk from any earlier release
        # answered for every later one, which is how a search that never ran on
        # a device shipped on 2026-11-20 (the gate only re-walked when a diff
        # touched the flow's own screen files).
        "commit": commit,        "surface": str(flow.get("surface") or ""),
        "goal": goal,
        "outcome": outcome,
        "reason": reason,
        "steps": steps,
        "dead_taps": dead,
        "crashes": crashes,
        "goal_reached": bool(verdict.get("goal_reached") or outcome == "done"),
        "verdict": str(verdict.get("verdict") or ""),
        "reactions": (verdict.get("reactions") or []) + [
            {k: r[k] for k in ("at", "line", "kind", "still") if r.get(k)}
            for r in live_reactions
            if str(r["line"]).lower() not in
            " ".join(str(x.get("line", "")).lower() for x in (verdict.get("reactions") or []))
        ],
        "premium": verdict.get("premium") or [],
        "defects": verdict.get("defects") or [],
        "model_error": verdict.get("error") or "",
        # A walk can be blocked by something that is NOT the app: a provider that
        # needs a human's password, a device that will not boot, a missing model
        # key. Recording the ask here is what lets `ux-flow`, `verify`, `doctor`
        # and `asks` all name the same owner action instead of filing a product
        # defect nobody can fix in code.
        # A crash is the APP's, never the owner's: only a walk with no crash on the
        # device may be handed back as "this needs a human".
        "unblock": ("" if crashes else human_block(reason, verdict.get("error")) or ""),
        "blocked_on": ("owner" if (not crashes and human_block(reason, verdict.get("error")))
                       else ""),
        "stills": [str(p) for p in stills],
        "sheet": str(sheet_path) if sheet_path else "",
        "rubric": RUBRIC,
        "video": _stop_video(serial, video_path),
        "model_calls": len(calls),
        "model": {"calls": calls, "cost": cost},
        "replay": {"from_saved_path": saved is not None, "replayed_steps": replayed,
                   "diverged_at": diverged_at, "screen_likeness": round(likeness_min, 3),
                   "path_saved": path_saved},
        "judged": judged,
        "at": now_iso(),
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    _write_record(project, {"flow": fid, "step": len(steps), "state": "done",
                            "outcome": outcome, "verdict": result["verdict"],
                            "goal_reached": result["goal_reached"]})
    return result


# --------------------------------------------------------------------------- #
# findings -> the ux inventory the planner already reads
# --------------------------------------------------------------------------- #
def _severity(defect: dict) -> str:
    sev = str(defect.get("severity") or "").upper()
    if "P0" in sev:
        return "P0_BLUNDER"
    if "P1" in sev:
        return "P1_DEGRADED"
    return "P2_POLISH"


def store(project: Path, result: dict, log=None) -> dict:
    """Write the flow's findings into ux_audit.json on its declared surface."""
    from . import ux_audit

    label = result["surface"]
    if not label:
        if log:
            log(f"~ ux-flow: '{result['flow']}' has no surface — findings not stored")
        return {"stored": 0, "retired": 0}
    data = ux_audit.load(project)
    key = label.strip().lower()
    row = (data.get("surfaces") or {}).get(key) or {
        "label": label, "scene": None, "render": "", "gripes": [],
    }

    # Deterministic findings come first: a dead control is never a judgement call.
    findings = []
    for d in result["dead_taps"]:
        findings.append((f"tapping '{d['label']}' on {d['screen'] or 'the flow screen'} "
                         f"does nothing — a dead control", d["label"], "P1_DEGRADED",
                         "flow", "dead-click"))
    for c in result["crashes"]:
        findings.append((f"the app crashed during the {result['flow']} journey: {c}",
                         "", "P0_BLUNDER", "flow", "crash"))
    if result["outcome"] in ("needs_credentials", "error"):
        # Nothing is written: the journey stopped because the AUDITOR has no
        # password. Recording that as a defect would bury the app's real findings
        # under a limitation of the tool.
        pass
    elif result["outcome"] == "stuck" and result.get("reason"):
        findings.append((f"the {result['flow']} journey cannot be completed: {result['reason']}",
                         "", "P1_DEGRADED", "flow", "blocked"))
    if result["outcome"] in ("budget", "timeout"):
        findings.append((f"the {result['flow']} journey does not finish: {result['reason']}",
                         "", "P1_DEGRADED", "flow", "loops"))
    for d in result["defects"]:
        line = str((d or {}).get("line") or "").strip() if isinstance(d, dict) else str(d)
        if not line:
            continue
        findings.append((line, str((d or {}).get("element") or ""),
                         _severity(d if isinstance(d, dict) else {}), "flow", ""))

    open_now = []
    for line, element, severity, kind, tag in findings:
        gid = ux_audit.gripe_id(result["flow"], line)
        open_now.append(gid)
        row.setdefault("gripes", [])
        existing = next((g for g in row["gripes"] if g.get("id") == gid), None)
        if existing:
            existing.update({"status": "open", "severity": severity, "line": line,
                             "element": element or existing.get("element", "")})
            continue
        row["gripes"].append({
            "id": gid, "line": line, "element": element, "kind": kind,
            "severity": severity, "status": "open", "source": "flow",
            "flow": result["flow"], "tag": tag, "at": now_iso(),
        })

    retired = 0
    for g in row.get("gripes") or []:
        # ONLY this flow may retire its own findings. Two journeys can share a
        # surface, and retiring a sibling's gripes because THIS one did not step on
        # them wiped a valid P0 the moment the next flow ran (seen 2026-11-08: the
        # first-run findings vanished when request-a-book was audited next).
        if g.get("flow") and g.get("flow") != result["flow"]:
            continue
        if g.get("status") == "open" and g.get("id") not in open_now:
            g["status"] = "gone"
            g["gone_at"] = now_iso()
            g["gone_reason"] = (f"not reproduced by the {result['flow']} journey on "
                                f"{now_iso()[:10]} (outcome: {result['outcome']})")
            retired += 1

    row.update({"flow": result["flow"], "flow_rubric": RUBRIC,
                "flow_checked_at": result["at"],
                "flow_verdict": result["verdict"],
                "flow_outcome": result["outcome"]})
    data.setdefault("surfaces", {})[key] = row
    ux_audit.save(project, data)
    if log:
        log(f"~ ux-flow: '{result['flow']}' → {len(open_now)} finding(s) on '{label}', "
            f"{retired} earlier finding(s) retired")
    return {"stored": len(open_now), "retired": retired}


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #
def run(project: Path, only: str | None = None, log=None, avd: str | None = None,
        keep_emulator: bool = False, max_steps: int | None = None,
        worktree: Path | None = None, via: str = "api", replay: bool = True,
        core_only: bool = False) -> dict:
    """Audit every goal-declared flow (or one), on a device this pass owns."""
    from . import emulator

    todo = declared(project, root=(Path(worktree) if worktree else None))
    if core_only:
        todo = [f for f in todo if f.get("core")]
    if only:
        todo = [f for f in todo if str(f.get("id")) == only]
        if not todo:
            raise SystemExit(
                f"ux-flow: no flow {only!r} with a `goal` in {FLOWS_REL} — a flow "
                "this pass can audit declares what should be true, not the taps "
                "(scripted flows belong to `devteam ux-video`)")
    if not todo:
        return {"planned": 0, "run": [], "skipped": [], "failed": []}

    account = audit_account(project,
                            root=(Path(worktree) if worktree else None))
    if log:
        if account.get("offline"):
            log("~ ux-flow: this app declares no INTERNET permission — it ships "
                "with no backend, so the walk runs offline (nothing to sign in to)")
        else:
            log("~ ux-flow: real backend, signing in as the audit account "
                f"({account['email']})")

    serial, started = emulator.require_device(avd=avd, log=log,
                                              purpose="ux-flow")
    results, failed, skipped = [], [], []
    try:
        from . import ux_video
        build = ux_video.build_and_install(project, serial, log,
                                           tree=Path(worktree) if worktree else None)
        build["source"] = ("worktree: " + str(worktree)) if worktree else "delivery (origin/main)"
        # The commit every walk in this pass is evidence about. A worktree walk
        # names that tree's HEAD; a delivery walk names origin/main.
        walked_commit = tree_commit(Path(worktree) if worktree else project)
        if not worktree:
            # The delivery build is origin/main, not whatever the owner's
            # checkout is parked on (it lags): name the commit that was built.
            try:
                from . import scan as scan_mod
                walked_commit = tree_commit(Path(scan_mod.origin_tree(project))) or walked_commit
            except Exception:
                pass
        # The files the build was made from, uncommitted edits included: a task
        # walk runs before `release` commits the change, so HEAD alone does not
        # name the build. Delivery walks build origin/main, whose commit is exact.
        walked_tree = ""
        if worktree:
            from . import core_walk
            walked_tree = core_walk.work_tree_hash(Path(worktree))
        if log:
            log(f"~ ux-flow: auditing {build['source']}")
        for flow in todo:
            # The audit account is the one identity every walk signs in with. The
            # spec may name a PROFILE override (a name/handle for an onboarding
            # form), never a password: credentials in a committed journey spec
            # would be a secret in the repo. An offline build has no sign-in to
            # fill, so no credential door is handed to the walker.
            if account.get("offline"):
                flow = {**flow,
                        "profile": {**account["profile"],
                                    **(flow.get("profile") or {})}}
            else:
                flow = {**flow,
                        "credentials": {"email": account["email"],
                                        "password": account["password"],
                                        **(flow.get("credentials") or {})},
                        "profile": {**account["profile"],
                                    **(flow.get("profile") or {})}}
            fid = str(flow["id"])
            try:
                res = audit_flow(
                    project, flow, serial, log=log, max_steps=max_steps,
                    via=via, commit=walked_commit, replay=replay)
            except SystemExit as exc:
                failed.append({"id": fid, "reason": str(exc)[:300]})
                continue
            except Exception as exc:  # a tool/device fault, never a traceback in a walk
                msg = f"{type(exc).__name__}: {exc}"[:300]
                ask = human_block(msg)
                if log:
                    log(f"~ ux-flow: '{fid}' could not be walked — {msg}"
                        + (f" (needs the owner: {ask})" if ask else ""))
                results.append({
                    "flow": fid, "surface": str(flow.get("surface") or ""),
                    "goal": str(flow.get("goal") or ""), "outcome": "error",
                    "reason": msg, "steps": [], "dead_taps": [], "crashes": [],
                    "goal_reached": False, "verdict": "", "reactions": [],
                    "premium": [], "defects": [], "model_error": "",
                    "unblock": ask or "", "blocked_on": "owner" if ask else "",
                    "stills": [], "sheet": "", "rubric": RUBRIC, "at": now_iso(),
                })
                continue
            res["build"] = build
            if walked_tree:
                res["tree"] = walked_tree
                rpath = run_dir(project) / _slug(fid) / "result.json"
                try:
                    stored = json.loads(rpath.read_text())
                    stored["tree"] = walked_tree
                    rpath.write_text(json.dumps(stored, indent=2) + "\n")
                except Exception:
                    pass
            results.append(res)
            store(project, res, log=log)
    finally:
        if started and not keep_emulator:
            stopped = emulator.stop(serial)
            if log:
                log(f"~ ux-flow: emulator {serial} "
                    f"{'stopped' if stopped else 'DID NOT STOP — stop it manually'}")
        elif started and log:
            log(f"~ ux-flow: leaving emulator {serial} running (--keep-emulator)")
        emulator.release_device()
    return {"planned": len(todo), "run": results, "skipped": skipped, "failed": failed}


# WHAT A BLOCKED AUDIT NEEDS A HUMAN FOR. A walk can stop for reasons that are
# not the app at all — a provider that needs a real password and a 2FA tap, a
# device that will not boot, a vision model with no key. Those are the owner's to
# unblock, and the audit says so out loud instead of reporting them as product
# defects the developer chases for hours (owner, 2026-11-10: "if ux flow get
# blocked it should let me know, I can help unblock").
_HUMAN_BLOCKS: tuple[tuple[str, str], ...] = (
    (r"api[ -]?key|judge could not|no vision|no (?:vision )?model|"
     r"vision model (?:failed|error|unavailable|not configured)|"
     r"model (?:not configured|unavailable|credentials?|auth(?:entication|orization)?)|"
     r"unauthenticated",
     "provide the vision model credentials (`agentconfig`), then say \"model ready\" "
     "— the audit cannot judge a screenshot without one"),
    (r"credential|password|two[ -]?factor|2fa|verification code|sign[ -]?in as",
     "sign in once on the device with your own account, then tell the agent "
     "\"signed in\" — the walk continues from that screen"),
    (r"unauthori[sz]ed|not authorized|adb .*offline|no (?:emulator|device)|"
     r"emulator .*(?:not boot|did not start|failed to start)|no avd",
     "get a device in place: start an emulator (`android emulator start <avd>`) or "
     "plug a phone in, accept the USB debugging prompt, then say \"device ready\""),
    (r"install_failed|install failed|not installed|user rejected",
     "approve the app install on the device (a dialog is waiting), then say "
     "\"installed\""),
    (r"could not capture|never left its launch screen|home launcher|screencap|"
     r"ui (?:dump|hierarchy) (?:failed|empty)|device offline",
     "the device stopped answering mid-walk: restart it (or free memory) and say "
     "\"device restarted\" — the walk re-runs from the start"),
)


def human_block(*texts: str | None) -> str | None:
    """The owner action that would unblock this walk, or None if it is not theirs.

    Deterministic and offline: the same sentence on the same evidence always asks
    the same person for the same thing, so the ask can be printed by `ux-flow`,
    `verify`, `doctor` and `asks` without any of them guessing.
    """
    blob = " ".join(t for t in texts if t).lower()
    if not blob:
        return None
    for pattern, ask in _HUMAN_BLOCKS:
        if re.search(pattern, blob):
            return ask
    return None


def active_block(project: Path) -> dict | None:
    """The first recorded walk that is waiting on the owner, if any."""
    rows = []
    for flow in declared(project):
        result = run_dir(project) / _slug(str(flow["id"])) / "result.json"
        try:
            data = json.loads(result.read_text())
        except Exception:
            continue
        if data.get("crashes"):
            continue  # a crash is the app's, not the owner's
        ask = data.get("unblock") or human_block(data.get("reason"), data.get("model_error"))
        if ask and not data.get("goal_reached"):
            rows.append({"flow": str(flow["id"]), "ask": ask,
                         "reason": str(data.get("reason") or "")[:200]})
    return rows[0] if rows else None


def status_report(project: Path) -> str:
    """One line per goal-declared flow, plus an interrupted run if one is on disk."""
    rec = read_record(project)
    rows = declared(project)
    lines = [f"UX FLOW — {len(rows)} goal-declared flow(s) in {FLOWS_REL}"]
    for f in rows:
        fid = str(f["id"])
        res = run_dir(project) / _slug(fid) / "result.json"
        if not res.is_file():
            lines.append(f"  · never run    {fid[:30]:30} · {f.get('surface') or '—'}")
            continue
        try:
            data = json.loads(res.read_text())
        except Exception:
            lines.append(f"  · unreadable   {fid[:30]}")
            continue
        mark = "✓" if data.get("goal_reached") else "✗"
        lines.append(f"  {mark} {data.get('outcome', '?'):9} {fid[:30]:30} "
                     f"· {len(data.get('steps') or [])} step(s) · "
                     f"{len(data.get('dead_taps') or [])} dead · "
                     f"{len(data.get('crashes') or [])} crash(es)")
    if rec.get("state") == "running":
        lines.append(f"  ⚠ interrupted at step {rec.get('step', 0)} of '{rec.get('flow')}' "
                     f"({rec.get('at')}) — re-run `devteam ux-flow {project.name}`")
    if not rows:
        lines.append("  no goal-declared flow — add one with a `goal` and no `steps`")
    return "\n".join(lines)


def tree_commit(tree: Path | None) -> str:
    """The commit a device walk installed, so a pass can be tied to one build."""
    from .core import git

    root = Path(tree) if tree else None
    if root is None:
        return ""
    try:
        r = git(["rev-parse", "HEAD"], root, timeout=60)
    except Exception:
        return ""
    if getattr(r, "returncode", 1) != 0:
        return ""
    return (r.stdout or "").strip()


def walk_problem(project: Path, flow: dict) -> str | None:
    """What keeps this journey from passing the release audit, or None if it passes.

    One place decides what "the ux-flow audit passed" means, so `verify`,
    `release` and `doctor` cannot disagree: the last walk exists, it did not
    crash the app, and it reached the declared goal. A walk that stopped at a
    wall is a FINDING, not a passing audit — that is the whole point of walking
    the journey (owner policy 2026-11-10: this audit is mandatory for release).
    """
    result = run_dir(project) / _slug(str(flow["id"])) / "result.json"
    if not result.is_file():
        return "never walked"
    try:
        data = json.loads(result.read_text())
    except Exception as exc:  # an unreadable walk is not a passing walk
        return f"last walk unreadable ({exc})"
    crashes = data.get("crashes") or []
    if crashes:
        return f"last walk crashed the app ({len(crashes)} crash(es))"
    if not data.get("goal_reached"):
        reason = str(data.get("reason") or data.get("verdict") or "").strip()
        hint = ""
        # A journey that stops at sign-in means the audit account did not get in —
        # a wrong password, an unconfirmed address, or a provider door the walk
        # cannot open. Say which, instead of leaving the reader with a wall.
        if re.search(r"credential|sign[ -]?in|oauth|password|log[ -]?in", reason, re.I):
            hint = (" — the walk signs in with the audit account; check "
                    "`.pipeline/audit-account.json` (or DEVTEAM_AUDIT_EMAIL / "
                    "DEVTEAM_AUDIT_PASSWORD) and that the account can sign in "
                    "against the real backend")
        return (f"last walk did not reach the goal ({data.get('outcome') or '?'})"
                + (f": {reason[:160]}" if reason else "") + hint)
    failed = [e for e in (data.get("expects") or []) if not e.get("ok")]
    if failed:
        return ("the walk reached the screen but the job did not happen: "
                + "; ".join(f"{e.get('kind')}: {e.get('detail')}" for e in failed))
    if flow.get("core") and flow.get("expect") and data.get("expects") is None:
        return "core journey walked before its results were checked — walk it again"
    return None


def audit_problems(project: Path) -> list[dict]:
    """Every declared journey that does not pass the release audit, with the why."""
    return [{"id": str(f["id"]), "surface": f.get("surface") or "",
             "why": problem}
            for f in declared(project)
            for problem in [walk_problem(project, f)] if problem]


def stale_for_files(project: Path, changed: list[str]) -> list[dict]:
    """Declared journeys whose screen this diff touches, or that never ran.

    Deterministic: a journey is stale when a file under its `surface` screen (as
    `ux_audit.surfaces` resolves it) is in the diff, or when it has no result at
    all. It never guesses about the code — it names what nobody has walked.
    """
    from . import ux_audit
    rows = declared(project)
    if not rows:
        return []
    surfaces = {s["label"].strip().lower(): s for s in ux_audit.surfaces(project)}
    out = []
    for flow in rows:
        fid = str(flow["id"])
        result = run_dir(project) / _slug(fid) / "result.json"
        if not result.is_file():
            out.append({"id": fid, "why": "never walked", "surface": flow.get("surface") or ""})
            continue
        surface = surfaces.get(str(flow.get("surface") or "").strip().lower())
        if not surface:
            continue
        touched = {Path(c).as_posix() for c in changed}
        stale = [p for p in (surface.get("paths") or [])
                 if Path(p).as_posix() in touched
                 or any(Path(c).name == Path(p).name for c in touched)]
        if not stale:
            continue
        # A journey walked AFTER the change is current: compare the walk against the
        # touched file's own mtime, so shipping the release that fixes a finding does
        # not immediately re-report every journey as stale.
        walked_at = 0.0
        try:
            walked_at = result.stat().st_mtime
        except OSError:
            pass
        touched_at = 0.0
        for p in stale:
            try:
                touched_at = max(touched_at, (project / p).stat().st_mtime)
            except OSError:
                touched_at = max(touched_at, Path(p).stat().st_mtime if Path(p).exists() else 0)
        if touched_at > walked_at:
            out.append({"id": fid, "why": f"{Path(stale[0]).name} changed since it was walked",
                        "surface": surface["label"]})
    return out
