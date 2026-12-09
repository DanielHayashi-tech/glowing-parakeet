#!/usr/bin/env python
"""A minimal, read-only MCP server for Corre Cortes. One tool: get_training_context.

    python mcp_server.py              # stdio (for MCP Inspector and local clients)
    python mcp_server.py --http 8765  # Streamable HTTP on http://127.0.0.1:8765/mcp

Local only. The HTTP mode binds to 127.0.0.1 and there is deliberately no option to change that;
exposing it (a tunnel, a public URL) is a separate decision that needs authentication first.
The database is opened read-only, so nothing here can change your data.

Standard library only. It speaks the small part of MCP that a tools-only server needs:
initialize, ping, tools/list and tools/call, over stdio or Streamable HTTP (JSON responses).
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

os.chdir(Path(__file__).resolve().parent)

import training_context as context  # noqa: E402
import workout_structure  # noqa: E402
from services import compare, journal, matching, nutrition, plan, strength, usda  # noqa: E402
from services.mcp_adapter import build_tools  # noqa: E402
from services.writer import WriteService  # noqa: E402

SERVER_NAME = "corre-cortes"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOLS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]
DB_PATH = os.environ.get("CORRE_DB_PATH", "data_hub.db")  # the environment override exists for tests and rehearsals
WRITE_AUTH_PATH = os.environ.get("CORRE_WRITE_AUTH") or None  # default: ~/.config/corre-cortes/write-auth.json
TRANSPORT = "mcp-stdio"  # who is calling, for write permissions; serve_http sets a different, ungranted name
MAX_BODY_BYTES = 64 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

# The first 512 characters matter most to the client's model.
INSTRUCTIONS = (
    "Read-only training data from the athlete's Garmin watch (Corre Cortes). Call get_training_context "
    "before recommending any workout; check freshness.stale and never invent values listed as missing. "
    "For how a run was executed call get_workout_details. Athlete comments: add_training_note / get_training_notes. "
    "The saved plan (PRESCRIBED, not done): get_training_week. Plan vs what was done: get_planned_vs_actual. Gym history: get_strength_history."
)

TOOL = {
    "name": "get_training_context",
    "title": "Get training context",
    "description": (
        "Use this before recommending or reviewing any run or workout. Returns the athlete's recent training from "
        "Garmin: 7, 14 and 28 day training load, weekly mileage (Monday to Sunday), the longest run of each recent "
        "week, recovery (sleep, HRV, resting heart rate, body battery, stress with 7 and 28 day trends and simple flags), "
        "strength sessions, recent activities, and when Garmin data last synced. Read-only. Always check "
        "freshness.stale and the missing list; null means unknown, not zero. Workout summaries here are aggregates "
        "only: for the individual repetitions, recoveries, laps or heart rate of a run, call get_workout_details."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "recent_activities": {
                "type": "integer",
                "minimum": 1,
                "maximum": context.MAX_RECENT,
                "default": context.DEFAULT_RECENT,
                "description": "How many of the most recent activities to include.",
            }
        },
        "additionalProperties": False,
    },
    "outputSchema": {
        "type": "object",
        "required": ["as_of", "units", "freshness", "training_load", "weekly_mileage", "recent_long_runs",
                     "quality_sessions", "recovery", "recent_strength_sessions", "recent_activities", "missing"],
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}


TOOL_DETAILS = {
    "name": "get_workout_details",
    "title": "Get workout details",
    "description": (
        "Use this whenever you need per-repetition detail for one run, or the summary in get_training_context is not "
        "enough: each repetition with its time, pace, heart rate and the recovery that follows (structure.repetitions), "
        "every lap with role and heart rate (laps), mile splits, and Garmin's own workout plan when the run came "
        "from a structured workout. Pass the garmin_activity_id from get_training_context. Read-only. Structure with source "
        "'garmin' is Garmin's definition; source 'inferred' was worked out from lap patterns and can be wrong. "
        "Check flags, distance_check and missing; null means unknown, not zero."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "activity_id": {"type": "integer", "minimum": 1, "description": "The Garmin activity ID (garmin_activity_id)."}
        },
        "required": ["activity_id"],
        "additionalProperties": False,
    },
    "outputSchema": {"type": "object", "required": ["activity", "structure", "laps", "distance_check", "missing"]},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}


TOOL_NOTES = {
    "name": "get_training_notes",
    "title": "Get training notes",
    "description": (
        "Read the athlete's own journal notes: what they said about how workouts felt, fueling, weather, soreness and recovery, "
        "saved against Garmin activities. Use it before reviewing a workout or the week, and to answer 'what did I say about...'. "
        "Filter by garmin_activity_id, note_date, a date range, or a text query; newest first. original_text is the athlete's "
        "own words; structured is an interpretation that can be incomplete; later corrections win. Read-only. Quote the "
        "athlete rather than turning their words into facts."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "garmin_activity_id": {"type": "integer", "minimum": 1},
            "note_id": {"type": "string", "pattern": journal.UID_PATTERN},
            "note_date": {"type": "string", "format": "date"},
            "since_date": {"type": "string", "format": "date"},
            "until_date": {"type": "string", "format": "date"},
            "query": {"type": "string", "minLength": 1, "maxLength": 100, "description": "Words to look for in the notes."},
            "limit": {"type": "integer", "minimum": 1, "maximum": journal.MAX_LIMIT, "default": journal.DEFAULT_LIMIT},
        },
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}


TOOL_RESOLVE_FOOD = {
    "name": "resolve_food",
    "title": "Find a food or recipe",
    "description": (
        "Look up foods before logging a meal. Searches the athlete's saved foods and saved recipes (such as 'classic breakfast') and, when a query is given, "
        "USDA FoodData Central. With no arguments it lists saved recipes and foods. With fdc_id it returns one USDA food in full, including household portions "
        "(for example '1 large' egg) and any saved label food that overrides it; call this before using a USDA food in log_meal or save_recipe. "
        "Prefer saved foods and recipes. Values are per 100 g or ml. Read-only for the athlete's data."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 100, "description": "Food words, e.g. 'medjool dates' or 'coconut water'"},
            "fdc_id": {"type": "integer", "minimum": 1, "description": "A USDA FoodData Central ID from an earlier search"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 8},
        },
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
}

TOOL_NUTRITION_DAY = {
    "name": "get_nutrition_day",
    "title": "Get a day's meals and totals",
    "description": (
        "The meals the athlete logged for a date (or up to 31 days with until_date) with calories, protein, carbs and fat per meal and per day. "
        "Totals say whether they are verified, estimated or incomplete; a null value is unknown, never zero. original_text is the athlete's own words; "
        "later corrections win. Use it to answer what they ate and before making fueling comments. Read-only."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"date": {"type": "string", "format": "date"}, "until_date": {"type": "string", "format": "date"}},
        "required": ["date"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}


TOOL_TRAINING_WEEK = {
    "name": "get_training_week",
    "title": "Get the saved training plan for a week",
    "description": (
        "The athlete's saved training plan: the prescribed runs, strength, mobility, cross-training and rest sessions for the Monday-to-Sunday week containing a date "
        "(default today). Use it for 'what am I training tomorrow?' (pass tomorrow's date) and before planning or changing any week. The requested day comes back in full "
        "(run blocks, strength exercises with sets, weights and RPE); other days are one-line summaries; use get_planned_workout for any single session. "
        "This is the plan, not what happened: planned is not completed, 'proposed' is an unconfirmed draft, and a week with no plan saved must be reported as such, never "
        "reconstructed from memory. coordination_facts show where heavy lower-body lifting sits next to runs. Read-only."
    ),
    "inputSchema": {"type": "object", "properties": {"date": {"type": "string", "format": "date", "description": "Any date in the week; defaults to today (the server knows today's date)."}}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}

TOOL_PLANNED_WORKOUT = {
    "name": "get_planned_workout",
    "title": "Get one planned workout",
    "description": "One planned session in full: description, purpose, targets, the structured run blocks or strength exercises, status, and its revision history. Read-only.",
    "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string", "pattern": plan.UID_SESSION}}, "required": ["session_id"], "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}

TOOL_PLANNED_VS_ACTUAL = {
    "name": "get_planned_vs_actual",
    "title": "Compare a planned session with what was done",
    "description": (
        "Put a planned session (session_id) or every session on a day (date, default today) beside the evidence: the linked Garmin activity (distance, duration, pace, heart rate, "
        "and repetition-by-repetition results only when Garmin's labels or a clear lap pattern support them) or the recorded gym sets. With no link yet it lists conservative "
        "candidate activities and says whether one clearly fits; never link without the athlete confirming. declared_status is what the athlete said; evidence is what the data "
        "shows; no evidence yet is not the same as missed. Differences are facts for you to interpret. Pass week for the whole week (planned vs actual miles, gym totals, "
        "recovery facts) or weeks for a multi-week trend. Read-only."
    ),
    "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string", "pattern": plan.UID_SESSION},
                                                     "date": {"type": "string", "format": "date", "description": "A day, to see all its sessions; defaults to today."},
                                                     "week": {"type": "string", "format": "date", "description": "Any date in a week: that week's execution summary (planned vs Garmin miles counted once, gym sets, declared status, evidence, unaccounted sessions, recovery facts)."},
                                                     "weeks": {"type": "integer", "minimum": 1, "maximum": 12, "description": "Last N weeks of running, lifting and recovery facts, oldest first. Works without a plan."}},
                    "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}

TOOL_STRENGTH_HISTORY = {
    "name": "get_strength_history",
    "title": "Get gym history",
    "description": (
        "Gym sets the athlete actually reported (never the prescription): pass date for what was done that day ('what did I squat last Tuesday?'), exercise for one lift over time "
        "(last performed, sessions, weekly sets, calculated load, personal records with explicit definitions), or neither for a summary of the last weeks with lifting and running "
        "frequency by week. Volume is calculated and estimated one-rep max is an estimate; both are labelled. An empty result means nothing was reported. Read-only."
    ),
    "inputSchema": {"type": "object", "properties": {
        "date": {"type": "string", "format": "date"}, "exercise": {"type": "string", "description": "Exercise name, e.g. back squat"},
        "exercise_id": {"type": "string", "pattern": plan.UID_EXERCISE}, "since_date": {"type": "string", "format": "date"}, "until_date": {"type": "string", "format": "date"},
        "weeks": {"type": "integer", "minimum": 1, "maximum": 52, "description": "How many weeks back (default 8)"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
        "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}


# ---------- the tools ----------

def local_now():
    """(UTC now, the Mac's current local date, a label for its time zone)."""
    now = datetime.now(timezone.utc)
    here = now.astimezone()
    label = f"{here.tzname()} (UTC{here.strftime('%z')[:3]}:{here.strftime('%z')[3:]})"
    return now, here.date(), label


def call_get_training_context(arguments):
    arguments = arguments or {}
    unknown = set(arguments) - {"recent_activities"}
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    limit = arguments.get("recent_activities", context.DEFAULT_RECENT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= context.MAX_RECENT:
        raise ValueError(f"recent_activities must be an integer from 1 to {context.MAX_RECENT}")
    now, today, label = local_now()
    connection = context.open_read_only(DB_PATH)
    try:
        result = context.build_context(connection, now, today, context.load_status(), limit, label, context.load_backup_summary(now))
        summary = compare.coaching_summary(connection, today)
        if summary is not None:
            result["training_plan"] = summary
        return result
    finally:
        connection.close()


def call_get_workout_details(arguments):
    arguments = arguments or {}
    unknown = set(arguments) - {"activity_id"}
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    activity_id = arguments.get("activity_id")
    if isinstance(activity_id, bool) or not isinstance(activity_id, int) or activity_id < 1:
        raise ValueError("activity_id must be a positive integer: use a garmin_activity_id from get_training_context")
    connection = context.open_read_only(DB_PATH)
    try:
        details = workout_structure.build_details(connection, activity_id, context.activity_summary)
    finally:
        connection.close()
    if details is None:
        raise ValueError(f"No activity with Garmin ID {activity_id} is in Corre Cortes. Use a garmin_activity_id from get_training_context.")
    return details


def call_get_training_notes(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return journal.get_notes(connection, arguments)
    finally:
        connection.close()


def call_resolve_food(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return nutrition.resolve(connection, arguments, usda.UsdaClient())
    finally:
        connection.close()


def call_get_training_week(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return compare.annotate_week(connection, plan.get_week(connection, arguments, local_now()[1]))
    finally:
        connection.close()


def call_get_planned_vs_actual(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return compare.get_planned_vs_actual(connection, arguments, local_now()[1])
    finally:
        connection.close()


def call_get_strength_history(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return strength.get_history(connection, arguments, local_now()[1])
    finally:
        connection.close()


def call_get_planned_workout(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return plan.get_session(connection, arguments)
    finally:
        connection.close()


def call_get_nutrition_day(arguments):
    connection = context.open_read_only(DB_PATH)
    try:
        return nutrition.get_day(connection, arguments)
    finally:
        connection.close()


OPERATIONS = journal.OPERATIONS + nutrition.OPERATIONS + plan.OPERATIONS + matching.OPERATIONS + strength.OPERATIONS


class _CurrentService:
    """A write service for the database path in force at call time (tests point DB_PATH elsewhere)."""

    def __getattr__(self, name):
        return getattr(WriteService(os.path.abspath(DB_PATH), WRITE_AUTH_PATH, OPERATIONS), name)


# Write tools are always listed so the ChatGPT connector sees a stable tool list; each call fails closed with a
# clear message unless writes are switched on and this channel has been granted the journal scope.
WRITE_TOOL_LIST, WRITE_TOOLS = build_tools(_CurrentService(), OPERATIONS, transport=lambda: TRANSPORT)

TOOLS = {"get_training_context": call_get_training_context, "get_workout_details": call_get_workout_details,
         "get_training_notes": call_get_training_notes, "resolve_food": call_resolve_food,
         "get_nutrition_day": call_get_nutrition_day, "get_training_week": call_get_training_week,
         "get_planned_workout": call_get_planned_workout, "get_planned_vs_actual": call_get_planned_vs_actual,
         "get_strength_history": call_get_strength_history, **WRITE_TOOLS}
TOOL_LIST = [TOOL, TOOL_DETAILS, TOOL_NOTES, TOOL_RESOLVE_FOOD, TOOL_NUTRITION_DAY, TOOL_TRAINING_WEEK, TOOL_PLANNED_WORKOUT, TOOL_PLANNED_VS_ACTUAL, TOOL_STRENGTH_HISTORY, *WRITE_TOOL_LIST]


# ---------- JSON-RPC / MCP ----------

def error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_message(message):
    """One JSON-RPC message in, response out. Returns None for notifications (nothing to send)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid request")
    method, request_id, params = message["method"], message.get("id"), message.get("params") or {}
    is_notification = "id" not in message

    if is_notification:
        return None  # notifications/initialized, notifications/cancelled, ...
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[-1]
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "Corre Cortes", "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOL_LIST}}
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return error(request_id, -32602, f"Unknown tool: {name}")
        try:
            data = TOOLS[name](params.get("arguments"))
        except ValueError as problem:
            # Bad arguments come back as a tool error so the model can correct itself.
            return {"jsonrpc": "2.0", "id": request_id, "result": {"isError": True, "content": [{"type": "text", "text": str(problem)}]}}
        except Exception as problem:  # the database or status file is unavailable, for example
            print(f"tool failed: {type(problem).__name__}: {problem}", file=sys.stderr)
            return {"jsonrpc": "2.0", "id": request_id, "result": {"isError": True, "content": [{"type": "text", "text": "The training data is temporarily unavailable."}]}}
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "content": [{"type": "text", "text": json.dumps(data, separators=(",", ":"))}],
            "structuredContent": data,
            "isError": False,
        }}
    return error(request_id, -32601, f"Method not found: {method}")


def handle_payload(payload):
    """A parsed JSON body: a single message or a batch. Returns the response body, or None."""
    if isinstance(payload, list):
        responses = [r for r in (handle_message(m) for m in payload) if r is not None]
        return responses or None
    return handle_message(payload)


# ---------- stdio ----------

def serve_stdio(stdin=sys.stdin, stdout=sys.stdout):
    """Newline-delimited JSON-RPC. Only protocol messages go to stdout; logs go to stderr."""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            response = handle_payload(json.loads(line))
        except json.JSONDecodeError:
            response = error(None, -32700, "Parse error")
        if response is not None:
            stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            stdout.flush()


# ---------- Streamable HTTP (loopback only) ----------

def host_allowed(host_header):
    value = host_header or ""
    host = value.rsplit(":", 1)[0] if ":" in value and not value.endswith("]") else value
    return host in LOOPBACK_HOSTS


def origin_allowed(origin):
    """Browsers send Origin; refuse any that is not this machine (DNS-rebinding protection)."""
    if not origin:
        return True
    return (urlparse(origin).hostname or "") in LOOPBACK_HOSTS


class Handler(BaseHTTPRequestHandler):
    server_version = "corre-cortes-mcp"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # never log request bodies or headers
        print(f"{self.address_string()} {format % args}", file=sys.stderr)

    def _send(self, status, body=None, extra=None):
        data = b"" if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        if status >= 400:
            # The request body may be unread; do not let leftover bytes be parsed as the next request.
            self.send_header("Connection", "close")
            self.close_connection = True
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if not host_allowed(self.headers.get("Host")) or not origin_allowed(self.headers.get("Origin")):
            return self._send(403, error(None, -32600, "Forbidden origin"))
        if urlparse(self.path).path != "/mcp":
            return self._send(404, error(None, -32600, "Not found"))
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY_BYTES:
            return self._send(413 if length > MAX_BODY_BYTES else 400, error(None, -32600, "Invalid body size"))
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, error(None, -32700, "Parse error"))
        response = handle_payload(payload)
        if response is None:
            return self._send(202)  # notification accepted, nothing to return
        self._send(200, response)

    def _method_not_allowed(self):
        self._send(405, error(None, -32600, "This server only accepts POST /mcp"), {"Allow": "POST"})

    do_GET = do_DELETE = do_PUT = _method_not_allowed


def make_http_server(port):
    # 127.0.0.1 is hard-coded on purpose: reaching this from another machine is a later, explicit step.
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--http", type=int, metavar="PORT", help="Serve Streamable HTTP on 127.0.0.1:PORT/mcp instead of stdio.")
    args = parser.parse_args()
    if args.http is not None:
        global TRANSPORT
        TRANSPORT = "mcp-http-local"  # loopback HTTP has no authentication, so it is never granted write scopes
        server = make_http_server(args.http)
        print(f"Corre Cortes MCP (local only): http://127.0.0.1:{server.server_address[1]}/mcp  (Ctrl+C to stop)", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    serve_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())
