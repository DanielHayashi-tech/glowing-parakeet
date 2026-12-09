#!/usr/bin/env python
"""Throwaway MCP server for one question: can this ChatGPT account call a WRITE tool?

Not production. It touches only its own scratch database (temp/write_probe/probe.db) and never opens
data_hub.db. Delete this file and the scratch folder when the feasibility test is finished.

Safety layers, in order:
  1. Writes are refused unless the file temp/write_probe/ARMED exists (the operator arms it for a test).
  2. Creating a record needs a request_key, so a retried call cannot duplicate it.
  3. Deleting is two-step: the first call returns a one-time token, the second call must send it.
  4. Every call, allowed or refused, is written to an audit table.

It reuses the protocol code in mcp_server.py (stdio JSON-RPC) and swaps in its own tools.
"""

import hashlib
import json
import secrets
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mcp_server  # noqa: E402  (protocol handling only; its data tools are replaced below)

SCRATCH = ROOT / "temp" / "write_probe"
DB_FILE = SCRATCH / "probe.db"
ARMED_FILE = SCRATCH / "ARMED"
MAX_LABEL = 80

SCHEMA = """
CREATE TABLE IF NOT EXISTS probe_records (
    id INTEGER PRIMARY KEY, label TEXT NOT NULL, request_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL, deleted_at TEXT);
CREATE TABLE IF NOT EXISTS probe_tokens (token TEXT PRIMARY KEY, record_id INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS probe_audit (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, tool TEXT NOT NULL, args_hash TEXT NOT NULL,
    outcome TEXT NOT NULL, detail TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    SCRATCH.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_FILE)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    return connection


def audit(connection, tool, arguments, outcome, detail=None):
    digest = hashlib.sha256(json.dumps(arguments or {}, sort_keys=True).encode()).hexdigest()[:16]
    connection.execute("INSERT INTO probe_audit(at, tool, args_hash, outcome, detail) VALUES (?,?,?,?,?)",
                       (now(), tool, digest, outcome, detail))
    connection.commit()


def check_arguments(arguments, allowed):
    arguments = arguments or {}
    unknown = set(arguments) - set(allowed)
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    return arguments


def require_armed(connection, tool, arguments):
    if not ARMED_FILE.exists():
        audit(connection, tool, arguments, "refused", "not armed")
        raise ValueError("Write probe is not armed. The operator must arm it first; nothing was changed.")


def call_status(arguments):
    check_arguments(arguments, [])
    connection = connect()
    try:
        audit(connection, "probe_status", arguments, "ok")
        rows = connection.execute("SELECT id, label, created_at FROM probe_records WHERE deleted_at IS NULL ORDER BY id").fetchall()
        return {"armed": ARMED_FILE.exists(), "live_records": [dict(r) for r in rows],
                "audit_rows": connection.execute("SELECT COUNT(*) FROM probe_audit").fetchone()[0]}
    finally:
        connection.close()


def call_create(arguments):
    arguments = check_arguments(arguments, ["label", "request_key"])
    label, key = arguments.get("label"), arguments.get("request_key")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= MAX_LABEL:
        raise ValueError(f"label must be 1 to {MAX_LABEL} characters")
    if not isinstance(key, str) or not 6 <= len(key) <= 64:
        raise ValueError("request_key must be 6 to 64 characters; reuse the same key when retrying")
    connection = connect()
    try:
        require_armed(connection, "probe_create_record", arguments)
        existing = connection.execute("SELECT id, label FROM probe_records WHERE request_key = ?", (key,)).fetchone()
        if existing:
            audit(connection, "probe_create_record", arguments, "duplicate_ignored", f"id {existing['id']}")
            return {"created": False, "reason": "request_key already used", "record_id": existing["id"], "label": existing["label"]}
        cursor = connection.execute("INSERT INTO probe_records(label, request_key, created_at) VALUES (?,?,?)",
                                    (label.strip(), key, now()))
        connection.commit()
        audit(connection, "probe_create_record", arguments, "created", f"id {cursor.lastrowid}")
        return {"created": True, "record_id": cursor.lastrowid, "label": label.strip()}
    finally:
        connection.close()


def call_delete(arguments):
    arguments = check_arguments(arguments, ["record_id", "confirm_token"])
    record_id, token = arguments.get("record_id"), arguments.get("confirm_token")
    if isinstance(record_id, bool) or not isinstance(record_id, int) or record_id < 1:
        raise ValueError("record_id must be a positive integer")
    connection = connect()
    try:
        require_armed(connection, "probe_delete_record", arguments)
        record = connection.execute("SELECT id, label FROM probe_records WHERE id = ? AND deleted_at IS NULL", (record_id,)).fetchone()
        if not record:
            audit(connection, "probe_delete_record", arguments, "not_found")
            raise ValueError(f"No live probe record {record_id}")
        if token is None:
            new_token = secrets.token_hex(4)
            connection.execute("INSERT INTO probe_tokens(token, record_id, created_at) VALUES (?,?,?)", (new_token, record_id, now()))
            connection.commit()
            audit(connection, "probe_delete_record", arguments, "proposed", f"id {record_id}")
            return {"deleted": False, "needs_confirmation": True, "record": dict(record), "confirm_token": new_token,
                    "next": "Ask the user to confirm, then call again with this confirm_token."}
        good = connection.execute("SELECT 1 FROM probe_tokens WHERE token = ? AND record_id = ?", (token, record_id)).fetchone()
        if not good:
            audit(connection, "probe_delete_record", arguments, "bad_token")
            raise ValueError("confirm_token is wrong for this record; request a new one by omitting it")
        connection.execute("UPDATE probe_records SET deleted_at = ? WHERE id = ?", (now(), record_id))
        connection.execute("DELETE FROM probe_tokens WHERE token = ?", (token,))
        connection.commit()
        audit(connection, "probe_delete_record", arguments, "deleted", f"id {record_id}")
        return {"deleted": True, "record_id": record_id}
    finally:
        connection.close()


def tool(name, title, description, properties, required, annotations):
    return {"name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": required, "additionalProperties": False},
            "annotations": annotations}


TOOL_LIST = [
    tool("probe_status", "Probe status", "Read-only. Shows whether the write probe is armed and lists live test records. Test data only.",
         {}, [], {"readOnlyHint": True, "openWorldHint": False}),
    tool("probe_create_record", "Create test record",
         "WRITE test. Creates one throwaway record in a scratch database (not training data). Needs a request_key; reuse it on retry.",
         {"label": {"type": "string", "description": "Short test label"},
          "request_key": {"type": "string", "description": "Unique key, 6 to 64 characters; same key means same record"}},
         ["label", "request_key"], {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}),
    tool("probe_delete_record", "Delete test record",
         "DESTRUCTIVE test. Two steps: call with record_id only to get a confirm_token, ask the user, then call again with the token.",
         {"record_id": {"type": "integer", "minimum": 1}, "confirm_token": {"type": "string"}},
         ["record_id"], {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}),
]

mcp_server.SERVER_NAME = "corre-cortes-write-probe"
mcp_server.INSTRUCTIONS = "Throwaway write-capability test. Touches only scratch test data, never training data."
mcp_server.TOOLS = {"probe_status": call_status, "probe_create_record": call_create, "probe_delete_record": call_delete}
mcp_server.TOOL_LIST = TOOL_LIST

if __name__ == "__main__":
    mcp_server.serve_stdio()
