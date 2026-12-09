"""F-1: the Python evidence rules (services/compare.py) and the dashboard's JavaScript (lib/evidence.js via lib/plan.js) must agree on the same scratch database.
Runs the real lib/plan.js under node with the Next "@/" alias and the database stubbed to the scratch file. Skipped when node is not installed."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from datetime import date

from tests import _path  # noqa: F401
from services import compare, matching, plan
from tests.test_actuals import Env, HEAVY, DONE_AS_PRESCRIBED, MILE, add_activity, copy
from tests.test_plan import EASY, MON, TUE, WED, THU, FRI, SAT, WEEK, TUESDAY_RUN
from tests.test_actuals import TODAY

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(day, title, miles=None):
    session = {"session_date": day, "category": "run", "subtype": "easy", "title": title}
    if miles:
        session["target_distance_mi"] = miles
    return session


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class EvidenceCrossCheck(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([
            run(MON, "no evidence", 5), run(TUE, "full", 5), run(WED, "short", 5), run(THU, "no distance", 5), run(FRI, "orphan link", 5), run(SAT, "no target"),
            dict(HEAVY, session_date=THU, title="Heavy lower"),
            {"session_date": FRI, "category": "strength", "subtype": "upper", "title": "Upper", "structure": {"exercises": [
                {"name": "Bench press", "category": "push", "work": [{"sets": 3, "reps": 5, "weight_value": 135, "weight_unit": "lb"}]}]}},
            {"session_date": SAT, "category": "strength", "subtype": "lower", "title": "Skipped lift", "structure": {"exercises": [
                {"name": "Deadlift", "category": "hinge", "work": [{"sets": 3, "reps": 5, "weight_value": 225, "weight_unit": "lb"}]}]}},
            {"session_date": MON, "category": "run", "subtype": "easy", "title": "two part", "target_distance_mi": 6}])

    def python_view(self):
        view = {}
        connection = __import__("sqlite3").connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            week = compare.annotate_week(connection, plan.get_week(connection, {"date": WEEK}, TODAY))
            for day in week["days"]:
                for item in day["sessions"]:
                    view[item["session_id"]] = {"evidence": item["actual"]["evidence"], "partial": item["actual"]["partial"]}
            unmatched = [a["garmin_activity_id"] for a in week.get("unmatched_activities", [])]
        finally:
            connection.close()
        return view, unmatched

    def js_view(self):
        env = dict(os.environ, EVIDENCE_DB=str(self.db))
        done = subprocess.run(["node", "--import", "./tests/js/register.mjs", "tests/js/week.mjs", WEEK], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        data = json.loads(done.stdout.strip().splitlines()[-1])
        return data["sessions"], data["unmatched"]

    def assert_agree(self):
        python, py_unmatched = self.python_view()
        js, js_unmatched = self.js_view()
        self.assertEqual(python, js)
        self.assertEqual(sorted(py_unmatched, key=str), sorted(js_unmatched, key=str))
        return python

    def test_thresholds_are_the_shared_file(self):
        shared = json.loads(Path(ROOT, "evidence_rules.json").read_text())
        self.assertEqual(matching.PARTIAL_BELOW, shared["partial_below"])

    def test_nothing_linked_or_recorded(self):
        view = self.assert_agree()
        self.assertTrue(all(v["evidence"] == "none_yet" for v in view.values()))

    def test_runs_linked_in_full_short_and_with_unknown_distance(self):
        add_activity(self.db, 8001, TUE, distance_m=5 * MILE, duration_s=2400)
        add_activity(self.db, 8002, WED, distance_m=3 * MILE, duration_s=1500)
        add_activity(self.db, 8003, THU, distance_m=0, duration_s=1500)
        add_activity(self.db, 8004, SAT, distance_m=4 * MILE, duration_s=2000)  # linked to a run with no target
        self.link(self.ids["full"], 8001)
        self.link(self.ids["short"], 8002)
        self.link(self.ids["no distance"], 8003)
        self.link(self.ids["no target"], 8004)
        view = self.assert_agree()
        self.assertEqual(view[self.ids["short"]], {"evidence": "garmin_linked", "partial": True})
        self.assertFalse(view[self.ids["full"]]["partial"])
        self.assertFalse(view[self.ids["no distance"]]["partial"])

    def test_exactly_at_the_threshold_is_not_partial(self):
        add_activity(self.db, 8010, MON, distance_m=4.5 * MILE, duration_s=2100)
        self.link(self.ids["no evidence"], 8010)
        self.assertFalse(self.assert_agree()[self.ids["no evidence"]]["partial"])

    def test_a_link_whose_activity_row_is_missing(self):
        add_activity(self.db, 8020, FRI, distance_m=5 * MILE, duration_s=2400)
        self.link(self.ids["orphan link"], 8020)
        self.sql("SELECT 1")
        import sqlite3
        connection = sqlite3.connect(self.db)
        connection.execute("DELETE FROM activities WHERE garmin_activity_id = 8020")
        connection.commit()
        connection.close()
        view = self.assert_agree()
        self.assertEqual(view[self.ids["orphan link"]], {"evidence": "garmin_linked", "partial": False})

    def test_two_activities_make_one_session(self):
        add_activity(self.db, 8030, MON, distance_m=3 * MILE, duration_s=1500)
        add_activity(self.db, 8031, MON, distance_m=3 * MILE, duration_s=1500)
        self.link(self.ids["two part"], 8030)
        self.link(self.ids["two part"], 8031)
        self.assertFalse(self.assert_agree()[self.ids["two part"]]["partial"])

    def test_gym_as_prescribed_partial_and_skipped_exercise(self):
        self.record(session_id=self.ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED))
        self.record(session_id=self.ids["Upper"], entries=[{"name": "Bench press", "sets": [{"repeat": 2, "reps": 5, "weight_value": 135, "weight_unit": "lb"}]}])
        self.record(session_id=self.ids["Skipped lift"], entries=[{"name": "Deadlift", "outcome": "skipped"}])
        view = self.assert_agree()
        self.assertEqual(view[self.ids["Heavy lower"]], {"evidence": "gym_recorded", "partial": False})
        self.assertTrue(view[self.ids["Upper"]]["partial"])
        self.assertTrue(view[self.ids["Skipped lift"]]["partial"])

    def test_declared_status_never_changes_evidence(self):
        self.run_op("plan.update_session", {"session_id": self.ids["full"], "status": "completed"})
        self.run_op("plan.update_session", {"session_id": self.ids["short"], "status": "skipped"})
        view = self.assert_agree()
        self.assertEqual(view[self.ids["full"]]["evidence"], "none_yet")

    def test_unmatched_activities_agree(self):
        add_activity(self.db, 8040, WED, distance_m=2 * MILE, duration_s=1200)
        add_activity(self.db, 8041, SAT, kind="strength_training", sub_sport="strength_training", distance_m=0, duration_s=3000)
        self.link(self.ids["short"], 8040)
        self.assert_agree()


if __name__ == "__main__":
    unittest.main()
