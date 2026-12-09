"""Stage 3 acceptance: the twelve conversational flows end to end on a scratch database, through the same service and read functions the MCP tools use.
Each test is the example call sequence documented in docs/training-plan.md (Stage 3). Synthetic data only."""

import json
import os
import shutil
import sqlite3
import subprocess
import unittest

from tests import _path  # noqa: F401
from services import compare, journal, matching, plan, schema, strength
from services.writer import WriteService
from tests.test_actuals import Env, HEAVY, DONE_AS_PRESCRIBED, MILE, TODAY, add_activity, copy
from tests.test_evidence_crosscheck import ROOT
from tests.test_plan import EASY, MON, TUE, WED, THU, FRI, WEEK, TUESDAY_RUN
from tests.test_training_context import fill_wellness


class Flows(Env):
    def setUp(self):
        super().setUp()
        connection = sqlite3.connect(self.db)
        schema.ensure(connection)
        fill_wellness(connection, days=14, end=TODAY, resting_hr_bpm=52, sleep_seconds=27000, hrv_last_night_avg=70, body_battery_at_wake=80)
        connection.commit()
        connection.close()
        self.set_config(True, [plan.SCOPE, matching.SCOPE, journal.SCOPE])
        self.service = WriteService(self.db, self.config, plan.OPERATIONS + matching.OPERATIONS + strength.OPERATIONS + journal.OPERATIONS)
        self.actor = self.service.transport_actor("mcp-stdio")
        self.ids = self.save_plan([TUESDAY_RUN, EASY, HEAVY])
        self.heavy, self.threshold, self.easy = self.ids["Heavy lower"], self.ids["Threshold 4x8"], self.ids["Easy"]

    def test_01_retrieve_a_confirmed_strength_session(self):
        week = self.read(plan.get_week, {"date": THU}, TODAY)
        thursday = week["focus"]["sessions"][0]
        self.assertEqual((thursday["title"], thursday["plan_state"], thursday["status"]), ("Heavy lower", "confirmed", "planned"))
        self.assertEqual(week["focus"]["relative"], "today")

    def test_02_to_04_log_correct_and_retrieve_history(self):
        saved = self.record(session_id=self.heavy, text="squats 275 for three sixes, RDL 205 three eights, split squats 40s each hand", entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(saved["compared_with_plan"]["overall"], "as_prescribed")
        fixed = self.correct(saved["log_id"], text="last squat set was five", edits=[{"name": "back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}])
        self.assertEqual((fixed["revision"], self.sql("SELECT COUNT(*) FROM training_strength_logs")), (2, [(1,)]))
        history = self.read(strength.get_history, {"exercise": "back squat"}, TODAY)
        last = history["sessions"][0]
        self.assertEqual(last["log_id"], saved["log_id"])
        self.assertIn("5 @ 275", json.dumps(last))
        self.assertEqual(self.sql("SELECT supplied_text FROM training_strength_log_revisions ORDER BY revision")[0][0], "squats 275 for three sixes, RDL 205 three eights, split squats 40s each hand")

    def test_05_to_07_suggest_then_link_only_when_confirmed_then_compare(self):
        add_activity(self.db, 9301, TUE, laps=[("warmup", 960, 2 * MILE, 135)] + [x for _ in range(4) for x in (("interval", 480, 480 / 405 * MILE, 165), ("recovery", 120, 300, 150))] + [("cooldown", 700, 1.4 * MILE, 140)])
        view = self.versus(session_id=self.threshold)
        self.assertIn(view["suggestions"]["verdict"], ("likely", "ambiguous"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_activity_links"), [(0,)])  # suggesting never links
        self.link(self.threshold, 9301, reason="athlete confirmed")
        linked = self.versus(session_id=self.threshold)
        self.assertEqual(linked["evidence"]["evidence"], "garmin_linked")
        self.assertEqual(linked["declared_status"], "planned")  # a link is evidence, not a declaration
        self.assertIn("comparison", linked)

    def test_08_and_09_weekly_miles_once_with_recovery_and_load(self):
        add_activity(self.db, 9301, TUE, distance_m=9 * MILE, duration_s=4200)
        add_activity(self.db, 9302, WED, distance_m=5 * MILE, duration_s=2400)
        self.link(self.threshold, 9301)
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        week = self.versus(week=WEEK)
        self.assertEqual((week["running"]["actual_miles"], week["running"]["miles_linked_to_plan"], week["running"]["miles_not_linked"]), (14.0, 9.0, 5.0))
        self.assertEqual(week["prescription"]["planned_run_miles_week"], 14)
        self.assertEqual(week["gym"]["working_sets"], 9)
        self.assertTrue(week["recovery"]["available"])
        self.assertEqual(week["recovery"]["averages"]["resting_hr_bpm"], 52.0)

    def test_10_a_proposed_change_does_not_touch_the_confirmed_prescription(self):
        before = self.read(plan.get_session, {"session_id": self.easy})
        proposal = self.service.execute("plan.update_session", {"session_id": self.easy, "target_distance_mi": 3}, self.key(), self.actor)
        self.assertTrue(proposal["needs_confirmation"])
        self.assertEqual(self.read(plan.get_session, {"session_id": self.easy}), before)
        applied = self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)["result"]
        self.assertEqual(applied["session"]["target_distance_mi"], 3)

    def test_11_journal_still_works(self):
        saved = self.service.execute("journal.add_note", {"text": "legs feel heavy", "note_date": TUE}, self.key(), self.actor)["result"]
        notes = journal.get_notes(sqlite3.connect(f"file:{self.db}?mode=ro", uri=True), {})
        self.assertEqual([n["note_id"] for n in notes["notes"]], [saved["note_id"]])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_12_dashboard_agrees_with_the_backend(self):
        add_activity(self.db, 9301, TUE, distance_m=9 * MILE, duration_s=4200)
        self.link(self.threshold, 9301)
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED[:2]))
        done = subprocess.run(["node", "--import", "./tests/js/register.mjs", "tests/js/week.mjs", WEEK], cwd=ROOT, env=dict(os.environ, EVIDENCE_DB=str(self.db)), capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        js = json.loads(done.stdout.strip().splitlines()[-1])["sessions"]
        connection = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        week = compare.annotate_week(connection, plan.get_week(connection, {"date": WEEK}, TODAY))
        python = {i["session_id"]: {"evidence": i["actual"]["evidence"], "partial": i["actual"]["partial"]} for d in week["days"] for i in d["sessions"]}
        self.assertEqual(python, js)
        self.assertEqual(python[self.heavy], {"evidence": "gym_recorded", "partial": True})


if __name__ == "__main__":
    unittest.main()
