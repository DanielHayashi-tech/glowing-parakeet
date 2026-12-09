import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from tests import _path  # noqa: F401
import db_upgrade
import mcp_server as server
from services import auth, journal, schema as write_schema
from services.errors import ForbiddenError, ProposalError, ValidationError
from services.writer import WriteService

ROOT = _path.ROOT
LONG_RUN = 1111
SHORT_RUN = 2222
WORDS = ("The first seven miles felt amazing.  I was climbing hills really well,\nbut I struggled through the final five miles "
         "because of a strong headwind. I also underfueled. éè \U0001F975 ")
STRUCTURE = {"felt": "good", "rpe": 7, "fueling_assessment": "underfueled", "weather": "strong headwind in the last five miles",
             "highlights": ["climbed hills well"], "struggles": ["headwind", "low on fuel"],
             "segments": [{"from_mile": 0, "to_mile": 7, "felt": "great", "note": "climbing well"},
                          {"from_mile": 10, "to_mile": 15, "felt": "poor", "note": "headwind"}]}


def make_database(path):
    connection = sqlite3.connect(path)
    db_upgrade.apply_schema(connection, str(ROOT / "schema.sql"))
    connection.execute("INSERT INTO athletes(id, display_name) VALUES (1, 'Test Athlete')") if connection.execute("SELECT COUNT(*) FROM athletes").fetchone()[0] == 0 else None
    for garmin_id, local, name, meters in ((LONG_RUN, "2026-12-06", "Long run", 15.05 * 1609.344), (SHORT_RUN, "2026-12-05", "Easy run", 5 * 1609.344)):
        connection.execute(
            "INSERT INTO activities(athlete_id, activity_type, sport, started_at_utc, timezone, distance_m, garmin_activity_id, local_date, activity_name, garmin_type_key) "
            "VALUES (1, 'running', 'running', ?, 'America/Chicago', ?, ?, ?, ?, 'running')", (local + "T13:00:00+00:00", meters, garmin_id, local, name))
    connection.commit()
    connection.close()


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "data.db"
        make_database(self.db)
        self.config = self.root / "auth.json"
        self.set_config(True, ["journal:write"])
        self.service = WriteService(self.db, self.config, journal.OPERATIONS)
        self.actor = self.service.transport_actor("mcp-stdio")
        self.counter = 0

    def set_config(self, enabled, scopes):
        auth.write_config(self.config, {"writes_enabled": enabled, "clients": {}, "transports": {"mcp-stdio": {"scopes": scopes}}})

    def key(self):
        self.counter += 1
        return f"key-journal-{self.counter:04d}"

    def add(self, text=WORDS, **extra):
        params = {"text": text, "garmin_activity_id": LONG_RUN}
        params.update(extra)
        return self.service.execute("journal.add_note", params, self.key(), self.actor)["result"]

    def read(self, **arguments):
        connection = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            return journal.get_notes(connection, arguments)
        finally:
            connection.close()

    def sql(self, query, *args):
        connection = sqlite3.connect(self.db)
        try:
            return connection.execute(query, args).fetchall()
        finally:
            connection.close()


class AddNoteTests(Env):
    def test_words_are_stored_verbatim_and_linked_to_the_garmin_activity(self):
        result = self.add(structured=STRUCTURE, activity_date="2026-12-06")
        self.assertFalse(result["duplicate"])
        self.assertEqual(result["garmin_activity_id"], LONG_RUN)
        self.assertEqual(result["date"], "2026-12-06")
        self.assertEqual(result["activity"]["miles"], 15.05)
        stored = self.sql("SELECT original_text, garmin_activity_id, note_date FROM journal_notes")[0]
        self.assertEqual(stored, (WORDS, LONG_RUN, "2026-12-06"))
        self.assertEqual(self.read()["notes"][0]["original_text"], WORDS)

    def test_structured_interpretation_round_trips(self):
        self.add(structured=STRUCTURE)
        note = self.read(garmin_activity_id=LONG_RUN)["notes"][0]
        self.assertEqual(note["structured"]["fueling_assessment"], "underfueled")
        self.assertEqual(note["structured"]["segments"][1]["to_mile"], 15)
        self.assertEqual(note["activity"]["name"], "Long run")

    def test_multiple_notes_per_activity_newest_first(self):
        first = self.add("first thoughts")
        second = self.add("later thoughts")
        notes = self.read(garmin_activity_id=LONG_RUN)["notes"]
        self.assertEqual([n["note_id"] for n in notes], [second["note_id"], first["note_id"]])

    def test_same_words_with_a_new_key_do_not_create_a_second_note(self):
        first = self.add("legs felt heavy")
        again = self.add("legs felt heavy")
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["note_id"], first["note_id"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(1,)])

    def test_same_key_replays(self):
        params = {"text": "legs felt heavy", "garmin_activity_id": LONG_RUN}
        one = self.service.execute("journal.add_note", params, "key-fixed-001", self.actor)
        two = self.service.execute("journal.add_note", params, "key-fixed-001", self.actor)
        self.assertTrue(two["replayed"])
        self.assertEqual(one["result"], two["result"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(1,)])

    def test_the_same_words_on_a_different_run_are_a_different_note(self):
        self.add("felt flat")
        self.service.execute("journal.add_note", {"text": "felt flat", "garmin_activity_id": SHORT_RUN}, self.key(), self.actor)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(2,)])

    def test_a_note_about_a_day_not_a_run(self):
        result = self.service.execute("journal.add_note", {"text": "legs great, body tired", "note_date": "2026-12-07"}, self.key(), self.actor)["result"]
        self.assertIsNone(result["garmin_activity_id"])
        note = self.read(note_date="2026-12-07")["notes"][0]
        self.assertNotIn("activity", note)

    def test_malformed_and_unsafe_input_is_refused_and_writes_nothing(self):
        bad = [
            {"text": "x"},  # neither activity nor date
            {"text": "x", "garmin_activity_id": LONG_RUN, "note_date": "2026-12-06"},
            {"text": "x", "garmin_activity_id": 999999},  # unknown activity
            {"text": "x", "garmin_activity_id": LONG_RUN, "activity_date": "2026-12-05"},  # wrong run for that date
            {"text": "x", "note_date": "2999-01-01"},
            {"text": "x", "note_date": "2019-01-01"},
            {"text": "x", "garmin_activity_id": LONG_RUN, "activity_date": "2026-12-06", "note_date": "2026-12-06"},
            {"text": "", "garmin_activity_id": LONG_RUN},
            {"text": "  \n\t ", "garmin_activity_id": LONG_RUN},
            {"text": "x" * 4001, "garmin_activity_id": LONG_RUN},
            {"text": "x", "garmin_activity_id": True},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"rpe": 11}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"rpe": "7"}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"felt": "fantastic"}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"mood": "happy"}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"segments": [{"from_mile": 5, "to_mile": 2}]}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"segments": [{"from_mile": 0, "to_mile": 30}]}},
            {"text": "x", "garmin_activity_id": SHORT_RUN, "structured": {"segments": [{"from_mile": 0, "to_mile": 12}]}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": {"soreness": ["a"] * 11}},
            {"text": "x", "garmin_activity_id": LONG_RUN, "structured": "rpe 7"},
            {"text": "x\x00y", "garmin_activity_id": LONG_RUN},
            {"text": "x", "garmin_activity_id": LONG_RUN, "extra": 1},
        ]
        for params in bad:
            with self.assertRaises(ValidationError, msg=str(params)[:80]):
                self.service.execute("journal.add_note", params, self.key(), self.actor)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(0,)])

    def test_no_athlete_means_no_note(self):
        connection = sqlite3.connect(self.db)
        connection.execute("DELETE FROM activities")
        connection.execute("DELETE FROM athletes")
        connection.commit()
        connection.close()
        with self.assertRaises(ValidationError):
            self.service.execute("journal.add_note", {"text": "x", "note_date": "2026-12-06"}, self.key(), self.actor)

    def test_garmin_data_is_never_touched(self):
        before = self.sql("SELECT garmin_activity_id, distance_m, activity_name FROM activities ORDER BY id")
        self.add(structured=STRUCTURE)
        self.assertEqual(self.sql("SELECT garmin_activity_id, distance_m, activity_name FROM activities ORDER BY id"), before)


class CorrectionTests(Env):
    def setUp(self):
        super().setUp()
        self.note = self.add("felt great early, struggled late", structured={"felt": "good", "fueling_assessment": "underfueled", "rpe": 7})
        self.nid = self.note["note_id"]

    def correct(self, text="Actually it was overfueled, not underfueled", **extra):
        params = {"note_id": self.nid, "text": text}
        params.update(extra)
        return self.service.execute("journal.correct_note", params, self.key(), self.actor)["result"]

    def test_correction_updates_the_interpretation_and_keeps_the_original_words(self):
        result = self.correct(structured={"fueling_assessment": "overfueled"})
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["structured"], {"felt": "good", "fueling_assessment": "overfueled", "rpe": 7})
        note = self.read(note_id=self.nid)["notes"][0]
        self.assertEqual(note["original_text"], "felt great early, struggled late")
        self.assertEqual(note["corrections"][0]["text"], "Actually it was overfueled, not underfueled")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(1,)])

    def test_clearing_a_retracted_field(self):
        result = self.correct("scratch the RPE", clear_fields=["rpe"])
        self.assertNotIn("rpe", result["structured"])

    def test_set_and_clear_the_same_field_is_refused(self):
        with self.assertRaises(ValidationError):
            self.correct(structured={"rpe": 8}, clear_fields=["rpe"])

    def test_repeating_a_correction_changes_nothing(self):
        self.correct(structured={"rpe": 8})
        again = self.correct(structured={"rpe": 8})
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.sql("SELECT revision FROM journal_notes"), [(2,)])

    def test_stale_expected_revision_is_refused(self):
        self.correct(structured={"rpe": 8})
        with self.assertRaises(ValidationError):
            self.correct("another", structured={"rpe": 9}, expected_revision=1)

    def test_unknown_note_and_bad_ids_are_refused(self):
        for note_id in ("n_00000000", "n_zzzz", "../etc", "N_AAAAAAAA"):
            with self.assertRaises(ValidationError):
                self.service.execute("journal.correct_note", {"note_id": note_id, "text": "x"}, self.key(), self.actor)

    def test_segment_corrections_are_checked_against_the_run(self):
        with self.assertRaises(ValidationError):
            self.correct(structured={"segments": [{"from_mile": 0, "to_mile": 40}]})
        self.assertEqual(self.sql("SELECT revision FROM journal_notes"), [(1,)])

    def test_original_text_cannot_be_changed_even_by_sql(self):
        connection = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("UPDATE journal_notes SET original_text = 'edited'")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM journal_notes")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("UPDATE journal_note_revisions SET supplied_text = 'edited'")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM journal_note_revisions")
        connection.close()

    def test_every_change_is_a_revision_with_before_and_after(self):
        self.correct(structured={"rpe": 9})
        rows = self.sql("SELECT revision, kind, structured_before, structured_after FROM journal_note_revisions ORDER BY revision")
        self.assertEqual([r[:2] for r in rows], [(1, "create"), (2, "correct")])
        self.assertIn('"rpe":7', rows[1][2])
        self.assertIn('"rpe":9', rows[1][3])


class DeleteTests(Env):
    def setUp(self):
        super().setUp()
        self.nid = self.add("delete me later")["note_id"]

    def test_delete_needs_propose_then_confirm_and_hides_the_note(self):
        from services.errors import ConfirmationRequired
        with self.assertRaises(ConfirmationRequired):
            self.service.execute("journal.delete_note", {"note_id": self.nid}, self.key(), self.actor)
        proposal = self.service.propose("journal.delete_note", {"note_id": self.nid}, self.actor)
        self.assertEqual(proposal["preview"]["starts_with"], "delete me later")
        self.assertEqual(self.read()["count"], 1)
        done = self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertTrue(done["result"]["deleted"])
        self.assertEqual(self.read()["count"], 0)
        self.assertEqual(self.read(query="delete me")["count"], 0)

    def test_deleted_notes_are_kept_but_hidden_and_cannot_be_edited(self):
        proposal = self.service.propose("journal.delete_note", {"note_id": self.nid}, self.actor)
        self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(self.sql("SELECT original_text, deleted_at IS NOT NULL FROM journal_notes"), [("delete me later", 1)])
        with self.assertRaises(ValidationError):
            self.service.execute("journal.correct_note", {"note_id": self.nid, "text": "x"}, self.key(), self.actor)
        with self.assertRaises(ValidationError):
            self.service.propose("journal.delete_note", {"note_id": self.nid}, self.actor)
        again = self.add("delete me later")
        self.assertFalse(again["duplicate"])

    def test_wrong_confirmation_token_deletes_nothing(self):
        proposal = self.service.propose("journal.delete_note", {"note_id": self.nid}, self.actor)
        with self.assertRaises(ProposalError):
            self.service.confirm(proposal["proposal_id"], "0" * 16, self.actor)
        self.assertEqual(self.read()["count"], 1)


class ReadTests(Env):
    def test_filters_dates_and_text_search_including_corrections(self):
        a = self.add("hills felt easy today")
        self.service.execute("journal.add_note", {"text": "calf tight at the end", "garmin_activity_id": SHORT_RUN}, self.key(), self.actor)
        self.service.execute("journal.correct_note", {"note_id": a["note_id"], "text": "Wait, the headwind was the real problem"}, self.key(), self.actor)
        self.assertEqual(self.read(query="HILLS")["count"], 1)
        self.assertEqual(self.read(query="headwind")["notes"][0]["note_id"], a["note_id"])
        self.assertEqual(self.read(since_date="2026-12-06")["count"], 1)
        self.assertEqual(self.read(until_date="2026-12-05")["count"], 1)
        self.assertEqual(self.read(garmin_activity_id=SHORT_RUN)["notes"][0]["original_text"], "calf tight at the end")
        self.assertEqual(self.read(query="nothing like this")["count"], 0)

    def test_percent_and_underscore_in_a_query_are_literal(self):
        self.add("ran 100% effort")
        self.add("plain words")
        self.assertEqual(self.read(query="100%")["count"], 1)
        self.assertEqual(self.read(query="%")["count"], 1)
        self.assertEqual(self.read(query="_")["count"], 0)

    def test_bad_arguments_are_refused(self):
        for arguments in ({"limit": 0}, {"limit": 51}, {"limit": True}, {"since_date": "yesterday"}, {"query": ""}, {"query": "x" * 101},
                          {"unknown": 1}, {"garmin_activity_id": "123"}, {"note_id": "nope"}):
            with self.assertRaises(ValueError, msg=str(arguments)):
                self.read(**arguments)

    def test_long_lists_are_shortened_and_say_so(self):
        for i in range(7):
            self.add(f"note {i} " + "word " * 400)
        result = self.read()
        self.assertEqual(result["count"], 7)
        self.assertTrue(all(n.get("text_truncated") for n in result["notes"]))
        self.assertIn("note_id", result["note"])
        full = self.read(note_id=result["notes"][0]["note_id"])["notes"][0]
        self.assertGreater(len(full["original_text"]), 1500)

    def test_missing_tables_read_as_empty(self):
        other = self.root / "bare.db"
        sqlite3.connect(other).close()
        connection = sqlite3.connect(other)
        self.assertEqual(journal.get_notes(connection, {})["count"], 0)
        self.assertEqual(journal.summary_for_context(connection, date(2026, 12, 7)), {"available": False})

    def test_context_summary_counts_recent_notes_without_their_text(self):
        self.add("private words that must not leak")
        connection = sqlite3.connect(self.db)
        summary = journal.summary_for_context(connection, date(2026, 12, 7))
        self.assertEqual(summary, {"available": True, "notes_last_28_days": 1, "latest_note_date": "2026-12-06", "read_with": "get_training_notes"})


class AuditPrivacyTests(Env):
    def test_the_athletes_words_never_reach_the_audit_log(self):
        self.add("my distinctive private sentence about a headwind", structured={"weather": "distinctive weather phrase", "highlights": ["distinctive highlight"]})
        blob = json.dumps(self.sql("SELECT params_redacted FROM write_audit"))
        for secret in ("distinctive", "headwind"):
            self.assertNotIn(secret, blob)
        self.assertIn("redacted len=", blob)
        self.assertEqual(self.sql("SELECT outcome FROM write_audit WHERE phase='execute'"), [("ok",)])

    def test_migration_records_the_journal_version_once(self):
        connection = sqlite3.connect(self.db)
        write_schema.ensure(connection)
        write_schema.ensure(connection)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations WHERE version='0008_training_journal'").fetchone()[0], 1)


class EndToEndMcpTests(Env):
    """Drives the real MCP server code (tools/list and tools/call) against a scratch copy of the schema."""

    def setUp(self):
        super().setUp()
        self.saved = (server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT)
        server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = str(self.db), str(self.config), "mcp-stdio"
        self.addCleanup(lambda: setattr_all(server, ("DB_PATH", "WRITE_AUTH_PATH", "TRANSPORT"), self.saved))
        self.rpc_id = 0

    def call(self, name, arguments):
        self.rpc_id += 1
        response = server.handle_message({"jsonrpc": "2.0", "id": self.rpc_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        result = response["result"]
        if result["isError"]:
            return {"error": result["content"][0]["text"]}
        return result["structuredContent"]

    def test_full_conversation_flow_through_mcp(self):
        tools = {t["name"]: t for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        self.assertIn("add_training_note", tools)
        self.assertEqual(tools["add_training_note"]["inputSchema"]["required"], ["text", "idempotency_key"])

        # writes off: reads work, writes fail closed with a clear message and change nothing
        self.set_config(False, ["journal:write"])
        refused = self.call("add_training_note", {"text": "hello", "garmin_activity_id": LONG_RUN, "idempotency_key": "key-e2e-0001"})
        self.assertIn("writes_disabled", refused["error"])
        self.assertEqual(self.call("get_training_notes", {})["count"], 0)

        # writes on, channel granted the journal scope
        self.set_config(True, ["journal:write"])
        saved = self.call("add_training_note", {"text": WORDS, "garmin_activity_id": LONG_RUN, "activity_date": "2026-12-06", "structured": STRUCTURE,
                                                "idempotency_key": "key-e2e-0002"})
        self.assertTrue(saved["ok"])
        nid = saved["result"]["note_id"]
        retried = self.call("add_training_note", {"text": WORDS, "garmin_activity_id": LONG_RUN, "activity_date": "2026-12-06", "structured": STRUCTURE,
                                                  "idempotency_key": "key-e2e-0002"})
        self.assertTrue(retried["replayed"])

        read = self.call("get_training_notes", {"garmin_activity_id": LONG_RUN})
        self.assertEqual((read["count"], read["notes"][0]["original_text"]), (1, WORDS))

        fixed = self.call("correct_training_note", {"note_id": nid, "text": "Correction: RPE was 8", "structured": {"rpe": 8}, "idempotency_key": "key-e2e-0003"})
        self.assertEqual(fixed["result"]["revision"], 2)
        self.assertEqual(self.call("get_training_notes", {"query": "RPE"})["notes"][0]["corrections"][0]["text"], "Correction: RPE was 8")

        proposal = self.call("delete_training_note", {"note_id": nid})
        self.assertTrue(proposal["needs_confirmation"])
        self.assertEqual(self.call("get_training_notes", {})["count"], 1)
        wrong = self.call("confirm_change", {"proposal_id": proposal["proposal_id"], "confirm_token": "0" * 16})
        self.assertIn("proposal_invalid", wrong["error"])
        done = self.call("confirm_change", {"proposal_id": proposal["proposal_id"], "confirm_token": proposal["confirm_token"]})
        self.assertTrue(done["result"]["deleted"])
        self.assertEqual(self.call("get_training_notes", {})["count"], 0)

    def test_scope_and_channel_are_enforced(self):
        args = {"text": "hello", "garmin_activity_id": LONG_RUN, "idempotency_key": "key-e2e-0100"}
        self.set_config(True, [])
        self.assertIn("forbidden", self.call("add_training_note", args)["error"])
        self.set_config(True, ["journal:write"])
        server.TRANSPORT = "mcp-http-local"  # loopback HTTP has no authentication and is never granted
        self.assertIn("unauthorized", self.call("add_training_note", args)["error"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM journal_notes"), [(0,)])

    def test_bad_input_comes_back_as_a_clear_tool_error(self):
        out = self.call("add_training_note", {"text": "x", "garmin_activity_id": 987654, "idempotency_key": "key-e2e-0200"})
        self.assertIn("get_training_context", out["error"])
        self.assertIn("idempotency_key", self.call("add_training_note", {"text": "x", "garmin_activity_id": LONG_RUN})["error"])

    def test_existing_read_tools_keep_working_and_report_the_journal(self):
        self.call("add_training_note", {"text": "hello", "garmin_activity_id": LONG_RUN, "idempotency_key": "key-e2e-0300"})
        context = self.call("get_training_context", {"recent_activities": 2})
        self.assertIn("freshness", context)
        self.assertEqual(context["training_notes"]["available"], True)
        self.assertEqual(context["training_notes"]["read_with"], "get_training_notes")
        self.assertNotIn("hello", json.dumps(context["training_notes"]))
        self.assertIn("error", self.call("get_workout_details", {"activity_id": 424242}))


def setattr_all(module, names, values):
    for name, value in zip(names, values):
        setattr(module, name, value)


if __name__ == "__main__":
    unittest.main()
