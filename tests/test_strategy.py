"""Owner rule 2026-12-08: parity is the default stance; a parity rebuild needs a matrix."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from team import strategy  # noqa: E402


def _project(tmp_path=None, profile=None, state=None):
    p = Path(tempfile.mkdtemp()) / "app"
    (p / ".pipeline").mkdir(parents=True)
    (p / ".git").mkdir()
    (p / ".pipeline/profile.json").write_text(json.dumps(profile or {"name": "app"}))
    (p / ".pipeline/state.json").write_text(json.dumps(state or {}))
    return p


def _rows(n, **kw):
    return [{"feature_id": f"cf_{i}", "feature": f"f{i}", "competitors": ["Rival"],
             "ours": "have", **kw} for i in range(n)]


def _inventory(p, n=8, shared=1):
    from team.core import now_iso
    feats = [{"id": f"cf_{i}", "name": f"f{i}", "area": "a",
              "competitors": ["r1", "r2"][:shared], "paid": False,
              "needs_backend": False, "evidence": [{"package": "r1"}]} for i in range(n)]
    d = p / ".pipeline/competitors"
    d.mkdir(parents=True, exist_ok=True)
    (d / "features.json").write_text(json.dumps(
        {"at": now_iso(), "rivals": ["r1", "r2", "r3", "r4", "r5"], "features": feats}))


class StrategyTest(unittest.TestCase):
    def test_default_is_parity_and_owes_a_rebuild(self):
        p = _project()
        assert strategy.stance_of(p) == "parity"
        assert strategy.rebuild_due(p)
        assert "COMPETITOR PARITY" in strategy.prompt_block(p)


    def test_passion_needs_owner_words_and_owes_nothing(self):
        p = _project()
        try:
            strategy.set_stance(p, "passion", requested_by="")
            assert False, "no owner words must refuse"
        except SystemExit:
            pass
        strategy.set_stance(p, "passion", requested_by="mark it passion")
        assert strategy.is_passion(p)
        assert not strategy.rebuild_due(p)
        assert strategy.validate_parity(p, {"queue": []}) is None


    def test_rebuild_refuses_a_plan_without_matrix_and_closes_with_one(self):
        p = _project()
        assert "inventory" in (strategy.validate_parity(p, {"parity": _rows(8)}) or "")
        _inventory(p)
        assert "parity" in (strategy.validate_parity(p, {"queue": []}) or "")
        assert strategy.validate_parity(p, {"parity": _rows(3)})
        result = {"parity": _rows(8)}
        assert strategy.validate_parity(p, result) is None
        strategy.apply_parity(p, result)
        assert not strategy.rebuild_due(p)
        assert len(strategy.parity_of(p)["rows"]) == 8


    def test_refs_and_refusals_are_checked(self):
        p = _project()
        _inventory(p)
        unknown = _rows(8); unknown[0]["feature_id"] = "cf_made_up"
        assert "not in the rivals' inventory" in strategy.validate_parity(p, {"parity": unknown})
        bad_q = _rows(8); bad_q[0].update(ours="queued", ref="nope")
        assert "not a queue label" in strategy.validate_parity(p, {"parity": bad_q})
        ok_q = {"parity": bad_q, "queue": [{"label": "nope"}]}
        assert strategy.validate_parity(p, ok_q) is None
        bad_r = _rows(8); bad_r[1].update(ours="refused", why="")
        assert "no reason" in strategy.validate_parity(p, {"parity": bad_r})
        bad_p = _rows(8); bad_p[2].update(ours="planned", ref="m_new")
        assert "not a branch" in strategy.validate_parity(p, {"parity": bad_p})
        assert strategy.validate_parity(
            p, {"parity": bad_p, "goal_changes": [{"action": "add", "id": "m_new"}]}) is None


class NeverIdleDuringRebuildTest(unittest.TestCase):
    def test_a_fix_is_moved_ahead_and_features_wait(self):
        p = _project(state={"queue": [{"label": "new thing", "type": "feature"},
                                      {"label": "crash fix", "type": "bugfix"}]})
        got = strategy.rebuild_pick(p)
        self.assertEqual(got, {"ok": True, "moved": "crash fix"})
        from team.core import state_of
        st = state_of(p)
        self.assertEqual(st["queue"][0]["label"], "crash fix")
        self.assertEqual(st["queue_events"][-1]["action"], "moved-to-head")

    def test_pinned_head_is_built_and_feature_only_queue_replans(self):
        p = _project(state={"queue": [{"label": "ask", "type": "feature", "pinned": True}]})
        self.assertEqual(strategy.rebuild_pick(p), {"ok": True})
        q = _project(state={"queue": [{"label": "a", "type": "feature"}]})
        self.assertEqual(strategy.rebuild_pick(q), {"ok": False})

    def test_nothing_owed_changes_nothing(self):
        p = _project(state={"queue": [{"label": "a", "type": "feature"}]})
        strategy.set_stance(p, "passion", requested_by="passion")
        self.assertEqual(strategy.rebuild_pick(p), {"ok": True})


class SharedFeatureCoverageTest(unittest.TestCase):
    def test_a_feature_two_rivals_give_must_have_a_row(self):
        p = _project()
        _inventory(p, n=10, shared=2)
        err = strategy.validate_parity(p, {"parity": _rows(8)})
        self.assertIn("cf_8", err)
        self.assertIsNone(strategy.validate_parity(p, {"parity": _rows(10)}))


if __name__ == "__main__":
    unittest.main()
