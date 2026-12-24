"""`devteam graph` — one run as a graph: code owns the edges, AI works inside a step.

Until now one session picked the task, wrote the code, wrote the words its own
walk had to find, ran the gates and called the release candidate, in an order
held by prose. Here the order is EDGES below, the retry limits are counted by
code, and four jobs belong to somebody other than the author: the acceptance
test (written before the code), the code review, the walk's judge, and the
release-candidate call (computed from those results).

Every step is an existing verb; this module adds no second release path. State is
checkpointed after each step in `<project>/.pipeline/graph/`, so a run that dies
is continued by running the same command again.
"""
from __future__ import annotations

import fcntl
import json
import operator
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict

from . import agents, design_direction, rivals, strategy, review as review_mod
from .agents import ToolDown
from .code_tests import TEST_DIRS
from .core import TEAM_ROOT, git, load_json, now_iso, pipeline_dir, save_json

# step -> {result: next step}. The whole control flow, in one place.
EDGES: dict[str, dict[str, str]] = {
    "preflight":  {"ok": "market", "given": "worktree", "stop": "finish"},
    "market":     {"due": "research", "not_due": "plan"},
    "research":   {"ok": "plan"},
    "plan":       {"ok": "pick"},
    "pick":       {"ok": "worktree", "checkup": "checkup", "replan": "plan", "stop": "finish"},
    "checkup":    {"ok": "pick"},
    "worktree":   {"ok": "acceptance", "stop": "finish"},
    "acceptance": {"ok": "develop"},
    "develop":    {"ok": "gates", "dispute": "acceptance", "ask": "ask", "stop": "finish"},
    "gates":      {"ok": "review", "fix": "develop", "stop": "finish"},
    "review":     {"ok": "walk", "fix": "develop", "ask": "ask", "stop": "finish"},
    "walk":       {"ok": "verify", "fix": "develop", "ask": "ask", "stop": "finish"},
    "verify":     {"ok": "release", "fix": "develop", "stop": "finish"},
    "release":    {"ok": "finish", "verify": "verify", "stop": "finish"},
    "ask":        {"develop": "develop", "walk": "walk", "stop": "finish"},
    "finish":     {"shipped": "assets", "other": "production"},
    "assets":     {"due": "publish", "not_due": "production"},
    "publish":    {"ok": "production"},
    "production": {"due": "promote", "not_due": "wrapup"},
    "promote":    {"ok": "wrapup"},
}
STEPS = [*EDGES, "wrapup"]
STOP_WORDS = ("stop", "no", "cancel", "block")


class RunState(TypedDict, total=False):
    run_id: str
    given_spec: str
    coder: str
    reviewer: str
    independent: bool
    down: list[str]
    task_id: str
    spec: str
    worktree: str
    base: str
    owed: list[str]
    acceptance: dict
    dispute: str
    feedback: list[str]
    findings: list[dict]
    verdict: dict
    tries: dict[str, int]
    ask: dict
    go: str
    outcome: str
    note: str
    version: str
    commit: str
    left: Annotated[list[str], operator.add]
    trail: Annotated[list[dict], operator.add]


class Ops:
    """Everything a step does to the outside world (tests replace this)."""

    def __init__(self, project: Path, run_id: str, unattended: bool = False,
                 coder: str = "", reviewer: str = "") -> None:
        self.project, self.run_id, self.unattended = project, run_id, unattended
        self.pin_coder, self.pin_reviewer = coder, reviewer
        self.cfg = agents.config()
        self.dir = pipeline_dir(project) / "graph" / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "run.log"
        self.used: list[dict] = []

    def say(self, msg: str) -> None:
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        with self.log_path.open("a") as f:
            f.write(line + "\n")

    def cli(self, *argv: str, backend: str = "", timeout: int = 3600) -> tuple[int, str, str]:
        """Run a devteam verb. Returns (rc, stdout, everything it printed)."""
        env = dict(os.environ)
        if backend:
            env["LLM_BACKEND"] = backend
        cmd = [shutil.which("python3") or "python3", str(TEAM_ROOT / "cli.py"), *argv]
        try:
            r = subprocess.run(cmd, cwd=TEAM_ROOT, env=env, capture_output=True,
                               text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ToolDown(f"`devteam {argv[0]}` ran past {timeout}s") from exc
        both = r.stdout + ("\n" + r.stderr if r.stderr else "")
        with self.log_path.open("a") as f:
            f.write(f"\n$ devteam {' '.join(argv)}  (rc={r.returncode})\n{both}\n")
        return r.returncode, r.stdout, both

    def probe(self) -> dict[str, str]:
        return agents.probe()

    def ask(self, backend: str, prompt: str, role: str = "evaluator") -> str:
        text = agents.ask(backend, prompt, role)
        self.used.append({"ai": backend, "sent (estimate)": len(prompt) // 4,
                          "written (estimate)": len(text) // 4})
        return text

    def code(self, backend: str, tree: Path, prompt: str, sentinel: Path) -> int:
        title = f"dev-team graph {self.project.name}"
        since = time.time()
        rc = agents.code_session(backend, tree, title, prompt, sentinel,
                                 int(self.cfg.get("coder_timeout_s") or 4800), self.log_path)
        self.used.append({"ai": backend, **agents.session_tokens(tree, since)})
        return rc

    def owed(self, tree: Path) -> list[str]:
        """What a gate will refuse any screen change for, although this change did not
        cause it. Said before the first line of code, not after a failed round."""
        if design_direction.status(self.project).get("status") == "approved":
            return []
        return [f"This app's documented look is too close to {c['project']} "
                f"({'; '.join(c['why'])}). Bring docs/design.md in line with the colours and "
                "fonts the app ships; if it still collides, change the fewest colours that "
                "clear it, then re-export the design system."
                for c in design_direction.collisions(self.project, tree=tree)]

    def market_due(self) -> tuple[bool, str]:
        """Competitor research is for apps that compete, and only when it is old."""
        if strategy.is_passion(self.project):
            return False, "a passion project copies nobody"
        age, limit = rivals.age_days(self.project), rivals.max_age_days()
        return rivals.due(self.project), ("never researched" if age is None else
                                          f"{age:.0f} days old, limit {limit}")

    def fingerprint(self, tree: Path) -> str:
        from .verify import tree_fingerprint
        return tree_fingerprint(tree)

    def law(self) -> list[dict]:
        from . import law
        return law.clauses(self.project)

    def flows(self, tree: Path) -> list[dict]:
        from . import ux_flow
        return ux_flow.declared(self.project, root=tree)

    def walk_result(self, flow_id: str) -> dict:
        from . import ux_flow
        return load_json(ux_flow.run_dir(self.project) / ux_flow._slug(flow_id)
                         / "result.json", {}) or {}

    def core_unproven(self, tree: Path) -> list[str]:
        """Core journeys with no passing walk on this build."""
        from . import core_walk
        flows, keep = core_walk.phone_scope(
            self.project, core_walk.core_flows(self.project, root=tree))
        now = core_walk.work_tree_hash(tree)
        out = []
        for f in flows:
            data = core_walk._result(self.project, str(f["id"]))
            ok, _ = core_walk.walk_ok(data)
            if ok:
                ok, _ = core_walk.same_build(self.project, str(data.get("commit") or ""),
                                             now, str(data.get("tree") or ""), keep=keep)
            if not ok:
                out.append(str(f["id"]))
        return out

    def ensure_tree(self, s: RunState) -> Path:
        """The run's tree, rebuilt from its pushed branch if something pruned it,
        with `dt-base` pointing at THIS run's base again."""
        from . import worktrees
        tree = Path(s["worktree"])
        if not tree.is_dir():
            branch = f"dt/{s['task_id']}"
            git(["fetch", "origin", branch], cwd=self.project, timeout=120)
            git(["worktree", "prune"], cwd=self.project, timeout=60)
            r = git(["worktree", "add", "-B", branch, str(tree), f"origin/{branch}"],
                    cwd=self.project, timeout=120)
            if r.returncode:
                raise ToolDown(f"cannot restore {branch}: {(r.stdout + r.stderr)[-200:]}")
            worktrees.copy_machine_local_inputs(self.project, tree, self.say)
        git(["branch", "-f", "dt-base", s["base"]], cwd=self.project, timeout=60)
        return tree

    def park(self, s: dict) -> str:
        """Commit and push an unfinished attempt, so it exists off this disk."""
        from . import worktrees
        tree = Path(s.get("worktree") or "/nonexistent")
        if not tree.is_dir():
            return ""
        branch = f"dt/{s['task_id']}"
        res = worktrees.park(self.project, tree, branch, self.say)
        return branch if res["ok"] else f"NOT SAVED: {res['why']}"

    def pushed_release(self, s: RunState, tree: Path) -> str:
        """The release commit when a previous attempt already put it on main."""
        head = git(["rev-parse", "HEAD"], cwd=tree).stdout.strip()
        dirty = git(["status", "--porcelain"], cwd=tree).stdout.strip()
        if not head or head == s["base"] or dirty:
            return ""
        git(["fetch", "origin", "--tags"], cwd=self.project, timeout=120)
        r = git(["merge-base", "--is-ancestor", head, "origin/main"], cwd=self.project)
        return head if r.returncode == 0 else ""

    def await_release(self, sha: str) -> tuple[str, str]:
        """(version, CI conclusion) for a commit that is already on main."""
        from . import shipper
        ci = shipper.await_ci(self.project, {"commit": sha})
        latest = shipper.remote_latest_version(self.project)
        tags = git(["tag", "--points-at", sha], cwd=self.project).stdout.split()
        version = tags[0].lstrip("v") if tags else ".".join(map(str, latest or ("?",)))
        return version, str(ci.get("conclusion") or ci.get("status") or "unknown")


# ------------------------------------------------------------------ the steps --

class Steps:
    def __init__(self, ops: Ops) -> None:
        self.ops, self.cfg = ops, ops.cfg

    # -- helpers

    def _fix(self, s: RunState, source: str, feedback: list[str]) -> dict:
        """Back to the coder, or stop when this source (or the run) is out of tries."""
        limits = self.cfg.get("max_tries") or {}
        tries = dict(s.get("tries") or {})
        tries[source] = tries.get(source, 0) + 1
        tries["total"] = tries.get("total", 0) + 1
        for key in (source, "total"):
            if tries[key] > int(limits.get(key, 2)):
                return {"go": "stop", "tries": tries, "outcome": "failed",
                        "note": f"{source} still fails after {tries[source] - 1} fix(es): "
                                + feedback[0][:300]}
        return {"go": "fix", "tries": tries, "feedback": feedback}

    def _judge(self, s: RunState, prompt: str, parse: Callable[[str], Any]) -> tuple[Any, dict]:
        """An answer from somebody who is not the author: the chosen reviewer, then
        any other vendor, then a fresh session of the coder's own. Each gets one
        correction. No valid answer anywhere is a dead tool, never a pass."""
        coder = s["coder"]
        order = [s["reviewer"], *(b for b in agents.BACKENDS if b != coder), coder]
        why = []
        for b in dict.fromkeys(order):
            text = prompt
            for _ in range(2):
                try:
                    return parse(self.ops.ask(b, text)), {
                        "reviewer": b, "independent": b != coder}
                except ToolDown as exc:
                    why.append(str(exc))
                    break
                except (ValueError, TypeError, KeyError) as exc:
                    why.append(f"{b}: unusable answer ({exc})")
                    text = (f"{prompt}\n\nYour previous answer could not be used: {exc}. "
                            "Answer again with valid JSON only.")
        raise ToolDown("no independent answer: " + " | ".join(why)[:600])

    def _task(self, s: RunState) -> dict:
        return json.loads(Path(s["spec"]).read_text())

    def _freeze(self, s: RunState, tree: Path) -> list[str]:
        """Put the exam back as it was written: the walk fields of the task spec and
        the journeys it is judged on. Returns what the author had changed."""
        acc, changed = s["acceptance"], []
        spec_path = Path(s["spec"])
        task = json.loads(spec_path.read_text())
        want = {"flows": [acc["flow_id"]] if acc["flow_id"] else [],
                "observables": acc["observables"]}
        if {k: (task.get("walk") or {}).get(k) for k in want} != want:
            changed.append("the task's walk fields")
            task["walk"] = {**(task.get("walk") or {}), **want}
            save_json(spec_path, task)
        path = tree / "docs" / "ux-flows.json"
        if acc.get("frozen"):
            data = load_json(path, {}) or {}
            flows = [f for f in data.get("flows") or [] if isinstance(f, dict)]
            for entry in acc["frozen"]:
                at = next((i for i, f in enumerate(flows) if f.get("id") == entry["id"]), None)
                if at is None:
                    flows.append(entry)
                elif flows[at] != entry:
                    flows[at] = entry
                else:
                    continue
                changed.append(f"journey '{entry['id']}'")
            if changed and flows != data.get("flows"):
                data["flows"] = flows
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return changed

    def _undo_tests(self, s: RunState, tree: Path) -> list[str]:
        """Unit tests are retired (owner, 2026-11-10), and a test its own author
        rewrites to match the code proves nothing. Edits and new ones are undone; an
        obsolete one may be deleted. Helpers and the screenshot harness are left alone."""
        rows = git(["diff", "--name-status", "--no-renames", s["base"]], cwd=tree).stdout
        found = [r.split("\t", 1) for r in rows.splitlines() if "\t" in r]
        found += [["A", f] for f in git(["ls-files", "--others", "--exclude-standard"],
                                        cwd=tree).stdout.splitlines()]
        undone = []
        for how, rel in found:
            if how == "D" or not is_unit_test(rel):
                continue
            if how == "A":
                git(["rm", "-q", "--cached", "--ignore-unmatch", "--", rel], cwd=tree)
                (tree / rel).unlink(missing_ok=True)
            else:
                git(["checkout", s["base"], "--", rel], cwd=tree)
            undone.append(rel)
        return undone

    def _eyes(self, s: RunState) -> str:
        """The backend whose vision model walks and judges the phone."""
        can_see = self.cfg.get("vision_backends") or ["agy-sub", "claude-sub"]
        order = [s["reviewer"], s["coder"]] if self.cfg.get("walk_judge") == "reviewer" \
            else [s["coder"], s["reviewer"]]
        return next((b for b in [*order, *can_see] if b in can_see), s["coder"])

    # -- steps

    def preflight(self, s: RunState) -> dict:
        health = self.ops.probe()
        for b, why in health.items():
            self.ops.say(f"  {b}: " + (why or "answers"))
        who = agents.choose(health, self.cfg, os.environ.get("LLM_BACKEND", ""),
                            self.ops.pin_coder, self.ops.pin_reviewer)
        rc, _, out = self.ops.cli("adapt", self.ops.project.name)
        if rc:
            return {"go": "stop", "outcome": "failed", "note": "adapt failed: " + out[-300:]}
        self.ops.cli("emulators", self.ops.project.name, "--record", "--reset")
        note = f"coder {who['coder']}, reviewer {who['reviewer']}" + (
            "" if who["independent"] else " (same vendor: nobody else answers)")
        base = {**who, "note": note, "down": [b for b, w in health.items() if w]}
        if s.get("given_spec"):
            task = json.loads(Path(s["given_spec"]).read_text())
            return {**base, "go": "given", "spec": s["given_spec"], "task_id": task["id"]}
        return {**base, "go": "ok"}

    def market(self, s: RunState) -> dict:
        due, why = self.ops.market_due()
        return {"go": "due" if due else "not_due", "note": why}

    def research(self, s: RunState) -> dict:
        rc, _, out = self.ops.cli("competition", self.ops.project.name)
        if rc:  # an old picture of the market is still a plan; a missing one is said
            note = "competitor research failed: " + out.strip()[-200:]
            return {"go": "ok", "note": note, "left": [note]}
        return {"go": "ok", "note": "rivals re-read from Google Play"}

    def plan(self, s: RunState) -> dict:
        """Collect in code, think once, let the plan gate judge the answer. A plan
        that fails leaves the previous queue standing, which is still a plan."""
        name = self.ops.project.name
        self.ops.cli("plan", name, "--no-llm")
        prompt_file = pipeline_dir(self.ops.project) / "research-prompt.txt"
        if not prompt_file.is_file():
            return {"go": "ok", "note": "no planner prompt; using the queue as it stands"}
        prompt = extra = prompt_file.read_text()
        answer = self.ops.dir / "plan.json"
        for _ in range(2):
            answer.write_text(self.ops.ask(s["coder"], extra, "thinker"))
            rc, _, out = self.ops.cli("plan", name, "--apply-result", str(answer))
            if rc == 0:
                return {"go": "ok", "note": "plan reviewed"}
            extra = f"{prompt}\n\nYour previous plan was refused:\n{out[-1500:]}\nFix it."
        return {"go": "ok", "note": "new plan refused twice; using the previous queue"}

    def pick(self, s: RunState) -> dict:
        name = self.ops.project.name
        rc, stdout, out = self.ops.cli("pick", name)
        tries = dict(s.get("tries") or {})
        for code, way in ((6, "checkup"), (7, "replan")):  # each is tried once a run
            if rc == code and not tries.get(way):
                return {"go": way, "tries": {**tries, way: 1}, "note":
                        "the core journeys never passed on a phone" if rc == 6 else
                        "only new features are queued and the parity plan is still owed"}
        if rc in (4, 5):  # `pick` has already mailed the owner the question
            return {"go": "stop", "outcome": "blocked", "note": f"no goal or no product law: {out[:300]}"}
        if rc:
            return {"go": "stop", "outcome": "no_work", "note": f"pick rc={rc}: {out[:300]}"}
        got = agents.extract_json(stdout)
        task = got["pick"]
        return {"go": "ok", "task_id": task["id"], "spec": got["spec"], "note": task["id"]}

    def checkup(self, s: RunState) -> dict:
        rc, _, out = self.ops.cli("checkup", self.ops.project.name,
                                  backend=self._eyes(s), timeout=5400)
        return {"go": "ok", "note": "core journeys pass" if rc == 0 else
                "core journeys fail; their fixes are queued first"}

    def worktree(self, s: RunState) -> dict:
        other = [p for p in self._task(s).get("platforms") or [] if p != "android"]
        if other:
            return {"go": "stop", "outcome": "no_work",
                    "note": f"task also needs {', '.join(other)}; the graph walks phones only "
                            "for now, use the normal run"}
        rc, stdout, out = self.ops.cli("worktree-start", self.ops.project.name,
                                       "--task-id", s["task_id"])
        found = dict(line.split("=", 1) for line in stdout.splitlines()
                     if line.startswith("WORKTREE_"))
        if rc or "WORKTREE_PATH" not in found:
            return {"go": "stop", "outcome": "failed", "note": "worktree: " + out[-300:]}
        return {"go": "ok", "worktree": found["WORKTREE_PATH"],
                "base": found["WORKTREE_BASE"], "note": found["WORKTREE_PATH"],
                "owed": self.ops.owed(Path(found["WORKTREE_PATH"]))}

    def acceptance(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        flows, task = self.ops.flows(tree), self._task(s)
        if s.get("dispute"):  # judge the earlier exam against the journeys main declares
            old = (s["acceptance"].get("new_flow") or {}).get("id")
            flows = [f for f in flows if f["id"] != old]
        problem = s.get("dispute") or ""
        tried_common = False

        def parse(text: str) -> dict:
            nonlocal tried_common
            acc = review_mod.parse_acceptance(text, flows)
            # Words the app already prints prove nothing about this change. Said
            # once; a second insistence stands (a bug can be about existing words).
            common = [o for o in acc["observables"]
                      if git(["grep", "-qiF", "--", o, s["base"]], cwd=tree).returncode == 0]
            if common and not tried_common:
                tried_common = True
                raise ValueError(f"already in the app before this change: {common}; pick words "
                                 "only this change shows, or repeat them if the bug is about them")
            return acc

        acc, who = self._judge(
            s, review_mod.acceptance_prompt(task, self.ops.law(), flows, problem), parse)
        keep = {acc["flow_id"]} | {str(f["id"]) for f in flows if f.get("core")}
        acc["frozen"] = [f for f in flows if str(f["id"]) in keep] + (
            [acc["new_flow"]] if acc["new_flow"] else [])
        save_json(self.ops.dir / "acceptance.json", acc)
        self._freeze({**s, "acceptance": acc}, tree)
        return {"go": "ok", **who, "acceptance": acc, "dispute": "",
                "feedback": [f"The acceptance test was rewritten after your objection: {problem}"]
                if problem else [],
                "note": f"{len(acc['checks'])} checks by {who['reviewer']}, "
                        f"journey {acc['flow_id'] or 'none'}"}

    def develop(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        turn = sum(1 for t in s.get("trail") or [] if t["step"] == "develop") + 1
        result, sentinel = (self.ops.dir / f"develop-{turn}.{x}" for x in ("json", "done"))
        before = self.ops.fingerprint(tree)
        down = set(s.get("down") or [])
        order = [s["coder"], *(b for b in agents.BACKENDS if b not in down)]
        for coder in dict.fromkeys(order):
            result.unlink(missing_ok=True)
            self.ops.code(coder, tree, develop_prompt(s, tree, result), sentinel)
            said = _read_result(result)
            if said or self.ops.fingerprint(tree) != before:
                break
            down.add(coder)
            self.ops.say(f"  {coder} wrote nothing and left no result; trying another")
        else:
            raise ToolDown("no coding AI did any work: " + ", ".join(sorted(down)))
        status, text = said.get("status") or "done", str(said.get("summary") or "")
        # The reviewer must still be somebody else after a switch of coder.
        reviewer = s["reviewer"]
        if reviewer == coder:
            reviewer = next((b for b in agents.BACKENDS if b != coder and b not in down), coder)
        base = {"coder": coder, "reviewer": reviewer, "independent": reviewer != coder,
                "down": sorted(down), "note": f"{coder}: {text[:200] or 'no summary'}"}
        if status == "blocked":
            return {**base, "go": "ask", "ask": {"question": text, "back": "develop"}}
        if status == "dispute":
            tries = dict(s.get("tries") or {})
            tries["dispute"] = tries.get("dispute", 0) + 1
            if tries["dispute"] > int((self.cfg.get("max_tries") or {}).get("dispute", 1)):
                return {**base, "go": "ask", "tries": tries, "ask": {
                    "question": f"The coder says the acceptance test is wrong: {text}",
                    "back": "develop"}}
            return {**base, "go": "dispute", "tries": tries, "dispute": text}
        if self.ops.fingerprint(tree) == before and not s.get("feedback"):
            return {**base, "go": "stop", "outcome": "failed", "note": "the coder changed nothing"}
        put_back = self._freeze(s, tree) + [
            f"unit test {Path(t).name}" for t in self._undo_tests(s, tree)]
        if put_back:
            base["note"] += " | restored: " + ", ".join(put_back)
        return {**base, "go": "ok", "feedback": []}

    def gates(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        rc, _, out = self.ops.cli("verify", self.ops.project.name, "--worktree", str(tree),
                                  "--task-spec", s["spec"], "--skip-walks")
        if rc == 0:
            return {"go": "ok", "note": "all gates before the device pass"}
        return self._fix(s, "gates", [_tail(out, "GATES WITHOUT WALKS")])

    def review(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        diff, cut = review_mod.collect_diff(tree, s["base"])
        verdict, who = self._judge(s, review_mod.review_prompt(
            self._task(s), self.ops.law(), s["acceptance"]["checks"], diff, cut,
            s.get("findings") or [], s.get("owed") or []), review_mod.parse_verdict)
        verdict["cut"] = cut
        n = sum(1 for t in s.get("trail") or [] if t["step"] == "review") + 1
        save_json(self.ops.dir / f"review-{n}.json", {**verdict, **who, "at": now_iso()})
        base = {**who, "verdict": verdict, "findings": verdict["findings"]}
        note = f"{who['reviewer']}: {verdict['verdict']} — {verdict['note'][:200]}"
        if verdict["verdict"] == "ship" or self.cfg.get("review") == "advisory":
            return {**base, "go": "ok", "note": note}
        lines = [f"[{f.get('severity')}] {f.get('file')}: {f['what']}"
                 + (f" ({f['why']})" if f["why"] else "")
                 for f in verdict["findings"]] or [verdict["note"]]
        if verdict["verdict"] == "block":
            return {**base, "go": "ask", "note": note, "ask": {
                "question": f"The reviewer blocked this change: {verdict['note']} "
                            + " ".join(lines)[:600], "back": "develop"}}
        return {**base, "note": note, **self._fix(
            s, "review", ["An independent reviewer found:\n" + "\n".join(lines)])}

    def walk(self, s: RunState) -> dict:
        acc = s["acceptance"]
        tree, eyes = self.ops.ensure_tree(s), self._eyes(s)
        if not acc["needs_device"]:
            return {"go": "ok", "note": "nothing a phone runs"}
        # The change's own journey goes LAST: the flow gate reads the newest walk.
        ids = [f for f in self.ops.core_unproven(tree) if f != acc["flow_id"]] + [acc["flow_id"]]
        for fid in ids:
            for attempt in (1, 2):
                rc, _, out = self.ops.cli("ux-flow", self.ops.project.name, "--worktree",
                                          str(tree), "--flow", fid, backend=eyes, timeout=2400)
                data = self.ops.walk_result(fid)
                # A device that broke is not an app that broke.
                broken = "✗ failed" in out or data.get("outcome") == "error" or not data
                if rc in (0, 2) or not broken:
                    break
                if attempt == 2:
                    raise ToolDown(f"the phone could not walk '{fid}': {out[-300:]}")
            if rc == 2:
                return {"go": "ask", "note": f"'{fid}' needs a person", "ask": {
                    "question": f"The walk '{fid}' needs you: {data.get('unblock') or out[-300:]}",
                    "back": "walk"}}
            if rc:
                why = str(data.get("reason") or data.get("verdict") or out[-400:])
                return {"note": f"'{fid}' failed", **self._fix(s, "walk", [
                    f"On a real device the journey '{fid}' did not finish: {why}\n"
                    f"Steps: {json.dumps(data.get('steps') or [], ensure_ascii=False)[:1500]}"])}
        return {"go": "ok", "note": f"walked {', '.join(ids)} (judge {eyes})"}

    def verify(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        rc, _, out = self.ops.cli("verify", self.ops.project.name, "--worktree", str(tree),
                                  "--task-spec", s["spec"])
        if rc == 0:
            return {"go": "ok", "note": "VERIFY: PASS"}
        return self._fix(s, "verify", [_tail(out, "VERIFY: FAIL")])

    def release(self, s: RunState) -> dict:
        tree = self.ops.ensure_tree(s)
        sha = self.ops.pushed_release(s, tree)
        if sha:  # an earlier attempt pushed it: wait for that build, never push another
            version, ci = self.ops.await_release(sha)
            good = ci == "success"
            return {"go": "ok" if good else "stop", "version": version, "commit": sha,
                    "outcome": "shipped" if good else "failed",
                    "note": f"v{version} was already pushed; CI {ci}"}
        rc_call, why = release_candidate(s)
        rc, stdout, out = self.ops.cli("release", self.ops.project.name, "--worktree", str(tree),
                                       "--task-spec", s["spec"], "--rc", rc_call, timeout=9000)
        try:
            res = agents.extract_json(stdout)
        except ValueError:
            res = {}
        if rc == 0 and res.get("delivered"):
            return {"go": "ok", "outcome": "shipped", "version": str(res.get("version") or ""),
                    "commit": str(res.get("commit") or ""),
                    "note": f"v{res.get('version')} on internal testing; "
                            f"release candidate: {rc_call} ({why})"}
        error = str(res.get("error") or res.get("reason") or out[-400:])
        tries = dict(s.get("tries") or {})
        if error.startswith("verify gate") and not tries.get("reverify"):
            return {"go": "verify", "tries": {**tries, "reverify": 1}, "note": error[:200]}
        return {"go": "stop", "outcome": "failed", "note": "release: " + error[:300],
                "version": str(res.get("version") or ""), "commit": str(res.get("commit") or "")}

    def ask(self, s: RunState) -> dict:
        question = s["ask"]["question"]
        if self.ops.unattended:
            return {"go": "stop", "outcome": "blocked", "note": question[:500]}
        from langgraph.types import interrupt
        answer = str(interrupt(s["ask"])).strip()
        if answer.lower() in STOP_WORDS:
            return {"go": "stop", "outcome": "blocked", "note": question[:500]}
        return {"go": s["ask"]["back"], "note": f"answered: {answer[:200]}",
                "feedback": [f"A person answered your question ({question[:300]}): {answer}"]}

    def finish(self, s: RunState) -> dict:
        outcome = s.get("outcome") or "failed"
        if s.get("worktree") and outcome in ("shipped", "failed", "blocked"):
            argv = ["record", self.ops.project.name, "--result", outcome,
                    "--task-spec", s["spec"], "--note", f"graph: {s.get('note', '')}"[:500]]
            if s.get("version") and outcome == "shipped":
                argv += ["--version", s["version"], "--commit", s.get("commit") or ""]
            rc, _, out = self.ops.cli(*argv)
            if rc:
                raise ToolDown("record failed: " + out[-300:])
            urgent = str((s.get("verdict") or {}).get("critical") or "")
            if outcome == "shipped" and urgent and release_candidate(s)[0] == "yes" \
                    and self._task(s).get("type") == "bugfix":
                self.ops.cli("rc", self.ops.project.name, "--version", s["version"],
                             "--yes", "--critical", "--note", urgent[:300])
        if outcome == "blocked" and self.ops.unattended and s.get("ask"):
            self.ops.cli("mail", "ask", self.ops.project.name, "--title",
                         f"{s.get('task_id')} is blocked", "--question", s.get("note") or "",
                         "--why", "the graph run stopped on a question only a person can answer")
        return {"go": "shipped" if outcome == "shipped" else "other", "outcome": outcome,
                "note": s.get("note") or ""}

    # -- after the build: each question has a recorded rule, and code asks it.
    # A failure here never turns a shipped build into a failed one; it is listed.

    def assets(self, s: RunState) -> dict:
        rc, _, out = self.ops.cli("storefront-scenes", self.ops.project.name, "--refresh")
        said = re.search(r"PLAY UPLOAD (DUE|NOT DUE): (.*)", out)
        if rc or not said:
            note = "store pictures could not be checked: " + out.strip()[-200:]
            return {"go": "not_due", "note": note, "left": [note]}
        return {"go": "due" if said[1] == "DUE" else "not_due", "note": said[2][:200]}

    def publish(self, s: RunState) -> dict:
        rc, _, out = self.ops.cli("store-publish", self.ops.project.name, "--yes")
        if rc:
            note = "store pictures were not published: " + out.strip()[-300:]
            return {"go": "ok", "note": note, "left": [note]}
        return {"go": "ok", "note": "Play listing updated"}

    def production(self, s: RunState) -> dict:
        """The owner's recorded rules, asked without --yes: nothing is sent here."""
        _, _, out = self.ops.cli("autopromote", self.ops.project.name, "--run")
        said = [x for x in out.splitlines() if x.startswith("AUTOPROMOTE:")]
        why = (said[-1][13:] if said else "Play did not answer; " + out.strip()[-150:]).strip()
        return {"go": "due" if why.startswith("dry run") else "not_due", "note": why[:300]}

    def promote(self, s: RunState) -> dict:
        rc, _, out = self.ops.cli("autopromote", self.ops.project.name, "--run", "--yes")
        said = [x for x in out.splitlines() if x.startswith("AUTOPROMOTE:")]
        note = (said[-1] if said else out.strip()[-200:])[:300]
        return {"go": "ok", "note": note, "left": [note] if rc else []}

    def wrapup(self, s: RunState) -> dict:
        self.ops.cli("alarm", self.ops.project.name)
        self.ops.cli("emulators", self.ops.project.name)
        for x in s.get("left") or []:
            self.ops.say(f"  still open: {x}")
        return {}


def release_candidate(s: RunState) -> tuple[str, str]:
    """Computed from other people's results, never asked of the author."""
    v = s.get("verdict") or {}
    if v.get("verdict") != "ship":
        return "no", "no 'ship' from the reviewer"
    if not s.get("independent"):
        return "no", "reviewed by the coder's own vendor"
    if v.get("cut"):
        return "no", "the reviewer could not see the whole change"
    if any(str(f.get("severity")).lower() != "low" for f in v.get("findings") or []):
        return "no", "open findings above low"
    if not (s.get("acceptance") or {}).get("needs_device"):
        return "no", "nothing changed on the phone"
    return "yes", "independent review says ship and every walk passed"


def develop_prompt(s: RunState, tree: Path, result: Path) -> str:
    acc = s["acceptance"]
    todo = "\n\n".join(s.get("feedback") or [])
    fix = (f"\nTHIS IS A FIX ROUND. Your tree already holds the change. Fix exactly this, "
           f"nothing else:\n{todo}\n") if todo else ""
    owed = "\n".join("- " + o for o in s.get("owed") or [])
    if owed:
        fix += ("\nALSO PART OF THIS TASK (true before you started, and a gate refuses the change "
                f"until it is fixed; do only this much of it):\n{owed}\n")
    return f"""You are the developer for one task. Work only inside {tree}.
Read {TEAM_ROOT}/skills/dev-team/references/develop.md and the task spec {s['spec']}, then implement it.
The tree may hold unfinished work from an interrupted session: check `git status` and continue it.
{fix}
Somebody else already wrote the acceptance test. You cannot change it, and edits to it are undone:
{chr(10).join('- ' + c for c in acc['checks'])}
These exact words must be on screen during the journey '{acc['flow_id']}': {json.dumps(acc['observables'], ensure_ascii=False)}

This replaces the "Done" and "Stuck" sections of develop.md:
- Do NOT run devteam verify, ux-flow, web-walk, release, record or rc. Later steps do that.
- Do NOT edit walk.* in the task spec or that journey in docs/ux-flows.json.
- If the spec's context.design is blocked, answer the design first with the command it names.
- Unit tests are retired: do NOT write, edit or run any. New ones and edits are undone. If
  a signature you changed stops an old one compiling, delete that file and say so; leave one
  that only expects the old text. The phone walk, judged by somebody else, is the proof.
- Compile with the spec's context.build.compile and leave everything uncommitted.
- Last action: write {result} as JSON, nothing else in it:
  {{"status": "done", "summary": "<what changed, and what you could not do>"}}
  Use "blocked" with one question as the summary if only a person can unblock you.
  Use "dispute" with the reason if the acceptance test contradicts the task or cannot be met."""


def _read_result(path: Path) -> dict:
    try:
        return agents.extract_json(path.read_text())
    except (OSError, ValueError):
        return {}


def is_unit_test(rel: str) -> bool:
    if rel.endswith((".test.ts", ".test.tsx")):
        return True
    return (f"/{rel}".endswith(("Test.kt", "Tests.kt", "Test.java"))
            and any(f"/{d}/" in f"/{rel}" for d in TEST_DIRS)
            and Path(rel).name != "StorefrontScreenshotsTest.kt")


def _tail(out: str, marker: str) -> str:
    """The refusals a gate printed, without its whole log."""
    return (out.split(marker, 1)[1] if marker in out else out[-3000:]).strip(": \n")[:4000]


# ------------------------------------------------------------------ the runner --

def build(ops: Ops, saver=None, stop_before: str = ""):
    from langgraph.graph import END, START, StateGraph
    steps, g = Steps(ops), StateGraph(RunState)

    def timed(name: str):
        fn = getattr(steps, name)

        def node(s: RunState) -> dict:
            ops.say(f"▶ {name}")
            t0 = time.time()
            ops.used = []
            out = fn(s)
            row = {"step": name, "tokens": ops.used, "go": out.get("go") or "end", "at": now_iso(),
                   "s": round(time.time() - t0), "note": str(out.get("note") or "")[:300]}
            ops.say(f"  {name} → {EDGES.get(name, {}).get(row['go'], 'end')} "
                    f"({row['s']}s) {row['note'][:160]}")
            for u in ops.used:
                ops.say("    tokens: " + ", ".join(f"{k} {v:,}" if isinstance(v, int) else str(v)
                                                   for k, v in u.items()))
            return {**out, "trail": [row]}
        return node

    for name in STEPS:
        g.add_node(name, timed(name))
    g.add_edge(START, "preflight")
    for name, routes in EDGES.items():
        g.add_conditional_edges(name, lambda s: s["go"], routes)
    g.add_edge("wrapup", END)
    return g.compile(checkpointer=saver, interrupt_before=[stop_before] if stop_before else None)


def _paths(project: Path) -> tuple[Path, Path, Path]:
    root = pipeline_dir(project) / "graph"
    root.mkdir(parents=True, exist_ok=True)
    return root / "current.json", root / "checkpoints.sqlite", root / "lock"


def diagram() -> str:
    class _Null:
        cfg: dict = {}
        say = staticmethod(lambda *_: None)
    return build(_Null()).get_graph().draw_mermaid()  # type: ignore[arg-type]


def status(project: Path) -> str:
    current, db, _ = _paths(project)
    cur = load_json(current)
    if not cur:
        return "graph: no run yet"
    from langgraph.checkpoint.sqlite import SqliteSaver
    with SqliteSaver.from_conn_string(str(db)) as saver:
        snap = build(Ops(project, cur["run_id"]), saver).get_state(_cfg(cur["run_id"]))
    v = snap.values
    lines = [f"graph {cur['run_id']}: {cur['status']}"
             + (f", next step: {snap.next[0]}" if snap.next else f", {v.get('outcome')}")]
    lines += [f"  {t['step']:<11} {t['go']:<8} {t['s']:>5}s  {t['note'][:110]}"
              for t in v.get("trail") or []]
    if cur.get("question"):
        lines.append(f"  waiting for you: {cur['question']}")
    return "\n".join(lines)


def _cfg(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": 80}


# rc: 0 shipped/stopped where asked · 1 failed · 2 no work · 3 waiting for a person ·
#     4 blocked · 5 a tool is down, run the same command again
RC = {"shipped": 0, "failed": 1, "no_work": 2, "blocked": 4}


def run(project: Path, task_spec: str = "", answer: str = "", new: bool = False,
        stop_before: str = "", unattended: bool = False, coder: str = "",
        reviewer: str = "", ops_factory=Ops) -> int:
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command
    current, db, lock_path = _paths(project)
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print(f"graph: another graph run of {project.name} is active")
            return 5
        cur = load_json(current) or {}
        open_run = cur.get("status") in ("running", "waiting", "tool_down", "stopped")
        if open_run and task_spec and not new:
            print(f"graph: {cur['run_id']} is still open; continue it, or pass --new to drop it")
            return 5
        resume = open_run and not new
        # One attempt per night against a tool that stays dead, then give the slot back.
        if resume and cur["status"] in ("running", "tool_down"):
            cur["resumes"] = int(cur.get("resumes") or 0) + 1
            if unattended and cur["resumes"] > int(agents.config().get("max_resumes") or 3):
                print(f"graph: gave up on {cur['run_id']} after {cur['resumes'] - 1} resumes")
                resume = False
        if open_run and not resume:  # the dropped run's work is saved before it is forgotten
            old = ops_factory(project, cur["run_id"], unattended)
            with SqliteSaver.from_conn_string(str(db)) as saver:
                left = build(old, saver).get_state(_cfg(cur["run_id"])).values
            if left.get("worktree"):
                old.say(f"dropped {cur['run_id']}; its work: {old.park(left) or 'no tree left'}")
        if not resume:
            cur = {"run_id": f"{datetime.now():%Y%m%d-%H%M%S-%f}"[:-3], "started": now_iso()}
        ops = ops_factory(project, cur["run_id"], unattended, coder, reviewer)
        with SqliteSaver.from_conn_string(str(db)) as saver:
            app, cfg = build(ops, saver, stop_before), _cfg(cur["run_id"])
            feed: Any = {"run_id": cur["run_id"], "given_spec": task_spec, "trail": [], "left": []}
            if resume:
                snap = app.get_state(cfg)
                if cur["status"] == "waiting":
                    if not answer and not unattended:
                        print(f"graph: waiting for you: {cur['question']}\n"
                              f"  devteam graph {project.name} --answer \"<answer, or stop>\"")
                        return 3
                    feed = Command(resume=answer or "stop")
                elif snap.values:
                    feed = None
                if stop_before and snap.next and snap.next[0] == stop_before:
                    print(f"graph: already stopped before '{stop_before}'")
                    return 0
                ops.say(f"continuing {cur['run_id']} at {snap.next[0] if snap.next else 'start'}")
            save_json(current, {**cur, "status": "running", "question": ""})
            try:
                app.invoke(feed, cfg, durability="sync")
            except ToolDown as exc:
                s = app.get_state(cfg).values
                where = ops.park(s) if s.get("worktree") else ""
                save_json(current, {**cur, "status": "tool_down", "question": ""})
                ops.say(f"STOPPED, a tool is down: {exc}"
                        + (f"\n  work so far: {where}" if where else "")
                        + f"\n  continue from this step: devteam graph {project.name}")
                return 5
            snap = app.get_state(cfg)
            s = snap.values
            if snap.next:
                asks = [i.value for t in snap.tasks for i in t.interrupts]
                where = ops.park(s) if s.get("worktree") else ""
                question = asks[0]["question"] if asks else ""
                save_json(current, {**cur, "status": "waiting" if asks else "stopped",
                                    "question": question})
                ops.say((f"WAITING FOR YOU: {question}\n  devteam graph {project.name} "
                         "--answer \"<answer, or stop>\"" if asks else
                         f"stopped before '{snap.next[0]}' as asked; the next "
                         f"`devteam graph {project.name}` runs it")
                        + (f"\n  work so far: {where}" if where else ""))
                return 3 if asks else 0
            save_json(current, {**cur, "status": "done", "outcome": s["outcome"], "question": ""})
            ended = next((t["note"] for t in s["trail"] if t["step"] == "finish"), "")
            ops.say(f"{s['outcome'].upper()}: {ended}")
            return RC.get(s["outcome"], 1)
