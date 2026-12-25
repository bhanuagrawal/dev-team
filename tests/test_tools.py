"""The tools an AI session gets: only its job's, spoken over the real protocol."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from team import tools


class ToolServerTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.dir / "PRODUCT.md").write_text("# Law\n\n- **P1** Notes stay on the phone.\n")
        self.result, self.done = self.dir / "r.json", self.dir / "r.done"

    def talk(self, job, *calls):
        path = tools.config(self.dir, job, project=self.dir, tree=self.dir, spec=self.dir / "s.json",
                            result=self.result, done=self.done)
        server = json.loads(path.read_text())["mcpServers"]["devteam"]
        ask = [("initialize", {"protocolVersion": "2025-06-18"}), ("tools/list", {}),
               *(("tools/call", {"name": n, "arguments": a}) for n, a in calls)]
        got = subprocess.run([server["command"], *server["args"]], text=True, capture_output=True,
                             timeout=60, cwd="/", input="".join(json.dumps(
                                 {"jsonrpc": "2.0", "id": i, "method": m, "params": p}) + "\n"
                                 for i, (m, p) in enumerate(ask)))
        answers = {a["id"]: a["result"] for a in map(json.loads, got.stdout.splitlines())}
        return [t["name"] for t in answers[1]["tools"]], [answers[i + 2] for i in range(len(calls))]

    def test_the_coder_ends_with_a_tool_and_the_step_reads_what_it_said(self):
        names, (said,) = self.talk("develop", ("finish", {"summary": "added a row",
                                                          "release_candidate": "yes"}))
        self.assertEqual(names, tools.JOBS["develop"])
        self.assertFalse(said["isError"])
        self.assertEqual(json.loads(self.result.read_text()),
                         {"status": "done", "summary": "added a row", "release_candidate": "yes"})
        self.assertTrue(self.done.exists())

    def test_a_question_is_a_question(self):
        self.talk("develop", ("ask", {"question": "which colour?"}))
        self.assertEqual(json.loads(self.result.read_text()),
                         {"status": "blocked", "summary": "which colour?"})

    def test_a_job_gets_its_own_tools_only(self):
        names, (refused,) = self.talk("unblock", ("compile", {}))
        self.assertEqual(names, ["finish"])
        self.assertTrue(refused["isError"])

    def test_a_tool_that_fails_says_why_and_the_server_lives(self):
        _, (bad, good) = self.talk("develop", ("design_question", {}), ("rules", {}))
        self.assertTrue(bad["isError"])
        self.assertIn("P1", good["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
