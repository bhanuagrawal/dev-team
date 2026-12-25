"""Release refuses before the version moves, and a run is recorded once."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from team import release, work
from team.core import state_of


class Deliver(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
        (self.app / ".pipeline/tasks").mkdir(parents=True)
        (self.app / ".pipeline/profile.json").write_text(json.dumps({"name": "app", "main_branch": "main"}))
        self.spec = self.app / ".pipeline/tasks/t1.json"
        self.spec.write_text(json.dumps({"id": "t1", "advances": "m1", "surface": {"label": "A", "targets": ["a.kt"]},
                                         "closes": [{"label": "B", "targets": ["b.kt"], "advances": "m2"}]}))

    def release(self, **fakes):
        said = {"pending_delivery": None, "remote_latest_version": (1, 2, 3), "whatsnew_gate": (True, ""),
                "next_version_name": ("1.2.4", "next patch"), "play_max_version_code": (0, ""),
                "next_version_code": 9, "bump_version_file": "1.2.4", "write_whatsnew": None,
                "write_tester_notes": None, "push_and_deliver": {"delivered": True, "version": "1.2.4"},
                "release_blocker": "", "base_of": "b", "flow_gate": (True, ""), "changed_files": [], **fakes}
        self.did = []
        for where in ("shipper", "verify"):
            mod = getattr(release, where)
            for name, got in said.items():
                if hasattr(mod, name) and (where, name) != ("verify", "git"):
                    p = mock.patch.object(mod, name, lambda *a, n=name, g=got, **k: self.did.append(n) or g)
                    p.start()
                    self.addCleanup(p.stop)
        return work.release(self.app, str(self.app), str(self.spec), "yes", "ready")

    def test_a_clean_release_records_the_candidate_call(self):
        self.assertTrue(self.release()["delivered"])
        call = state_of(self.app)["release_candidates"][0]
        self.assertEqual((call["version"], call["rc"], call["why"]), ("1.2.4", True, "ready"))

    def test_every_refusal_comes_before_the_version_moves(self):
        for name, got, says in (("release_blocker", "changed after", "verify gate"),
                                ("flow_gate", (False, "not walked"), "ux-flow gate"),
                                ("whatsnew_gate", (False, "same note"), "release note gate"),
                                ("pending_delivery", {"version": "1.2.3", "reason": "bill"}, "not delivered yet")):
            out = self.release(**{name: got})
            self.assertFalse(out["delivered"])
            self.assertTrue(out["error"].startswith(says), out)
            self.assertNotIn("bump_version_file", self.did)
        self.assertNotIn("release_candidates", state_of(self.app))

    def test_a_run_is_recorded_once_with_every_joined_task(self):
        quiet = ["scribe.update", "ledger._refresh_coverage_signal", "ledger.print_agent_flags",
                 "ledger.print_page", "ledger.print_owner_asks", "ledger._print_report_url"]
        for q in quiet:
            self.enterContext(mock.patch(f"team.{q}"))
        for q, got in (("scan.scan_surfaces", []), ("publish.publish", {}), ("checkout.sync", ""),
                       ("worktrees.prune", {"removed": [], "parked": [], "failed": [], "kept": []}),
                       ("evidence.commit_for_target", "abc")):
            self.enterContext(mock.patch(f"team.{q}", return_value=got))
        for _ in range(2):
            text = work.record(self.app, "shipped", str(self.spec), "note", "1.2.4", "abc")
        state = state_of(self.app)
        self.assertEqual(len(state["runs"]), 1)
        self.assertEqual([(r["label"], r["target"], r["advances"], r["task_id"]) for r in state["shipped"]],
                         [("A", "a.kt", "m1", "t1"), ("B", "b.kt", "m2", "t1")])
        self.assertIn("RELEASE HANDOVER", text)


if __name__ == "__main__":
    unittest.main()
