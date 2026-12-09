"""Backward compatibility: after Stage 2 every one of the 19 MCP tools that were live before it still has the same definition and still works end to end,
through the real JSON-RPC handler, on a database with every migration applied. Fixture data only; nothing here touches production."""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from tests import _path  # noqa: F401
import mcp_server as server
from services import auth, schema, usda
from tests.test_actuals import DONE_AS_PRESCRIBED, HEAVY, add_activity, threshold_laps
from tests.test_nutrition import EGG, FakeHttp, SECRET_KEY, make_database
from tests.test_plan import EASY, REST, TUESDAY_RUN, copy

ORIGINAL_19 = ["get_training_context", "get_workout_details", "get_training_notes", "resolve_food", "get_nutrition_day", "get_training_week", "get_planned_workout",
               "add_training_note", "correct_training_note", "delete_training_note", "save_food", "save_recipe", "log_meal", "correct_meal", "delete_meal",
               "save_week_plan", "update_planned_session", "confirm_week_plan", "confirm_change"]
NEW_5 = ["get_planned_vs_actual", "get_strength_history", "link_garmin_activity", "record_strength_session", "correct_strength_session"]
GOLDEN = Path(__file__).parent / "fixtures" / "mcp_tools_v19.json"


class CompatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db, self.config = root / "data.db", root / "auth.json"
        make_database(self.db)
        connection = sqlite3.connect(self.db)
        schema.ensure_nutrition(connection)
        schema.ensure_actuals(connection)
        connection.close()
        self.scopes = ["journal:write", "nutrition:write", "training_plan:write"]
        self.grant(self.scopes)
        patcher = mock.patch.dict(os.environ, {usda.CACHE_ENV: str(root / "cache.db"), usda.KEY_ENV: SECRET_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        usda.UsdaClient(http=FakeHttp(), cache=root / "cache.db", sleep=lambda s: None).food(EGG)
        self.saved = (server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT)
        server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = str(self.db), str(self.config), "mcp-stdio"
        self.addCleanup(lambda: setattr(server, "DB_PATH", self.saved[0]) or setattr(server, "WRITE_AUTH_PATH", self.saved[1]) or setattr(server, "TRANSPORT", self.saved[2]))
        self.rpc, self.keys = 0, 0
        self.week_start = (server.local_now()[1] - timedelta(days=server.local_now()[1].weekday())).isoformat()

    def grant(self, scopes):
        auth.write_config(self.config, {"writes_enabled": True, "clients": {}, "transports": {"mcp-stdio": {"scopes": scopes}}})

    def call(self, name, arguments=None, write=False):
        self.rpc += 1
        arguments = dict(arguments or {})
        if write:
            self.keys += 1
            arguments.setdefault("idempotency_key", f"key-compat-{self.keys:05d}")
        result = server.handle_message({"jsonrpc": "2.0", "id": self.rpc, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]
        if result["isError"]:
            return {"error": result["content"][0]["text"]}
        return result["structuredContent"]

    def test_the_19_original_tool_definitions_are_unchanged(self):
        golden = {t["name"]: t for t in json.loads(GOLDEN.read_text())}
        listed = {t["name"]: t for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        self.assertEqual(sorted(golden), sorted(ORIGINAL_19))
        for name in ORIGINAL_19:
            self.assertEqual(json.loads(json.dumps(listed[name], sort_keys=True)), json.loads(json.dumps(golden[name], sort_keys=True)), name)
        self.assertEqual(sorted(set(listed) - set(ORIGINAL_19)), sorted(NEW_5))
        order = [t["name"] for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertEqual([n for n in order if n in ORIGINAL_19], ORIGINAL_19)

    def test_all_19_original_tools_work_end_to_end_and_the_new_ones_work_with_them(self):
        # reads on an empty system
        context = self.call("get_training_context")
        self.assertNotIn("error", context)
        self.assertIn("freshness", context)
        self.assertEqual(context["training_plan"]["session_count"], 0)  # additive block
        self.assertEqual(self.call("get_workout_details", {"activity_id": 5555})["activity"]["garmin_activity_id"], 5555)
        self.assertEqual(self.call("get_training_notes")["count"], 0)
        self.assertEqual(self.call("get_nutrition_day", {"date": "2026-12-07"})["days"][0]["meals"], [])
        self.assertIn("food", self.call("resolve_food", {"fdc_id": EGG})["usda"])
        empty = self.call("get_training_week")
        self.assertEqual((empty["plan_available"], empty["plan_state"], empty["session_count"]), (True, "none", 0))

        # journal: add, read, correct, delete with confirmation
        note = self.call("add_training_note", {"text": "TEST NOTE legs heavy", "garmin_activity_id": 5555, "activity_date": "2026-12-06"}, write=True)
        self.assertTrue(note["ok"], note)
        nid = note["result"]["note_id"]
        self.assertEqual(self.call("get_training_notes", {"garmin_activity_id": 5555})["count"], 1)
        self.assertTrue(self.call("correct_training_note", {"note_id": nid, "text": "TEST correction"}, write=True)["ok"])
        proposal = self.call("delete_training_note", {"note_id": nid})
        self.assertTrue(proposal["needs_confirmation"])
        self.assertTrue(self.call("confirm_change", {"proposal_id": proposal["proposal_id"], "confirm_token": proposal["confirm_token"]})["ok"])
        self.assertEqual(self.call("get_training_notes")["count"], 0)

        # nutrition: food, recipe, meal, correct, delete
        meal = self.call("log_meal", {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "two eggs",
                                      "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}]}, write=True)
        self.assertTrue(meal["ok"], meal)
        self.assertEqual(self.call("get_nutrition_day", {"date": "2026-12-07"})["days"][0]["totals"]["calories"], 143.0)
        fixed = self.call("correct_meal", {"meal_id": meal["result"]["meal_id"], "text": "three eggs",
                                           "adjust": [{"key": "egg-whole-raw-fresh", "amount": 3, "unit": "count", "portion": "large", "precision": "counted"}]}, write=True)
        self.assertEqual(fixed["result"]["totals"]["calories"], 214.5)
        food = self.call("save_food", {"name": "Test bar", "source": "label", "basis": "g", "label_serving": {"amount": 40, "unit": "g", "calories": 160, "protein_g": 10, "carbs_g": 14, "fat_g": 6}}, write=True)
        self.assertTrue(food["ok"], food)
        recipe = self.call("save_recipe", {"name": "Test eggs", "text": "test recipe", "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large"}]}, write=True)
        self.assertTrue(recipe["ok"], recipe)
        delete = self.call("delete_meal", {"meal_id": meal["result"]["meal_id"]})
        self.assertTrue(self.call("confirm_change", {"proposal_id": delete["proposal_id"], "confirm_token": delete["confirm_token"]})["ok"])

        # the planner (existing tools), then the new Stage 2 tools on top of it
        week = [TUESDAY_RUN, EASY, HEAVY, REST]
        start = self.week_start
        monday = __import__("datetime").date.fromisoformat(start)
        dates = {0: monday + timedelta(days=1), 1: monday + timedelta(days=2), 2: monday + timedelta(days=3), 3: monday + timedelta(days=5)}
        sessions = []
        for index, spec in enumerate(week):
            spec = copy(spec)
            spec["session_date"] = dates[index].isoformat()
            sessions.append(spec)
        saved = self.call("save_week_plan", {"week_start": start, "sessions": sessions}, write=True)
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(saved["result"]["plan_state"], "proposed")
        ids = {s["title"]: s["session_id"] for s in saved["result"]["sessions"]}
        self.assertEqual(self.call("get_training_week", {"date": start})["session_count"], 4)
        self.assertEqual(self.call("get_planned_workout", {"session_id": ids["Easy"]})["revisions"][0]["kind"], "create")
        moved = self.call("update_planned_session", {"session_id": ids["Easy"], "target_distance_mi": 6, "structure": {}, "reason": "test"}, write=True)
        self.assertTrue(moved["ok"], moved)
        self.assertTrue(self.call("confirm_week_plan", {"week_start": start}, write=True)["result"]["confirmed"] == 4)

        # Stage 2 on top (the new scope is granted only here; the first half ran without it)
        self.grant(self.scopes + ["training_actuals:write"])
        run_day = dates[0].isoformat()
        add_activity(self.db, 9001, run_day, laps=threshold_laps(), name="Tuesday intervals")
        versus = self.call("get_planned_vs_actual", {"session_id": ids["Threshold 4x8"]})
        self.assertEqual(versus["suggestions"]["verdict"], "likely")
        linked = self.call("link_garmin_activity", {"session_id": ids["Threshold 4x8"], "garmin_activity_id": 9001, "provenance": "suggestion_accepted"}, write=True)
        self.assertTrue(linked["ok"], linked)
        compared = self.call("get_planned_vs_actual", {"session_id": ids["Threshold 4x8"]})["comparison"]
        self.assertTrue(compared["rep_level"]["available"])
        recorded = self.call("record_strength_session", {"session_id": ids["Heavy lower"], "entries": copy(DONE_AS_PRESCRIBED), "text": "I did the heavy lift"}, write=True)
        self.assertTrue(recorded["ok"], recorded)
        fixed_set = self.call("correct_strength_session", {"log_id": recorded["result"]["log_id"], "text": "last squat set was five",
                                                           "edits": [{"name": "Back squat", "action": "update", "set_no": 3, "set": {"reps": 5}}]}, write=True)
        self.assertEqual(fixed_set["result"]["revision"], 2)
        history = self.call("get_strength_history", {"date": dates[2].isoformat()})["gym_sessions"][0]
        self.assertEqual(history["entries"][0]["summary"], "2x6 @ 275 lb; 5 @ 275 lb")
        annotated = self.call("get_training_week", {"date": start})
        self.assertEqual(annotated["days"][1]["sessions"][0]["actual"]["evidence"], "garmin_linked")
        self.assertEqual(annotated["session_count"], 4)
        self.assertIn("training_plan", self.call("get_training_context"))

    def test_the_new_write_tools_fail_closed_without_the_new_scope_and_the_old_ones_keep_working(self):
        saved = self.call("save_week_plan", {"week_start": self.week_start, "sessions": [dict(copy(EASY), session_date=self.week_start)]}, write=True)
        self.assertTrue(saved["ok"], saved)  # the plan scope the athlete already has
        sid = saved["result"]["sessions"][0]["session_id"]
        for name, arguments in (("link_garmin_activity", {"session_id": sid, "garmin_activity_id": 5555}),
                                ("record_strength_session", {"log_date": self.week_start, "entries": copy(DONE_AS_PRESCRIBED), "text": "x"})):
            self.assertIn("forbidden", self.call(name, arguments, write=True)["error"], name)
        self.assertTrue(self.call("add_training_note", {"text": "TEST", "note_date": self.week_start}, write=True)["ok"])  # unaffected
        self.assertEqual(self.call("get_strength_history", {})["weekly_frequency"][-1]["gym_sessions_recorded"], 0)  # reads need no scope


class OldDatabaseTests(unittest.TestCase):
    """The state production is in right now: migrations through 0010, actuals tables not created. Everything existing must work and the new reads must degrade."""

    def test_production_like_database_without_the_actuals_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db, config = root / "data.db", root / "auth.json"
            make_database(db)
            connection = sqlite3.connect(db)
            schema.ensure_nutrition(connection)
            schema.ensure_plan(connection)
            connection.close()
            auth.write_config(config, {"writes_enabled": True, "clients": {}, "transports": {"mcp-stdio": {"scopes": ["journal:write", "nutrition:write", "training_plan:write"]}}})
            saved = (server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT)
            server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = str(db), str(config), "mcp-stdio"
            try:
                def call(name, arguments=None):
                    result = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})["result"]
                    return {"error": result["content"][0]["text"]} if result["isError"] else result["structuredContent"]
                context = call("get_training_context")
                self.assertNotIn("error", context)
                self.assertIn("not set up", context["training_plan"]["note"])
                week = call("get_training_week")
                self.assertTrue(week["plan_available"])
                self.assertNotIn("actuals_note", week)
                self.assertFalse(call("get_strength_history")["available"])
                self.assertIn("not set up", call("get_planned_vs_actual").get("note", ""))
                refused = call("record_strength_session", {"log_date": "2026-12-07", "entries": [{"name": "x", "category": "squat", "sets": [{"reps": 5}]}],
                                                           "text": "x", "idempotency_key": "key-old-db-0001"})
                self.assertIn("forbidden", refused["error"])  # training_actuals:write is not granted, which is also what production looks like
            finally:
                server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = saved


if __name__ == "__main__":
    unittest.main()
