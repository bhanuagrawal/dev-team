"""The listing standard, and the two rules that keep it current without churn."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from team import storefront_template as st


def grid(changed: int = 0) -> str:
    cells = bytearray([200] * (st.GRID_W * st.GRID_H))
    cells[:changed] = bytes([20]) * changed
    return bytes(cells).hex()


def registry(**published):
    reg = {"composition": {"path": st.COMPOSITION},
           "listing": {"art_sha": "a", "screens": {"home": grid()}}}
    if published:
        reg["published"] = published
    return reg


class LintTests(unittest.TestCase):
    def test_long_headline_and_duplicate_screens_are_refused(self):
        scenes = [{"id": str(i), "headline": "Calm"} for i in range(4)]
        scenes[0]["headline"] = "A very long headline that nobody can read at all"
        problems = st.lint(scenes, {"1": grid(), "2": grid()})
        self.assertTrue(any("thumbnail" in p for p in problems))
        self.assertTrue(any("same screen" in p for p in problems))


class RedrawTests(unittest.TestCase):
    def test_a_ticking_clock_does_not_redraw(self):
        self.assertEqual("", st.redraw_reason(registry(), {"home": grid(40)}, "a", True))

    def test_a_changed_screen_redraws(self):
        self.assertIn("visibly changed",
                      st.redraw_reason(registry(), {"home": grid(600)}, "a", True))

    def test_frames_from_another_path_are_redrawn(self):
        reg = registry()
        reg["composition"] = {"path": "poster"}
        self.assertTrue(st.redraw_reason(reg, {"home": grid()}, "a", True))


class PublishCadenceTests(unittest.TestCase):
    def _published(self, days):
        at = datetime.now(timezone.utc) - timedelta(days=days)
        return registry(at=at.isoformat(), art_sha="old", screens={"home": grid(600)})

    def test_a_recent_listing_is_held(self):
        self.assertFalse(st.publish_due(self._published(5))[0])

    def test_an_old_listing_is_replaced(self):
        self.assertTrue(st.publish_due(self._published(40))[0])

    def test_a_new_frame_does_not_wait(self):
        reg = self._published(1)
        reg["listing"]["screens"]["week"] = grid(900)
        self.assertTrue(st.publish_due(reg)[0])

    def test_unchanged_frames_are_never_re_uploaded(self):
        reg = st.mark_published(registry())
        self.assertFalse(st.publish_due(reg)[0])


if __name__ == "__main__":
    unittest.main()
