"""ONE PIPELINE, MANY CLIENTS — platform states, per-platform walks, parity.

Owner approval 2026-12-07 ("Approved", on the platform-parity plan). The
incidents these tests lock down:

  * BookSwap's browser client went live through Pages on an EMULATOR walk —
    a walk of the APK vouched for a page the APK never runs;
  * the phone took 294 commits after the web client appeared and the web 29,
    and nothing recorded whether the gap was a choice;
  * ZenList and PdfKit carry a KMP `iosApp/` nobody ships — counting every
    build file as a client would block them over dead code.
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from team import ci, concept, parity, platforms, verify, web_walk


def tree(files: dict, profile: dict | None = None) -> Path:
    root = Path(tempfile.mkdtemp())
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    if profile is not None:
        (root / ".pipeline").mkdir(exist_ok=True)
        (root / ".pipeline" / "profile.json").write_text(json.dumps(profile))
        (root / ".pipeline" / "state.json").write_text("{}")
    return root


BOOKSWAP = {
    "platforms": {
        "android": {"state": "shipping", "dir": "", "kind": "gradle", "binding": "app"},
        "web": {"state": "shipping", "dir": "web", "kind": "node", "binding": "web"},
    },
    "verify": {"tasks": [
        {"label": "android", "cmd": ":composeApp:compileDebugKotlinAndroid", "cwd": "", "gradle": True},
        {"label": "web", "cmd": "npm ci && npm run build", "cwd": "web"},
        {"label": "site", "cmd": "./scripts/build-site.py --check", "cwd": ""},
    ]},
}


class StatesTest(unittest.TestCase):
    def test_no_map_is_one_shipping_android_app(self):
        self.assertEqual(platforms.declared({}),
                         {"android": {"state": "shipping", "dir": "", "kind": "gradle",
                                      "binding": ""}})
        self.assertFalse(platforms.is_declared({}))

    def test_ios_cannot_ship_without_a_walk_driver(self):
        profile: dict = {}
        ok, msg = platforms.set_platform(profile, "ios", "shipping", directory="iosApp",
                                         kind="swift")
        self.assertFalse(ok)
        self.assertIn("no walk driver", msg)
        ok, _ = platforms.set_platform(profile, "ios", "dormant", directory="iosApp",
                                       kind="swift")
        self.assertTrue(ok)
        self.assertEqual(platforms.declared(profile)["ios"]["state"], "dormant")
        self.assertEqual(platforms.declared(profile)["android"]["state"], "shipping")

    def test_two_platforms_cannot_own_one_directory(self):
        profile = json.loads(json.dumps(BOOKSWAP))
        ok, msg = platforms.set_platform(profile, "site", "building", directory="web")
        self.assertFalse(ok)
        self.assertIn("already the platform 'web'", msg)

    def test_a_verb_keeps_fields_it_does_not_own(self):
        profile = json.loads(json.dumps(BOOKSWAP))
        profile["platforms"]["web"]["serve"] = "npx vite --port {port}"
        platforms.set_platform(profile, "web", "building")
        self.assertEqual(profile["platforms"]["web"]["serve"], "npx vite --port {port}")

    def test_suggestion_matches_each_managed_app_shape(self):
        zen = tree({"settings.gradle.kts": "", "build-logic/settings.gradle.kts": "",
                    "iosApp/iosApp.xcodeproj/project.pbxproj": ""})
        self.assertEqual({n: p["state"] for n, p in platforms.suggest(zen, {}).items()},
                         {"android": "shipping", "ios": "dormant"})
        launcher = tree({"settings.gradle.kts": "", "tools/playstore-assets/package.json": "{}"})
        self.assertEqual({p["state"] for p in platforms.suggest(launcher, {}).values()},
                         {"shipping", "tool"})
        bookswap = tree({"settings.gradle.kts": "", "web/package.json": "{}"})
        web = platforms.suggest(bookswap, {})["web"]
        self.assertEqual(web["state"], "building",
                         "shipping is the owner's claim, never a default")

    def test_a_dormant_unit_is_neither_ungated_nor_refused(self):
        root = tree({"settings.gradle.kts": "", "iosApp/iosApp.xcodeproj/project.pbxproj": "",
                     "iosApp/Main.swift": ""})
        profile = {"platforms": {"android": "shipping",
                                 "ios": {"state": "dormant", "dir": "iosApp", "kind": "swift"}},
                   "verify": {"compile": ":app:compile"}}
        self.assertEqual(platforms.ungated(platforms.units(root), profile), [])
        ok, _ = platforms.diff_gate(root, profile, ["iosApp/Main.swift"])
        self.assertTrue(ok)

    def test_files_belong_to_the_deepest_platform(self):
        self.assertEqual(platforms.files_by_platform(
            BOOKSWAP, ["web/src/App.tsx", "composeApp/src/X.kt", "scripts/build-site.py"]),
            {"web": ["web/src/App.tsx"],
             "android": ["composeApp/src/X.kt", "scripts/build-site.py"]})


class PhoneWalkScopeTest(unittest.TestCase):
    def test_single_platform_app_is_unchanged(self):
        root = tree({}, profile={})
        files = ["composeApp/src/X.kt", "web/src/App.tsx"]
        self.assertEqual(verify._phone_files(root, files), files)

    def test_an_apk_walk_does_not_speak_for_a_web_diff(self):
        root = tree({}, profile=BOOKSWAP)
        self.assertEqual(verify._phone_files(root, ["web/src/App.tsx"]), [])
        self.assertEqual(verify._phone_files(root, ["composeApp/src/X.kt", "web/a.ts"]),
                         ["composeApp/src/X.kt"])


class PlatformGateTest(unittest.TestCase):
    def setUp(self):
        flows = {"flows": [
            {"id": "search", "goal": "find", "platforms": ["android", "web"],
             "web": {"steps": [{"signin": True}], "done_when": ["Results"]}},
        ]}
        self.root = tree({"web/src/App.tsx": "export {}\n",
                          "docs/ux-flows.json": json.dumps(flows)}, profile=BOOKSWAP)
        self.spec = {"walk": {"flows": ["search"], "observables": ["near you"]}}

    def _walk(self, texts, reached=True, age=0.0):
        path = web_walk.result_path(self.root, "search", "web")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"goal_reached": reached, "crashes": [],
                                    "steps": [{"texts": texts}], "reason": "x"}))
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def _age_code(self, age):
        stamp = time.time() - age
        os.utime(self.root / "web/src/App.tsx", (stamp, stamp))

    def test_an_unwalked_web_change_warns_before_enforcement_and_refuses_after(self):
        files = ["web/src/App.tsx"]
        ok, msg = verify.platform_gate(self.root, self.root, self.spec, files, today_iso="2026-12-08")
        self.assertTrue(ok)
        self.assertIn("WARN", msg)
        ok, msg = verify.platform_gate(self.root, self.root, self.spec, files, today_iso="2026-12-11")
        self.assertFalse(ok)
        self.assertIn("not been opened in a browser", msg)

    def test_a_fresh_passing_walk_that_saw_the_change_passes(self):
        self._age_code(60)
        self._walk(["Books near you", "Results"])
        ok, msg = verify.platform_gate(self.root, self.root, self.spec, ["web/src/App.tsx"],
                                       today_iso="2026-12-11")
        self.assertTrue(ok, msg)
        self.assertIn("opened in the browser", msg)

    def test_a_walk_that_never_showed_the_change_is_refused(self):
        self._age_code(60)
        self._walk(["Results"])
        ok, msg = verify.platform_gate(self.root, self.root, self.spec, ["web/src/App.tsx"],
                                       today_iso="2026-12-11")
        self.assertFalse(ok)
        self.assertIn("near you", msg)

    def test_a_phone_only_diff_never_asks_the_browser(self):
        ok, msg = verify.platform_gate(self.root, self.root, self.spec,
                                       ["composeApp/src/X.kt"], today_iso="2026-12-11")
        self.assertTrue(ok)
        self.assertEqual(msg, "")


class WebWalkEvaluateTest(unittest.TestCase):
    flow = {"id": "search", "web": {"done_when": ["Results"]}}

    def test_goal_on_screen_passes(self):
        r = web_walk.evaluate(self.flow, {"steps": [{"step": 1, "texts": ["Results: 3"]}]})
        self.assertTrue(r["goal_reached"])

    def test_a_failed_step_stops_the_walk(self):
        r = web_walk.evaluate(self.flow, {"steps": [
            {"step": 1, "texts": ["Results"], "action": {"click": "Go"}, "error": "timeout"}]})
        self.assertFalse(r["goal_reached"])
        self.assertIn("timeout", r["reason"])

    def test_an_uncaught_page_error_is_a_crash(self):
        r = web_walk.evaluate(self.flow, {"steps": [{"step": 1, "texts": ["Results"]}],
                                          "page_errors": ["TypeError: x is undefined"]})
        self.assertFalse(r["goal_reached"])
        self.assertTrue(r["crashes"])

    def test_core_expect_text_is_checked(self):
        flow = {"id": "req", "core": True, "expect": [{"kind": "text", "all": ["Offer sent"]}]}
        r = web_walk.evaluate(flow, {"steps": [{"step": 1, "texts": ["Offer sent to Asha"]}]})
        self.assertTrue(r["goal_reached"])
        self.assertTrue(all(e["ok"] for e in r["expects"]))


class ParityGridTest(unittest.TestCase):
    def test_single_client_has_nothing_undecided(self):
        root = tree({"docs/ux-flows.json": json.dumps({"flows": [{"id": "a", "goal": "g"}]})},
                    profile={})
        g = parity.grid(root, root=root)
        self.assertFalse(g["multi"])
        self.assertEqual(g["undecided"], [])

    def test_two_clients_ask_once_per_journey_and_honour_a_written_difference(self):
        flows = {"flows": [
            {"id": "search", "goal": "g", "platforms": ["android", "web"]},
            {"id": "shelf-photo", "goal": "g", "platforms": ["android"],
             "absent_because": {"web": "needs a camera"}},
            {"id": "passport", "goal": "g"},
        ]}
        root = tree({"docs/ux-flows.json": json.dumps(flows)}, profile=BOOKSWAP)
        g = parity.grid(root, root=root)
        self.assertEqual(g["undecided"], ["passport"])
        cells = {r["id"]: r["cells"] for r in g["rows"]}
        self.assertEqual(cells["shelf-photo"]["web"][0], "absent")
        self.assertEqual(cells["search"]["web"][0], "unwalked")
        self.assertEqual(g["counts"]["different_by_design"], 1)
        self.assertTrue(any(d["flow"] == "search" and d["platform"] == "web" for d in g["gaps"]))


class CiPlatformJobsTest(unittest.TestCase):
    TEXT = ("on:\n  push:\n    tags:\n      - 'v*'\n  workflow_dispatch:\n\njobs:\n"
            "  release:\n    runs-on: ubuntu-latest\n    steps: []\n")

    def test_a_single_platform_app_renders_byte_identical(self):
        self.assertEqual(ci.with_platform_jobs(self.TEXT, {"verify": {"compile": ":a"}}),
                         self.TEXT)

    def test_a_web_client_gets_a_job_on_main_and_the_play_job_stays_tag_only(self):
        text = ci.with_platform_jobs(self.TEXT, BOOKSWAP)
        self.assertIn("    branches:\n      - main\n", text)
        self.assertIn("  release:\n    if: github.event_name != 'push' || "
                      "startsWith(github.ref, 'refs/tags/')", text)
        self.assertIn("  check-web:", text)
        self.assertIn("actions/setup-node@v4", text)
        self.assertIn("  check-site:", text)
        self.assertIn("working-directory: web", text)

    def test_a_dormant_platform_gets_no_job(self):
        profile = json.loads(json.dumps(BOOKSWAP))
        profile["platforms"]["web"]["state"] = "dormant"
        text = ci.with_platform_jobs(self.TEXT, profile)
        self.assertNotIn("check-web", text)


class ConceptPlatformsTest(unittest.TestCase):
    def test_the_card_declares_clients_and_later_means_dormant(self):
        root = tree({"docs/CONCEPT.md": "# Concept\n\n## Platforms\n\n"
                                        "- android: shipping — readers on phones\n"
                                        "- web (web/): later — a desktop catalogue\n"})
        self.assertEqual(concept.platforms(root),
                         {"android": {"state": "shipping", "dir": ""},
                          "web": {"state": "dormant", "dir": "web"}})

    def test_platforms_are_required_only_for_apps_started_after_the_rule(self):
        root = tree({})
        self.assertNotIn("Platforms", concept.missing_for(root, {"created": "2026-11-02"}))
        self.assertIn("Platforms", concept.missing_for(root, {"created": "2026-12-08"}))


if __name__ == "__main__":
    unittest.main()
