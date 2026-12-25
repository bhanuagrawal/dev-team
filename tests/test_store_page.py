"""The first store page: only its three files reach main, and nothing half-done does."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import store_page
from team.core import run

SCENES = [{"id": f"s{i}", "headline": f"Title {i}", "sub": "x", "composable": f"A{i}()"} for i in range(4)]


def git(cwd, *args):
    r = run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd)
    assert not r.returncode, r.stderr
    return r.stdout


class Page(unittest.TestCase):
    def setUp(self):
        box = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = box / "app"
        git(box, "init", "-qb", "main", "--bare", "up.git")
        git(box, "clone", "-q", str(box / "up.git"), "app")
        for k in ("name", "email"):
            git(self.app, "config", f"user.{k}", "t@t")
        (self.app / "docs").mkdir()
        (self.app / "docs/a.txt").write_text("a")
        (self.app / ".gitignore").write_text(".pipeline/\n")
        git(self.app, "checkout", "-qb", "main") if "main" not in git(self.app, "status") else None
        git(self.app, "add", "-A")
        git(self.app, "commit", "-qm", "one")
        git(self.app, "push", "-q", "origin", "main")
        (self.app / ".pipeline").mkdir()
        (self.app / ".pipeline/profile.json").write_text(json.dumps({"name": "app", "main_branch": "main"}))
        self.enterContext(mock.patch.object(store_page.worktrees, "copy_machine_local_inputs"))
        self.enterContext(mock.patch.object(store_page.preview, "load_spec", lambda tree, **k: (
            (tree / "docs/storefront.json").write_text(json.dumps({"scenes": SCENES})), {"scenes": SCENES})[1]))
        self.tree = store_page.start(self.app, print)

    def fill(self):
        path = self.tree / "docs/storefront-direction.json"
        said = json.loads(path.read_text())
        said.update(concept="c", copy_angle={s["id"]: "x" for s in SCENES}, evidence=[{"source": "x"}],
                    composition="The phone stands in the middle and the words stay above it.")
        said["palette"]["emphasis"] = "the button"
        path.write_text(json.dumps(said))

    def test_empty_judgements_are_refused_before_anything_renders(self):
        with mock.patch.object(store_page.preview, "render_previews") as render:
            self.assertTrue(any("concept" in w for w in store_page.check(self.app, self.tree, print)))
            render.assert_not_called()
            self.fill()
            render.return_value = {"status": "ERROR", "error": "no such screen"}
            self.assertIn("no such screen", store_page.check(self.app, self.tree, print)[0])

    def test_only_the_three_files_reach_main(self):
        self.assertEqual(len(store_page.gaps(self.app)), 3)
        self.fill()
        (self.tree / "docs/a.txt").write_text("changed by the session")
        where = store_page.land(self.app, self.tree, {"order": ["s0"]}, print)
        self.assertIn("main @", where)
        self.assertEqual(store_page.gaps(self.app), [])
        self.assertEqual(git(self.app, "show", "origin/main:docs/a.txt"), "a")
        self.assertFalse(self.tree.exists())

    def test_an_unfinished_page_is_kept_on_its_branch(self):
        self.assertIn("dt/store-page", store_page.land(self.app, self.tree, None, print))
        self.assertIn("dt/store-page", git(self.app, "ls-remote", "origin"))
        self.assertEqual(len(store_page.gaps(self.app)), 3)


if __name__ == "__main__":
    unittest.main()
