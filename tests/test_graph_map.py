import copy
import unittest

from team import graph_map


class GraphMapTest(unittest.TestCase):
    def test_the_map_and_the_code_agree(self):
        self.assertEqual(graph_map.problems(), [])

    def test_a_forgotten_step_route_or_command_is_noticed(self):
        m = copy.deepcopy(graph_map.load())
        del m["steps"]["walk"]
        m["steps"]["review"]["goes"].pop("ask")
        m["steps"]["pick"]["verbs"] = ["no-such-verb"]
        said = "\n".join(graph_map.problems(m))
        for part in ("walk: in the code", "review: the map explains", "no-such-verb"):
            self.assertIn(part, said)

    def test_one_step_can_be_read_alone(self):
        said = graph_map.text("review")
        self.assertIn("part of Build", said)
        self.assertIn("fix -> develop", said)


if __name__ == "__main__":
    unittest.main()
