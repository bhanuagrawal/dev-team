"""A walk shared another session's emulator, which set a PIN and turned the screen off; the
walk said the app never left its launch screen. Its dead taps were also filed under the one
window name a single-activity app has, and its journey asked for a theme switch (2026-12-29).
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from team import emulator, review, ux_flow, ux_video, vision_layout  # noqa: E402

OTHER = {"serial": "emulator-5580", "avd": "shared"}


def answers(power="mWakefulness=Awake", window="isKeyguardShowing=false"):
    def adb(args, timeout=30):
        out = power if args[-1] == "power" else window if args[-1] == "window" else ""
        return subprocess.CompletedProcess(args, 0, out, "")
    return adb


class Screen(unittest.TestCase):
    def blocked(self, **said):
        with mock.patch.object(emulator, "_adb", side_effect=answers(**said)), \
             mock.patch.object(emulator.time, "sleep"):
            return emulator.unblock_screen("emulator-5554")

    def test_an_awake_unlocked_screen_is_usable(self):
        self.assertEqual(self.blocked(), "")

    def test_asleep_and_pin_locked_are_said_plainly(self):
        self.assertIn("is asleep", self.blocked(power="mWakefulness=Asleep"))
        said = self.blocked(window="isKeyguardShowing=true\n secure=true")
        self.assertIn("locked with a PIN", said)
        self.assertIn("not the app's", said)

    def test_an_app_drawn_over_the_lock_screen_is_on_view(self):
        self.assertEqual(self.blocked(
            window="isKeyguardShowing=true\nmKeyguardOccluded=true"), "")


class OwnEmulator(unittest.TestCase):
    def ensure(self, installed, boot):
        with mock.patch.object(emulator, "running", return_value=[OTHER]), \
             mock.patch.object(emulator, "avds", return_value=installed), \
             mock.patch.object(emulator, "trust_state", return_value="device"), \
             mock.patch.object(emulator, "_boot", side_effect=boot) as started:
            return emulator.ensure_device(), started

    def test_an_idle_avd_is_booted_beside_somebody_elses(self):
        got, started = self.ensure(["shared", "spare"], lambda *a, **k: "emulator-5554")
        self.assertEqual(got, ("emulator-5554", True))
        self.assertEqual(started.call_args.args[0], "spare")

    def test_with_no_idle_avd_the_running_one_is_shared(self):
        got, started = self.ensure(["shared"], lambda *a, **k: "emulator-5554")
        self.assertEqual(got, ("emulator-5580", False))
        started.assert_not_called()

    def test_a_failed_own_boot_falls_back(self):
        got, _ = self.ensure(["shared", "spare"], SystemExit("no boot"))
        self.assertEqual(got, ("emulator-5580", False))

    def test_an_emulator_it_did_not_start_is_never_wiped(self):
        with mock.patch.object(emulator, "running", return_value=[OTHER]), \
             mock.patch.object(emulator, "avds", return_value=["shared"]), \
             mock.patch.object(emulator, "trust_state", return_value="unauthorized"), \
             mock.patch.object(emulator, "recover_untrusted") as wipe:
            with self.assertRaisesRegex(SystemExit, "unauthorized"):
                emulator.ensure_device()
        wipe.assert_not_called()

    def test_the_booted_serial_is_the_new_one(self):
        mine = {"serial": "emulator-5554", "avd": "spare"}
        with mock.patch.object(emulator, "running", side_effect=[[OTHER], [OTHER, mine]]), \
             mock.patch.object(emulator, "adb_available", return_value=True), \
             mock.patch.object(emulator, "clear_stale_locks"), \
             mock.patch.object(emulator, "booted", return_value=True), \
             mock.patch.object(emulator.subprocess, "Popen"):
            self.assertEqual(emulator._boot("spare"), "emulator-5554")


def node(text, y):
    return (f'<node text="{text}" package="p.app" clickable="true" '
            f'bounds="[0,{y}][500,{y + 90}]" />')


def screen(*words):
    return "".join(node(w, 100 * i) for i, w in enumerate(words))


class Walk(unittest.TestCase):
    def walk(self, screens, choices, blocked=None):
        """`screens`: what each step shows. Returns the result and the prompts asked."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        shown, prompts, left = iter(screens), [], iter(choices)

        def ask(cfg, prompt, png, calls=None, **kw):
            prompts.append(prompt)
            return next(left)

        def shot(serial, dest):
            dest.write_bytes(dest.name.encode())
            return True

        empty = subprocess.CompletedProcess([], 0, "", "")
        quiet = {"_adb": empty, "_launch": None, "_settle": (True, 0.1),
                 "_wait_past_busy": None, "_window_title": "MainActivity",
                 "_start_video": None, "_stop_video": "", "_watch_screen": None,
                 "_sheet": None}
        patches = [mock.patch.object(ux_flow, k, return_value=v) for k, v in quiet.items()]
        patches += [
            mock.patch.object(ux_flow, "_screenshot", side_effect=shot),
            mock.patch.object(ux_flow, "_ask", side_effect=ask),
            mock.patch.object(ux_flow.time, "sleep"),
            mock.patch.object(vision_layout, "config", return_value={}),
            mock.patch.object(ux_video, "package_name", return_value="p.app"),
            mock.patch.object(ux_video, "_wake"),
            mock.patch.object(ux_video, "_crash_line", return_value=""),
            mock.patch.object(ux_video, "_screen_sig", return_value="same"),
            mock.patch.object(ux_video, "_ui_xml", side_effect=lambda s: next(shown, "")),
            mock.patch.object(emulator, "unblock_screen",
                              side_effect=blocked or (lambda s: "")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        flow = {"id": "tabs", "goal": "open the goals tab", "max_steps": len(choices) + 1}
        result = ux_flow.audit_flow(Path(tmp.name), flow, "emulator-5554",
                                    replay=False, via="api")
        return result, prompts

    def test_a_dead_tap_is_remembered_for_that_screen_only(self):
        today = screen("Today", "Goals", "Water")
        tap = {"action": "tap", "index": 0}
        with mock.patch.dict("os.environ", {"VISION_NAV_MODE": "image"}):
            _, prompts = self.walk(
                [today, today, screen("Today", "Goals", "Stretch")],
                [tap, {"action": "back"}, {"action": "stuck", "why": "end"}])
        self.assertIn("Already tried on this screen", prompts[1])
        self.assertNotIn("Already tried on this screen", prompts[2])

    def test_a_screen_locked_before_launch_is_not_walked(self):
        with self.assertRaisesRegex(SystemExit, "is locked"):
            self.walk([], [], blocked=lambda s: "the screen of x is locked")

    def test_a_screen_locked_mid_walk_is_a_device_fault(self):
        said = iter(["", "the screen of x is asleep"])
        result, _ = self.walk([], [], blocked=lambda s: next(said))
        self.assertEqual(result["outcome"], "error")
        self.assertIn("asleep", result["reason"])
        self.assertFalse(result["goal_reached"])


class Acceptance(unittest.TestCase):
    def test_the_writer_is_told_what_the_walker_cannot_do(self):
        text = review.acceptance_prompt({"label": "x"}, [], [])
        self.assertIn(ux_flow.WALKER_LIMITS, text)
        self.assertIn("light/dark theme", text)
        web = review.acceptance_prompt({"label": "x"}, [], [], phone=False, sites=["w"])
        self.assertNotIn(ux_flow.WALKER_LIMITS, web)


if __name__ == "__main__":
    unittest.main()
