"""NEVER RUN OUT OF WORK — owner directive 2026-11-29.

"How can a company not have something to do with its product … we should never
run out of the work." Three of six apps idled for days because a built milestone
waiting on real users held the active pointer, later goals stayed locked behind
it, and an owner ask satisfied the plan gate on its own. These tests pin the
rules that replaced that dead end.
"""

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from team import closure, goals, mail, research  # noqa: E402


def _profile():
    return {"goals": {
        "vision": "Win users as the best routine app",
        "milestones": [
            {"id": "experience", "kind": "goal", "title": "A great experience",
             "children": [
                 {"id": "routine", "kind": "subgoal", "title": "A routine people keep",
                  "measures": [{"text": "Play shows the first honest reviews"}]},
             ]},
            {"id": "stay", "kind": "goal", "title": "Users stay",
             "children": [
                 {"id": "habit", "kind": "subgoal", "title": "Come back on day 7"},
             ]},
        ]}}


def _entry(advances, **over):
    e = {"type": "feature", "label": "day-seven-nudge", "reason": "retention",
         "problem": "users drop on day 3", "done_when": ["a day-7 nudge fires"],
         "advances": advances}
    e.update(over)
    return e


class AwaitingTest(unittest.TestCase):
    def test_awaiting_moves_the_active_pointer(self):
        prof, state = _profile(), {}
        self.assertEqual(goals.active_milestone(prof, state)["id"], "routine")
        goals.record_awaiting(state, "routine", "reviews need users", "test", 7)
        st = goals.status_of(prof, state)
        self.assertEqual(st["routine"], "waiting")
        self.assertEqual(goals.active_milestone(prof, state)["id"], "habit")
        self.assertEqual(st["experience"], "waiting")

    def test_an_expired_wait_is_judged_again(self):
        prof, state = _profile(), {}
        goals.record_awaiting(state, "routine", "reviews need users", "test", 7)
        past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat()
        state["goal_log"][-1]["recheck_at"] = past
        self.assertEqual(goals.active_milestone(prof, state)["id"], "routine")

    def test_wait_is_capped(self):
        state = {}
        until = goals.record_awaiting(state, "routine", "x", "test", 90)
        days = (dt.datetime.fromisoformat(until) - dt.datetime.now(dt.timezone.utc)).days
        self.assertLessEqual(days, goals.AWAITING_MAX_DAYS)

    def test_closure_keeps_the_gap_but_not_as_the_next_task(self):
        prof, state = _profile(), {}
        goals.record_awaiting(state, "routine", "reviews need users", "test", 7)
        rows = closure.gaps_from(prof, state, None)
        routine = next(r for r in rows if r["id"] == "routine")
        self.assertTrue(routine["waiting"])
        self.assertIn("WAITING", closure.format_audit(rows))


class GateTest(unittest.TestCase):
    def test_later_goal_opens_when_the_plan_parks_the_waiting_milestone(self):
        prof, state = _profile(), {}
        research_data = {"signals": {"ga4": {}}}
        result = {"queue": [_entry("habit")],
                  "milestone_verdict": {"id": "routine", "met": "awaiting",
                                        "evidence": "0 reviews; gate needs a 7-day streak",
                                        "recheck_days": 7}}
        self.assertIsNone(goals.validate_advances(result, prof, state,
                                                  research=research_data))
        # the validator must not have written the trial verdict into real state
        self.assertNotIn("goal_log", state)

    def test_a_plan_with_only_an_owner_ask_is_rejected(self):
        result = {"queue": [], "insights": {},
                  "issues_to_file": [{"title": "Decide the next direction", "body": "?"}]}
        err = research._validate(result, None)
        self.assertIsNotNone(err)
        self.assertIn("never replaces", err)

    def test_an_investigation_alone_is_rejected(self):
        result = {"queue": [{"type": "investigation", "label": "look", "reason": "why",
                             "target": "funnel", "effort_min": 210}],
                  "insights": {}}
        err = research._validate(result, None)
        self.assertIsNotNone(err)
        self.assertIn("no executable entry", err)

    def test_no_blanket_freeze_in_the_planner(self):
        src = Path(research.__file__).read_text()
        self.assertNotIn("no new domain features without owner", src.replace(
            "— \"no new domain features without owner sign-off\" —", ""))


class NoticeTest(unittest.TestCase):
    def test_a_milestone_notice_lapses_after_a_week(self):
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8)).isoformat()
        self.assertGreater(mail._age_days(old), 7)
        self.assertLess(mail._age_days(dt.datetime.now(dt.timezone.utc).isoformat()), 1)


if __name__ == "__main__":
    unittest.main()
