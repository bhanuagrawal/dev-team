"""Tests for host-aware browser routing: every host hands a browser step to its own tool."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from team import asks, browser_host, store_status


class BrowserHostDetectionTests(unittest.TestCase):
    def test_detects_antigravity_even_with_inherited_opencode_env(self) -> None:
        env = {
            "ANTIGRAVITY_AGENT": "1",
            "OPENCODE_API_KEY": "inherited-key",
            "OPENCODE_ORCHESTRATOR_MODEL": "some-model",
        }
        self.assertEqual(browser_host.detect_agent_host(env=env), "antigravity")

    def test_detects_claude_from_llm_backend_or_claudecode_env(self) -> None:
        self.assertEqual(
            browser_host.detect_agent_host(env={"LLM_BACKEND": "claude-sub"}),
            "claude",
        )
        self.assertEqual(
            browser_host.detect_agent_host(env={"CLAUDECODE": "1", "OPENCODE_API_KEY": "x"}),
            "claude",
        )

    def test_detects_opencode_when_opencode_env_is_active(self) -> None:
        env = {"OPENCODE_ORCHESTRATOR_PROVIDER": "opencode-go", "LLM_BACKEND": ""}
        self.assertEqual(browser_host.detect_agent_host(env=env), "opencode")

    def test_explicit_override_wins(self) -> None:
        env = {"ANTIGRAVITY_AGENT": "1", "DEVTEAM_BROWSER_HOST": "claude"}
        self.assertEqual(browser_host.detect_agent_host(env=env), "claude")


class AsksHostRoutingTests(unittest.TestCase):
    def test_asks_selftest_holds_across_hosts(self) -> None:
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}, clear=False):
            self.assertEqual(asks.selftest(), [])
        claude_env = {
            **{k: "" for k in browser_host._ANTIGRAVITY_ENV_KEYS},
            **{k: "" for k in browser_host._OPENCODE_ENV_KEYS},
            "LLM_BACKEND": "claude-sub",
        }
        with mock.patch.dict(os.environ, claude_env, clear=False):
            self.assertEqual(asks.selftest(), [])

    def test_probe_tools_adapts_browser_label_and_run_per_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".gemini" / "antigravity").mkdir(parents=True)
            agy = asks.probe_tools(home=home, env={"ANTIGRAVITY_AGENT": "1"})["browser"]
            self.assertEqual(agy["host"], "antigravity")
            self.assertTrue(agy["available"])
            self.assertIn("Antigravity", agy["label"])
            self.assertNotIn("browser-control execute", agy["run"])

            claude = asks.probe_tools(home=home, env={"LLM_BACKEND": "claude-sub"})["browser"]
            self.assertEqual(claude["host"], "claude")
            self.assertTrue(claude["available"])
            self.assertIn("Claude", claude["label"])
            self.assertNotIn("browser-control execute", claude["run"])

            oc = asks.probe_tools(home=home, env={"OPENCODE_ORCHESTRATOR_PROVIDER": "go"})["browser"]
            self.assertEqual(oc["host"], "opencode")
            self.assertTrue(oc["available"])
            self.assertEqual(oc["driver"], "host-browser")
            self.assertNotIn("browser-control", oc["run"])
            self.assertIn("own browser tool", oc["run"])


class ExecuteBrowserScriptTests(unittest.TestCase):
    def test_antigravity_and_claude_emit_host_request_instead_of_running_browser_control(self) -> None:
        with mock.patch("subprocess.run") as run_mock:
            res_agy = browser_host.execute_browser_script(
                "return 1;",
                task="Read Play Console",
                url="https://play.google.com/console",
                env={"ANTIGRAVITY_AGENT": "1"},
            )
            res_claude = browser_host.execute_browser_script(
                "return 1;",
                task="Read Play Console",
                url="https://play.google.com/console",
                env={"LLM_BACKEND": "claude-sub"},
            )
        run_mock.assert_not_called()
        self.assertEqual(res_agy.returncode, 2)
        self.assertIn("[BROWSER_HOST_REQUEST]", res_agy.stderr)
        self.assertIn("antigravity", res_agy.stderr)
        self.assertEqual(res_claude.returncode, 2)
        self.assertIn("[BROWSER_HOST_REQUEST]", res_claude.stderr)
        self.assertIn("claude", res_claude.stderr)

    def test_every_host_gets_a_host_request_and_nothing_is_spawned(self) -> None:
        with mock.patch("subprocess.run") as run_mock:
            res = browser_host.execute_browser_script(
                "return 1;",
                task="Read Play Console",
                env={"OPENCODE_ORCHESTRATOR_PROVIDER": "go"},
            )
        run_mock.assert_not_called()
        self.assertEqual(res.returncode, 2)
        self.assertIn("[BROWSER_HOST_REQUEST]", res.stderr)
        self.assertNotIn("browser-control", res.stderr)

    def test_bridge_command_override_still_runs_and_strips_a_banner(self) -> None:
        fake = subprocess.CompletedProcess(
            args=["bridge"],
            returncode=0,
            stdout='Session: tidy-tiger-1\n{"ok": true, "value": {"url": "https://play.google.com/console"}}',
            stderr="",
        )
        with mock.patch("subprocess.run", return_value=fake) as run_mock:
            res = browser_host.execute_browser_script(
                "return 1;",
                env={"DEVTEAM_BROWSER_BRIDGE_CMD": "my-bridge --json"},
            )
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, '{"ok": true, "value": {"url": "https://play.google.com/console"}}')

    def test_store_status_returns_host_request_under_antigravity(self) -> None:
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}, clear=False):
            data, why = store_status._console_text(Path("."), account="Test", package="com.example.app")
        self.assertEqual(data, {})
        self.assertIn("BROWSER_HOST_REQUEST", why)


if __name__ == "__main__":
    unittest.main()
