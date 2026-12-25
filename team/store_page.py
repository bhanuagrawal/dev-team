"""The app's page on Google Play: written once, redrawn when the app changes, uploaded, read back.

`gaps` says whether the page was ever written. `start`, `check` and `land` carry the first
writing: an AI session edits two files in a tree of its own, code renders the real screens from
them, and only those files reach main. `refresh` draws the framed pictures from what main ships.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import storefront_brand as brand, storefront_direction as direction
from . import storefront_frames as frames, storefront_preview as preview
from . import storefront_review as review, storefront_template as template
from . import checkout, vision_layout, worktrees
from .core import git, profile_of, save_json
from .publish import commit_paths, fingerprint, snapshot_paths

WRITTEN = [preview.SPEC_REL, direction.DIRECTION_REL, review.REVIEW_REL]
DELIVERABLES = [*WRITTEN, brand.BRAND_REL, frames.REGISTRY_REL, frames.FRAMES_DIR_REL, "distribution/listing"]
BRANCH = "dt/store-page"


def gaps(project: Path) -> list[str]:
    """What main still lacks before the page's pictures can be drawn."""
    git(["fetch", "origin"], cwd=project, timeout=120)
    ref, out = f"origin/{profile_of(project)['main_branch']}", []
    for rel in WRITTEN:
        got = git(["show", f"{ref}:{rel}"], cwd=project)
        if got.returncode:
            out.append(f"no {rel}")
        elif rel == preview.SPEC_REL and (free := preview.unbound_scenes(json.loads(got.stdout))):
            out.append(f"no screen chosen for {', '.join(free)}")
    return out


# -- the first writing

def start(project: Path, log) -> Path:
    """A tree on today's main with both files scaffolded; the judgements are left empty."""
    tree = project / ".pipeline/worktrees/store-page"
    git(["worktree", "remove", "--force", str(tree)], cwd=project)
    git(["worktree", "prune"], cwd=project)
    main = profile_of(project)["main_branch"]
    r = git(["worktree", "add", "-B", BRANCH, str(tree), f"origin/{main}"], cwd=project, timeout=120)
    if r.returncode:
        raise RuntimeError(f"no tree for the store page: {(r.stdout + r.stderr)[-300:]}")
    worktrees.copy_machine_local_inputs(project, tree, log)
    spec = preview.load_spec(tree)
    if not (tree / direction.DIRECTION_REL).is_file():
        save_json(tree / direction.DIRECTION_REL, direction.seed(tree, spec))
    return tree


def check(project: Path, tree: Path, log) -> list[str]:
    """Everything wrong with what was written. The last question is a real render: do these
    screens exist, compile, and look different from each other?"""
    try:
        spec, said = (json.loads((tree / rel).read_text()) for rel in WRITTEN[:2])
        said.update(version=direction.VERSION, spec_sha=direction.spec_fingerprint(spec), locked_by="agent")
        save_json(tree / direction.DIRECTION_REL, said)
        wrong = [f"{i}: no composable" for i in preview.unbound_scenes(spec)]
        wrong += direction.validate(said, spec) + template.lint(spec["scenes"], {})
        wrong += [f"{r['id']}: {r['reason']}" for r in review.hard_rejects(spec)]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"the files cannot be read: {exc}"]
    if wrong:
        return wrong
    res = preview.render_previews(project, log=log, tree=tree)
    if res.get("status") != "OK":
        return [f"the screens do not render: {res.get('error')}\n{(res.get('stderr') or '')[-2500:]}"]
    if res.get("unresolved"):
        return [f"{i}: no picture came out" for i in res["unresolved"]]
    shots = project / ".pipeline/storefront_scenes"
    return template.lint(spec["scenes"], {s["id"]: template.screen_print(shots / f"{s['id']}.png")
                                          for s in spec["scenes"]})


def land(project: Path, tree: Path, order: dict | None, log) -> str:
    """Put the three files, and nothing else the session or the render touched, on main.
    Without an order nothing lands: the attempt is kept on its branch. Returns where it is."""
    if order is None:
        kept = worktrees.park(project, tree, BRANCH, log)
        git(["worktree", "remove", "--force", str(tree)], cwd=project)
        return f"kept on {BRANCH}" if kept["ok"] else f"NOT SAVED, still in {tree}: {kept['why']}"
    review.save_review(tree, order)
    main = profile_of(project)["main_branch"]
    git(["add", "--", *WRITTEN], cwd=tree)
    r = git(["commit", "-m", "store: write the store page", "--", *WRITTEN], cwd=tree)
    for _ in range(3):  # main may move between the rebase and the push
        if r.returncode:
            break
        git(["fetch", "origin", main], cwd=tree, timeout=120)
        r = git(["rebase", "--autostash", f"origin/{main}"], cwd=tree, timeout=120)
        if not r.returncode and not git(["push", "origin", f"HEAD:{main}"], cwd=tree, timeout=180).returncode:
            break
    else:
        raise RuntimeError("the store page did not reach main: the push was refused three times")
    if r.returncode:
        raise RuntimeError(f"the store page did not reach main: {(r.stdout + r.stderr)[-300:]}")
    sha = git(["rev-parse", "--short", "HEAD"], cwd=tree).stdout.strip()
    git(["worktree", "remove", "--force", str(tree)], cwd=project)
    git(["branch", "-D", BRANCH], cwd=project)
    checkout.sync(project)  # the pictures are framed with the words in the checkout
    return f"main @ {sha}"


# -- the pictures

def message(project: Path, baseline: dict | None, kind: str) -> str:
    """A commit subject that names what was really written."""
    wrote = [rel for rel in snapshot_paths(project, DELIVERABLES)
             if baseline is None or fingerprint(project / rel) != baseline.get(rel)]
    if any(rel.startswith("distribution/listing") for rel in wrote):
        return f"store: storefront screenshots (compositions: {kind})"
    names = {preview.SPEC_REL: "scene spec", direction.DIRECTION_REL: "direction",
             review.REVIEW_REL: "editorial review", brand.BRAND_REL: "brand assets",
             frames.REGISTRY_REL: "frame compositions"}
    return "store: storefront " + (", ".join(n for rel, n in names.items() if rel in wrote) or "decision")


def keep_drawn(project: Path, baseline: dict) -> None:
    """Pictures this pass drew are committed as drawn, even when they match a checkout that
    is behind: otherwise main gets new records over older pictures. A deleted one stays named."""
    listing = frames.listing_dir(project).relative_to(project).as_posix()
    for rel in list(baseline):
        if (rel.startswith(listing) or rel == frames.REGISTRY_REL) and (project / rel).exists():
            del baseline[rel]


def refresh(project: Path, log=print) -> dict:
    """Render what main ships, frame it, commit it. {due, first, why}: may Play get it now?"""
    baseline = snapshot_paths(project, DELIVERABLES)
    for name, res in (("render", lambda: preview.render_previews(project, log=log)),
                      ("frames", lambda: preview.compose_frames(project, log=log, refresh=True))):
        got = res()
        if got.get("status") != "OK":
            raise RuntimeError(f"{name}: {got.get('error')} {(got.get('stderr') or '').strip()[-800:]}".strip())
    if not got.get("unchanged"):
        keep_drawn(project, baseline)
    registry = frames.load_registry(project)
    due, why = template.publish_due(registry)
    kind = ", ".join(sorted(registry["assign"].values())) or "builtin"
    done = commit_paths(project, DELIVERABLES, message(project, baseline, kind), log=log, baseline=baseline)
    if not done.get("pushed"):
        why += f"; not committed: {done.get('why')}"
    return {"due": due, "first": why.startswith("first set"), "why": why}


LOOK = """This is one screenshot of an app's page on Google Play, as a visitor sees it before
installing. Say whether it may go live. Refuse only for something a visitor would notice: text cut
off, overlapping or unreadable; an empty, broken or half-loaded screen; sample text such as "test"
or "TODO"; a price or paywall; words that promise something the screen does not show.
Return JSON only: {"ok": true or false, "problem": "<one line, empty when ok>"}"""


def look(project: Path) -> list[str]:
    """What an AI that can see refuses in the drawn pictures, one line each."""
    cfg, shots = vision_layout.config(), sorted(frames.listing_dir(project).glob("*.png"))

    def one(png: Path) -> str:
        image, mime, tmp = vision_layout.shrink(png, 720)
        try:
            said = vision_layout._json_block(vision_layout.ask(cfg, LOOK, image, mime=mime or "image/png")[0])
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return "" if said.get("ok") is True else f"{png.name}: {said.get('problem') or 'refused without a reason'}"

    if len(shots) < template.MIN_FRAMES:
        return [f"{len(shots)} picture(s) drawn, a page needs {template.MIN_FRAMES}"]
    with ThreadPoolExecutor(4) as pool:
        return [x for x in pool.map(one, shots) if x]


def publish(project: Path, log=print) -> dict:
    """Upload, read back, and record what Play shows: the 30-day rhythm reads that record."""
    from .play_listing import publish_listing_assets
    res = publish_listing_assets(project, dry_run=False, log=log)
    if res.get("status") in ("BLOCKED", "ERROR"):
        why = "; ".join([*(res.get("blockers") or []), str(res.get("error") or "")]).strip("; ")
        return {"ok": False, "why": why or str(res["status"])}
    commit_paths(project, [frames.REGISTRY_REL], "store: record the published listing frames", log=log)
    return {"ok": True, "why": f"{res.get('status')}, order {', '.join(res.get('order') or [])}"}
