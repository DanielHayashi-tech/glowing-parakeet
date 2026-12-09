"""Training plan: validation, writes, revisions, reads, authorization and MCP. All data here is test data; nothing touches production."""

import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests import _path  # noqa: F401
import mcp_server as server
from services import auth, plan, schema
from services.errors import ForbiddenError, ProposalError, ValidationError
from services.writer import WriteService
from tests.test_nutrition import make_database

WEEK = "2026-12-07"  # a Monday
MON, TUE, WED, THU, FRI, SAT, SUN = ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13")

TUESDAY_RUN = {
    "session_date": TUE, "category": "run", "subtype": "threshold", "title": "Threshold 4x8", "target_distance_mi": 9, "intensity": "hard",
    "purpose": "test purpose", "structure": {"blocks": [
        {"kind": "warmup", "effort": "easy", "distance_mi": 2},
        {"repeat": 4, "blocks": [{"kind": "work", "effort": "threshold", "duration_min": 8, "pace_s_per_mi_fast": 400, "pace_s_per_mi_slow": 410},
                                 {"kind": "recovery", "effort": "recovery_jog", "duration_min": 2}]},
        {"kind": "cooldown", "effort": "easy", "to_total_mi": 9}]}}

SQUAT = {"session_date": THU, "time": "07:00", "category": "strength", "subtype": "lower", "title": "Lower body", "structure": {"exercises": [
    {"name": "Back squat", "category": "squat", "muscle_groups": ["quads", "glutes"], "role": "main",
     "warmup": [{"sets": 2, "reps": 5, "weight_value": 135, "weight_unit": "lb"}],
     "work": [{"sets": 3, "reps": 6, "weight_value": 100, "weight_unit": "lb", "rpe": 7, "rest_s": 180}]},
    {"name": "Split squat", "category": "lunge", "unilateral": True, "superset_group": "A",
     "work": [{"sets": 3, "reps": 8, "per_side": True, "weight_value": 10, "weight_unit": "lb", "per_hand": True, "rir": 2}]},
    {"name": "Calf raise", "category": "calf", "superset_group": "A", "work": [{"sets": 3, "reps": 12}]}]}}

EASY = {"session_date": WED, "category": "run", "subtype": "easy", "title": "Easy", "target_distance_mi": 5}
REST = {"session_date": SAT, "category": "rest", "title": "Rest"}
EVENING = {"session_date": THU, "time": "18:00", "category": "run", "subtype": "easy", "title": "Evening shake-out", "target_distance_mi": 3}


def copy(value):
    return json.loads(json.dumps(value))


class Env(unittest.TestCase):
    migrate = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "data.db"
        make_database(self.db)
        self.config = root / "auth.json"
        self.set_config(True, [plan.SCOPE])
        if self.migrate:
            connection = sqlite3.connect(self.db)
            schema.ensure_plan(connection)
            connection.close()
        self.service = WriteService(self.db, self.config, plan.OPERATIONS)
        self.actor = self.service.transport_actor("mcp-stdio")
        self.counter = 0

    def set_config(self, enabled, scopes):
        auth.write_config(self.config, {"writes_enabled": enabled, "clients": {}, "transports": {"mcp-stdio": {"scopes": scopes}}})

    def key(self):
        self.counter += 1
        return f"key-plan-{self.counter:04d}"

    def run_op(self, name, params, key=None):
        return self.service.execute(name, params, key or self.key(), self.actor)["result"]

    def approved(self, name, params):
        """Run an operation; if it needs the athlete's agreement first (a confirmed prescription), give it, as the athlete would through the connector."""
        response = self.service.execute(name, params, self.key(), self.actor)
        if response.get("needs_confirmation"):
            response = self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        return response["result"]

    def save(self, sessions, **extra):
        return self.run_op("plan.save_week", dict({"week_start": WEEK, "sessions": copy(sessions)}, **extra))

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

    def week(self, day=WEEK, today=date(2026, 12, 7)):
        return self.read(plan.get_week, {"date": day}, today)

    def ids(self, saved):
        return [s["session_id"] for s in saved["sessions"]]


class ValidationTests(Env):
    def rejects(self, sessions, message, **extra):
        with self.assertRaises(ValidationError) as caught:
            self.save(sessions, **extra)
        self.assertIn(message, str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(0,)])

    def test_week_start_must_be_a_monday(self):
        with self.assertRaises(ValidationError) as caught:
            self.run_op("plan.save_week", {"week_start": TUE, "sessions": [copy(EASY)]})
        self.assertIn("Monday", str(caught.exception))
        self.assertIn(WEEK, str(caught.exception))

    def test_a_session_outside_the_week_is_refused(self):
        self.rejects([dict(EASY, session_date="2026-12-14")], "outside the week")

    def test_block_distance_must_match_the_target(self):
        run = copy(TUESDAY_RUN)
        run["target_distance_mi"] = 12
        self.rejects([run], "runs to 9")

    def test_blocks_that_add_up_wrongly_are_refused(self):
        run = {"session_date": TUE, "category": "run", "title": "x", "target_distance_mi": 8,
               "structure": {"blocks": [{"kind": "steady", "distance_mi": 3}, {"kind": "steady", "distance_mi": 3}]}}
        self.rejects([run], "add up to 6")

    def test_pace_order_and_ranges_are_checked(self):
        run = copy(TUESDAY_RUN)
        run["structure"]["blocks"][1]["blocks"][0].update(pace_s_per_mi_fast=420, pace_s_per_mi_slow=400)
        self.rejects([run], "fast pace")
        run = copy(TUESDAY_RUN)
        run["structure"]["blocks"][0].update(hr_bpm_low=150, hr_bpm_high=130)
        self.rejects([run], "heart rate")

    def test_a_repeat_needs_inner_blocks_and_a_block_needs_an_amount(self):
        run = {"session_date": TUE, "category": "run", "title": "x", "structure": {"blocks": [{"repeat": 3}]}}
        self.rejects([run], "needs both repeat and blocks")
        run = {"session_date": TUE, "category": "run", "title": "x", "structure": {"blocks": [{"kind": "work"}]}}
        self.rejects([run], "distance_mi, duration_min or to_total_mi")

    def test_the_wrong_structure_for_a_category_is_refused(self):
        self.rejects([dict(SQUAT, category="run", subtype="easy")], "A run takes blocks")
        self.rejects([dict(TUESDAY_RUN, category="strength", subtype="lower", target_distance_mi=None)], "takes exercises")
        self.rejects([dict(REST, structure={"blocks": [{"kind": "steady", "distance_mi": 1}]})], "no blocks or exercises")
        self.rejects([dict(REST, target_distance_mi=3)], "rest day")

    def test_subtype_must_fit_the_category(self):
        self.rejects([dict(EASY, subtype="lower")], "does not fit")

    def test_a_superset_needs_two_exercises_and_a_new_exercise_needs_a_category(self):
        lone = copy(SQUAT)
        lone["structure"]["exercises"] = [dict(lone["structure"]["exercises"][1])]
        self.rejects([lone], "needs at least two")
        nameless = copy(SQUAT)
        del nameless["structure"]["exercises"][0]["category"]
        self.rejects([nameless], "give its category")

    def test_strength_weight_rules(self):
        bad = copy(SQUAT)
        bad["structure"]["exercises"][0]["work"][0].update(weight_unit="bodyweight")
        self.rejects([bad], "needs weight_unit lb or kg")
        bad = copy(SQUAT)
        bad["structure"]["exercises"][0]["work"][0].update(reps_low=5, reps_high=6)
        self.rejects([bad], "not both")

    def test_dates_times_and_enums(self):
        self.rejects([dict(EASY, session_date="2019-01-01")], "outside the week")
        with self.assertRaises(ValidationError):
            self.save([dict(EASY, time="25:00")])
        with self.assertRaises(ValidationError):
            self.save([dict(EASY, category="swim")])

    def test_an_identical_session_twice_in_one_plan_is_refused(self):
        self.rejects([EASY, EASY], "duplicates")


class SaveAndReadTests(Env):
    def setUp(self):
        super().setUp()
        self.saved = self.save([TUESDAY_RUN, SQUAT, EVENING, EASY, REST])

    def test_the_tuesday_threshold_session_round_trips_structured(self):
        week = self.week()
        tuesday = next(d for d in week["days"] if d["date"] == TUE)["sessions"][0]
        self.assertEqual(tuesday["subtype"], "threshold")
        self.assertIn("4 x (", tuesday["summary"])
        self.assertIn("to 9 mi total", tuesday["summary"])
        full = self.read(plan.get_session, {"session_id": tuesday["session_id"]})
        blocks = full["structure"]["blocks"]
        self.assertEqual((blocks[1]["repeat"], len(blocks[1]["blocks"]), blocks[2]["to_total_mi"]), (4, 2, 9))

    def test_a_new_workout_shape_needs_no_schema_change(self):
        run = {"session_date": FRI, "category": "run", "subtype": "vo2max", "title": "VO2", "structure": {"blocks": [
            {"kind": "warmup", "distance_mi": 1.5}, {"repeat": 6, "blocks": [{"kind": "work", "effort": "vo2max", "duration_min": 3, "rpe_low": 8, "rpe_high": 9}, {"kind": "recovery", "duration_min": 3}]}]}}
        with self.assertRaises(ValidationError):
            self.save([run])  # the week is already saved; this only proves the guard, not the shape
        self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [run], "replace": True})
        self.assertEqual(self.week()["session_count"], 1)

    def test_all_sessions_start_proposed_and_planned(self):
        week = self.week()
        self.assertEqual((week["plan_state"], week["session_count"]), ("proposed", 5))
        self.assertTrue(all(s["status"] == "planned" and s["plan_state"] == "proposed" for d in week["days"] for s in d["sessions"]))

    def test_several_sessions_on_one_day_keep_their_order(self):
        thursday = next(d for d in self.week()["days"] if d["date"] == THU)["sessions"]
        self.assertEqual([s["title"] for s in thursday], ["Lower body", "Evening shake-out"])

    def test_week_totals_and_empty_days(self):
        week = self.week()
        self.assertEqual(week["planned_run_miles"], 17)
        self.assertEqual(week["strength_sessions"], 1)
        self.assertEqual(next(d for d in week["days"] if d["date"] == MON)["sessions"], [])

    def test_the_focus_day_is_tomorrow_in_full(self):
        week = self.week(day=TUE, today=date(2026, 12, 7))
        self.assertEqual(week["focus"]["relative"], "tomorrow")
        self.assertEqual(week["focus"]["sessions"][0]["structure"]["blocks"][0]["distance_mi"], 2)
        self.assertIn("purpose", week["focus"]["sessions"][0])

    def test_an_empty_week_says_so(self):
        empty = self.week(day="2026-12-21")
        self.assertEqual(empty["session_count"], 0)
        self.assertIn("No plan is saved", empty["note"])
        self.assertEqual(empty["plan_state"], "none")

    def test_coordination_facts_are_facts_only(self):
        facts = self.week()["coordination_facts"]
        self.assertEqual(len(facts), 1)
        fact = facts[0]
        self.assertEqual((fact["date"], fact["heavy_lower_body_loading"], fact["plyometrics"]), (THU, True, False))
        self.assertEqual([r["title"] for r in fact["runs_same_day"]], ["Evening shake-out"])
        self.assertEqual([r["title"] for r in fact["runs_day_before"]], ["Easy"])
        self.assertEqual(fact["runs_day_after"], [])
        for key in fact:
            self.assertNotIn(key, ("risk", "warning", "recommendation", "ok"))

    def test_exercise_identity_is_stable_across_sessions(self):
        again = copy(SQUAT)
        again.update(session_date=FRI, title="Lower body 2")
        self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [again], "replace": True})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_exercises WHERE name_key = 'back squat'"), [(1,)])

    def test_a_week_that_already_has_sessions_is_refused_without_replace(self):
        with self.assertRaises(ValidationError) as caught:
            self.save([EASY])
        self.assertIn("replace=true", str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions WHERE deleted_at IS NULL"), [(5,)])

    def test_replace_soft_removes_and_records_revisions(self):
        old = self.ids(self.saved)
        self.save([EASY], replace=True)
        self.assertEqual(self.week()["session_count"], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(6,)])
        gone = self.read(plan.get_session, {"session_id": old[0]})
        self.assertTrue(gone["removed"])
        self.assertEqual(gone["revisions"][-1]["kind"], "replace")

    def test_sessions_cannot_be_deleted_and_revisions_are_append_only(self):
        connection = sqlite3.connect(self.db)
        for statement in ("DELETE FROM training_sessions", "DELETE FROM training_session_revisions", "UPDATE training_session_revisions SET reason = 'x'",
                          "DELETE FROM training_exercises", "UPDATE training_exercises SET name_key = 'other'"):
            with self.assertRaises(sqlite3.DatabaseError, msg=statement):
                connection.execute(statement)
        connection.close()


class UpdateTests(Env):
    def setUp(self):
        super().setUp()
        self.saved = self.save([TUESDAY_RUN, SQUAT, EASY])
        self.tuesday, self.squat, self.easy = self.ids(self.saved)[0], self.ids(self.saved)[2], self.ids(self.saved)[1]
        self.by_title = {s["title"]: s["session_id"] for s in self.saved["sessions"]}

    def update(self, name, **changes):
        return self.run_op("plan.update_session", dict({"session_id": self.by_title[name]}, **changes))

    def test_reschedule_records_a_revision_with_the_reason(self):
        result = self.update("Easy", session_date=FRI, reason="tired legs")
        self.assertEqual(result["session"]["session_date"], FRI)
        history = self.read(plan.get_session, {"session_id": self.by_title["Easy"]})
        self.assertEqual([r["kind"] for r in history["revisions"]], ["create", "update"])
        self.assertEqual(history["revisions"][1]["reason"], "tired legs")

    def test_a_proposed_session_stays_planned_when_edited(self):
        self.assertEqual(self.update("Easy", title="Easy 6", target_distance_mi=6)["session"]["status"], "planned")

    def test_a_confirmed_session_that_changes_becomes_modified(self):
        self.run_op("plan.confirm_week", {"week_start": WEEK})
        result = self.approved("plan.update_session", {"session_id": self.by_title["Easy"], "target_distance_mi": 6})
        self.assertEqual((result["session"]["status"], result["session"]["plan_state"]), ("modified", "confirmed"))

    def test_status_is_only_set_explicitly(self):
        self.assertEqual(self.week()["days"][2]["sessions"][0]["status"], "planned")
        done = self.update("Easy", status="completed")
        self.assertEqual(done["session"]["status"], "completed")
        self.assertEqual(self.update("Lower body", status="skipped", reason="sick")["session"]["status"], "skipped")

    def test_a_repeat_of_the_same_change_is_a_noop(self):
        self.update("Easy", target_distance_mi=6)
        again = self.update("Easy", target_distance_mi=6)
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.read(plan.get_session, {"session_id": self.by_title["Easy"]})["revision"], 2)

    def test_expected_revision_guards_stale_edits(self):
        self.update("Easy", target_distance_mi=6)
        with self.assertRaises(ValidationError) as caught:
            self.update("Easy", target_distance_mi=7, expected_revision=1)
        self.assertIn("revision 2", str(caught.exception))

    def test_an_edit_is_validated_like_a_new_session(self):
        with self.assertRaises(ValidationError):
            self.update("Threshold 4x8", target_distance_mi=12)
        self.assertEqual(self.read(plan.get_session, {"session_id": self.by_title["Threshold 4x8"]})["revision"], 1)

    def test_nothing_to_change_and_unknown_ids_are_refused(self):
        with self.assertRaises(ValidationError):
            self.run_op("plan.update_session", {"session_id": self.by_title["Easy"]})
        with self.assertRaises(ValidationError):
            self.run_op("plan.update_session", {"session_id": "s_00000000", "title": "x"})

    def test_a_replaced_session_cannot_be_edited(self):
        self.save([EASY], replace=True)
        with self.assertRaises(ValidationError) as caught:
            self.update("Easy", title="x")
        self.assertIn("replaced", str(caught.exception))


class ConfirmTests(Env):
    def test_proposed_then_confirmed_and_both_are_labelled(self):
        self.save([EASY, REST])
        self.assertEqual(self.week()["plan_state"], "proposed")
        result = self.run_op("plan.confirm_week", {"week_start": WEEK})
        self.assertEqual(result["confirmed"], 2)
        self.assertEqual(self.week()["plan_state"], "confirmed")
        again = self.run_op("plan.confirm_week", {"week_start": WEEK})
        self.assertEqual(again["confirmed"], 0)
        self.assertIn("already confirmed", again["message"])

    def test_saving_directly_as_confirmed(self):
        self.save([EASY], state="confirmed")
        self.assertEqual(self.week()["plan_state"], "confirmed")

    def test_confirming_an_empty_week_changes_nothing(self):
        result = self.run_op("plan.confirm_week", {"week_start": WEEK})
        self.assertEqual(result["confirmed"], 0)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(0,)])

    def test_mixed_state_is_reported(self):
        self.save([EASY, REST])
        ids = [s["session_id"] for s in self.week()["days"][2]["sessions"]]
        self.run_op("plan.confirm_week", {"week_start": WEEK})
        self.approved("plan.update_session", {"session_id": ids[0], "target_distance_mi": 6})
        self.assertEqual(self.week()["plan_state"], "confirmed")


class ApprovalGateTests(Env):
    """A confirmed prescription changes only after the athlete agrees; drafts and status reports are unaffected."""

    def setUp(self):
        super().setUp()
        saved = self.save([TUESDAY_RUN, EASY, SQUAT])
        self.ids = {s["title"]: s["session_id"] for s in saved["sessions"]}
        self.run_op("plan.confirm_week", {"week_start": WEEK})

    def propose(self, **changes):
        return self.service.execute("plan.update_session", dict({"session_id": self.ids["Easy"]}, **changes), self.key(), self.actor)

    def test_editing_a_confirmed_session_returns_a_proposal_and_changes_nothing(self):
        response = self.propose(session_date=FRI, reason="legs tired")
        self.assertTrue(response["needs_confirmation"])
        self.assertEqual(response["preview"]["changes"]["session_date"], {"from": WED, "to": FRI})
        self.assertEqual(response["preview"]["title"], "Easy")
        session = self.read(plan.get_session, {"session_id": self.ids["Easy"]})
        self.assertEqual((session["date"], session["status"], session["revision"]), (WED, "planned", 2))

    def test_agreeing_applies_it_once_as_modified_with_a_revision(self):
        response = self.propose(session_date=FRI, reason="legs tired")
        done = self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertEqual(done["result"]["session"]["status"], "modified")
        again = self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertTrue(again["replayed"])
        session = self.read(plan.get_session, {"session_id": self.ids["Easy"]})
        self.assertEqual((session["date"], session["revision"]), (FRI, 3))
        self.assertEqual(session["revisions"][-1]["reason"], "legs tired")

    def test_a_wrong_token_changes_nothing(self):
        response = self.propose(target_distance_mi=7)
        with self.assertRaises(Exception):
            self.service.confirm(response["proposal_id"], "0" * 16, self.actor)
        self.assertEqual(self.read(plan.get_session, {"session_id": self.ids["Easy"]})["target_distance_mi"], 5)

    def sql_write(self, query, *args):
        connection = sqlite3.connect(self.db)
        connection.execute(query, args)
        connection.commit()
        connection.close()

    def edit_directly(self, **changes):
        return self.run_op("plan.update_session", dict({"session_id": self.ids["Easy"]}, **changes))

    def session(self):
        return self.read(plan.get_session, {"session_id": self.ids["Easy"]})

    def test_an_edit_after_the_proposal_makes_it_stale_and_applies_nothing(self):
        response = self.propose(session_date=FRI, reason="legs tired")
        self.edit_directly(status="completed")  # the athlete reported it meanwhile: revision moves on
        before = self.session()
        with self.assertRaises(ProposalError) as caught:
            self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertIn("new proposal", str(caught.exception))
        self.assertEqual(self.session(), before)
        self.assertEqual(self.sql("SELECT status, params_json FROM write_proposals WHERE id = ?", response["proposal_id"]), [("stale", None)])

    def test_a_stale_proposal_cannot_be_retried_and_a_fresh_one_works(self):
        response = self.propose(session_date=FRI)
        self.edit_directly(status="completed")
        for _ in range(2):  # a retry gets the same refusal, never a late application
            with self.assertRaises(ProposalError):
                self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertEqual(self.session()["date"], WED)
        fresh = self.propose(session_date=FRI)
        self.assertNotEqual(fresh["proposal_id"], response["proposal_id"])
        done = self.service.confirm(fresh["proposal_id"], fresh["confirm_token"], self.actor)
        self.assertEqual(self.session()["date"], FRI)

    def test_a_removed_session_makes_the_proposal_stale(self):
        response = self.propose(session_date=FRI)
        self.sql_write("UPDATE training_sessions SET deleted_at = '2026-12-08T00:00:00', revision = revision + 1 WHERE session_uid = ?", self.ids["Easy"])
        with self.assertRaises(ProposalError):
            self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)

    def test_an_unchanged_session_confirms_and_the_confirm_retry_replays(self):
        response = self.propose(session_date=FRI)
        first = self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        second = self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(self.session()["revision"], 3)  # applied exactly once

    def test_two_proposals_for_one_session_only_the_first_confirm_applies(self):
        first = self.propose(session_date=FRI)
        second = self.propose(target_distance_mi=7)
        self.service.confirm(first["proposal_id"], first["confirm_token"], self.actor)
        with self.assertRaises(ProposalError):
            self.service.confirm(second["proposal_id"], second["confirm_token"], self.actor)
        after = self.session()
        self.assertEqual((after["date"], after["target_distance_mi"]), (FRI, 5))

    def test_stale_and_fresh_outcomes_are_in_the_audit_history(self):
        response = self.propose(session_date=FRI)
        self.edit_directly(status="completed")
        with self.assertRaises(ProposalError):
            self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        rows = self.sql("SELECT phase, outcome FROM write_audit WHERE operation = 'plan.update_session' ORDER BY id")
        self.assertIn(("propose", "ok"), rows)
        self.assertEqual(rows[-1][0], "confirm")
        self.assertNotEqual(rows[-1][1], "ok")

    def test_replacing_a_confirmed_week_goes_stale_when_a_session_changes(self):
        proposal = self.service.execute("plan.save_week", {"week_start": WEEK, "sessions": copy([TUESDAY_RUN]), "replace": True, "state": "proposed"}, self.key(), self.actor)
        self.assertTrue(proposal["needs_confirmation"])
        self.edit_directly(status="completed")
        with self.assertRaises(ProposalError):
            self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(len(self.read(plan.get_week, {"date": WEEK}, date(2026, 12, 8))["days"][2]["sessions"]), 1)

    def test_a_weeks_replacement_confirms_when_nothing_changed(self):
        proposal = self.service.execute("plan.save_week", {"week_start": WEEK, "sessions": copy([TUESDAY_RUN]), "replace": True, "state": "proposed"}, self.key(), self.actor)
        done = self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertTrue(done["ok"])

    def test_status_reports_and_noop_edits_are_not_gated(self):
        done = self.service.execute("plan.update_session", {"session_id": self.ids["Easy"], "status": "completed"}, self.key(), self.actor)
        self.assertEqual(done["result"]["session"]["status"], "completed")
        same = self.service.execute("plan.update_session", {"session_id": self.ids["Easy"], "target_distance_mi": 5}, self.key(), self.actor)
        self.assertNotIn("needs_confirmation", same)

    def test_drafts_are_still_edited_directly(self):
        draft = self.service.execute("plan.save_week", {"week_start": "2026-12-14", "sessions": [dict(copy(EASY), session_date="2026-12-16")]}, self.key(), self.actor)["result"]
        uid = draft["sessions"][0]["session_id"]
        edited = self.service.execute("plan.update_session", {"session_id": uid, "target_distance_mi": 6}, self.key(), self.actor)
        self.assertEqual(edited["result"]["session"]["status"], "planned")

    def test_replacing_a_confirmed_week_needs_agreement_but_replacing_a_draft_does_not(self):
        response = self.service.execute("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)], "replace": True}, self.key(), self.actor)
        self.assertTrue(response["needs_confirmation"])
        self.assertEqual(len(response["preview"]["replaces_confirmed_sessions"]), 3)
        self.assertEqual(self.week()["session_count"], 3)
        self.service.confirm(response["proposal_id"], response["confirm_token"], self.actor)
        self.assertEqual(self.week()["session_count"], 1)
        # a draft week replaces directly
        direct = self.service.execute("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY), copy(REST)], "replace": True}, self.key(), self.actor)
        self.assertNotIn("needs_confirmation", direct)

    def test_the_tool_definitions_do_not_change_and_the_scope_is_still_required(self):
        self.set_config(True, ["journal:write"])
        with self.assertRaises(ForbiddenError):
            self.propose(session_date=FRI)


class FrameworkTests(Env):
    def test_the_scope_is_separate_and_not_granted_by_other_scopes(self):
        self.set_config(True, ["journal:write", "nutrition:write"])
        with self.assertRaises(ForbiddenError):
            self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)]})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(0,)])

    def test_the_kill_switch_stops_writes(self):
        self.set_config(False, [plan.SCOPE])
        with self.assertRaises(Exception) as caught:
            self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)]})
        self.assertEqual(getattr(caught.exception, "code", ""), "writes_disabled")

    def test_a_retry_with_the_same_key_creates_no_duplicates(self):
        params = {"week_start": WEEK, "sessions": [copy(EASY), copy(REST)]}
        first = self.service.execute("plan.save_week", params, "key-same-0001", self.actor)
        again = self.service.execute("plan.save_week", params, "key-same-0001", self.actor)
        self.assertTrue(again["replayed"])
        self.assertEqual(again["result"], first["result"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(2,)])
        with self.assertRaises(Exception) as caught:
            self.service.execute("plan.save_week", dict(params, replace=True), "key-same-0001", self.actor)
        self.assertEqual(caught.exception.code, "idempotency_conflict")

    def test_a_failed_save_rolls_everything_back(self):
        bad = copy(SQUAT)
        bad["structure"]["exercises"][2]["category"] = "calf"
        broken = dict(EVENING, target_distance_mi=3, structure={"blocks": [{"kind": "work"}]})  # fails after earlier sessions and exercises were prepared
        with self.assertRaises(ValidationError):
            self.save([bad, broken])
        for table in ("training_sessions", "training_exercises", "training_session_revisions", "write_idempotency"):
            self.assertEqual(self.sql(f"SELECT COUNT(*) FROM {table}"), [(0,)], table)

    def test_the_audit_log_holds_no_athlete_text_and_nothing_secret(self):
        self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)], "text": "my distinctive private planning sentence"})
        blob = json.dumps(self.sql("SELECT params_redacted FROM write_audit"))
        self.assertNotIn("distinctive private", blob)

    def test_without_the_migration_writes_explain_what_to_run(self):
        connection = sqlite3.connect(self.db)
        for table in reversed(schema.PLAN_TABLES):  # drop in dependency order for the fixture only
            for trigger in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name = ?", (table,)).fetchall():
                connection.execute(f"DROP TRIGGER {trigger[0]}")
        connection.execute("DROP TABLE training_session_revisions")
        connection.execute("DROP TABLE training_sessions")
        connection.execute("DROP TABLE training_exercises")
        connection.commit()
        connection.close()
        with self.assertRaises(ValidationError) as caught:
            self.run_op("plan.save_week", {"week_start": WEEK, "sessions": [copy(EASY)]})
        self.assertIn("plan_admin migrate", str(caught.exception))
        result = self.week()
        self.assertFalse(result["plan_available"])


class MigrationTests(unittest.TestCase):
    def test_migration_is_idempotent_and_leaves_garmin_tables_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "data.db"
            make_database(db)
            connection = sqlite3.connect(db)
            before = connection.execute("SELECT COUNT(*) FROM activities").fetchone()
            self.assertFalse(schema.plan_present(connection))
            schema.ensure_plan(connection)
            schema.ensure_plan(connection)
            self.assertTrue(schema.plan_present(connection))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM activities").fetchone(), before)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM training_sessions").fetchone(), (0,))
            connection.close()

    def test_the_real_database_is_not_changed_by_the_test_suite(self):
        production = Path(__file__).resolve().parent.parent / "data_hub.db"
        if not production.exists():
            self.skipTest("no production database here")
        connection = sqlite3.connect(f"file:{production}?mode=ro", uri=True)
        try:
            present = schema.plan_present(connection)
            if present:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM training_sessions WHERE title LIKE 'Threshold 4x8' OR title = 'Lower body'").fetchone(), (0,))
        finally:
            connection.close()


class McpTests(Env):
    def setUp(self):
        super().setUp()
        self.saved_settings = (server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT)
        server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = str(self.db), str(self.config), "mcp-stdio"

        def restore():
            server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = self.saved_settings
        self.addCleanup(restore)
        self.rpc = 0

    def call(self, name, arguments):
        self.rpc += 1
        result = server.handle_message({"jsonrpc": "2.0", "id": self.rpc, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]
        return {"error": result["content"][0]["text"]} if result["isError"] else result["structuredContent"]

    def test_tools_are_listed_with_honest_annotations(self):
        listed = {t["name"]: t for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        for name in ("get_training_week", "get_planned_workout"):
            self.assertTrue(listed[name]["annotations"]["readOnlyHint"], name)
        for name in ("save_week_plan", "update_planned_session", "confirm_week_plan"):
            self.assertFalse(listed[name]["annotations"]["readOnlyHint"], name)

    def test_fail_closed_until_the_scope_is_granted_and_reads_need_no_scope(self):
        self.set_config(True, ["journal:write", "nutrition:write"])  # what production has today
        params = {"week_start": WEEK, "sessions": [copy(EASY)], "idempotency_key": "key-mcp-plan-0001"}
        self.assertIn("forbidden", self.call("save_week_plan", params)["error"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM training_sessions"), [(0,)])
        self.assertEqual(self.call("get_training_week", {"date": WEEK})["session_count"], 0)

    def test_flow_through_mcp_once_granted(self):
        saved = self.call("save_week_plan", {"week_start": WEEK, "sessions": [copy(TUESDAY_RUN), copy(SQUAT)], "idempotency_key": "key-mcp-plan-0002"})
        self.assertTrue(saved["ok"], saved)
        self.assertTrue(self.call("save_week_plan", {"week_start": WEEK, "sessions": [copy(TUESDAY_RUN), copy(SQUAT)], "idempotency_key": "key-mcp-plan-0002"})["replayed"])
        week = self.call("get_training_week", {"date": WEEK})
        self.assertEqual((week["plan_state"], week["session_count"]), ("proposed", 2))
        uid = saved["result"]["sessions"][0]["session_id"]
        detail = self.call("get_planned_workout", {"session_id": uid})
        self.assertEqual(detail["revisions"][0]["kind"], "create")
        confirmed = self.call("confirm_week_plan", {"week_start": WEEK, "idempotency_key": "key-mcp-plan-0003"})
        self.assertEqual(confirmed["result"]["confirmed"], 2)
        proposal = self.call("update_planned_session", {"session_id": uid, "session_date": WED, "reason": "moved", "idempotency_key": "key-mcp-plan-0004"})
        self.assertTrue(proposal["needs_confirmation"])  # a confirmed prescription does not change on the tool call alone
        self.assertEqual(self.call("get_planned_workout", {"session_id": uid})["date"], TUE)
        changed = self.call("confirm_change", {"proposal_id": proposal["proposal_id"], "confirm_token": proposal["confirm_token"]})
        self.assertEqual(changed["result"]["session"]["status"], "modified")
        self.assertEqual(self.call("get_planned_workout", {"session_id": uid})["date"], WED)

    def test_read_tools_reject_unknown_arguments_and_bad_ids(self):
        self.assertIn("Unknown argument", self.call("get_training_week", {"week": WEEK})["error"])
        self.assertIn("session_id", self.call("get_planned_workout", {"session_id": "nope"})["error"])
        self.assertIn("date must", self.call("get_training_week", {"date": "tomorrow"})["error"])


if __name__ == "__main__":
    unittest.main()
