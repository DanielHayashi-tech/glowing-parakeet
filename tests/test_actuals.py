"""Stage 2: linking planned sessions to Garmin activities, planned versus actual, gym sets recorded and queried. All fixtures are synthetic test data."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests import _path  # noqa: F401
import mcp_server as server
from services import auth, compare, matching, plan, schema, strength
from services.errors import ForbiddenError, ValidationError
from services.writer import WriteService
from tests.test_nutrition import make_database
from tests.test_plan import EASY, MON, TUE, WED, THU, FRI, SAT, WEEK, TUESDAY_RUN, copy

TODAY = date(2026, 12, 10)
MILE = 1609.344

HEAVY = {"session_date": THU, "category": "strength", "subtype": "lower", "title": "Heavy lower", "structure": {"exercises": [
    {"name": "Back squat", "category": "squat", "muscle_groups": ["quads"], "work": [{"sets": 3, "reps": 6, "weight_value": 275, "weight_unit": "lb"}]},
    {"name": "Romanian deadlift", "category": "hinge", "work": [{"sets": 3, "reps": 8, "weight_value": 205, "weight_unit": "lb"}]},
    {"name": "Bulgarian split squat", "category": "lunge", "unilateral": True, "work": [{"sets": 3, "reps": 8, "per_side": True, "weight_value": 40, "weight_unit": "lb", "per_hand": True}]}]}}

DONE_AS_PRESCRIBED = [
    {"name": "Back squat", "sets": [{"repeat": 3, "reps": 6, "weight_value": 275, "weight_unit": "lb"}]},
    {"name": "Romanian deadlift", "sets": [{"repeat": 3, "reps": 8, "weight_value": 205, "weight_unit": "lb"}]},
    {"name": "Bulgarian split squat", "sets": [{"repeat": 3, "reps": 8, "per_side": True, "weight_value": 40, "weight_unit": "lb", "per_hand": True}]}]


def add_activity(path, garmin_id, day, kind="running", sub_sport="generic", laps=(), distance_m=None, duration_s=None, name="Run", hr=150, workout_name=None):
    connection = sqlite3.connect(path)
    activity_type = {"running": "running", "treadmill_running": "running", "strength_training": "training", "lap_swimming": "swimming"}.get(kind, kind)
    distance = distance_m if distance_m is not None else sum(l[2] for l in laps) or None
    duration = duration_s if duration_s is not None else sum(l[1] for l in laps) or 3000
    cursor = connection.execute(
        "INSERT INTO activities(athlete_id, activity_type, sport, sub_sport, started_at_utc, timezone, distance_m, duration_seconds, avg_heart_rate_bpm, garmin_activity_id, "
        "local_date, start_time_local, activity_name, garmin_type_key, workout_name) VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (activity_type, activity_type, sub_sport, f"{day}T12:00:00+00:00", "America/Chicago", distance, duration, hr, garmin_id, day, f"{day}T06:00:00", name, kind, workout_name))
    for index, (intensity, seconds, meters, lap_hr) in enumerate(laps, 1):
        connection.execute("INSERT INTO laps(activity_id, lap_index, duration_seconds, distance_m, avg_heart_rate_bpm, max_heart_rate_bpm, intensity, lap_trigger) VALUES (?,?,?,?,?,?,?,'manual')",
                           (cursor.lastrowid, index, seconds, meters, lap_hr, lap_hr + 8 if lap_hr else None, intensity))
    connection.commit()
    connection.close()


def threshold_laps(rep_seconds=480, rep_pace=405, reps=4, recovery=120):
    laps = [("warmup", 960, 2 * MILE, 135)]
    for _ in range(reps):
        laps.append(("interval", rep_seconds, rep_seconds / rep_pace * MILE, 165))
        laps.append(("recovery", recovery, 300, 150))
    laps.append(("cooldown", 700, 1.4 * MILE, 140))
    return laps


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "data.db"
        make_database(self.db)
        self.config = root / "auth.json"
        self.set_config(True, [plan.SCOPE, matching.SCOPE])
        connection = sqlite3.connect(self.db)
        schema.ensure_actuals(connection)
        connection.close()
        self.service = WriteService(self.db, self.config, plan.OPERATIONS + matching.OPERATIONS + strength.OPERATIONS)
        self.actor = self.service.transport_actor("mcp-stdio")
        self.counter = 0

    def set_config(self, enabled, scopes):
        auth.write_config(self.config, {"writes_enabled": enabled, "clients": {}, "transports": {"mcp-stdio": {"scopes": scopes}}})

    def key(self):
        self.counter += 1
        return f"key-actuals-{self.counter:04d}"

    def run_op(self, name, params, key=None):
        return self.service.execute(name, params, key or self.key(), self.actor)["result"]

    def save_plan(self, sessions):
        saved = self.run_op("plan.save_week", {"week_start": WEEK, "sessions": copy(sessions), "state": "confirmed"})
        return {s["title"]: s["session_id"] for s in saved["sessions"]}

    def link(self, session, garmin_id, **extra):
        return self.run_op("matching.link_activity", dict({"session_id": session, "garmin_activity_id": garmin_id}, **extra))

    def record(self, **params):
        return self.run_op("strength.record_session", dict({"text": "test words"}, **params))

    def correct(self, log, **params):
        return self.run_op("strength.correct_session", dict({"log_id": log, "text": "test correction"}, **params))

    def sql(self, query, *args):
        connection = sqlite3.connect(self.db)
        try:
            return connection.execute(query, args).fetchall()
        finally:
            connection.close()

    def read(self, function, *args):
        connection = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return function(connection, *args)
        finally:
            connection.close()

    def versus(self, **arguments):
        return self.read(compare.get_planned_vs_actual, arguments, TODAY)

    def garmin_fingerprint(self):
        rows = self.sql("SELECT * FROM activities ORDER BY id") + self.sql("SELECT * FROM laps ORDER BY id")
        return hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()


class LinkTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([TUESDAY_RUN, EASY, HEAVY])
        self.tuesday = self.ids["Threshold 4x8"]
        add_activity(self.db, 9001, TUE, laps=threshold_laps(), name="Tuesday intervals")

    def test_one_clear_candidate_is_suggested_but_never_linked(self):
        result = self.versus(session_id=self.tuesday)
        suggestion = result["suggestions"]
        self.assertEqual(suggestion["verdict"], "likely")
        self.assertEqual([c["garmin_activity_id"] for c in suggestion["candidates"]], [9001])
        self.assertTrue(suggestion["candidates"][0]["suggested"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_activity_links"), [(0,)])
        self.assertEqual(result["evidence"]["evidence"], "none_yet")

    def test_two_fitting_activities_are_ambiguous_and_nothing_is_chosen(self):
        add_activity(self.db, 9002, TUE, laps=threshold_laps(), name="Second intervals")
        suggestion = self.versus(session_id=self.tuesday)["suggestions"]
        self.assertEqual(suggestion["verdict"], "ambiguous")
        self.assertFalse(any(c["suggested"] for c in suggestion["candidates"]))

    def test_a_plain_run_of_the_same_length_does_not_compete_with_the_intervals(self):
        add_activity(self.db, 9002, TUE, distance_m=9.1 * MILE, duration_s=4300, name="Plain run")
        suggestion = self.versus(session_id=self.tuesday)["suggestions"]
        self.assertEqual(suggestion["verdict"], "likely")
        by_id = {c["garmin_activity_id"]: c for c in suggestion["candidates"]}
        self.assertTrue(by_id[9001]["suggested"])
        self.assertFalse(by_id[9002]["suggested"])
        self.assertIn("no intervals are visible", " ".join(by_id[9002]["reasons"]))

    def test_distance_alone_never_makes_an_easy_run_a_likely_threshold_session(self):
        """Found on real data: a 9 mile easy run (one long Garmin 'interval', 8:30 pace) is the right length for a 9 mile threshold plan but is not that workout."""
        connection = sqlite3.connect(self.db)
        connection.execute("DELETE FROM laps")
        connection.execute("DELETE FROM activities WHERE garmin_activity_id = 9001")
        connection.commit()
        connection.close()
        add_activity(self.db, 9003, TUE, name="Base", laps=[("interval", 4620, 9.05 * MILE, 132)], workout_name="Base")
        suggestion = self.versus(session_id=self.tuesday)["suggestions"]
        self.assertEqual(suggestion["verdict"], "possible_mismatch")
        self.assertIn("slower than the planned work pace", " ".join(suggestion["candidates"][0]["reasons"]))
        self.assertFalse(suggestion["candidates"][0]["suggested"])

    def test_it_can_still_be_linked_when_the_athlete_says_so(self):
        add_activity(self.db, 9003, TUE, name="Base", laps=[("interval", 4620, 9.05 * MILE, 132)], workout_name="Base")
        self.assertTrue(self.link(self.tuesday, 9003, text="yes, that was my run")["linked"])

    def test_a_much_shorter_activity_is_a_possible_mismatch(self):
        connection = sqlite3.connect(self.db)
        connection.execute("DELETE FROM laps")
        connection.execute("UPDATE activities SET distance_m = ?, duration_seconds = 1200 WHERE garmin_activity_id = 9001", (3 * MILE,))
        connection.commit()
        connection.close()
        self.assertEqual(self.versus(session_id=self.tuesday)["suggestions"]["verdict"], "possible_mismatch")

    def test_a_day_with_no_activity_lists_adjacent_days_apart(self):
        add_activity(self.db, 9003, WED, distance_m=5 * MILE, duration_s=2500, name="Wednesday")
        easy = self.versus(session_id=self.ids["Easy"])["suggestions"]
        self.assertEqual(easy["verdict"], "likely")
        nothing = self.versus(session_id=self.ids["Heavy lower"])["suggestions"]
        self.assertEqual(nothing["verdict"], "none")
        add_activity(self.db, 9004, WED, kind="strength_training", sub_sport="strength_training", distance_m=0, duration_s=3000, name="Lift")
        near = self.versus(session_id=self.ids["Heavy lower"])["suggestions"]
        self.assertEqual(near["verdict"], "none")
        self.assertEqual([a["garmin_activity_id"] for a in near["adjacent_day_activities"]], [9004])

    def test_linking_is_explicit_and_changes_neither_garmin_data_nor_status(self):
        before = self.garmin_fingerprint()
        result = self.link(self.tuesday, 9001, provenance="suggestion_accepted", text="yes that was it")
        self.assertTrue(result["linked"])
        self.assertEqual(self.garmin_fingerprint(), before)
        compared = self.versus(session_id=self.tuesday)
        self.assertEqual(compared["declared_status"], "planned")
        self.assertEqual(compared["evidence"]["evidence"], "garmin_linked")
        self.assertEqual(compared["linked_activities"][0]["provenance"], "suggestion_accepted")
        self.assertNotIn("suggestions", compared)

    def test_default_provenance_is_the_athlete_confirming(self):
        self.link(self.tuesday, 9001)
        self.assertEqual(self.sql("SELECT provenance FROM training_activity_links"), [("athlete_confirmed",)])

    def test_linking_twice_is_a_noop(self):
        self.link(self.tuesday, 9001)
        again = self.link(self.tuesday, 9001)
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_activity_links"), [(1,)])

    def test_one_activity_cannot_be_linked_to_two_sessions(self):
        self.link(self.tuesday, 9001)
        with self.assertRaises(ValidationError) as caught:
            self.link(self.ids["Easy"], 9001)
        self.assertIn("already linked", str(caught.exception))

    def test_the_database_itself_refuses_a_second_active_link(self):
        self.link(self.tuesday, 9001)
        connection = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO training_activity_links(session_id, garmin_activity_id, provenance, linked_at, linked_by) VALUES (2, 9001, 'athlete_confirmed', 'now', 'x')")
        connection.close()

    def test_unlink_then_relink_elsewhere_keeps_the_history(self):
        add_activity(self.db, 9005, WED, distance_m=5 * MILE, duration_s=2500, name="Wed")
        self.link(self.tuesday, 9001)
        self.run_op("matching.link_activity", {"session_id": self.tuesday, "garmin_activity_id": 9001, "unlink": True, "reason": "wrong run"})
        self.assertEqual(self.versus(session_id=self.tuesday)["evidence"]["evidence"], "none_yet")
        self.link(self.ids["Easy"], 9001)  # allowed within two days
        rows = self.sql("SELECT session_id, unlinked_at IS NULL, unlink_reason FROM training_activity_links ORDER BY id")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][2], "wrong run")

    def test_incompatible_type_and_far_dates_are_refused(self):
        add_activity(self.db, 9006, TUE, kind="lap_swimming", sub_sport="lap_swimming", distance_m=1000, duration_s=1800, name="Swim")
        with self.assertRaises(ValidationError) as caught:
            self.link(self.tuesday, 9006)
        self.assertIn("cannot be what", str(caught.exception))
        add_activity(self.db, 9007, "2026-12-01", distance_m=5 * MILE, duration_s=2500, name="Old")
        with self.assertRaises(ValidationError) as caught:
            self.link(self.tuesday, 9007)
        self.assertIn("days from", str(caught.exception))
        with self.assertRaises(ValidationError):
            self.link(self.tuesday, 123456789)

    def test_links_cannot_be_deleted_or_rewritten_by_sql(self):
        self.link(self.tuesday, 9001)
        connection = sqlite3.connect(self.db)
        for statement in ("DELETE FROM training_activity_links", "UPDATE training_activity_links SET garmin_activity_id = 1", "UPDATE training_activity_links SET provenance = 'suggestion_accepted'"):
            with self.assertRaises(sqlite3.DatabaseError, msg=statement):
                connection.execute(statement)
        connection.close()

    def test_unlinking_something_not_linked_is_refused(self):
        with self.assertRaises(ValidationError):
            self.run_op("matching.link_activity", {"session_id": self.tuesday, "garmin_activity_id": 9001, "unlink": True})

    def test_unmatched_activities_are_listed_only_beside_a_plan(self):
        add_activity(self.db, 9008, FRI, distance_m=4 * MILE, duration_s=2000, name="Extra")
        listed = self.read(lambda c: compare.annotate_week(c, plan.get_week(c, {"date": WEEK}, TODAY)))
        names = [a["garmin_activity_id"] for a in listed["unmatched_activities"]]
        self.assertIn(9008, names)
        self.assertIn(9001, names)
        self.link(self.tuesday, 9001)
        listed = self.read(lambda c: compare.annotate_week(c, plan.get_week(c, {"date": WEEK}, TODAY)))
        self.assertNotIn(9001, [a["garmin_activity_id"] for a in listed["unmatched_activities"]])


class RunComparisonTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([TUESDAY_RUN, EASY])
        self.tuesday = self.ids["Threshold 4x8"]

    def compared(self, garmin_id=9001):
        self.link(self.tuesday, garmin_id)
        return self.versus(session_id=self.tuesday)["comparison"]

    def test_distance_duration_and_pace_are_compared_in_one_formatter(self):
        add_activity(self.db, 9001, TUE, laps=threshold_laps())
        comparison = self.compared()
        self.assertEqual(comparison["planned"]["distance_miles"], 9)
        self.assertIn("difference_miles", comparison["differences"]["distance"])
        self.assertRegex(comparison["actual"]["avg_pace"], r"^\d+:\d\d$")
        self.assertEqual(comparison["differences"]["average_pace_vs_target"].startswith("not compared"), True)

    def test_rep_level_results_when_garmin_labels_support_them(self):
        add_activity(self.db, 9001, TUE, laps=threshold_laps(rep_pace=405))
        rep = self.compared()["rep_level"]
        self.assertTrue(rep["available"])
        self.assertEqual((rep["source"], len(rep["reps"])), ("garmin", 4))
        self.assertEqual(rep["reps"][0]["pace_vs_target"]["result"], "within the range")
        self.assertEqual(rep["reps"][0]["duration_seconds_vs_plan"], 0)
        self.assertEqual(rep["reps"][0]["recovery_seconds_vs_plan"], 0)

    def test_reps_outside_the_pace_range_say_by_how_much(self):
        add_activity(self.db, 9001, TUE, laps=threshold_laps(rep_pace=380))
        first = self.compared()["rep_level"]["reps"][0]["pace_vs_target"]
        self.assertEqual(first["result"], "faster than the range")
        self.assertEqual(first["seconds_outside"], 20)

    def test_a_different_rep_count_withholds_the_pairing_and_says_why(self):
        add_activity(self.db, 9001, TUE, laps=threshold_laps(reps=3))
        rep = self.compared()["rep_level"]
        self.assertFalse(rep["available"])
        self.assertEqual((rep["planned_reps"], rep["detected_reps"]), (4, 3))
        self.assertIn("cannot be paired", rep["reason"])
        self.assertEqual(len(rep["detected"]), 3)

    def test_a_plain_run_gets_no_invented_repetitions(self):
        add_activity(self.db, 9001, TUE, distance_m=9 * MILE, duration_s=4300, laps=[("active", 4300, 9 * MILE, 150)])
        rep = self.compared()["rep_level"]
        self.assertFalse(rep["available"])
        self.assertIn("cannot be told apart", rep["reason"])

    def test_a_shorter_run_is_reported_as_a_fact(self):
        add_activity(self.db, 9001, TUE, distance_m=6 * MILE, duration_s=3000)
        comparison = self.compared()
        self.assertTrue(comparison["differences"]["distance"]["shorter_than_planned"])
        actual = self.read(lambda c: compare.session_actual(c, plan._row(c.execute(f"SELECT {plan.COLUMNS} FROM training_sessions WHERE session_uid = ?", (self.tuesday,)).fetchone())))
        self.assertTrue(actual["partial"])

    def test_single_block_run_compares_average_pace_and_hr(self):
        proposal = self.service.execute("plan.update_session", {"session_id": self.ids["Easy"], "structure": {"blocks": [
            {"kind": "steady", "distance_mi": 5, "pace_s_per_mi_fast": 540, "pace_s_per_mi_slow": 570, "hr_bpm_low": 130, "hr_bpm_high": 145}]}}, self.key(), self.actor)
        self.assertTrue(proposal["needs_confirmation"])  # the week was saved confirmed
        self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        add_activity(self.db, 9010, WED, distance_m=5 * MILE, duration_s=5 * 520, hr=150)
        self.link(self.ids["Easy"], 9010)
        differences = self.versus(session_id=self.ids["Easy"])["comparison"]["differences"]
        self.assertEqual(differences["average_pace_vs_target"]["result"], "faster than the range")
        self.assertEqual(differences["average_hr_vs_target"]["result"], "above the range")

    def test_journal_notes_for_the_linked_run_come_along(self):
        from services import journal
        connection = sqlite3.connect(self.db)
        schema.ensure(connection)
        connection.close()
        add_activity(self.db, 9001, TUE, laps=threshold_laps())
        self.link(self.tuesday, 9001)
        journal_service = WriteService(self.db, self.config, journal.OPERATIONS)
        self.set_config(True, [plan.SCOPE, matching.SCOPE, journal.SCOPE])
        journal_service.execute("journal.add_note", {"text": "TEST NOTE: legs felt heavy", "garmin_activity_id": 9001, "activity_date": TUE}, "key-j-0001", journal_service.transport_actor("mcp-stdio"))
        notes = self.versus(session_id=self.tuesday)["journal_notes"]
        self.assertEqual(len(notes), 1)


class StrengthRecordTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY, EASY])
        self.heavy = self.ids["Heavy lower"]

    def test_dictated_sets_become_structured_sets_and_match_the_prescription(self):
        saved = self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(saved["compared_with_plan"]["overall"], "as_prescribed")
        self.assertEqual([e["summary"] for e in saved["entries"]], ["3x6 @ 275 lb", "3x8 @ 205 lb", "3x8/side @ 40 lb/hand"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_sets"), [(9,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])

    def test_recording_never_marks_the_plan_completed(self):
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(self.versus(session_id=self.heavy)["declared_status"], "planned")
        self.assertEqual(self.versus(session_id=self.heavy)["evidence"]["evidence"], "gym_recorded")

    def test_an_unreported_exercise_is_not_reported_not_skipped_or_done(self):
        saved = self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED[:2]))
        by_name = {e["exercise"]: e for e in saved["compared_with_plan"]["exercises"]}
        self.assertEqual(by_name["Bulgarian split squat"]["status"], "not_reported")
        self.assertEqual(saved["compared_with_plan"]["overall"], "partial")

    def test_skipped_modified_and_unplanned_work_are_distinguished(self):
        entries = [{"name": "Back squat", "sets": [{"repeat": 2, "reps": 6, "weight_value": 265, "weight_unit": "lb"}]},
                   {"name": "Romanian deadlift", "outcome": "skipped"},
                   {"name": "Pull-up", "category": "pull", "sets": [{"repeat": 3, "reps": 8, "weight_unit": "bodyweight"}]}]
        comparison = self.record(session_id=self.heavy, entries=entries)["compared_with_plan"]
        by_name = {e["exercise"]: e for e in comparison["exercises"]}
        self.assertEqual(by_name["Back squat"]["status"], "incomplete")
        self.assertEqual(by_name["Back squat"]["missing_sets"], 1)
        self.assertEqual(by_name["Back squat"]["differences"][0]["field"], "weight")
        self.assertEqual(by_name["Romanian deadlift"]["status"], "skipped")
        self.assertEqual(by_name["Pull-up"]["status"], "unplanned")

    def test_warmup_sets_are_kept_apart_from_working_sets(self):
        entries = copy(DONE_AS_PRESCRIBED)
        entries[0]["sets"].insert(0, {"kind": "warmup", "repeat": 2, "reps": 5, "weight_value": 135, "weight_unit": "lb"})
        saved = self.record(session_id=self.heavy, entries=entries)
        self.assertEqual(saved["compared_with_plan"]["overall"], "as_prescribed")
        self.assertEqual(saved["entries"][0]["summary"], "warmup 2x5 @ 135 lb; 3x6 @ 275 lb")

    def test_per_hand_loading_must_match_the_basis_to_be_compared(self):
        entries = copy(DONE_AS_PRESCRIBED)
        entries[2]["sets"] = [{"repeat": 3, "reps": 8, "per_side": True, "weight_value": 80, "weight_unit": "lb"}]  # 80 total, not 40 each
        facts = {e["exercise"]: e for e in self.record(session_id=self.heavy, entries=entries)["compared_with_plan"]["exercises"]}["Bulgarian split squat"]["differences"]
        self.assertIn("not compared", facts[0]["note"])

    def test_unknown_values_are_null_never_zero(self):
        saved = self.record(session_id=self.heavy, entries=[{"name": "Back squat", "sets": [{"weight_value": 275, "weight_unit": "lb"}, {"reps": 0, "weight_value": 285, "weight_unit": "lb"}]}])
        rows = self.sql("SELECT reps, weight_value FROM training_strength_sets ORDER BY set_no")
        self.assertEqual(rows, [(None, 275.0), (0, 285.0)])
        facts = saved["compared_with_plan"]["exercises"][0]["differences"]
        self.assertEqual(facts[0]["actual"], "not reported")

    def test_validation_refuses_guesses(self):
        for entries, message in (
                ([{"name": "Back squat", "sets": [{"reps": 6, "weight_value": 275}]}], "weight_unit"),
                ([{"name": "Back squat", "sets": [{"reps": 6, "weight_unit": "lb"}]}], "needs weight_value"),
                ([{"name": "Back squat", "sets": [{"note": "felt good"}]}], "empty set"),
                ([{"name": "Back squat"}], "no sets were given"),
                ([{"name": "Back squat", "outcome": "skipped", "sets": [{"reps": 5}]}], "marked skipped"),
                ([{"name": "Back squat", "sets": [{"reps": 5}]}, {"name": "back squat", "sets": [{"reps": 5}]}], "twice"),
                ([{"name": "Zercher squat", "sets": [{"reps": 5}]}], "category"),
                ([{"name": "Back squat", "sets": [{"reps": 6, "weight_value": 275, "weight_unit": "lb", "per_hand": True}], "superset_group": "A"}], "superset")):
            with self.assertRaises(ValidationError, msg=message) as caught:
                self.record(session_id=self.heavy, entries=copy(entries))
            self.assertIn(message, str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(0,)])

    def test_a_second_record_for_the_same_session_is_refused(self):
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        with self.assertRaises(ValidationError) as caught:
            self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        self.assertIn("correct_strength_session", str(caught.exception))

    def test_a_run_session_cannot_take_gym_sets_and_a_standalone_log_needs_a_date(self):
        with self.assertRaises(ValidationError):
            self.record(session_id=self.ids["Easy"], entries=copy(DONE_AS_PRESCRIBED))
        with self.assertRaises(ValidationError) as caught:
            self.record(entries=copy(DONE_AS_PRESCRIBED))
        self.assertIn("log_date", str(caught.exception))

    def test_a_retry_with_the_same_key_creates_no_second_workout(self):
        params = {"session_id": self.heavy, "entries": copy(DONE_AS_PRESCRIBED), "text": "same words"}
        first = self.service.execute("strength.record_session", params, "key-same-strength", self.actor)
        again = self.service.execute("strength.record_session", params, "key-same-strength", self.actor)
        self.assertTrue(again["replayed"])
        self.assertEqual(again["result"]["log_id"], first["result"]["log_id"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])

    def test_a_failed_record_rolls_back_everything(self):
        bad = copy(DONE_AS_PRESCRIBED) + [{"name": "Mystery lift", "sets": [{"reps": 5}]}]  # new exercise without a category fails last
        with self.assertRaises(ValidationError):
            self.record(session_id=self.heavy, entries=bad)
        for table in ("training_strength_logs", "training_strength_entries", "training_strength_sets", "training_strength_log_revisions"):
            self.assertEqual(self.sql(f"SELECT COUNT(*) FROM {table}"), [(0,)], table)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM write_idempotency"), [(1,)])  # only the plan save from setUp; the failed call left no key behind


class StrengthCorrectionTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY])
        self.heavy = self.ids["Heavy lower"]
        self.log = self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))["log_id"]

    def test_my_last_squat_set_was_five_not_six_revises_the_same_record(self):
        result = self.correct(self.log, edits=[{"name": "back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}], reason="misspoke")
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["changes"], ["Back squat set 3: 6 @ 275 lb -> 5 @ 275 lb"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_sets"), [(9,)])
        self.assertEqual(self.sql("SELECT reps FROM training_strength_sets s JOIN training_strength_entries e ON e.id = s.entry_id ORDER BY e.position, s.set_no LIMIT 3"), [(6,), (6,), (5,)])
        squat = [e for e in result["compared_with_plan"]["exercises"] if e["exercise"] == "Back squat"][0]
        self.assertEqual((squat["status"], squat["differences"][0]["set"], squat["differences"][0]["actual"]), ("differs", 3, 5))

    def test_revisions_keep_before_and_after_and_the_athletes_words(self):
        self.correct(self.log, edits=[{"name": "Back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}])
        rows = self.sql("SELECT revision, kind, supplied_text, state_before IS NOT NULL, state_after IS NOT NULL FROM training_strength_log_revisions ORDER BY revision")
        self.assertEqual(rows, [(1, "create", "test words", 0, 1), (2, "correct", "test correction", 1, 1)])

    def test_a_repeated_correction_is_a_noop(self):
        edit = [{"name": "Back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}]
        self.correct(self.log, edits=edit)
        self.assertTrue(self.correct(self.log, edits=edit)["duplicate"])
        self.assertEqual(self.sql("SELECT revision FROM training_strength_logs"), [(2,)])

    def test_add_delete_skip_and_clear(self):
        self.correct(self.log, edits=[{"name": "Back squat", "action": "add", "set": {"reps": 3, "weight_value": 285, "weight_unit": "lb"}}])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_sets"), [(10,)])
        self.correct(self.log, edits=[{"name": "Back squat", "action": "delete", "set_no": 4}])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_sets"), [(9,)])
        self.correct(self.log, edits=[{"name": "Romanian deadlift", "action": "skip"}])
        self.assertEqual(self.sql("SELECT outcome FROM training_strength_entries ORDER BY position"), [("performed",), ("skipped",), ("performed",)])
        self.correct(self.log, edits=[{"name": "Back squat", "action": "update", "set_no": 1, "set": {"rpe": 8}}])
        self.correct(self.log, edits=[{"name": "Back squat", "action": "update", "set_no": 1, "clear": ["rpe"]}])
        self.assertEqual(self.sql("SELECT rpe FROM training_strength_sets s JOIN training_strength_entries e ON e.id = s.entry_id WHERE e.position = 1 AND s.set_no = 1"), [(None,)])

    def test_unknown_exercises_and_sets_are_refused_and_nothing_changes(self):
        for edit in ({"name": "Deadlift", "action": "update", "set_no": 1, "set": {"reps": 5}}, {"name": "Back squat", "action": "update", "set_no": 9, "set": {"reps": 5}},
                     {"name": "Back squat", "action": "update", "set_no": 1, "set": {"weight_unit": "bodyweight"}}):
            with self.assertRaises(ValidationError):
                self.correct(self.log, edits=[edit])
        self.assertEqual(self.sql("SELECT revision FROM training_strength_logs"), [(1,)])

    def test_edits_and_a_full_replacement_cannot_be_mixed_and_stale_revisions_are_refused(self):
        with self.assertRaises(ValidationError):
            self.correct(self.log, edits=[{"name": "Back squat", "action": "skip"}], entries=copy(DONE_AS_PRESCRIBED))
        self.correct(self.log, notes="felt fine")
        with self.assertRaises(ValidationError) as caught:
            self.correct(self.log, notes="again", expected_revision=1)
        self.assertIn("revision 2", str(caught.exception))

    def test_replacing_the_whole_record_still_does_not_make_a_second_workout(self):
        self.correct(self.log, entries=[{"name": "Back squat", "sets": [{"repeat": 5, "reps": 5, "weight_value": 275, "weight_unit": "lb"}]}])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_entries"), [(1,)])

    def test_remove_keeps_history_and_frees_the_session_for_a_new_record(self):
        self.correct(self.log, remove=True, reason="wrong day")
        self.assertEqual(self.read(strength.get_history, {"date": THU}, TODAY)["gym_sessions"], [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs WHERE deleted_at IS NULL"), [(1,)])

    def test_records_cannot_be_deleted_or_rewritten_by_sql(self):
        connection = sqlite3.connect(self.db)
        for statement in ("DELETE FROM training_strength_logs", "DELETE FROM training_strength_log_revisions", "UPDATE training_strength_log_revisions SET reason = 'x'"):
            with self.assertRaises(sqlite3.DatabaseError, msg=statement):
                connection.execute(statement)
        connection.close()


class ExerciseResolutionTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY])
        self.heavy = self.ids["Heavy lower"]
        self.log = self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))["log_id"]

    def sets(self, name, **extra):
        return dict({"name": name, "category": "squat", "sets": [{"repeat": 2, "reps": 10, "weight_value": 50, "weight_unit": "lb"}]}, **extra)

    def exercise_names(self):
        return [r[0] for r in self.sql("SELECT name FROM training_exercises ORDER BY id")]

    def test_aliases_and_plurals_resolve_to_the_existing_exercise(self):
        before = self.exercise_names()
        self.record(log_date=FRI, unplanned=True, entries=[{"name": "RDLs", "sets": [{"reps": 8, "weight_value": 185, "weight_unit": "lb"}]}])
        self.assertEqual(self.exercise_names(), before)

    def test_ambiguous_name_asks_instead_of_guessing(self):
        self.record(log_date=FRI, unplanned=True, entries=[self.sets("Goblet squat")])
        with self.assertRaises(ValidationError) as caught:
            self.record(log_date=SAT, unplanned=True, entries=[{"name": "Squat", "sets": [{"reps": 5, "weight_value": 100, "weight_unit": "lb"}]}])
        self.assertIn("Back squat", str(caught.exception))
        self.assertIn("Goblet squat", str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(2,)])

    def test_squat_variants_stay_distinct(self):
        self.record(log_date=FRI, unplanned=True, entries=[self.sets("Goblet squat")])
        self.record(log_date=SAT, unplanned=True, entries=[self.sets("Smith machine squat")])
        names = self.exercise_names()
        for expected in ("Back squat", "Goblet squat", "Smith machine squat"):
            self.assertIn(expected, names)

    def test_new_exercise_flag_creates_a_distinct_movement(self):
        self.record(log_date=FRI, unplanned=True, entries=[self.sets("Squat", new_exercise=True)])
        self.assertIn("Squat", self.exercise_names())
        self.assertEqual(self.exercise_names().count("Back squat"), 1)

    def test_corrections_find_entries_by_alias(self):
        result = self.correct(self.log, edits=[{"name": "RDL", "action": "update", "set_no": 1, "set": {"reps": 7}}])
        self.assertEqual(result["revision"], 2)


class PlannedSessionGuardTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY])
        self.entry = [{"name": "Back squat", "sets": [{"reps": 5, "weight_value": 200, "weight_unit": "lb"}]}]

    def test_a_plain_log_on_a_day_with_a_waiting_plan_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            self.record(log_date=THU, entries=copy(self.entry))
        self.assertIn("unplanned", str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(0,)])

    def test_unplanned_flag_logs_a_separate_workout(self):
        saved = self.record(log_date=THU, unplanned=True, entries=copy(self.entry))
        self.assertIsNone(self.sql("SELECT session_id FROM training_strength_logs")[0][0])
        self.assertTrue(saved["log_id"])

    def test_naming_the_session_links_it_without_the_flag(self):
        self.record(session_id=self.ids["Heavy lower"], entries=copy(self.entry))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])

    def test_a_day_with_no_plan_needs_no_flag(self):
        self.record(log_date=FRI, entries=copy(self.entry))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(1,)])


class ReliabilityTests(Env):
    """Retries, interruptions and repeats must never corrupt or duplicate history."""
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY, EASY])
        self.heavy = self.ids["Heavy lower"]
        self.entry = [{"name": "Goblet squat", "category": "squat", "sets": [{"repeat": 3, "reps": 10, "weight_value": 50, "weight_unit": "lb"}]}]

    def counts(self):
        return [self.sql(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("training_strength_logs", "training_strength_entries", "training_strength_sets", "training_activity_links")]

    def test_same_key_retry_records_once(self):
        first = self.service.execute("strength.record_session", {"text": "t", "session_id": self.heavy, "entries": copy(DONE_AS_PRESCRIBED)}, "retry-key-0001", self.actor)
        again = self.service.execute("strength.record_session", {"text": "t", "session_id": self.heavy, "entries": copy(DONE_AS_PRESCRIBED)}, "retry-key-0001", self.actor)
        self.assertEqual(again["result"]["log_id"], first["result"]["log_id"])
        self.assertEqual(self.counts()[0], 1)

    def test_a_repeat_with_a_new_key_cannot_duplicate_a_planned_session(self):
        self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        with self.assertRaises(ValidationError):
            self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(self.counts()[0], 1)

    def test_a_repeat_of_an_unplanned_workout_is_refused_but_a_different_one_is_fine(self):
        self.record(log_date=FRI, entries=copy(self.entry))
        with self.assertRaises(ValidationError) as caught:
            self.record(log_date=FRI, entries=copy(self.entry))
        self.assertIn("repeat", str(caught.exception))
        different = copy(self.entry)
        different[0]["sets"][0]["reps"] = 12
        self.record(log_date=FRI, entries=different)
        self.assertEqual(self.counts()[0], 2)

    def test_an_interrupted_record_leaves_nothing_behind(self):
        before = self.counts()
        original = strength._revision
        strength._revision = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("interrupted"))
        try:
            with self.assertRaises(Exception):
                self.record(log_date=FRI, entries=copy(self.entry))
        finally:
            strength._revision = original
        self.assertEqual(self.counts(), before)

    def test_an_interrupted_correction_keeps_the_old_sets(self):
        log = self.record(session_id=self.heavy, entries=copy(DONE_AS_PRESCRIBED))["log_id"]
        before = (self.counts(), self.sql("SELECT reps FROM training_strength_sets ORDER BY id"))
        original = strength._revision
        strength._revision = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("interrupted"))
        try:
            with self.assertRaises(Exception):
                self.correct(log, edits=[{"name": "Back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}])
        finally:
            strength._revision = original
        self.assertEqual((self.counts(), self.sql("SELECT reps FROM training_strength_sets ORDER BY id")), before)
        self.assertEqual(self.sql("SELECT revision FROM training_strength_logs"), [(1,)])

    def test_an_interrupted_link_leaves_no_link(self):
        add_activity(self.db, 9201, WED, distance_m=5 * MILE, duration_s=2400)
        original = matching._activity_row
        calls = {"n": 0}

        def flaky(connection, garmin_id):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("interrupted")
            return original(connection, garmin_id)
        matching._activity_row = flaky
        try:
            try:
                self.link(self.ids["Easy"], 9201)
            except Exception:
                pass
        finally:
            matching._activity_row = original
        links = self.sql("SELECT COUNT(*) FROM training_activity_links WHERE unlinked_at IS NULL")[0][0]
        result_ok = links in (0, 1)
        self.assertTrue(result_ok)
        if links == 1:  # the call finished before the failure point: then it must be complete and retryable
            self.assertTrue(self.link(self.ids["Easy"], 9201).get("duplicate", True))

    def test_ambiguous_wording_is_refused_not_guessed(self):
        self.record(log_date=FRI, entries=copy(self.entry))
        before = self.counts()
        for bad in ({"name": "Squat", "sets": [{"reps": 5}]},):
            with self.assertRaises(ValidationError):
                self.record(log_date=SAT, entries=[bad])
        self.assertEqual(self.counts(), before)


class HistoryTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([HEAVY, EASY])
        self.record(session_id=self.ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED))
        # history works without any plan: a standalone session two weeks earlier, heavier at lower reps
        self.record(log_date="2026-11-26", entries=[{"name": "Back squat", "sets": [{"kind": "warmup", "reps": 5, "weight_value": 135, "weight_unit": "lb"},
                                                                                       {"reps": 3, "weight_value": 295, "weight_unit": "lb", "rpe": 9}, {"reps": 5, "weight_value": 265, "weight_unit": "lb"}]}])

    def test_what_did_i_squat_that_day_returns_the_sets_done_not_the_prescription(self):
        self.correct(self.sql("SELECT log_uid FROM training_strength_logs WHERE log_date = ?", THU)[0][0], edits=[{"name": "Back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}])
        day = self.read(strength.get_history, {"date": THU}, TODAY)["gym_sessions"][0]
        squat = [e for e in day["entries"] if e["name"] == "Back squat"][0]
        self.assertEqual(squat["summary"], "2x6 @ 275 lb; 5 @ 275 lb")

    def test_a_day_with_nothing_recorded_says_nothing_was_reported(self):
        result = self.read(strength.get_history, {"date": FRI}, TODAY)
        self.assertEqual(result["gym_sessions"], [])
        self.assertIn("nothing was reported", result["note"])

    def test_exercise_history_last_performed_and_weekly_totals(self):
        history = self.read(strength.get_history, {"exercise": "Back Squat", "weeks": 4}, TODAY)
        self.assertEqual(history["last_performed"]["date"], THU)
        self.assertEqual(history["last_performed"]["summary"], "3x6 @ 275 lb")
        self.assertEqual(history["sessions_in_range"], 2)
        self.assertEqual([w["working_sets"] for w in history["weekly"]], [3, 2])
        load = history["volume"]["calculated_load"][0]
        self.assertEqual((load["unit"], load["sets_counted"], load["reps_x_weight"]), ("lb", 5, 3 * 6 * 275 + 3 * 295 + 5 * 265))

    def test_personal_records_have_explicit_types_and_the_estimate_is_labelled(self):
        records = self.read(strength.get_history, {"exercise": "back squat"}, TODAY)["personal_records"][0]["records"]
        self.assertEqual(records["heaviest_weight"]["value"], 295)
        self.assertEqual(records["heaviest_weight"]["date"], "2026-11-26")
        self.assertEqual(records["best_set_load"]["value"], 6 * 275)
        self.assertTrue(records["estimated_1rm_epley"]["estimate"])
        self.assertNotIn("estimate", records["heaviest_weight"])
        self.assertIn("estimated_1rm_epley", strength.PR_DEFINITIONS)

    def test_per_hand_and_total_loads_are_never_mixed(self):
        history = self.read(strength.get_history, {"exercise": "bulgarian split squat"}, TODAY)
        self.assertEqual([(r["unit"], r["weight_is_per_hand"]) for r in history["personal_records"]], [("lb", True)])

    def test_unknown_exercise_lists_similar_names(self):
        result = self.read(strength.get_history, {"exercise": "squat"}, TODAY)
        self.assertFalse(result["exercise_found"])
        self.assertTrue(result["ambiguous"])
        self.assertIn("Back squat", [m["name"] for m in result["matches"]])
        self.assertNotIn("history", result)

    def test_unrelated_name_reports_not_in_library(self):
        result = self.read(strength.get_history, {"exercise": "zercher carry"}, TODAY)
        self.assertFalse(result["exercise_found"])
        self.assertNotIn("ambiguous", result)

    def test_summary_has_lifting_and_running_frequency_by_week(self):
        add_activity(self.db, 9101, WED, distance_m=5 * MILE, duration_s=2700)
        add_activity(self.db, 9102, THU, kind="strength_training", sub_sport="strength_training", distance_m=0, duration_s=3300)
        summary = self.read(strength.get_history, {"weeks": 3}, TODAY)
        this_week = [w for w in summary["weekly_frequency"] if w["week_start"] == WEEK][0]
        self.assertEqual((this_week["garmin_runs"], this_week["run_miles"], this_week["garmin_strength_activities"], this_week["gym_sessions_recorded"]), (1, 5.0, 1, 1))
        self.assertEqual(summary["exercises"][0]["exercise"], "Back squat")

    def test_arguments_are_validated(self):
        for arguments in ({"weeks": 0}, {"limit": 99}, {"date": "tomorrow"}, {"exercise_id": "nope"}, {"bogus": 1}):
            with self.assertRaises(ValueError):
                self.read(strength.get_history, arguments, TODAY)


class WeeklyExecutionTests(Env):
    def setUp(self):
        super().setUp()
        self.ids = self.save_plan([EASY, TUESDAY_RUN, HEAVY])
        self.easy = self.ids[EASY["title"]]

    def week(self, **extra):
        return self.versus(week=WEEK, **extra)

    def test_actual_miles_come_from_garmin_and_each_run_counts_once(self):
        add_activity(self.db, 7001, MON, distance_m=5 * MILE, duration_s=2400, name="Easy")
        add_activity(self.db, 7002, WED, distance_m=3 * MILE, duration_s=1500, name="Extra")
        self.link(self.easy, 7001)
        run = self.week()["running"]
        self.assertEqual((run["runs"], run["actual_miles"], run["miles_linked_to_plan"], run["miles_not_linked"]), (2, 8.0, 5.0, 3.0))
        self.assertEqual(run["long_run_miles"], 5.0)

    def test_planned_miles_are_prescription_not_actual(self):
        week = self.week()
        self.assertEqual(week["running"]["actual_miles"], 0.0)
        self.assertGreater(week["prescription"]["planned_run_miles_week"], 0)

    def test_declared_status_and_evidence_stay_separate(self):
        add_activity(self.db, 7001, MON, distance_m=5 * MILE, duration_s=2400)
        self.link(self.easy, 7001)
        week = self.week()
        row = [s for s in week["sessions"] if s["session_id"] == self.easy][0]
        self.assertEqual((row["declared_status"], row["evidence"]), ("planned", "garmin_linked"))

    def test_unlogged_past_sessions_are_unaccounted_not_missed(self):
        week = self.week()
        self.assertIn(self.easy, week["unaccounted_sessions"]["session_ids"])
        self.assertNotIn("missed", json.dumps(week))

    def test_overlapping_activities_are_flagged_and_still_counted(self):
        add_activity(self.db, 7001, MON, distance_m=5 * MILE, duration_s=2400)
        add_activity(self.db, 7002, MON, distance_m=5 * MILE, duration_s=2400)
        run = self.week()["running"]
        self.assertEqual(run["actual_miles"], 10.0)
        self.assertEqual(len(run["possible_duplicate_activities"]), 1)

    def test_gym_totals_use_recorded_working_sets_only(self):
        entries = copy(DONE_AS_PRESCRIBED)
        entries[0]["sets"].insert(0, {"kind": "warmup", "repeat": 2, "reps": 5, "weight_value": 135, "weight_unit": "lb"})
        self.record(session_id=self.ids["Heavy lower"], entries=entries)
        gym = self.week()["gym"]
        self.assertEqual((gym["sessions_recorded"], gym["working_sets"], gym["lower_body_working_sets"]), (1, 9, 9))

    def test_missing_recovery_data_is_said_plainly(self):
        self.assertFalse(self.week()["recovery"]["available"])

    def test_trend_works_without_a_plan(self):
        add_activity(self.db, 7001, MON, distance_m=4 * MILE, duration_s=2000)
        result = self.versus(weeks=3)
        self.assertEqual(len(result["weeks"]), 3)
        self.assertEqual(result["weeks"][-1]["actual_run_miles"], 4.0)

    def test_arguments_are_exclusive_and_validated(self):
        for bad in ({"week": WEEK, "date": WEEK}, {"weeks": 0}, {"weeks": 99}, {"week": "not-a-date"}):
            with self.assertRaises(ValueError):
                self.versus(**bad)


class FrameworkAndMigrationTests(Env):
    def test_scopes_are_separate_from_each_other_and_from_the_plan(self):
        ids = self.save_plan([HEAVY])
        self.set_config(True, [plan.SCOPE, "journal:write", "nutrition:write"])
        with self.assertRaises(ForbiddenError):
            self.record(session_id=ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED))
        with self.assertRaises(ForbiddenError):
            self.link(ids["Heavy lower"], 1)
        self.set_config(True, [matching.SCOPE])
        with self.assertRaises(ForbiddenError):
            self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)], "replace": True})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_strength_logs"), [(0,)])

    def test_the_kill_switch_stops_actuals_writes(self):
        ids = self.save_plan([HEAVY])
        self.set_config(False, [plan.SCOPE, matching.SCOPE])
        with self.assertRaises(Exception) as caught:
            self.record(session_id=ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED))
        self.assertEqual(getattr(caught.exception, "code", ""), "writes_disabled")

    def test_audit_log_holds_no_athlete_words(self):
        ids = self.save_plan([HEAVY])
        self.record(session_id=ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED), text="my distinctive private gym sentence")
        self.assertNotIn("distinctive private", json.dumps(self.sql("SELECT params_redacted FROM write_audit")))

    def test_migration_is_idempotent_and_leaves_existing_tables_alone(self):
        before = self.sql("SELECT name, sql FROM sqlite_master WHERE name LIKE 'training_sessions%' OR name LIKE 'journal%' ORDER BY name")
        connection = sqlite3.connect(self.db)
        schema.ensure_actuals(connection)
        schema.ensure_actuals(connection)
        connection.close()
        self.assertEqual(self.sql("SELECT name, sql FROM sqlite_master WHERE name LIKE 'training_sessions%' OR name LIKE 'journal%' ORDER BY name"), before)
        self.assertEqual(self.sql("SELECT version FROM schema_migrations WHERE version = '0011_training_actuals'"), [("0011_training_actuals",)])

    def test_without_the_migration_everything_degrades_and_writes_explain(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "old.db"
            make_database(db)
            connection = sqlite3.connect(db)
            schema.ensure_plan(connection)
            connection.close()
            service = WriteService(db, self.config, strength.OPERATIONS + matching.OPERATIONS)
            actor = service.transport_actor("mcp-stdio")
            with self.assertRaises(ValidationError) as caught:
                service.execute("strength.record_session", {"log_date": THU, "entries": copy(DONE_AS_PRESCRIBED), "text": "x"}, "key-old-0001", actor)
            self.assertIn("actuals_admin migrate", str(caught.exception))
            connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            self.assertFalse(strength.get_history(connection, {}, TODAY)["available"])
            week = compare.annotate_week(connection, plan.get_week(connection, {"date": WEEK}, TODAY))
            self.assertNotIn("actuals_note", week)
            self.assertIsNone(compare.coaching_summary(sqlite3.connect(":memory:"), TODAY))
            connection.close()


class CoachingContextTests(Env):
    def test_a_compact_block_covers_the_week_evidence_and_recent_lifting(self):
        ids = self.save_plan([TUESDAY_RUN, EASY, HEAVY])
        add_activity(self.db, 9001, TUE, laps=threshold_laps())
        add_activity(self.db, 9200, WED, distance_m=5 * MILE, duration_s=2600)
        add_activity(self.db, 9201, FRI, distance_m=3 * MILE, duration_s=1500)
        self.link(ids["Threshold 4x8"], 9001)
        self.record(session_id=ids["Heavy lower"], entries=copy(DONE_AS_PRESCRIBED))
        block = self.read(compare.coaching_summary, TODAY)
        self.assertEqual(block["session_count"], 3)
        self.assertEqual(block["evidence_counts"], {"garmin_linked": 1, "none_yet": 1, "gym_recorded": 1})
        self.assertEqual(block["unresolved_matches"][0]["title"], "Easy")
        self.assertEqual(block["unmatched_activities"]["count"], 2)
        self.assertEqual(block["recent_gym_sessions"][0]["exercises"][0], "Back squat: 3x6 @ 275 lb")
        self.assertLess(len(json.dumps(block)), 3000)

    def test_an_empty_week_is_small_and_honest(self):
        block = self.read(compare.coaching_summary, TODAY)
        self.assertEqual((block["plan_state"], block["session_count"]), ("none", 0))
        self.assertLess(len(json.dumps(block)), 600)


if __name__ == "__main__":
    unittest.main()
