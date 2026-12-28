"""EVERY BUILDABLE UNIT HAS A GATE — the repo's platforms, derived not listed.

Why (2026-11-18, owner directive)
---------------------------------
BookSwap grew a second client and nobody in the pipeline noticed. `web/` is a
React app with its own `package.json`, its own `tsc --noEmit && vite build` and
its own hand-copy of the product's location rule. It merged while `verify` ran
Gradle, CI ran Gradle, and `doctor` asked nothing — so a change to a shared
concept could PASS, ship, and leave the browser on the old rule, silently,
because no gate knew a second client existed.

The remedy is an inventory, not a checklist: a directory that carries a build
file IS a platform, and a platform nothing builds is a refusal. Detection comes
from the tree (`git ls-files`, so ignored directories and dependencies are not
platforms), and the remedy is one profile line — `verify.tasks`.

Two severities, the same split the plan uses for a stale queue:

  * `verify` REFUSES a diff that touches an ungated unit. The failure is the
    change, which is the only moment the gap can hurt.
  * `doctor` WARNS that a unit has no gate, so the gap is visible before a run
    reaches it. It does not block the machine over a directory this diff never
    opened.

A project that declares one Gradle task is unchanged: `verify.compile` is still
one gate, covering the root Gradle unit. A second platform is declared, not
assumed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .core import git, run

#: Directories that never hold a buildable unit of the repository itself:
#: dependencies, build output, machine state, and the pipeline's own worktrees.
SKIP_DIRS = {
    ".git", ".github", ".pipeline", ".gradle", ".kotlin", ".idea", ".vscode",
    "build", "node_modules", "dist", "out", "vendor", "Pods", "target",
    "venv", ".venv", "__pycache__", "coverage", ".next", ".turbo",
}

#: Kind → the file that makes a directory a unit. The kind is the vocabulary of
#: the remedy: each ecosystem is built and tested by a different command.
MARKERS: dict[str, tuple[str, ...]] = {
    "gradle": ("settings.gradle", "settings.gradle.kts"),
    "node": ("package.json",),
    "swift": ("Package.swift",),
    "rust": ("Cargo.toml",),
    "go": ("go.mod",),
    "flutter": ("pubspec.yaml",),
    "python": ("pyproject.toml",),
}

#: Where a kind's own manifest lives, for a message that names the file found.
MANIFEST_OF = {
    "gradle": "settings.gradle(.kts)",
    "node": "package.json",
    "swift": "Package.swift or *.xcodeproj",
    "rust": "Cargo.toml",
    "go": "go.mod",
    "flutter": "pubspec.yaml",
    "python": "pyproject.toml",
}

_MSG_REMEDY = (
    'declare it in profile.json: "verify": {{"tasks": [{{"label": "{label}", '
    '"cmd": "{cmd}", "cwd": "{cwd}"}}]}}'
)


def _tracked(project: Path) -> list[str]:
    """Every tracked path, or a walked tree when this is not a git checkout.

    Tracked-and-only-tracked is the point: `node_modules`, `build/` and a stale
    `.pipeline/worktrees/<id>` copy are all on disk and none of them is a
    platform.
    """
    res = git(["ls-files"], Path(project), timeout=120)
    if res.returncode == 0:
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    out: list[str] = []
    for path in Path(project).rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(project)
        if SKIP_DIRS & set(rel.parts):
            continue
        out.append(str(rel))
    return out


def _suggest_cmd(kind: str) -> str:
    return {
        "node": "npm run build",
        "swift": "xcodebuild -quiet build",
        "rust": "cargo build",
        "go": "go build ./...",
        "flutter": "flutter build apk --debug",
        "python": "python3 -m compileall -q .",
        "gradle": "./gradlew assembleDebug",
    }.get(kind, "true")


def _label(kind: str, directory: str) -> str:
    """A unit's name: its directory when it has one, else its ecosystem."""
    return directory or kind


def units(project: Path) -> list[dict[str, Any]]:
    """Every buildable unit in the tree: `[{label, dir, kind, manifest}]`.

    `dir` is the unit's root relative to the repository ("" for the root), which
    is also the `cwd` a gate must name to cover it.
    """
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for rel in _tracked(project):
        parts = rel.split("/")
        if set(parts[:-1]) & SKIP_DIRS:
            continue
        name = parts[-1]
        # An Xcode project keeps its manifest a level down: `iosApp/iosApp.xcodeproj/...`.
        bundle = next((i for i, part in enumerate(parts)
                       if part.endswith((".xcodeproj", ".xcworkspace"))), None)
        if bundle is not None:
            directory = "/".join(parts[:bundle])
            found.setdefault(("swift", directory), {
                "label": _label("swift", directory), "dir": directory,
                "kind": "swift", "manifest": "/".join(parts[:bundle + 1]),
            })
            continue
        kind = next((k for k, names in MARKERS.items() if name in names), None)
        if kind is None:
            continue
        directory = "/".join(parts[:-1])
        found.setdefault((kind, directory), {
            "label": _label(kind, directory), "dir": directory,
            "kind": kind, "manifest": rel,
        })
    return sorted(found.values(), key=lambda u: (u["dir"], u["kind"]))


def _dir(value: str) -> str:
    """A gate's directory, normalised: '' / '.' / 'web/' all usable."""
    cleaned = value.strip().strip("/")
    return "" if cleaned in ("", ".") else cleaned


def gates(profile: dict) -> list[dict[str, Any]]:
    """The declared gates: `verify.tasks` when present, else the one Gradle task.

    Backwards compatible by contract: a project that never declares a list keeps
    exactly the gate it had (`verify.compile`), and that gate covers the root
    Gradle unit and nothing else.
    """
    cfg = dict(profile.get("verify") or {})
    declared = cfg.get("tasks")
    out: list[dict[str, Any]] = []
    if isinstance(declared, list) and declared:
        for index, item in enumerate(declared):
            if isinstance(item, str):
                out.append({"label": f"task-{index + 1}", "cwd": "", "cmd": item.strip(),
                            "timeout": 900, "gradle": False})
                continue
            if not isinstance(item, dict):
                continue
            cmd = str(item.get("cmd") or "").strip()
            if not cmd:
                continue
            out.append({
                "label": str(item.get("label") or f"task-{index + 1}").strip(),
                "cwd": _dir(str(item.get("cwd") or "")),
                "cmd": cmd,
                "timeout": int(item.get("timeout") or 900),
                "gradle": bool(item.get("gradle")),
            })
        return out
    compile_task = str(cfg.get("compile") or "").strip()
    if compile_task:
        out.append({"label": "gradle", "cwd": "", "cmd": compile_task,
                    "timeout": 900, "gradle": True})
    return out


def _covers(gate: dict[str, Any], unit: dict[str, Any]) -> bool:
    """A gate covers the unit it runs in — one directory, no inheritance.

    Not "an ancestor covers a child": the root Gradle gate would then cover
    `web/`, which is precisely the bug this module exists to report.
    """
    return gate["cwd"] == unit["dir"]


def unit_for(inventory: list[dict[str, Any]], path: str) -> dict[str, Any] | None:
    """The DEEPEST unit a changed file belongs to (None for repo-level files)."""
    best: dict[str, Any] | None = None
    for unit in inventory:
        directory = unit["dir"]
        if directory and not (path == directory or path.startswith(directory + "/")):
            continue
        if best is None or len(directory) > len(best["dir"]):
            best = unit
    return best


def ungated(inventory: list[dict[str, Any]], profile: dict) -> list[dict[str, Any]]:
    """Units nothing builds — a DORMANT platform is exempt: it is kept, not
    worked on, so asking for its gate is asking to build dead code."""
    declared_gates = gates(profile)
    return [u for u in inventory
            if not any(_covers(g, u) for g in declared_gates)
            and unit_state(profile, u) != "dormant"]


def _remedy(unit: dict[str, Any]) -> str:
    return _MSG_REMEDY.format(
        label=unit["label"], cmd=_suggest_cmd(unit["kind"]), cwd=unit["dir"],
    )


def report(project: Path, profile: dict) -> dict[str, Any]:
    inventory = units(project)
    missing = ungated(inventory, profile)
    return {"units": inventory, "gates": gates(profile), "ungated": missing}


def diff_gate(worktree: Path, profile: dict, files: list[str]) -> tuple[bool, str]:
    """Refuse a diff that opens a platform nothing builds.

    The failure names the unit and the exact profile line, because the remedy is
    a declaration, not a code change. Detection runs on the WORKTREE: a task
    that introduces a unit is the task that must gate it.
    """
    inventory = units(worktree)
    declared = gates(profile)
    touched: dict[str, dict[str, Any]] = {}
    for path in files:
        unit = unit_for(inventory, path)
        if unit is None:
            continue
        if any(_covers(g, unit) for g in declared):
            continue
        if unit_state(profile, unit) == "dormant":
            continue  # declared dormant: allowed, and `platform_note` says so
        touched[unit["label"]] = unit
    if not touched:
        return True, ""
    lines = [
        "A PLATFORM CHANGED WITH NO GATE: " + ", ".join(sorted(touched)) +
        " — this diff edits a buildable unit that `verify` never builds, so the "
        "change cannot be proven on that platform."
    ]
    for label in sorted(touched):
        unit = touched[label]
        lines.append(f"  {unit['manifest']} is a {unit['kind']} unit; "
                     f"{_remedy(unit)}")
    return False, "\n".join(lines)


def run_gates(worktree: Path, profile: dict, log) -> tuple[bool, str]:
    """Run every declared gate. The first failure stops the chain, with output.
    Then the store-picture scene test, which no main-source task compiles."""
    declared = gates(profile)
    if not declared:
        return True, "no verify gate declared"
    for gate in declared:
        cwd = Path(worktree) / gate["cwd"] if gate["cwd"] else Path(worktree)
        if not cwd.is_dir():
            return False, (f"verify gate '{gate['label']}' names cwd '{gate['cwd']}', "
                           "which does not exist in this worktree")
        if gate["gradle"]:
            # The Gradle runner owns the JDK env, the wrapper download and the
            # renamed-task fallback; a second implementation would drift.
            from .verify import gradle_task
            ok, message = gradle_task(Path(worktree), gate["cmd"], gate["timeout"], log)
        else:
            log(f"~ {gate['label']}: {gate['cmd']} (cwd {gate['cwd'] or '.'})")
            result = run(["/bin/sh", "-c", gate["cmd"]], cwd, timeout=gate["timeout"])
            ok = result.returncode == 0
            message = "" if ok else (
                f"{gate['label']} FAILED: {gate['cmd']}\n"
                + (result.stdout + result.stderr)[-4000:]
            )
            log(f"  ok: {gate['cmd']}" if ok else f"  FAIL: {gate['cmd']}")
        if not ok:
            return False, message
    return scene_test_gate(Path(worktree), declared, log)


SCENE_TEST = "StorefrontScreenshotsTest.kt"


def scene_test_gate(worktree: Path, declared: list[dict[str, Any]], log) -> tuple[bool, str]:
    """The store pictures and the screen audit are drawn by a test source, so a
    changed signature broke them with every gate green (2026-12-29). Compile the
    unit test sources of each module that has that scene test, as the render will:
    a generated file is first written again from its spec, or a repair made only
    in the Kotlin would be overwritten by the next render."""
    found = [p for p in worktree.rglob(SCENE_TEST)
             if not SKIP_DIRS & set(p.relative_to(worktree).parts[:-1])]
    if not found:
        return True, ""
    from . import storefront_preview as sp
    from .verify import gradle_task

    spec_file = worktree / sp.SPEC_REL
    if spec_file.is_file():
        try:
            spec = json.loads(spec_file.read_text())
            target = sp.write_harness(worktree, spec, dry_run=True)
            if target in found and f"GENERATED by {sp.MARKER}" in target.read_text(errors="replace"):
                sp.write_harness(worktree, spec)
        except (Exception, SystemExit) as exc:
            return False, f"{SCENE_TEST} cannot be generated from {sp.SPEC_REL}: {exc}"
    # The variant every other gate builds (a flavoured app has no plain Debug).
    flavor = next((m.group(1) for g in declared
                   if (m := re.search(r"compile([A-Z]\w*?)Debug", g["cmd"]))), "")
    for test in found:
        parts = test.relative_to(worktree).parts
        if "src" not in parts:
            continue
        module = parts[:parts.index("src")]
        # The Gradle build the module belongs to: the nearest settings file.
        root = next((d for d in test.parents if d.is_relative_to(worktree)
                     and any(d.glob("settings.gradle*"))), worktree)
        name = ":".join(("", *(worktree.joinpath(*module).relative_to(root).parts),
                         f"compile{flavor}DebugUnitTestSources"))
        ok, message = gradle_task(root, name, 900, log)
        if not ok:
            return False, (f"{message}\n{SCENE_TEST} must compile: the store pictures and the "
                           f"screen audit are drawn by it. A generated one is written from "
                           f"{sp.SPEC_REL}, so repair the scene there.")
    return True, ""


# ---------------------------------------------------------------------------
# PLATFORM STATES — what each unit IS to the product (owner approval 2026-12-07)
# ---------------------------------------------------------------------------
#
# The inventory above says which directories CAN be built. It cannot say which
# of them reach a user: ZenList and PdfKit carry a KMP `iosApp/` nobody ships,
# a launcher app carries a node tool that renders store art, and BookSwap ships
# a browser client beside its phone app. Treating every unit as a client would
# block two apps over dead code and ask a script to be walked; treating none of
# them as one is how BookSwap's web drifted ~265 commits behind the phone.
#
# So each unit is DECLARED, by the verb that owns the declaration
# (`devteam platform`), in `profile.json → platforms`:
#
#   shipping  reaches users. Built, walked before release, in the parity grid.
#   building  being made, not public. Built and walked; parity gaps are shown,
#             never queued.
#   dormant   kept, not worked on. No gate, no walk, no parity — a diff that
#             touches it is allowed and said.
#   tool      a helper of the repo, not a client. Built when changed, never
#             walked, never in the grid.
#
# A platform cannot be `shipping` unless the team owns a walk driver for its
# kind: nothing ships that nothing has opened (law 5).

STATES = ("shipping", "building", "dormant", "tool")
CLIENT_STATES = ("shipping", "building")

#: kind → the walk driver that opens it. A kind with none cannot ship.
WALK_DRIVERS = {"gradle": "emulator", "node": "browser"}

#: kind → the name a unit is offered under when first declared.
_DEFAULT_NAME = {"gradle": "android", "node": "web", "swift": "ios",
                 "flutter": "flutter", "rust": "rust", "go": "go",
                 "python": "python"}

_ROOT_ANDROID = {"state": "shipping", "dir": "", "kind": "gradle", "binding": ""}


def is_declared(profile: dict) -> bool:
    raw = profile.get("platforms")
    return isinstance(raw, dict) and bool(raw)


def declared(profile: dict) -> dict[str, dict[str, Any]]:
    """`{name: {state, dir, kind, binding}}` — the profile's platform map.

    A project that never declared one is read as what it always was: one
    Android app at the root, shipping. That default IS the migration contract —
    a single-platform app sees no new gate.
    """
    if not is_declared(profile):
        return {"android": dict(_ROOT_ANDROID)}
    out: dict[str, dict[str, Any]] = {}
    for name, value in profile["platforms"].items():
        if isinstance(value, str):
            value = {"state": value}
        if not isinstance(value, dict):
            continue
        state = str(value.get("state") or "").strip().lower()
        if state not in STATES:
            continue
        directory = _dir(str(value.get("dir") or ""))
        out[str(name)] = {
            "state": state,
            "dir": directory,
            "kind": str(value.get("kind") or ("gradle" if not directory else "")),
            "binding": str(value.get("binding") or ""),
        }
    return out or {"android": dict(_ROOT_ANDROID)}


def clients(profile: dict, states: tuple[str, ...] = CLIENT_STATES) -> dict[str, dict[str, Any]]:
    """The platforms a user can (or soon will) open, by state."""
    return {n: p for n, p in declared(profile).items() if p["state"] in states}


def platform_for(profile: dict, path: str) -> str | None:
    """The DEEPEST declared platform whose directory holds `path`.

    The root platform (dir "") owns every file no deeper platform claims — the
    same rule `unit_for` applies to build units.
    """
    best_name, best_dir = None, None
    for name, plat in declared(profile).items():
        directory = plat["dir"]
        if directory and not (path == directory or path.startswith(directory + "/")):
            continue
        if best_dir is None or len(directory) > len(best_dir):
            best_name, best_dir = name, directory
    return best_name


def files_by_platform(profile: dict, files: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path in files:
        name = platform_for(profile, path)
        if name:
            out.setdefault(name, []).append(path)
    return out


def owned_by(profile: dict, name: str, path: str) -> bool:
    """Does `path` belong to platform `name` (and not to a deeper one)?"""
    return platform_for(profile, path) == name


def driver_for(plat: dict[str, Any]) -> str | None:
    return WALK_DRIVERS.get(str(plat.get("kind") or ""))


def unit_state(profile: dict, unit: dict[str, Any]) -> str | None:
    """The declared state of a build unit, or None when no platform names it."""
    if not is_declared(profile):
        return None
    for plat in declared(profile).values():
        if plat["dir"] == unit["dir"]:
            return plat["state"]
    return None


def undeclared_units(project: Path, profile: dict) -> list[dict[str, Any]]:
    """Build units the platform map does not name — each needs one decision.

    Asked only once a map exists: before that the implicit single-Android
    default stands. An included Gradle build of the root app (`build-logic/`) is
    part of the app, not a platform.
    """
    if not is_declared(profile):
        return []
    inventory = units(project)
    dirs = {p["dir"] for p in declared(profile).values()}
    root_gradle = any(u["kind"] == "gradle" and u["dir"] == "" for u in inventory)
    return [u for u in inventory if u["dir"] not in dirs
            and not (u["kind"] == "gradle" and u["dir"] and root_gradle)]


def suggest(project: Path, profile: dict) -> dict[str, dict[str, Any]]:
    """A first platform map for an app, from its tree — a suggestion, not a fact.

    The root Gradle unit ships (every managed app is on Play). A nested Gradle
    build is part of it. An Xcode project is dormant: no app ships iOS today,
    and the team has no driver to walk one. A unit under `tools/` or `scripts/`
    is a tool. Any other node unit is a web client offered as `building` —
    `shipping` is a claim the owner makes, never a default.
    """
    inventory = units(project)
    out: dict[str, dict[str, Any]] = (
        {n: dict(p) for n, p in declared(profile).items()} if is_declared(profile) else {})
    taken = {p["dir"] for p in out.values()}
    root_gradle = any(u["kind"] == "gradle" and u["dir"] == "" for u in inventory)
    for unit in inventory:
        kind, directory = unit["kind"], unit["dir"]
        if directory in taken:
            continue
        if kind == "gradle" and directory and root_gradle:
            continue
        if directory.split("/")[0] in ("tools", "scripts"):
            state, name = "tool", directory.replace("/", "-")
        elif kind == "gradle" and not directory:
            state, name = "shipping", "android"
        elif kind == "node":
            state, name = "building", _DEFAULT_NAME["node"]
        else:
            state, name = "dormant", _DEFAULT_NAME.get(kind, kind)
        base = name
        while name in out:
            name = f"{base}-{directory.replace('/', '-') or 'root'}"
        out[name] = {"state": state, "dir": directory, "kind": kind, "binding": ""}
        taken.add(directory)
    return out or {"android": dict(_ROOT_ANDROID)}


def set_platform(profile: dict, name: str, state: str, *, directory: str | None = None,
                 kind: str | None = None, binding: str | None = None) -> tuple[bool, str]:
    """Declare one platform in `profile` (mutated). Returns (ok, message).

    The caller saves the profile and records who asked. Refuses `shipping` for a
    kind nothing can walk, and a directory another platform already owns.
    """
    state = (state or "").strip().lower()
    if state not in STATES:
        return False, f"state must be one of {', '.join(STATES)} (got {state!r})"
    current = {n: dict(p) for n, p in declared(profile).items()}
    plat = dict(current.get(name) or {"state": state, "dir": "", "kind": "", "binding": ""})
    if directory is not None:
        plat["dir"] = _dir(directory)
    if kind:
        plat["kind"] = kind
    if binding is not None:
        plat["binding"] = binding
    if not plat.get("kind") and not plat["dir"]:
        plat["kind"] = "gradle"
    for other, op in current.items():
        if other != name and op["dir"] == plat["dir"]:
            return False, (f"'{plat['dir'] or '(root)'}' is already the platform "
                           f"'{other}' — change that one instead")
    if state == "shipping" and not driver_for(plat):
        return False, (f"'{name}' ({plat.get('kind') or 'unknown kind'}) cannot ship: the "
                       "team has no walk driver for it, and nothing ships that nothing "
                       "has opened (law 5). Drivers exist for: "
                       f"{', '.join(f'{k} ({v})' for k, v in sorted(WALK_DRIVERS.items()))}. "
                       "Declare it `building` or `dormant` until one does.")
    plat["state"] = state
    current[name] = plat
    # Keep what the verb does not own (a custom `serve` command, a note).
    raw = profile.get("platforms") if is_declared(profile) else {}
    profile["platforms"] = {
        n: {**(raw.get(n) if isinstance(raw.get(n), dict) else {}), **p}
        for n, p in current.items()
    }
    return True, (f"{name}: {state} (dir {plat['dir'] or '.'}, kind {plat['kind'] or '?'}"
                  + (f", law binding {plat['binding']}" if plat.get("binding") else "") + ")")
