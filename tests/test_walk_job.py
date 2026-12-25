"""What a walk says: about the app, about a broken phone, or that a hand is needed."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import graph, work


class WalkJob(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
        (self.app / "docs").mkdir(parents=True)
        (self.app / ".pipeline").mkdir()
        (self.app / "docs/ux-flows.json").write_text(json.dumps({"flows": [{"id": "f", "goal": "g"}]}))

    def phone(self, run=(), failed=(), problem=None):
        with mock.patch("team.ux_flow.run", lambda *a, **k: {"run": list(run), "failed": list(failed)}), \
                mock.patch("team.web_walk.walk_problem", lambda *a: problem):
            return work.walk(self.app, str(self.app), "f")

    def test_a_phone_walk(self):
        there = {"goal_reached": True, "outcome": "reached", "steps": [{"n": 1, "did": "tap", "sheet": "x"}]}
        self.assertEqual(self.phone([there]), {"state": "passed", "why": "", "steps": [{"n": 1, "did": "tap"}]})
        self.assertEqual(self.phone([there], problem="no ink")["state"], "failed")
        self.assertEqual(self.phone([{"outcome": "error", "reason": "adb"}])["state"], "broken")
        self.assertEqual(self.phone([{"outcome": "error", "unblock": "tap allow"}])["why"], "tap allow")
        self.assertEqual(self.phone(failed=[{"reason": "no emulator"}])["state"], "broken")

    def test_a_browser_walk(self):
        for reason, problem, state in (("every step ran", None, "passed"), ("step 2 failed", "x", "failed"),
                                       ("the browser failed: no chrome", "x", "broken")):
            with mock.patch("team.web_walk.walk", lambda *a, **k: {"reason": reason, "steps": []}), \
                    mock.patch("team.web_walk.walk_problem", lambda *a: problem):
                self.assertEqual(work.walk(self.app, str(self.app), "f", "web")["state"], state)

    def test_which_clients_a_change_is_opened_on(self):
        (self.app / ".pipeline/profile.json").write_text(json.dumps({"name": "app", "platforms": {
            "android": {"state": "shipping", "dir": "", "kind": "gradle"},
            "web": {"state": "shipping", "dir": "web", "kind": "node"},
            "ios": {"state": "dormant", "dir": "iosApp", "kind": "swift"}}}))
        spec = self.app / "t.json"
        ops = graph.Ops(self.app, "r")
        for rel in ("web/src/a.tsx", "app/src/main/A.kt"):
            (self.app / rel).parent.mkdir(parents=True)
            (self.app / rel).write_text("x")
        for named, files, want in (
                ([], [], (True, [])), ([], ["web/src/a.tsx"], (True, ["web"])),
                (["web"], ["web/src/a.tsx"], (False, ["web"])), (["android", "web"], [], (True, ["web"])),
                (["web"], ["app/src/main/A.kt"], (True, ["web"]))):
            spec.write_text(json.dumps({"platforms": named}))
            with mock.patch("team.verify.changed_files", lambda *_: files):
                self.assertEqual(ops.clients({"spec": str(spec), "base": "b"}, self.app), want, (named, files))
        self.assertEqual(ops.unwalkable({"platforms": ["android", "web", "ios"]}), ["ios"])


if __name__ == "__main__":
    unittest.main()
