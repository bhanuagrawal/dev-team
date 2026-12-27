"""`devteam graph`: the order, the limits and the separation of jobs, with fake AIs."""
import contextlib
import io
import json
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import agents, review
from team.agents import ToolDown

try:
    from team import graph
    import langgraph  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

ACC = {"needs_device": True, "checks": ["a saved note is listed"],
       "observables": ["Saved notes"], "flow": {"use": "open-notes"}}
SHIP = {"verdict": "ship", "findings": [], "note": "does the task",
        "rules": [{"id": "P1", "holds": "yes", "why": "local file"}]}
FIX = {"verdict": "fix", "findings": [{"severity": "high", "file": "a.kt", "what": "w",
                                       "why": "y"}], "note": "broken", "rules": SHIP["rules"]}
PERSON = {"decision": "tap allow on your phone", "why": "w", "needs": "phone"}
DECIDED = {"decision": "show the dash with the words under it", "why": "P1 stands",
           "needs": "nothing"}
CFG = {"reviewers": ["agy-sub", "claude-sub"], "review": "binding", "walk_judge": "reviewer",
       "vision_backends": ["agy-sub", "claude-sub"], "max_resumes": 2,
       "max_tries": {"gates": 2, "review": 2, "walk": 2, "verify": 2, "dispute": 1, "total": 4}}


def sh(cwd, *argv):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=True).stdout


PICKED = {"go": "ok", "why": "", "notes": [], "id": "t1", "title": "Dash"}


def walked(state, why=""):
    return {"state": state, "why": why, "steps": []}


def held(go):
    return {"go": go, "why": f"because {go}", "notes": []}


class Pure(unittest.TestCase):
    def test_reviewer_picks_first_up_and_dead_ones_are_skipped(self):
        who = agents.choose({"claude-sub": "", "agy-sub": "quota", "opencode-sub": ""},
                            {"reviewers": ["agy-sub", "claude-sub", "opencode-sub"]}, "claude-sub")
        self.assertEqual((who["coder"], who["reviewer"], who["independent"]),
                         ("claude-sub", "claude-sub", True))
        alone = agents.choose({"claude-sub": "", "agy-sub": "quota"}, {}, "agy-sub")
        self.assertEqual((alone["coder"], alone["reviewer"], alone["independent"]),
                         ("claude-sub", "claude-sub", True))
        with self.assertRaises(ToolDown):
            agents.choose({"claude-sub": "x"}, {})
        with self.assertRaises(ToolDown):
            agents.choose({"claude-sub": "", "agy-sub": "quota"}, {}, reviewer="agy-sub")

    def test_an_unreadable_verdict_is_never_a_ship(self):
        for bad in ("looks good to me", '{"verdict": "ok"}', '{"verdict": "fix"}',
                    '{"verdict": "fix", "findings": [{"severity": "high", "why": "y"}]}'):
            with self.assertRaises(ValueError):
                review.parse_verdict(bad)
        renamed = review.parse_verdict(json.dumps(
            {"verdict": "fix", "findings": [{"severity": "low", "issue": "no label"}]}))
        self.assertEqual(renamed["findings"][0]["what"], "no label")
        high = dict(SHIP, findings=FIX["findings"])
        self.assertEqual(review.parse_verdict("x " + json.dumps(high))["verdict"], "fix")

    def test_acceptance_is_validated(self):
        flows = [{"id": "open-notes"}]
        self.assertEqual(review.parse_acceptance(json.dumps(ACC), flows)["flow_id"], "open-notes")
        new = {"id": "first-note", "goal": "g" * 50, "fresh": True}
        self.assertIs(review.parse_acceptance(
            json.dumps({**ACC, "flow": {"new": new}}), flows)["new_flow"]["fresh"], True)
        for change in ({"checks": []}, {"observables": []}, {"flow": {"use": "nope"}},
                       {"flow": {"new": {"id": "open-notes", "goal": "g" * 50}}}):
            with self.assertRaises(ValueError):
                review.parse_acceptance(json.dumps({**ACC, **change}), flows)


@unittest.skipUnless(HAVE, "langgraph not installed (.venv/bin/python runs this)")
class Runs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "App"
        self.tree = Path(tmp.name) / "tree"
        (self.tree / "docs").mkdir(parents=True)
        (self.project / ".pipeline").mkdir(parents=True)
        (self.project / ".pipeline/research-prompt.txt").write_text("plan this")
        self.flow = {"id": "open-notes", "goal": "open the notes"}
        (self.tree / "docs/ux-flows.json").write_text(json.dumps({"flows": [self.flow]}))
        sh(self.tree, "git", "init", "-q")
        sh(self.tree, "git", "add", "-A")
        sh(self.tree, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
        self.base = sh(self.tree, "git", "rev-parse", "HEAD").strip()
        self.spec = self.project / "t1.json"
        self.spec.write_text(json.dumps({"id": "t1", "surface": {"label": "notes"}}))
        self.calls, self.asked, self.coded, self.resumed = [], [], [], []
        self.answers = {"acceptance": [ACC], "review": [SHIP], "decide": [PERSON]}
        self.owed: list = []
        self.gap = ""
        self.stones = [{"id": "m1", "title": "One", "finished": False, "why": "One"}]
        self.market, self.says = False, {}
        self.gone = False
        self.wrong, self.plan_says = {}, []
        well = {"ill": [], "text": "", "shell": [], "browser": []}
        self.does = {"health": [well], "admit": {"ok": True}, "order": "saved it",
                     "worktree": {"tree": str(self.tree), "base": self.base, "server": {}},
                     "gates": [[]], "verify": [[]], "deploy": {"live": "rev-2 is live"}, "record": "HANDOVER", "ask_owner": "sent",
                     "page_gaps": [[]], "page_start": str(self.tree), "page_check": [[]], "page_land": "main @ abc",
                     "pictures": [{"due": False, "first": False, "why": "Play already shows these frames"}],
                     "look_at_pictures": [[]], "publish_page": {"ok": True, "why": "published"},
                     "to_users": [{"due": False, "sent": False, "hand": False, "why": "too early"}],
                     "after_launch": [{"state": "nothing", "version": "", "note": "nothing was sent to users"}],
                     "tidy": {"checkout": "checkout: current", "alarms": []}, "night_mail": "mail: none", "report": "report: x",
                     "release": [{"delivered": True, "version": "1.2", "commit": "abc"}],
                     "walk": [walked("passed")],
                     "pick": PICKED, "checkup": {"passed": False, "failed": ["core-one: no ink"], "why": ""}}
        self.due, self.planning, self.stale = ("due", "by hand"), (True, "old"), []
        self.designs, self.news, self.chores = [{"state": "answered"}], [], []
        self.rcs, self.health = {}, {"claude-sub": "", "agy-sub": ""}
        self.coder_does, self.pushed, self.parked = [], "", 0
        self.days, self.clock = 0, 0
        self.look = "nothing: it is right as it is"  # what the orchestrator says about a rough run
        self.does.update(noticed="noted", team_copy=[["/copy", "abc"]], team_diff="+ a line", team_loosened="",
                         team_tests=[[]], team_merge="f00d", team_leave="team/learn-1")
        self.answers["second"] = [{"verdict": "ship", "loosens": False, "why": "solves the cause"}]
        self.opens = (True, [])  # the phone, and no website

    def ops(self):
        t = self

        class Fake(graph.Ops):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.cfg = CFG

            def cli(self, *argv, backend="", timeout=0):
                name = argv[0] + (" --skip-walks" if "--skip-walks" in argv else "")
                t.calls.append((name, argv, backend))
                queue = t.rcs.get(name) or [0]
                rc = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(rc, Exception):
                    raise rc
                out = t.says.get(name, "text")
                return rc, out, out

            def probe(self):
                return t.health

            def ask(self, backend, prompt, role="evaluator"):
                if role == "thinker":
                    return "{}"
                kind = "review" if "You are reviewing" in prompt else \
                    "request" if "The owner of an app asked" in prompt else \
                    "decide" if "You run an app team" in prompt else \
                    "second" if "You review a change an AI made to the pipeline" in prompt else \
                    "order" if "marketing lead" in prompt else "acceptance"
                t.asked.append((kind, backend, prompt))
                queue = t.answers[kind]
                a = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(a, Exception):
                    raise a
                return a if isinstance(a, str) else json.dumps(a)

            def session(self, backend, cwd, job, prompt, result, minutes, spec="", resume="", srv=None):
                if job != "develop":
                    t.chores.append(job)
                    return ""
                return self.code(backend, cwd, prompt, result, resume)

            def code(self, backend, tree, prompt, result, resume):
                t.coded.append((backend, prompt))
                t.resumed.append(resume)
                n = len(t.coded)
                act = t.coder_does[n - 1] if n <= len(t.coder_does) else {"status": "done"}
                if act is None:
                    return ""
                (tree / f"code{n}.kt").write_text(str(n))
                if act.get("tamper"):
                    (tree / "docs/ux-flows.json").write_text(json.dumps(
                        {"flows": [{"id": "open-notes", "goal": "do nothing"}]}))
                    task = json.loads(t.spec.read_text())
                    task["walk"] = {"flows": [], "observables": ["easy"]}
                    t.spec.write_text(json.dumps(task))
                result.write_text(json.dumps(
                    {"summary": "s", "status": "done", "release_candidate": "yes", **act}))
                return f"talk-{n}"

            def law(self):
                return [{"id": "P1", "text": "notes stay on the phone"}]

            def retired(self):
                return t.gone

            def run_due(self):
                t.days += 1
                return t.due

            def minutes(self):
                return t.clock

            def planning_due(self):
                return t.planning

            def do(self, name, *args, backend="", limit=0):
                if name == "gates":
                    name = "verify" if args[3] else "gates"
                t.calls.append((name, args, backend))
                got = t.does.get(name)
                if isinstance(got, list):
                    got = got.pop(0) if len(got) > 1 else got[0]
                if isinstance(got, Exception):
                    raise got
                return {**got, "spec": str(t.spec)} if name == "pick" else \
                    {**got, "base": t.base} if name == "worktree" else got

            def _did(self, name):
                t.calls.append((name, (name,), ""))
                if (t.rcs.get(name) or [0])[0]:
                    raise graph.StepFailed("no")

            def troubles(self):
                return t.wrong, []

            def research_rivals(self):
                self._did("competition")

            def audit_screens(self, eyes):
                self._did("ux-audit")

            def collect(self):
                self._did("collect")

            def judge_plan(self, answer):
                t.calls.append(("judge", ("judge",), ""))
                return t.plan_says.pop(0) if t.plan_says else ""

            def save_plan(self, answer):
                self._did("save-plan")

            def milestone(self):
                return t.stones.pop(0) if len(t.stones) > 1 else t.stones[0]

            def sources(self):
                return ["Google Analytics"], ["Play reviews"]

            def connect(self):
                return []

            def request_facts(self):
                return {"kinds": ["feature"], "milestones": [{"id": "m1"}], "rules": self.law()}

            def screens_due(self):
                return t.stale

            def design(self, spec, tree):
                return t.designs.pop(0) if len(t.designs) > 1 else t.designs[0]

            def moved(self, base, tree):
                return t.news

            def rebase(self, tree):
                return t.base

            def market_due(self):
                return t.market, "age"

            def rule_gap(self, spec):
                return t.gap, ["P1"]

            def owed(self, tree):
                return t.owed

            def flows(self, tree):
                return json.loads((tree / "docs/ux-flows.json").read_text())["flows"]

            def clients(self, s, tree):
                return t.opens

            def unwalkable(self, task):
                return [p for p in task.get("platforms") or [] if p == "ios"]

            def core_unproven(self, tree, client=""):
                return [] if client else ["core-one"]

            def ensure_tree(self, s):
                return t.tree

            def park(self, s):
                t.parked += 1
                return "dt/t1"

            def pushed_release(self, s, tree):
                return t.pushed

            def await_release(self, sha):
                return "1.2", "success"
        return Fake

    def go(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = graph.run(self.project, ops_factory=self.ops(), **kw)
            if rc == 3 and self.look and "HOW DID THIS RUN DO?" in out.getvalue():
                rc = graph.run(self.project, ops_factory=self.ops(), answer=self.look,
                               night=bool(kw.get("night")))
        self.out = out.getvalue()
        return rc

    def verbs(self):
        return [c[0] for c in self.calls]

    def recorded(self):
        return next((c[1] for c in self.calls if c[0] == "record"), None)

    def rough(self, look: str, **kw) -> int:
        """A run that failed a walk once, and what the orchestrator says about it."""
        self.look = look
        self.does["walk"] = [walked("passed"), walked("failed", "stuck"), walked("passed")]
        return self.go(coder="claude-sub", **kw)

    def test_a_smooth_run_is_looked_at_too(self):
        self.look = ""
        self.assertEqual(self.go(), 3)
        self.assertIn("- smooth: ended shipped", self.out)
        self.assertEqual(self.go(answer="nothing: all good"), 0)
        self.assertNotIn("team_copy", self.verbs())

    def test_a_run_that_did_not_execute_is_not_asked_about(self):
        self.look, self.due = "", ("not_due", "tomorrow")
        self.assertEqual(self.go(night=True), 2)
        self.assertNotIn("HOW DID THIS RUN DO?", self.out)

    def test_an_executed_no_work_run_is_asked_to_reflect(self):
        self.look = ""
        self.does["pick"] = [held("empty")]
        self.assertEqual(self.go(), 3)
        self.assertIn("HOW DID THIS RUN DO?", self.out)
        self.assertIn("- rough: ended no_work", self.out)
        self.assertEqual(self.go(answer="nothing: queue was empty"), 2)

    def test_the_team_changes_itself_and_somebody_else_reviews_it(self):
        self.assertEqual(self.rough("team: the walk must read the decision"), 0)
        self.assertIn("improve", self.chores)
        self.assertEqual([v for v in self.verbs() if v.startswith("team_")],
                         ["team_copy", "team_diff", "team_loosened", "team_tests", "team_diff", "team_merge", "team_leave"])
        self.assertEqual([b for k, b, _ in self.asked if k == "second"], ["agy-sub"])
        self.assertIn("Undo: git revert f00d", self.report_text())
        self.assertLess(self.verbs().index("release"), self.verbs().index("team_copy"))

    def report_text(self):
        return next(c[1][2] for c in self.calls if c[0] == "report")

    def test_what_would_check_less_waits_for_the_owner(self):
        for how in ("lock", "reviewer"):
            with self.subTest(how):
                self.setUp()
                if how == "lock":
                    self.does["team_loosened"] = "it changes team/doors.py, which only the owner may change"
                else:
                    self.answers["second"] = [{"verdict": "ship", "loosens": True, "why": "skips a walk"}]
                self.assertEqual(self.rough("team: stop walking the settings screen"), 0)
                self.assertNotIn("team_merge", self.verbs())
                self.assertIn("ask_owner", self.verbs())
                self.assertIn("not let in", self.report_text())

    def test_a_change_that_keeps_failing_is_dropped(self):
        self.does["team_tests"] = [["tests.test_x: broke"]]
        self.assertEqual(self.rough("team: make the walk faster somehow"), 0)
        self.assertEqual(self.chores.count("improve"), 3)
        self.assertNotIn("team_merge", self.verbs())
        self.assertIn("still fails after 2 fixes", self.report_text())

    def test_a_dead_tool_never_holds_up_the_report(self):
        for name in ("team_copy", "team_tests", "team_merge", "team_diff"):
            with self.subTest(name):
                self.setUp()
                self.does[name] = graph.StepFailed("git is broken")
                self.assertEqual(self.rough("team: make the walk faster somehow"), 0)
                self.assertIn("git is broken", self.report_text())

    def test_the_other_answers(self):
        self.assertEqual(self.rough("app: the update card covers the search box"), 0)
        self.assertIn("noticed", self.verbs())
        self.setUp()
        self.assertEqual(self.rough("owner: may the walks use your own account?"), 0)
        self.assertIn("ask_owner", self.verbs())
        self.setUp()
        self.assertEqual(self.rough("looks fine to me"), 3)
        self.look = ""
        self.assertIn("could not be used", self.out)
        self.assertEqual(self.go(answer="still no form"), 3)
        self.assertEqual(self.go(answer="and again"), 0)
        self.assertNotIn("team_copy", self.verbs())

    def test_at_night(self):
        self.assertEqual(self.rough("team: make the walk faster somehow", unattended=True), 0)
        self.assertNotIn("team_copy", self.verbs())
        self.assertIn("nobody looked back", self.report_text())

    def test_a_clean_run_ships_and_no_ai_marks_its_own_work(self):
        self.assertEqual(self.go(coder="claude-sub"), 0)
        self.assertEqual(self.verbs(), [
            "phones_before", "adapt", "health", "collect", "judge", "save-plan", "pick", "worktree",
            "gates", "walk", "walk", "verify", "release", "record",
                                        "page_gaps", "pictures", "to_users", "after_launch", "phones_after", "phones_before",  # it paused for "how did this run do?"
            "tidy", "phones_after", "report"])
        self.assertEqual({b for b, _ in self.coded}, {"claude-sub"})
        self.assertEqual({b for _, b, _ in self.asked}, {"agy-sub"})
        walks = [c for c in self.calls if c[0] == "walk"]
        self.assertEqual([c[1][1:] for c in walks], [("core-one", ""), ("open-notes", "")])
        self.assertEqual({c[2] for c in walks}, {"agy-sub"})
        release = next(c[1] for c in self.calls if c[0] == "release")
        self.assertEqual(release[2], "yes")
        self.assertIn("shipped", self.recorded())

    ASKED = {"kind": "feature", "advances": "m1", "why": "w", "verdict": "aligned",
             "law": ["P1"], "effect": "obeys"}

    def test_a_request_is_judged_by_admit_then_built_first(self):
        self.answers["request"] = [self.ASKED]
        self.assertEqual(self.go(request="let me export notes", coder="claude-sub"), 0)
        admit = next(c[1] for c in self.calls if c[0] == "admit")
        self.assertIn("let me export notes", admit)
        self.assertEqual(self.verbs()[2:4], ["admit", "pick"])  # no research, no planning
        self.assertEqual(self.asked[0][:2], ("request", "agy-sub"))

    def test_a_request_that_breaks_a_rule_is_not_built(self):
        self.answers["request"] = [{**self.ASKED, "effect": "contradicts"}]
        self.does["admit"] = {"ok": False, "who": "owner", "question": "P1 says notes stay on the phone"}
        self.assertEqual(self.go(request="sync notes to a server"), 4)
        self.assertNotIn("pick", self.verbs())
        self.assertEqual(self.coded, [])
        self.assertIn("P1 says notes stay", self.out)

    def test_a_blocked_change_is_decided_and_the_work_goes_on(self):
        block = {"verdict": "block", "findings": FIX["findings"], "note": "breaks P1",
                 "rules": SHIP["rules"]}
        self.answers.update(review=[block, SHIP], decide=[DECIDED])
        self.assertEqual(self.go(coder="claude-sub", unattended=True), 0)
        self.assertIn("show the dash with the words", self.coded[1][1])
        self.assertEqual([b for k, b, _ in self.asked if k == "decide"], ["agy-sub"])
        self.assertIn("decided for the owner: show the dash", self.out)

    def test_a_decision_about_a_journey_reaches_the_phone_check(self):
        """2026-12-26: "the update screen counts" went to the coder only, who may not touch the
        journey, so the next walk stopped at the same screen."""
        self.does["walk"] = [walked("passed"), walked("failed", "stuck at another app's update screen"),
                             walked("passed")]
        self.coder_does = [{}, {"status": "blocked", "summary": "does the update screen count?"},
                           {"tamper": True}]
        self.answers["decide"] = [{**DECIDED, "also_counts": {"open-notes": "The update screen counts."}}]
        self.assertEqual(self.go(unattended=True), 0)
        goal = json.loads((self.tree / "docs/ux-flows.json").read_text())["flows"][0]["goal"]
        self.assertTrue(goal.startswith("open the notes Decided "), goal)
        self.assertTrue(goal.endswith("The update screen counts."), goal)
        asked = next(p for k, _, p in self.asked if k == "decide")
        self.assertIn("These journeys failed on a phone", asked)

    def test_a_decision_may_only_add_to_a_journey_that_failed(self):
        for walked_flows in ((), [{"id": "other", "goal": "x"}]):
            with self.assertRaises(ValueError):
                graph.parse_decision(json.dumps({**DECIDED, "also_counts": {"open-notes": "x"}}), walked_flows)
        self.assertNotIn("also_counts", graph.decide_prompt("q", {}, []))

    def test_the_walker_does_every_step_a_journey_may_ask_for(self):
        """2026-12-26: a journey was written with 24 steps and the walker stopped at 16."""
        from team import ux_flow
        flow = {"new": {"id": "long-way", "goal": "g" * 50, "max_steps": 99}}
        for n in (1, 2, 3):
            task = {"closes": [{}] * (n - 1)}
            asked = int(re.search(r'"max_steps": (\d+)', review.acceptance_prompt(task, [], [])).group(1))
            got = review.parse_acceptance(json.dumps({"checks": ["c"], "observables": ["one", "two", "three"][:n],
                                                      "flow": flow}), [], n)["new_flow"]["max_steps"]
            self.assertLessEqual(max(asked, got), ux_flow.MAX_STEPS_CAP)

    def test_out_of_tries_asks_the_orchestrator(self):
        self.does["walk"] = [walked("passed"), *[walked("failed", "stuck")] * 3, walked("passed")]
        self.assertEqual(self.go(night=True), 3)
        self.assertIn("The coder is out of tries", self.out)
        self.assertNotIn("night_mail", self.verbs())  # the night is not over
        coded = len(self.coded)
        self.assertEqual(self.go(night=True, answer="retry: open-notes: the update screen counts as done"), 0)
        self.assertEqual(len(self.coded), coded)
        goal = json.loads((self.tree / "docs/ux-flows.json").read_text())["flows"][0]["goal"]
        self.assertTrue(goal.endswith("open-notes: the update screen counts as done"), goal)
        self.assertIn("night_mail", self.verbs())

    def test_the_orchestrator_can_send_it_back_drop_it_or_pass_it_on(self):
        for answer, rc in (("use the other field", 3), ("stop", 1), ("owner: allow the camera", 4)):
            with self.subTest(answer):
                self.setUp()
                self.does["gates"] = [["no"]]
                self.assertEqual(self.go(night=True), 3)
                coded = len(self.coded)
                self.assertEqual(self.go(night=True, answer=answer), rc)
                self.assertEqual(len(self.coded) - coded, 1 if rc == 3 else 0)
                self.assertEqual("ask_owner" in self.verbs(), rc == 4)
                if rc == 3:
                    self.assertIn("use the other field", self.coded[-1][1])

    def test_answers_do_not_go_on_forever(self):
        self.does["gates"] = [["no"]]
        self.assertEqual(self.go(night=True), 3)
        for want in (3, 3, 1):
            self.assertEqual(self.go(night=True, answer="again"), want)

    def test_deciding_cannot_go_round_forever(self):
        block = {"verdict": "block", "findings": FIX["findings"], "note": "breaks P1",
                 "rules": SHIP["rules"]}
        self.answers.update(review=[block], decide=[DECIDED])
        self.assertEqual(self.go(unattended=True), 4)
        self.assertEqual(len([1 for k, *_ in self.asked if k == "decide"]), 2)
        self.assertNotIn("release", self.verbs())

    def test_an_order_is_saved_and_nothing_is_built(self):
        self.answers["request"] = [{"order": {"do": "rule_add", "text": "no accounts"}}]
        self.assertEqual(self.go(request="add a rule: no accounts"), 0)
        self.assertEqual(self.verbs(), ["phones_before", "adapt", "order", "tidy", "phones_after", "report"])
        self.assertIn("SAVED: saved it", self.out)
        self.does["order"] = graph.StepFailed("order: P9 is not a clause")
        self.assertEqual(self.go(request="change rule 9"), 4)

    def test_an_order_that_misses_something_is_not_an_order(self):
        for bad in ({"do": "sell"}, {"do": "rule_change", "text": "x"},
                    {"do": "purpose", "stance": "both"}):
            with self.assertRaises(ValueError):
                graph.parse_request(json.dumps({"order": bad}))

    def test_only_bringing_it_back_can_be_asked_of_a_retired_app(self):
        self.gone = True
        self.answers["request"] = [self.ASKED]
        self.assertEqual(self.go(request="export"), 4)
        self.assertNotIn("admit", self.verbs())
        self.answers["request"] = [{"order": {"do": "unretire"}}]
        self.assertEqual(self.go(request="bring it back"), 0)

    def test_browser_work_is_put_to_the_orchestrator_and_the_run_goes_on(self):
        job = {"title": "add the reader in Analytics", "steps": ["open Admin"], "owner": []}
        self.does["health"] = [{**self.does["health"][0], "browser": [job]}]
        self.does["not_asked_lately"] = [[job["title"]], []]
        self.assertEqual(self.go(), 3)
        self.assertIn("open Admin", self.out)
        self.assertNotIn("pick", self.verbs())
        self.assertEqual(self.go(answer="added it"), 0)
        self.assertEqual(self.go(), 0)  # not asked again, only listed
        self.assertIn("needs a browser: add the reader", self.out)

    def test_a_misread_request_gets_one_correction(self):
        self.answers["request"] = [self.ASKED]
        self.does["admit"] = [{"ok": False, "who": "agent",
                               "question": "which milestone does this serve?"}, {"ok": True}]
        self.assertEqual(self.go(request="export"), 0)
        self.assertIn("which milestone", self.asked[1][2])

    def test_findings_reach_the_coder_and_the_limit_is_code(self):
        self.answers["review"] = [FIX, SHIP]
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.coded), 2)
        self.assertIn("a.kt: w (y)", self.coded[1][1])
        self.assertEqual(self.resumed, ["", ""], "a fix round starts a short new conversation")
        self.assertIn("FINDINGS FROM THE PREVIOUS ROUND", self.asked[-1][2])

    def test_a_change_that_never_passes_review_is_not_released(self):
        self.answers["review"] = [FIX]
        self.assertEqual(self.go(), 3)
        self.assertEqual(len(self.coded), 3)
        self.assertEqual(self.go(answer="stop"), 1)
        self.assertNotIn("release", self.verbs())
        self.assertNotIn("walk", self.verbs())
        self.assertIn("failed", self.recorded())

    def test_all_failures_together_share_one_total(self):
        self.does.update(gates=[["no string"], []], walk=[walked("failed", "no button")])
        self.answers["review"] = [FIX, FIX, SHIP]
        self.assertEqual(self.go(), 3)
        self.assertLessEqual(len(self.coded), 5)
        self.assertNotIn("release", self.verbs())

    def test_the_author_cannot_edit_the_exam(self):
        self.coder_does = [{"tamper": True}]
        self.assertEqual(self.go(), 0)
        self.assertEqual(json.loads((self.tree / "docs/ux-flows.json").read_text())["flows"],
                         [self.flow])
        self.assertEqual(json.loads(self.spec.read_text())["walk"],
                         {"flows": ["open-notes"], "observables": ["Saved notes"]})
        self.assertIn("restored: ", self.out)

    def test_the_author_cannot_write_or_rewrite_tests(self):
        d = self.tree / "app/src/androidUnitTest"
        d.mkdir(parents=True)
        for n in ("OldTest.kt", "GoneTest.kt", "FakeDao.kt"):
            (d / n).write_text("as it was")
        sh(self.tree, "git", "add", "-A")
        sh(self.tree, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tests")
        self.base = sh(self.tree, "git", "rev-parse", "HEAD").strip()
        real = self.ops

        def meddling():
            class Meddler(real()):
                def code(self, backend, tree, prompt, result, resume):
                    (d / "OldTest.kt").write_text("agrees with me")
                    (d / "NewTest.kt").write_text("agrees with me")
                    (d / "FakeDao.kt").write_text("new method")
                    (d / "GoneTest.kt").unlink()
                    return super().code(backend, tree, prompt, result, resume)
            return Meddler
        self.ops = meddling
        self.assertEqual(self.go(), 0)
        self.assertEqual({p.name: p.read_text() for p in d.iterdir()},
                         {"OldTest.kt": "as it was", "FakeDao.kt": "new method"})
        seen = next(p for k, _, p in self.asked if k == "review")
        self.assertNotIn("agrees with me", seen)
        self.assertIn("GoneTest.kt", seen)

    def test_an_old_problem_is_told_to_coder_and_reviewer_up_front(self):
        self.owed = ["the look is taken"]
        self.assertEqual(self.go(), 0)
        self.assertIn("the look is taken", self.coded[0][1])
        self.assertIn("the look is taken", next(p for k, _, p in self.asked if k == "review"))

    def test_words_already_in_the_app_are_sent_back_once(self):
        self.answers["acceptance"] = [dict(ACC, observables=["open the notes"]), ACC]
        self.assertEqual(self.go(), 0)
        self.assertEqual([a[0] for a in self.asked], ["acceptance", "acceptance", "review"])

    def test_a_dead_reviewer_stops_the_run_and_it_continues_there(self):
        self.answers["review"] = [ToolDown("quota")]
        self.assertEqual(self.go(), 5)
        self.assertEqual(self.parked, 1)
        self.assertNotIn("release", self.verbs())
        self.answers["review"] = [SHIP]
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.coded), 1, "the code was not written again")
        self.assertEqual(self.verbs().count("worktree"), 1)

    def test_a_dead_coder_is_replaced_and_fresh_review_still_runs(self):
        self.coder_does = [None, {"status": "done"}]
        self.assertEqual(self.go(coder="claude-sub"), 0)
        self.assertEqual([b for b, _ in self.coded], ["claude-sub", "agy-sub"])
        self.assertEqual([b for k, b, _ in self.asked if k == "review"], ["agy-sub"])

    def test_every_ai_down_builds_nothing(self):
        self.health = {"claude-sub": "quota", "agy-sub": "quota"}
        self.assertEqual(self.go(), 5)
        self.assertEqual((self.verbs(), self.coded), (["phones_before", "phones_after"], []))

    def test_a_block_waits_for_a_person_then_uses_the_answer(self):
        self.answers["review"] = [{"rules": SHIP["rules"], "verdict": "block", "findings": [], "note": "breaks P1"}, SHIP]
        self.assertEqual(self.go(), 3)
        self.assertIn("breaks P1", self.out)
        self.assertEqual(self.go(), 3, "still waiting without an answer")
        self.assertEqual(self.go(answer="keep it on the phone"), 0)
        self.assertIn("keep it on the phone", self.coded[-1][1])
        self.assertEqual(self.resumed, ["", "talk-1"], "the answer goes into the same conversation")
        self.assertNotIn("You are the developer", self.coded[-1][1])

    def test_a_conversation_that_cannot_go_on_starts_again_with_the_whole_task(self):
        self.answers["review"] = [{"rules": SHIP["rules"], "verdict": "block", "findings": [], "note": "breaks P1"}, SHIP]
        self.coder_does = [{}, None]
        self.assertEqual(self.go(), 3)
        self.assertEqual(self.go(answer="keep it on the phone"), 0)
        self.assertEqual(self.resumed, ["", "talk-1", ""])
        self.assertIn("You are the developer", self.coded[-1][1])
        self.assertIn("keep it on the phone", self.coded[-1][1])

    def test_a_question_rises_from_an_inner_graph_and_the_answer_goes_back_down(self):
        self.does["walk"] = [walked("person", "tap allow"), walked("passed")]
        self.assertEqual(self.go(), 3)
        self.assertIn("QUESTION FOR THE ORCHESTRATOR: The walk", self.out)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("next step: ask", graph.status(self.project))
        before = self.verbs()
        self.assertEqual(self.go(answer="allowed"), 0)
        self.assertEqual(self.verbs()[len(before):][:2], ["phones_before", "walk"], "it went on at the walk")
        self.assertEqual((len(self.coded), self.verbs().count("pick")), (1, 1))
        steps = [x.split()[0] for x in graph.status(self.project).splitlines()[1:]]
        self.assertEqual(steps.count("develop"), 1, "no row is written twice")
        self.assertEqual(steps.count("walk"), 2)

    def test_a_component_is_entered_and_left_only_as_the_tables_say(self):
        """No spare way in, no spare way out: what is drawn is what can happen."""
        self.assertEqual(sorted(n for g in graph.GROUPS.values() for n in g if n != "ask"),
                         sorted(set(graph.EDGES)))
        app = graph.build(self.ops()(self.project, "x"))
        for group, names in graph.GROUPS.items():
            left = {to[1:] for n in names for to in graph.routes(group, n).values() if to.startswith(">")}
            self.assertEqual(left, set(graph.EXITS[group]), f"{group}: outcomes")
            inside = {to for n in names for to in graph.routes(group, n).values() if not to.startswith(">")}
            self.assertTrue(inside <= set(names), f"{group}: {inside - set(names)} is in another component")
            self.assertEqual("ask" in names, group in graph.ASKS, group)
            self.assertTrue(1 <= len(graph.DOORS[group]) <= 2, f"{group}: doors {graph.DOORS[group]}")
            if len(names) > 1:
                branches = app.builder.nodes[group].runnable.builder.branches
                self.assertEqual({d for b in branches["__start__"].values() for d in b.ends},
                                 set(graph.DOORS[group]), group)

    def test_stop_ends_a_waiting_run_as_blocked(self):
        self.coder_does = [{"status": "blocked", "summary": "which colour?"}]
        self.assertEqual(self.go(), 3)
        self.assertEqual(self.go(answer="stop"), 4)
        self.assertIn("blocked", self.recorded())

    def test_nobody_to_ask_ends_blocked_and_is_mailed(self):
        self.coder_does = [{"status": "blocked", "summary": "which colour?"}]
        self.assertEqual(self.go(unattended=True), 4)
        self.assertIn("ask_owner", self.verbs())

    def test_a_wrong_exam_can_be_disputed_once(self):
        self.coder_does = [{"status": "dispute", "summary": "no such screen"}, {}]
        self.assertEqual(self.go(), 0)
        self.assertEqual([k for k, *_ in self.asked], ["acceptance", "acceptance", "review"])
        self.assertIn("no such screen", self.asked[1][2])

    def test_a_pushed_release_is_never_pushed_twice(self):
        self.does["release"] = [ToolDown("killed while waiting for CI")]
        self.assertEqual(self.go(), 5)
        self.pushed = "abc"
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.verbs().count("release"), 1)
        self.assertIn("1.2", self.recorded())

    def test_stop_before_release_holds_until_asked_again_without_it(self):
        self.assertEqual(self.go(stop_before="release"), 0)
        self.assertEqual(self.go(stop_before="release"), 0)
        self.assertNotIn("release", self.verbs())
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.verbs().count("release"), 1)

    def test_a_broken_phone_is_not_a_broken_app(self):
        self.does["walk"] = [walked("broken", "no device")]
        self.assertEqual(self.go(), 5)
        self.assertEqual(len(self.coded), 1)

    def test_new_saves_the_dropped_run(self):
        self.go(stop_before="release")
        self.parked = 0
        self.go(new=True, stop_before="think")
        self.assertEqual(self.parked, 1)

    def test_the_candidate_call_needs_a_clean_ship(self):
        s = {"candidate": {"answer": "yes"}, "verdict": SHIP, "independent": True, "acceptance": {"needs_device": True}}
        self.assertEqual(graph.release_candidate(s)[0], "yes")
        for bad in ({"verdict": FIX}, {"verdict": dict(SHIP, cut=True)},
                    {"verdict": dict(SHIP, findings=[{"severity": "medium"}])},
                    {"acceptance": {"needs_device": False}}):
            self.assertEqual(graph.release_candidate({**s, **bad})[0], "no", bad)

    def test_a_finished_milestone_opens_the_next_even_when_the_queue_is_full(self):
        self.planning = (False, "3 tasks ready")
        one, two = dict(self.stones[0], finished=True), dict(self.stones[0], id="m2", title="Two")
        self.stones = [one, one, two]
        self.assertEqual(self.go(), 0)
        self.assertIn("opened a new milestone, you are mailed: Two", self.out)
        self.assertIn("not connected: Play reviews", self.out)

    def test_no_rule_no_work_even_for_a_task_named_by_hand(self):
        self.gap = "names no product clause"
        self.assertEqual(self.go(task_spec=str(self.spec)), 4)
        self.assertEqual(self.coded, [])

    def test_a_broken_rule_goes_back_even_when_the_reviewer_says_ship(self):
        broken = dict(SHIP, rules=[{"id": "P1", "holds": "no", "why": "uploads the notes"}])
        self.answers["review"] = [broken, SHIP]
        self.assertEqual(self.go(), 0)
        self.assertIn("uploads the notes", self.coded[1][1])
        self.answers["review"] = [broken]
        self.calls.clear()
        self.assertEqual(self.go(), 3)
        self.assertNotIn("release", self.verbs())

    def test_every_rule_is_judged_by_name_and_the_served_one_is_shown_whole(self):
        law = [{"id": "P1", "text": "a", "detail": "the long part"},
               {"id": "P2", "text": "b", "detail": "not needed"}]
        with self.assertRaises(ValueError):
            review.parse_verdict(json.dumps(SHIP), law)
        said = review.review_prompt({"law": "P1"}, law, [], "diff", False, [])
        self.assertIn("the long part", said)
        self.assertNotIn("not needed", said)
        self.assertEqual(review.cited({"law": ["P3", "P12"]}), ["P3", "P12"])

    def test_the_real_rule_check(self):
        (self.project / "PRODUCT.md").write_text("- **P1** notes stay on the phone\n")
        (self.project / ".pipeline/profile.json").write_text('{"name": "App"}')
        real = graph.Ops(self.project, "r")
        for law, bad in (("P1", False), ("", True), ("P9", True)):
            self.spec.write_text(json.dumps({"surface": {"label": "x"}, "law": law}))
            self.assertEqual(bool(real.rule_gap(str(self.spec))[0]), bad, law)

    def test_the_planner_runs_only_when_needed(self):
        self.planning = (False, "3 tasks ready")
        self.assertEqual(self.go(), 0)
        self.assertNotIn("save-plan", self.verbs())
        self.calls.clear()
        self.does["pick"] = [held("none"), PICKED]  # the queue looked fine and nothing could be built
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.verbs().count("pick"), 2)
        self.assertIn("save-plan", self.verbs())
        self.calls.clear()
        self.rcs, self.market = {}, True  # new research always reaches the planner
        self.assertEqual(self.go(), 0)
        self.assertIn("save-plan", self.verbs())

    def test_trouble_wakes_the_planner_even_when_the_plan_is_young(self):
        self.planning, self.wrong = (False, "3 tasks ready"), {"screen:1": "broken screen 'offers'"}
        self.assertEqual(self.go(), 0)
        self.assertIn("save-plan", self.verbs())
        self.assertIn("broken screen 'offers'", self.out)

    def test_a_refused_plan_is_corrected_once_then_the_old_queue_stands(self):
        self.plan_says = ["no head task"]
        self.assertEqual(self.go(), 0)
        self.assertEqual((self.verbs().count("judge"), self.verbs().count("save-plan")), (2, 1))
        self.calls.clear()
        self.plan_says = ["no head task", "still none"]
        self.assertEqual(self.go(), 0)
        self.assertNotIn("save-plan", self.verbs())
        self.assertIn("refused twice: still none", self.out)

    def test_what_counts_as_trouble(self):
        from team import planner
        found = planner.troubles_in({
            "vitals": {"flagged": ["10191"]},
            "ci": {"last_conclusion": "failure", "runs": [{"databaseId": 7, "headBranch": "v1"}]},
            "ux": {"p0_blunders": [{"id": "UX-1", "screen": "offers", "line": "dead end"}]},
            "store_status": {"state": "rejected", "observed_at": "d", "note": "policy"}}, ["traction"])
        self.assertEqual(list(found), ["crash:10191", "ci:7", "screen:UX-1", "store:rejected:d",
                                       "unproven:traction"])
        self.assertEqual(planner.troubles_in({"ci": {"last_conclusion": "success"},
                                              "store_status": {"state": "in-review"}}, []), {})

    def test_a_node_that_breaks_is_named_and_its_words_reach_the_log(self):
        real = graph.Ops(self.project, "r")

        def broken():
            print("half way")
            raise SystemExit("no key")
        with self.assertRaisesRegex(graph.StepFailed, "collect: no key"):
            real.call("collect", broken, backend="agy-sub")
        self.assertIn("half way", real.log_path.read_text())

    def test_a_day_that_is_not_its_day_still_asks_about_production(self):
        self.due = ("not_due", "next run Friday")
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.verbs(), ["phones_before", "to_users", "after_launch", "tidy", "phones_after"])
        self.calls.clear()
        self.due = ("retired", "gone")
        self.assertEqual(self.go(), 2)
        self.assertNotIn("to_users", self.verbs())

    def test_side_jobs_run_only_when_there_is_something_to_do(self):
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.chores, [])
        self.assertNotIn("ux-audit", self.verbs())
        self.stale, self.news = ["Home"], [{"subject": "a fix by hand"}]
        self.designs = [{"state": "pending", "blocked": True}] * 2 + [{"state": "answered"}]
        well = self.does["health"][0]
        self.does["health"] = [{**well, "shell": ["back up the key"]}, well]
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.chores, ["unblock", "design"])
        self.assertIn("ux-audit", self.verbs())
        self.assertIn("now on main", self.out)

    def test_the_coder_calls_the_candidate_and_the_reviewer_can_only_say_no(self):
        for answer, verdict, want in (("no", SHIP, "no"), ("yes", SHIP, "yes"), ("yes", dict(
                SHIP, findings=[dict(FIX["findings"][0], severity="medium")]), "no")):
            self.calls.clear()
            self.coder_does = [{}] * len(self.coded) + [{"release_candidate": answer}] * 5
            self.answers["review"] = [verdict]
            self.go(coder="claude-sub")
            sent = next((c[1] for c in self.calls if c[0] == "release"), None)
            if sent:
                self.assertEqual(sent[2], want)
            else:
                self.assertEqual(want, "no")

    def test_a_red_delivery_is_repaired_twice_at_most(self):
        red = {"delivered": False, "commit": "abc", "error": "CI red"}
        self.does["release"] = [red]
        self.assertEqual(self.go(), 1)
        self.assertEqual(self.verbs().count("release"), 3)
        self.calls.clear()
        self.does["release"] = [{**red, "ci_blocked_by_billing": True}]
        self.assertEqual(self.go(), 1)
        self.assertEqual(self.verbs().count("release"), 1)

    def test_supervised_work_waits_for_a_person(self):
        self.does["pick"] = [held("supervised"), PICKED]
        self.assertEqual(self.go(), 3)
        self.assertEqual(self.go(answer="yes"), 0)
        self.assertEqual([c[1] for c in self.calls if c[0] == "pick"], [(False,), (True,)])
        self.calls.clear()
        self.does["pick"] = [held("supervised")]
        self.assertEqual(self.go(unattended=True), 2)

    def test_what_the_coder_noticed_reaches_the_planner(self):
        self.coder_does = [{"noticed": ["the menu overlaps"]}]
        self.assertEqual(self.go(), 0)
        note = self.recorded()[2]
        self.assertTrue(note.startswith(graph.NOTICED + " the menu overlaps"))

    def test_when_a_plan_still_stands(self):
        now = datetime.now(timezone.utc)
        sh(self.project, "git", "init", "-q")
        job = {"type": "bugfix", "label": "x", "target": "a.kt"}

        def ask(days=1, queue=(job,), runs=()):
            (self.project / ".pipeline/state.json").write_text(json.dumps({
                "queue": list(queue), "runs": list(runs), "plan_review": {
                    "at": (now - timedelta(days=days)).isoformat(), "for_run": 1}}))
            return graph.planning_due(self.project, 7)[0]
        self.assertFalse(ask())
        self.assertTrue(ask(days=9))
        self.assertTrue(ask(queue=()))
        self.assertTrue(ask(runs=[{"result": "failed"}]))
        self.assertTrue(ask(runs=[{"result": "shipped", "note": "noticed: y"}]))
        self.assertFalse(ask(days=9, queue=[{**job, "pinned": True}]))

    def test_a_rebase_keeps_the_change_or_leaves_the_tree_alone(self):
        def commit(tree, text, name="a.txt"):
            (tree / name).write_text(text)
            sh(tree, "git", "add", "-A")
            sh(tree, "git", "commit", "-qm", text)
        up, tree = self.tree.parent / "up", self.tree.parent / "wt"
        up.mkdir()
        sh(up, "git", "init", "-qb", "main")
        for k, v in (("user.name", "t"), ("user.email", "t@t")):
            sh(up, "git", "config", k, v)
        commit(up, "one")
        sh(up.parent, "git", "clone", "-q", str(up), str(tree))
        for k, v in (("user.name", "t"), ("user.email", "t@t")):
            sh(tree, "git", "config", k, v)
        real = graph.Ops(self.project, "r")
        (tree / "a.txt").write_text("mine")
        commit(up, "other", "b.txt")
        sh(tree, "git", "fetch", "-q")
        self.assertTrue(real.rebase(tree))
        self.assertEqual((tree / "a.txt").read_text(), "mine")
        self.assertTrue((tree / "b.txt").exists())
        commit(up, "theirs")
        sh(tree, "git", "fetch", "-q")
        self.assertEqual(real.rebase(tree), "")
        self.assertEqual((tree / "a.txt").read_text(), "mine")

    def test_research_store_and_production_run_only_when_due(self):
        self.assertEqual(self.go(), 0)
        for verb in ("competition", "publish_page"):
            self.assertNotIn(verb, self.verbs())
        self.assertEqual([c[1] for c in self.calls if c[0] == "to_users"], [()])

    def test_research_store_and_production_when_due(self):
        self.market = True
        self.does["pictures"] = [{"due": True, "first": False, "why": "a new frame"}]
        self.does["to_users"] = [{"due": True, "sent": False, "hand": False, "why": "v1.2 may go"},
                                 {"due": False, "sent": True, "hand": False, "why": "v1.2 sent to users"}]
        self.assertEqual(self.go(), 0)
        v = self.verbs()
        self.assertLess(v.index("competition"), v.index("collect"))
        self.assertLess(v.index("record"), v.index("publish_page"))
        self.assertEqual([c[1] for c in self.calls if c[0] == "to_users"], [(), (True,)])

    def test_a_failed_store_step_does_not_fail_the_release(self):
        self.does["pictures"] = [graph.StepFailed("no Gradle")]
        self.assertEqual(self.go(), 0)
        self.assertIn("still open", self.out)

    def test_the_first_store_page_is_written_ordered_and_looked_at(self):
        scenes = [{"id": f"s{i}", "headline": f"H{i}", "composable": "A()"} for i in range(4)]
        (self.tree / "docs/storefront.json").write_text(json.dumps({"scenes": scenes}))
        (self.project / ".pipeline/profile.json").write_text("{}")
        self.answers["order"] = [{"order": ["s2", "s0", "s1", "s3"], "rejected": []}]
        self.does |= {"page_gaps": [["no docs/storefront.json"], []], "page_check": [["s1: no headline"], []],
                      "pictures": [{"due": False, "first": True, "why": "first set"}]}
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.chores.count("page"), 2)  # corrected once
        order = next(c[1][1] for c in self.calls if c[0] == "page_land")
        self.assertEqual(order["order"], ["s2", "s0", "s1", "s3"])
        self.assertLess(self.verbs().index("look_at_pictures"), self.verbs().index("publish_page"))
        self.calls.clear()
        self.does |= {"page_gaps": [[]], "look_at_pictures": [["01.png: text cut off"]]}
        self.assertEqual(self.go(), 0)
        self.assertNotIn("publish_page", self.verbs())
        self.assertIn("text cut off", self.out)

    def test_a_crash_after_launch_starts_one_more_run(self):
        self.does["after_launch"] = [{"state": "crash", "version": "1.1", "note": "v1.1 crashes"}]
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.verbs().count("release"), 2)
        self.assertEqual(self.verbs().count("after_launch"), 2)

    def test_a_late_launch_asks_whoever_has_a_browser(self):
        late = {"state": "late", "version": "1.1", "note": "v1.1 was sent 4 days ago"}
        self.does["after_launch"] = [late, {**late, "state": "waiting"}]
        self.assertEqual(self.go(), 3)
        self.assertEqual(self.go(answer="stop"), 0)  # the release stands, nothing is recorded again
        self.assertEqual(self.verbs().count("record"), 1)
        self.assertEqual([c[1] for c in self.calls if c[0] == "after_launch"], [("",), ("stop",)])
        self.calls.clear()
        self.does["after_launch"] = [late]
        self.assertEqual(self.go(unattended=True), 0)
        self.assertIn("still open: v1.1 was sent", self.out)

    def test_the_run_ends_with_one_report(self):
        self.assertEqual(self.go(), 0)
        sent = [c[1] for c in self.calls if c[0] == "report"]
        self.assertEqual(len(sent), 1)
        for words in ("shipped v1.2", "HANDOVER", "THE WAY", "release: v1.2"):
            self.assertIn(words, sent[0][2])
        self.assertTrue(sent[0][3])
        self.calls.clear()
        self.due = ("not_due", "its day is Friday")
        self.go(unattended=True)
        self.assertNotIn("report", self.verbs())

    def test_a_quiet_night_still_mails_what_waits_for_the_owner(self):
        self.due = ("not_due", "its day is Friday")
        self.assertEqual(self.go(unattended=True), 2)
        self.assertEqual(self.verbs(), ["phones_before", "to_users", "after_launch", "tidy", "phones_after",
                                        "night_mail"])
        self.calls.clear()
        self.due = ("due", "by hand")
        self.assertEqual(self.go(coder="claude-sub"), 0)
        self.assertNotIn("night_mail", self.verbs())        # somebody drives: they read it

    def test_a_night_out_of_time_starts_nothing_long_and_goes_on_the_next_night(self):
        t = self

        class Fake(self.ops()):
            def do(self, name, *args, **kw):                # time runs out while the walk runs
                got = super().do(name, *args, **kw)
                if name == "walk":
                    t.clock = 91
                return got
        self.ops = lambda: Fake
        self.assertEqual(self.go(unattended=True), 5)
        self.assertIn("tonight's time is used up before 'verify'", self.out)
        self.assertEqual(self.verbs()[-3:], ["phones_after", "tidy", "night_mail"])
        self.assertEqual(self.parked, 1)
        self.calls.clear()
        self.clock, self.days = 0, 0
        self.assertEqual(self.go(unattended=True), 0)
        self.assertEqual(self.verbs()[:3], ["phones_before", "verify", "release"])
        self.assertEqual(self.days, 1)                      # finishing it counts as the app's day

    def test_a_release_is_followed_to_its_end_whatever_the_time(self):
        self.assertFalse(graph.LONG & {"release", "finish", "assets", "production", "wrapup"})
        self.assertTrue({"think", "develop", "walk"} <= graph.LONG)

    def test_checkup_and_replan_happen_once(self):
        self.does["pick"] = [held("checkup"), held("rebuild"), PICKED]
        self.assertEqual(self.go(), 0)
        self.assertEqual((self.verbs().count("checkup"), self.verbs().count("pick")), (1, 3))
        self.calls.clear()
        self.does["pick"] = [held("checkup")]
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.verbs().count("checkup"), 1)

    def test_what_counts_as_a_retired_test(self):
        for rel, want in (("web/tests/a.test.ts", True), ("app/src/test/java/ATest.kt", True),
                          ("app/src/test/java/StorefrontScreenshotsTest.kt", False),
                          ("app/src/main/java/SpeedTest.kt", False)):
            self.assertIs(graph.is_unit_test(rel), want, rel)

    def test_every_route_names_a_real_step(self):
        for group, names in graph.GROUPS.items():
            for name in names:
                self.assertTrue(set(graph.leads(group, name).values()) <= set(graph.STEPS), name)

    def with_server(self, *changes, sql=()):
        """The coder's change also touches the server; `changes` is what git says each time."""
        t, base = self, self.ops()
        t.landed, left = [], list(changes)

        class Two(base):
            def server_change(self, srv):
                return left.pop(0) if len(left) > 1 else left[0]

            def fingerprint(self, s, tree):
                return str(len(t.coded))

            def migrations(self, srv):
                return list(sql), "m1" if sql else ""

            def land(self, srv, title):
                t.landed.append(title)
                return ""

            def close_server(self, srv):
                return ""
        self.ops = lambda: Two
        self.does["worktree"] = {"tree": str(self.tree), "base": self.base,
                                 "server": {"tree": str(self.tree), "base": self.base, "repo": "r"}}

    def test_a_server_change_is_reviewed_and_live_before_the_phone_is_walked(self):
        self.with_server(["main.py"])
        self.does["deploy"] = [{"failed": "no image"}, {"live": "rev-2"}]
        self.assertEqual(self.go(coder="claude-sub"), 0)
        v = self.verbs()
        self.assertEqual((v.count("deploy"), v.index("deploy") < v.index("walk")), (2, True))
        self.assertIn("no image", self.coded[1][1])
        self.assertIn("THE APP'S SERVER", self.coded[0][1])
        self.assertIn("PART OF THIS CHANGE IS THE APP'S SERVER", self.asked[-1][2])

    def test_database_changes_wait_for_a_hand_and_a_failed_one_goes_back(self):
        self.with_server(["m/1.sql"], sql=["m/1.sql"])
        self.assertEqual(self.go(coder="claude-sub"), 3)
        self.assertNotIn("deploy", self.verbs())
        self.assertEqual(self.go(answer="the column exists"), 3)
        self.assertIn("the column exists", self.coded[1][1])
        self.assertEqual(self.go(answer="applied"), 0)
        self.assertEqual(self.verbs().count("deploy"), 1)

    def test_a_website_is_walked_too_and_its_words_are_not_the_coders(self):
        self.opens = (True, ["web"])
        self.spec.write_text(json.dumps({"id": "t1", "platforms": ["android", "web"]}))
        steps, t = [{"signin": True}, {"wait": "Notes"}], self
        base = self.ops()

        class Two(base):
            def code(self, backend, tree, prompt, result, resume):
                if t.coded:  # the first try forgot to say how to walk it
                    page = tree / "docs/ux-flows.json"
                    flows = json.loads(page.read_text())
                    flows["flows"][0]["web"] = {"steps": steps, "done_when": ["anything"]}
                    page.write_text(json.dumps(flows))
                return super().code(backend, tree, prompt, result, resume)
        self.ops = lambda: Two
        self.assertEqual(self.go(coder="claude-sub"), 0)
        self.assertEqual(len(self.coded), 2)
        self.assertIn("`web.steps`", self.coded[1][1])
        self.assertIn("website too", next(p for k, _, p in self.asked if k == "acceptance"))
        self.assertEqual(json.loads((self.tree / "docs/ux-flows.json").read_text())["flows"][0], {
            **self.flow, "platforms": ["android", "web"], "web": {"steps": steps, "done_when": ["Saved notes"]}})
        self.assertEqual([c[1][1:] for c in self.calls if c[0] == "walk"],
                         [("core-one", ""), ("open-notes", ""), ("open-notes", "web")])

    def test_a_client_nothing_here_can_open_is_refused_before_any_work(self):
        self.spec.write_text(json.dumps({"id": "t1", "platforms": ["ios"]}))
        self.assertEqual(self.go(), 2)
        self.assertNotIn("worktree", self.verbs())

if __name__ == "__main__":
    unittest.main()
