"""B-1: paces are shown as m:ss everywhere, never as decimal minutes (8.58 means 8:35)."""

import re
import shutil
import subprocess
import unittest

from tests import _path

ROOT = _path.ROOT
PAGES = ["app/activities/page.js", "app/activities/[id]/page.js"]


class PaceFormatTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_format_pace_turns_decimal_minutes_into_minutes_and_seconds(self):
        script = ("import { formatPace } from './lib/format.js';"
                  "console.log([8.58, 8.35, 7.9999, 6.6667, 0, null].map(formatPace).join(' '))")
        out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "8:35 8:21 8:00 6:40 -- --", out.stderr)

    def test_activity_pages_format_pace_through_the_m_ss_helpers(self):
        # Iteration 3 moved pace formatting into lib/activityView.js; the pages must not print the view's decimal-minute column.
        for page in PAGES:
            text = (ROOT / page).read_text(encoding="utf-8")
            self.assertNotIn("pace_min_per_mile", text, page)
            self.assertRegex(text, r"formatPace\w*\(|formatSwimPace\(|summaryMetrics\(", page)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_activity_metrics_omit_missing_values_instead_of_printing_fragments(self):
        script = (
            "import { summaryMetrics, formatPaceMi, formatDuration, formatMiles } from './lib/activityView.js';"
            "const strength = summaryMetrics({ garmin_type_key: 'strength_training', activity_type: 'training', distance_m: 0, duration_seconds: 2462, avg_heart_rate_bpm: 76 });"
            "const bare = summaryMetrics({ garmin_type_key: 'running', activity_type: 'running', distance_m: null, duration_seconds: null, avg_heart_rate_bpm: null });"
            "console.log(JSON.stringify({ strength: strength.map((m) => m.label), bare, pace: formatPaceMi(11345.88, 3548), zero: formatPaceMi(0, 100), dur: formatDuration(3548), none: formatDuration(0), mi: formatMiles(0) }));"
        )
        out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
        data = __import__("json").loads(out.stdout)
        self.assertEqual(data["strength"], ["Time", "Avg HR"])  # strength: duration and HR only, no distance or invented sets
        self.assertEqual(data["bare"], [])
        self.assertEqual(data["pace"], "8:23")
        self.assertIsNone(data["zero"])
        self.assertEqual(data["dur"], "59:08")
        self.assertIsNone(data["none"])
        self.assertIsNone(data["mi"])


if __name__ == "__main__":
    unittest.main()
