"""A run started with a bare PATH still finds gh, gcloud and adb's friends (2026-12-26)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class BarePath(unittest.TestCase):
    def test_the_usual_tool_folders_are_added_after_what_was_given(self):
        got = subprocess.run([sys.executable, "-c", "import os, team.core; print(os.environ['PATH'])"],
                             cwd=ROOT, env={**os.environ, "PATH": "/usr/bin:/bin"},
                             capture_output=True, text=True, check=True).stdout.strip().split(":")
        self.assertEqual(got[:2], ["/usr/bin", "/bin"])
        want = [d for d in ("/opt/homebrew/bin", "/usr/local/bin") if Path(d).is_dir()]
        self.assertEqual(got[2:], want)


if __name__ == "__main__":
    unittest.main()
