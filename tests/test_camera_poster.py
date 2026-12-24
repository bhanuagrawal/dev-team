"""A booted emulator's camera must be walked to the poster, or a shelf walk
photographs the living room (2026-12-24)."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from team import emulator  # noqa: E402


class AimAtPoster(unittest.TestCase):
    def run_aim(self, poster, returncode=0, stdout="OK"):
        said = []
        done = subprocess.CompletedProcess([], returncode, stdout, "")
        with mock.patch.object(emulator, "camera_poster", return_value=poster), \
             mock.patch.object(emulator, "_adb", return_value=done) as adb, \
             mock.patch.object(Path, "is_file", return_value=True), \
             mock.patch.object(emulator.time, "sleep"):
            emulator._aim_at_poster("emulator-5554", said.append)
        return adb, " ".join(said)

    def test_plays_the_sdk_walk_when_a_poster_is_set(self):
        adb, said = self.run_aim("/x/shelf.png")
        args = adb.call_args[0][0]
        self.assertEqual(args[:5], ["-s", "emulator-5554", "emu", "automation", "play"])
        self.assertTrue(args[5].endswith("Walk_to_image_room"))
        self.assertIn("moved", said)

    def test_without_a_poster_the_camera_is_left_alone(self):
        adb, _ = self.run_aim("")
        adb.assert_not_called()

    def test_a_failed_walk_is_said_out_loud(self):
        _, said = self.run_aim("/x/shelf.png", stdout="KO: unknown command")
        self.assertIn("NOT moved", said)


if __name__ == "__main__":
    unittest.main()
