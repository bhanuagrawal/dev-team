"""An app's own server, changed together with the app.

A task gets a second tree: the server's repository on the same branch name, inside the app's
tree (`.server`, never part of the app's diff). The coder may change both, the reviewer reads
both, and the server goes live BEFORE the phone is walked, because the walk uses the real one.
It is live for the versions people already have too, so a change may only add.

The profile says what the app has:
  "backend": {"repo": "~/x-backend", "deploy": "python3 python-backend/deploy.py",
              "check": "<command that proves it before it goes live>", "cloud_project": "x"}
Deploys run from a clean copy of the server's main, never from the owner's checkout or a branch.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

from . import worktrees
from .core import git, pipeline_dir, profile_of

FOLDER = ".server"
SQL = re.compile(r"(^|/)migrations/[^/]+\.sql$")
FAILED = re.compile(r"^(?:FAILED|ERROR) \S+", re.M)
ROUTE = re.compile(r"""^\+\s*@\w+\.(get|post|put|patch|delete)\(\s*["'](/[^"']*)["']""", re.M)


class ServerDown(RuntimeError):
    """The deploy itself broke; the change is safe on the server's main."""


def of(project: Path) -> dict:
    """This app's server settings with `repo` as a real path, or {} when it has none here."""
    b = profile_of(project).get("backend") or {}
    repo = Path(str(b.get("repo") or "/nonexistent")).expanduser()
    return {**b, "repo": repo} if (repo / ".git").exists() else {}


def _out(args: list[str], cwd: Path, timeout: int = 120) -> str:
    return git(args, cwd=cwd, timeout=timeout).stdout.strip()


def prepare(project: Path, task_id: str, app_tree: Path, log=print) -> dict:
    """{repo, tree, branch, base}: the server's tree for this task, or {}."""
    own = of(project)
    if not own:
        return {}
    repo, tree, branch = own["repo"], app_tree / FOLDER, f"dt/{task_id}"
    exclude = Path(_out(["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], app_tree))
    lines = exclude.read_text().splitlines() if exclude.is_file() else []
    if f"/{FOLDER}/" not in lines:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join([*lines, f"/{FOLDER}/"]) + "\n")
    git(["fetch", "origin"], cwd=repo, timeout=120)
    git(["worktree", "prune"], cwd=repo)
    base = _out(["rev-parse", "origin/main"], repo)
    git(["branch", "-D", branch], cwd=repo)
    r = git(["worktree", "add", "-b", branch, str(tree), base], cwd=repo, timeout=120)
    if not base or r.returncode:
        raise RuntimeError(f"no tree for the server: {(r.stdout + r.stderr)[-300:]}")
    if stuck := worktrees.resolve_attempt(repo, task_id, base, log):
        raise RuntimeError(f"the server's earlier attempt is not safe yet: {stuck}")
    git(["push", "-u", "origin", branch], cwd=tree, timeout=180)
    log(f"server: {tree} on {branch}")
    return {"repo": str(repo), "tree": str(tree), "branch": branch, "base": base}


def restore(srv: dict) -> None:
    """The tree again, from its pushed branch, if something removed it."""
    if srv and not Path(srv["tree"], ".git").exists():
        repo = Path(srv["repo"])
        git(["fetch", "origin"], cwd=repo, timeout=120)
        git(["worktree", "prune"], cwd=repo)
        r = git(["worktree", "add", "-B", srv["branch"], srv["tree"], f"origin/{srv['branch']}"],
                cwd=repo, timeout=120)
        if r.returncode:
            raise ServerDown(f"cannot restore the server's {srv['branch']}: {(r.stdout + r.stderr)[-200:]}")


def base(srv: dict) -> str:
    """Where this task's change starts: the newest commit it shares with the server's main."""
    return _out(["merge-base", "HEAD", "origin/main"], Path(srv["tree"])) or srv["base"]


def files(srv: dict) -> list[str]:
    """What this task changed on the server and is not on its main yet."""
    if not srv:
        return []
    tree = Path(srv["tree"])
    return sorted({*_out(["diff", "--name-only", base(srv)], tree).splitlines(),
                   *_out(["ls-files", "--others", "--exclude-standard"], tree).splitlines()})


def check(project: Path, srv: dict) -> str:
    """Why this server may not go live, or "". Its own check, then Python that does not parse."""
    tree = Path(srv["tree"])
    for rel in (f for f in files(srv) if f.endswith(".py") and (tree / f).is_file()):
        try:
            compile((tree / rel).read_text(), rel, "exec")
        except SyntaxError as exc:
            return f"SERVER: {rel} does not parse: {exc}"
    cmd = str(of(project).get("check") or "")
    if not cmd:
        return ""
    ok, said = _checked(cmd, tree)
    if ok:
        return ""
    ok_before, before = _checked(cmd, _clean_main(project, Path(srv["repo"])))
    new = sorted(set(FAILED.findall(said)) - set(FAILED.findall(before)))
    if not ok_before and not new:  # main has the same failures: not this change's
        print("the server's check already fails on its main in the same way")
        return ""
    return f"SERVER: `{cmd}` fails because of this change:\n" + "\n".join(new) + "\n" + said[-3000:]


def _checked(cmd: str, tree: Path) -> tuple[bool, str]:
    r = subprocess.run(["/bin/sh", "-c", cmd], cwd=tree, capture_output=True, text=True, timeout=1500,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    return r.returncode == 0, r.stdout + r.stderr


def migrations(srv: dict) -> tuple[list[str], str]:
    """(database files this task adds or edits, a fingerprint of their text)."""
    found = [f for f in files(srv) if SQL.search(f) and Path(srv["tree"], f).is_file()]
    return found, hashlib.sha256("".join(Path(srv["tree"], f).read_text() for f in found).encode()
                                 ).hexdigest()[:16] if found else ""


def land(srv: dict, title: str) -> tuple[str, bool]:
    """Put the change on the server's main. (commit, was main ahead); ("", True) when the two
    do not fit together, with the tree as it was."""
    tree = Path(srv["tree"])
    git(["add", "-A"], cwd=tree)
    if _out(["status", "--porcelain"], tree):
        r = git(["commit", "-m", title], cwd=tree)
        if r.returncode:
            raise ServerDown(f"the server's commit failed: {(r.stdout + r.stderr)[-300:]}")
    git(["fetch", "origin"], cwd=tree, timeout=120)
    ahead = git(["merge-base", "--is-ancestor", "origin/main", "HEAD"], cwd=tree).returncode != 0
    if ahead and git(["rebase", "origin/main"], cwd=tree, timeout=300).returncode:
        git(["rebase", "--abort"], cwd=tree)
        return "", True
    return _out(["rev-parse", "HEAD"], tree), ahead


def push(srv: dict) -> None:
    tree = Path(srv["tree"])
    r = git(["push", "origin", "HEAD:main"], cwd=tree, timeout=180)
    if r.returncode:
        raise ServerDown(f"the server's main refused the push: {(r.stdout + r.stderr)[-300:]}")


def _clean_main(project: Path, repo: Path) -> Path:
    """A copy of the server that is exactly origin/main, whatever the owner's checkout holds."""
    copy = pipeline_dir(project) / "server-main"
    url = _out(["remote", "get-url", "origin"], repo)
    if not (copy / ".git").exists():
        shutil.rmtree(copy, ignore_errors=True)
        r = git(["clone", "-q", "--branch", "main", url, str(copy)], cwd=repo, timeout=600)
        if r.returncode:
            raise ServerDown(f"cannot copy the server: {(r.stdout + r.stderr)[-300:]}")
    for args in (["fetch", "-q", "origin"], ["checkout", "-q", "main"],
                 ["reset", "-q", "--hard", "origin/main"], ["clean", "-qfdx"]):
        r = git(args, cwd=copy, timeout=180)
        if r.returncode:
            raise ServerDown(f"git {args[0]} in the server's copy: {(r.stdout + r.stderr)[-300:]}")
    return copy


def deploy(project: Path, srv: dict, title: str) -> dict:
    """Build and serve the server's main: {live: what it said} or {failed: why}, the change's
    own fault as far as anybody can tell. A dead tool raises instead."""
    own = of(project)
    copy, before = _clean_main(project, Path(srv["repo"])), srv["base"]
    cmd = str(own.get("deploy") or "")
    if not cmd:
        raise ServerDown("the profile's backend names no `deploy` command")
    env, held = dict(os.environ), tempfile.mkdtemp(prefix="deploy-")
    try:
        if own.get("cloud_project"):
            env |= _cloud(str(own["cloud_project"]), Path(held))
        r = subprocess.run(["/bin/sh", "-c", cmd], cwd=copy, env=env, capture_output=True,
                           text=True, timeout=2400)
    finally:
        shutil.rmtree(held, ignore_errors=True)
    print(r.stdout + r.stderr)
    if r.returncode:
        return {"failed": f"The server's deploy failed; what is live has not changed:\n"
                          f"{(r.stdout + r.stderr).strip()[-3000:]}"}
    said = (r.stdout.strip().splitlines() or ["deployed"])[-1][:200]
    if gone := missing_routes(project, copy, before):
        return {"failed": f"The server is live but does not answer {', '.join(gone)}"}
    _write_down(copy, title, said)
    tree = Path(srv["tree"])
    git(["fetch", "-q", "origin"], cwd=tree, timeout=120)
    git(["merge", "-q", "--ff-only", "origin/main"], cwd=tree)
    return {"live": said}


def _cloud(name: str, folder: Path) -> dict[str, str]:
    """gcloud signed in with this machine's application login, for this one command."""
    path = "/opt/homebrew/bin:" + os.environ.get("PATH", "")
    r = subprocess.run(["gcloud", "auth", "application-default", "print-access-token"],
                       capture_output=True, text=True, env={**os.environ, "PATH": path}, timeout=90)
    if r.returncode:
        raise ServerDown("Google Cloud needs a new sign-in: `gcloud auth application-default login`")
    token = folder / "token"
    token.touch(mode=0o600)
    token.write_text(r.stdout.strip())
    python = next((p for v in ("3.13", "3.12", "3.11") if (p := shutil.which(f"python{v}", path=path))), "")
    return {"PATH": path, "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE": str(token), "CLOUDSDK_CORE_PROJECT": name,
            **({"CLOUDSDK_PYTHON": python} if python else {})}


def missing_routes(project: Path, copy: Path, before: str, get=None) -> list[str]:
    """Routes the change added that the live server's own description does not carry."""
    from . import backend_probe
    added = ROUTE.findall(_out(["diff", f"{before}..origin/main", "--", "*.py"], copy))
    url = backend_probe.base_url(project, {"base_url": of(project).get("url") or ""})
    if not added or not url:
        return []
    code, doc = (get or backend_probe.request)("GET", f"{url}/openapi.json", None, None)
    if code != 200 or not isinstance(doc, dict):
        return [f"/openapi.json ({code})"]
    paths = doc.get("paths") or {}
    return [f"{m.upper()} {p}" for m, p in added  # a router adds its own prefix in front
            if not any(k.endswith(p.rstrip("/") or "/") and m in v for k, v in paths.items())]


def _write_down(copy: Path, title: str, said: str) -> None:
    """A deploy nobody recorded is a rumour (the server's own rule)."""
    page = copy / "docs" / "backend-contract.md"
    if not page.is_file():
        return
    page.write_text(page.read_text().rstrip() + f"\n\n## {title} ({date.today()})\n\n- **Live:** {said}\n")
    git(["commit", "-qam", f"docs: live: {title}"], cwd=copy)
    if git(["push", "-q", "origin", "main"], cwd=copy, timeout=180).returncode:
        print("the deploy is live but its record could not be pushed")


def close(srv: dict, log=print) -> str:
    """End of the run. Unfinished work is pushed on its branch; returns that branch, or ""."""
    if not srv or not Path(srv["tree"], ".git").exists():
        return ""
    repo, tree, left = Path(srv["repo"]), Path(srv["tree"]), ""
    git(["fetch", "-q", "origin"], cwd=repo, timeout=120)
    if _out(["status", "--porcelain"], tree) or \
            git(["merge-base", "--is-ancestor", "HEAD", "origin/main"], cwd=tree).returncode:
        got = worktrees.park(repo, tree, srv["branch"], log)
        if not got["ok"]:
            return f"NOT SAVED, still in {tree}: {got['why']}"
        left = srv["branch"]
    git(["worktree", "remove", "--force", str(tree)], cwd=repo)
    git(["branch", "-D", srv["branch"]], cwd=repo)
    if not left:
        git(["push", "origin", f":refs/heads/{srv['branch']}"], cwd=repo, timeout=120)
    return left
