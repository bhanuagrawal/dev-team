"""team/learn.py: the team may change itself, inside limits code holds."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import learn

WHO = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class Copy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, WHO)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "root"
        self.sh("git", "init", "-q", "--bare", "-b", "main", str(self.tmp / "far"), cwd=self.tmp)
        self.sh("git", "init", "-q", "-b", "main", str(self.root), cwd=self.tmp)
        self.sh("git", "remote", "add", "origin", str(self.tmp / "far"))
        for rel, text in (("team/x.py", "a\nb\nc\n"), ("team/doors.py", "lock\n"), ("tests/test_x.py", "one\ntwo\n")):
            (self.root / rel).parent.mkdir(exist_ok=True)
            (self.root / rel).write_text(text)
        self.commit(self.root, "start")
        self.sh("git", "push", "-q", "-u", "origin", "main")
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        self.tree, self.base = learn.copy(self.run_dir, "r1", self.root)

    def sh(self, *argv, cwd=None):
        r = subprocess.run(argv, cwd=cwd or self.root, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def commit(self, at, msg):
        self.sh("git", "add", "-A", cwd=at)
        self.sh("git", "commit", "-qm", msg, cwd=at)

    def test_locks_limits_and_old_tests_are_the_owners(self):
        self.assertEqual(learn.loosened(self.tree, self.base), "")
        (self.tree / "team/x.py").write_text("a\nB\nc\n")
        (self.tree / "tests/test_x.py").write_text("one\ntwo\nthree\n")
        (self.tree / "tests/test_new.py").write_text("new\n")
        self.assertEqual(learn.loosened(self.tree, self.base), "", "adding a test is welcome")
        (self.tree / "tests/test_x.py").write_text("one\nTWO\n")
        self.assertIn("existing tests", learn.loosened(self.tree, self.base))
        (self.tree / "tests/test_x.py").unlink()
        self.assertIn("existing tests", learn.loosened(self.tree, self.base))
        self.sh("git", "reset", "-q", "--hard", cwd=self.tree)
        (self.tree / "team/doors.py").rename(self.tree / "team/doors2.py")
        self.assertIn("team/doors.py", learn.loosened(self.tree, self.base))
        self.sh("git", "reset", "-q", "--hard", cwd=self.tree)
        (self.tree / "team/big.py").write_text("x\n" * 700)
        self.assertIn("too big", learn.loosened(self.tree, self.base))

    def test_it_goes_on_top_of_a_main_that_moved_and_is_proved_again(self):
        (self.tree / "team/x.py").write_text("a\nb\nC\n")
        (self.root / "team/y.py").write_text("other\n")
        self.commit(self.root, "meanwhile")
        self.sh("git", "push", "-q")
        with mock.patch.object(learn, "run_tests", return_value=[]) as tests:
            sha = learn.merge(self.tree, "fix", "why")
        tests.assert_called_once()
        self.sh("git", "fetch", "-q")
        self.assertEqual(self.sh("git", "log", "--format=%s", "origin/main").split("\n"), ["fix", "meanwhile", "start"])
        self.assertEqual(learn.leave(self.tree, False, self.root), "")
        self.assertFalse(self.tree.exists())
        self.assertIn(sha, learn.refresh([], self.root))
        self.assertEqual((self.root / "team/x.py").read_text(), "a\nb\nC\n")
        self.assertEqual(learn.refresh([], self.root), "")

    def test_a_main_that_breaks_it_keeps_it_out(self):
        (self.tree / "team/x.py").write_text("mine\n")
        (self.root / "team/x.py").write_text("theirs\n")
        self.commit(self.root, "meanwhile")
        self.sh("git", "push", "-q")
        with self.assertRaises(RuntimeError):
            learn.merge(self.tree, "fix", "why")
        branch = learn.leave(self.tree, True, self.root)
        self.assertIn(branch, self.sh("git", "ls-remote", "origin"))
        self.assertEqual(self.sh("git", "log", "-1", "--format=%s", "origin/main"), "meanwhile")

    def test_the_code_does_not_change_under_a_run_at_work(self):
        import fcntl
        lock = self.tmp / "app/.pipeline/graph/lock"
        lock.parent.mkdir(parents=True)
        with lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIn("another run is at work", learn.refresh([self.tmp / "app"], self.root))
        self.assertEqual(learn.refresh([self.tmp / "app"], self.root), "")


class Answers(unittest.TestCase):
    def test_four_answers_and_no_other(self):
        self.assertEqual(learn.parse_answer("Team: the walk must read it"), ("team", "the walk must read it"))
        self.assertEqual(learn.parse_answer("nothing")[0], "nothing")
        for bad in ("I will fix it myself", "team: x", ""):
            with self.assertRaises(ValueError):
                learn.parse_answer(bad)

    def test_smooth_or_rough_is_said_first(self):
        def t(step, go="ok"):
            return {"step": step, "go": go, "note": "n", "s": 60}
        smooth = [t("develop"), t("review", "fix"), t("develop"), t("review"), t("walk")]
        self.assertTrue(learn.facts({"outcome": "shipped", "trail": smooth})[0].startswith("smooth"))
        self.assertTrue(learn.facts({"outcome": "shipped", "trail": [*smooth, t("walk", "fix")]})[0].startswith("rough"))
        self.assertTrue(learn.facts({"outcome": "failed", "trail": smooth})[0].startswith("rough"))
        self.assertEqual(learn.facts({"outcome": "no_work", "trail": []}), [])
        ran_no_work = [t("start", "due"), t("preflight"), t("judge", "pick"), t("pick", "empty")]
        got = learn.facts({"outcome": "no_work", "trail": ran_no_work})
        self.assertTrue(got[0].startswith("rough: ended no_work"))
        self.assertTrue(any("judge → pick" in row for row in got))

    def test_reflection_cap_stops_repeat_in_same_run(self):
        class Dummy(learn.Learn):
            ops = type("Ops", (), {"cfg": {"max_tries": {"learn": 1, "learn_fixes": 2}}})()
        d = Dummy()
        s = {"outcome": "shipped", "trail": [{"step": "develop", "go": "ok", "note": "n", "s": 60}], "tries": {"learn": 1}}
        self.assertEqual(d.facts(s)["go"], "not_due")
        self.assertIn("already reflected 1 time(s)", d.facts(s)["note"])


if __name__ == "__main__":
    unittest.main()
