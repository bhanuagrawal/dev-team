"""Which task a run builds, and that a joined task is as complete as the first."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import picker, review, work


def entry(label, **kw):
    return {"type": "bugfix", "label": label, "target": f"app/{label}.kt", "effort_min": 60,
            "advances": "m1", "law": "P1", "problem": f"{label} is broken",
            "done_when": [f"{label} works"], "not_in_scope": f"not {label}2", **kw}


class PickTest(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
        (self.app / ".pipeline").mkdir(parents=True)
        (self.app / "docs").mkdir()
        (self.app / "PRODUCT.md").write_text("# Law\n\n- **P1** Notes stay.\n- **P2** It is fast.\n")
        (self.app / ".pipeline/profile.json").write_text(json.dumps({"name": "app"}))
        self.held = ("", "")
        for name, fake in (("_held", lambda *_: self.held), ("_tidy", lambda _: []),
                           ("scan.scan_surfaces", lambda *_: self.surfaces)):
            self.enterContext(mock.patch(f"team.picker.{name}", fake))
        self.surfaces = []

    def pick(self, *queue, supervised=False, **state):
        (self.app / ".pipeline/state.json").write_text(json.dumps({"queue": list(queue), **state}))
        return picker.pick(self.app, supervised)

    def test_joined_tasks_arrive_whole_on_disk_and_in_every_prompt(self):
        got = self.pick(entry("a", clubs=["b"], whatsnew="A fixed"), entry("x"),
                        entry("b", law=["P2"], dependencies_added=["coil"], whatsnew="B fixed"))
        self.assertEqual(got["go"], "ok")
        task = json.loads(Path(got["spec"]).read_text())
        self.assertEqual(picker.title(task), "a + b")
        self.assertEqual(task["surface"]["targets"], ["app/a.kt", "app/b.kt"])
        self.assertEqual((task["law"], task["dependencies_added"], task["whatsnew"], task["effort_min"]),
                         (["P1", "P2"], ["coil"], "A fixed\nB fixed", 120))
        b = task["closes"][0]
        self.assertEqual((b["label"], b["targets"], b["advances"], b["done_when"], b["not_in_scope"], b["law"]),
                         ("b", ["app/b.kt"], "m1", ["b works"], "not b2", ["P2"]))
        self.assertEqual(review.cited(task), ["P1", "P2"])
        law = [{"id": "P1", "text": "stay"}, {"id": "P2", "text": "fast"}]
        exam = review.acceptance_prompt(task, law, [])
        self.assertIn("b works", exam)
        self.assertIn("carries 2 tasks", exam)
        self.assertIn("b works", review.review_prompt(task, law, ["c"], "diff", False, []))

    def test_what_may_not_join_is_left_and_named(self):
        got = self.pick(entry("a", clubs=["b", "c", "d"]), entry("b", law=""),
                        entry("c", platforms=["web"]), entry("d", risk="supervised"))
        self.assertNotIn("closes", got["task"])
        self.assertEqual([n.split(": ")[1] for n in got["notes"][:3]], [
            "not joined, it names no product rule", "not joined, it is for other clients",
            "not joined, it cannot be built now"])

    def test_no_rule_no_task(self):
        got = self.pick(entry("a", law=""))
        self.assertEqual((got["go"], got["label"]), ("law", "a"))
        self.assertFalse((self.app / ".pipeline/tasks").exists())

    def test_a_person_is_needed_only_when_nothing_else_is_left(self):
        self.surfaces = [{"label": "old", "status": "unanimated", "risk": "supervised"}]
        alone = entry("a", risk="supervised")
        self.assertEqual(self.pick(alone, entry("b"))["task"]["surface"]["label"], "b")
        self.assertEqual(self.pick(alone)["go"], "supervised")
        self.assertEqual(self.pick(alone, supervised=True)["task"]["surface"]["label"], "a")
        self.surfaces = []
        self.assertEqual(self.pick()["go"], "none")

    def test_after_a_failed_run_code_goes_first_with_what_was_joined(self):
        self.surfaces = [{"label": "m", "status": "unanimated"}]
        got = self.pick(entry("m", type="motion"), entry("a", clubs=["b"]), entry("b"),
                        last_run={"result": "failed"})
        self.assertEqual(picker.title(got["task"]), "a + b")

    def test_a_delivered_task_is_not_built_again(self):
        got = self.pick(entry("a"), entry("b"), shipped=[{"label": "a", "target": "app/a.kt"}])
        self.assertEqual(got["task"]["surface"]["label"], "b")

    def test_a_run_that_may_not_start_picks_nothing_and_the_owner_hears_why(self):
        self.held = ("goal", "no goal")
        with mock.patch("team.work.mail_waiting") as mail:
            self.pick(entry("a"))
            self.assertEqual(work.pick(self.app)["go"], "goal")
        mail.assert_called_once()

    def test_the_exam_grows_with_the_tasks_and_every_task_must_show(self):
        flows = [{"id": "f"}]
        exam = {"checks": [str(i) for i in range(20)], "observables": ["one one"], "flow": {"use": "f"}}
        self.assertEqual(len(review.parse_acceptance(json.dumps(exam), flows)["checks"]), 8)
        with self.assertRaises(ValueError):
            review.parse_acceptance(json.dumps(exam), flows, 2)
        exam["observables"] = [f"word {i}" for i in range(6)]
        self.assertEqual(len(review.parse_acceptance(json.dumps(exam), flows, 2)["checks"]), 12)
        with self.assertRaises(ValueError):
            review.parse_acceptance(json.dumps(exam), flows)


if __name__ == "__main__":
    unittest.main()
