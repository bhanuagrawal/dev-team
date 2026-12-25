"""A task that rebuilds an app from scratch: the old code is archived before the new is written,
so old screens cannot survive as wrappers."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from .core import RunLog, now_iso, pipeline_dir


def purge_codebase(project: Path,
                   target_tree: Path | None = None,
                   full_codebase: bool = True,
                   log: RunLog | None = None) -> list[str]:
    """Safely discover and archive legacy application code and tests.

    When an owner requests a revamp, rebuild from scratch, or codebase deletion,
    this mechanically removes the entire legacy application codebase (main Kotlin/Java,
    unit tests, and instrumented tests) into .pipeline/archived_codebase/<timestamp>.

    Prevents developer agents from lazily modifying existing wrappers or keeping
    zombie architectures alive when a ground-up rebuild was ordered.
    Preserves signing keys, keystore.properties, google-services.json, and build setup.
    """
    root = target_tree if (target_tree and target_tree.is_dir()) else project
    archived = []
    timestamp = now_iso().replace(":", "-").replace(".", "-")
    archive_dest = pipeline_dir(project) / "archived_codebase" / timestamp

    # Search for all source directories across the project
    search_dirs: list[Path] = []
    if full_codebase:
        # Full codebase purge: all main code, unit tests, and instrumented tests
        for pattern in ("**/src/main/java", "**/src/main/kotlin",
                        "**/src/test/java", "**/src/test/kotlin",
                        "**/src/androidTest/java", "**/src/androidTest/kotlin"):
            search_dirs.extend(root.glob(pattern))
    else:
        # UI-only legacy purge fallback
        search_dirs.extend(root.glob("app/src/main/java/**/ui"))
        if not search_dirs:
            search_dirs.extend(root.glob("**/ui"))
        for p in ("app/src/androidTest/java", "app/src/androidTest/kotlin", "**/androidTest/**"):
            search_dirs.extend(root.glob(p))

    seen_files: set[Path] = set()
    for s_dir in search_dirs:
        # Don't touch build directories or .pipeline inside the target root
        rel_dir = s_dir.relative_to(root)
        if ".pipeline" in rel_dir.parts or "build" in rel_dir.parts:
            continue
        for src_file in s_dir.glob("**/*"):
            if not src_file.is_file():
                continue
            if src_file in seen_files:
                continue
            seen_files.add(src_file)

            # Only purge code files (.kt, .java)
            if src_file.suffix not in (".kt", ".java"):
                continue

            rel_path = src_file.relative_to(root)

            # If not full codebase, only target UI/screen/component files and UI tests
            if not full_codebase:
                is_theme = any(t in src_file.name.lower() for t in ["theme", "color", "type", "shape"])
                is_ui_screen = any(s in src_file.name.lower() for s in ["screen", "view", "page", "dialog", "component", "card", "bar"])
                is_ui_test = "androidtest" in str(src_file).lower() or "screentest" in src_file.name.lower()
                if is_theme or not (is_ui_screen or is_ui_test):
                    continue

            dest_file = archive_dest / rel_path
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest_file)
            archived.append(str(rel_path))
            try:
                src_file.unlink()
            except OSError:
                pass

    # Clean up empty parent directories
    for s_dir in search_dirs:
        if s_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(s_dir, topdown=False):
                if not dirnames and not filenames:
                    try:
                        os.rmdir(dirpath)
                    except OSError:
                        pass

    if log:
        log(f"~ purged & archived {len(archived)} legacy code files to {archive_dest.relative_to(project)}")
    return archived


# ------------------------------------------------------- a rebuild asked for in words --

def _intent(*texts: str) -> bool:
    """True only when the words ASK for a rebuild, not when they mention one.

    2026-11-08: a P0 bugfix spec whose reason read "since the revamp deleted the
    screen-time code" matched the substring "revamp", so `worktree-start` wiped
    and archived the whole worktree it had just cut. A reference to a past or
    future revamp is narration; only an explicit rebuild phrase is a request.
    """
    blob = " ".join(t for t in texts if t).lower()
    blob = re.sub(r"\b(?:pre|post|non|anti)[- ]revamp\w*", " ", blob)
    blob = re.sub(r"\b(?:before|after|since|previous|last|old|current)\s+(?:the\s+)?revamp\b", " ", blob)
    return any(p in blob for p in _REVAMP_PHRASES)


# Phrases a request to rebuild actually uses. Deliberately narrow: a bare
# "revamp"/"rebuild" anywhere in prose is exactly the false positive above.
_REVAMP_PHRASES = (
    "rebuild from scratch", "rebuild from the ground up", "ground-up rebuild",
    "rebuild the app", "rebuild the ui", "rebuild the codebase", "rebuild this app",
    "revamp the app", "revamp the ui", "revamp this app", "full revamp", "ui revamp",
    "design revamp", "ground-up revamp", "complete redesign", "redesign from scratch",
    "delete the codebase", "delete codebase", "delete the ui", "delete ui",
    "purge the codebase", "purge codebase", "wipe the codebase", "start from scratch",
    "scrap the existing design", "scrap the design",
)

DELETE_WORDS = ("delete the codebase", "delete codebase", "from scratch", "entire codebase",
                "full codebase", "all code", "delete ui", "delete the ui",
                "recreate the ui", "recreate ui", "ui layer")


def purge_when_asked(project: Path, tree: Path, task: dict, log) -> int:
    """Empty the old code out of a task's tree, only when the owner's own words ask for the
    code to be deleted. A look-only redesign called "revamp" once lost its build files here."""
    words = str(task.get("owner_request") or "").lower()
    kind = str(task.get("kind") or task.get("type") or "").lower()
    named = any(k in str(task.get("id") or "").lower() for k in ("revamp", "rebuild", "ground-up"))
    if kind == "bugfix" or not any(k in words for k in DELETE_WORDS) or not (
            named or kind == "revamp" or _intent(str(task.get("label") or "").lower(), words)):
        return 0
    everything = any(k in words for k in ("delete codebase", "delete the codebase", "entire codebase",
                                          "full codebase", "all code"))
    ui_only = not everything and any(k in words for k in ("ui layer", "delete ui", "delete the ui",
                                                          "recreate the ui", "recreate ui"))
    gone = purge_codebase(project, target_tree=tree, full_codebase=not ui_only, log=log)
    log(f"rebuild asked for: {len(gone)} old files archived and removed from the task's tree")
    return len(gone)
