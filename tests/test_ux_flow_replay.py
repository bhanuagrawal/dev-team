"""A walk that already passed is replayed from its own path, and every model call
is metered.

2026-11-29: one release walked two journeys for 12 Sonnet image calls, most of
them choosing which labelled button to tap next on screens that had not changed.
The walk now (a) replays the path a JUDGED walk took, by control label, handing
over to the model only where the screen differs; (b) chooses from the screen's
words before paying for its picture; (c) carries the judge's verdict to a replay
that shows the same screens, so its findings stay open instead of being retired.
"""

import json
import tempfile
import unittest
from pathlib import Path

from team import ux_flow


FLOW = {"id": "deal", "goal": "open the deal page"}


def _targets(*labels):
    return [{"label": l, "x": 10, "y": 10 * i, "clickable": True, "editable": False}
            for i, l in enumerate(labels)]


def _steps():
    return [
        {"n": 1, "did": "typed the email", "then": "ok", "texts": ["Sign in"],
         "replay": {"action": "type", "field": "email", "text": "", "label": "Email"}},
        {"n": 2, "did": "tapped Offers", "then": "the screen changed",
         "texts": ["Offers", "Discover"],
         "replay": {"action": "tap", "label": "Offers"}},
        {"n": 3, "did": "tapped (unlabelled)", "then": "nothing changed — DEAD CONTROL",
         "texts": ["Offers"]},  # a dead tap moved nothing: never part of the path
        {"n": 4, "did": "reached the goal", "then": "ok",
         "texts": ["Waiting", "Agreed", "Handed over", "Done", "12 copies"],
         "replay": {"action": "done"}},
    ]


class SavedPath(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_judged_walk_saves_a_replayable_path_without_secrets(self):
        ok = ux_flow._save_path(self.dir, FLOW, _steps(), {},
                                {"verdict": "works", "defects": [{"line": "x"}]}, "abc")
        self.assertTrue(ok)
        data = json.loads((self.dir / ux_flow.PATH_FILE).read_text())
        self.assertEqual([s["action"] for s in data["steps"]], ["type", "tap", "done"])
        self.assertEqual(data["steps"][0]["field"], "email")
        self.assertNotIn("password", json.dumps(data))
        # a count changes run to run, so it is not part of what the screen "says"
        self.assertNotIn("12 copies", data["steps"][-1]["texts"])
        self.assertEqual(data["judgement"]["verdict"], "works")
        self.assertIsNotNone(ux_flow.load_path(self.dir, FLOW))

    def test_a_changed_goal_is_a_different_journey(self):
        ux_flow._save_path(self.dir, FLOW, _steps(), {}, {"verdict": "works"}, "abc")
        self.assertIsNone(ux_flow.load_path(self.dir, {**FLOW, "goal": "another goal"}))

    def test_unlabelled_tap_or_no_goal_is_not_saved(self):
        steps = _steps()
        steps[1]["replay"]["label"] = ""
        self.assertFalse(ux_flow._save_path(self.dir, FLOW, steps, {}, {}, ""))
        self.assertFalse(ux_flow._save_path(self.dir, FLOW, _steps()[:2], {}, {}, ""))


class ReplayDecision(unittest.TestCase):
    def test_tap_is_placed_by_label_not_index(self):
        d = ux_flow._replay_decision({"action": "tap", "label": "Offers"},
                                     _targets("Discover", "Scan Shelf", "offers"),
                                     [], FLOW, [])
        self.assertEqual(d["index"], 2)

    def test_a_missing_control_hands_over_to_the_model(self):
        self.assertIsNone(ux_flow._replay_decision(
            {"action": "tap", "label": "Offers"}, _targets("Discover"), [], FLOW, []))

    def test_done_needs_the_goal_screen_back(self):
        saved = ["waiting", "agreed", "handed over", "done"]
        here = ["Waiting", "Agreed", "Handed over", "Done", "3 copies"]
        self.assertEqual(ux_flow._replay_decision({"action": "done"}, [], here,
                                                  FLOW, saved)["action"], "done")
        self.assertIsNone(ux_flow._replay_decision({"action": "done"}, [], ["Sign in"],
                                                   FLOW, saved))

    def test_done_honours_declared_assert_text(self):
        flow = {**FLOW, "assert_text": ["Returned late"]}
        self.assertIsNone(ux_flow._replay_decision({"action": "done"}, [],
                                                   ["Waiting"], flow, ["waiting"]))
        self.assertIsNotNone(ux_flow._replay_decision({"action": "done"}, [],
                                                      ["Returned late"], flow, []))


class Metering(unittest.TestCase):
    def test_cost_adds_up_the_call_log(self):
        cost = ux_flow._cost([
            {"role": "nav", "model": "haiku", "image_bytes": 0, "est_in": 900, "out": 30},
            {"role": "nav", "model": "haiku", "image_bytes": 99000, "est_in": 1800, "out": 40},
            {"role": "judge", "model": "sonnet", "image_bytes": 200000, "est_in": 2500, "out": 400},
        ])
        self.assertEqual((cost["calls"], cost["text_calls"], cost["image_calls"]), (3, 1, 2))
        self.assertEqual(cost["by_model"], {"nav:haiku": 2, "judge:sonnet": 1})
        self.assertEqual(cost["est_in"], 5200)

    def test_both_prompt_shapes_format(self):
        common = dict(app="A", flow="f", goal="g", step=1, max_steps=5, history="",
                      filled="", screen="", credentials="", targets="  0: Offers",
                      dead="")
        with_eyes = ux_flow.DECIDE_PROMPT.format(
            **common, seeing=ux_flow.SEEING_IMAGE, reaction=ux_flow.REACTION_ASK)
        words_only = ux_flow.DECIDE_PROMPT.format(
            **common, seeing=ux_flow.SEEING_TEXT.format(words="  Offers"), reaction="")
        self.assertIn("screenshot IS the current screen", with_eyes)
        self.assertIn('"action": "look"', words_only)
        self.assertNotIn("reaction\" (see the shape", words_only)


if __name__ == "__main__":
    unittest.main()
