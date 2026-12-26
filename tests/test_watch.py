"""The owner can see what a run is doing (2026-12-26: "not in a black box")."""
import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from team import night, watch  # noqa: E402


class Plain(unittest.TestCase):
    def test_a_command_is_shown_without_its_folder_even_when_cut(self):
        self.assertEqual(watch.plain('  · Bash {"command": "cd /a/b/c; grep -rn \\"home\\" app'),
                         '    · runs grep -rn "home" app')

    def test_its_own_description_wins(self):
        self.assertEqual(watch.plain('  · Bash {"description": "Find the card", "command": "x"}'),
                         "    · runs Find the card")

    def test_files_and_team_tools_read_as_words(self):
        self.assertEqual(watch.plain('  · Read {"file_path": "/a/b/Home.kt"}'), "    · reads Home.kt")
        self.assertEqual(watch.plain("  · mcp__devteam__check {}"), "    · runs the gates")

    def test_walks_steps_and_words(self):
        self.assertEqual(watch.plain("[09:19:03] ~ ux-flow: step 2"), "    09:19:03 step 2")
        self.assertEqual(watch.plain("[09:04:02] ▶ develop"), "[09:04:02] ▶ develop")
        self.assertEqual(watch.plain("I'm checking the emulator."), "    I'm checking the emulator.")
        self.assertEqual(watch.plain("— walk"), "")


class Seen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name)
        self.graph = self.app / ".pipeline/graph"
        (self.graph / "r1").mkdir(parents=True)
        (self.graph / "current.json").write_text(json.dumps({"run_id": "r1"}))
        self.log = self.graph / "r1/run.log"

    def test_news_comes_once_and_waits_for_a_whole_line(self):
        self.log.write_text("old\n")
        place = watch.here(self.app)
        with self.log.open("a") as f:
            f.write("whole é\nhal")
        lines, place = watch.news(self.app, place)
        self.assertEqual(lines, ["    whole é"])
        with self.log.open("a") as f:
            f.write("f\n")
        self.assertEqual(watch.news(self.app, place)[0], ["    half"])

    def test_what_is_left_out_is_named(self):
        self.log.write_text("x\n" * (watch.MOST + 5))
        lines, _ = watch.news(self.app, {})
        self.assertEqual(len(lines), watch.MOST + 1)
        self.assertIn("5 earlier lines", lines[0])

    def test_of_a_traceback_only_the_error_is_shown(self):
        self.log.write_text('Traceback (most recent call last):\n  File "x.py", line 1\n    boot()\n'
                            "SystemExit: did not boot\nnext\n")
        self.assertEqual(watch.news(self.app, {})[0], ["    SystemExit: did not boot", "    next"])

    def follow(self, script: str, wait_s: float, by_night: bool = False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = night.follow(self.app, wait_s=wait_s, by_night=by_night, cmd=["/bin/sh", "-c", script])
        return rc, out.getvalue()

    def test_by_day_details_are_shown_once_and_nothing_is_lost(self):
        self.log.write_text("before this run\n")
        at = f"{time.strftime('%H:%M:%S')}"
        both = f"[{at}] ▶ develop"
        rc, said = self.follow(f"echo '{both}' | tee -a {self.log}; echo coder-says >> {self.log}; "
                               "sleep 3; echo QUESTION; exit 3", 1)
        self.assertEqual(rc, night.STILL)
        self.assertEqual(said.count("▶ develop"), 1)
        self.assertIn("coder-says", said)
        self.assertNotIn("before this run", said)
        self.assertIn("NOW: step `develop`", said)
        self.assertIn("tell the owner", said)
        rc, said = self.follow("exit 9", 20)
        self.assertEqual((rc, said.strip()), (3, "QUESTION"))

    def test_at_night_it_stays_short(self):
        rc, said = self.follow(f"echo coder-says >> {self.log}; echo step", 20, by_night=True)
        self.assertEqual((rc, said.strip()), (0, "step"))

    def test_watch_ends_with_the_run(self):
        self.log.write_text("one\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(watch.live(self.app, lambda: False), 0)
        self.assertIn("one", out.getvalue())


if __name__ == "__main__":
    unittest.main()
