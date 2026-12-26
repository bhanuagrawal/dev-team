"""Two runs must not drive, or stop, one device at the same time (2026-12-26)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from team import emulator  # noqa: E402

HOLDER = """
import fcntl, sys
f = open(sys.argv[1], "a+")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.read()
"""


class DeviceLock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lock = Path(tmp.name) / "device.lock"
        patch = mock.patch.object(emulator, "DEVICE_LOCK", self.lock)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(emulator.release_device)

    def other_run(self):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.lock)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "held")

        def end():
            if p.poll() is None:
                p.kill()
            p.communicate()
        self.addCleanup(end)
        return p

    def test_waits_for_the_other_run_and_takes_over_when_it_dies(self):
        other, said = self.other_run(), []
        with mock.patch.object(emulator.time, "sleep",
                               side_effect=lambda _: (other.kill(), other.wait())), \
             mock.patch.object(emulator, "ensure_device", return_value=("emulator-5554", True)):
            self.assertEqual(emulator.require_device(log=said.append), ("emulator-5554", True))
        self.assertIn("another run", said[0])

    def test_gives_up_with_a_reason(self):
        self.other_run()
        with self.assertRaisesRegex(SystemExit, "another run"):
            emulator.claim_device(wait_s=0)

    def test_leak_check_leaves_the_other_runs_emulator_alone(self):
        self.other_run()
        with mock.patch.object(emulator, "_leak_verdict") as verdict:
            clean, msg = emulator.leak_check(Path("/x"))
        self.assertTrue(clean)
        self.assertIn("another run", msg)
        verdict.assert_not_called()

    def test_a_failed_boot_gives_the_device_back(self):
        with mock.patch.object(emulator, "ensure_device", side_effect=SystemExit("no AVD")):
            with self.assertRaises(SystemExit):
                emulator.require_device()
        self.assertIsNone(emulator._held)


if __name__ == "__main__":
    unittest.main()
