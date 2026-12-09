"""The training plan: prescribed running, strength, mobility, cross-training and rest sessions for each Monday-to-Sunday week.

Write operations (secure write framework, scope training_plan:write, NOT granted to any transport by default):
  save_week_plan, update_planned_session, confirm_week_plan.
Reads (read-only MCP tools): get_training_week, get_planned_workout.

Principles
- This stores and validates what was PRESCRIBED. It never decides what to prescribe: no weekly mileage rule, no pace table, no strength
  progression lives here. ChatGPT does the coaching; the facts it needs (history, notes, how sessions sit next to each other) are returned.
- A session is never assumed done. Status is planned, completed, skipped or modified, and only an explicit call changes it.
- Proposed and confirmed plans are different states of the same session; both are always labelled.
- Every change is a new revision with before and after; sessions are removed softly, never deleted.
- Workout instructions are validated JSON (run blocks, strength exercises), so a new workout shape needs no schema change.
- Nothing here reads or writes Garmin tables. Linking a session to the activity actually done is a later stage.
"""

import json
import re
import secrets
from datetime import date, timedelta

from . import schema
from .errors import ValidationError
from .writer import Operation

SCOPE = "training_plan:write"
TABLES = schema.PLAN_TABLES
UID_SESSION, UID_EXERCISE = r"s_[0-9a-f]{8}", r"x_[0-9a-f]{8}"
EARLIEST_DATE = "2020-01-01"
MAX_SESSIONS = 21
MAX_BYTES = 48 * 1024

CATEGORIES = ["run", "strength", "mobility", "cross_training", "rest"]
RUN_SUBTYPES = ["easy", "recovery", "long", "threshold", "tempo", "vo2max", "progression", "race_pace", "fartlek", "hills", "other"]
STRENGTH_SUBTYPES = ["lower", "upper", "full_body", "runner_specific", "prehab", "plyometric", "other"]
SUBTYPES = {"run": RUN_SUBTYPES, "strength": STRENGTH_SUBTYPES}
HARD_RUN_SUBTYPES = {"threshold", "tempo", "vo2max", "progression", "race_pace", "fartlek", "hills"}
INTENSITIES = ["easy", "moderate", "hard", "very_hard"]
STATUSES = ["planned", "completed", "skipped", "modified"]
EFFORTS = ["easy", "steady", "marathon", "tempo", "threshold", "vo2max", "race_pace", "repetition", "strides", "recovery_jog", "other"]
BLOCK_KINDS = ["warmup", "work", "recovery", "cooldown", "steady", "rest"]
EXERCISE_CATEGORIES = ["squat", "hinge", "lunge", "push", "pull", "calf", "tibialis", "hip", "core", "plyometric", "carry", "mobility", "other"]
EXERCISE_ROLES = ["main", "accessory", "prehab", "plyometric", "mobility", "core"]
LOWER_BODY_CATEGORIES = {"squat", "hinge", "lunge", "calf", "tibialis", "hip", "plyometric"}
LOWER_BODY_MUSCLES = {"quads", "hamstrings", "glutes", "calves", "hip flexors", "adductors", "abductors", "tibialis"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

NOTE = {"type": "string", "min_length": 1, "max_length": 200}
LEAF_FIELDS = {
    "kind": {"type": "enum", "values": BLOCK_KINDS, "description": "What this part of the run is"},
    "label": {"type": "string", "min_length": 1, "max_length": 60, "description": "Short name, e.g. 'threshold'"},
    "effort": {"type": "enum", "values": EFFORTS},
    "distance_mi": {"type": "number", "minimum": 0.01, "maximum": 100},
    "duration_min": {"type": "number", "minimum": 0.1, "maximum": 600},
    "to_total_mi": {"type": "number", "minimum": 0.1, "maximum": 100, "description": "Run until the whole session reaches this distance ('cooldown to reach 9 miles')"},
    "pace_s_per_mi_fast": {"type": "number", "minimum": 180, "maximum": 1800, "description": "Faster end of the target pace range, seconds per mile"},
    "pace_s_per_mi_slow": {"type": "number", "minimum": 180, "maximum": 1800, "description": "Slower end of the target pace range, seconds per mile"},
    "hr_bpm_low": {"type": "integer", "minimum": 40, "maximum": 230},
    "hr_bpm_high": {"type": "integer", "minimum": 40, "maximum": 230},
    "rpe_low": {"type": "number", "minimum": 1, "maximum": 10},
    "rpe_high": {"type": "number", "minimum": 1, "maximum": 10},
    "note": NOTE,
}
BLOCK = {"type": "object", "description": "A run part (set kind) or a repeated group (set repeat and blocks)", "fields": dict(LEAF_FIELDS, **{
    "repeat": {"type": "integer", "minimum": 2, "maximum": 50, "description": "Repeat the inner blocks this many times, e.g. 4 for 4 x (8 min threshold, 2 min jog)"},
    "blocks": {"type": "array", "min_items": 1, "max_items": 10, "items": {"type": "object", "fields": LEAF_FIELDS}, "description": "The parts that make up one repetition"}})}

SET_GROUP = {"type": "object", "fields": {
    "sets": {"type": "integer", "minimum": 1, "maximum": 20},
    "reps": {"type": "integer", "minimum": 1, "maximum": 100},
    "reps_low": {"type": "integer", "minimum": 1, "maximum": 100},
    "reps_high": {"type": "integer", "minimum": 1, "maximum": 100},
    "duration_s": {"type": "integer", "minimum": 1, "maximum": 1800, "description": "For holds such as planks, instead of reps"},
    "weight_value": {"type": "number", "minimum": 0, "maximum": 2000, "description": "Per hand when per_hand is true"},
    "weight_unit": {"type": "enum", "values": ["lb", "kg", "bodyweight"]},
    "per_hand": {"type": "boolean", "description": "The weight is in each hand (dumbbells)"},
    "per_side": {"type": "boolean", "description": "The reps are for each leg or arm"},
    "rpe": {"type": "number", "minimum": 1, "maximum": 10},
    "rir": {"type": "number", "minimum": 0, "maximum": 10, "description": "Repetitions in reserve"},
    "rest_s": {"type": "integer", "minimum": 0, "maximum": 900},
    "tempo": {"type": "string", "min_length": 1, "max_length": 20},
    "note": NOTE}}
EXERCISE = {"type": "object", "required": ["name", "work"], "fields": {
    "name": {"type": "string", "min_length": 1, "max_length": 80},
    "exercise_id": {"type": "string", "pattern": UID_EXERCISE, "description": "An existing exercise's id from get_training_week; otherwise it is found or created by name"},
    "category": {"type": "enum", "values": EXERCISE_CATEGORIES, "description": "Required only for an exercise that is new to the library"},
    "muscle_groups": {"type": "array", "max_items": 8, "items": {"type": "string", "min_length": 1, "max_length": 30}, "description": "For a new exercise, e.g. quads, glutes"},
    "unilateral": {"type": "boolean", "description": "For a new exercise: done one side at a time"},
    "role": {"type": "enum", "values": EXERCISE_ROLES},
    "superset_group": {"type": "string", "pattern": "[A-Z]", "description": "Exercises sharing a letter are a superset"},
    "warmup": {"type": "array", "max_items": 6, "items": SET_GROUP, "description": "Warmup sets, kept separate from working sets"},
    "work": {"type": "array", "min_items": 1, "max_items": 6, "items": SET_GROUP, "description": "Working sets; several groups for a top set plus back-offs"},
    "note": NOTE}}
STRUCTURE = {"type": "object", "description": "Workout instructions. Runs use blocks; strength and mobility use exercises.", "fields": {
    "blocks": {"type": "array", "max_items": 20, "items": BLOCK},
    "exercises": {"type": "array", "max_items": 20, "items": EXERCISE},
    "notes": {"type": "string", "min_length": 1, "max_length": 500}}}
TIME = {"type": "string", "pattern": r"([01][0-9]|2[0-3]):[0-5][0-9]", "description": "Local time HH:MM, only if there is one"}

SESSION_FIELDS = {
    "session_date": {"type": "date"},
    "time": TIME,
    "category": {"type": "enum", "values": CATEGORIES},
    "subtype": {"type": "string", "min_length": 1, "max_length": 30, "description": f"Run: {', '.join(RUN_SUBTYPES)}. Strength: {', '.join(STRENGTH_SUBTYPES)}."},
    "title": {"type": "string", "min_length": 1, "max_length": 80},
    "description": {"type": "string", "min_length": 1, "max_length": 1000},
    "purpose": {"type": "string", "min_length": 1, "max_length": 300, "description": "Why this session is in the week"},
    "target_duration_min": {"type": "number", "minimum": 1, "maximum": 600},
    "target_distance_mi": {"type": "number", "minimum": 0.1, "maximum": 100},
    "intensity": {"type": "enum", "values": INTENSITIES, "description": "Planned overall intensity, as the coach judges it"},
    "planned_rpe": {"type": "number", "minimum": 1, "maximum": 10},
    "structure": STRUCTURE,
}
SESSION = {"type": "object", "required": ["session_date", "category", "title"], "fields": SESSION_FIELDS}
CONTEXT_TEXT = {"type": "string", "min_length": 1, "max_length": 1500, "sensitive": True}

SAVE_WEEK_SCHEMA = {"max_bytes": MAX_BYTES, "fields": {
    "week_start": {"type": "date", "description": "The Monday the week starts"},
    "sessions": {"type": "array", "min_items": 1, "max_items": MAX_SESSIONS, "items": SESSION},
    "state": {"type": "enum", "values": ["proposed", "confirmed"], "description": "proposed until the athlete agrees; confirmed only when they have. Default proposed."},
    "replace": {"type": "boolean", "description": "Set true to replace the sessions already saved for this week. Otherwise a week that already has sessions is refused."},
    "text": dict(CONTEXT_TEXT, description="The athlete's own request that led to this plan, verbatim")},
    "required": ["week_start", "sessions"]}

UPDATE_SCHEMA = {"max_bytes": MAX_BYTES, "fields": dict(
    {k: v for k, v in SESSION_FIELDS.items() if k not in ("category",)},
    session_id={"type": "string", "pattern": UID_SESSION},
    status={"type": "enum", "values": STATUSES, "description": "Only set when the athlete says so. completed and skipped are never assumed."},
    reason={"type": "string", "min_length": 1, "max_length": 300, "description": "Why, e.g. 'legs tired, moved heavy squats'"},
    text=dict(CONTEXT_TEXT, description="The athlete's own words behind this change, verbatim"),
    expected_revision={"type": "integer", "minimum": 1, "description": "The revision you last saw"}), "required": ["session_id"]}

CONFIRM_SCHEMA = {"fields": {
    "week_start": {"type": "date", "description": "The Monday of the week whose proposed sessions the athlete has agreed to"},
    "text": dict(CONTEXT_TEXT, description="The athlete's words agreeing, verbatim")}, "required": ["week_start"]}


# ---------- helpers ----------

def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _monday(day):
    return day - timedelta(days=day.weekday())


def name_key(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _uid(connection, prefix, table, column):
    for _ in range(8):
        uid = prefix + secrets.token_hex(4)
        if connection.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (uid,)).fetchone() is None:
            return uid
    raise RuntimeError("could not allocate an id")


def _require_tables(connection):
    if not schema.plan_present(connection):
        raise ValidationError("The training plan is not set up yet. The owner must run: python -m services.plan_admin migrate")


def _athlete_id(connection):
    row = connection.execute("SELECT id FROM athletes ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise ValidationError("No athlete is set up yet.")
    return row[0]


def _check_date(value, context, name="session_date"):
    latest = context.now.astimezone().date() + timedelta(days=730)
    if not EARLIEST_DATE <= value <= latest.isoformat():
        raise ValidationError(f"{name} must be a real date within the next two years.")


def _pair(low, high, name, where):
    if low is not None and high is not None and low > high:
        raise ValidationError(f"{where}: {name} low must not exceed high.")


# ---------- run structure ----------

def _check_leaf(leaf, where):
    if leaf.get("kind") is None:
        raise ValidationError(f"{where}: kind is required (warmup, work, recovery, cooldown, steady or rest).")
    if not any(leaf.get(k) is not None for k in ("distance_mi", "duration_min", "to_total_mi")):
        raise ValidationError(f"{where}: give distance_mi, duration_min or to_total_mi.")
    fast, slow = leaf.get("pace_s_per_mi_fast"), leaf.get("pace_s_per_mi_slow")
    if fast is not None and slow is not None and fast > slow:
        raise ValidationError(f"{where}: the fast pace must be a smaller number of seconds than the slow pace.")
    _pair(leaf.get("hr_bpm_low"), leaf.get("hr_bpm_high"), "heart rate", where)
    _pair(leaf.get("rpe_low"), leaf.get("rpe_high"), "RPE", where)
    return leaf


def _check_blocks(blocks, target_distance):
    out, known, all_distance, to_total = [], 0.0, True, None
    for index, block in enumerate(blocks, 1):
        where = f"block {index}"
        if "repeat" in block or "blocks" in block:
            if block.get("repeat") is None or not block.get("blocks"):
                raise ValidationError(f"{where}: a repeated group needs both repeat and blocks.")
            extra = set(block) - {"repeat", "blocks", "label", "note"}
            if extra:
                raise ValidationError(f"{where}: a repeated group only takes repeat, blocks, label and note, not {', '.join(sorted(extra))}.")
            inner = [_check_leaf(leaf, f"{where}, part {n}") for n, leaf in enumerate(block["blocks"], 1)]
            if any(leaf.get("to_total_mi") for leaf in inner):
                raise ValidationError(f"{where}: to_total_mi belongs in a single block, not inside a repeat.")
            if all(leaf.get("distance_mi") is not None for leaf in inner):
                known += block["repeat"] * sum(leaf["distance_mi"] for leaf in inner)
            else:
                all_distance = False
            out.append(block)
        else:
            _check_leaf(block, where)
            if block.get("to_total_mi") is not None:
                to_total = block["to_total_mi"]
            elif block.get("distance_mi") is not None:
                known += block["distance_mi"]
            else:
                all_distance = False
            out.append(block)
    if to_total is not None and target_distance is not None and abs(to_total - target_distance) > 0.05:
        raise ValidationError(f"The last block runs to {to_total} mi total but the session target is {target_distance} mi.")
    if to_total is not None and known > to_total + 0.05:
        raise ValidationError(f"The blocks before the final one already add up to {round(known, 2)} mi, past the {to_total} mi total.")
    if to_total is None and all_distance and target_distance is not None and abs(known - target_distance) > 0.2:
        raise ValidationError(f"The blocks add up to {round(known, 2)} mi but the session target is {target_distance} mi.")
    return out


# ---------- strength structure ----------

def _check_set_group(group, where):
    if group.get("reps") is None and group.get("reps_low") is None and group.get("duration_s") is None:
        raise ValidationError(f"{where}: give reps, reps_low and reps_high, or duration_s.")
    if (group.get("reps_low") is None) != (group.get("reps_high") is None):
        raise ValidationError(f"{where}: give both reps_low and reps_high.")
    if group.get("reps") is not None and group.get("reps_low") is not None:
        raise ValidationError(f"{where}: give reps or a reps range, not both.")
    if group.get("reps_low") is not None and group["reps_low"] > group["reps_high"]:
        raise ValidationError(f"{where}: reps_low must not exceed reps_high.")
    unit, value = group.get("weight_unit"), group.get("weight_value")
    if value is not None and unit in (None, "bodyweight"):
        raise ValidationError(f"{where}: weight_value needs weight_unit lb or kg.")
    if unit in ("lb", "kg") and value is None:
        raise ValidationError(f"{where}: weight_unit {unit} needs weight_value.")
    if group.get("per_hand") and unit not in ("lb", "kg"):
        raise ValidationError(f"{where}: per_hand only applies to a weight in lb or kg.")
    return group


def _exercise(connection, item, context, where):
    """Find the exercise in the library (by id, else by name) or create it. Returns the stored identity."""
    if item.get("exercise_id"):
        row = connection.execute("SELECT exercise_uid, name, category, muscle_groups_json, unilateral FROM training_exercises WHERE exercise_uid = ?", (item["exercise_id"],)).fetchone()
        if row is None:
            raise ValidationError(f"{where}: no exercise {item['exercise_id']}. Use get_training_week to find exercise ids, or give the name.")
    else:
        row = connection.execute("SELECT exercise_uid, name, category, muscle_groups_json, unilateral FROM training_exercises WHERE name_key = ?", (name_key(item["name"]),)).fetchone()
    if row is None:
        if not item.get("category"):
            raise ValidationError(f"{where}: '{item['name']}' is new to the exercise library; give its category (squat, hinge, lunge, push, pull, calf, tibialis, hip, core, plyometric, carry, mobility or other).")
        uid = _uid(connection, "x_", "training_exercises", "exercise_uid")
        groups = [g.strip().lower() for g in item.get("muscle_groups", []) if g.strip()]
        connection.execute("INSERT INTO training_exercises(exercise_uid, name, name_key, category, muscle_groups_json, unilateral, created_at, created_by) VALUES (?,?,?,?,?,?,?,?)",
                           (uid, item["name"].strip(), name_key(item["name"]), item["category"], _dump(groups), int(bool(item.get("unilateral"))),
                            context.now.isoformat(timespec="seconds"), context.actor.name))
        return {"exercise_id": uid, "name": item["name"].strip(), "category": item["category"], "muscle_groups": groups, "unilateral": bool(item.get("unilateral"))}
    return {"exercise_id": row[0], "name": row[1], "category": row[2], "muscle_groups": json.loads(row[3]), "unilateral": bool(row[4])}


def _check_exercises(connection, exercises, context):
    out, groups = [], {}
    for index, item in enumerate(exercises, 1):
        where = f"exercise {index} ({item['name']})"
        identity = _exercise(connection, item, context, where)
        entry = dict(identity)
        for key in ("role", "superset_group", "note"):
            if item.get(key) is not None:
                entry[key] = item[key]
        entry["work"] = [_check_set_group(g, f"{where}, working group {n}") for n, g in enumerate(item["work"], 1)]
        if item.get("warmup"):
            entry["warmup"] = [_check_set_group(g, f"{where}, warmup group {n}") for n, g in enumerate(item["warmup"], 1)]
        if item.get("superset_group"):
            groups.setdefault(item["superset_group"], []).append(entry["name"])
        out.append(entry)
    for letter, names in groups.items():
        if len(names) < 2:
            raise ValidationError(f"Superset {letter} has only {names[0]}; a superset needs at least two exercises.")
    return out


# ---------- one session ----------

def _clean_structure(connection, category, structure, target_distance, context):
    structure = structure or {}
    if category == "run":
        if structure.get("exercises"):
            raise ValidationError("A run takes blocks, not exercises.")
        out = {}
        if structure.get("blocks"):
            out["blocks"] = _check_blocks(structure["blocks"], target_distance)
    elif category in ("strength", "mobility"):
        if structure.get("blocks"):
            raise ValidationError(f"A {category} session takes exercises, not run blocks.")
        out = {}
        if structure.get("exercises"):
            out["exercises"] = _check_exercises(connection, structure["exercises"], context)
    else:
        if structure.get("blocks") or structure.get("exercises"):
            raise ValidationError(f"A {category.replace('_', ' ')} session has no blocks or exercises; describe it in the title and description.")
        out = {}
    if structure.get("notes"):
        out["notes"] = structure["notes"]
    return out


def _fmt(number):
    return f"{number:g}"


def _leaf_text(leaf):
    if leaf.get("to_total_mi") is not None:
        amount = f"to {_fmt(leaf['to_total_mi'])} mi total"
    elif leaf.get("distance_mi") is not None:
        amount = f"{_fmt(leaf['distance_mi'])} mi"
    else:
        amount = f"{_fmt(leaf['duration_min'])} min"
    words = [w for w in (leaf.get("effort", "").replace("_", " "), leaf.get("kind") if leaf.get("kind") in ("warmup", "cooldown", "recovery", "rest") else "") if w]
    text = f"{amount} {' '.join(words)}".strip()
    if leaf.get("pace_s_per_mi_fast") or leaf.get("pace_s_per_mi_slow"):
        pace = [f"{int(s // 60)}:{int(s % 60):02d}" for s in (leaf.get("pace_s_per_mi_fast"), leaf.get("pace_s_per_mi_slow")) if s]
        text += " @ " + "-".join(pace) + "/mi"
    return text


def _weight_text(group):
    if group.get("weight_unit") == "bodyweight":
        return "bodyweight"
    if group.get("weight_value") is None:
        return ""
    return f"{_fmt(group['weight_value'])} {group['weight_unit']}" + ("/hand" if group.get("per_hand") else "")


def _group_text(group):
    reps = (f"{group['reps']}" if group.get("reps") is not None else f"{group['reps_low']}-{group['reps_high']}" if group.get("reps_low") is not None
            else f"{group['duration_s']}s")
    text = f"{group['sets']}x{reps}"
    if group.get("per_side"):
        text += "/side"
    weight = _weight_text(group)
    if weight:
        text += f" @ {weight}"
    if group.get("rpe") is not None:
        text += f" RPE {_fmt(group['rpe'])}"
    elif group.get("rir") is not None:
        text += f" {_fmt(group['rir'])} RIR"
    return text


def describe(category, structure, target_distance=None):
    """One deterministic line summarising the instructions, for dashboards and tool output."""
    if category == "run":
        parts = []
        for block in structure.get("blocks", []):
            if "repeat" in block:
                parts.append(f"{block['repeat']} x ({', '.join(_leaf_text(leaf) for leaf in block['blocks'])})")
            else:
                parts.append(_leaf_text(block))
        return "; ".join(parts)
    if category in ("strength", "mobility"):
        parts = []
        for ex in structure.get("exercises", []):
            text = f"{ex['name']} " + " + ".join(_group_text(g) for g in ex["work"])
            parts.append(text + (f" (superset {ex['superset_group']})" if ex.get("superset_group") else ""))
        return "; ".join(parts)
    return ""


def _state(row):
    keys = ("session_date", "time", "sort_order", "category", "subtype", "title", "description", "purpose", "target_duration_min", "target_distance_mi", "intensity",
            "planned_rpe", "structure", "status", "plan_state")
    return {k: row[k] for k in keys}


COLUMNS = ("id, session_uid, week_start, session_date, time_local, sort_order, category, subtype, title, description, purpose, target_duration_min, target_distance_mi, "
           "intensity, planned_rpe, structure_json, summary, status, plan_state, revision, created_at, updated_at, deleted_at")


def _row(row):
    return {"id": row[0], "uid": row[1], "week_start": row[2], "session_date": row[3], "time": row[4], "sort_order": row[5], "category": row[6], "subtype": row[7],
            "title": row[8], "description": row[9], "purpose": row[10], "target_duration_min": row[11], "target_distance_mi": row[12], "intensity": row[13],
            "planned_rpe": row[14], "structure": json.loads(row[15]), "summary": row[16], "status": row[17], "plan_state": row[18], "revision": row[19],
            "created_at": row[20], "updated_at": row[21], "deleted_at": row[22]}


def _validated(connection, spec, context):
    """A session spec -> the stored fields. Everything about the prescription is checked here."""
    _check_date(spec["session_date"], context)
    category = spec["category"]
    subtype = spec.get("subtype")
    if subtype is not None and (category not in SUBTYPES or subtype not in SUBTYPES[category]):
        allowed = ", ".join(SUBTYPES.get(category, [])) or "none for this category"
        raise ValidationError(f"subtype '{subtype}' does not fit a {category} session. Allowed: {allowed}.")
    if category == "rest" and any(spec.get(k) is not None for k in ("target_distance_mi", "target_duration_min", "intensity", "planned_rpe")):
        raise ValidationError("A rest day has no distance, duration or intensity targets.")
    if category not in ("run", "cross_training") and spec.get("target_distance_mi") is not None:
        raise ValidationError(f"target_distance_mi only applies to runs and cross-training, not {category}.")
    structure = _clean_structure(connection, category, spec.get("structure"), spec.get("target_distance_mi"), context)
    state = {k: spec.get(k) for k in ("time", "subtype", "description", "purpose", "target_duration_min", "target_distance_mi", "intensity", "planned_rpe")}
    state.update(session_date=spec["session_date"], category=category, title=spec["title"].strip(), structure=structure)
    if not state["title"]:
        raise ValidationError("title must not be empty.")
    return state


def _insert(connection, athlete, state, sort_order, plan_state, context, reason, text):
    uid = _uid(connection, "s_", "training_sessions", "session_uid")
    now = context.now.isoformat(timespec="seconds")
    day = date.fromisoformat(state["session_date"])
    summary = describe(state["category"], state["structure"], state.get("target_distance_mi"))
    cursor = connection.execute(
        "INSERT INTO training_sessions(session_uid, athlete_id, week_start, session_date, time_local, sort_order, category, subtype, title, description, purpose, "
        "target_duration_min, target_distance_mi, intensity, planned_rpe, structure_json, summary, status, plan_state, revision, created_at, updated_at, created_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'planned', ?, 1, ?, ?, ?)",
        (uid, athlete, _monday(day).isoformat(), state["session_date"], state.get("time"), sort_order, state["category"], state.get("subtype"), state["title"],
         state.get("description"), state.get("purpose"), state.get("target_duration_min"), state.get("target_distance_mi"), state.get("intensity"),
         state.get("planned_rpe"), _dump(state["structure"]), summary, plan_state, now, now, context.actor.name))
    full = dict(state, status="planned", plan_state=plan_state, sort_order=sort_order)
    connection.execute("INSERT INTO training_session_revisions(session_id, revision, kind, reason, supplied_text, state_before, state_after, created_at, actor) VALUES (?,1,'create',?,?,NULL,?,?,?)",
                       (cursor.lastrowid, reason, text, _dump(full), now, context.actor.name))
    return uid, summary


def _brief(uid, state, summary, revision=1):
    keys = ("session_date", "time", "category", "subtype", "title", "target_distance_mi", "target_duration_min", "intensity", "planned_rpe", "status", "plan_state")
    out = {"session_id": uid, **{k: state.get(k) for k in keys if state.get(k) is not None}, "revision": revision}
    if summary:
        out["summary"] = summary
    return out


# ---------- write operations ----------

def save_week(connection, params, context):
    _require_tables(connection)
    try:
        start = date.fromisoformat(params["week_start"])
    except ValueError:
        raise ValidationError("week_start must be a date.")
    if start.weekday() != 0:
        raise ValidationError(f"week_start must be a Monday; {params['week_start']} is a {WEEKDAYS[start.weekday()]}. The Monday of that week is {_monday(start).isoformat()}.")
    _check_date(params["week_start"], context, "week_start")
    end = start + timedelta(days=6)
    plan_state = params.get("state", "proposed")
    states = []
    seen = set()
    for index, spec in enumerate(params["sessions"], 1):
        if not start.isoformat() <= spec["session_date"] <= end.isoformat():
            raise ValidationError(f"Session {index} ('{spec['title']}') is on {spec['session_date']}, outside the week {start.isoformat()} to {end.isoformat()}.")
        state = _validated(connection, spec, context)
        fingerprint = _dump({k: state.get(k) for k in ("session_date", "time", "category", "title")})
        if fingerprint in seen:
            raise ValidationError(f"Session {index} duplicates an earlier session in this plan (same day, time, category and title).")
        seen.add(fingerprint)
        states.append(state)

    existing = [_row(r) for r in connection.execute(f"SELECT {COLUMNS} FROM training_sessions WHERE week_start = ? AND deleted_at IS NULL ORDER BY id", (start.isoformat(),))]
    if existing and not params.get("replace"):
        counts = {}
        for e in existing:
            counts[e["plan_state"]] = counts.get(e["plan_state"], 0) + 1
        raise ValidationError(f"The week of {start.isoformat()} already has {len(existing)} saved sessions ({', '.join(f'{n} {k}' for k, n in counts.items())}). "
                              f"Change one with update_planned_session, or set replace=true to replace the whole week.")
    now = context.now.isoformat(timespec="seconds")
    for old in existing:
        revision = old["revision"] + 1
        connection.execute("INSERT INTO training_session_revisions(session_id, revision, kind, reason, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,'replace',?,?,?,NULL,?,?)",
                           (old["id"], revision, "replaced by a new week plan", params.get("text"), _dump(_state(old)), now, context.actor.name))
        connection.execute("UPDATE training_sessions SET deleted_at = ?, revision = ?, updated_at = ? WHERE id = ?", (now, revision, now, old["id"]))
    athlete = _athlete_id(connection)
    ordered = sorted(enumerate(states), key=lambda pair: (pair[1]["session_date"], pair[1].get("time") or "99:99", pair[0]))
    per_day, saved = {}, []
    for _, state in ordered:
        order = per_day[state["session_date"]] = per_day.get(state["session_date"], -1) + 1
        uid, summary = _insert(connection, athlete, state, order, plan_state, context, f"week plan saved as {plan_state}", params.get("text"))
        saved.append(_brief(uid, dict(state, status="planned", plan_state=plan_state), summary))
    return {"week_start": start.isoformat(), "plan_state": plan_state, "replaced": len(existing), "sessions": saved,
            "note": "Proposed sessions are drafts. Show the athlete the plan and call confirm_week_plan only after they agree." if plan_state == "proposed" else "Saved as confirmed."}


def _load(connection, uid):
    row = connection.execute(f"SELECT {COLUMNS} FROM training_sessions WHERE session_uid = ?", (uid,)).fetchone()
    if row is None:
        raise ValidationError(f"No planned session {uid}. Use get_training_week to find the session_id.")
    return _row(row)


PRESCRIPTION_FIELDS = ("session_date", "time", "subtype", "title", "description", "purpose", "target_duration_min", "target_distance_mi", "intensity", "planned_rpe", "structure")


def update_session(connection, params, context):
    _require_tables(connection)
    session = _load(connection, params["session_id"])
    if session["deleted_at"]:
        raise ValidationError("That session was replaced or removed. Use get_training_week to find the current one.")
    if params.get("expected_revision") not in (None, session["revision"]):
        raise ValidationError(f"The session is now at revision {session['revision']}, not {params['expected_revision']}. Read it again with get_planned_workout first.")
    changes = {k: params[k] for k in PRESCRIPTION_FIELDS if k in params}
    if not changes and "status" not in params:
        raise ValidationError("Nothing to change: give at least one field or a status.")
    before = _state(session)
    merged = {k: before[k] for k in ("session_date", "time", "category", "subtype", "title", "description", "purpose", "target_duration_min", "target_distance_mi", "intensity", "planned_rpe", "structure")}
    merged.update(changes)
    state = _validated(connection, merged, context) if changes else {k: merged[k] for k in merged}
    if "structure" not in changes:
        state["structure"] = session["structure"]
    prescription_changed = any(state.get(k) != before.get(k) for k in PRESCRIPTION_FIELDS)
    status = params.get("status")
    if status is None and prescription_changed and session["plan_state"] == "confirmed" and session["status"] == "planned":
        status = "modified"  # a confirmed prescription was changed; say so, without claiming anything was done
    status = status or session["status"]
    sort_order = session["sort_order"]
    if state["session_date"] != before["session_date"]:
        sort_order = connection.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM training_sessions WHERE session_date = ? AND deleted_at IS NULL", (state["session_date"],)).fetchone()[0]
    after = dict(state, status=status, plan_state=session["plan_state"], sort_order=sort_order)
    if after == before:  # plain equality: 6 and 6.0 are the same target, though the database hands back a float
        return {"session_id": session["uid"], "revision": session["revision"], "duplicate": True, "message": "Nothing changed; the session already matches."}
    revision = session["revision"] + 1
    now = context.now.isoformat(timespec="seconds")
    kind = "status" if not prescription_changed else "update"
    summary = describe(state["category"], state["structure"], state.get("target_distance_mi"))
    connection.execute("INSERT INTO training_session_revisions(session_id, revision, kind, reason, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,?,?,?,?,?,?,?)",
                       (session["id"], revision, kind, params.get("reason"), params.get("text"), _dump(before), _dump(after), now, context.actor.name))
    connection.execute(
        "UPDATE training_sessions SET week_start=?, session_date=?, time_local=?, sort_order=?, subtype=?, title=?, description=?, purpose=?, target_duration_min=?, "
        "target_distance_mi=?, intensity=?, planned_rpe=?, structure_json=?, summary=?, status=?, revision=?, updated_at=? WHERE id=?",
        (_monday(date.fromisoformat(state["session_date"])).isoformat(), state["session_date"], state.get("time"), sort_order, state.get("subtype"), state["title"],
         state.get("description"), state.get("purpose"), state.get("target_duration_min"), state.get("target_distance_mi"), state.get("intensity"),
         state.get("planned_rpe"), _dump(state["structure"]), summary, status, revision, now, session["id"]))
    return {"session": _brief(session["uid"], after, summary, revision), "changed_from": {k: before[k] for k in after if after[k] != before.get(k) and k != "structure"},
            "structure_changed": after["structure"] != before["structure"], "duplicate": False}


def confirm_week(connection, params, context):
    _require_tables(connection)
    try:
        start = date.fromisoformat(params["week_start"])
    except ValueError:
        raise ValidationError("week_start must be a date.")
    if start.weekday() != 0:
        raise ValidationError(f"week_start must be a Monday; the Monday of that week is {_monday(start).isoformat()}.")
    rows = [_row(r) for r in connection.execute(f"SELECT {COLUMNS} FROM training_sessions WHERE week_start = ? AND deleted_at IS NULL AND plan_state = 'proposed' ORDER BY id", (start.isoformat(),))]
    if not rows:
        total = connection.execute("SELECT COUNT(*) FROM training_sessions WHERE week_start = ? AND deleted_at IS NULL", (start.isoformat(),)).fetchone()[0]
        return {"week_start": start.isoformat(), "confirmed": 0, "message": "Nothing to confirm: every saved session for this week is already confirmed." if total else "No plan is saved for this week."}
    now = context.now.isoformat(timespec="seconds")
    for session in rows:
        revision = session["revision"] + 1
        before, after = _state(session), dict(_state(session), plan_state="confirmed")
        connection.execute("INSERT INTO training_session_revisions(session_id, revision, kind, reason, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,'confirm','the athlete confirmed the week',?,?,?,?,?)",
                           (session["id"], revision, params.get("text"), _dump(before), _dump(after), now, context.actor.name))
        connection.execute("UPDATE training_sessions SET plan_state='confirmed', revision=?, updated_at=? WHERE id=?", (revision, now, session["id"]))
    return {"week_start": start.isoformat(), "confirmed": len(rows), "session_ids": [r["uid"] for r in rows]}


# ---------- approval gates: a confirmed prescription never changes on a tool call alone ----------

def _approval_update(connection, params):
    """A preview when this edit would change a CONFIRMED session's prescription (so the athlete must agree first); None otherwise.
    Status-only changes (completed, skipped) are what the athlete reports, not prescription changes, and run directly."""
    try:
        session = _load(connection, params["session_id"])
    except ValidationError:
        return None  # the handler will explain the bad id
    if session["deleted_at"] or session["plan_state"] != "confirmed":
        return None
    changes = {k: {"from": session[k], "to": params[k]} for k in PRESCRIPTION_FIELDS if k in params and k != "structure" and params[k] != session[k]}
    if not changes and "structure" not in params:
        return None
    preview = {"session_id": session["uid"], "title": session["title"], "currently": {"date": session["session_date"], "summary": session["summary"]},
               "changes": changes, "plan_state": "confirmed", "reason": params.get("reason"),
               "note": "This changes a confirmed prescription. It stays as it is until the athlete agrees; applying it marks the session modified and keeps the old version in its revision history."}
    if "structure" in params:
        preview["structure_replaced"] = True
    return preview


def _approval_save_week(connection, params):
    """A preview when replacing a week that already holds confirmed sessions."""
    if not params.get("replace"):
        return None
    try:
        start = date.fromisoformat(params["week_start"])
    except ValueError:
        return None
    rows = [_row(r) for r in connection.execute(f"SELECT {COLUMNS} FROM training_sessions WHERE week_start = ? AND deleted_at IS NULL AND plan_state = 'confirmed' ORDER BY id", (start.isoformat(),))]
    if not rows:
        return None
    return {"week_start": start.isoformat(), "replaces_confirmed_sessions": [{"session_id": r["uid"], "date": r["session_date"], "title": r["title"], "status": r["status"]} for r in rows],
            "new_sessions": len(params["sessions"]), "new_state": params.get("state", "proposed"),
            "note": "This would replace a confirmed week. The old sessions are kept in their revision history, but sessions they were linked to or recorded against would be orphaned from the live plan."}


def _guard_session(connection, params):
    """The session's revision when the proposal was made. Any edit, including a status change, bumps it and makes the proposal stale."""
    row = connection.execute("SELECT session_uid, revision, deleted_at FROM training_sessions WHERE session_uid = ?", (params["session_id"],)).fetchone()
    return list(row) if row else None


def _guard_week(connection, params):
    rows = connection.execute("SELECT session_uid, revision FROM training_sessions WHERE week_start = ? AND deleted_at IS NULL ORDER BY id", (params["week_start"],)).fetchall()
    return [list(r) for r in rows]


OPERATIONS = [
    Operation("plan.save_week", SCOPE, SAVE_WEEK_SCHEMA, save_week, TABLES, tool_name="save_week_plan", approval=_approval_save_week, approval_guard=_guard_week,
              description="Save a structured Monday-to-Sunday training plan (runs, strength, mobility, cross-training, rest; several sessions per day are fine). Runs use blocks "
                          "(warmup, work, recovery, cooldown, and repeat groups such as 4 x (8 min threshold, 2 min jog)); strength uses exercises with warmup and working "
                          "sets, weights, RPE or RIR, rest and supersets. Save as proposed first, show the athlete, and call confirm_week_plan only after they agree. "
                          "Plan from their actual Garmin data and notes, not from memory of the conversation. A week that already has sessions is refused unless replace=true; "
                          "to change one session use update_planned_session."),
    Operation("plan.update_session", SCOPE, UPDATE_SCHEMA, update_session, TABLES, tool_name="update_planned_session", approval=_approval_update, approval_guard=_guard_session,
              description="Change one planned session: reschedule it (session_date, time), edit its targets or structure, or set its status (completed, skipped) when the athlete says so. "
                          "Every change is a revision with a reason; the structure you send replaces the old one. A confirmed session whose prescription changes is marked modified. "
                          "Never mark a session completed unless the athlete says they did it."),
    Operation("plan.confirm_week", SCOPE, CONFIRM_SCHEMA, confirm_week, TABLES, tool_name="confirm_week_plan",
              description="Mark the proposed sessions of a week as confirmed, after the athlete has agreed to the plan you showed them."),
]


# ---------- reads ----------

WEEK_ARGUMENTS = {"date"}
SESSION_ARGUMENTS = {"session_id"}


def tables_exist(connection):
    return schema.plan_present(connection)


def _public(row, full):
    keys = ("session_date", "time", "category", "subtype", "title", "target_distance_mi", "target_duration_min", "intensity", "planned_rpe", "status", "plan_state")
    out = {"session_id": row["uid"], **{("date" if k == "session_date" else k): row[k] for k in keys if row[k] is not None}, "revision": row["revision"]}
    if row["summary"]:
        out["summary"] = row["summary"]
    if full:
        for key in ("description", "purpose"):
            if row[key]:
                out[key] = row[key]
        out["structure"] = row["structure"]
        out["updated_at"] = row["updated_at"]
    return out


def _lower_body_loaded(session):
    for ex in session["structure"].get("exercises", []):
        if ex["category"] in LOWER_BODY_CATEGORIES or set(ex.get("muscle_groups", [])) & LOWER_BODY_MUSCLES:
            if any(g.get("weight_unit") in ("lb", "kg") and g.get("weight_value") for g in ex["work"]):
                return True
    return False


def _has_plyometrics(session):
    return any(ex["category"] == "plyometric" or ex.get("role") == "plyometric" for ex in session["structure"].get("exercises", []))


def _facts(sessions, start, end):
    """Where lower-body loading and plyometrics sit relative to runs. Facts only; interpreting them is the coach's job."""
    runs = [s for s in sessions if s["category"] == "run" and s["status"] != "skipped"]

    def near(day, offset):
        target = (date.fromisoformat(day) + timedelta(days=offset)).isoformat()
        return [{"session_id": r["uid"], "subtype": r["subtype"], "time": r["time"], "title": r["title"], "hard": r["subtype"] in HARD_RUN_SUBTYPES or r["intensity"] in ("hard", "very_hard")}
                for r in runs if r["session_date"] == target]
    facts = []
    for s in sessions:
        if s["category"] != "strength" or s["status"] == "skipped" or not start <= s["session_date"] <= end:
            continue
        loaded, plyo = _lower_body_loaded(s), _has_plyometrics(s)
        if loaded or plyo:
            facts.append({"session_id": s["uid"], "date": s["session_date"], "time": s["time"], "heavy_lower_body_loading": loaded, "plyometrics": plyo,
                          "runs_same_day": near(s["session_date"], 0), "runs_day_before": near(s["session_date"], -1), "runs_day_after": near(s["session_date"], 1)})
    return facts


def get_week(connection, arguments, today):
    """The saved plan for the Monday-to-Sunday week containing `date` (default today), with that day in full. Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - WEEK_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    try:
        focus = date.fromisoformat(arguments["date"]) if "date" in arguments else today
    except (TypeError, ValueError):
        raise ValueError("date must look like 2026-12-08")
    start = _monday(focus)
    end = start + timedelta(days=6)
    if not tables_exist(connection):
        return {"week_start": start.isoformat(), "week_end": end.isoformat(), "plan_available": False, "note": "The training plan is not set up yet, so no plan is saved."}
    rows = [_row(r) for r in connection.execute(
        f"SELECT {COLUMNS} FROM training_sessions WHERE session_date BETWEEN ? AND ? AND deleted_at IS NULL ORDER BY session_date, COALESCE(time_local, '99:99'), sort_order, id",
        ((start - timedelta(days=1)).isoformat(), (end + timedelta(days=1)).isoformat()))]
    week = [r for r in rows if start.isoformat() <= r["session_date"] <= end.isoformat()]
    days = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        days.append({"date": day.isoformat(), "weekday": WEEKDAYS[offset], "sessions": [_public(r, False) for r in week if r["session_date"] == day.isoformat()]})
    runs = [r for r in week if r["category"] == "run" and r["status"] != "skipped"]
    states = sorted({r["plan_state"] for r in week})
    result = {
        "today": today.isoformat(), "week_start": start.isoformat(), "week_end": end.isoformat(), "plan_available": True,
        "plan_state": ("none" if not week else states[0] if len(states) == 1 else "mixed"), "session_count": len(week),
        "planned_run_miles": round(sum(r["target_distance_mi"] for r in runs if r["target_distance_mi"]), 2) if any(r["target_distance_mi"] for r in runs) else None,
        "runs_without_distance_target": len([r for r in runs if not r["target_distance_mi"]]),
        "strength_sessions": len([r for r in week if r["category"] == "strength" and r["status"] != "skipped"]),
        "days": days,
        "focus": {"date": focus.isoformat(), "weekday": WEEKDAYS[focus.weekday()],
                  "relative": "today" if focus == today else "tomorrow" if focus == today + timedelta(days=1) else "yesterday" if focus == today - timedelta(days=1) else None,
                  "sessions": [_public(r, True) for r in rows if r["session_date"] == focus.isoformat()]},
        "coordination_facts": _facts(rows, start.isoformat(), end.isoformat()),
        "reading_guide": ("This is the PRESCRIBED plan, not what was done: a planned session is not a completed one, and Garmin data shows what was done. "
                          "plan_state 'proposed' means a draft the athlete has not agreed to; only 'confirmed' is the plan. A day with no sessions has nothing saved, which is not "
                          "the same as a rest day (rest days are saved as category rest). coordination_facts only say where heavy lower-body lifting and plyometrics sit next to runs; "
                          "whether that is a problem is a coaching judgment to make from the athlete's recent data and notes."),
    }
    if not week:
        result["note"] = "No plan is saved for this week. Say so; do not reconstruct one from the conversation."
    return result


def get_session(connection, arguments):
    """One session in full, with its revision history. Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - SESSION_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    uid = arguments.get("session_id")
    if not isinstance(uid, str) or not re.fullmatch(UID_SESSION, uid):
        raise ValueError("session_id looks like s_1a2b3c4d")
    if not tables_exist(connection):
        raise ValueError("The training plan is not set up yet.")
    try:
        row = _load(connection, uid)
    except ValidationError as error:
        raise ValueError(str(error))
    out = _public(row, True)
    out["week_start"] = row["week_start"]
    if row["deleted_at"]:
        out["removed"] = True
    out["revisions"] = [{"revision": r[0], "kind": r[1], "at": r[2], "reason": r[3]} for r in connection.execute(
        "SELECT revision, kind, created_at, reason FROM training_session_revisions WHERE session_id = ? ORDER BY revision", (row["id"],))]
    return out
