import unittest
from utils.configuration import load_layout
from utils.planner import build_plan

class ConfigTests(unittest.TestCase):
    def test_layout_contains_verification_and_welcome(self):
        data = load_layout()
        self.assertEqual(data["verification"]["emoji"], "✅")
        self.assertIn("client", data["verification"].get("extra_role_names", []))
        self.assertIn("client", [r["name"] for r in data["roles"]])
        self.assertIn("template_banner_enabled", data["welcome"])
        self.assertEqual(len(data["categories"]), 8)

    def test_preview_plan_is_nonempty(self):
        self.assertTrue(build_plan(load_layout()))

if __name__ == "__main__":
    unittest.main()
