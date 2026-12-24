"""What an app is connected to, measured in one place: `devteam connections <app>`.

BookSwap (2026-11-07) was reported finished on its first day with a no-op analytics
tracker: Google Analytics existed and received nothing for 11 days. Its Play reviews
were never read at all, because one line of its profile was missing while the same
key served four other apps. So a connection counts when code can see it, not when a
report says so, and a missing one names who can make it: the team or a browser.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .core import git, load_json, pipeline_dir, profile_of, save_json

PLAY_KEY = Path.home() / ".config/devteam/play-service-account.json"
# Same key, same package: once the app is on Play nothing but the line is missing.
PLAY_READS = {"play_listing": "Play listing", "play_vitals": "crash and freeze rates",
              "play_reviews": "Play reviews"}


def package(project: Path, profile: dict) -> str:
    ci, conns = profile.get("ci") or {}, profile.get("connections") or {}
    found = ci.get("package_name") or (conns.get("play_store") or {}).get("package_name")
    if not found:
        found = next((c["package"] for k in PLAY_READS
                      if (c := conns.get(k) or {}).get("package")), "")
    return str(found or "")


def on_play(conns: dict) -> bool:
    """Any recorded sign of the live app: apps older than this check hold different ones."""
    store = conns.get("play_store") or {}
    return bool(store.get("app_id") or store.get("store_url")
                or any((conns.get(k) or {}).get("package") for k in PLAY_READS))


def _secrets(profile: dict) -> set[str]:
    r = subprocess.run(["gh", "secret", "list", "-R", str(profile.get("repo_slug") or "")],
                       capture_output=True, text=True, timeout=60)
    return {line.split()[0] for line in r.stdout.splitlines() if line.strip()}


def rows(project: Path, secrets: set[str] | None = None) -> list[dict]:
    """[{key, name, ok, who, how}] — `who` makes a missing one: team or browser."""
    profile = profile_of(project)
    conns = profile.get("connections") or {}
    pkg = package(project, profile)
    have = _secrets(profile) if secrets is None else secrets
    ref = "origin/main" if git(["rev-parse", "-q", "--verify", "origin/main"],
                               cwd=project).returncode == 0 else "HEAD"

    def grep(pattern: str, *globs: str) -> bool:
        return git(["grep", "-qiE", pattern, ref, "--", *globs], cwd=project).returncode == 0

    files = git(["ls-tree", "-r", "--name-only", ref], cwd=project).stdout.splitlines()
    configs = [f for f in files if f.endswith("google-services.json")]
    firebase = bool(configs) and all(
        pkg in git(["show", f"{ref}:{f}"], cwd=project).stdout for f in configs) and bool(pkg)
    from . import keystore_backup
    backed_up, _ = keystore_backup.verify_backup(project)
    build = ("*.gradle", "*.gradle.kts", "*.toml")
    store = conns.get("play_store") or {}
    table = [
        ("signing_backup", "signing key backed up", backed_up, "team",
         f"devteam keystore-backup {project.name}"),
        ("ci", "build pipeline on GitHub", any(f.startswith(".github/workflows/") for f in files)
         and "RELEASE_KEYSTORE_BASE64" in have, "team", f"devteam ci {project.name} --write, "
         "and the four signing secrets"),
        ("firebase", "Firebase project", firebase, "browser",
         "create the project, register the app with both fingerprints of the signing key, "
         "commit google-services.json"),
        ("ga4", "Google Analytics can be read", bool((conns.get("ga4") or {}).get("property")),
         "browser", "add the team's reader account as Viewer, declare connections.ga4.property"),
        ("events", "the app really sends events", grep(r"logEvent\(", "*.kt"), "team",
         "replace the no-op tracker: a project that receives nothing is not a connection"),
        ("crashes", "crash reports", grep("crashlytics", *build), "team",
         "add Firebase Crashlytics to the build"),
        ("play_app", "app exists on Google Play", on_play(conns), "browser",
         "create the app in Play Console, its first upload and its declarations "
         "(advertising ID, data safety, content rating), declare connections.play_store"),
        ("play_upload", "builds reach Play testers", "PLAY_SERVICE_ACCOUNT_JSON" in have, "team",
         f"devteam connections {project.name} --fix, once the app is on Play"),
        *((k, name, bool((conns.get(k) or {}).get("package")), "team",
           f"devteam connections {project.name} --fix, once the app is on Play")
          for k, name in PLAY_READS.items()),
        ("play_usage", "Play install numbers", bool((conns.get("play_usage") or {}).get("bucket")),
         "browser", "copy the reports bucket name from Play Console, Download reports, and "
         "declare connections.play_usage.bucket"),
        ("testers", "tester builds outside Play",
         bool(((profile.get("ci") or {}).get("firebase") or {}).get("app_id")), "team",
         "declare ci.firebase.app_id, then devteam ci --write"),
        ("privacy", "public privacy page", bool(store.get("privacy_policy_url")), "team",
         "publish docs/privacy.html and declare its address"),
    ]
    return [{"key": k, "name": n, "ok": bool(ok), "who": who, "how": how}
            for k, n, ok, who, how in table]


def fix(project: Path) -> list[str]:
    """Make every connection that needs nothing new: the key exists, the app is on Play."""
    path = pipeline_dir(project) / "profile.json"
    profile = load_json(path, {}) or {}
    conns = profile.setdefault("connections", {})
    pkg = package(project, profile)
    if not (PLAY_KEY.is_file() and pkg and on_play(conns)):
        return []
    done = [name for k, name in PLAY_READS.items() if not (conns.get(k) or {}).get("package")]
    for k in PLAY_READS:
        if not (conns.get(k) or {}).get("package"):
            conns[k] = {"key_file": "~/.config/devteam/play-service-account.json", "package": pkg}
    if done:
        save_json(path, profile)
    if "PLAY_SERVICE_ACCOUNT_JSON" not in _secrets(profile):
        with PLAY_KEY.open() as key:
            r = subprocess.run(["gh", "secret", "set", "PLAY_SERVICE_ACCOUNT_JSON", "-R",
                                profile["repo_slug"]], stdin=key, capture_output=True, text=True)
        if r.returncode == 0:
            done.append("builds reach Play testers")
    return done


def text(project: Path, table: list[dict]) -> str:
    missing = [r for r in table if not r["ok"]]
    lines = [f"{project.name}: {len(table) - len(missing)} of {len(table)} connected"]
    lines += [f"  ✓ {r['name']}" for r in table if r["ok"]]
    lines += [f"  ✗ {r['name']} — {r['who']}: {r['how']}" for r in missing]
    return "\n".join(lines)


def as_json(table: list[dict]) -> str:
    return json.dumps(table, indent=1)
