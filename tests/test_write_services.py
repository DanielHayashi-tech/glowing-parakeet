import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests import _path  # noqa: F401
import mcp_server
from services import admin, audit, auth, schema as write_schema
from services.errors import (AuthError, BusyError, ConfirmationRequired, ConflictError, ForbiddenError, ProposalError,
                             ValidationError, WritesDisabled)
from services.mcp_adapter import build_tools
from services.validation import to_json_schema, validate
from services.writer import Operation, WriteService

NOTE_SCHEMA = {"fields": {"text": {"type": "string", "min_length": 1, "max_length": 100, "sensitive": True},
                          "rating": {"type": "integer", "minimum": 1, "maximum": 10},
                          "day": {"type": "date"}}, "required": ["text"]}


def add_note(connection, params, context):
    cursor = connection.execute("INSERT INTO test_notes(text, rating, day, actor) VALUES (?,?,?,?)",
                                (params["text"], params.get("rating"), params.get("day"), context.actor.name))
    return {"note_id": cursor.lastrowid}


def fail_midway(connection, params, context):
    connection.execute("INSERT INTO test_notes(text, actor) VALUES ('half', 'x')")
    raise RuntimeError("boom after a partial write")


def touch_activities(connection, params, context):
    connection.execute("UPDATE activities SET name = 'hacked'")
    return {}


def run_ddl(connection, params, context):
    connection.execute("CREATE TABLE sneaky (x)")
    return {}


def run_pragma(connection, params, context):
    connection.execute("PRAGMA journal_mode = WAL")
    return {}


def run_commit(connection, params, context):
    connection.execute("INSERT INTO test_notes(text, actor) VALUES ('early', 'x')")
    connection.execute("COMMIT")
    return {}


def unserializable(connection, params, context):
    connection.execute("INSERT INTO test_notes(text, actor) VALUES ('x', 'x')")
    return {"bad": object()}


def slow_note(connection, params, context):
    time.sleep(0.5)
    return add_note(connection, params, context)


def clear_notes(connection, params, context):
    cursor = connection.execute("DELETE FROM test_notes")
    return {"deleted": cursor.rowcount}


def clear_preview(connection, params):
    return {"would_delete": connection.execute("SELECT COUNT(*) FROM test_notes").fetchone()[0]}


def preview_that_writes(connection, params):
    connection.execute("INSERT INTO test_notes(text, actor) VALUES ('sneaky', 'x')")
    return {}


def op(name, handler, tables=("test_notes",), scope="notes:write", **kwargs):
    return Operation(name, scope, kwargs.pop("schema", NOTE_SCHEMA), handler, tables, **kwargs)


OPERATIONS = [
    op("t.add_note", add_note, description="Add a note"),
    op("t.fail_midway", fail_midway),
    op("t.touch_activities", touch_activities, tables=("test_notes",)),
    op("t.ddl", run_ddl), op("t.pragma", run_pragma), op("t.commit", run_commit),
    op("t.unserializable", unserializable), op("t.slow", slow_note),
    op("t.other_scope", add_note, scope="other:write"),
    op("t.clear", clear_notes, schema={"fields": {}}, high_impact=True, preview=clear_preview, description="Delete all notes"),
    op("t.bad_preview", clear_notes, schema={"fields": {}}, high_impact=True, preview=preview_that_writes),
]


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "data.db"
        connection = sqlite3.connect(self.db)
        connection.executescript("""
            CREATE TABLE schema_migrations (version TEXT PRIMARY KEY);
            CREATE TABLE activities (id INTEGER PRIMARY KEY, name TEXT);
            INSERT INTO activities(name) VALUES ('run one'), ('run two');
            CREATE TABLE test_notes (id INTEGER PRIMARY KEY, text TEXT, rating INTEGER, day TEXT, actor TEXT);
        """)
        connection.commit()
        connection.close()
        self.config_path = self.root / "write-auth.json"
        self.token = auth.new_token()
        self.set_config()
        self.service = self.make_service()
        self.actor = self.service.authenticate(self.token)

    def set_config(self, **changes):
        config = {"writes_enabled": True,
                  "clients": {"web": {"token_sha256": auth.hash_token(self.token), "scopes": ["notes:write"]}},
                  "transports": {"mcp-stdio": {"scopes": ["notes:write"]}}}
        config.update(changes)
        auth.write_config(self.config_path, config)

    def make_service(self, **kwargs):
        return WriteService(self.db, self.config_path, OPERATIONS, **kwargs)

    def rows(self, sql, *args):
        connection = sqlite3.connect(self.db)
        try:
            return connection.execute(sql, args).fetchall()
        finally:
            connection.close()

    def notes(self):
        return self.rows("SELECT text FROM test_notes ORDER BY id")

    def audit_rows(self, **where):
        clause = " AND ".join(f"{k}=?" for k in where) or "1=1"
        return self.rows(f"SELECT operation, phase, outcome, error_code FROM write_audit WHERE {clause} ORDER BY id", *where.values())


class ValidationTests(unittest.TestCase):
    def test_accepts_valid_and_returns_a_clean_copy(self):
        self.assertEqual(validate(NOTE_SCHEMA, {"text": "ok", "rating": 5, "day": "2026-12-07"}), {"text": "ok", "rating": 5, "day": "2026-12-07"})

    def test_rejects_bad_input(self):
        bad = [{}, {"text": ""}, {"text": "x" * 101}, {"text": 5}, {"text": "a\x00b"}, {"text": "ok", "extra": 1},
               {"text": "ok", "rating": True}, {"text": "ok", "rating": 11}, {"text": "ok", "rating": 2.5},
               {"text": "ok", "day": "12/07/2026"}, {"text": "ok", "day": "2026-13-45"}, {"text": None}]
        for params in bad:
            with self.assertRaises(ValidationError, msg=str(params)):
                validate(NOTE_SCHEMA, params)

    def test_non_objects_nan_and_huge_payloads(self):
        for params in ([], "text", None, 5):
            with self.assertRaises(ValidationError):
                validate(NOTE_SCHEMA, params)
        with self.assertRaises(ValidationError):
            validate({"fields": {"n": {"type": "number"}}}, {"n": float("nan")})
        with self.assertRaises(ValidationError):
            validate({"fields": {"t": {"type": "array", "items": {"type": "string"}, "max_items": 100000}}}, {"t": ["x" * 1000] * 50})

    def test_enum_and_arrays(self):
        schema = {"fields": {"kind": {"type": "enum", "values": ["a", "b"]}, "xs": {"type": "array", "items": {"type": "integer"}, "max_items": 2}}}
        self.assertEqual(validate(schema, {"kind": "a", "xs": [1, 2]}), {"kind": "a", "xs": [1, 2]})
        for bad in ({"kind": "c"}, {"xs": [1, 2, 3]}, {"xs": ["1"]}, {"xs": "1"}):
            with self.assertRaises(ValidationError):
                validate(schema, bad)

    def test_json_schema_export(self):
        exported = to_json_schema(NOTE_SCHEMA)
        self.assertFalse(exported["additionalProperties"])
        self.assertEqual(exported["properties"]["rating"]["maximum"], 10)
        self.assertEqual(exported["required"], ["text"])


class AuthTests(Env):
    def test_no_config_means_no_writes_and_no_database_changes(self):
        self.config_path.unlink()
        service = self.make_service()
        with self.assertRaises(WritesDisabled):
            service.authenticate(self.token)
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name LIKE 'write_%'"), [])

    def test_unsafe_permissions_fail_closed(self):
        os.chmod(self.config_path, 0o644)
        with self.assertRaises(WritesDisabled):
            self.make_service().authenticate(self.token)

    def test_malformed_config_fails_closed(self):
        self.config_path.write_text("{not json")
        os.chmod(self.config_path, 0o600)
        with self.assertRaises(WritesDisabled):
            self.make_service().authenticate(self.token)

    def test_kill_switch_stops_an_authenticated_actor_immediately(self):
        self.set_config(writes_enabled=False)
        with self.assertRaises(WritesDisabled):
            self.service.execute("t.add_note", {"text": "x"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [])

    def test_bad_tokens_are_rejected_and_audited_without_the_token(self):
        for bad in ("", None, "cc_wrong", self.token + "x"):
            with self.assertRaises(AuthError):
                self.service.authenticate(bad)
        self.assertEqual(len(self.audit_rows(phase="auth", outcome="refused")), 4)
        blob = b"".join(self.db.read_bytes() for _ in [0])
        self.assertNotIn(self.token.encode(), blob)
        self.assertNotIn(b"cc_wrong", blob)

    def test_missing_scope_is_forbidden(self):
        with self.assertRaises(ForbiddenError):
            self.service.execute("t.other_scope", {"text": "x"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.audit_rows(outcome="refused")[0][3], "forbidden")

    def test_revoking_a_client_takes_effect_on_the_next_call(self):
        self.set_config(clients={})
        with self.assertRaises(AuthError):
            self.service.execute("t.add_note", {"text": "x"}, "key-00001", self.actor)

    def test_reducing_scopes_takes_effect_on_the_next_call(self):
        self.set_config(clients={"web": {"token_sha256": auth.hash_token(self.token), "scopes": []}})
        with self.assertRaises(ForbiddenError):
            self.service.execute("t.add_note", {"text": "x"}, "key-00001", self.actor)

    def test_transport_actor_has_only_its_listed_scopes(self):
        actor = self.service.transport_actor("mcp-stdio")
        self.service.execute("t.add_note", {"text": "via transport"}, "key-00001", actor)
        with self.assertRaises(ForbiddenError):
            self.service.execute("t.other_scope", {"text": "x"}, "key-00002", actor)
        with self.assertRaises(AuthError):
            self.service.transport_actor("telegram")

    def test_unknown_operation_and_malformed_input_never_write(self):
        with self.assertRaises(ValidationError):
            self.service.execute("t.nope", {}, "key-00001", self.actor)
        for params in ({}, {"text": ""}, {"text": "x", "junk": 1}, "text", None):
            with self.assertRaises(ValidationError):
                self.service.execute("t.add_note", params, "key-00002", self.actor)
        for key in (None, "", "short", "has spaces here", "x" * 65, 12345678):
            with self.assertRaises(ValidationError):
                self.service.execute("t.add_note", {"text": "x"}, key, self.actor)
        self.assertEqual(self.notes(), [])
        self.assertGreaterEqual(len(self.audit_rows(outcome="invalid")), 5)


class IdempotencyTests(Env):
    def test_repeat_returns_first_result_and_writes_once(self):
        first = self.service.execute("t.add_note", {"text": "one"}, "key-00001", self.actor)
        second = self.service.execute("t.add_note", {"text": "one"}, "key-00001", self.actor)
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["result"], second["result"])
        self.assertEqual(self.notes(), [("one",)])
        self.assertEqual([r[2] for r in self.audit_rows(operation="t.add_note")], ["ok", "replayed"])

    def test_same_key_different_params_is_refused(self):
        self.service.execute("t.add_note", {"text": "one"}, "key-00001", self.actor)
        with self.assertRaises(ConflictError):
            self.service.execute("t.add_note", {"text": "two"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [("one",)])

    def test_same_key_different_operation_is_refused(self):
        self.service.execute("t.add_note", {"text": "one"}, "key-00001", self.actor)
        with self.assertRaises(ConflictError):
            self.service.execute("t.slow", {"text": "one"}, "key-00001", self.actor)

    def test_failed_request_can_be_retried_with_the_same_key(self):
        with self.assertRaises(ValidationError):
            self.service.execute("t.add_note", {"text": ""}, "key-00001", self.actor)
        self.service.execute("t.add_note", {"text": "fixed"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [("fixed",)])

    def test_keys_are_per_actor(self):
        self.set_config(clients={"web": {"token_sha256": auth.hash_token(self.token), "scopes": ["notes:write"]},
                                 "bot": {"token_sha256": auth.hash_token("cc_bot"), "scopes": ["notes:write"]}})
        bot = self.service.authenticate("cc_bot")
        self.service.execute("t.add_note", {"text": "web"}, "key-00001", self.actor)
        self.service.execute("t.add_note", {"text": "bot"}, "key-00001", bot)
        self.assertEqual(len(self.notes()), 2)

    def test_concurrent_duplicates_write_exactly_once(self):
        results, errors = [], []

        def worker():
            try:
                results.append(self.make_service().execute("t.add_note", {"text": "race"}, "key-race01", self.actor))
            except Exception as error:  # pragma: no cover
                errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(self.notes(), [("race",)])
        self.assertEqual(sum(1 for r in results if not r["replayed"]), 1)


class RollbackTests(Env):
    def assert_clean_failure(self, name, error_type):
        with self.assertRaises(error_type):
            self.service.execute(name, {"text": "x"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM write_idempotency"), [(0,)])
        self.assertEqual([r[2] for r in self.audit_rows(operation=name)], ["error" if error_type is RuntimeError else "refused"])

    def test_error_after_a_partial_write_rolls_everything_back(self):
        self.assert_clean_failure("t.fail_midway", RuntimeError)

    def test_unserializable_result_rolls_back(self):
        with self.assertRaises(TypeError):
            self.service.execute("t.unserializable", {"text": "x"}, "key-00001", self.actor)
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM write_idempotency"), [(0,)])

    def test_garmin_tables_cannot_be_written_by_a_handler(self):
        with self.assertRaises(ForbiddenError):
            self.service.execute("t.touch_activities", {"text": "x"}, "key-00001", self.actor)
        self.assertEqual(self.rows("SELECT name FROM activities ORDER BY id"), [("run one",), ("run two",)])

    def test_ddl_pragma_and_transaction_control_are_denied(self):
        for name in ("t.ddl", "t.pragma", "t.commit"):
            with self.assertRaises(ForbiddenError, msg=name):
                self.service.execute(name, {"text": "x"}, "key-" + name[-4:].replace(".", "_") + "00", self.actor)
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name='sneaky'"), [])
        self.assertEqual(self.rows("PRAGMA journal_mode"), [("delete",)])

    def test_a_failed_write_leaves_the_service_usable(self):
        with self.assertRaises(RuntimeError):
            self.service.execute("t.fail_midway", {"text": "x"}, "key-00001", self.actor)
        self.service.execute("t.add_note", {"text": "after"}, "key-00002", self.actor)
        self.assertEqual(self.notes(), [("after",)])


class AuditTests(Env):
    def test_sensitive_text_is_not_stored_but_is_fingerprinted(self):
        self.service.execute("t.add_note", {"text": "my private journal entry", "rating": 7}, "key-00001", self.actor)
        stored = self.rows("SELECT params_redacted FROM write_audit WHERE outcome='ok'")[0][0]
        self.assertNotIn("private", stored)
        self.assertIn("redacted len=24", stored)
        self.assertIn('"rating": 7', stored)

    def test_secret_like_names_and_long_values_are_redacted(self):
        redacted = audit.redact({"api_key": "abc", "Authorization": "Bearer z", "confirm_token": "t", "note": "n" * 500, "ok": 1})
        self.assertEqual(redacted["api_key"], "[redacted]")
        self.assertEqual(redacted["Authorization"], "[redacted]")
        self.assertEqual(redacted["confirm_token"], "[redacted]")
        self.assertLess(len(redacted["note"]), 260)
        self.assertEqual(redacted["ok"], 1)

    def test_audit_rows_are_append_only(self):
        self.service.execute("t.add_note", {"text": "x"}, "key-00001", self.actor)
        connection = sqlite3.connect(self.db)
        for sql in ("UPDATE write_audit SET outcome='tampered'", "DELETE FROM write_audit"):
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute(sql)
        connection.close()

    def test_success_audit_commits_with_the_write(self):
        self.service.execute("t.add_note", {"text": "x"}, "key-00001", self.actor)
        row = self.rows("SELECT actor, operation, phase, outcome, idempotency_key, request_hash FROM write_audit")[0]
        self.assertEqual(row[:5], ("web", "t.add_note", "execute", "ok", "key-00001"))
        self.assertEqual(len(row[5]), 64)

    def test_migration_is_recorded_and_idempotent(self):
        connection = sqlite3.connect(self.db)
        write_schema.ensure(connection)
        write_schema.ensure(connection)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=?", (write_schema.MIGRATION,)).fetchone()[0], 1)
        connection.close()


class ProposeConfirmTests(Env):
    def setUp(self):
        super().setUp()
        for i in range(3):
            self.service.execute("t.add_note", {"text": f"n{i}"}, f"key-seed-{i}", self.actor)

    def test_high_impact_cannot_run_directly(self):
        with self.assertRaises(ConfirmationRequired):
            self.service.execute("t.clear", {}, "key-00009", self.actor)
        self.assertEqual(len(self.notes()), 3)

    def test_propose_changes_nothing_and_shows_a_preview(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        self.assertEqual(proposal["preview"], {"would_delete": 3})
        self.assertEqual(len(self.notes()), 3)

    def test_confirm_applies_once_and_repeat_confirm_replays(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        done = self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(done["result"], {"deleted": 3})
        self.assertEqual(self.notes(), [])
        self.service.execute("t.add_note", {"text": "new"}, "key-after01", self.actor)
        again = self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertTrue(again["replayed"])
        self.assertEqual(self.notes(), [("new",)])

    def test_wrong_token_never_applies_and_locks_after_three(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        for _ in range(3):
            with self.assertRaises(ProposalError):
                self.service.confirm(proposal["proposal_id"], "0" * 16, self.actor)
        with self.assertRaises(ProposalError):
            self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(len(self.notes()), 3)
        self.assertEqual(self.rows("SELECT status, params_json FROM write_proposals"), [("locked", None)])

    def test_expired_proposal_is_refused_and_purged(self):
        later = datetime.now(timezone.utc) + timedelta(minutes=11)
        proposal = self.service.propose("t.clear", {}, self.actor)
        service = self.make_service(clock=lambda: later)
        with self.assertRaises(ProposalError):
            service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(len(self.notes()), 3)
        self.assertEqual(self.rows("SELECT status, params_json FROM write_proposals"), [("expired", None)])

    def test_another_actor_cannot_confirm(self):
        self.set_config(clients={"web": {"token_sha256": auth.hash_token(self.token), "scopes": ["notes:write"]},
                                 "bot": {"token_sha256": auth.hash_token("cc_bot"), "scopes": ["notes:write"]}})
        proposal = self.service.propose("t.clear", {}, self.actor)
        with self.assertRaises(ProposalError):
            self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.service.authenticate("cc_bot"))
        self.assertEqual(len(self.notes()), 3)

    def test_confirm_token_is_stored_only_as_a_hash_and_never_audited(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertNotIn(proposal["confirm_token"].encode(), self.db.read_bytes())

    def test_proposal_params_are_purged_after_confirmation(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(self.rows("SELECT status, params_json FROM write_proposals"), [("confirmed", None)])

    def test_scope_is_rechecked_at_confirm_time(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        self.set_config(clients={"web": {"token_sha256": auth.hash_token(self.token), "scopes": []}})
        with self.assertRaises(ForbiddenError):
            self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(len(self.notes()), 3)

    def test_propose_rejects_normal_operations_and_pending_cap(self):
        with self.assertRaises(ValidationError):
            self.service.propose("t.add_note", {"text": "x"}, self.actor)
        for _ in range(20):
            self.service.propose("t.clear", {}, self.actor)
        with self.assertRaises(ValidationError):
            self.service.propose("t.clear", {}, self.actor)

    def test_a_preview_cannot_write(self):
        with self.assertRaises(ForbiddenError):
            self.service.propose("t.bad_preview", {}, self.actor)
        self.assertEqual(len(self.notes()), 3)

    def test_concurrent_confirms_apply_once(self):
        proposal = self.service.propose("t.clear", {}, self.actor)
        results, errors = [], []

        def worker():
            try:
                results.append(self.make_service().confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor))
            except Exception as error:  # pragma: no cover
                errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for r in results if not r["replayed"]), 1)
        self.assertEqual(self.notes(), [])


class ConcurrencyWithSyncTests(Env):
    """The Garmin sync writes with its own connections (5 s lock wait, short per-file or per-day transactions)."""

    def test_writes_and_a_sync_like_writer_interleave_without_errors(self):
        errors = []

        def sync_like():
            try:
                connection = sqlite3.connect(self.db, timeout=5)
                for i in range(40):
                    with connection:
                        for j in range(25):
                            connection.execute("INSERT INTO activities(name) VALUES (?)", (f"sync {i}-{j}",))
                    time.sleep(0.005)
                connection.close()
            except Exception as error:  # pragma: no cover
                errors.append(("sync", error))

        def service_writes():
            try:
                service = self.make_service()
                for i in range(30):
                    service.execute("t.add_note", {"text": f"w{i}"}, f"key-int-{i:04d}", self.actor)
            except Exception as error:  # pragma: no cover
                errors.append(("service", error))

        threads = [threading.Thread(target=sync_like), threading.Thread(target=service_writes)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(self.notes()), 30)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM activities"), [(2 + 40 * 25,)])

    def test_service_waits_for_a_held_lock_then_succeeds(self):
        holder = sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)
        holder.execute("BEGIN IMMEDIATE")
        threading.Timer(1.0, lambda: holder.execute("COMMIT")).start()
        started = time.monotonic()
        result = self.make_service(busy_timeout_s=5).execute("t.add_note", {"text": "waited"}, "key-00001", self.actor)
        self.assertGreaterEqual(time.monotonic() - started, 0.8)
        self.assertTrue(result["ok"])
        self.assertEqual(self.notes(), [("waited",)])

    def test_service_gives_up_cleanly_when_the_lock_is_held_too_long(self):
        self.service.execute("t.add_note", {"text": "seed"}, "key-seed01", self.actor)
        holder = sqlite3.connect(self.db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            with self.assertRaises(BusyError) as caught:
                self.make_service(busy_timeout_s=0.2).execute("t.add_note", {"text": "late"}, "key-00002", self.actor)
            self.assertTrue(caught.exception.retryable)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(self.notes(), [("seed",)])
        retried = self.service.execute("t.add_note", {"text": "late"}, "key-00002", self.actor)
        self.assertFalse(retried["replayed"])

    def test_a_service_write_does_not_starve_a_sync_writer(self):
        outcome = []

        def sync_writer():
            time.sleep(0.1)
            connection = sqlite3.connect(self.db, timeout=5)
            try:
                with connection:
                    connection.execute("INSERT INTO activities(name) VALUES ('sync during write')")
                outcome.append("ok")
            except sqlite3.OperationalError as error:  # pragma: no cover
                outcome.append(str(error))
            finally:
                connection.close()

        thread = threading.Thread(target=sync_writer)
        thread.start()
        self.service.execute("t.slow", {"text": "slow but bounded"}, "key-00001", self.actor)
        thread.join()
        self.assertEqual(outcome, ["ok"])


class McpAdapterTests(Env):
    def setUp(self):
        super().setUp()
        self.tool_list, self.tools = build_tools(self.service, [o for o in OPERATIONS if o.name in ("t.add_note", "t.clear")])

    def test_tool_definitions_are_honest(self):
        by_name = {t["name"]: t for t in self.tool_list}
        self.assertEqual(set(by_name), {"t_add_note", "t_clear", "confirm_change"})
        self.assertFalse(by_name["t_add_note"]["annotations"]["readOnlyHint"])
        self.assertFalse(by_name["t_add_note"]["annotations"]["destructiveHint"])
        self.assertTrue(by_name["t_clear"]["annotations"]["destructiveHint"])
        self.assertIn("idempotency_key", by_name["t_add_note"]["inputSchema"]["required"])
        self.assertNotIn("idempotency_key", by_name["t_clear"]["inputSchema"]["properties"])

    def test_write_through_the_adapter_and_errors_become_value_errors(self):
        out = self.tools["t_add_note"]({"text": "via mcp", "idempotency_key": "key-mcp001"})
        self.assertTrue(out["ok"])
        self.assertEqual(self.notes(), [("via mcp",)])
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.tools["t_add_note"]({"text": "", "idempotency_key": "key-mcp002"})
        with self.assertRaisesRegex(ValueError, "idempotency_key"):
            self.tools["t_add_note"]({"text": "no key"})

    def test_propose_then_confirm_through_the_adapter(self):
        proposal = self.tools["t_clear"]({})
        self.assertEqual(len(self.notes()), 0)
        self.service.execute("t.add_note", {"text": "keep?"}, "key-mcp003", self.actor)
        done = self.tools["confirm_change"]({"proposal_id": proposal["proposal_id"], "confirm_token": proposal["confirm_token"]})
        self.assertEqual(done["result"], {"deleted": 1})

    def test_adapter_refuses_when_writes_are_off(self):
        self.set_config(writes_enabled=False)
        with self.assertRaisesRegex(ValueError, "writes_disabled"):
            self.tools["t_add_note"]({"text": "x", "idempotency_key": "key-mcp004"})

    def test_production_read_only_server_is_unchanged(self):
        self.assertEqual([t["name"] for t in mcp_server.TOOL_LIST][:2], ["get_training_context", "get_workout_details"])
        for tool in mcp_server.TOOL_LIST[:3]:
            self.assertTrue(tool["annotations"]["readOnlyHint"])


class AdminTests(unittest.TestCase):
    def run_admin(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = admin.main(list(argv))
        return code, out.getvalue()

    def test_add_client_never_prints_the_token_and_protects_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, token_file, db = f"{tmp}/auth.json", f"{tmp}/web.token", f"{tmp}/db.sqlite"
            code, printed = self.run_admin("--config", config, "add-client", "web", "--scopes", "notes:write", "--token-file", token_file)
            token = Path(token_file).read_text().strip()
            self.assertEqual(code, 0)
            self.assertNotIn(token, printed)
            self.assertEqual(oct(os.stat(token_file).st_mode & 0o777), "0o600")
            self.assertEqual(oct(os.stat(config).st_mode & 0o777), "0o600")
            stored = json.loads(Path(config).read_text())
            self.assertNotIn(token, json.dumps(stored))
            self.assertFalse(stored["writes_enabled"])
            self.run_admin("--config", config, "writes", "on")
            self.assertIsNotNone(auth.authenticate_token(auth.load_config(config), token))
            self.run_admin("--config", config, "revoke-client", "web")
            with self.assertRaises(AuthError):
                auth.authenticate_token(auth.load_config(config), token)
            with self.assertRaises(FileExistsError):
                self.run_admin("--config", config, "add-client", "web", "--scopes", "x", "--token-file", token_file)

    def test_migrate_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = f"{tmp}/db.sqlite"
            sqlite3.connect(db).close()
            self.run_admin("--db", db, "migrate")
            connection = sqlite3.connect(db)
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue(set(write_schema.WRITE_TABLES) <= tables)
            code, printed = self.run_admin("--config", f"{tmp}/none.json", "status")
            self.assertIn("writes_enabled: False", printed)


if __name__ == "__main__":
    unittest.main()
