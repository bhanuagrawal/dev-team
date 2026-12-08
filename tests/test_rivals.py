"""team/rivals.py: real rivals only, quoted features only, and the market's moves."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from team import rivals  # noqa: E402

PAGE = """<html><head><meta property="og:title" content="Habit Pro - Apps on Google Play">
</head><body><div data-g-id="description">Track habits daily.<br>Sync across devices with
your account. Premium unlocks unlimited habits.</div>
<span>5M+</span> <span>Downloads</span> <span>63.9K reviews</span> 4.6 star
<span>Contains ads</span> <span>In-app purchases</span> <span>$0.99 - $49.99 per item</span>
Updated on Dec 3, 2026 What’s new New: streak freeze. Ratings and reviews</body></html>"""


def _project(profile=None):
    p = Path(tempfile.mkdtemp()) / "app"
    (p / ".pipeline").mkdir(parents=True)
    (p / ".git").mkdir()
    (p / ".pipeline/profile.json").write_text(json.dumps(profile or {"name": "app"}))
    (p / ".pipeline/state.json").write_text("{}")
    return p


class ListingTest(unittest.TestCase):
    def test_the_listing_states_its_own_facts(self):
        l = rivals.parse_listing("com.x", PAGE)
        self.assertEqual(l["title"], "Habit Pro")
        self.assertEqual(l["installs"], 5e6)
        self.assertEqual(l["reviews"], 63900)
        self.assertTrue(l["iap"] and l["ads"] and l["earning"])
        self.assertEqual(l["price_range"], "$0.99-$49.99")
        self.assertEqual(l["updated_on"], "Dec 3, 2026")
        self.assertIn("streak freeze", l["whats_new"])
        self.assertIn("Sync across devices", l["description"])

    def test_earning_outranks_a_bigger_free_app(self):
        paid = {"installs": 1e5, "reviews": 1e3, "iap": True}
        free = {"installs": 1e6, "reviews": 1e4}
        self.assertGreater(rivals.earn_score(paid), rivals.earn_score(free))


class FeatureCheckTest(unittest.TestCase):
    SOURCES = {"com.a": {"listing": "Sync across devices with your account.", "whats_new": ""},
               "com.b": {"listing": "Cloud sync between devices.", "whats_new": ""},
               "com.c": {"listing": "A flashlight.", "whats_new": ""}}

    def test_quotes_must_be_verbatim_and_off_category_drops(self):
        raw = {"off_category": ["com.c"], "features": [
            {"id": "cf_sync", "name": "Sync", "competitors": ["com.a", "com.b", "com.c"],
             "evidence": [{"package": "com.a", "source": "listing", "quote": "sync ACROSS devices"},
                          {"package": "com.c", "source": "listing", "quote": "A flashlight"}]},
            {"id": "cf_ai", "name": "AI coach", "competitors": ["com.a"],
             "evidence": [{"package": "com.a", "source": "listing", "quote": "AI coach inside"}]}]}
        got = rivals.check_features(raw, self.SOURCES)
        self.assertEqual([f["id"] for f in got["features"]], ["cf_sync"])
        self.assertNotIn("com.c", got["features"][0]["competitors"])
        self.assertEqual(got["unsupported"], ["AI coach"])


class ScanTest(unittest.TestCase):
    def test_nothing_is_invented_when_the_market_is_thin(self):
        p = _project({"name": "app", "market_terms": ["habit"]})

        def fetch(url):
            if "/search?" in url:
                return '<a href="/store/apps/details?id=com.a"></a>'
            return PAGE
        with self.assertRaises(SystemExit):
            rivals.refresh(p, fetch=fetch, model=lambda _p: {"features": []})

    def test_refresh_writes_inventory_snapshot_and_reopens_on_new_shared_feature(self):
        p = _project({"name": "app", "market_terms": ["habit"]})
        pk = [f"com.r{i}" for i in range(6)]

        def fetch(url):
            if "/search?" in url:
                return "".join(f'<a href="/store/apps/details?id={x}"></a>' for x in pk)
            return PAGE
        one = {"features": [{"id": "cf_sync", "name": "Sync", "competitors": pk[:2],
                             "evidence": [{"package": x, "source": "listing",
                                           "quote": "Sync across devices"} for x in pk[:2]]}]}
        res = rivals.refresh(p, fetch=fetch, model=lambda _p: one)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["features"], 1)
        snaps = rivals.comp_dir(p) / "snapshots"
        first = next(snaps.glob("*.json"))
        first.rename(snaps / "2000-01-01.json")
        two = {"features": one["features"] + [
            {"id": "cf_freeze", "name": "Streak freeze", "competitors": pk[:3],
             "evidence": [{"package": x, "source": "whats_new", "quote": "streak freeze"}
                          for x in pk[:3]]}]}
        res = rivals.refresh(p, fetch=fetch, model=lambda _p: two)
        self.assertTrue(res["changes"]["reopens_rebuild"])
        from team import strategy
        self.assertEqual(strategy.rebuild_of(p).get("status"), "open")
        self.assertFalse(rivals.due(p))


if __name__ == "__main__":
    unittest.main()
