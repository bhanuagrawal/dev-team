"""team/doors.py: app code ships through the graph, whichever tool or person types the command."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import agents, doors

FREE = {k: "" for k in (doors.RUN, doors.COMMAND, doors.BY_HAND)}


class Doors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "app"
        self.sh("git", "init", "-q", "--bare", str(Path(tmp.name) / "far"), cwd=tmp.name)
        self.sh("git", "init", "-q", "-b", "main", str(self.app), cwd=tmp.name)
        self.sh("git", "remote", "add", "origin", "../far")
        self.assertEqual(doors.guard(self.app), "")
        self.change("App.kt")
        self.assertEqual(self.push(), 0, "the first push of a new app")

    def sh(self, *argv, cwd=None, **env):
        return subprocess.run(argv, cwd=cwd or self.app, capture_output=True, text=True, env={
            **os.environ, **FREE, **env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})

    def change(self, rel):
        path = self.app / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(os.urandom(4)))
        self.sh("git", "add", "-A")
        self.sh("git", "commit", "-qm", rel)

    def push(self, ref="main", **env):
        got = self.sh("git", "push", "origin", ref, **env)
        self.said = got.stderr
        return got.returncode

    def test_app_code_reaches_main_only_from_a_run(self):
        self.change("App.kt")
        self.assertNotEqual(self.push(), 0)
        self.assertIn("App.kt may not go to refs/heads/main outside", self.said)
        self.assertIn("--request", self.said)
        self.assertEqual(self.push("main:refs/heads/dt/x"), 0, "a branch is nobody's release")
        self.assertEqual(self.push(**{doors.RUN: "r1"}), 0)
        self.sh("git", "tag", "v1.0")
        self.assertNotEqual(self.push("v1.0"), 0)
        self.assertEqual(self.push("v1.0", **{doors.BY_HAND: "do it by hand"}), 0)

    def test_papers_and_the_teams_own_commands_pass(self):
        self.change("docs/plan.html")
        self.change("PRODUCT.md")
        self.assertEqual(self.push(), 0)
        self.change("App.kt")
        self.assertEqual(self.push(**{doors.COMMAND: "publish"}), 0)

    def test_somebody_elses_check_is_left_alone(self):
        hook = self.app / ".git/hooks/pre-push"
        hook.write_text("mine")
        self.assertIn("left alone", doors.guard(self.app))
        self.assertEqual(hook.read_text(), "mine")

    def test_a_step_by_hand_is_refused(self):
        with mock.patch.dict(os.environ, FREE), mock.patch("team.scheduler.runner", return_value="graph"):
            self.assertIn("devteam graph App --request", doors.refusal("release", "App"))
            self.assertEqual(doors.refusal("release", "App", "do it by hand"), "")
            with mock.patch.dict(os.environ, {doors.RUN: "r1"}):
                self.assertEqual(doors.refusal("release", "App"), "")

    def test_the_coding_ai_does_not_get_the_runs_pass(self):
        seen = {}
        with mock.patch.dict(os.environ, {doors.RUN: "r1", doors.COMMAND: "graph"}), \
                mock.patch.object(agents.subprocess, "run", side_effect=lambda *a, **k: seen.update(k["env"]) or mock.Mock(returncode=0)):
            agents.code_session("claude-sub", self.app, "t", "p", self.app / "s", 1, self.app / "l", self.app / "m")
        self.assertFalse({doors.RUN, doors.COMMAND} & set(seen))


if __name__ == "__main__":
    unittest.main()
