"""scripts/nightly.sh: what one app's night starts, with a stand-in for the team."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from team import night, scheduler

ROOT = Path(__file__).resolve().parents[1]
CLI = """import os, sys
open(os.environ["SAID"], "a").write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("DUE", "1")) if sys.argv[1] == "due" else 0)
"""


class Nightly(unittest.TestCase):
    def night(self, runner: str, **env) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            team, said = Path(tmp) / "team-home", Path(tmp) / "said"
            (team / "scripts").mkdir(parents=True)
            (team / "team").mkdir()
            shutil.copy(ROOT / "scripts/nightly.sh", team / "scripts")
            (team / "cli.py").write_text(CLI)
            (team / "team/__init__.py").write_text("")
            (team / "team/verify.py").write_text("JAVA_HOME = '/java'")
            (team / "team/core.py").write_text("role_cfg = resolve_model = resolve_project = lambda *_: 'm'")
            (team / "team/scheduler.py").write_text(f"runner = lambda app: {runner!r}")
            (team / "team/night.py").write_text(
                "import os\nopened = lambda p: os.environ.get('OPEN') == '1'\n"
                "unfinished = lambda p, since: os.environ.get('LEFT') == '1'\n"
                "_files = lambda p: (0, '/dev/null')\n")
            session = Path(tmp) / "run-session"
            session.write_text('#!/bin/bash\necho "SESSION" >> "$SAID"\n')
            session.chmod(0o755)
            subprocess.run([str(team / "scripts/nightly.sh"), "SomeApp"], check=True, timeout=60, env={
                **os.environ, "SAID": str(said), "RUN_SESSION": str(session), **env})
            self.assertFalse((team / ".nightly.lock").exists())
            self.assertIn("nightly", (team / "logs/launchd.log").read_text())
            return said.read_text().splitlines()

    def test_a_run_day_has_an_orchestrator(self):
        """Owner, 2026-12-26: "The night work also used to start in a session"."""
        self.assertEqual(self.night("graph", DUE="0"), ["due SomeApp", "SESSION"])
        self.assertEqual(self.night("graph", DUE="1", OPEN="1"), ["due SomeApp", "SESSION"])

    def test_a_night_the_session_left_open_is_ended_by_the_graph(self):
        self.assertEqual(self.night("graph", DUE="0", LEFT="1"),
                         ["due SomeApp", "SESSION", "graph SomeApp --unattended"])

    def test_a_quiet_day_starts_no_session(self):
        self.assertEqual(self.night("graph", DUE="1"), ["due SomeApp", "graph SomeApp --unattended"])

    def test_a_retired_app_gets_nothing(self):
        self.assertEqual(self.night("graph", DUE="4"), ["due SomeApp"])
        self.assertEqual(self.night("session", DUE="4"), ["due SomeApp"])

    def test_any_other_app_keeps_its_session_and_daily_steps(self):
        said = self.night("session", DUE="0")
        self.assertIn("SESSION", said)
        self.assertIn("due SomeApp --mark", said)
        self.assertIn("digest --send", said)
        quiet = self.night("session", DUE="1")
        self.assertNotIn("SESSION", quiet)
        self.assertIn("mail send SomeApp", quiet)

    def test_the_switch_is_a_setting_per_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, profile in (("A", {"runner": "session"}), ("B", {})):
                (Path(tmp) / name / ".pipeline").mkdir(parents=True)
                (Path(tmp) / name / ".git").mkdir()
                (Path(tmp) / name / ".pipeline/profile.json").write_text(json.dumps(profile))
            self.assertEqual([scheduler.runner(f"{tmp}/{x}") for x in "ABC"], ["session", "graph", "graph"])


class Follow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name)

    def follow(self, script: str, wait_s: float, **kw) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = night.follow(self.app, wait_s=wait_s, cmd=["/bin/sh", "-c", script], **kw)
        return rc, out.getvalue()

    def test_a_long_run_is_followed_to_its_own_exit_code(self):
        rc, said = self.follow("echo one; sleep 2; echo two; exit 3", 0.5)
        self.assertEqual(rc, night.STILL)
        self.assertIn("STILL RUNNING", said)
        rc, said = self.follow("echo never started twice", 20, ask=["--answer", "yes"])
        self.assertEqual(rc, 3)
        self.assertIn("two", said)
        self.assertNotIn("one", said)
        self.assertIn("--answer was NOT passed on", said)
        self.assertEqual(self.follow("exit 0", 20)[0], 0)

    def test_a_run_that_ended_unseen_is_reported_and_not_started_again(self):
        self.assertEqual(self.follow("sleep 1; echo shipped; exit 0", 0.2)[0], night.STILL)
        time.sleep(1.5)
        rc, said = self.follow("exit 9", 20)
        self.assertEqual((rc, "shipped" in said), (0, True))
        self.assertEqual(self.follow("exit 9", 20)[0], 9)

    def test_what_is_left_after_the_session(self):
        now = time.time()
        self.assertTrue(night.unfinished(self.app, now, 1))
        self.follow("exit 0", 20)
        self.assertFalse(night.unfinished(self.app, now, 1))
        (self.app / ".pipeline/graph/current.json").write_text('{"status": "waiting"}')
        self.assertTrue(night.unfinished(self.app, now, 1))


if __name__ == "__main__":
    unittest.main()
