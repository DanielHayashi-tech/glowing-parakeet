"""Training journal: the athlete's own words about a workout, saved against the Garmin activity.

Write operations (through the secure write framework): add, correct, delete (propose then confirm).
Read function: get_notes, used by the read-only MCP tool get_training_notes.

Principles
- The athlete's words are stored verbatim and never edited. A correction is a new revision that keeps its own words.
- The structured fields are the assistant's interpretation of those words, validated here, optional, and revisable.
  Nothing is inferred from Garmin data and nothing is invented to fill a gap.
- A note belongs to a Garmin activity (garmin_activity_id) or, for something not about one run, to a calendar day.
- No speech-to-text here: the text arrives already typed or dictated by the client.
"""

import json
import re
import secrets
import sqlite3
from datetime import date, timedelta

from .errors import ValidationError
from .writer import Operation

SCOPE = "journal:write"
TABLES = ("journal_notes", "journal_note_revisions")
MAX_TEXT = 4000
UID_PATTERN = r"n_[0-9a-f]{8}"
EARLIEST_DATE = "2020-01-01"
FELT = ["great", "good", "okay", "poor", "bad"]
FUELING = ["well_fueled", "underfueled", "overfueled", "gi_trouble"]
TEXT_LIST = {"type": "array", "items": {"type": "string", "min_length": 1, "max_length": 200, "sensitive": True}, "max_items": 8}

STRUCTURE_FIELDS = {
    "rpe": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Rate of perceived exertion, 1 (very easy) to 10 (maximal). Only if the athlete said or clearly implied it."},
    "felt": {"type": "enum", "values": FELT, "description": "Overall perceived performance"},
    "fatigue": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Fatigue level, 1 fresh to 10 exhausted"},
    "soreness": {"type": "array", "items": {"type": "string", "min_length": 1, "max_length": 40, "sensitive": True}, "max_items": 10,
                 "description": "Body areas that were sore, in the athlete's terms"},
    "weather": {"type": "string", "max_length": 200, "sensitive": True, "description": "Weather or wind comments"},
    "terrain": {"type": "string", "max_length": 200, "sensitive": True, "description": "Terrain or route comments (hills, trail, track)"},
    "fueling": {"type": "string", "max_length": 300, "sensitive": True, "description": "What the athlete said about food, drink or fuel"},
    "fueling_assessment": {"type": "enum", "values": FUELING, "description": "The athlete's own verdict on fueling, only if stated"},
    "recovery": {"type": "string", "max_length": 200, "sensitive": True, "description": "Recovery or how the body feels afterwards"},
    "highlights": dict(TEXT_LIST, description="What went well, short phrases"),
    "struggles": dict(TEXT_LIST, description="What was hard, short phrases"),
    "segments": {"type": "array", "max_items": 8, "description": "Parts of the run described separately, in miles from the start",
                 "items": {"type": "object", "required": ["from_mile", "to_mile"], "fields": {
                     "from_mile": {"type": "number", "minimum": 0, "maximum": 200},
                     "to_mile": {"type": "number", "minimum": 0, "maximum": 200},
                     "felt": {"type": "enum", "values": FELT},
                     "note": {"type": "string", "max_length": 200, "sensitive": True}}}},
    "confidence": {"type": "enum", "values": ["low", "medium", "high"], "description": "How sure the assistant is that these fields match what the athlete meant"},
}
STRUCTURE = {"type": "object", "fields": STRUCTURE_FIELDS,
             "description": "Optional interpretation of the athlete's words. Only include fields the words support; leave the rest out."}
TEXT = {"type": "string", "min_length": 1, "max_length": MAX_TEXT, "sensitive": True}

ADD_SCHEMA = {"fields": {
    "text": dict(TEXT, description="The athlete's own words, exactly as said or typed. Not a summary, not corrected."),
    "garmin_activity_id": {"type": "integer", "minimum": 1, "description": "From get_training_context or get_workout_details. Omit only for a note that is not about one run."},
    "activity_date": {"type": "date", "description": "The local date you believe that activity is on. Used to catch a wrong activity ID."},
    "note_date": {"type": "date", "description": "For a note not about one run: the day it is about."},
    "structured": STRUCTURE}, "required": ["text"]}

CORRECT_SCHEMA = {"fields": {
    "note_id": {"type": "string", "pattern": UID_PATTERN, "description": "The note_id returned when the note was saved or by get_training_notes"},
    "text": dict(TEXT, description="The athlete's own words for this correction or addition, verbatim"),
    "structured": dict(STRUCTURE, description="Only the fields that change. They replace the same fields in the note."),
    "clear_fields": {"type": "array", "items": {"type": "enum", "values": list(STRUCTURE_FIELDS)}, "max_items": 12,
                     "description": "Fields to remove because the athlete retracted them"},
    "expected_revision": {"type": "integer", "minimum": 1, "description": "The revision you last saw; a mismatch means the note changed meanwhile"}},
    "required": ["note_id", "text"]}

DELETE_SCHEMA = {"fields": {"note_id": {"type": "string", "pattern": UID_PATTERN}}, "required": ["note_id"]}


# ---------- helpers ----------

def _athlete_id(connection):
    row = connection.execute("SELECT id FROM athletes ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise ValidationError("No athlete is set up yet.")
    return row[0]


def _activity(connection, garmin_id):
    row = connection.execute(
        "SELECT garmin_activity_id, COALESCE(local_date, substr(started_at_utc, 1, 10)) AS d, activity_name, activity_type, distance_m "
        "FROM activities WHERE garmin_activity_id = ?", (garmin_id,)).fetchone()
    if row is None:
        raise ValidationError(f"No activity with Garmin ID {garmin_id} is in Corre Cortes. Use a garmin_activity_id from get_training_context.")
    return {"garmin_activity_id": row[0], "local_date": row[1], "name": row[2], "type": row[3],
            "miles": round(row[4] / 1609.344, 2) if row[4] else None}


def _check_segments(structured, activity):
    for segment in structured.get("segments", []):
        if segment["to_mile"] <= segment["from_mile"]:
            raise ValidationError("Each segment's to_mile must be after its from_mile.")
        if activity and activity["miles"] and segment["to_mile"] > activity["miles"] + 1:
            raise ValidationError(f"A segment runs to mile {segment['to_mile']}, but this run was {activity['miles']} miles. Check the activity or the distances.")


def _load(connection, note_uid):
    row = connection.execute(
        "SELECT id, note_uid, garmin_activity_id, note_date, original_text, structured_json, revision, deleted_at "
        "FROM journal_notes WHERE note_uid = ?", (note_uid,)).fetchone()
    if row is None:
        raise ValidationError(f"No note {note_uid}. Use get_training_notes to find the note_id.")
    return {"id": row[0], "uid": row[1], "garmin_activity_id": row[2], "date": row[3], "text": row[4],
            "structured": json.loads(row[5]), "revision": row[6], "deleted_at": row[7]}


def _new_uid(connection):
    for _ in range(8):
        uid = "n_" + secrets.token_hex(4)
        if connection.execute("SELECT 1 FROM journal_notes WHERE note_uid = ?", (uid,)).fetchone() is None:
            return uid
    raise RuntimeError("could not allocate a note id")


def _dump(structured):
    return json.dumps(structured, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# ---------- write operations ----------

def _require_words(text):
    if not text.strip():
        raise ValidationError("text must contain the athlete's words, not only spaces.")


def add_note(connection, params, context):
    _require_words(params["text"])
    athlete = _athlete_id(connection)
    structured = params.get("structured", {})
    garmin_id, note_date = params.get("garmin_activity_id"), params.get("note_date")
    if (garmin_id is None) == (note_date is None):
        raise ValidationError("Give either garmin_activity_id (a note about one run) or note_date (a note about a day), not both and not neither.")
    activity = None
    if garmin_id is not None:
        activity = _activity(connection, garmin_id)
        if params.get("activity_date") and params["activity_date"] != activity["local_date"]:
            raise ValidationError(f"Garmin activity {garmin_id} is on {activity['local_date']} ({activity['name'] or activity['type']}), not {params['activity_date']}. "
                                  f"Check which run the athlete means.")
        note_date = activity["local_date"]
    else:
        if not EARLIEST_DATE <= note_date <= (context.now.astimezone().date() + timedelta(days=1)).isoformat():
            raise ValidationError("note_date must not be in the future.")
        if params.get("activity_date"):
            raise ValidationError("activity_date only goes with garmin_activity_id.")
    _check_segments(structured, activity)

    existing = connection.execute(
        "SELECT note_uid, revision FROM journal_notes WHERE deleted_at IS NULL AND original_text = ? AND note_date = ? "
        "AND garmin_activity_id IS ?", (params["text"], note_date, garmin_id)).fetchone()
    if existing:  # the same words about the same run or day already saved, whatever idempotency key was used
        return {"note_id": existing[0], "revision": existing[1], "duplicate": True, "garmin_activity_id": garmin_id, "date": note_date,
                "message": "These exact words are already saved for this run or day; nothing new was added."}

    uid = _new_uid(connection)
    now = context.now.isoformat(timespec="seconds")
    cursor = connection.execute(
        "INSERT INTO journal_notes(note_uid, athlete_id, garmin_activity_id, note_date, original_text, structured_json, revision, created_at, updated_at, created_by) "
        "VALUES (?,?,?,?,?,?,1,?,?,?)", (uid, athlete, garmin_id, note_date, params["text"], _dump(structured), now, now, context.actor.name))
    connection.execute(
        "INSERT INTO journal_note_revisions(note_id, revision, kind, supplied_text, structured_before, structured_after, created_at, actor) "
        "VALUES (?,1,'create',?,NULL,?,?,?)", (cursor.lastrowid, params["text"], _dump(structured), now, context.actor.name))
    return {"note_id": uid, "revision": 1, "duplicate": False, "garmin_activity_id": garmin_id, "date": note_date,
            "activity": activity, "structured": structured}


def correct_note(connection, params, context):
    _require_words(params["text"])
    note = _load(connection, params["note_id"])
    if note["deleted_at"]:
        raise ValidationError("That note was deleted. Add a new note instead.")
    if params.get("expected_revision") not in (None, note["revision"]):
        raise ValidationError(f"The note is now at revision {note['revision']}, not {params['expected_revision']}. Read it again with get_training_notes first.")
    changes, clear = params.get("structured", {}), params.get("clear_fields", [])
    clash = set(changes) & set(clear)
    if clash:
        raise ValidationError(f"Cannot both set and clear: {', '.join(sorted(clash))}")
    merged = {k: v for k, v in note["structured"].items() if k not in clear}
    merged.update(changes)
    activity = _activity(connection, note["garmin_activity_id"]) if note["garmin_activity_id"] else None
    _check_segments(merged, activity)

    last = connection.execute("SELECT supplied_text, structured_after FROM journal_note_revisions WHERE note_id = ? ORDER BY revision DESC LIMIT 1",
                              (note["id"],)).fetchone()
    if last and last[0] == params["text"] and last[1] == _dump(merged):
        return {"note_id": note["uid"], "revision": note["revision"], "duplicate": True, "message": "This correction is already recorded; nothing changed."}
    revision = note["revision"] + 1
    now = context.now.isoformat(timespec="seconds")
    connection.execute(
        "INSERT INTO journal_note_revisions(note_id, revision, kind, supplied_text, structured_before, structured_after, created_at, actor) "
        "VALUES (?,?, 'correct', ?,?,?,?,?)", (note["id"], revision, params["text"], _dump(note["structured"]), _dump(merged), now, context.actor.name))
    connection.execute("UPDATE journal_notes SET structured_json = ?, revision = ?, updated_at = ? WHERE id = ?", (_dump(merged), revision, now, note["id"]))
    return {"note_id": note["uid"], "revision": revision, "duplicate": False, "structured": merged}


def delete_preview(connection, params):
    note = _load(connection, params["note_id"])
    if note["deleted_at"]:
        raise ValidationError("That note is already deleted.")
    return {"note_id": note["uid"], "date": note["date"], "garmin_activity_id": note["garmin_activity_id"], "revision": note["revision"],
            "starts_with": note["text"][:120], "effect": "The note will be hidden from the journal. It stays in the database, marked deleted."}


def delete_note(connection, params, context):
    note = _load(connection, params["note_id"])
    if note["deleted_at"]:
        return {"note_id": note["uid"], "deleted": True, "already": True}
    now = context.now.isoformat(timespec="seconds")
    revision = note["revision"] + 1
    connection.execute(
        "INSERT INTO journal_note_revisions(note_id, revision, kind, supplied_text, structured_before, structured_after, created_at, actor) "
        "VALUES (?,?, 'delete', NULL, ?, NULL, ?, ?)", (note["id"], revision, _dump(note["structured"]), now, context.actor.name))
    connection.execute("UPDATE journal_notes SET deleted_at = ?, revision = ?, updated_at = ? WHERE id = ?", (now, revision, now, note["id"]))
    return {"note_id": note["uid"], "deleted": True, "already": False}


OPERATIONS = [
    Operation("journal.add_note", SCOPE, ADD_SCHEMA, add_note, TABLES, tool_name="add_training_note",
              description="Save the athlete's own words about a workout (or a day) in the training journal, verbatim, with an optional "
                          "structured interpretation. Find the run first with get_training_context; if more than one run could match, ask. "
                          "Repeating the same words for the same run is safe and adds nothing."),
    Operation("journal.correct_note", SCOPE, CORRECT_SCHEMA, correct_note, TABLES, tool_name="correct_training_note",
              description="Record a correction or addition to an existing note, in the athlete's words, and update only the structured fields that "
                          "changed. The original words are kept. Use this instead of adding a second note when the athlete is fixing or extending what they just said."),
    Operation("journal.delete_note", SCOPE, DELETE_SCHEMA, delete_note, TABLES, high_impact=True, preview=delete_preview, tool_name="delete_training_note",
              description="Remove a note from the journal (it is hidden, not erased)."),
]


# ---------- read ----------

READ_ARGUMENTS = {"note_id", "garmin_activity_id", "note_date", "since_date", "until_date", "query", "limit"}
DEFAULT_LIMIT, MAX_LIMIT = 20, 50
FULL_TEXT_UP_TO, SHORT_TEXT = 5, 600


def tables_exist(connection):
    names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE name IN ('journal_notes','journal_note_revisions')")}
    return names == set(TABLES)


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def get_notes(connection, arguments):
    """Notes newest first, with their corrections. Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - READ_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    limit = arguments.get("limit", DEFAULT_LIMIT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
    for name in ("since_date", "until_date", "note_date"):
        if name in arguments:
            try:
                date.fromisoformat(arguments[name])
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be a date like 2026-12-07")
    query = arguments.get("query")
    if query is not None and (not isinstance(query, str) or not 1 <= len(query.strip()) <= 100):
        raise ValueError("query must be 1 to 100 characters")
    if "garmin_activity_id" in arguments and (isinstance(arguments["garmin_activity_id"], bool) or not isinstance(arguments["garmin_activity_id"], int)):
        raise ValueError("garmin_activity_id must be an integer")
    if "note_id" in arguments and not re.fullmatch(UID_PATTERN, str(arguments["note_id"])):
        raise ValueError("note_id looks like n_1a2b3c4d")

    if not tables_exist(connection):
        return {"count": 0, "notes": [], "note": "The journal has not been set up yet."}
    where, args = ["n.deleted_at IS NULL"], []
    for column, key in (("n.note_uid", "note_id"), ("n.garmin_activity_id", "garmin_activity_id"), ("n.note_date", "note_date")):
        if key in arguments:
            where.append(f"{column} = ?")
            args.append(arguments[key])
    if "since_date" in arguments:
        where.append("n.note_date >= ?")
        args.append(arguments["since_date"])
    if "until_date" in arguments:
        where.append("n.note_date <= ?")
        args.append(arguments["until_date"])
    if query:
        pattern = _like(query.strip())
        where.append("(n.original_text LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM journal_note_revisions r WHERE r.note_id = n.id "
                     "AND r.kind = 'correct' AND r.supplied_text LIKE ? ESCAPE '\\'))")
        args += [pattern, pattern]
    rows = connection.execute(
        f"SELECT n.id, n.note_uid, n.garmin_activity_id, n.note_date, n.original_text, n.structured_json, n.revision, n.created_at, n.updated_at, "
        f"a.activity_name, a.garmin_type_key, a.distance_m FROM journal_notes n "
        f"LEFT JOIN activities a ON a.garmin_activity_id = n.garmin_activity_id "
        f"WHERE {' AND '.join(where)} ORDER BY n.note_date DESC, n.id DESC LIMIT ?", args + [limit]).fetchall()
    short = len(rows) > FULL_TEXT_UP_TO
    notes = []
    for row in rows:
        text = row[4]
        entry = {"note_id": row[1], "date": row[3], "garmin_activity_id": row[2], "revision": row[6], "saved_at": row[7], "updated_at": row[8],
                 "original_text": text[:SHORT_TEXT] if short else text, "structured": json.loads(row[5])}
        if short and len(text) > SHORT_TEXT:
            entry["text_truncated"] = True
        if row[2]:
            entry["activity"] = {"name": row[9], "type": row[10], "miles": round(row[11] / 1609.344, 2) if row[11] else None}
        entry["corrections"] = [{"revision": r[0], "at": r[1], "text": r[2]} for r in connection.execute(
            "SELECT revision, created_at, supplied_text FROM journal_note_revisions WHERE note_id = ? AND kind = 'correct' ORDER BY revision", (row[0],))]
        notes.append(entry)
    result = {"count": len(notes), "notes": notes,
              "reading_guide": "original_text is the athlete's own words. structured is an interpretation that may be incomplete. Corrections are later words from the athlete; "
                               "the latest correction wins where it conflicts. Quote the athlete's words rather than rephrasing them as facts."}
    if len(notes) == limit:
        result["note"] = "There may be more notes; narrow the dates or search."
    if short:
        result.setdefault("note", "")
        result["note"] = (result["note"] + " Long texts are shortened; ask for one note_id to read it in full.").strip()
    return result


def summary_for_context(connection, today, days=28):
    """Tiny block for get_training_context: whether notes exist, never their text."""
    if not tables_exist(connection):
        return {"available": False}
    since = (today - timedelta(days=days)).isoformat()
    count, latest = connection.execute("SELECT COUNT(*), MAX(note_date) FROM journal_notes WHERE deleted_at IS NULL AND note_date >= ?", (since,)).fetchone()
    return {"available": True, "notes_last_28_days": count, "latest_note_date": latest, "read_with": "get_training_notes"}
