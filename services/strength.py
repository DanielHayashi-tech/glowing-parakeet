"""Gym sessions as actually done: sets the athlete reports, stored one by one, compared with the plan and queryable as history.

Principles
- Only what was reported is stored. A planned set is never marked done because the athlete said they finished a workout; an exercise missing from
  the report is "not reported", not "skipped". Anything not given is NULL, never zero (zero reps is a real, reportable thing).
- A gym session may belong to a planned session or stand alone, so history works for training that was never planned.
- A correction revises the same record (before and after kept); it never makes a second workout.
- Calculations (volume, estimated one-rep max) are labelled as calculated or estimated. Nothing here recommends a weight or a progression.
"""

import json
import re
from datetime import date, timedelta

import training_context as context
from . import plan, schema
from .errors import ValidationError
from .writer import Operation

SCOPE = "training_actuals:write"
TABLES = ("training_strength_logs", "training_strength_entries", "training_strength_sets", "training_strength_log_revisions")
UID_LOG = r"g_[0-9a-f]{8}"
SET_FIELDS_SQL = ("set_no", "kind", "reps", "duration_s", "weight_value", "weight_unit", "per_hand", "per_side", "rpe", "rir", "note")
WEIGHT_TOLERANCE = 0.01
MAX_ENTRIES = 25
MAX_SETS_PER_ENTRY = 40

SET_FIELDS = {
    "kind": {"type": "enum", "values": ["warmup", "working"], "description": "Default working"},
    "repeat": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Identical sets: repeat 3 with reps 6 stores three separate sets"},
    "reps": {"type": "integer", "minimum": 0, "maximum": 200, "description": "Leave out if the athlete did not say; 0 means a real attempt with no completed rep"},
    "duration_s": {"type": "integer", "minimum": 1, "maximum": 3600, "description": "For holds such as planks"},
    "weight_value": {"type": "number", "minimum": 0, "maximum": 2000, "description": "Per hand when per_hand is true"},
    "weight_unit": {"type": "enum", "values": ["lb", "kg", "bodyweight"], "description": "Ask the athlete if a weight is given without a unit"},
    "per_hand": {"type": "boolean", "description": "The weight is in each hand (dumbbells)"},
    "per_side": {"type": "boolean", "description": "The reps are for each leg or arm"},
    "rpe": {"type": "number", "minimum": 1, "maximum": 10},
    "rir": {"type": "number", "minimum": 0, "maximum": 10},
    "note": {"type": "string", "min_length": 1, "max_length": 200}}
SET = {"type": "object", "fields": SET_FIELDS}
# Dictation shortcuts that are standard in the gym. Kept tiny and explicit: anything not here is matched by name or asked about, never guessed.
ABBREVIATIONS = {"rdl": "romanian deadlift", "bss": "bulgarian split squat", "ohp": "overhead press", "db": "dumbbell", "bb": "barbell"}
EXERCISE_IDENTITY = {
    "name": {"type": "string", "min_length": 1, "max_length": 80, "description": "The exercise as the athlete named it; matched to the library by name"},
    "exercise_id": {"type": "string", "pattern": plan.UID_EXERCISE, "description": "An existing exercise's id, if you have it"},
    "category": plan.EXERCISE["fields"]["category"],
    "muscle_groups": plan.EXERCISE["fields"]["muscle_groups"],
    "unilateral": plan.EXERCISE["fields"]["unilateral"],
    "new_exercise": {"type": "boolean", "description": "Set true only when the athlete confirms this is a different movement from the similar library exercises you were shown"}}
ENTRY = {"type": "object", "required": ["name"], "fields": dict(EXERCISE_IDENTITY, **{
    "outcome": {"type": "enum", "values": ["performed", "skipped"], "description": "skipped only when the athlete says they did not do it"},
    "superset_group": {"type": "string", "pattern": "[A-Z]", "description": "Exercises sharing a letter were a superset"},
    "note": {"type": "string", "min_length": 1, "max_length": 200},
    "sets": {"type": "array", "max_items": MAX_SETS_PER_ENTRY, "items": SET, "description": "Each set reported, in the order done, warmups included"}})}
TEXT = {"type": "string", "min_length": 1, "max_length": 1500, "sensitive": True}
EDIT = {"type": "object", "required": ["action"], "fields": dict(EXERCISE_IDENTITY, **{
    "action": {"type": "enum", "values": ["update", "delete", "add", "skip"], "description": "update or delete one set (by set_no), add a set, or mark the exercise skipped"},
    "set_no": {"type": "integer", "minimum": 1, "maximum": MAX_SETS_PER_ENTRY, "description": "The set's number within that exercise, as shown in the record"},
    "set": SET,
    "clear": {"type": "array", "max_items": 8, "items": {"type": "enum", "values": ["reps", "duration_s", "weight_value", "weight_unit", "rpe", "rir", "note"]},
              "description": "Fields to remove from the set because they are not actually known"}})}

RECORD_SCHEMA = {"max_bytes": 48 * 1024, "fields": {
    "session_id": {"type": "string", "pattern": plan.UID_SESSION, "description": "The planned strength session this was, if there is one"},
    "log_date": {"type": "date", "description": "The day it was done. Defaults to the planned session's date; required if there is no session."},
    "time": plan.TIME,
    "unplanned": {"type": "boolean", "description": "Set true only when the athlete confirms this gym session was not any of the planned sessions on that day"},
    "entries": {"type": "array", "min_items": 1, "max_items": MAX_ENTRIES, "items": ENTRY},
    "notes": {"type": "string", "min_length": 1, "max_length": 500, "description": "Anything the athlete said about the session as a whole"},
    "text": dict(TEXT, description="The athlete's own words describing the session, verbatim")}, "required": ["entries", "text"]}

CORRECT_SCHEMA = {"max_bytes": 48 * 1024, "fields": {
    "log_id": {"type": "string", "pattern": UID_LOG},
    "edits": {"type": "array", "min_items": 1, "max_items": 40, "items": EDIT, "description": "Targeted changes. Use these for 'my last squat set was five, not six'."},
    "entries": {"type": "array", "min_items": 1, "max_items": MAX_ENTRIES, "items": ENTRY, "description": "Replace the whole record instead of editing sets. Not together with edits."},
    "log_date": {"type": "date"},
    "time": plan.TIME,
    "notes": {"type": "string", "min_length": 1, "max_length": 500},
    "remove": {"type": "boolean", "description": "The session was recorded by mistake: remove it from history (kept as a revision)"},
    "reason": {"type": "string", "min_length": 1, "max_length": 300},
    "expected_revision": {"type": "integer", "minimum": 1},
    "text": dict(TEXT, description="The athlete's own words for the correction, verbatim")}, "required": ["log_id", "text"]}


# ---------- exercise identity ----------

def canonical(name):
    """A comparison form of an exercise name: lowercase words, standard abbreviations spelled out, plurals singular ('RDLs' = 'romanian deadlift')."""
    words = []
    for word in re.sub(r"[^a-z0-9]+", " ", name.lower()).split():
        if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        words.extend(ABBREVIATIONS.get(word, word).split())
    return " ".join(words)


def _library(connection):
    return [{"exercise_id": r[0], "name": r[1], "category": r[2], "key": canonical(r[1])} for r in connection.execute("SELECT exercise_uid, name, category FROM training_exercises ORDER BY id")]


def _related(library, query_key):
    """Library exercises whose name contains, or is contained in, the query ('squat' is in 'back squat' and 'goblet squat'). Different movements never match each other."""
    words = set(query_key.split())
    return [e for e in library if e["key"] != query_key and e["key"].split() and (set(e["key"].split()) <= words or words <= set(e["key"].split()))]


def resolve_exercise(connection, item, context_, where):
    """The library exercise an entry means. Exact (after normalising) names resolve; a vague name that could be several movements is a question, not a guess."""
    if item.get("exercise_id"):
        return plan._exercise(connection, item, context_, where)
    key = canonical(item["name"])
    library = _library(connection)
    for exercise in library:
        if exercise["key"] == key:
            return plan._exercise(connection, dict(item, exercise_id=exercise["exercise_id"]), context_, where)
    related = _related(library, key)
    if related and not item.get("new_exercise"):
        options = "; ".join(f"{e['name']} ({e['exercise_id']})" for e in related[:6])
        raise ValidationError(f"{where}: '{item['name']}' is not in the exercise library, but it could mean: {options}. Ask the athlete which one, then give that exercise_id; "
                              f"set new_exercise true only if it is a different movement.")
    return plan._exercise(connection, item, context_, where)


# ---------- validation ----------

def _check_set(item, where):
    if all(item.get(k) is None for k in ("reps", "duration_s", "weight_value")):
        raise ValidationError(f"{where}: give at least reps, duration_s or weight_value; an empty set says nothing.")
    unit, value = item.get("weight_unit"), item.get("weight_value")
    if value is not None and unit in (None, "bodyweight"):
        raise ValidationError(f"{where}: a weight needs weight_unit lb or kg; ask the athlete which.")
    if unit in ("lb", "kg") and value is None:
        raise ValidationError(f"{where}: weight_unit {unit} needs weight_value.")
    if item.get("per_hand") and unit not in ("lb", "kg"):
        raise ValidationError(f"{where}: per_hand only applies to a weight in lb or kg.")
    return item


def _expand(sets, where):
    out = []
    for index, raw in enumerate(sets, 1):
        _check_set(raw, f"{where}, set group {index}")
        base = {k: raw.get(k) for k in SET_FIELDS if k != "repeat"}
        base["kind"] = base.get("kind") or "working"
        base["per_hand"], base["per_side"] = bool(base.get("per_hand")), bool(base.get("per_side"))
        out.extend(dict(base) for _ in range(raw.get("repeat", 1)))
    if len(out) > MAX_SETS_PER_ENTRY:
        raise ValidationError(f"{where}: more than {MAX_SETS_PER_ENTRY} sets.")
    return out


def _numbered(sets):
    return [dict(s, set_no=n) for n, s in enumerate(sets, 1)]


def _entries(connection, items, context_):
    """Reported entries -> canonical entries with resolved exercise identity and numbered, expanded sets."""
    entries, seen, groups = [], set(), {}
    for index, item in enumerate(items, 1):
        where = f"exercise {index} ({item['name']})"
        identity = resolve_exercise(connection, item, context_, where)
        if identity["exercise_id"] in seen:
            raise ValidationError(f"{where}: {identity['name']} appears twice; put all its sets in one entry.")
        seen.add(identity["exercise_id"])
        outcome = item.get("outcome", "performed")
        sets = _expand(item.get("sets", []), where)
        if outcome == "skipped" and sets:
            raise ValidationError(f"{where}: marked skipped but sets were given. Either it was done or it was not.")
        if outcome == "performed" and not sets:
            raise ValidationError(f"{where}: no sets were given. Give the sets that were done, or set outcome skipped if the athlete did not do it.")
        entry = {"exercise_id": identity["exercise_id"], "name": identity["name"], "category": identity["category"], "outcome": outcome,
                 "superset_group": item.get("superset_group"), "note": item.get("note"), "sets": _numbered(sets)}
        if item.get("superset_group"):
            groups.setdefault(item["superset_group"], []).append(identity["name"])
        entries.append(entry)
    for letter, names in groups.items():
        if len(names) < 2:
            raise ValidationError(f"Superset {letter} has only {names[0]}; a superset needs at least two exercises.")
    return entries


# ---------- storage ----------

def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _signature(entries):
    """What makes two workouts the same, ignoring how the numbers were typed (50 and 50.0) or which optional keys were present."""
    number = lambda v: None if v is None else float(v)
    return [(e["exercise_id"], e["outcome"], [(s["kind"], s.get("reps"), s.get("duration_s"), number(s.get("weight_value")), s.get("weight_unit"),
                                               bool(s.get("per_hand")), bool(s.get("per_side")), number(s.get("rpe")), number(s.get("rir"))) for s in e["sets"]]) for e in entries]


def _write_entries(connection, log_id, entries):
    for position, entry in enumerate(entries, 1):
        row = connection.execute("SELECT id FROM training_exercises WHERE exercise_uid = ?", (entry["exercise_id"],)).fetchone()
        cursor = connection.execute("INSERT INTO training_strength_entries(log_id, exercise_id, position, outcome, superset_group, note) VALUES (?,?,?,?,?,?)",
                                    (log_id, row[0], position, entry["outcome"], entry.get("superset_group"), entry.get("note")))
        for s in entry["sets"]:
            connection.execute("INSERT INTO training_strength_sets(entry_id, set_no, kind, reps, duration_s, weight_value, weight_unit, per_hand, per_side, rpe, rir, note) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               (cursor.lastrowid, s["set_no"], s["kind"], s.get("reps"), s.get("duration_s"), s.get("weight_value"), s.get("weight_unit"),
                                int(bool(s.get("per_hand"))), int(bool(s.get("per_side"))), s.get("rpe"), s.get("rir"), s.get("note")))


def _clear_entries(connection, log_id):
    connection.execute("DELETE FROM training_strength_sets WHERE entry_id IN (SELECT id FROM training_strength_entries WHERE log_id = ?)", (log_id,))
    connection.execute("DELETE FROM training_strength_entries WHERE log_id = ?", (log_id,))


def _rows(connection, sql, args=()):
    cursor = connection.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, r)) for r in cursor.fetchall()]


def _load_log(connection, uid):
    rows = _rows(connection, "SELECT l.id, l.log_uid, l.session_id, s.session_uid, l.log_date, l.time_local, l.notes, l.revision, l.deleted_at, l.created_at, l.updated_at "
                             "FROM training_strength_logs l LEFT JOIN training_sessions s ON s.id = l.session_id WHERE l.log_uid = ?", (uid,))
    if not rows:
        raise ValidationError(f"No gym session {uid}. Use get_strength_history to find it.")
    return rows[0]


def _state(connection, log):
    """The canonical record, rebuilt from the tables (they are the single source of truth)."""
    entries = []
    for entry in _rows(connection, "SELECT e.id, x.exercise_uid, x.name, x.category, e.outcome, e.superset_group, e.note FROM training_strength_entries e "
                                   "JOIN training_exercises x ON x.id = e.exercise_id WHERE e.log_id = ? ORDER BY e.position", (log["id"],)):
        sets = []
        for s in _rows(connection, f"SELECT {', '.join(SET_FIELDS_SQL)} FROM training_strength_sets WHERE entry_id = ? ORDER BY set_no", (entry["id"],)):
            s["per_hand"], s["per_side"] = bool(s["per_hand"]), bool(s["per_side"])
            sets.append(s)
        entries.append({"exercise_id": entry["exercise_uid"], "name": entry["name"], "category": entry["category"], "outcome": entry["outcome"],
                        "superset_group": entry["superset_group"], "note": entry["note"], "sets": sets})
    return {"log_date": log["log_date"], "time": log["time_local"], "notes": log["notes"], "session_id": log["session_uid"], "entries": entries}


def _revision(connection, log_id, revision, kind, reason, text, before, after, context_):
    connection.execute("INSERT INTO training_strength_log_revisions(log_id, revision, kind, reason, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,?,?,?,?,?,?,?)",
                       (log_id, revision, kind, reason, text, None if before is None else _dump(before), None if after is None else _dump(after),
                        context_.now.isoformat(timespec="seconds"), context_.actor.name))


def _require_tables(connection):
    if not schema.actuals_present(connection):
        raise ValidationError("Training actuals are not set up yet. The owner must run: python -m services.actuals_admin migrate")


# ---------- operations ----------

def record_session(connection, params, context_):
    _require_tables(connection)
    session = None
    if params.get("session_id"):
        session = plan._load(connection, params["session_id"])
        if session["deleted_at"]:
            raise ValidationError("That session was replaced or removed. Use get_training_week to find the current one.")
        if session["category"] not in ("strength", "mobility"):
            raise ValidationError(f"That planned session is a {session['category'].replace('_', ' ')} session; gym sets are recorded against a strength session.")
        existing = connection.execute("SELECT log_uid FROM training_strength_logs WHERE session_id = ? AND deleted_at IS NULL", (session["id"],)).fetchone()
        if existing:
            raise ValidationError(f"That session already has a recorded gym session ({existing[0]}). Use correct_strength_session to change it; a second record would duplicate the workout.")
    log_date = params.get("log_date") or (session["session_date"] if session else None)
    if not log_date:
        raise ValidationError("log_date is required when the gym session is not for a planned session.")
    plan._check_date(log_date, context_, "log_date")
    if session is None and not params.get("unplanned"):
        waiting = _rows(connection, "SELECT session_uid, title FROM training_sessions s WHERE session_date = ? AND category IN ('strength','mobility') AND deleted_at IS NULL "
                                    "AND NOT EXISTS (SELECT 1 FROM training_strength_logs l WHERE l.session_id = s.id AND l.deleted_at IS NULL) ORDER BY id", (log_date,))
        if waiting:
            options = "; ".join(f"{w['title']} ({w['session_uid']})" for w in waiting)
            raise ValidationError(f"A planned gym session is waiting on {log_date}: {options}. Ask the athlete whether this was that session; if so pass its session_id. "
                                  f"Pass unplanned true only if they say it was a different workout.")
    entries = _entries(connection, params["entries"], context_)
    if session is None:
        for same_day in _rows(connection, "SELECT id, log_uid, log_date, time_local, notes, revision, session_id, NULL AS session_uid FROM training_strength_logs WHERE log_date = ? AND session_id IS NULL AND deleted_at IS NULL", (log_date,)):
            if _signature(_state(connection, same_day)["entries"]) == _signature(entries):
                raise ValidationError(f"An identical gym session is already recorded for {log_date} ({same_day['log_uid']}), so this looks like a repeat. "
                                      f"Use correct_strength_session to change it; if this really is a second, separate workout, change at least one set or say so in notes.")
    athlete = plan._athlete_id(connection)
    uid = plan._uid(connection, "g_", "training_strength_logs", "log_uid")
    now = context_.now.isoformat(timespec="seconds")
    cursor = connection.execute("INSERT INTO training_strength_logs(log_uid, athlete_id, session_id, log_date, time_local, notes, revision, created_at, updated_at, created_by) VALUES (?,?,?,?,?,?,1,?,?,?)",
                                (uid, athlete, session["id"] if session else None, log_date, params.get("time"), params.get("notes"), now, now, context_.actor.name))
    _write_entries(connection, cursor.lastrowid, entries)
    state = {"log_date": log_date, "time": params.get("time"), "notes": params.get("notes"), "session_id": session["uid"] if session else None, "entries": entries}
    _revision(connection, cursor.lastrowid, 1, "create", "recorded", params.get("text"), None, state, context_)
    out = {"log_id": uid, "revision": 1, "log_date": log_date, "session_id": session["uid"] if session else None, "entries": [_entry_brief(e) for e in entries]}
    if session:
        out["compared_with_plan"] = strength_comparison(session, state)
    return out


def _find_entry(entries, edit):
    key = canonical(edit["name"]) if edit.get("name") else None
    for entry in entries:
        if (edit.get("exercise_id") and entry["exercise_id"] == edit["exercise_id"]) or (key and canonical(entry["name"]) == key):
            return entry
    return None


def _apply_edits(connection, state, edits, context_):
    entries = json.loads(_dump(state["entries"]))
    for index, edit in enumerate(edits, 1):
        where = f"edit {index}"
        if not edit.get("name") and not edit.get("exercise_id"):
            raise ValidationError(f"{where}: say which exercise (name).")
        entry = _find_entry(entries, edit)
        action = edit["action"]
        if entry is None:
            if action != "add":
                raise ValidationError(f"{where}: this record has no {edit.get('name') or edit.get('exercise_id')}. Use add to put a new exercise in it.")
            identity = resolve_exercise(connection, dict(edit, name=edit.get("name") or "exercise"), context_, where)
            entry = {"exercise_id": identity["exercise_id"], "name": identity["name"], "category": identity["category"], "outcome": "performed",
                     "superset_group": None, "note": None, "sets": []}
            entries.append(entry)
        if action == "skip":
            entry["outcome"], entry["sets"] = "skipped", []
            continue
        if action == "add":
            if not edit.get("set"):
                raise ValidationError(f"{where}: add needs a set.")
            added = _expand([edit["set"]], where)
            entry["outcome"] = "performed"
            entry["sets"] = _numbered([{k: v for k, v in s.items() if k != "set_no"} for s in entry["sets"]] + added)
            continue
        number = edit.get("set_no")
        if number is None or not 1 <= number <= len(entry["sets"]):
            raise ValidationError(f"{where}: {entry['name']} has {len(entry['sets'])} recorded sets; set_no {number} does not exist.")
        if action == "delete":
            del entry["sets"][number - 1]
            if not entry["sets"]:
                raise ValidationError(f"{where}: that was the only set of {entry['name']}. Mark the exercise skipped instead, or remove the session.")
            entry["sets"] = _numbered([{k: v for k, v in s.items() if k != "set_no"} for s in entry["sets"]])
            continue
        target = entry["sets"][number - 1]
        changes = {k: v for k, v in (edit.get("set") or {}).items() if k != "repeat"}
        for field in edit.get("clear", []):
            target[field] = None
        if not changes and not edit.get("clear"):
            raise ValidationError(f"{where}: update needs set values or clear.")
        target.update(changes)
        _check_set(target, f"{where} ({entry['name']} set {number})")
        if target.get("weight_unit") == "bodyweight" and target.get("weight_value") is not None:
            raise ValidationError(f"{where}: bodyweight has no weight_value.")
    return entries


def correct_session(connection, params, context_):
    _require_tables(connection)
    log = _load_log(connection, params["log_id"])
    if log["deleted_at"]:
        raise ValidationError("That gym session was removed. Use get_strength_history to find the current record.")
    if params.get("expected_revision") not in (None, log["revision"]):
        raise ValidationError(f"The record is now at revision {log['revision']}, not {params['expected_revision']}. Read it again with get_strength_history first.")
    if params.get("edits") and params.get("entries"):
        raise ValidationError("Give edits or entries, not both.")
    before = _state(connection, log)
    now = context_.now.isoformat(timespec="seconds")
    if params.get("remove"):
        if any(k in params for k in ("edits", "entries", "log_date", "time", "notes")):
            raise ValidationError("remove cannot be combined with other changes.")
        revision = log["revision"] + 1
        connection.execute("UPDATE training_strength_logs SET deleted_at = ?, revision = ?, updated_at = ? WHERE id = ?", (now, revision, now, log["id"]))
        _revision(connection, log["id"], revision, "remove", params.get("reason"), params.get("text"), before, None, context_)
        return {"log_id": log["log_uid"], "revision": revision, "removed": True}
    after = json.loads(_dump(before))
    if params.get("entries"):
        after["entries"] = _entries(connection, params["entries"], context_)
    if params.get("edits"):
        after["entries"] = _apply_edits(connection, before, params["edits"], context_)
    for key, field in (("log_date", "log_date"), ("time", "time"), ("notes", "notes")):
        if key in params:
            after[field] = params[key]
    if after["log_date"] != before["log_date"]:
        plan._check_date(after["log_date"], context_, "log_date")
    after["entries"] = _renumber(after["entries"])
    if _dump(after) == _dump(before):
        return {"log_id": log["log_uid"], "revision": log["revision"], "duplicate": True, "message": "Nothing changed; the record already matches."}
    revision = log["revision"] + 1
    _clear_entries(connection, log["id"])
    _write_entries(connection, log["id"], after["entries"])
    connection.execute("UPDATE training_strength_logs SET log_date = ?, time_local = ?, notes = ?, revision = ?, updated_at = ? WHERE id = ?",
                       (after["log_date"], after["time"], after["notes"], revision, now, log["id"]))
    _revision(connection, log["id"], revision, "correct", params.get("reason"), params.get("text"), before, after, context_)
    out = {"log_id": log["log_uid"], "revision": revision, "duplicate": False, "changes": _diff(before, after), "entries": [_entry_brief(e) for e in after["entries"]]}
    if log["session_uid"]:
        out["compared_with_plan"] = strength_comparison(plan._load(connection, log["session_uid"]), after)
    return out


def _renumber(entries):
    for entry in entries:
        entry["sets"] = _numbered([{k: v for k, v in s.items() if k != "set_no"} for s in entry["sets"]])
    return entries


def _diff(before, after):
    changes = []
    old = {e["exercise_id"]: e for e in before["entries"]}
    for entry in after["entries"]:
        was = old.get(entry["exercise_id"])
        if was is None:
            changes.append(f"added {entry['name']}")
        elif was["outcome"] != entry["outcome"]:
            changes.append(f"{entry['name']}: {was['outcome']} -> {entry['outcome']}")
        elif was["sets"] != entry["sets"]:
            for number in range(1, max(len(was["sets"]), len(entry["sets"])) + 1):
                a = was["sets"][number - 1] if number <= len(was["sets"]) else None
                b = entry["sets"][number - 1] if number <= len(entry["sets"]) else None
                if a != b:
                    changes.append(f"{entry['name']} set {number}: {set_text(a) if a else 'none'} -> {set_text(b) if b else 'removed'}")
    for gone in set(old) - {e["exercise_id"] for e in after["entries"]}:
        changes.append(f"removed {old[gone]['name']}")
    for key in ("log_date", "time", "notes"):
        if before[key] != after[key]:
            changes.append(f"{key}: {before[key]} -> {after[key]}")
    return changes


OPERATIONS = [
    Operation("strength.record_session", SCOPE, RECORD_SCHEMA, record_session, TABLES + ("training_exercises",), tool_name="record_strength_session",
              description="Record the gym sets the athlete says they did, one set at a time (reps, weight and unit, per hand, RPE or RIR, warmup or working, supersets, skipped exercises), "
                          "against a planned strength session (session_id) or on its own (log_date). Store only what was said; leave out what was not (never guess a weight, unit or rep count; "
                          "ask). Do not copy the prescription in as if done: an exercise they did not mention is simply not reported. One record per planned session: later changes go through "
                          "correct_strength_session."),
    Operation("strength.correct_session", SCOPE, CORRECT_SCHEMA, correct_session, TABLES + ("training_exercises",), tool_name="correct_strength_session",
              description="Correct an existing recorded gym session without creating a second one: edit, delete or add a single set (edits), replace the whole record (entries), change its date or "
                          "notes, or remove it if it was recorded by mistake. Every change keeps a revision with the athlete's words."),
]


# ---------- display helpers ----------

def _num(value):
    return f"{value:g}"


def set_text(s):
    reps = f"{s['reps']}" if s.get("reps") is not None else f"{s['duration_s']}s" if s.get("duration_s") is not None else "reps not reported"
    text = reps + ("/side" if s.get("per_side") else "")
    if s.get("weight_unit") == "bodyweight":
        text += " @ bodyweight"
    elif s.get("weight_value") is not None:
        text += f" @ {_num(s['weight_value'])} {s['weight_unit']}" + ("/hand" if s.get("per_hand") else "")
    if s.get("rpe") is not None:
        text += f" RPE {_num(s['rpe'])}"
    if s.get("rir") is not None:
        text += f" {_num(s['rir'])} RIR"
    return text


def _same_load(a, b):
    return all(a.get(k) == b.get(k) for k in ("reps", "duration_s", "weight_value", "weight_unit", "per_hand", "per_side", "kind", "rpe", "rir"))


def sets_summary(sets):
    """'warmup 2x5 @ 135 lb; 3x6 @ 275 lb' - consecutive identical sets collapsed."""
    parts, index = [], 0
    while index < len(sets):
        run = 1
        while index + run < len(sets) and _same_load(sets[index], sets[index + run]):
            run += 1
        text = f"{run}x{set_text(sets[index])}" if run > 1 else set_text(sets[index])
        parts.append(("warmup " if sets[index]["kind"] == "warmup" else "") + text)
        index += run
    return "; ".join(parts)


def _entry_brief(entry):
    return {"exercise_id": entry["exercise_id"], "name": entry["name"], "outcome": entry["outcome"],
            "summary": "skipped" if entry["outcome"] == "skipped" else sets_summary(entry["sets"]),
            "sets": [dict(s) for s in entry["sets"]]}


# ---------- planned versus actual ----------

def _planned_sets(exercise):
    out = []
    for group in exercise["work"]:
        out.extend(dict(group) for _ in range(group["sets"]))
    return out


def _compare_set(number, want, got):
    facts = []
    if got.get("reps") is None and got.get("duration_s") is None:
        facts.append({"set": number, "field": "reps", "planned": _planned_reps(want), "actual": "not reported"})
    elif want.get("duration_s") is not None and got.get("duration_s") is not None:
        if got["duration_s"] != want["duration_s"]:
            facts.append({"set": number, "field": "duration_s", "planned": want["duration_s"], "actual": got["duration_s"]})
    elif got.get("reps") is not None and (want.get("reps") is not None or want.get("reps_low") is not None):
        low = want["reps"] if want.get("reps") is not None else want["reps_low"]
        high = want["reps"] if want.get("reps") is not None else want["reps_high"]
        if not low <= got["reps"] <= high:
            facts.append({"set": number, "field": "reps", "planned": _planned_reps(want), "actual": got["reps"]})
    if want.get("weight_unit") is not None:
        same_basis = got.get("weight_unit") == want["weight_unit"] and bool(got.get("per_hand")) == bool(want.get("per_hand"))
        if got.get("weight_value") is None and want.get("weight_value") is not None and got.get("weight_unit") != "bodyweight":
            facts.append({"set": number, "field": "weight", "planned": _weight(want), "actual": "not reported"})
        elif want.get("weight_value") is not None and got.get("weight_value") is not None:
            if not same_basis:
                facts.append({"set": number, "field": "weight", "planned": _weight(want), "actual": _weight(got), "note": "unit or per-hand basis differs, so not compared"})
            elif abs(got["weight_value"] - want["weight_value"]) > WEIGHT_TOLERANCE:
                facts.append({"set": number, "field": "weight", "planned": _weight(want), "actual": _weight(got)})
    return facts


def _planned_reps(want):
    return want["reps"] if want.get("reps") is not None else f"{want['reps_low']}-{want['reps_high']}" if want.get("reps_low") is not None else f"{want['duration_s']}s"


def _weight(s):
    return "bodyweight" if s.get("weight_unit") == "bodyweight" else f"{_num(s['weight_value'])} {s['weight_unit']}" + ("/hand" if s.get("per_hand") else "")


def strength_comparison(session, state):
    """Prescription versus the reported sets, exercise by exercise. Never treats an unreported exercise as done or skipped."""
    actual = {e["exercise_id"]: e for e in state["entries"]}
    exercises, planned_ids = [], set()
    for exercise in session["structure"].get("exercises", []):
        planned_ids.add(exercise["exercise_id"])
        want = _planned_sets(exercise)
        entry = actual.get(exercise["exercise_id"])
        row = {"exercise": exercise["name"], "exercise_id": exercise["exercise_id"], "planned_working_sets": len(want),
               "planned": plan.describe("strength", {"exercises": [exercise]})}
        if entry is None:
            row.update(status="not_reported", note="The athlete did not report this exercise. That is not the same as skipping it.")
        elif entry["outcome"] == "skipped":
            row.update(status="skipped")
        else:
            got = [s for s in entry["sets"] if s["kind"] == "working"]
            facts = []
            for number, (w, g) in enumerate(zip(want, got), 1):
                facts.extend(_compare_set(number, w, g))
            row.update(actual_working_sets=len(got), actual=sets_summary(entry["sets"]))
            if len(got) < len(want):
                row["missing_sets"] = len(want) - len(got)
            if len(got) > len(want):
                row["extra_sets"] = len(got) - len(want)
            if facts:
                row["differences"] = facts
            row["status"] = ("incomplete" if len(got) < len(want) else "differs" if facts or len(got) > len(want) else "as_prescribed")
        exercises.append(row)
    for entry in state["entries"]:
        if entry["exercise_id"] not in planned_ids:
            exercises.append({"exercise": entry["name"], "exercise_id": entry["exercise_id"], "status": "unplanned" if entry["outcome"] == "performed" else "skipped_unplanned",
                              "actual": sets_summary(entry["sets"]) if entry["sets"] else None})
    statuses = [e["status"] for e in exercises if e["status"] not in ("unplanned", "skipped_unplanned")]
    overall = ("as_prescribed" if statuses and all(s == "as_prescribed" for s in statuses)
               else "partial" if any(s in ("incomplete", "skipped", "not_reported") for s in statuses) else "differs" if statuses else "no_planned_exercises")
    return {"overall": overall, "exercises": exercises,
            "note": "Compares what was reported with what was prescribed. Whether a difference matters is for the coach to judge."}


# ---------- reads ----------

def strength_log_for_session(connection, session_id):
    """The active recorded gym session for a planned session (database id), or None."""
    rows = _rows(connection, "SELECT id, log_uid, session_id, NULL AS session_uid, log_date, time_local, notes, revision, deleted_at, created_at, updated_at "
                             "FROM training_strength_logs WHERE session_id = ? AND deleted_at IS NULL", (session_id,))
    return rows[0] if rows else None


def log_view(connection, log, session_uid=None):
    state = _state(connection, dict(log, session_uid=session_uid or log.get("session_uid")))
    return {"log_id": log["log_uid"], "date": state["log_date"], "time": state["time"], "revision": log["revision"], "session_id": state["session_id"],
            "notes": state["notes"], "entries": [_entry_brief(e) for e in state["entries"]]}


def tables_exist(connection):
    return schema.actuals_present(connection)


HISTORY_ARGUMENTS = {"exercise", "exercise_id", "date", "since_date", "until_date", "weeks", "limit"}
PR_DEFINITIONS = {
    "heaviest_weight": "The heaviest single working set with at least one rep, by unit and loading basis (per hand or total). Measured from what was reported.",
    "best_set_load": "The working set with the largest reps x weight. Calculated, not measured.",
    "estimated_1rm_epley": "Weight x (1 + reps / 30) for working sets of 1 to 10 reps. An ESTIMATE, not a lifted weight.",
    "most_reps_unweighted": "The most reps in one bodyweight or unweighted working set.",
}


def _monday(day):
    return day - timedelta(days=day.weekday())


def _date_arg(arguments, name):
    if name not in arguments:
        return None
    try:
        return date.fromisoformat(arguments[name])
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a date like 2026-12-07")


def _history_sets(connection, where, args):
    return _rows(connection, "SELECT l.log_uid, l.log_date, l.id AS log_id, l.revision, x.exercise_uid, x.name AS exercise, x.category, e.outcome, s.set_no, s.kind, s.reps, s.duration_s, "
                             "s.weight_value, s.weight_unit, s.per_hand, s.per_side, s.rpe, s.rir FROM training_strength_sets s "
                             "JOIN training_strength_entries e ON e.id = s.entry_id JOIN training_strength_logs l ON l.id = e.log_id "
                             "JOIN training_exercises x ON x.id = e.exercise_id WHERE l.deleted_at IS NULL AND " + where +
                             " ORDER BY l.log_date DESC, l.id DESC, x.id, s.set_no", args)


def _volume(sets):
    groups, without = {}, 0
    for s in sets:
        if s["kind"] != "working":
            continue
        if s["reps"] is None or s["weight_value"] is None or s["weight_unit"] not in ("lb", "kg"):
            without += 1
            continue
        key = (s["weight_unit"], bool(s["per_hand"]))
        groups.setdefault(key, [0.0, 0])
        groups[key][0] += s["reps"] * s["weight_value"]
        groups[key][1] += 1
    return {"calculated_load": [{"unit": u, "weight_is_per_hand": h, "reps_x_weight": round(v, 1), "sets_counted": n} for (u, h), (v, n) in sorted(groups.items())],
            "working_sets_without_reps_or_weight": without,
            "note": "reps x weight summed over working sets; calculated from what was reported, not measured. Per-hand weights are not doubled."}


def _records(sets):
    best = {}
    for s in sets:
        if s["kind"] != "working" or s["reps"] is None:
            continue
        where = {"date": s["log_date"], "log_id": s["log_uid"], "set": set_text(s)}
        if s["weight_unit"] in ("lb", "kg") and s["weight_value"] is not None and s["reps"] >= 1:
            group = best.setdefault((s["weight_unit"], bool(s["per_hand"])), {})
            load = s["reps"] * s["weight_value"]
            candidates = {"heaviest_weight": (s["weight_value"], s["reps"]), "best_set_load": (load, s["weight_value"])}
            if s["reps"] <= 10:
                candidates["estimated_1rm_epley"] = (round(s["weight_value"] * (1 + s["reps"] / 30), 1), 0)
            for name, rank in candidates.items():
                current = group.get(name)
                if current is None or rank > current["_rank"] or (rank == current["_rank"] and s["log_date"] < current["date"]):
                    group[name] = dict(where, value=rank[0], _rank=rank)
        elif s["weight_unit"] == "bodyweight" or s["weight_value"] is None:
            group = best.setdefault(("unweighted", False), {})
            rank = (s["reps"], 0)
            current = group.get("most_reps_unweighted")
            if current is None or rank > current["_rank"] or (rank == current["_rank"] and s["log_date"] < current["date"]):
                group["most_reps_unweighted"] = dict(where, value=s["reps"], _rank=rank)
    out = []
    for (unit, per_hand), group in sorted(best.items()):
        records = {}
        for name, item in group.items():
            item = {k: v for k, v in item.items() if k != "_rank"}
            if name == "estimated_1rm_epley":
                item["estimate"] = True
            records[name] = item
        out.append({"unit": unit, "weight_is_per_hand": per_hand, "records": records})
    return out


def _group_logs(rows):
    logs = {}
    for r in rows:
        log = logs.setdefault(r["log_uid"], {"log_id": r["log_uid"], "date": r["log_date"], "revision": r["revision"], "exercises": {}})
        log["exercises"].setdefault(r["exercise_uid"], {"exercise": r["exercise"], "exercise_id": r["exercise_uid"], "sets": []})["sets"].append(r)
    return list(logs.values())


def _frequency(connection, first_monday, last_day, weeks):
    out = {}
    for n in range(weeks):
        monday = first_monday + timedelta(days=7 * n)
        out[monday.isoformat()] = {"week_start": monday.isoformat(), "garmin_runs": 0, "run_miles": 0.0, "garmin_strength_activities": 0, "gym_sessions_recorded": 0}
    for row in _rows(connection, "SELECT local_date, activity_type, sub_sport, distance_m FROM activities WHERE local_date BETWEEN ? AND ?", (first_monday.isoformat(), last_day.isoformat())):
        week = out.get(_monday(date.fromisoformat(row["local_date"])).isoformat())
        if week is None:
            continue
        if row["activity_type"] == "running":
            week["garmin_runs"] += 1
            week["run_miles"] = round(week["run_miles"] + (row["distance_m"] or 0) / 1609.344, 2)
        elif row["activity_type"] == "training" and row["sub_sport"] == "strength_training":
            week["garmin_strength_activities"] += 1
    for row in _rows(connection, "SELECT log_date FROM training_strength_logs WHERE deleted_at IS NULL AND log_date BETWEEN ? AND ?", (first_monday.isoformat(), last_day.isoformat())):
        week = out.get(_monday(date.fromisoformat(row["log_date"])).isoformat())
        if week:
            week["gym_sessions_recorded"] += 1
    return list(out.values())


def get_history(connection, arguments, today):
    """Gym history from what was reported: a day, an exercise over time, or a range summary. Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - HISTORY_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    weeks = arguments.get("weeks", 8)
    limit = arguments.get("limit", 10)
    for name, value, high in (("weeks", weeks, 52), ("limit", limit, 50)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
            raise ValueError(f"{name} must be an integer from 1 to {high}")
    day, since, until = _date_arg(arguments, "date"), _date_arg(arguments, "since_date"), _date_arg(arguments, "until_date")
    if "exercise_id" in arguments and not re.fullmatch(plan.UID_EXERCISE, str(arguments["exercise_id"])):
        raise ValueError("exercise_id looks like x_1a2b3c4d")
    if "exercise" in arguments and (not isinstance(arguments["exercise"], str) or not 1 <= len(arguments["exercise"].strip()) <= 80):
        raise ValueError("exercise must be 1 to 80 characters")
    if not tables_exist(connection):
        return {"available": False, "note": "Gym recording is not set up yet, so no gym sessions are stored."}
    result = {"available": True, "source": "sets the athlete reported; nothing here is copied from a plan", "today": today.isoformat()}
    if day:
        logs = _rows(connection, "SELECT l.id, l.log_uid, l.session_id, s.session_uid, l.log_date, l.time_local, l.notes, l.revision, l.deleted_at, l.created_at, l.updated_at "
                                 "FROM training_strength_logs l LEFT JOIN training_sessions s ON s.id = l.session_id WHERE l.log_date = ? AND l.deleted_at IS NULL ORDER BY l.id", (day.isoformat(),))
        result.update(date=day.isoformat(), gym_sessions=[log_view(connection, log) for log in logs])
        if not logs:
            result["note"] = f"No gym session is recorded for {day.isoformat()}. That means nothing was reported, not that nothing happened."
        return result
    exercise, matched_note = None, None
    if "exercise_id" in arguments or "exercise" in arguments:
        library = _library(connection)
        if "exercise_id" in arguments:
            chosen = [e for e in library if e["exercise_id"] == arguments["exercise_id"]]
        else:
            key = canonical(arguments["exercise"])
            chosen = [e for e in library if e["key"] == key]
            if not chosen:
                related = _related(library, key)
                if len(related) > 1:
                    return dict(result, exercise_found=False, ambiguous=True, matches=[{"exercise_id": e["exercise_id"], "name": e["name"]} for e in related],
                                note=f"'{arguments['exercise']}' could mean more than one exercise. Ask which, then call again with exercise_id.")
                if related:
                    chosen = related
                    matched_note = f"'{arguments['exercise']}' matched {related[0]['name']}, the only library exercise that fits."
                else:
                    return dict(result, exercise_found=False, similar=[e["name"] for e in library if set(key.split()) & set(e["key"].split())][:8],
                                note="No exercise by that name is in the library, so nothing has been recorded for it.")
        if not chosen:
            return dict(result, exercise_found=False, note="No such exercise.")
        exercise = _rows(connection, "SELECT id, exercise_uid, name, category FROM training_exercises WHERE exercise_uid = ?", (chosen[0]["exercise_id"],))[0]
    end = until or today
    first = since or (_monday(today) - timedelta(days=7 * (weeks - 1)))
    if first > end:
        raise ValueError("since_date must not be after until_date")
    window_weeks = (_monday(end) - _monday(first)).days // 7 + 1
    if window_weeks > 104:
        raise ValueError("The range is too long; use at most two years.")
    if exercise:
        every = _history_sets(connection, "x.id = ? AND e.outcome = 'performed'", (exercise["id"],))
        ranged = [r for r in every if first.isoformat() <= r["log_date"] <= end.isoformat()]
        logs = _group_logs(ranged)
        skipped = _rows(connection, "SELECT l.log_uid, l.log_date FROM training_strength_entries e JOIN training_strength_logs l ON l.id = e.log_id "
                                    "WHERE e.exercise_id = ? AND e.outcome = 'skipped' AND l.deleted_at IS NULL AND l.log_date BETWEEN ? AND ? ORDER BY l.log_date DESC",
                        (exercise["id"], first.isoformat(), end.isoformat()))
        last = _group_logs([r for r in every if every and r["log_uid"] == every[0]["log_uid"]])
        result.update(exercise={"exercise_id": exercise["exercise_uid"], "name": exercise["name"], "category": exercise["category"]}, exercise_found=True,
                      range={"from": first.isoformat(), "to": end.isoformat()},
                      last_performed=None if not last else {"date": last[0]["date"], "log_id": last[0]["log_id"], "sets": [_set_view(s) for s in last[0]["exercises"][exercise["exercise_uid"]]["sets"]],
                                                           "summary": sets_summary([_summary_set(s) for s in last[0]["exercises"][exercise["exercise_uid"]]["sets"]])},
                      sessions=[{"date": log["date"], "log_id": log["log_id"], "summary": sets_summary([_summary_set(s) for s in log["exercises"][exercise["exercise_uid"]]["sets"]]),
                                 "working_sets": len([s for s in log["exercises"][exercise["exercise_uid"]]["sets"] if s["kind"] == "working"])} for log in logs[:limit]],
                      sessions_in_range=len(logs), skipped_in_range=[{"date": s["log_date"], "log_id": s["log_uid"]} for s in skipped],
                      weekly=_weekly(ranged), volume=_volume(ranged), personal_records=_records(every), pr_definitions=PR_DEFINITIONS,
                      pr_scope="all recorded history for this exercise, not just the range")
        if matched_note:
            result["matched"] = matched_note
        if not every:
            result["note"] = "No sets have been recorded for this exercise."
        return result
    ranged = _history_sets(connection, "e.outcome = 'performed' AND l.log_date BETWEEN ? AND ?", (first.isoformat(), end.isoformat()))
    per_exercise = {}
    for r in ranged:
        item = per_exercise.setdefault(r["exercise_uid"], {"exercise": r["exercise"], "exercise_id": r["exercise_uid"], "days": set(), "working_sets": 0, "sets": []})
        item["days"].add(r["log_date"])
        item["working_sets"] += r["kind"] == "working"
        item["sets"].append(r)
    rollup = sorted(({"exercise": v["exercise"], "exercise_id": v["exercise_id"], "days": len(v["days"]), "working_sets": v["working_sets"], "last_done": max(v["days"]),
                      "volume": _volume(v["sets"])["calculated_load"]} for v in per_exercise.values()), key=lambda r: (-r["working_sets"], r["exercise"]))
    result.update(range={"from": first.isoformat(), "to": end.isoformat()}, gym_sessions=len(_group_logs(ranged)), weekly=_weekly(ranged), volume=_volume(ranged),
                  exercises=rollup[:limit * 2], weekly_frequency=_frequency(connection, _monday(first), end, window_weeks))
    if not ranged:
        result["note"] = "No gym sets were recorded in this range. Garmin strength activities (weekly_frequency) show that a session happened but not its sets."
    return result


def _summary_set(row):
    return {k: row[k] for k in ("kind", "reps", "duration_s", "weight_value", "weight_unit", "per_hand", "per_side", "rpe", "rir")}


def _set_view(row):
    return {"set_no": row["set_no"], "kind": row["kind"], "text": set_text(row), **{k: row[k] for k in ("reps", "weight_value", "weight_unit") if row[k] is not None}}


def _weekly(rows):
    weeks = {}
    for r in rows:
        monday = _monday(date.fromisoformat(r["log_date"])).isoformat()
        week = weeks.setdefault(monday, {"week_start": monday, "days": set(), "working_sets": 0, "warmup_sets": 0, "sets": []})
        week["days"].add(r["log_date"])
        week["working_sets" if r["kind"] == "working" else "warmup_sets"] += 1
        week["sets"].append(r)
    return [{"week_start": w["week_start"], "days_with_sets": len(w["days"]), "working_sets": w["working_sets"], "warmup_sets": w["warmup_sets"],
             "calculated_load": _volume(w["sets"])["calculated_load"]} for w in sorted(weeks.values(), key=lambda w: w["week_start"], reverse=True)]
