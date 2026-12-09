"""Audit log with redaction. Rows are append-only (database triggers refuse UPDATE and DELETE).

What is stored: who, which operation, outcome, an error code, the idempotency key, a hash of the request and the
parameters with anything sensitive replaced by its length and a short hash. Never stored: bearer tokens, confirm tokens,
credentials, or the text of fields an operation marks `sensitive`.
"""

import hashlib
import json
import re
from datetime import datetime, timezone

SECRET_NAME = re.compile(r"token|secret|password|passwd|authorization|api[_-]?key|credential|cookie", re.I)
MAX_STRING = 200
MAX_ITEMS = 20


def fingerprint(value):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return f"[redacted len={len(text)} sha={hashlib.sha256(text.encode()).hexdigest()[:8]}]"


def _redact(value, name, spec):
    if SECRET_NAME.search(name):
        return "[redacted]"
    if spec.get("sensitive"):
        return fingerprint(value)
    if isinstance(value, dict):
        fields = spec.get("fields", {})
        return {k: _redact(v, str(k), fields.get(k, {})) for k, v in value.items()}
    if isinstance(value, list):
        shown = [_redact(v, name, spec.get("items", {})) for v in value[:MAX_ITEMS]]
        return shown + ([f"... {len(value) - MAX_ITEMS} more"] if len(value) > MAX_ITEMS else [])
    if isinstance(value, str) and len(value) > MAX_STRING:
        return value[:MAX_STRING] + f"... [{len(value)} chars]"
    return value


def redact(params, schema=None):
    """A copy of the parameters that is safe to store."""
    fields = schema["fields"] if schema else {}
    return {str(k): _redact(v, str(k), fields.get(k, {})) for k, v in params.items()} if isinstance(params, dict) else "[not an object]"


def request_hash(operation, params):
    canonical = json.dumps({"operation": operation, "params": params}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def now_iso(clock=None):
    return (clock() if clock else datetime.now(timezone.utc)).isoformat(timespec="seconds")


def record(connection, *, at, actor, operation, phase, outcome, error_code=None, idempotency_key=None,
           req_hash=None, params=None, schema=None, summary=None, duration_ms=None):
    connection.execute(
        "INSERT INTO write_audit(at, actor, operation, phase, outcome, error_code, idempotency_key, request_hash,"
        " params_redacted, result_summary, duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (at, actor, operation, phase, outcome, error_code, idempotency_key, req_hash,
         None if params is None else json.dumps(redact(params, schema)), summary, duration_ms),
    )
