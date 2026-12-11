"""Owner 2026-12-11: run days spread evenly over the cycle, and the gap kept."""
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from team import scheduler  # noqa: E402

APPS = ["A", "B", "C", "D", "E"]


class RunDaysTest(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.patches = [
            mock.patch.object(scheduler, "RUN_DAYS_PATH", d / "run-days.json"),
            mock.patch.object(scheduler, "LAST_RUN_PATH", d / "last-run.json"),
            mock.patch.object(scheduler, "every_days", lambda _n: 3),
            mock.patch.object(scheduler, "live_names", lambda ns: list(ns)),
        ]
        for p in self.patches:
            p.start()
        self.last = date(2026, 12, 10)
        for a in APPS:
            scheduler.mark_run(a, self.last)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_spread_evenly_and_no_gap_shortened(self):
        today = date(2026, 12, 11)
        scheduler.assign_days(APPS, today, keep=False)
        firsts = sorted(scheduler.next_run_day(a, today) for a in APPS)
        self.assertGreaterEqual(firsts[0], self.last + timedelta(days=3))
        per_day = [sum(1 for f in firsts if f == firsts[0] + timedelta(days=i))
                   for i in range(3)]
        self.assertEqual(sorted(per_day), [1, 2, 2])

    def test_runs_keep_the_cycle_and_never_meet_again(self):
        today = date(2026, 12, 11)
        scheduler.assign_days(APPS, today, keep=False)
        for i in range(30):
            d = today + timedelta(days=i)
            for a in APPS:
                if scheduler.is_due(a, d)[0]:
                    scheduler.mark_run(a, d)
        for a in APPS:
            self.assertTrue(all(g == 3 for g in scheduler.run_gaps(a)), scheduler.run_gaps(a))
            self.assertTrue(scheduler.gap_check(a)[0])

    def test_a_missed_day_is_caught_up_then_back_on_its_day(self):
        today = date(2026, 12, 11)
        scheduler.assign_days(["A"], today, keep=False)
        day = scheduler.next_run_day("A", today)
        scheduler.mark_run("A", day)
        missed = day + timedelta(days=3)
        due, why = scheduler.is_due("A", missed + timedelta(days=1))
        self.assertTrue(due, why)
        self.assertIn("catching up", why)
        scheduler.mark_run("A", missed + timedelta(days=1))
        self.assertEqual(scheduler.next_run_day("A", missed + timedelta(days=2)),
                         day + timedelta(days=6))
        self.assertFalse(scheduler.is_due("A", missed + timedelta(days=2))[0])

    def test_a_new_app_takes_the_least_used_day(self):
        today = date(2026, 12, 11)
        scheduler.assign_days(APPS[:4], today, keep=False)
        scheduler.assign_days(APPS, today)          # E is new; the others keep theirs
        days = [scheduler.anchor_of(a).toordinal() % 3 for a in APPS]
        self.assertEqual(sorted([days.count(p) for p in range(3)]), [1, 2, 2])


if __name__ == "__main__":
    unittest.main()
