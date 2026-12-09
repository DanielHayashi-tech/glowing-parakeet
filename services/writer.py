"""The write service: the only door for client-initiated changes to production data.

    service = WriteService(db_path, auth_config_path, registry)
    actor = service.authenticate(token)                      # or service.transport_actor("mcp-stdio")
    service.execute("plan.add_note", params, "key-0001", actor)           # normal operation
    p = service.propose("plan.delete_week", params, actor)               # high-impact operation
    service.confirm(p["proposal_id"], p["confirm_token"], actor)

Guarantees (each is covered by tests):
- Fails closed: no config, a switched-off config or a revoked client means no write.
- Authorization is per operation scope, re-read from the config on every call.
- Parameters are validated before anything touches the database.
- A repeated request with the same idempotency key returns the first result and writes nothing; the same key with
  different parameters is refused.
- Each write is one transaction together with its idempotency record and success audit row. Any error rolls all of it
  back. Refusals and failures are audited afterwards, in their own transaction.
- Handlers may only write the tables their operation declares; DDL, ATTACH, PRAGMA and transaction control are denied.
- High-impact operations cannot run directly: they need propose, then confirm with a one-time token (10 minutes,
  3 wrong tries). The token is stored only as a hash.
- Transactions use BEGIN IMMEDIATE and wait up to `busy_timeout_s` for the Garmin sync's lock. Keep handlers short:
  the sync waits only 5 seconds for ours.
"""

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import audit, auth, schema as write_schema
from .errors import (AuthError, BusyError, ConfirmationRequired, ConflictError, ForbiddenError, ProposalError,
                     ValidationError, WriteError, WritesDisabled)
from .validation import validate, validate_key

PROPOSAL_MINUTES = 10
MAX_CONFIRM_ATTEMPTS = 3
MAX_PENDING_PROPOSALS = 20
BUSY_TIMEOUT_SECONDS = 30
SLOW_TRANSACTION_SECONDS = 1.0

# sqlite3 authorizer action codes the handler may never trigger
_DENIED_ACTIONS = {
    sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_VIEW,
    sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW,
    sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_PRAGMA,
    sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_CREATE_TEMP_TABLE, sqlite3.SQLITE_CREATE_TEMP_INDEX, sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
    sqlite3.SQLITE_CREATE_TEMP_VIEW, sqlite3.SQLITE_DROP_TEMP_TABLE, sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_TRIGGER, sqlite3.SQLITE_DROP_TEMP_VIEW,
}
_TABLE_WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}


@dataclass(frozen=True)
class Operation:
    """One narrowly scoped write.

    handler(connection, params, context) runs inside the transaction and returns a JSON-serializable dict.
    tables: the only tables it may write. preview(connection, params) -> dict is shown before a high-impact change.
    approval(connection, params) -> dict or None: for an operation that is normally direct but sometimes must not take effect without the athlete's
    agreement (changing a confirmed prescription). Returning a dict (the preview) turns that one call into a proposal that needs confirm_change;
    returning None lets it run directly. It must only read.
    approval_guard(connection, params) -> JSON value: a concurrency token for what the proposal was about (for example a session's revision). It is stored with the
    proposal and computed again inside the confirming transaction; if it differs, the proposal is stale and nothing is applied. It must only read.
    """
    name: str
    scope: str
    schema: dict
    handler: object
    tables: tuple
    high_impact: bool = False
    preview: object = None
    approval: object = None
    approval_guard: object = None
    description: str = ""
    tool_name: str = ""  # MCP tool name; defaults to the operation name with dots replaced


@dataclass
class Context:
    actor: object
    operation: str
    now: datetime


class WriteService:
    def __init__(self, db_path, auth_config_path=None, operations=(), busy_timeout_s=BUSY_TIMEOUT_SECONDS, clock=None):
        self.db_path = str(db_path)
        self.auth_config_path = auth_config_path
        self.operations = {op.name: op for op in operations}
        self.busy_timeout_s = busy_timeout_s
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._ready = False

    # ---------- connection and transactions ----------

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=self.busy_timeout_s, isolation_level=None)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_s * 1000)}")
        if not self._ready:
            try:
                if not write_schema.present(connection):
                    write_schema.ensure(connection)
            except sqlite3.OperationalError as error:
                connection.close()
                if self._is_busy(error):
                    raise BusyError("The database is busy; try again in a moment.")
                raise
            self._ready = True
        return connection

    @staticmethod
    def _is_busy(error):
        text = str(error).lower()
        return "locked" in text or "busy" in text

    def _guard(self, connection, tables):
        allowed = set(tables)

        def authorizer(action, arg1, arg2, database, source):
            if action in _DENIED_ACTIONS:
                return sqlite3.SQLITE_DENY
            if action in _TABLE_WRITES and arg1 not in allowed:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorizer)

    def _run_handler(self, connection, operation, params, context):
        self._guard(connection, operation.tables)
        try:
            return operation.handler(connection, params, context)
        except sqlite3.DatabaseError as error:
            if "not authorized" in str(error):
                raise ForbiddenError("This operation tried to change data outside its allowed scope.")
            raise
        finally:
            connection.set_authorizer(None)

    # ---------- authentication ----------

    def _config(self):
        return auth.load_config(self.auth_config_path)

    def authenticate(self, token):
        try:
            return auth.authenticate_token(self._config(), token)
        except Exception as error:
            self._audit_failure("unknown", "(authenticate)", "auth", error)
            raise

    def transport_actor(self, transport):
        try:
            return auth.transport_actor(self._config(), transport)
        except Exception as error:
            self._audit_failure(f"transport:{transport}", "(authenticate)", "auth", error)
            raise

    def _authorize(self, actor, operation):
        live = auth.current_actor(self._config(), actor)
        if operation.scope not in live.scopes:
            raise ForbiddenError(f"Not allowed to use {operation.name}.")
        return live

    def _lookup(self, name):
        operation = self.operations.get(name)
        if operation is None:
            raise ValidationError(f"Unknown operation: {name}")
        return operation

    # ---------- audit outside the write transaction ----------

    def _audit_failure(self, actor_name, operation, phase, error, key=None, params=None, schema=None, started=None):
        """Best effort: a refusal must be recorded, but recording must never mask the original error.
        When writes are off the database is not touched at all, not even to record the refusal."""
        if isinstance(error, WritesDisabled):
            return
        try:
            connection = self._connect()
            try:
                audit.record(connection, at=audit.now_iso(self.clock), actor=actor_name, operation=operation, phase=phase,
                             outcome="refused" if isinstance(error, (AuthError, ForbiddenError, WritesDisabled, ConfirmationRequired))
                             else "busy" if isinstance(error, BusyError) else "conflict" if isinstance(error, ConflictError)
                             else "invalid" if isinstance(error, (ValidationError, ProposalError)) else "error",
                             error_code=getattr(error, "code", type(error).__name__), idempotency_key=key,
                             params=params, schema=schema,
                             duration_ms=None if started is None else int((time.monotonic() - started) * 1000))
            finally:
                connection.close()
        except Exception:
            pass

    # ---------- execute ----------

    def execute(self, operation_name, params, idempotency_key, actor):
        started = time.monotonic()
        operation = None
        try:
            operation = self._lookup(operation_name)
            self._authorize(actor, operation)
            key = validate_key(idempotency_key)
            clean = validate(operation.schema, params)
            if operation.high_impact:
                raise ConfirmationRequired(f"{operation.name} changes a lot at once: call propose, then confirm.")
            if operation.approval is not None and self._approval_required(operation, clean):
                return self.propose(operation_name, params, actor)
            return self._transact(operation, clean, key, actor, started, phase="execute")
        except Exception as error:
            self._audit_failure(actor.name, operation_name, "execute", error,
                                key=idempotency_key if isinstance(idempotency_key, str) else None,
                                params=params if isinstance(params, dict) else None,
                                schema=operation.schema if operation else None, started=started)
            raise

    def _approval_required(self, operation, clean):
        """Does this particular call need the athlete's agreement first? Reads only; the authorizer denies any write."""
        connection = self._connect()
        try:
            self._guard(connection, ())
            try:
                return operation.approval(connection, clean) is not None
            except sqlite3.DatabaseError as error:
                if "not authorized" in str(error):
                    raise ForbiddenError("An approval check may not change data.")
                raise
            finally:
                connection.set_authorizer(None)
        finally:
            connection.close()

    def _guard_changed(self, connection, operation, params, guard):
        self._guard(connection, ())
        try:
            current = operation.approval_guard(connection, params)
        except sqlite3.DatabaseError as error:
            if "not authorized" in str(error):
                raise ForbiddenError("An approval check may not change data.")
            raise
        finally:
            connection.set_authorizer(None)
        return json.loads(json.dumps(current)) != guard

    def _transact(self, operation, params, key, actor, started, phase, proposal_id=None, guard=None):
        req_hash = audit.request_hash(operation.name, params)
        connection = self._connect()
        try:
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if self._is_busy(error):
                    raise BusyError("The database is busy; try again in a moment.")
                raise
            try:
                row = connection.execute(
                    "SELECT operation, request_hash, response_json FROM write_idempotency WHERE actor=? AND idempotency_key=?",
                    (actor.name, key)).fetchone()
                if row:
                    if row[0] != operation.name or row[1] != req_hash:
                        raise ConflictError("That idempotency_key was already used for a different request.")
                    connection.execute("ROLLBACK")
                    self._record_replay(actor, operation, key, req_hash, started, phase)
                    return {"ok": True, "replayed": True, "result": json.loads(row[2]), "idempotency_key": key}
                if guard is not None and operation.approval_guard is not None and self._guard_changed(connection, operation, params, guard):
                    connection.execute("UPDATE write_proposals SET status='stale', params_json=NULL, resolved_at=? WHERE id=?", (audit.now_iso(self.clock), proposal_id))
                    connection.execute("COMMIT")
                    stale = True
                else:
                    stale = False
                if stale:
                    raise ProposalError("What this proposal would change has been modified since it was made, so nothing was applied. Read the current state and make a new proposal for the athlete to review.")
                context = Context(actor, operation.name, self.clock())
                handler_started = time.monotonic()
                result = self._run_handler(connection, operation, params, context)
                json.dumps(result)
                took = time.monotonic() - handler_started
                now = audit.now_iso(self.clock)
                connection.execute(
                    "INSERT INTO write_idempotency(actor, idempotency_key, operation, request_hash, response_json, created_at) VALUES (?,?,?,?,?,?)",
                    (actor.name, key, operation.name, req_hash, json.dumps(result), now))
                notes = []
                if proposal_id:
                    notes.append(f"proposal {proposal_id}")
                if took > SLOW_TRANSACTION_SECONDS:
                    notes.append("slow transaction")
                audit.record(connection, at=now, actor=actor.name, operation=operation.name, phase=phase, outcome="ok",
                             idempotency_key=key, req_hash=req_hash, params=params, schema=operation.schema,
                             summary="; ".join(notes) or None, duration_ms=int((time.monotonic() - started) * 1000))
                if proposal_id:
                    connection.execute("UPDATE write_proposals SET status='confirmed', params_json=NULL, resolved_at=? WHERE id=?",
                                       (now, proposal_id))
                connection.execute("COMMIT")
                return {"ok": True, "replayed": False, "result": result, "idempotency_key": key}
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        except sqlite3.OperationalError as error:
            if self._is_busy(error):
                raise BusyError("The database is busy; try again in a moment.")
            raise
        finally:
            connection.close()

    def _record_replay(self, actor, operation, key, req_hash, started, phase):
        try:
            connection = self._connect()
            try:
                audit.record(connection, at=audit.now_iso(self.clock), actor=actor.name, operation=operation.name, phase=phase,
                             outcome="replayed", idempotency_key=key, req_hash=req_hash,
                             duration_ms=int((time.monotonic() - started) * 1000))
            finally:
                connection.close()
        except Exception:
            pass

    # ---------- propose / confirm ----------

    def propose(self, operation_name, params, actor):
        started = time.monotonic()
        operation = None
        try:
            operation = self._lookup(operation_name)
            self._authorize(actor, operation)
            if not operation.high_impact and operation.approval is None:
                raise ValidationError(f"{operation.name} does not need confirmation; call it directly.")
            clean = validate(operation.schema, params)
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    now = self.clock()
                    connection.execute("UPDATE write_proposals SET status='expired', params_json=NULL, resolved_at=? "
                                       "WHERE status='pending' AND expires_at < ?", (now.isoformat(timespec="seconds"),) * 2)
                    pending = connection.execute("SELECT COUNT(*) FROM write_proposals WHERE actor=? AND status='pending'",
                                                 (actor.name,)).fetchone()[0]
                    if pending >= MAX_PENDING_PROPOSALS:
                        raise ValidationError("Too many unconfirmed proposals; confirm or let them expire.")
                    self._guard(connection, ())
                    try:
                        if operation.high_impact:
                            preview = operation.preview(connection, clean) if operation.preview else {}
                        else:
                            preview = operation.approval(connection, clean)
                            if preview is None:
                                raise ValidationError(f"{operation.name} does not need confirmation for this change; call it directly.")
                        guard = operation.approval_guard(connection, clean) if operation.approval_guard else None
                    except sqlite3.DatabaseError as error:
                        if "not authorized" in str(error):
                            raise ForbiddenError("A preview may not change data.")
                        raise
                    finally:
                        connection.set_authorizer(None)
                    stored = dict(clean, _guard=guard) if guard is not None else clean
                    proposal_id = "p_" + secrets.token_hex(6)
                    token = secrets.token_hex(8)
                    expires = now + timedelta(minutes=PROPOSAL_MINUTES)
                    req_hash = audit.request_hash(operation.name, clean)
                    connection.execute(
                        "INSERT INTO write_proposals(id, actor, operation, request_hash, params_json, preview_json, token_hash, status, created_at, expires_at)"
                        " VALUES (?,?,?,?,?,?,?, 'pending', ?, ?)",
                        (proposal_id, actor.name, operation.name, req_hash, json.dumps(stored), json.dumps(preview),
                         hashlib.sha256(token.encode()).hexdigest(), now.isoformat(timespec="seconds"), expires.isoformat(timespec="seconds")))
                    audit.record(connection, at=now.isoformat(timespec="seconds"), actor=actor.name, operation=operation.name,
                                 phase="propose", outcome="ok", req_hash=req_hash, params=clean, schema=operation.schema,
                                 summary=f"proposal {proposal_id}", duration_ms=int((time.monotonic() - started) * 1000))
                    connection.execute("COMMIT")
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
            except sqlite3.OperationalError as error:
                if self._is_busy(error):
                    raise BusyError("The database is busy; try again in a moment.")
                raise
            finally:
                connection.close()
            return {"ok": True, "needs_confirmation": True, "proposal_id": proposal_id, "confirm_token": token,
                    "expires_at": expires.isoformat(timespec="seconds"), "preview": preview,
                    "next": "Show the user what will change. Only after they agree, call confirm with proposal_id and confirm_token."}
        except Exception as error:
            self._audit_failure(actor.name, operation_name, "propose", error, params=params if isinstance(params, dict) else None,
                                schema=operation.schema if operation else None, started=started)
            raise

    def confirm(self, proposal_id, confirm_token, actor):
        started = time.monotonic()
        operation_name = "(confirm)"
        try:
            if not isinstance(proposal_id, str) or not isinstance(confirm_token, str):
                raise ValidationError("proposal_id and confirm_token are required")
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    row = connection.execute("SELECT actor, operation, params_json, token_hash, status, attempts, expires_at, request_hash "
                                             "FROM write_proposals WHERE id=?", (proposal_id,)).fetchone()
                    if row is None or row[0] != actor.name:
                        raise ProposalError("No such proposal.")
                    _, operation_name, params_json, token_hash, status, attempts, expires_at, req_hash = row
                    operation = self._lookup(operation_name)
                    self._authorize(actor, operation)
                    now = self.clock()
                    valid_token = secrets.compare_digest(hashlib.sha256(confirm_token.encode()).hexdigest(), token_hash)
                    if status == "confirmed":
                        if not valid_token:
                            raise ProposalError("No such proposal.")
                        stored = connection.execute("SELECT response_json FROM write_idempotency WHERE actor=? AND idempotency_key=?",
                                                    (actor.name, "confirm:" + proposal_id)).fetchone()
                        connection.execute("ROLLBACK")
                        self._record_replay(actor, operation, "confirm:" + proposal_id, req_hash, started, "confirm")
                        return {"ok": True, "replayed": True, "result": json.loads(stored[0]) if stored else {}, "idempotency_key": "confirm:" + proposal_id}
                    if status != "pending":
                        raise ProposalError(f"This proposal is {status}; make a new one.")
                    if now.isoformat(timespec="seconds") > expires_at:
                        connection.execute("UPDATE write_proposals SET status='expired', params_json=NULL, resolved_at=? WHERE id=?",
                                           (now.isoformat(timespec="seconds"), proposal_id))
                        connection.execute("COMMIT")
                        raise ProposalError("This proposal expired; make a new one.")
                    if not valid_token:
                        attempts += 1
                        locked = attempts >= MAX_CONFIRM_ATTEMPTS
                        connection.execute("UPDATE write_proposals SET attempts=?, status=?, params_json=CASE WHEN ? THEN NULL ELSE params_json END WHERE id=?",
                                           (attempts, "locked" if locked else "pending", locked, proposal_id))
                        connection.execute("COMMIT")
                        raise ProposalError("Wrong confirmation token." + (" Proposal locked." if locked else ""))
                    connection.execute("ROLLBACK")
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
            except sqlite3.OperationalError as error:
                if self._is_busy(error):
                    raise BusyError("The database is busy; try again in a moment.")
                raise
            finally:
                connection.close()
            stored = json.loads(params_json)
            guard = stored.pop("_guard", None)
            clean = validate(operation.schema, stored)
            return self._transact(operation, clean, "confirm:" + proposal_id, actor, started, phase="confirm", proposal_id=proposal_id, guard=guard)
        except Exception as error:
            self._audit_failure(actor.name, operation_name, "confirm", error, started=started)
            raise
