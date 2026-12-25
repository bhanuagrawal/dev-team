"""After a launch: what Google shows decides, a settled answer is never asked again."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from team import launch, store_status
from team.core import state_of


class Launch(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
        (self.app / ".pipeline/graph").mkdir(parents=True)
        (self.app / ".pipeline/profile.json").write_text(json.dumps({"name": "app", "package": "a.b"}))
        self.shown, self.vitals = "1.2", {"status": "ok", "flagged": []}
        self.enterContext(mock.patch.object(launch, "store_page", lambda *a: (f'x[[["{self.shown}"]]]y', "")))
        self.enterContext(mock.patch.object(launch.research, "_play_vitals_pull", lambda *a: self.vitals))

    def sent(self, days, **more):
        at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        (self.app / ".pipeline/state.json").write_text(json.dumps(
            {"promotions": [{"at": at, "version": "1.2", "versionCodes": ["12"], **more}]}))

    def ask(self):
        return launch.check(self.app)["state"]

    def test_the_first_days_are_watched_and_then_settled(self):
        self.sent(1)
        self.assertEqual(self.ask(), "watching")
        self.sent(9)
        self.assertEqual(self.ask(), "well")
        self.assertEqual(self.ask(), "nothing")

    def test_waiting_becomes_late_and_an_answer_buys_time(self):
        self.shown = "1.1"
        self.sent(1)
        self.assertEqual(self.ask(), "waiting")
        self.sent(4)
        self.assertEqual(self.ask(), "late")
        self.assertEqual(launch.told(self.app, "it says In review")["state"], "waiting")
        self.assertEqual(launch.told(self.app, "Rejected: misleading claims")["state"], "rejected")
        self.assertEqual(store_status.read(self.app)["state"], "rejected")
        self.assertEqual(self.ask(), "nothing")

    def test_a_crash_is_news_once_and_only_when_no_plan_has_it(self):
        self.vitals = {"status": "ok", "flagged": ["12", "9"]}
        self.sent(1)
        self.assertEqual((self.ask(), self.ask()), ("crash", "nothing"))
        (self.app / ".pipeline/graph/troubles.json").write_text(json.dumps({"ids": ["crash:12"]}))
        self.sent(1)
        self.assertEqual(self.ask(), "well")
        self.assertIn("settled", state_of(self.app)["promotions"][0])


if __name__ == "__main__":
    unittest.main()
