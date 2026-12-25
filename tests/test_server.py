"""An app's server, changed with the app: its own tree, live before the phone, never lost."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import server


def sh(cwd, *argv):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def repo(root, name, **files):
    """A repository with an origin of its own."""
    sh(root, "git", "init", "-q", "--bare", "-b", "main", f"{name}.git")
    sh(root, "git", "clone", "-q", f"{name}.git", name)
    here = root / name
    sh(here, "git", "checkout", "-qB", "main")
    for rel, text in files.items():
        path = here / rel.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    sh(here, "git", "add", "-A")
    sh(here, "git", "commit", "-qm", "start")
    sh(here, "git", "push", "-q", "origin", "main")
    return here


class ServerTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                     "GIT_COMMITTER_EMAIL": "t@t"}.items():
            self.enterContext(mock.patch.dict("os.environ", {k: v}))
        self.app = repo(root, "app", **{"a.kt": "1"})
        self.back = repo(root, "back", **{"main.py": "x = 1\n", "docs__backend-contract.md": "# Contract\n"})
        self.profile = {"backend": {"repo": str(self.back), "deploy": "cat main.py; echo rev-2 is live"}}
        self.enterContext(mock.patch("team.server.profile_of", lambda _: self.profile))
        self.srv = server.prepare(self.app, "t1", self.app, lambda *_: None)
        self.tree = Path(self.srv["tree"])

    def main(self):
        return sh(self.back, "git", "ls-remote", "origin", "main").split()[0]

    def test_the_app_never_sees_the_servers_tree_and_an_app_without_one_gets_none(self):
        self.assertEqual(sh(self.app, "git", "status", "--porcelain"), "")
        self.assertEqual(server.files(self.srv), [])
        self.profile = {}
        self.assertEqual(server.prepare(self.app, "t2", self.app), {})

    def test_a_change_goes_to_main_then_live_and_is_written_down(self):
        (self.back / "main.py").write_text("the owner's unfinished work")
        (self.tree / "main.py").write_text("x = 2\n")
        self.assertEqual(server.files(self.srv), ["main.py"])
        sha, moved = server.land(self.srv, "Two")
        server.push(self.srv)
        self.assertEqual((self.main(), moved, server.files(self.srv)), (sha, False, []))
        self.assertEqual(server.deploy(self.app, self.srv, "Two"), {"live": "rev-2 is live"})
        self.assertIn("rev-2 is live", sh(self.tree, "git", "show", "origin/main:docs/backend-contract.md"))
        self.assertEqual((self.back / "main.py").read_text(), "the owner's unfinished work")
        self.assertEqual(server.close(self.srv, lambda *_: None), "")
        self.assertNotIn("dt/t1", sh(self.back, "git", "ls-remote", "origin"))

    def test_a_failed_deploy_is_the_changes_fault_and_unfinished_work_is_kept(self):
        self.profile["backend"]["deploy"] = "echo no image; exit 1"
        (self.tree / "main.py").write_text("x = 3\n")
        self.assertIn("no image", server.deploy(self.app, self.srv, "Three")["failed"])
        self.assertEqual(server.close(self.srv, lambda *_: None), "dt/t1")
        server.restore(self.srv)
        self.assertEqual((self.tree / "main.py").read_text(), "x = 3\n")

    def test_main_moving_in_the_same_place_is_said_and_nothing_is_lost(self):
        (self.back / "main.py").write_text("x = 9\n")
        sh(self.back, "git", "commit", "-qam", "other")
        sh(self.back, "git", "push", "-q", "origin", "main")
        (self.tree / "main.py").write_text("x = 4\n")
        self.assertEqual(server.land(self.srv, "Four"), ("", True))
        self.assertEqual((self.tree / "main.py").read_text(), "x = 4\n")

    def test_only_a_failure_main_does_not_have_refuses(self):
        self.profile["backend"]["check"] = "grep -q bad main.py && echo 'FAILED t::new'; echo 'FAILED t::old'; exit 1"
        (self.tree / "main.py").write_text("x = 5\n")
        self.assertEqual(server.check(self.app, self.srv), "")
        (self.tree / "main.py").write_text("bad = 5\n")
        self.assertIn("FAILED t::new\n", server.check(self.app, self.srv))
        (self.tree / "main.py").write_text("x = = 5\n")
        self.assertIn("does not parse", server.check(self.app, self.srv))

    def test_database_files_and_new_routes_are_seen(self):
        (self.tree / "migrations").mkdir()
        (self.tree / "migrations/2.sql").write_text("alter table a add b int;")
        found, mark = server.migrations(self.srv)
        self.assertEqual((found, len(mark)), (["migrations/2.sql"], 16))
        (self.tree / "main.py").write_text('@app.get("/a/{id}")\n')
        server.land(self.srv, "R")
        server.push(self.srv)
        copy = server._clean_main(self.app, self.back)
        self.profile["backend"]["url"] = "https://x.test"
        for paths, gone in (({"/v1/a/{id}": {"get": {}}}, []), ({}, ["GET /a/{id}"])):
            self.assertEqual(server.missing_routes(self.app, copy, self.srv["base"],
                                                   lambda *_: (200, {"paths": paths})), gone)


if __name__ == "__main__":
    unittest.main()
