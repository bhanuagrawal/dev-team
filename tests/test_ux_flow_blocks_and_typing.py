"""Tests for narrow _HUMAN_BLOCKS vision credential matching and Compose-safe field typing."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from team import ux_flow  # noqa: E402


class HumanBlockVisionMatching(unittest.TestCase):
    def test_generic_model_errors_do_not_ask_for_credentials(self):
        self.assertIsNone(
            ux_flow.human_block(
                "the model tried to fill the text@25 field again "
                "(already filled: text@23, text@25)",
                "",
            )
        )
        self.assertIsNone(
            ux_flow.human_block('the model answered {"action": "unknown"}', "")
        )
        self.assertIsNone(ux_flow.human_block("judgement: none", ""))

    def test_actual_vision_auth_or_config_errors_still_ask_for_credentials(self):
        cases = [
            "no vision model configured: set VISION_LLM_BASE_URL, VISION_LLM_MODEL",
            "vision model failed (401): Unauthorized",
            "judge could not score the screenshot",
            "missing api key",
            "invalid api-key",
            "no vision",
            "model not configured",
            "model unavailable",
            "model credentials missing",
            "unauthenticated",
        ]
        for msg in cases:
            with self.subTest(msg=msg):
                ask = ux_flow.human_block(msg, "")
                self.assertIsNotNone(ask)
                self.assertIn("agentconfig", ask)


class ClearAndType(unittest.TestCase):
    def test_uses_ctrl_a_single_delete_and_settles_before_typing(self):
        calls: list[tuple[str, list[str]]] = []

        def fake_adb(serial, args, timeout=60, binary=False):
            calls.append(("adb", list(args)))
            return subprocess.CompletedProcess(args, 0, "", "")

        def fake_sleep(seconds):
            calls.append(("sleep", [str(seconds)]))

        with mock.patch.object(ux_flow, "_adb", side_effect=fake_adb), \
             mock.patch.object(ux_flow.time, "sleep", side_effect=fake_sleep):
            ux_flow._clear_and_type(
                "emulator-5554",
                {"x": 120, "y": 340, "label": "Team A"},
                "Hawks",
            )

        adb_args = [args for kind, args in calls if kind == "adb"]
        self.assertEqual(adb_args[0], ["shell", "input", "tap", "120", "340"])
        self.assertEqual(adb_args[1], ["shell", "input", "keycombination", "113", "29"])
        self.assertEqual(adb_args[2], ["shell", "input", "keyevent", "67"])
        self.assertEqual(adb_args[3], ["shell", "input", "text", "Hawks"])

        # There must be a settle sleep between clearing and typing.
        del_idx = next(
            i for i, (k, a) in enumerate(calls)
            if k == "adb" and a == ["shell", "input", "keyevent", "67"]
        )
        text_idx = next(
            i for i, (k, a) in enumerate(calls)
            if k == "adb" and a == ["shell", "input", "text", "Hawks"]
        )
        self.assertTrue(any(k == "sleep" for k, _ in calls[del_idx + 1:text_idx]))

    def test_falls_back_to_bounded_deletes_when_keycombination_fails(self):
        calls: list[tuple[str, list[str]]] = []

        def fake_adb(serial, args, timeout=60, binary=False):
            calls.append(("adb", list(args)))
            rc = 1 if "keycombination" in args else 0
            return subprocess.CompletedProcess(args, rc, "", "")

        with mock.patch.object(ux_flow, "_adb", side_effect=fake_adb), \
             mock.patch.object(ux_flow.time, "sleep", side_effect=lambda s: calls.append(("sleep", [str(s)]))):
            ux_flow._clear_and_type(
                "emulator-5554",
                {"x": 10, "y": 20, "label": "Team A"},
                "Hawks",
            )

        adb_args = [args for kind, args in calls if kind == "adb"]
        self.assertEqual(adb_args[2], ["shell", "input", "keyevent", "123"])
        self.assertEqual(adb_args[3][:3], ["shell", "input", "keyevent", "67"][:3])
        delete_count = adb_args[3][3:].count("67")
        self.assertGreaterEqual(delete_count, len("Team A"))
        self.assertLess(delete_count, 60)
        self.assertEqual(adb_args[4], ["shell", "input", "text", "Hawks"])


if __name__ == "__main__":
    unittest.main()
