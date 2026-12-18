"""A pinned owner request keeps the head when the plan carries it forward."""
import unittest
from unittest import mock

from team import queue as q


class PinCarriedTest(unittest.TestCase):
    def test_carried_pin_stays_pinned_at_head(self):
        state = {"queue": [
            {"label": "owner-task", "pinned": True, "priority": "owner", "owner_request": "fix it"},
            {"label": "other", "priority": 1},
        ]}
        incoming = [{"label": "other", "priority": 1}, {"label": "owner-task", "priority": 2}]
        with mock.patch("team.scan.already_delivered", return_value=False):
            q.apply_plan(state, incoming)
        head = state["queue"][0]
        self.assertEqual(head["label"], "owner-task")
        self.assertTrue(head["pinned"])
        self.assertEqual(head["owner_request"], "fix it")
        self.assertEqual([e["label"] for e in state["queue"]], ["owner-task", "other"])

    def test_delivered_pin_is_not_resurrected(self):
        state = {"queue": [{"label": "done", "pinned": True}]}
        incoming = [{"label": "done", "priority": 1}]
        with mock.patch("team.scan.already_delivered", return_value=True):
            q.apply_plan(state, incoming)
        self.assertFalse(state["queue"][0].get("pinned"))


if __name__ == "__main__":
    unittest.main()
