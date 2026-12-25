"""scripts/nightly.sh: what one app's night starts, with a stand-in for the team."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from team import scheduler

ROOT = Path(__file__).resolve().parents[1]
CLI = """import os, sys
open(os.environ["SAID"], "a").write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("DUE", "1")) if sys.argv[1] == "due" else 0)
"""


class Nightly(unittest.TestCase):
    def night(self, runner: str, **env) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            team, said = Path(tmp) / "team-home", Path(tmp) / "said"
            (team / "scripts").mkdir(parents=True)
            (team / "team").mkdir()
            shutil.copy(ROOT / "scripts/nightly.sh", team / "scripts")
            (team / "cli.py").write_text(CLI)
            (team / "team/__init__.py").write_text("")
            (team / "team/verify.py").write_text("JAVA_HOME = '/java'")
            (team / "team/core.py").write_text("role_cfg = resolve_model = lambda *_: 'm'")
            (team / "team/scheduler.py").write_text(f"runner = lambda app: {runner!r}")
            session = Path(tmp) / "run-session"
            session.write_text('#!/bin/bash\necho "SESSION" >> "$SAID"\n')
            session.chmod(0o755)
            subprocess.run([str(team / "scripts/nightly.sh"), "SomeApp"], check=True, timeout=60, env={
                **os.environ, "SAID": str(said), "RUN_SESSION": str(session), **env})
            self.assertFalse((team / ".nightly.lock").exists())
            self.assertIn("nightly", (team / "logs/launchd.log").read_text())
            return said.read_text().splitlines()

    def test_a_graph_night_is_one_command(self):
        for due in ("0", "1"):
            self.assertEqual(self.night("graph", DUE=due), ["due SomeApp", "graph SomeApp --unattended"])

    def test_a_retired_app_gets_nothing(self):
        self.assertEqual(self.night("graph", DUE="4"), ["due SomeApp"])
        self.assertEqual(self.night("session", DUE="4"), ["due SomeApp"])

    def test_any_other_app_keeps_its_session_and_daily_steps(self):
        said = self.night("session", DUE="0")
        self.assertIn("SESSION", said)
        self.assertIn("due SomeApp --mark", said)
        self.assertIn("digest --send", said)
        quiet = self.night("session", DUE="1")
        self.assertNotIn("SESSION", quiet)
        self.assertIn("mail send SomeApp", quiet)

    def test_the_switch_is_a_setting_per_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, profile in (("A", {"runner": "session"}), ("B", {})):
                (Path(tmp) / name / ".pipeline").mkdir(parents=True)
                (Path(tmp) / name / ".git").mkdir()
                (Path(tmp) / name / ".pipeline/profile.json").write_text(json.dumps(profile))
            self.assertEqual([scheduler.runner(f"{tmp}/{x}") for x in "ABC"], ["session", "graph", "graph"])


if __name__ == "__main__":
    unittest.main()
