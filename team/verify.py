"""Deterministic gates. The pipeline's authority — an agent's self-report is
never accepted; acceptance = diff in scope + these gates green, run by this
code, not by the agent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import emulator
from .core import git, profile_of, run

def _java_major(home: str) -> int:
    """Major version of the JDK at `home`, 0 when it does not run."""
    try:
        out = subprocess.run([f"{home}/bin/java", "-version"], capture_output=True,
                             text=True, timeout=20).stderr
        m = re.search(r'version "(\d+)', out)
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _pick_java_home() -> str:
    """A JDK the project's Gradle can parse. Android Studio's bundled JBR moved
    to JDK 25 (2026-12), which the wrapper's Gradle 8.x rejects with a bare
    `IllegalArgumentException: 25.0.4.1`, so the first candidate that runs on a
    major Gradle understands (17-23) wins; the JBR stays first when it still fits."""
    candidates = [
        "/Applications/Android Studio.app/Contents/jbr/Contents/Home",
        "/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home",
        "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home",
        "/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home",
    ]
    for home in candidates:
        if 17 <= _java_major(home) <= 23:
            return home
    return candidates[0]


JAVA_HOME = _pick_java_home()
# Every Gradle child process of the team (storefront renders, walks, CI watch) inherits
# this, so no caller has to remember to pass the env.
os.environ["JAVA_HOME"] = JAVA_HOME
GRADLE_ENV = {"JAVA_HOME": JAVA_HOME, "TERM": "dumb", "CI": "true"}

# --------------------------------------------------------------------------- #
# release knobs — protect the FIELDS, not the file
# --------------------------------------------------------------------------- #
# A Gradle build file does two unrelated jobs: it is the DEPENDENCY LIST and it
# is the RELEASE MACHINERY (version, signing material, SDK levels). Freezing the
# whole file protects the second by blocking the first, so adding a library
# becomes an owner approval — a blunt instrument aimed at the wrong thing (and
# doubly wrong because the release step EDITS that file on every run to bump the
# version; only the code-writing agent was ever blocked).
#
# These checks protect the fields instead of the file: a task may edit the build
# file to add a dependency, and may not change the version, the signing material
# or the SDK levels. Those belong to the release step and to the owner.
def android_sdk_env(start: Path | None = None) -> dict:
    """{"ANDROID_HOME": <sdk>} when the SDK can be located, else {}.

    Resolved the way Gradle itself resolves it: `$ANDROID_HOME` /
    `$ANDROID_SDK_ROOT`, else `sdk.dir` in the nearest `local.properties` at or
    above `start`. This exists because the gates run in a WORKTREE, and a
    worktree is a fresh checkout: `local.properties` is gitignored, so it is
    never there, and every gradle gate then dies with "SDK location not found"
    — a machine-local gap that reads exactly like a code failure and stops a
    healthy run at step 8. (Lesson 2026-10-22.)"""
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(var)
        if val and Path(val).is_dir():
            return {"ANDROID_HOME": val}
    if start:
        for d in [Path(start).resolve(), *Path(start).resolve().parents]:
            lp = d / "local.properties"
            if not lp.is_file():
                continue
            for line in lp.read_text(errors="ignore").splitlines():
                if not line.strip().startswith("sdk.dir"):
                    continue
                val = line.split("=", 1)[-1].strip()
                if val and Path(val).is_dir():
                    return {"ANDROID_HOME": val}
    # Last resort, and the one that actually fires on this machine: Android
    # Studio installs the SDK at a fixed per-user path and a project may have no
    # `local.properties` at all (the owner's IDE resolved the SDK by itself, so
    # every pipeline gate died with "SDK location not found" while the owner's
    # own builds were fine; seen 2026-11-03). Probing the standard install
    # locations costs nothing and cannot pick a wrong SDK: each candidate must
    # exist as a directory.
    for candidate in (Path.home() / "Library/Android/sdk", Path.home() / "Android/Sdk"):
        if candidate.is_dir():
            return {"ANDROID_HOME": str(candidate)}
    return {}


def tool_path(start: Path | None = None) -> str:
    """A PATH that can find the CLIs a gate shells out to.

    The gates run from whatever process drives the pipeline, not from an
    interactive login shell: a GUI or agent launcher can hand us
    `/usr/bin:/bin` and nothing else, so `with-emulator`'s `android` lookup
    fails even though the tool is installed (observed 2026-10-31: verify
    reported the device TEST as failed because the emulator CLI was not on
    PATH). Generic tool locations first, then the caller's PATH.
    """
    sdk = android_sdk_env(start).get("ANDROID_HOME") or str(
        Path.home() / "Library/Android/sdk")
    dirs = [
        str(Path.home() / ".local/bin"),
        "/usr/local/bin", "/opt/homebrew/bin",
        f"{sdk}/platform-tools", f"{sdk}/emulator", f"{sdk}/cmdline-tools/latest/bin",
    ]
    cur = os.environ.get("PATH") or ""
    dirs += [d for d in cur.split(os.pathsep) if d]
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return os.pathsep.join(out)


def gradle_env(worktree: Path | None = None) -> dict:
    """The environment gradle tasks run with (JAVA_HOME + the Android SDK + a
    PATH that reaches the Android CLIs and the emulator wrapper)."""
    return {**GRADLE_ENV, **android_sdk_env(worktree), "PATH": tool_path(worktree)}


def _base36(number: int) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while number:
        number, rem = divmod(number, 36)
        out = chars[rem] + out
    return out or "0"


def ensure_wrapper_distribution(worktree: Path, log=None) -> str:
    """Make the wrapper's OWN Gradle distribution present before it fetches it.

    Why (2026-11-06): the wrapper downloads its distribution with a 10-second
    connect timeout (`networkTimeout` in gradle-wrapper.properties). A run found
    this machine's cache empty, the wrapper timed out mid-download, and the
    compile gate reddened a healthy tree with a socket stack trace — an
    environment failure wearing a code failure's clothes, one `record --result
    failed` away from being blamed on the diff. Fetching the zip here, with a
    real timeout, into the directory the wrapper itself would use (base36 of the
    MD5 of the distribution URL — Gradle's own scheme) leaves the wrapper to
    verify and unpack it exactly as before.

    Best-effort by design: a project without a wrapper, a non-http distribution
    or an offline machine is reported and left to the wrapper's normal path.
    Returns a one-line status (empty when there was nothing to do).
    """
    props = worktree / "gradle/wrapper/gradle-wrapper.properties"
    try:
        text = props.read_text(errors="ignore")
    except OSError:
        return ""
    m = re.search(r"^\s*distributionUrl\s*=\s*(.+?)\s*$", text, re.M)
    if not m:
        return ""
    # The properties file escapes ':' and '=' — undo just those.
    url = m.group(1).replace("\\:", ":").replace("\\=", "=").replace("\\\\", "\\")
    if not url.lower().startswith(("http://", "https://")):
        return ""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    if not name.endswith(".zip"):
        return ""
    user_home = os.environ.get("GRADLE_USER_HOME") or str(Path.home() / ".gradle")
    digest = hashlib.md5(url.encode("utf-8")).digest()
    target = (Path(user_home).expanduser() / "wrapper" / "dists" / name[:-4]
              / _base36(int.from_bytes(digest, "big")))
    seeded = (target / f"{name}.ok").exists() or (target / name[:-4]).is_dir() \
        or bool(list(target.glob("*.zip")))
    if seeded:
        return ""

    target.mkdir(parents=True, exist_ok=True)
    part = target / f"{name}.part"
    dest = target / name
    line = (f"gradle wrapper: {name} is not cached — fetching it before the gate "
            f"(the wrapper's own timeout is 10s)")
    if log:
        log("~ " + line)
    try:
        import urllib.request
        deadline = time.time() + 900
        with urllib.request.urlopen(url, timeout=30) as resp, part.open("wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                if time.time() > deadline:
                    raise TimeoutError("download exceeded 900s")
        part.replace(dest)
        return line + " — cached"
    except Exception as e:  # an environment problem the wrapper may still survive
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        return (f"gradle wrapper: could not pre-fetch {name} ({e}) — "
                "letting the wrapper try with its own 10s timeout")


def base_of(worktree: Path) -> str:
    """The commit this tree was cut from. The branch is asked for by its full name: an old
    TAG called dt-base once won over it and blamed the run for months of other work."""
    for ref in ("refs/heads/dt-base", "dt-base^{commit}"):
        r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=worktree,
                           capture_output=True, text=True)
        if r.stdout.strip():
            return r.stdout.strip()
    return ""


def changed_files(worktree: Path, base: str) -> list[str]:
    """Every file this worktree changed against [base] — committed, staged, unstaged or new.

    THE INDEX IS ITS OWN PLACE. `git diff base HEAD` sees what is committed and
    `git diff` sees what is unstaged; a developer who runs `git add -A` before
    `verify` (the normal habit, and what `release` itself does) has every change
    STAGED — in neither of those two, and invisible to every gate that reads this
    list. On 2026-11-15 that reported `scope ok (2 files)` on a 27-file change and
    passed the ux-flow gate for a screen it had never seen, so the run recorded
    "verify PASS" on a tree nobody had judged. The staged diff is asked for
    explicitly, against [base] as well, so nothing can sit in the index unseen.
    """
    r = subprocess.run(
        ["git", "diff", "--name-only", base, "HEAD"] + ["--", "."],
        cwd=worktree, capture_output=True, text=True)
    staged = subprocess.run(
        ["git", "diff", "--name-only", "--cached", base] + ["--", "."],
        cwd=worktree, capture_output=True, text=True)
    r2 = subprocess.run(
        ["git", "diff", "--name-only"], cwd=worktree, capture_output=True, text=True)
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=worktree, capture_output=True, text=True)
    out = set(x for x in (r.stdout + staged.stdout + r2.stdout + untracked.stdout)
              .splitlines() if x.strip())
    return sorted(out)


def tree_fingerprint(worktree: Path) -> str:
    """Identify the exact bytes the gates judged: HEAD plus every uncommitted change.

    `verify` and `release` are two commands and a run can be interrupted between
    them; a verdict is only worth what it was measured on. This is what
    `release` compares, so "verify PASS" can never be carried onto a tree that
    changed afterwards (2026-11-15: a PASS recorded on 2 of 27 files was about
    to be read as a green light for the whole change).
    """
    parts: list[str] = []
    for argv in (["git", "rev-parse", "HEAD"],
                 ["git", "status", "--porcelain"],
                 ["git", "diff", "--cached"],
                 ["git", "diff"]):
        r = subprocess.run(argv, cwd=worktree, capture_output=True, text=True)
        parts.append(r.stdout)
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=worktree, capture_output=True, text=True).stdout
    paths = [p for p in untracked.splitlines() if p.strip()]
    if paths:
        hashed = subprocess.run(
            ["git", "hash-object", "--stdin-paths"], cwd=worktree,
            input="\n".join(paths) + "\n", capture_output=True, text=True)
        parts.append(hashed.stdout)
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def release_blocker(state: dict, worktree: Path) -> str:
    """Why this worktree may NOT be released, or "" when a PASS covers it.

    `devteam tools` has always promised that `release` refuses a build whose
    worktree was never verified; the code only ran the flow and store-note
    gates, so an agent that skipped `verify` released anyway. The remedy is one
    command, so there is no override: run `devteam verify` on this worktree and
    the release proceeds.
    """
    rec = state.get("last_verify") or {}
    if not rec:
        return ("no verify recorded for this project — run `devteam verify "
                f"{worktree.name}` before releasing")
    if Path(str(rec.get("worktree") or "")).resolve() != worktree.resolve():
        return ("the last verify judged a different tree (" +
                str(rec.get("worktree")) + ") — verify THIS worktree before releasing")
    if not rec.get("ok"):
        return "the last verify on this tree FAILED — fix the gates, then release"
    if str(rec.get("fingerprint") or "") != tree_fingerprint(worktree):
        return ("this worktree changed after its last verify — the PASS described "
                "other bytes; re-run `devteam verify` before releasing")
    return ""


def base_drift(project: Path, base: str, worktree: Path | None = None) -> list[dict] | None:
    """Commits on the delivery ref that this worktree's gates did NOT judge.

    The gates judge a diff against a base; if main has gained commits since that
    base, the verdict describes a tree users no longer receive. Naming the commits
    (not just "stale") is what lets the run decide between two honest moves: rebase
    the worktree and re-run the diff-scoped checks, or replan if the queue itself is
    what those commits changed. Warn-only by design — `release` rebases a rejected
    push and would otherwise fail a run that is merely behind.

    A REBASED WORKTREE HAS NO DRIFT, and [worktree] is what tells the two cases
    apart: the drift is measured from `since=base`, and `base` is the tip the tree
    was CUT from, so a tree that has since rebased onto the delivery ref still
    listed the commits it now contains and the run read "gates judged an older
    tree" while standing on the newest one — cleared only by moving `dt-base` by
    hand, which no page tells an agent to do (seen 2026-11-17, cost one confusing
    verify re-run). The delivery ref's tip being an ancestor of the worktree's
    HEAD is the exact statement "the gates judged this tree", so it wins over the
    base arithmetic.

    `None` means "could not tell" (no readable delivery ref) — never "nothing moved".
    """
    from .core import git_ref_state, recent_commits, run
    if not base:
        return []
    # git_ref_state fetches first: a worktree's own origin/main is frozen at the
    # moment it was cut, so reading the worktree would always report "no drift".
    ref = git_ref_state(project)
    if not ref.get("ref_sha"):
        return None
    if worktree is not None:
        head = run(["git", "rev-parse", "--verify", "HEAD"], worktree, timeout=60)
        tip = str(ref["ref_sha"])
        rooted = run(["git", "merge-base", "--is-ancestor", tip, "HEAD"], worktree,
                     timeout=60)
        if head.returncode == 0 and rooted.returncode == 0:
            return []
    return recent_commits(project, ref=ref["ref"], since=base, limit=5)


def scope_check(profile: dict, files: list[str]) -> tuple[bool, str]:
    """(ok, message). Scope is the task's own allow-list, not a file freeze.

    NO FILE-SCOPE OR KNOB GUARDS (owner directive 2026-10-31). Frozen paths,
    release-knob diffing and dependency declaration were all removed: the owner
    does not yet see a case they protect against and will reintroduce one only if
    a real incident justifies it. What remains is `surface.targets` plus the
    compile/test/device gates — a bad change is reverted,
    and CI only ever reaches internal testing.
    """
    if not files:
        return False, "no code changes at all"
    return True, f"{len(files)} files changed"


def brand_check(worktree: Path, files: list[str]) -> tuple[bool, str]:
    """An icon change carries its provenance, or it does not ship.

    The previous icon release (2026-10-31) bumped the version, replaced every
    mipmap and claimed "stitch-designed" in the commit message — with no
    artboard, no prompt and no provenance record anywhere in the diff. Nothing
    refused it, so the owner could not tell designed art from an accident, and
    the store gate that would have refused it was never asked (owner,
    2026-11-01: the icon is bad; we need more determinism).

    This runs only when the diff touches a launcher icon or the listing icon.
    """
    triggers = [f for f in files
                if re.search(r"(^|/)mipmap-[^/]+/ic_launcher(_round|_foreground)?\.png$", f)
                or re.search(r"(^|/)listing/[^/]+/images/icon\.png$", f)]
    if not triggers:
        return True, ""
    from . import brand_change

    issues = brand_change.gate(worktree)
    if issues:
        return False, ("ICON CHANGE WITHOUT PROVENANCE: " + "; ".join(issues) +
                       " — `devteam brand <project> --status` shows the missing step")
    return True, f"{len(triggers)} icon file(s), provenance matches"


def storefront_decision_check(worktree: Path, files: list[str]) -> tuple[bool, str]:
    """A listing change carries the DECISION about what the listing says.

    `docs/storefront.json` is the scene spec; the editorial review (which frames
    ship, in what order) and the direction (what the listing sells) are both
    stamped with a fingerprint of that spec. When the spec moves and the stamps
    do not, the shipping copy is decided by nobody — and `storefront-build`
    refuses it later, AFTER the release has already gone out (observed
    2026-11-07: verify PASS, then the poster pass BLOCKED on a fingerprint that
    changed when a scene's composable changed after the review was authored).
    Cheap file reads, so it runs before Gradle and names the remedy.
    """
    touched = {"docs/storefront.json", "docs/storefront-review.json",
               "docs/storefront-direction.json"}
    if not (touched & set(files)):
        return True, ""
    from . import storefront_direction as sd, storefront_review as sr
    from . import storefront_preview as sp

    spec_path = worktree / sp.SPEC_REL
    if not spec_path.is_file():
        return True, ""
    try:
        import json as _json
        spec = _json.loads(spec_path.read_text())
        sha = sr.spec_fingerprint(spec)
        stale: list[str] = []
        review_file = worktree / sr.REVIEW_REL
        if review_file.is_file():
            if _json.loads(review_file.read_text()).get("spec_sha") != sha:
                stale.append(sr.REVIEW_REL)
        direction_file = worktree / sd.DIRECTION_REL
        if direction_file.is_file():
            if _json.loads(direction_file.read_text()).get("spec_sha") != sha:
                stale.append(sd.DIRECTION_REL)
    except Exception as exc:  # a check that cannot read the file says so
        return False, f"storefront decision unreadable: {exc}"
    if stale:
        return False, (
            f"STOREFRONT DECISION IS STALE: {sp.SPEC_REL} changed after "
            f"{' and '.join(stale)} was recorded (spec {sha}). The frames' order and the "
            f"listing's argument now describe different words than the ones shipping. "
            f"Re-apply the decision against the new spec — "
            f"`devteam storefront-scenes <project> --review --apply <review.json>` and "
            f"`devteam storefront-direction <project> --apply <direction.json>`, or restamp "
            f"their spec_sha if the decision itself did not change.")
    return True, "review and direction match the scene spec"


def _draws_a_screenshot(worktree: Path, f: str, ui_path: str) -> bool:
    """Does this changed file change what a store screenshot SHOWS?

    The scene spec and its two stamped decisions, the frame registry, and the
    listing folder are picture inputs by definition. Inside the compose module,
    only UI code is: a data-layer or repository change leaves the screen the
    screenshot shows exactly as it was. The classifier is the team's own
    (`code_tests.is_ui_source`, the one the design gate uses), so this gate does
    not invent a second definition of "a screen".
    """
    from . import code_tests

    p = f.replace("\\", "/").lstrip("./")
    if p in ("docs/storefront.json", "docs/storefront-review.json",
             "docs/storefront-direction.json", "docs/storefront-frames.json"):
        return True
    if p.startswith("distribution/listing/"):
        return True
    if not p.startswith(ui_path.rstrip("/") + "/"):
        return False
    try:
        return code_tests.is_ui_source(p, (worktree / p).read_text(errors="ignore"))
    except Exception:
        # A file we cannot read (deleted, binary) is not silently excused: if the
        # diff cannot be classified as "not a screen", it is treated as one.
        return True


LISTING_FILES = {
    "title": "distribution/listing/en-US/title.txt",
    "short": "distribution/listing/en-US/short_description.txt",
    "full": "distribution/listing/en-US/full_description.txt",
    "whatsnew": "distribution/whatsnew/whatsnew-en-US",
}


def listing_text_check(worktree: Path, files: list[str] | None = None) -> tuple[bool, str]:
    """The listing's WORDS must describe the product that ships.

    Screenshots were gated and the copy was not: after a rename or a retirement,
    the title, the short description, the long description or What's New could
    still name the product this app no longer is, and Play would show it to every
    reader who found the app (owner request 2026-11-15: "Play listing text is
    never checked ... audit them against PRODUCT.md and fail the release").

    Two deterministic claims, no judgement:
      * every text carries the app's OWN name — the launcher label users see
        under the icon, so the listing and the install cannot disagree;
      * none of them carries a name the project has RETIRED (declared, never
        guessed: `docs/storefront-direction.json` -> "retired_names", or the
        profile's `ci.retired_names`).

    What's New is checked for a retired name only: a change note legitimately
    describes a fix without repeating the product's name. A project with no
    listing copy passes — this gate only ever refuses text that exists.
    """
    profile = profile_of(worktree) if (worktree / ".pipeline").is_dir() else {}
    texts: dict[str, str] = {}
    for key, rel in LISTING_FILES.items():
        path = worktree / rel
        if path.is_file():
            texts[key] = path.read_text(encoding="utf-8", errors="ignore")
    if not texts:
        return True, "no listing copy in the tree — nothing to compare"

    retired: list[str] = []
    direction = worktree / "docs/storefront-direction.json"
    if direction.is_file():
        try:
            retired += [str(n) for n in (json.loads(direction.read_text()).get("retired_names") or [])]
        except (ValueError, OSError):
            pass
    retired += [str(n) for n in ((profile.get("ci") or {}).get("retired_names") or [])]
    retired = [n.strip() for n in retired if str(n).strip()]

    lowered = {k: v.lower() for k, v in texts.items()}
    for name in retired:
        for key, text in lowered.items():
            if name.lower() in text:
                return False, (f"the {key} copy still names the retired product "
                               f"\"{name}\" — the listing and the app disagree about "
                               "what this is")

    try:
        from .store_readiness import _launcher_label
        label = _launcher_label(worktree) or ""
    except Exception:
        label = ""
    # The TITLE is where the name has to be: it is the field Play shows next to
    # the icon, so it must agree with the label the reader installs. The
    # descriptions are prose about the product and are judged only for a retired
    # name — requiring the app's name in every field would refuse good copy
    # ("Zero-cash, hyper-local book swaps and lending near you.").
    base = label.split(":")[0].strip()
    title = lowered.get("title")
    if base and title is not None and base.lower() not in title:
        return False, (f"the listing title never names the app \"{base}\" — Play shows "
                       "that title beside an icon the reader installs under that name")
    return True, (f"{len(texts)} listing text(s) name the app"
                  + (f" and no retired name" if retired else ""))


def storefront_listing_fresh_check(worktree: Path,
                                   files: list[str] | None = None) -> tuple[bool, str]:
    """The listing's pictures must describe the build a user installs.

    `docs/storefront-frames.json` records what each shipped PNG was drawn from
    (ref, module-source commit, versionName, scene-spec fingerprint, sha256 and
    size per file). This asks the project whether those facts still hold. It is
    separate from `storefront_decision_check` because they fail for different
    reasons and carry different remedies: the decision gate is about words
    nobody decided, this one is about pixels drawn from an older build.

    Refused on a diff that DRAWS a picture (a screen, the scene copy, a frame, the
    listing) without re-recording it. A diff that draws none of those is not
    asked to pay for a re-render it never needed — every release's version bump
    would otherwise make the next unrelated task refuse, and a gate that taxes
    work it did not touch is a gate that gets switched off. Staleness is never
    silenced, though: `store-publish` and `store-readiness` read the same
    function unconditionally, so a stale picture still cannot reach Play.
    """
    from . import storefront_frames as sfr

    try:
        ok, msg = sfr.listing_freshness(worktree)
    except Exception as exc:  # a check that cannot read the tree says so, never "ok"
        return False, (f"listing freshness could not be read ({exc}) — "
                       f"re-render: devteam storefront-scenes <project> --refresh")
    if ok:
        return ok, msg
    try:
        ui_path = sfr.ui_source(worktree)
    except Exception:
        ui_path = "composeApp/src"
    drawing = [f for f in (files or []) if _draws_a_screenshot(worktree, f, ui_path)]
    if not drawing:
        return True, ("stale, but this diff draws no screen — "
                      + msg.replace("LISTING FRAMES DESCRIBE AN OLDER BUILD: ", "")
                      + " — store-publish still refuses it")
    # The remedy the freshness check names renders the DELIVERY tree, which cannot
    # describe a diff that is not on main yet — run from a task worktree it re-draws
    # origin/main and this gate refuses again. Name the command that renders THIS
    # tree (lesson 2026-12-02: the run had to find `--tree` in the source).
    tree_remedy = ""
    if (worktree / ".git").is_file():  # a linked worktree, not the project checkout
        tree_remedy = (f" — from this task tree run: devteam storefront-scenes <project> "
                       f"--refresh --tree {worktree}, then re-render from origin/main "
                       f"after release")
    return False, msg + (f" (this diff draws it: {drawing[0]}"
                         + (", …" if len(drawing) > 1 else "") + ")" + tree_remedy)


def _repo_relative(project: Path, raw: str) -> str:
    """A surface path as the repo-relative path the diff and worktree speak.

    `ux_audit.surfaces` resolves paths against the DELIVERY tree
    (`.pipeline/scan`), which is correct for fingerprints and WRONG as an mtime
    source: `verify` re-checks that tree out on every run, so every file in it
    looks freshly written and a walk that happened ten minutes ago reports
    "its screen changed after the last walk". The walk describes the task tree,
    so the comparison must read the same relative path there.
    """
    p = Path(raw)
    if not p.is_absolute():
        return p.as_posix()
    text = p.as_posix()
    for anchor in (project / ".pipeline" / "scan", project):
        root = Path(anchor).as_posix().rstrip("/")
        if text.startswith(root + "/"):
            return text[len(root) + 1:]
    return p.name


# Code a phone executes. A diff that touches none of these (docs, the journey
# spec, store copy, images) has nothing a device could have been asked to run.
_CODE_SUFFIXES = (
    ".kt", ".kts", ".java", ".swift", ".dart", ".py", ".ts", ".tsx", ".js",
    ".jsx", ".xml", ".css", ".scss", ".html",
)
_NOT_CODE = ("docs/", ".pipeline/", "distribution/", "tests/", "test/")


def _changed_code(project: Path, worktree: Path,
                  files: list[str]) -> tuple[str, float]:
    """The newest file this diff changed that a device would have to run.

    Test sources are not run by the shipped app. Android and KMP keep unit and
    instrumented tests inside the SAME `src/` root as the screens
    (`app/src/test/...`, `composeApp/src/commonTest/...`), which the prefix list
    above never matched — so a test-only edit demanded a device walk of a unit
    test (observed 2026-11-22, a preview harness beside the screens it previews).
    The test classifier is the team's own, the one the design and scope gates read.

    PAPERWORK IS NOT CODE (2026-11-22). `release` bumps `version_file` itself
    before it tags, so after any re-release the newest "code" in the tree was the
    team's own version number — and verify demanded a device walk of a commit
    whose entire change was `versionName = "1.0.89-rc.3"`. A version string and
    the store note are not screens; they are the paperwork of a ship. Excluding
    them keeps the gate asking the owner's question ("did the change run on a
    device?") instead of punishing the release for existing.
    """
    from . import code_tests

    try:
        profile = profile_of(project) or {}
    except (Exception, SystemExit):  # noqa: BLE001 - a missing profile is not this gate's refusal
        profile = {}
    paperwork = {str(profile.get(key) or "").strip()
                 for key in ("version_file", "whatsnew_file")}
    paperwork.discard("")

    which, newest = "", 0.0
    for rel in files:
        posix = Path(rel).as_posix()
        if not posix.lower().endswith(_CODE_SUFFIXES):
            continue
        if posix.startswith(_NOT_CODE) or code_tests.is_test_path(posix):
            continue
        if posix in paperwork:
            continue
        for base in (worktree, project):
            try:
                stamp = (base / rel).stat().st_mtime
            except OSError:
                continue
            if stamp > newest:
                which, newest = posix, stamp
    return which, newest


def _newest_walk(project: Path, flows: list[dict]) -> tuple[float, dict | None]:
    """The most recently recorded walk among these journeys, and which journey."""
    from . import ux_flow

    walked, walked_flow = 0.0, None
    for flow in flows:
        result = (ux_flow.run_dir(project) / ux_flow._slug(str(flow["id"]))
                  / "result.json")
        try:
            stamp = result.stat().st_mtime
        except OSError:
            continue
        if stamp > walked:
            walked, walked_flow = stamp, flow
    return walked, walked_flow


def _walk_text(project: Path, walked_flow: dict) -> str:
    """Every word the newest walk recorded on screen, in one lowercased string."""
    from . import ux_flow

    result = (ux_flow.run_dir(project) / ux_flow._slug(str(walked_flow["id"]))
              / "result.json")
    try:
        data = json.loads(result.read_text())
    except (OSError, ValueError):
        return ""
    words: list[str] = []
    for step in data.get("steps") or []:
        for text in step.get("texts") or []:
            words.append(" ".join(str(text).split()).lower())
    return "\n".join(words)


def _walk_showed_problem(project: Path, spec: dict | None,
                         walked_flow: dict,
                         also: list[dict] | None = None) -> str | None:
    """A green walk is evidence of THIS change only if it saw the change.

    The 2026-11-21 phone report — "no message visible on app until feed arrived,
    did you not test it" — was walked: a `search` walk ran on the emulator and
    PASSED, while the thing that was broken (the agent's progress card) never
    appeared in a single frame, because search submits over REST and only the
    feed's own turn goes through A2A. The gate was satisfied by a walk that
    proved a different thing, which is the same as no walk at all.

    So the task says HOW the change is visible: `walk.observables` — words that
    can only be on the screen if this diff runs (a row, a sentence, a heading).
    The walk records the words it actually saw, from the accessibility tree, so
    the check is deterministic and needs no judgement about a picture. The
    strategy stays the agent's: any journey, any path, provided the walk shows
    the thing the change made.
    """
    if not spec:
        return None  # no task spec — nothing to bind a claim to (design_gate's rule)
    walk = spec.get("walk") or {}
    observables = [" ".join(str(o).split()).lower()
                   for o in (walk.get("observables") or []) if str(o).strip()]
    fid = str(walked_flow.get("id"))
    if not observables:
        return (
            f"the newest walk ('{fid}') is not evidence about THIS change: the task "
            "declares no observable it had to see, so any green walk passes. Add "
            "`walk.observables` to the task spec — the words that can only be on "
            "screen if this diff runs — and walk again "
            f"(`devteam ux-flow {project.name} --worktree <tree> --flow {fid}`)")
    # A task that pins several journeys (one change visible on Library, another
    # on the deal page) is judged on what ALL of its post-change walks saw: the
    # newest walk alone can never show both, and re-walking one hides the other
    # (2026-11-29). `also` holds only pinned walks newer than the change.
    seen = "\n".join(_walk_text(project, f) for f in [walked_flow, *(also or [])])
    missing = [o for o in observables if o not in seen]
    if missing:
        return (
            f"the newest walk ('{fid}') never showed what this change does: "
            + "; ".join(repr(m) for m in missing[:3])
            + " appears on no screen it captured. The walk ran, but not over this "
            "change — walk the journey that opens it, and photograph it while it "
            "is on screen.")
    return None


def _change_walked_problem(project: Path, worktree: Path, files: list[str],
                           flows: list[dict]) -> str | None:
    """The change itself must have been opened on a device before release.

    Owner rule 2026-11-20 — "jo banaya hai usko emulator pe test karo, fir
    release" — narrowed on 2026-11-21 to what it asks: the change you made must
    have been run, not every declared journey re-walked against every commit.
    So the test is a clock, not a commit id: the newest walk must be newer than
    the newest code file the diff touched.

    The blind spot this closes is the one that shipped a search no device had
    run: `CoarseLocation.kt` belonged to no declared surface, search was not a
    declared journey, and four green walks from earlier builds vouched for a
    build none of them had opened.
    """
    which, newest = _changed_code(project, worktree, files)
    if not newest:
        return None  # nothing a device executes in this diff
    walked, walked_flow = _newest_walk(project, flows)
    if walked >= newest:
        return None
    named = f" (the newest walk was '{walked_flow['id']}')" if walked_flow else ""
    return (f"the change in {which} has not been run on a device{named} — open it "
            "on an emulator before release (`devteam ux-flow <project> --worktree "
            "<tree>`)")


def _phone_files(project: Path, files: list[str]) -> list[str]:
    """The diff's files the EMULATOR walk speaks for.

    No platform map → every file (the single-platform rule, unchanged). With a
    map → only the files of the client the emulator drives; a dormant or tool
    platform's files are walked by nothing, and a browser client's by
    `platform_gate`.
    """
    from . import platforms
    try:
        profile = profile_of(project) or {}
    except (Exception, SystemExit):  # noqa: BLE001
        return files
    if not platforms.is_declared(profile):
        return files
    phone = next((n for n, p in platforms.clients(profile).items()
                  if platforms.driver_for(p) == "emulator"), None)
    if not phone:
        return []
    return [f for f in files if platforms.owned_by(profile, phone, f)]


def _enforced(today_iso: str | None = None) -> tuple[bool, str]:
    """The browser gates warned for one nightly cycle before refusing.

    Owner-approved rollout (2026-12-07): a gate that is wrong on its first day
    must be seen before it can block a release. `config/platforms.json` names
    the day refusals start.
    """
    from .core import today
    cfg_path = Path(__file__).resolve().parents[1] / "config" / "platforms.json"
    try:
        start = str(json.loads(cfg_path.read_text()).get("enforce_from") or "")
    except (OSError, ValueError):
        start = ""
    now = today_iso or today()
    return (not start or now >= start), start


def platform_gate(project: Path, worktree: Path, spec: dict | None,
                  files: list[str], today_iso: str | None = None) -> tuple[bool, str]:
    """Every non-phone CLIENT the diff touches was opened, on this tree.

    For each `shipping`/`building` platform with a browser driver whose files
    this diff changes:
      1. a browser walk of a journey that lists the platform, newer than the
         newest changed file, that reached its goal;
      2. the task's observables (`walk.web_observables`, else
         `walk.observables`) on a screen that walk captured;
      3. every CORE journey listing the platform passes on this build
         (`same_build`, narrowed to the platform's own files).
    A platform the diff never opened is not asked — a failing web journey
    blocks web work, never the phone's (owner call, 2026-12-07).
    """
    from . import core_walk, platforms, ux_flow, web_walk
    try:
        profile = profile_of(project) or {}
    except (Exception, SystemExit):  # noqa: BLE001
        return True, ""
    if not platforms.is_declared(profile):
        return True, ""
    try:
        all_flows = [f for f in (ux_flow.load_spec(worktree).get("flows") or [])
                     if isinstance(f, dict) and f.get("id")]
    except Exception:
        all_flows = []
    walk = (spec or {}).get("walk") or {}
    pinned = [str(f) for f in walk.get("flows") or []]
    problems: list[str] = []
    passed: list[str] = []
    tree_id = ""
    for name, plat in platforms.clients(profile).items():
        if platforms.driver_for(plat) != "browser":
            continue
        mine = [f for f in files if platforms.owned_by(profile, name, f)]
        which, newest = _changed_code(project, worktree, mine)
        if not newest:
            continue
        flows = [f for f in all_flows if name in (f.get("platforms") or [])]
        if not flows:
            problems.append(
                f"{name}: the change in {which} cannot be walked — no journey in "
                f"docs/ux-flows.json lists '{name}' in its platforms "
                f"(`devteam parity {project.name}` shows the grid)")
            continue
        candidates = [f for f in flows if str(f["id"]) in pinned] or flows
        fresh = []
        for f in candidates:
            path = web_walk.result_path(project, str(f["id"]), name)
            try:
                if path.stat().st_mtime >= newest:
                    fresh.append(f)
            except OSError:
                continue
        if not fresh:
            problems.append(
                f"{name}: the change in {which} has not been opened in a browser — "
                f"walk it: devteam web-walk {project.name} --worktree <tree> "
                f"--flow {candidates[0]['id']}")
            continue
        stopped = [(f, web_walk.walk_problem(project, f, name)) for f in fresh]
        stopped = [(f, why) for f, why in stopped if why]
        if stopped:
            f, why = stopped[0]
            problems.append(f"{name}: the walk '{f['id']}' does not show the change "
                            f"working — {why}")
            continue
        observables = [" ".join(str(o).split()).lower()
                       for o in (walk.get("web_observables") or walk.get("observables") or [])
                       if str(o).strip()]
        if spec and not observables:
            problems.append(f"{name}: the task declares no observable the browser walk had "
                            "to see — add `walk.web_observables` (or `walk.observables`)")
            continue
        seen = "\n".join(" ".join(str(t).split()).lower()
                         for f in fresh
                         for s in (web_walk.read_result(project, str(f["id"]), name).get("steps") or [])
                         for t in (s.get("texts") or []))
        missing = [o for o in observables if o not in seen]
        if missing:
            problems.append(f"{name}: the browser walk never showed what this change does: "
                            + "; ".join(repr(m) for m in missing[:3]))
            continue
        # Core journeys of this platform, on this build.
        core = [f for f in flows if f.get("core")]
        if core and not tree_id:
            tree_id = core_walk.work_tree_hash(worktree)
        keep = (lambda p, _n=name: platforms.owned_by(profile, _n, p))
        bad = []
        for f in core:
            data = web_walk.read_result(project, str(f["id"]), name)
            why = web_walk.walk_problem(project, f, name)
            if not why:
                same, how = core_walk.same_build(project, str(data.get("commit") or ""),
                                                 tree_id, str(data.get("tree") or ""), keep=keep)
                if not same:
                    why = f"walked another build ({how})"
            if why:
                bad.append(f"{f['id']}: {why}")
        if bad:
            problems.append(f"{name}: core journeys not proven on this build — "
                            + "; ".join(bad[:3]))
            continue
        passed.append(f"{name} (walk: {', '.join(repr(f['id']) for f in fresh)})")
    if not problems:
        return True, ("opened in the browser: " + ", ".join(passed)) if passed else ""
    enforced, start = _enforced(today_iso)
    text = "; ".join(problems)
    if not enforced:
        return True, f"WARN (refused from {start}) — {text}"
    return False, text


def core_gate(project: Path, worktree: Path, files: list[str]) -> tuple[bool, str]:
    """Owner rule 2026-12-01: every build that can reach a user re-walks the app's
    core journeys with their results checked — not only the changed screen."""
    from . import core_walk
    try:
        return core_walk.verify_gate(project, Path(worktree))
    except Exception as exc:  # a gate that cannot read says so, never "ok"
        return False, f"core journeys could not be checked ({exc})"


def flow_gate(project: Path, worktree: Path, spec: dict | None,
              files: list[str]) -> tuple[bool, str]:
    """THE device test: the change you made has been run on an emulator.

    Owner rule 2026-11-20 — "jo banaya hai usko emulator pe test karo, fir
    release" — narrowed on 2026-11-21: *"wo ux flow run wala rule hata do …
    current change jo kiya hai wo emulator pe run karne wala laga do"*.

    So the gate asks about THIS change, not about a schedule of journeys:
    a diff that changes code a phone executes must have a walk recorded after
    the newest file it touched, and that walk must have reached its goal. It is
    no longer a refusal that another declared journey was last walked on an
    older build, or that a journey whose screen this diff also touches was not
    re-walked separately — the walk that watched the change is the evidence.

    `devteam ux-flow` is how a journey is still walked (`--worktree` for a task
    tree; it signs in to the real backend with the audit account), and
    `.pipeline/ux_flows/*/result.json` is where a walk is recorded. Nothing here boots a device: the
    walking happens on the tree being released.

    Docs, the journey spec, store copy and images are not code a phone runs, so
    a docs-only diff needs no walk.
    """
    from . import ux_flow
    # The emulator proves the PHONE's files. On a multi-platform app a browser
    # diff is `platform_gate`'s to prove — an APK walk is no evidence about a
    # page the APK never runs (BookSwap, every web change until 2026-12-07).
    files = _phone_files(project, files)
    try:
        flows = ux_flow.declared(project, root=worktree) or ux_flow.declared(project)
    except Exception as exc:
        return True, f"flow gate could not read the journey spec ({exc})"
    pinned = [str(f) for f in ((spec or {}).get("walk") or {}).get("flows") or []]
    if pinned:
        # The task named the journey that opens this change. It is the evidence,
        # whatever else was walked more recently.
        flows = [f for f in flows if str(f.get("id")) in pinned] or flows
    which, newest = _changed_code(project, worktree, files)
    if not newest:
        return True, "no code a device executes in this diff"
    if not flows:
        return True, "no goal-declared journey — nothing records a walk for this change"
    problem = _change_walked_problem(project, worktree, files, flows)
    if problem:
        return False, problem
    walked, walked_flow = _newest_walk(project, flows)
    if walked_flow is None:  # unreachable with the clock check, kept honest
        return False, f"the change in {which} has not been run on a device"
    fid = str(walked_flow["id"])
    stop = ux_flow.walk_problem(project, walked_flow)
    if stop:
        return False, (
            f"the newest walk on this tree ('{fid}') does not show the change "
            f"working — {stop}. Fix what stopped it and walk again "
            f"(`devteam ux-flow {project.name} --worktree <tree> --flow {fid}`).")
    also: list[dict] = []
    if pinned:
        for flow in flows:
            if flow is walked_flow:
                continue
            result = (ux_flow.run_dir(project) / ux_flow._slug(str(flow["id"]))
                      / "result.json")
            try:
                fresh = result.stat().st_mtime >= newest
            except OSError:
                continue
            if not fresh:
                continue
            stop = ux_flow.walk_problem(project, flow)
            if stop:
                return False, (
                    f"the pinned walk '{flow['id']}' on this tree does not show the "
                    f"change working — {stop}. Fix what stopped it and walk again.")
            also.append(flow)
    unshown = _walk_showed_problem(project, spec, walked_flow, also)
    if unshown:
        return False, unshown
    names = ", ".join(f"'{f['id']}'" for f in [walked_flow, *also])
    return True, f"the change in {which} was run on a device (walk: {names})"


def design_gate(project: Path, worktree: Path, spec: dict | None,
                files: list[str], base: str = "origin/main") -> tuple[bool, str]:
    """No UI code without a design: find it, or get it created.

    Owner directive 2026-11-10 — an agent may write UI only when a design exists
    for that surface. "Exists" is not a feeling: it is either a screen the
    project already owns (docs/stitch/manifest.json + its exported snapshot, to
    reuse or tweak) or a design the designer produced for THIS task (recorded by
    `devteam design-consult --record`, with the updated/new screen exported into
    `docs/stitch/screens/<id>/` whenever UI structure changes). Building a
    screen out of tokens alone — or claiming `existing_screen` while adding new
    composables/layouts — is what this refuses.

    Deterministic and offline: it classifies the diff with the same classifier
    the UI test gate uses, inspects structural UI additions in the diff, and
    verifies real Stitch snapshot artifacts in the worktree.
    """
    if not spec:
        return True, ""  # no task spec — nothing to bind a design answer to
    from . import code_tests, designer
    ui_files: list[str] = []
    for rel in files:
        path = worktree / rel
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        if code_tests.is_test_path(rel) or not code_tests.is_production_source(rel):
            continue
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        if code_tests.is_ui_source(rel, text):
            ui_files.append(rel)
    if not ui_files:
        return True, "no UI file changed — no design needed"

    mismatch = designer.manifest_project_mismatch(project, root=worktree)
    if mismatch:
        return False, mismatch

    st = designer.status(project, spec, root=worktree)
    label = designer.task_label(spec)
    state = st.get("state")
    remedy = (
        "FIND THE DESIGN OR GET IT CREATED — do not write this screen blind: "
        "if the surface already exists in docs/stitch/manifest.json with a snapshot "
        "under docs/stitch/screens/<id>/, reuse it (copy/wiring only) or tweak it "
        "(`devteam stitch-tweak`); if it does not, run "
        f"`devteam design-consult {project.name} --task {label} --prompt`, "
        "record the answer with `--record`, and generate/tweak the screen in Stitch "
        "so docs/stitch/screens/<id>/index.html + screen.png are exported in THIS change.")
    if state == "not_applicable":
        return True, "the designer says this task has no UI surface"
    if state in ("pending", "stale"):
        return False, (
            "NO DESIGN FOR THIS UI (" + state + ": " + str(st.get("reason") or "") +
            "). UI files changed: " + ", ".join(ui_files[:4]) + ". " + remedy)
    if state != "answered":
        return False, f"design state unreadable ({state}) for {label}. " + remedy

    decision = str(st.get("decision") or "")
    screen = st.get("screen") or {}
    m = designer.manifest(project, root=worktree)
    entry = designer.find_manifest_screen(m, screen)
    png, html, sid = designer.snapshot_paths(worktree, screen, m)
    title = str((entry or {}).get("title") or screen.get("title") or "").strip()
    norm_files = {f.replace("\\", "/").lstrip("./") for f in files}

    # A task may cover SEVERAL situations. When it does, the spec names every
    # surface it must design (`context.design.screens_required`), because one
    # recorded answer can only point at one screen: without this, a task that
    # promised four designs shipped with one export and the gap was invisible.
    required = [str(x) for x in ((spec.get("context") or {}).get("design") or {})
                .get("screens_required") or [] if str(x).strip()]
    if required:
        missing = []
        for rid in required:
            m_entry = designer.find_manifest_screen(m, {"id": rid})
            m_png, m_html, _ = designer.snapshot_paths(worktree, {"id": rid}, m)
            if not (m_png and m_html and m_entry):
                missing.append(rid)
        if missing:
            return False, (
                "DESIGN SET INCOMPLETE — this task must design one screen per situation; "
                f"no exported snapshot + manifest row for: {', '.join(missing)}. Each needs "
                "docs/stitch/screens/<id>/index.html + screen.png and a row in "
                "docs/stitch/manifest.json, exported in this change.")

    if decision == "local_system":
        from . import design_system as _ds
        if not _ds.exported(worktree):
            return False, (
                "NO LOCAL DESIGN SYSTEM — the designer answered `local_system` but docs/design-system/ "
                f"is not in this tree. Run `devteam design-system {project.name} --export` and commit it, "
                "or answer tweak_screen/new_screen.")
        problems = _ds.check_diff(project, worktree, base, ui_files)
        if problems:
            return False, ("NOT COMPOSED FROM THE DESIGN SYSTEM — " + "; ".join(problems[:4]) +
                           ". Use the tokens/components in docs/design-system/COMPONENTS.md, or add the "
                           "missing one to the design module.")
        return True, "designed locally from the app's design system (no Stitch call)"

    if decision == "new_screen":
        if not (png and html and entry):
            return False, (
                "NEW SCREEN NOT DESIGNED YET — the designer's answer for this task is "
                f"`new_screen` ({title or sid or 'unnamed'}) but its exported snapshot "
                "(index.html + screen.png) and manifest.json entry are not in the worktree's "
                "docs/stitch/. Run `devteam stitch-screen --generate` and export them in this change.")
        expected_rel = f"docs/stitch/screens/{sid}/"
        if not any(f.startswith(expected_rel) for f in norm_files):
            return False, (
                f"NEW SCREEN SNAPSHOT NOT UPDATED IN DIFF — `{expected_rel}` was not modified/added "
                "in this worktree diff. Export the newly generated Stitch screen into the worktree.")
        return True, f"new screen designed and exported ({title or sid})"

    if decision == "tweak_screen":
        if not (png and html and entry):
            return False, (
                "TWEAKED SCREEN SNAPSHOT MISSING — the designer's answer for this task is "
                f"`tweak_screen` ({title or sid or 'unnamed'}) but its snapshot or manifest entry "
                "is missing in the worktree's docs/stitch/. Run `devteam stitch-tweak` first.")
        expected_rel = f"docs/stitch/screens/{sid}/"
        cur_sha = designer.snapshot_digest(png, html)
        base_sha = str(st.get("baseline_snapshot_sha") or "")
        snapshot_touched = any(f.startswith(expected_rel) for f in norm_files)
        snapshot_changed = bool(base_sha and cur_sha and cur_sha != base_sha)
        if not (snapshot_touched or snapshot_changed):
            return False, (
                f"TWEAK_SCREEN DID NOT EXPORT A STITCH TWEAK — `{expected_rel}` is unchanged in "
                "this worktree diff. Run `devteam stitch-tweak` (with `--worktree`) so the updated "
                "Stitch snapshot is exported before writing UI code.")
        return True, f"screen tweaked in Stitch and exported ({title or sid})"

    if decision == "existing_screen":
        if not (png and html and entry):
            return False, (
                "EXISTING SCREEN SNAPSHOT MISSING — `existing_screen` named "
                f"'{title or sid or 'unnamed'}', which is not present in the worktree's "
                "docs/stitch/manifest.json + docs/stitch/screens/. Sync Stitch or use `tweak_screen`/`new_screen`.")
        summary = designer.diff_ui_summary(worktree, base, ui_files)
        if summary["structural_change"]:
            details: list[str] = []
            if summary["added_ui_files"]:
                details.append(f"new UI files: {', '.join(summary['added_ui_files'][:3])}")
            if summary["added_composables"]:
                details.append(f"new @Composables: {', '.join(summary['added_composables'][:4])}")
            if summary["added_layout_lines"] >= 4:
                details.append(f"{summary['added_layout_lines']} added layout lines")
            return False, (
                "EXISTING_SCREEN CANNOT COVER NEW UI STRUCTURE (" + "; ".join(details) + "). "
                "Do not invent UI structure without a Stitch design: run `devteam design-consult` "
                "with `tweak_screen` (`devteam stitch-tweak`) or `new_screen` (`devteam stitch-screen --generate`) "
                "and export the updated snapshot into docs/stitch/screens/ before writing UI code.")
        return True, (f"design answered: existing_screen"
                      + (f" — {title}" if title else ""))

    return True, (f"design answered: {decision}"
                  + (f" — {title}" if title else ""))


def localization_check(project_root: Path, files: list[str]) -> tuple[bool, str]:
    """Expertise-as-script: every NEW R.string reference in Kotlin changes must
    exist in every locale's strings.xml (this app ships 15 locales)."""
    script = Path(__file__).resolve().parent.parent / "skills" / "checks" / "check_localization.py"
    r = subprocess.run(
        ["python3", str(script), str(project_root)] + files,
        capture_output=True, text=True, timeout=120)
    return (r.returncode == 0), (r.stdout + r.stderr)


def gradle_task(worktree: Path, task: str, timeout: int, log) -> tuple[bool, str]:
    # `task` may name SEVERAL Gradle tasks, comma/whitespace separated. A KMP project
    # keeps its pure logic in a library module while the profile names the app's task,
    # so a shared-module unit test used to compile and never run in any gate. One field
    # carries them all; the invocation stays a single gradlew call.
    tasks = [t for t in re.split(r"[,\s]+", task.strip()) if t]
    ensure_wrapper_distribution(worktree, log)
    log(f"~ gradle {' '.join(tasks)} (≤{timeout}s)")
    r = run(["./gradlew", *tasks], worktree, timeout=timeout, env=gradle_env(worktree))
    if r.returncode == 0:
        log(f"  ok: {' '.join(tasks)}")
        return True, ""
    out = (r.stdout + r.stderr)
    tail = out[-4000:]
    # Task-name fallback: Kotlin variants got renamed `compileDebugKotlinAndroid`
    # (KGP 2.x) while pure-Android modules keep `compileDebugKotlin` — profiles
    # written for one scheme shouldn't fail gate runs under the other.
    if "Cannot locate tasks that match" in out or "Task not found" in out:
        alt = [
            t.replace("KotlinAndroid", "Kotlin") if "KotlinAndroid" in t
            else (t + "Android" if t.endswith("Kotlin") else t)
            for t in tasks
        ]
        if alt != tasks:
            log(f"  {' '.join(tasks)} not found in this project — retrying as {' '.join(alt)}")
            r = run(["./gradlew", *alt], worktree, timeout=timeout, env=gradle_env(worktree))
            if r.returncode == 0:
                log(f"  ok: {' '.join(alt)}")
                return True, ""
            tail = (r.stdout + r.stderr)[-4000:]
    return False, f"{task} FAILED:\n{tail}"



def _task_module(task: str) -> str:
    """The module dir a Gradle task name belongs to ('' when it names none)."""
    t = task.lstrip(":")
    return t.split(":")[0] if ":" in t else ""


def _ui_only_args(task: str, classes: dict[str, list[str]]) -> list[str] | None:
    """`--tests=<fqcn>` args isolating a task's UI test classes, or None.

    None means "this task has no UI test classes to run" (skip it) — including a
    module-less task like `testBuildLogic`, which cannot be attributed to any
    module's UI tests and must not be run unfiltered.
    """
    picked = classes.get(_task_module(task)) or []
    if not picked:
        return None
    return [f"--tests={c}" for c in picked]


def integration_check(worktree: Path, profile: dict, log) -> tuple[bool, str]:
    """The ONE test pass: UI/integration tests, run off-device.

    Owner policy (2026-11-10): unit tests are retired. The team requires a UI
    test for every changed UI file (`code_tests.gate`) and runs only UI tests —
    a logic-only change adds no test obligation, and the project's unit-only
    classes are not spent as a gate.

    Selection, most explicit first:
      * `verify.integration_task` — the project names the task; run it as-is
        (the project owns what it contains);
      * `verify.test` — the legacy JVM test task, kept as the harness so UI
        tests that live in a JVM test source set (Robolectric Compose) still
        run, FILTERED to the classes `code_tests` classifies as UI tests. A
        unit-only class never executes here.
      * neither — nothing to run, skipped with a log line.

    Off-device by policy (2026-11-08): booting an emulator inside verify failed
    for infrastructure reasons and read like a code failure; the device passes
    (`ux-audit`, `ux-video`, `ux-flow`) own device validation.
    """
    cfg = dict(profile.get("verify") or {})
    explicit = str(cfg.get("integration_task") or "").strip()
    from . import code_tests
    # An explicit task owns its own selection, so any UI test counts; the legacy
    # JVM harness can only run classes compiled into the JVM test task.
    classes = code_tests.ui_test_classes(
        worktree, code_tests.TEST_DIRS if explicit else code_tests.JVM_TEST_DIRS)
    if not classes:
        log("integration: no asserting UI tests in this project — skipped")
        return True, ""
    raw = explicit or str(cfg.get("test") or "")
    tasks = [t for t in re.split(r"[,\s]+", raw.strip()) if t]
    if not tasks:
        log("integration: no UI test task declared — skipped (set "
            "verify.integration_task to run the project's UI tests)")
        return True, ""
    try:
        timeout = int(cfg.get("integration_timeout", 1500))
    except (TypeError, ValueError):
        timeout = 1500
    ensure_wrapper_distribution(worktree, log)

    for task in tasks:
        filters = _ui_only_args(task, classes) if not explicit else []
        if filters is None:
            log(f"integration: {task} carries no UI tests — skipped")
            continue
        args = ["./gradlew", task, *filters]
        label = (f"{len(filters)} UI class(es)" if filters
                 else "declared integration task")
        log(f"~ gradle {task} ({label}, off-device, ≤{timeout}s)")
        try:
            r = run(args, worktree, timeout=timeout, env=gradle_env(worktree))
        except subprocess.TimeoutExpired:
            log(f"~ integration: {task} timed out after {timeout}s — warn-only")
            continue
        out = (r.stdout or "") + (r.stderr or "")
        # A class that a flavour/variant does not compile makes Gradle reject the
        # whole include list ("No tests found for given includes"). Fall back to
        # the task as declared rather than blocking on a filter mismatch.
        if r.returncode != 0 and filters and "No tests found for given includes" in out:
            log(f"integration: UI class filter did not match a compiled test — "
                f"running {task} unfiltered")
            args = ["./gradlew", task]
            try:
                r = run(args, worktree, timeout=timeout, env=gradle_env(worktree))
            except subprocess.TimeoutExpired:
                log(f"~ integration: {task} timed out after {timeout}s — warn-only")
                continue
            out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0:
            # ONE retry: a Robolectric UI suite has a known non-deterministic flap.
            log(f"integration: {task} failed once — retry")
            try:
                r = run(args, worktree, timeout=timeout, env=gradle_env(worktree))
            except subprocess.TimeoutExpired:
                log(f"~ integration: retry timed out after {timeout}s — warn-only")
                continue
            if r.returncode != 0:
                tail = (((r.stdout or "") + (r.stderr or ""))[-4000:])
                return False, f"{task} FAILED (UI tests, off-device):\n{tail}"
        log(f"  ok: {task} (UI tests, off-device)")
    return True, ""



def is_app_code(rel: str) -> bool:
    """Application source, in every stack this team ships.

    Kotlin/Java for the app; a browser client's own `src` for web surfaces. Test
    files are not application code, and neither is generated output or a build
    config — a revamp is judged on the code it replaced.
    """
    path = rel.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if path.endswith((".kt", ".java")):
        return "/src/test/" not in f"/{path}" and not path.endswith("Test.kt")
    if "/web/src/" not in f"/{path}":
        return False
    if not path.endswith((".ts", ".tsx", ".js", ".jsx")):
        return False
    return ".test." not in path and "/tests/" not in f"/{path}"


def revamp_gate(project: Path, worktree: Path, spec: dict | None, files: list[str]) -> tuple[bool, str]:
    """Ensure that a revamp / rebuild task genuinely replaced the legacy codebase.

    Refuses releases that claim to be a 'revamp' or 'rebuild' but only touched
    minor cosmetic lines instead of replacing the core application code.

    It does NOT demand tests. "TESTS ARE RETIRED — ALL OF THEM" (owner policy
    2026-11-10, docs/guarantees.md): the gate used to refuse a revamp whose diff
    carried no `*Test.kt`, which put a test requirement back on exactly the
    tasks the policy had cleared — and a UI change that removes a door and moves
    a section is not a ground-up rebuild just because its label says revamp.
    """
    if not spec:
        return True, "no task spec — revamp gate skipped"
    label = str(spec.get("label", "")).lower()
    req = str(spec.get("owner_request", "")).lower()
    spec_id = str(spec.get("id", "")).lower()
    is_revamp = (
        spec.get("kind") == "revamp"
        or spec.get("type") == "revamp"
        or any(k in spec_id for k in ("revamp", "rebuild", "ground-up"))
        or any(k in label for k in ("revamp", "rebuild"))
        or any(k in req for k in ("revamp", "rebuild", "delete the codebase", "delete codebase", "from scratch"))
    )
    if not is_revamp:
        return True, "not a revamp task"

    # Check that the application code really moved: a one-line cosmetic touch is
    # not a rebuild. The count follows the project's own stack: a KMP app's
    # Kotlin is application code, and so is the browser client under `web/src`
    # (a website redesign never touches a .kt file, and calling that "no code
    # changed" refused a real revamp — BookSwap, 2026-11-19).
    code_changes = [f for f in files if is_app_code(f)]
    if len(code_changes) < 3:
        return False, (
            f"task is marked as revamp/rebuild, but diff has only {len(code_changes)} code file changes. "
            "A ground-up rebuild must rewrite the application codebase, not just tweak single lines."
        )

    return True, f"{len(code_changes)} code files rebuilt"


def store_note_check(project: Path, worktree: Path, spec: dict | None) -> tuple[bool, str]:
    """A build may not ship the previous release's "What's new" text again.

    Cheap (reads files + the ledger, no Gradle), so it sits with the diff-scoped
    gates: a stale note is caught where the agent can still fix it in one edit —
    a `whatsnew` line in the task spec — instead of surfacing on the listing
    after delivery. `whatsnew_gate` explains the failure; this only supplies the
    worktree so a curated project's edited file counts as the note.
    """
    if not spec:
        return True, "no task spec — release-note gate skipped"
    from . import shipper

    return shipper.whatsnew_gate(project, spec, root=worktree)


def stitch_ledger_check(project: Path, worktree: Path) -> tuple[bool, str]:
    """The Stitch ledger must not contradict itself.

    BookSwap shipped a manifest where `dc488d60` was BOTH canonical and retired,
    its export directory still on disk, and its `replaced_by` pointing at a
    screen that was itself neither canonical nor retired. Nothing read
    `retired_screens`, so the ledger could lie indefinitely. Owner directive
    2026-11-11: one row per surface, a dead id is never a surface, and the
    rendered RETIRED.md must match the manifest — enforced, not remembered.
    """
    manifest_path = Path(worktree) / "docs" / "stitch" / "manifest.json"
    if not manifest_path.is_file():
        return True, "no Stitch manifest"
    try:
        manifest = json.loads(manifest_path.read_text())
    except Exception as exc:  # noqa: BLE001
        return False, f"STITCH MANIFEST UNREADABLE — {manifest_path}: {exc}"
    screens = manifest.get("canonical_screens") or []
    retired = manifest.get("retired_screens") or []
    dead: set[str] = set()
    for r in retired:
        for key in ("id", "stitch_id"):
            v = str(r.get(key) or "").strip()
            if v:
                dead.add(v)
    problems: list[str] = []

    both = [str(s.get("id")) for s in screens
            if str(s.get("stitch_id") or "") in dead]
    if both:
        problems.append("a retired screen is still canonical: " + ", ".join(both[:6])
                        + " — one row per surface; adopt the new design onto the surface id "
                          "(`devteam stitch-adopt`) or drop the row (`devteam stitch-retire --yes`)")
    canonical_ids = {str(s.get("id")) for s in screens}
    canonical_stitch = {str(s.get("stitch_id") or s.get("id")) for s in screens}
    dangling = [str(r.get("stitch_id")) for r in retired
                if not str(r.get("replaced_by") or "").strip()
                and not str(r.get("reason") or "").strip()]
    if dangling:
        problems.append("retired with no successor and no reason: " + ", ".join(dangling[:6])
                        + " — pass --replaced-by (what took over) or --why (why it is dead)")
    lost = [f"{r.get('stitch_id')} → {r.get('replaced_by')}" for r in retired
            if str(r.get("replaced_by") or "") and str(r.get("replaced_by")) not in canonical_stitch]
    if lost:
        problems.append("replaced_by is not a canonical screen: " + ", ".join(lost[:4])
                        + " — re-point it at the surface that actually took over")
    dirs = Path(worktree) / "docs" / "stitch" / "screens"
    if dirs.is_dir():
        stale = sorted(d.name for d in dirs.iterdir()
                       if d.is_dir() and d.name in dead and d.name not in canonical_ids)
        if stale:
            problems.append("export directories for dead ids: " + ", ".join(stale[:6])
                            + " — `devteam stitch-retire --yes` drops them")
        orphan = sorted(d.name for d in dirs.iterdir()
                        if d.is_dir() and d.name not in canonical_ids and d.name not in dead)
        if orphan:
            problems.append("export directories with no canonical row: " + ", ".join(orphan[:6])
                            + " — one directory per surface; retire the screen "
                              "(`devteam stitch-retire`) or re-export it (`devteam stitch-export`)")
        missing = sorted(sid for sid in canonical_ids if sid and not (dirs / sid).is_dir())
        if missing:
            problems.append("canonical screens with no export: " + ", ".join(missing[:6])
                            + " — run `devteam stitch-export`")
    ledger = Path(worktree) / "docs" / "stitch" / "RETIRED.md"
    if retired and not ledger.is_file():
        problems.append("retired screens recorded but RETIRED.md is missing — "
                        "re-render it by re-running `devteam stitch-retire --yes`")
    if not retired and ledger.is_file():
        problems.append("RETIRED.md exists with an empty ledger — it is rendered from "
                        "manifest.json; delete it or record the retirement")
    if problems:
        return False, "STITCH LEDGER DISAGREES WITH ITSELF — " + "; ".join(problems)
    return True, (f"{len(screens)} surface(s), {len(retired)} retired, ledger consistent"
                  if retired else f"{len(screens)} surface(s), no retirements")


def verify_all(project: Path, worktree: Path, base: str, log, gradle: bool = True,
               spec: dict | None = None, walks: bool = True) -> tuple[bool, list[str]]:
    """Full gate chain. Returns (passed, failure_texts). Set gradle=False to
    re-run only the diff-scoped checks (used after a rebase). `spec` is the task
    spec, when the caller has it — the dependency gate needs it to know what the
    task intended to add."""
    profile = profile_of(project)
    files = changed_files(worktree, base)
    failures: list[str] = []

    # WHICH COMMITS THESE GATES SPEAK FOR. A diff is verified against `base`; if the
    # delivery ref has gained commits since, the PASS describes a tree users no
    # longer receive (and the queue may be describing work main already has). This
    # is a WARNING, not a gate: the remedy is a rebase + diff-scoped re-run, or a
    # replan, and both are decisions the agent makes with the commits in hand.
    drift = base_drift(project, base, worktree)
    if drift is None:
        log("base: unknown — the delivery ref could not be read; these gates speak only "
            "for the worktree's own base")
    elif drift:
        from .core import commit_summary
        log("base: WARN — main moved past this worktree's base; gates judged an older "
            "tree. Not verified against: " + commit_summary(drift, limit=4)
            + " — rebase the worktree and re-run verify, or replan if the queue is what moved")
    else:
        log("base: ok — the worktree stands on what the delivery ref serves")

    # `walks=False` is `devteam graph` asking the cheap questions before a device
    # is booted; the full chain still runs before release.
    if walks:
        ok, msg = flow_gate(project, worktree, spec, files)
        if not ok:
            log("flow: FAIL — " + msg[:300])
            failures.append(msg)
        else:
            log("flow: " + (msg or "no declared journey touches this diff"))
        ok, msg = core_gate(project, worktree, files)
        if not ok:
            log("core: FAIL — " + msg[:300])
            failures.append(msg)
        else:
            log("core: " + msg)
        # EVERY CLIENT IS OPENED, NOT ONLY THE PHONE (owner approval 2026-12-07).
        ok, msg = platform_gate(project, worktree, spec, files)
        if not ok:
            log("platform walk: FAIL — " + msg[:300])
            failures.append(msg)
        elif msg:
            log("platform walk: " + msg)
    ok, msg = scope_check(profile, files)
    log(f"scope: {msg.replace(chr(10), ' | ')}" if not ok else f"scope ok ({len(files)} files)")
    if not ok:
        failures.append(msg)
        return False, failures

    # EVERY PLATFORM THE DIFF TOUCHES HAS TO BE BUILT BY SOMETHING (2026-11-18).
    # BookSwap's browser client merged while `verify` ran Gradle and nothing else:
    # a shared rule could change, PASS, ship, and leave `web/` on the old copy.
    # The check is diff-scoped on purpose — an ungated directory this diff never
    # opened is `doctor`'s warning, not a refusal of unrelated work.
    from . import platforms
    ok, msg = platforms.diff_gate(worktree, profile, files)
    log("platforms: ok — every unit this diff touches has a gate" if ok
        else "platforms: FAIL — " + msg.splitlines()[0])
    if not ok:
        failures.append(msg)
        return False, failures

    # THE LAW AND THE SURFACE THAT PUBLISHES IT (2026-11-20). `platforms` above
    # asks whether a unit is BUILT. This asks whether the surface a reader opens
    # still OBEYS the product's own clauses — the gap that let a generated site
    # ship copy contradicting P3 and P13 for two days while every gate was green,
    # because the only citations were in the app, the browser client, and a .md.
    # Diff-scoped: a surface this change never opened is doctor's warning.
    from . import law as law_mod
    ok, msg = law_mod.diff_gate(project, worktree, files)
    log("law: ok — a surface this diff opens still cites the clauses it binds" if ok
        else "law: FAIL — " + msg.splitlines()[0])
    if not ok:
        failures.append(msg)
        return False, failures

    # TEAM GENERIC: the team repo must contain zero project references, whichever
    # agent is driving the run. A project-keyed branch sat in team code for a day
    # because doctor was the only check and nobody ran it (2026-10-30).
    from .doctor import _team_generic_check
    generic_bad = [(req, fix) for req, ok, fix in _team_generic_check() if not ok]
    if generic_bad:
        log("team generic: FAIL — " + "; ".join(r for r, _ in generic_bad))
        failures.append("TEAM NOT GENERIC (project-specific code in dev-team): "
                        + "; ".join(f"{r} → {fix}" for r, fix in generic_bad))
        return False, failures
    log("team generic: ok")

    # UX: a run can change how a screen LOOKS or FEELS without any gate noticing.
    # This is a WARNING, never a failure — the gates stay compile/tests — but it
    # names the screens nobody has reacted to since the change, so "we polished it"
    # cannot be claimed without a reaction on record.
    try:
        from . import ux_audit
        stale = ux_audit.stale_for_files(project, files)
        if stale:
            log("ux: " + "; ".join(f"{s['label']} changed ({s['status']}), no audit since"
                                   for s in stale[:4]))
            log("ux: run `devteam ux-audit <project>` — unchanged screens cost nothing")
        unbound = ux_audit.scenes_without_surfaces(project, files)
        if unbound:
            log("ux: " + "; ".join(f"scene {s['scene']} renders {s['file']}, "
                                   "which no declared surface audits" for s in unbound[:4]))
            log("ux: bind it as a project target or drop the scene — a screen no surface "
                "owns can change without any audit noticing")
    except Exception as e:  # a dead check must SAY it is dead, not vanish silently
        log(f"ux: could not check (no audit signal): {e} — "
            "`devteam capabilities <project>` names what is missing")

    # The MOTION half: a changed screen can leave a recorded flow describing an
    # older build. Same deal — a warning that names the flow, never a gate.
    try:
        from . import ux_video
        stale_flows = ux_video.stale_for_files(project, files)
        if stale_flows:
            log("ux video: " + "; ".join(f"{s['id']} predates this change "
                                         f"(surface {s['surface']})"
                                         for s in stale_flows[:4]))
            log("ux video: run `devteam ux-video <project>` — only what moved is re-recorded")
    except Exception as e:
        log(f"ux video: could not check (no flow signal): {e}")

    # The JOURNEY half is information. `flow_gate` above already refused when the
    # change itself had no walk newer than it (owner rule 2026-11-20, narrowed
    # 2026-11-21), so a journey whose last walk predates this diff is NOT a
    # refusal — it is printed so the run says what it did not exercise.
    try:
        from . import ux_flow
        stale_journeys = ux_flow.stale_for_files(project, files)
        if stale_journeys:
            log("ux flow: not walked since this change — " + "; ".join(
                f"{s['id']} ({s['why']})" for s in stale_journeys[:4]))
    except Exception as e:
        log(f"ux flow: could not check (no journey signal): {e}")

    ok, msg = localization_check(worktree, files)
    log("localization: ok" if ok else "localization: FAIL")
    if not ok:
        failures.append(msg)
        return False, failures

    ok, msg = brand_check(worktree, files)
    log("brand: ok (" + msg + ")" if ok else "brand: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # NO UI CODE WITHOUT A DESIGN (owner directive 2026-11-10): find the design
    # the project already owns, or get one created, before a screen is written.
    # Runs on file reads, before the Gradle gates, so a blind screen is refused
    # cheaply and the remedy (consult → record → export) is named.
    ok, msg = design_gate(project, worktree, spec, files, base=base)
    log("design: ok — " + msg if ok else "design: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # ONE LOOK PER APP (owner 2026-12-15): a UI diff is refused for an app whose
    # palette/type is another app's, or whose look the owner judged bad and nobody
    # has re-decided. Approved apps are never touched by this.
    from . import code_tests as _ct, design_direction as _dd
    _ui = any(_ct.is_production_source(f) and not _ct.is_test_path(f)
              and _ct.is_ui_source(f, (worktree / f).read_text(errors="ignore")
                                   if (worktree / f).is_file() else "")
              for f in files)
    from . import design_system as _dsys
    _st = _dsys.stale(project, worktree, files)
    if _st:
        log("design-system: FAIL — " + _st)
        failures.append(_st)
        return False, failures
    ok, msg = _dd.gate(project, _ui, spec, worktree=worktree)
    log("direction: ok — " + msg if ok else "direction: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # TESTS ARE RETIRED (owner policy 2026-11-10, restated for UI tests: "get rid
    # of them completely"). The team no longer writes, requires or runs a test
    # suite: a change is proven by the compile gate and, for a screen, by the
    # ux-flow audit — a vision model walking the journey on a device. `verify`
    # therefore has no test gate and no coverage floor to check. What the gate
    # still reads from test-looking files is only the diff CLASSIFIER used by the
    # design gate (`code_tests.is_ui_source`), which is not a test requirement.

    # Store note: the text a user sees on the listing is a deliverable too, and
    # a repeated one is a defect the code can detect exactly. Runs before the
    # Gradle gates because it costs nothing and its remedy is a one-line edit.
    ok, msg = store_note_check(project, worktree, spec)
    log("store note: ok — " + msg if ok else "store note: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # THE STITCH LEDGER: the screen set is the design spec, so a manifest that
    # disagrees with RETIRED.md (or with its own export directories) is a design
    # defect, not paperwork. Offline and instant — it reads files only.
    ok, msg = stitch_ledger_check(project, worktree)
    log("stitch ledger: ok — " + msg if ok else "stitch ledger: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # Storefront decision: a scene spec that moved without its review/direction
    # being restamped is a listing nobody decided — and the poster pass blocks on
    # it only AFTER the release has shipped.
    ok, msg = storefront_decision_check(worktree, files)
    log("storefront: ok — " + msg if ok else "storefront: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # Storefront LISTING freshness: the PNGs Play uploads are a claim about a
    # build. Refused when THIS diff draws a picture (a screen, the scene copy, a
    # frame, the listing) and does not re-record it — the failure is the diff that
    # changed the code and NOT the pictures, which a gate that only ran when the
    # listing was edited could never see. Cheap: file reads, PNG headers and three
    # git reads; projects that never recorded provenance pass. A diff that draws
    # nothing new does not pay for a re-render, but store-publish reads the same
    # function unconditionally, so a stale picture still cannot reach Play.
    ok, msg = storefront_listing_fresh_check(worktree, files)
    log("storefront listing: ok — " + msg if ok else "storefront listing: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # LISTING TEXT: the words Play shows, against the product that ships. The
    # pictures were gated and the copy was not (owner request 2026-11-15).
    ok, msg = listing_text_check(worktree, files)
    log("listing text: ok — " + msg if ok else "listing text: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # REVAMP CODEBASE REBUILD GATE: a task claiming to be a revamp or rebuild from scratch
    # must genuinely replace the legacy codebase (no test is owed — see revamp_gate).
    ok, msg = revamp_gate(project, worktree, spec, files)
    log("revamp: ok — " + msg if ok else "revamp: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    # THE DEPLOYED BACKEND MUST CARRY THE CHANGE (2026-11-22). rc.2 shipped a
    # deal panel whose feedback routes did not exist on the live service: the
    # walk passed because the screen renders Waiting/Agreed/Done from fields the
    # OLD server already sent. A task that declares what its change needs from
    # the server is now probed against the deployed service — its own OpenAPI
    # document, plus one signed-in read of a real response (`team/backend_probe`).
    from . import backend_probe
    ok, msg = backend_probe.contract(project, spec, worktree)
    log("backend: ok — " + msg if ok else "backend: FAIL — " + msg)
    if not ok:
        failures.append(msg)
        return False, failures

    if not gradle:
        # --skip-gradle still answers the file-level gates it just ran: a refusal
        # collected above is a refusal, not "nothing to report".
        return (not failures), failures

    # COMPILE GATE — one entry per platform the project declares (`verify.tasks`),
    # or the single Gradle task it has always declared (`verify.compile`). A
    # project with a second client names its build here; a project with one is
    # unchanged. See team/platforms.py for why the list is derived, not assumed.
    ok, msg = platforms.run_gates(worktree, profile, log)
    if not ok:
        failures.append(msg)
        return False, failures

    # NO TEST PASS. Tests are retired (owner policy 2026-11-10): the suite is gone
    # from the projects and from this gate. A regression is caught by the compile
    # gate, by the store/design gates, or by the ux-flow audit walking the real
    # journey. `integration_check` stays on disk for a project that still wants a
    # test run, but nothing here calls it.
    # A GATE THAT APPENDS WITHOUT RETURNING STILL FAILS THE RUN. The flow gate
    # collects instead of returning early so compile/tests still produce their
    # evidence in the same pass — but that meant `verify` printed "VERIFY: PASS"
    # with the ux-flow refusal listed underneath it (seen 2026-11-10 on the
    # retire branch, the first run under the new release-audit policy). The
    # verdict is "no collected failure", never "the last gate was happy".
    return (not failures), failures
