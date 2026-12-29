"""Emulator lifecycle — the deterministic half of "if you start it, stop it".

The rule itself is prose an agent reads (the android-cli skill). This module is
what makes the rule hold when the agent forgets: a run records which emulators
were ALREADY alive before it started, and the run end stops anything that
appeared since.

The baseline is not ceremony. A leaked emulator and an emulator the owner
opened on purpose are indistinguishable from `adb devices` alone — stopping by
"whatever is running" would kill the owner's session. Comparing against a
start-of-run snapshot is the only thing that tells them apart.

Behaviour on a leak is WARN-ONLY (owner decision): the orphan is stopped and
named in the run log, the run still succeeds. Teardown is hygiene, not a gate.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .core import pipeline_dir

# adb is looked up on PATH first (Android Studio ships it into PATH on macOS via
# the SDK); the conventional SDK location is the fallback.
ADB = shutil.which("adb") or str(Path.home() / "Library/Android/sdk/platform-tools/adb")
_SERIAL_RE = re.compile(r"^(emulator-\d+)\s")
_TIMEOUT = 30

# One device, one pass at a time. Two apps' runs once shared an emulator: each opened its
# app over the other's and one stopped the device mid-walk (2026-12-26). The lock is
# the kernel's, so a pass that dies gives the device back by itself.
DEVICE_LOCK = Path.home() / ".cache/devteam/device.lock"
_WAIT_S = 1200  # under the graph's 2400 s walk limit, so a wait ends with a reason
_held = None


def _try_device() -> bool:
    global _held
    if _held is not None:
        return True
    DEVICE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    f = DEVICE_LOCK.open("a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    _held = f
    return True


def claim_device(log=None, wait_s: int = _WAIT_S) -> None:
    """Wait until no other pass is using the device, then hold it for this process."""
    deadline, said = time.monotonic() + wait_s, False
    while not _try_device():
        if time.monotonic() >= deadline:
            raise SystemExit(f"the device is still in use by another run after {wait_s}s "
                             "— run this again when that run is done")
        if log and not said:
            log("~ device: another run is using it — waiting for it to finish")
            said = True
        time.sleep(3.0)


def release_device() -> None:
    global _held
    if _held is not None:
        _held.close()
        _held = None


def adb_available() -> bool:
    return bool(shutil.which("adb")) or Path(ADB).exists()


def _adb(args: list[str], timeout: int = _TIMEOUT) -> subprocess.CompletedProcess | None:
    """Never raises: an absent or wedged adb is not a pipeline failure."""
    try:
        return subprocess.run([ADB, *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def running() -> list[dict]:
    """Booted emulators as [{"serial": ..., "avd": ...}]. Empty list when adb
    is missing — callers must treat "no data" as "nothing to do", not as an
    error (an agent-only machine still runs the pipeline)."""
    r = _adb(["devices"])
    if r is None or r.returncode != 0:
        return []
    found: list[dict] = []
    for line in r.stdout.splitlines():
        m = _SERIAL_RE.match(line.strip())
        if not m:
            continue
        serial = m.group(1)
        avd = ""
        name = _adb(["-s", serial, "emu", "avd", "name"], timeout=15)
        if name is not None and name.stdout.strip():
            avd = name.stdout.strip().splitlines()[0].strip()
        found.append({"serial": serial, "avd": avd})
    return found


def _label(entry: dict) -> str:
    return f"{entry['avd']} ({entry['serial']})" if entry.get("avd") else entry["serial"]


def _emulator_process_alive() -> bool | None:
    """True/False from the PROCESS TABLE, or None when we cannot tell.

    Deliberately not adb: `running()` sees only BOOTED devices, so a crashed or
    half-exited emulator is invisible there while still holding the AVD lock
    (2026-10-25 — the next boot died with `FATAL | Running multiple emulators
    with the same AVD`). None means "no pgrep on this machine": callers must read
    that as "assume alive" and change nothing, because unlinking a live
    emulator's lock is worse than a failed boot."""
    pg = shutil.which("pgrep")
    if not pg:
        return None
    try:
        r = subprocess.run([pg, "-f", "qemu-system|/emulator/emulator"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        return True
    if r.returncode == 1:
        return False
    return None


def clear_stale_locks(avd: str, log=None) -> list[str]:
    """Remove leftover `*.lock` files for `avd`, but ONLY when no emulator
    process is alive.

    A boot that is about to start is exactly when this is safe and useful: the
    caller has already established nothing is booted, so a lock file can only be
    debris from a dead instance. Guarded on the process table (not adb) and
    skipped entirely when liveness cannot be determined."""
    if _emulator_process_alive() is not False:
        return []
    d = Path.home() / ".android" / "avd" / f"{avd}.avd"
    if not d.is_dir():
        return []
    cleared: list[str] = []
    for f in sorted(d.glob("*.lock")):
        try:
            f.unlink()
            cleared.append(f.name)
        except OSError:
            pass
    if cleared and log:
        log(f"~ emulator: cleared stale lock(s) left by a dead emulator: "
            f"{', '.join(cleared)}")
    return cleared


def emulator_bin() -> str:
    return (shutil.which("emulator")
            or str(Path.home() / "Library/Android/sdk/emulator/emulator"))


def avds() -> list[str]:
    """Installed AVD names, or [] when the emulator binary is absent."""
    try:
        r = subprocess.run([emulator_bin(), "-list-avds"], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]


def booted(serial: str, timeout: int = 240) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = _adb(["-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=15)
        if r is not None and (r.stdout or "").strip() == "1":
            return True
        time.sleep(2.0)
    return False


def trust_state(serial: str) -> str:
    """What adb says about this serial: 'device', 'unauthorized', 'offline' or ''.

    A listed-but-untrusted emulator is the failure that made a whole pass look
    like an app crash (2026-11-09): `adb devices` reported it, `running()` handed
    it back as usable, every install and launch failed with `device
    unauthorized`, and the audit said "the app never came to the front". A device
    adb cannot talk to is not a device, so the state is read, not assumed."""
    r = _adb(["devices"])
    if r is None or r.returncode != 0:
        return ""
    for line in (r.stdout or "").splitlines():
        m = _SERIAL_RE.match(line.strip())
        if m and m.group(1) == serial:
            rest = line.strip()[len(serial):].strip()
            return rest.split()[0] if rest else ""
    return ""


def screen_blocker(serial: str) -> str:
    """Why a person could not see the app right now: '' or "asleep"/"locked".

    No answer from adb is '': nothing is claimed that was not read."""
    def dump(service: str) -> str:
        r = _adb(["-s", serial, "shell", "dumpsys", service], timeout=60)
        return r.stdout if r is not None and isinstance(r.stdout, str) else ""

    if re.search(r"mWakefulness=(Asleep|Dozing|Dreaming)", dump("power")):
        return "asleep"
    window = dump("window")
    locked = re.search(r"(isKeyguardShowing|mKeyguardShowing|mDreamingLockscreen"
                       r"|mShowingLockscreen)=true", window)
    # An app drawn over the lock screen (an alarm, a call) is still on view.
    if not locked or "mKeyguardOccluded=true" in window:
        return ""
    return "locked with a PIN or pattern" if re.search(r"\bsecure=true", window) else "locked"


def unblock_screen(serial: str, tries: int = 4) -> str:
    """Wake the device and dismiss a keyguard that has no PIN. Returns '' when the
    screen is usable, else a sentence that blames the device, not the app. A PIN is
    somebody else's: it is never entered or cleared."""
    blocker = screen_blocker(serial)
    for attempt in range(tries):
        if not blocker:
            return ""
        _adb(["-s", serial, "shell", "input", "keyevent", "224"])  # WAKEUP
        _adb(["-s", serial, "shell", "wm", "dismiss-keyguard"])
        if attempt:
            _adb(["-s", serial, "shell", "input", "keyevent", "82"])  # MENU
        time.sleep(1.0)
        blocker = screen_blocker(serial)
    if not blocker:
        return ""
    return (f"the screen of {serial} is {blocker}, so nothing of the app can be seen — "
            "this is the device's state, not the app's. Another session may be using "
            "it: free or unlock it, then walk again")


def camera_poster() -> str:
    """The image this pass puts on the emulator's virtual-scene wall, if any.

    `DEVTEAM_CAMERA_POSTER` (or `ux-flow --camera-poster <file>`) answers the
    question an emulator cannot: a phone-only camera feature is untestable on a
    device that has no shelf in front of it. The emulator's own virtual scene
    renders a real photograph onto its poster wall, so CameraX captures a frame
    of actual book spines — the app's camera path is exercised for real, and no
    debug seam or gallery picker is added to the product to make a test pass.
    """
    raw = (os.environ.get("DEVTEAM_CAMERA_POSTER") or "").strip()
    if not raw:
        return ""
    path = Path(raw).expanduser().resolve()
    return str(path) if path.is_file() else ""


def _camera_args(log=None) -> list[str]:
    poster = camera_poster()
    if not poster:
        return []
    if log:
        log(f"~ emulator: virtual-scene camera, wall poster = {poster}")
    return ["-camera-back", "virtualscene", "-virtualscene-poster", f"wall={poster}"]


POSTER_MACRO_S = 15  # the walk plays in real time and reports no end


def _aim_at_poster(serial: str, log=None) -> None:
    """Walk the virtual-scene camera to where the wall poster can be seen.

    It boots facing the living room with the poster out of frame, so a shelf
    walk photographed furniture and the app looked broken (2026-12-24). The
    SDK's own `Walk_to_image_room` macro moves it; the pose then survives app
    restarts. Played only on a boot of ours: the moves are relative.
    """
    if not camera_poster():
        return
    macro = (Path(emulator_bin()).resolve().parent
             / "resources" / "macros" / "Walk_to_image_room")
    r = (_adb(["-s", serial, "emu", "automation", "play", str(macro)])
         if macro.is_file() else None)
    if r is None or r.returncode != 0 or "KO" in (r.stdout or ""):
        if log:
            log(f"~ emulator: camera NOT moved to the poster ({macro}) — "
                f"a photo walk will not see it")
        return
    time.sleep(POSTER_MACRO_S)
    if log:
        log("~ emulator: camera moved to the wall poster")


def _boot(name: str, log=None, wipe: bool = False, timeout: int = 240) -> str:
    """Start `name` headless and return its serial once boot completes."""
    if not adb_available():
        raise SystemExit("adb is not available — install Android platform-tools")
    clear_stale_locks(name, log)
    if log:
        log(f"~ emulator: starting {name} (headless)"
            + (", wiping its data image" if wipe else ""))
    args = [emulator_bin(), "-avd", name, "-no-window", "-no-audio",
            "-no-boot-anim", "-no-snapshot-save", "-gpu", "swiftshader_indirect",
            "-netdelay", "none", "-netspeed", "full"]
    args += _camera_args(log)
    if wipe:
        args += ["-no-snapshot-load", "-wipe-data"]
    before = {e["serial"] for e in running()}  # somebody else's are not ours
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        new = [e for e in running()
               if e["serial"] not in before and e["avd"] in (name, "")]
        if new:
            serial = new[0]["serial"]
            if booted(serial, timeout=max(10, int(deadline - time.monotonic()))):
                if log:
                    log(f"~ emulator: {name} booted as {serial}")
                _aim_at_poster(serial, log)
                return serial
            if not wipe and trust_state(serial) == "unauthorized":
                return recover_untrusted(new[0], name=name, log=log, timeout=timeout)
            break
        if proc.poll() is not None:
            break
        time.sleep(2.0)
    proc.terminate()  # ours, and no use: do not leave it behind
    raise SystemExit(f"emulator {name} did not boot within {timeout}s")


def recover_untrusted(entry: dict, name: str = "", log=None,
                      timeout: int = 240) -> str:
    """A headless emulator adb does not trust cannot be repaired by hand.

    The guest keeps its own `/data/misc/adb/adb_keys`, seeded from this host's
    key when the data image was created. When the host key changed (or the image
    predates it) the guest answers `unauthorized`, and the only fix is the
    "Allow USB debugging" dialog — which a `-no-window` boot cannot show. The
    deterministic repair is a fresh data image, which re-seeds the key: the AVD
    is a disposable test device, so its data is not a record of anything. Both
    the wipe and its reason are logged, never silent."""
    serial = entry["serial"]
    avd = (name or entry.get("avd") or "").strip()
    if not avd:
        installed = avds()
        if not installed:
            raise SystemExit("no AVD installed — create one (`android emulator create`)")
        avd = installed[0]
    if log:
        log(f"~ emulator: {_label(entry)} is {trust_state(serial) or 'unusable'} — adb "
            f"cannot drive it and a headless pass cannot tap 'Allow'; wiping "
            f"{avd}'s data image so the guest re-seeds adb_keys from this host")
    stop(serial)
    return _boot(avd, log=log, wipe=True, timeout=timeout)


def _is_phone(avd: str) -> bool:
    try:
        config = (Path.home() / ".android/avd" / f"{avd}.avd" / "config.ini").read_text()
    except OSError:
        return True
    return not re.search(r"tag\.id\s*=.*(wear|tv|automotive|xr|glasses|desktop)", config)


def _idle_avd(live: list[dict], wanted: str) -> str:
    """An AVD no running emulator holds, or ''. An emulator that will not say its
    name could be holding any of them, so then there is none to be sure of."""
    busy = {e.get("avd") or "" for e in live}
    if "" in busy:
        return ""
    names = [wanted] if wanted else [a for a in avds() if _is_phone(a)]
    return next((a for a in names if a not in busy), "")


def ensure_device(avd: str | None = None, log=None, timeout: int = 240) -> tuple[str, bool]:
    """A booted emulator — one this call starts, else one already running.

    What is already running may be another session's (2026-12-29: it set a PIN and
    turned the screen off under a walk), so an idle AVD is booted beside it first.

    Returns `(serial, started_by_us)`. The caller MUST stop it when the second
    value is True: an emulator the agent started is the agent's to tear down, and
    a pre-existing one is never touched (the owner may have it open on purpose).
    """
    live = running()
    own = _idle_avd(live, (avd or "").strip()) if live else ""
    if own:
        if log:
            log(f"~ emulator: {', '.join(map(_label, live))} is already running and may "
                f"be in use — starting {own} for this pass")
        try:
            return _boot(own, log=log, timeout=timeout), True
        except SystemExit as exc:
            if log:
                log(f"~ emulator: {exc} — falling back to the running one")
    if live:
        if camera_poster() and log:
            log("~ emulator: already running — the camera poster applies only at "
                "boot, so a photo walk may not see it")
        entry = live[0]
        state = trust_state(entry["serial"])
        if state == "offline":
            # A boot in progress answers `offline`; that is normal for a minute
            # and must never be "repaired" by wiping a device someone just
            # started. Wait it out, then judge from the state it settles into.
            deadline = time.monotonic() + min(90, timeout)
            while state == "offline" and time.monotonic() < deadline:
                time.sleep(3.0)
                state = trust_state(entry["serial"])
            if state == "device" and booted(entry["serial"], timeout=60):
                if log:
                    log(f"~ emulator: reusing {_label(entry)}")
                return entry["serial"], False
        if state == "device":
            if log:
                log(f"~ emulator: reusing {_label(entry)}")
            return entry["serial"], False
        # Listed but not drivable: an untrusted headless emulator answers every
        # adb command with `device unauthorized`, which surfaces downstream as
        # "the app never came to the front" — a lie about the app. Repair the
        # device instead of handing the next step a device that cannot work.
        # It is not repaired here: that takes a stop and a wipe, and this call did
        # not start it (`_boot` repairs the ones it does start).
        if log:
            log(f"~ emulator: {_label(entry)} is {state or 'unusable'} — not touching "
                f"a device adb does not trust")
        raise SystemExit(
            f"emulator {_label(entry)} is {state or 'unusable'} — adb cannot drive it. "
            f"Stop it (`android emulator stop {entry.get('avd') or '<avd>'}`) or pass "
            f"--avd to boot another.")
    name = (avd or "").strip()
    if not name:
        installed = avds()
        if not installed:
            raise SystemExit("no AVD installed — create one (`android emulator create`) "
                             "or pass --avd <name>")
        name = installed[0]
    return _boot(name, log=log, timeout=timeout), True


def baseline_path(project: Path) -> Path:
    return pipeline_dir(project) / "emulators.baseline.json"


def record_baseline(project: Path, log=None, reset: bool = False) -> list[dict]:
    """Call at RUN START. First snapshot wins: a later call inside the same run
    must not adopt the run's own emulator as 'pre-existing'. Pass reset=True at
    a genuine run entry point (the nightly, a graph run) so a stale baseline
    from an earlier run cannot shield an orphan forever."""
    p = baseline_path(project)
    if p.exists() and not reset:
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError:
            pass  # corrupt baseline must never block a run — re-record instead
    live = running()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(live, indent=2) + "\n")
    if log:
        names = ", ".join(_label(e) for e in live) or "none"
        log(f"emulator baseline recorded: {names}")
    return live


def stop(serial: str, wait_s: int = 20) -> bool:
    """Stop one emulator by serial and WAIT for it to actually leave adb.

    `adb emu kill` is asynchronous: it returns 0 while the device is still
    listed for several seconds (observed live). Reporting success off the exit
    code alone would be an unverifiable claim, and a second check in the same
    run would re-flag the same orphan. `adb emu kill` is used over
    `android emulator stop` because the serial is already known.
    """
    r = _adb(["-s", serial, "emu", "kill"])
    if r is None or r.returncode != 0:
        return False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not any(e["serial"] == serial for e in running()):
            return True
        time.sleep(1.0)
    return False


def leak_check(project: Path, log=None, stop_leaked: bool = True) -> tuple[bool, str]:
    """Call at RUN END. Returns (clean, message) and emits the message through
    `log` when one is given (every caller records the verdict, not just the
    human-facing CLI).

    Orphans = running now minus the start-of-run baseline. Each orphan is
    stopped (when stop_leaked) and named. The baseline file is left in place so
    a second check inside the same run still knows what was pre-existing —
    the next run's reset=True overwrites it.
    """
    mine = _held is not None
    if not _try_device():
        # What is running belongs to the run that holds the device.
        clean, msg = True, "emulator: in use by another run — nothing stopped"
    else:
        try:
            clean, msg = _leak_verdict(project, stop_leaked)
        finally:
            if not mine:
                release_device()
    if log:
        log(msg)
    return clean, msg


def _leak_verdict(project: Path, stop_leaked: bool) -> tuple[bool, str]:
    p = baseline_path(project)
    if not p.exists():
        return True, "emulator: no baseline for this run — nothing to check"
    try:
        baseline = {e["serial"] for e in json.loads(p.read_text())}
    except (json.JSONDecodeError, KeyError, TypeError):
        return True, "emulator: baseline unreadable — nothing to check"

    orphans = [e for e in running() if e["serial"] not in baseline]
    if not orphans:
        return True, "emulator: none leaked"

    stopped, kept = [], []
    for e in orphans:
        if stop_leaked and stop(e["serial"]):
            stopped.append(_label(e))
        else:
            kept.append(_label(e))
    parts = []
    if stopped:
        parts.append("stopped leaked emulator(s): " + ", ".join(stopped))
    if kept:
        parts.append("STILL RUNNING (stop manually): " + ", ".join(kept))
    return False, "emulator: " + "; ".join(parts)


def require_device(avd: str | None = None, log=None, purpose: str = "this pass"
                   ) -> tuple[str, bool]:
    """A device, or a failure that says why — never a silent downgrade.

    UX evidence is only evidence if it came off a device: a render of a composable
    proves the code compiles a picture, not that the screen works with a keyboard,
    insets, a real network and a real navigation stack. So `ux-audit`, `ux-video`
    and `ux-flow` REQUIRE an emulator or a connected device, and this is the one
    place that decides it.

    Integration tests are the opposite: they must run OFF a device (JVM /
    Robolectric), because a gate that needs a boot is a gate that fails for
    infrastructure reasons (owner policy 2026-11-08).

    Returns (serial, started_by_us). The caller MUST stop it when the second value
    is True; a device this call did not start is never touched. It MUST also call
    `release_device()` when done: until then other runs wait for the device.
    """
    claim_device(log)
    try:
        serial, started = ensure_device(avd=avd, log=log)
    except BaseException:
        release_device()
        raise
    if log:
        kind = "connected device" if not serial.startswith("emulator-") else "emulator"
        log(f"~ device: {purpose} runs on {kind} {serial}"
            + (" (started by this pass)" if started else " (already running)"))
    return serial, started
