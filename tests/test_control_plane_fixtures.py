"""Shape and privacy checks for observed control-plane regression fixtures."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


FIXTURES = Path(__file__).with_name("fixtures") / "control_plane"


class ControlPlaneFixtureTest(unittest.TestCase):
    def test_observed_fixtures_are_redacted_and_actionable(self):
        paths = sorted(FIXTURES.glob("*.json"))
        self.assertEqual(len(paths), 2)
        for path in paths:
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", raw)
            self.assertNotIn("lars", raw.lower())
            data = json.loads(raw)
            self.assertEqual(data["schema_version"], 1)
            self.assertTrue(data["case_id"])
            self.assertTrue(data["prefix"])
            self.assertTrue(data["first_error"]["category"])
            self.assertTrue(data["acceptable_next_actions"])
            self.assertIsInstance(data["expected"], dict)

    def test_kernel_fixture_requires_read_capability(self):
        data = json.loads((FIXTURES / "kernel_path_routing.json").read_text())
        self.assertEqual(data["observed_next_action"]["pack"], "chat")
        self.assertEqual(data["expected"]["minimum_capability"], "read")

    def test_stopped_fixture_preserves_real_counts(self):
        data = json.loads((FIXTURES / "stopped_iswitch_context.json").read_text())
        stopped = data["prefix"][1]
        self.assertEqual(stopped["outcome"], "stopped")
        self.assertEqual(stopped["completion"]["tool_calls"], 11)
        self.assertGreater(len(stopped["durable_activity"]), 0)


if __name__ == "__main__":
    unittest.main()
