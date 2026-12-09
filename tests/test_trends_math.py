"""The Trends helpers are pure JavaScript; run them under node and check the rules that keep the page honest."""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TrendMathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run(["node", "--import", "./tests/js/register.mjs", "tests/js/trend_math.mjs"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        cls.out = json.loads(done.stdout)

    def test_week_in_progress_is_never_complete(self):
        weeks = self.out["weeks"]
        self.assertEqual([w["complete"] for w in weeks], [True, True, False])
        self.assertEqual(weeks[-1]["start"], "2026-12-07")
        self.assertEqual(weeks[-1]["miles"], 7.05)

    def test_recent_average_uses_only_complete_weeks(self):
        self.assertEqual(self.out["avg2"]["weeks"], 2)
        self.assertAlmostEqual(self.out["avg2"]["value"], (10 + 25) / 2)

    def test_week_boundaries_are_monday_to_sunday(self):
        self.assertEqual(self.out["monday"], "2026-12-07")
        self.assertEqual(self.out["sunday"], "2026-12-07")

    def test_median_and_empty(self):
        self.assertEqual(self.out["median"], [2, 2.5, None])

    def test_sparse_data_gives_no_baseline_or_average(self):
        self.assertIsNone(self.out["rollNull"])
        self.assertIsNone(self.out["baselineNeedsData"])

    def test_rolling_and_baseline_values(self):
        self.assertAlmostEqual(self.out["roll"], 50, delta=6)
        self.assertAlmostEqual(self.out["baseline"], 50, delta=10)

    def test_thin_months_are_not_summarised(self):
        self.assertEqual([(m["month"], m["runs"], m["paceSec"]) for m in self.out["months"]], [("2026-10", 3, 510), ("2026-11", 1, None)])


if __name__ == "__main__":
    unittest.main()
