"""Official retirement (team/retire.py): the record, the refusal, the filters."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from team import retire, scheduler, report  # noqa: E402


def _project(root: Path, name: str) -> Path:
    p = root / name
    (p / ".pipeline").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(p)], check=True)
    (p / ".pipeline" / "profile.json").write_text(json.dumps({"name": name}))
    return p


class RetireTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = _project(self.tmp, "OldApp")
        self.live = _project(self.tmp, "LiveApp")
        # retire() must never touch the real launchd / promotion state here
        self.patches = [
            mock.patch("team.autopromote.provision"),
            mock.patch("team.scheduler.uninstall_launchd"),
            mock.patch("team.scheduler.forget_run"),
        ]
        self.mocks = [p.start() for p in self.patches]

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_retire_needs_the_owners_words(self):
        with self.assertRaises(SystemExit):
            retire.retire(self.app, requested_by="  ")
        self.assertFalse(retire.is_retired(self.app))

    def test_retire_records_and_tears_down(self):
        retire.retire(self.app, requested_by="drop it", why="no users")
        self.assertTrue(retire.is_retired(self.app))
        self.assertIn("no users", retire.line(self.app))
        provision, uninstall, forget = self.mocks
        self.assertFalse(provision.call_args.kwargs["on"])
        uninstall.assert_called_once_with("OldApp")
        forget.assert_called_once_with("OldApp")
        prof = json.loads((self.app / ".pipeline/profile.json").read_text())
        self.assertEqual(prof["retired_history"][-1]["action"], "retire")

    def test_unretire_brings_it_back_and_keeps_history(self):
        retire.retire(self.app, requested_by="drop it")
        retire.unretire(self.app, requested_by="bring it back")
        self.assertFalse(retire.is_retired(self.app))
        prof = json.loads((self.app / ".pipeline/profile.json").read_text())
        self.assertEqual([h["action"] for h in prof["retired_history"]],
                         ["retire", "unretire"])

    def test_lists_and_schedules_leave_a_retired_app_out(self):
        retire.retire(self.app, requested_by="drop it")
        with mock.patch.object(report, "PROJECTS_BASES", [self.tmp]):
            names = [p.name for p in report.projects()]
            self.assertEqual(names, ["LiveApp"])
            self.assertIn("OldApp", [p.name for p in report.projects(include_retired=True)])
        with mock.patch("team.core.PROJECTS_BASES", [self.tmp]):
            self.assertEqual(scheduler.live_names(["OldApp", "LiveApp"]), ["LiveApp"])
            self.assertEqual(list(scheduler.plan_schedule(["OldApp", "LiveApp"])), ["LiveApp"])


if __name__ == "__main__":
    unittest.main()
