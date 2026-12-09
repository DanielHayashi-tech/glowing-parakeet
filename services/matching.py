"""Connecting a planned session to the Garmin activity that was actually done, and comparing the two.

Principles
- Garmin rows are never changed. A link is a separate row saying "this activity is what was done for that session".
- Nothing links automatically. suggest() only ranks candidates and says how sure it is; a link is made by an explicit call, after the athlete agrees.
- One Garmin activity is actively linked to at most one session (enforced by the database too). A session can have several activities.
- Linking does not change a session's status. completed and skipped are still only set from what the athlete says; a link is evidence.
- Comparison reports facts and differences. Repetition-level results appear only when Garmin's labels or a clear manual-lap pattern separate the
  repetitions (workout_structure), and are withheld, with the reason, when the counts do not line up.
"""

import json
from datetime import date, timedelta
from pathlib import Path

import training_context as context
import workout_structure
from . import plan, schema
from .errors import ValidationError
from .writer import Operation

_RULES = json.loads((Path(__file__).resolve().parent.parent / "evidence_rules.json").read_text())
SCOPE = "training_actuals:write"
LINK_TABLES = ("training_activity_links",)
MAX_DAYS_APART = 2                      # a session can be moved a day or two; further than that is almost certainly a wrong link
DISTANCE_FIT = (0.8, 1.25)              # actual / planned distance still counted as a fit when suggesting
DURATION_FIT = (0.75, 1.33)
PACE_CONFLICT_SECONDS = 45              # repetitions this much slower than the slowest planned work pace do not look like that workout
PARTIAL_BELOW = _RULES["partial_below"]  # shared with lib/evidence.js (evidence_rules.json); actual / planned below this is reported as shorter than planned (a fact, not a verdict)
IGNORED_FOR_UNMATCHED = {"walking"}     # daily walks would bury the board
MOBILITY_TYPES = {"yoga", "pilates", "flexibility_training", "stretching"}
METERS_PER_MILE = 1609.344

LINK_SCHEMA = {"fields": {
    "session_id": {"type": "string", "pattern": plan.UID_SESSION, "description": "The planned session, from get_training_week"},
    "garmin_activity_id": {"type": "integer", "minimum": 1, "description": "The Garmin activity, from get_training_context or get_planned_vs_actual candidates"},
    "unlink": {"type": "boolean", "description": "Set true to end an existing link (for a wrong match)"},
    "provenance": {"type": "enum", "values": ["athlete_confirmed", "suggestion_accepted"],
                   "description": "athlete_confirmed: the athlete named the activity. suggestion_accepted: you proposed a candidate and they agreed."},
    "reason": {"type": "string", "min_length": 1, "max_length": 300},
    "text": {"type": "string", "min_length": 1, "max_length": 1500, "sensitive": True, "description": "The athlete's own words confirming the match, verbatim"}},
    "required": ["session_id", "garmin_activity_id"]}


# ---------- helpers ----------

def actuals_ready(connection):
    return schema.actuals_present(connection)


def _rows(connection, sql, args=()):
    cursor = connection.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _laps(connection, activity_id):
    return _rows(connection, workout_structure.LAP_QUERY, (activity_id,))


def _activity_row(connection, garmin_id):
    rows = _rows(connection, "SELECT * FROM activities WHERE garmin_activity_id = ?", (garmin_id,))
    return rows[0] if rows else None


def type_name(row):
    return row.get("garmin_type_key") or row["activity_type"]


def compatible(category, row):
    """Can this Garmin activity be what a session of this category was? Never links a swim to a run."""
    if category == "run":
        return context.is_run(row)
    if category == "strength":
        return context.is_strength(row)
    if category == "mobility":
        return type_name(row) in MOBILITY_TYPES
    if category == "cross_training":
        return not context.is_run(row) and not context.is_strength(row) and type_name(row) not in MOBILITY_TYPES and row["activity_type"] != "walking"
    return False


def _miles(meters):
    return None if meters is None else round(meters / METERS_PER_MILE, 2)


def _minutes(seconds):
    return None if seconds is None else round(seconds / 60, 1)


def brief_activity(row):
    """The few Garmin fields worth showing beside a plan. Values are Garmin's own, unchanged."""
    summary = context.activity_summary(row)
    return {k: summary[k] for k in ("garmin_activity_id", "local_date", "local_start", "type", "name", "distance_miles", "duration_minutes", "pace",
                                    "avg_heart_rate_bpm", "flags") if summary.get(k) not in (None, [])}


# ---------- links ----------

def links_for(connection, session_id):
    """Active links for a planned session (database id), with the Garmin activity beside each."""
    out = []
    for link in _rows(connection, "SELECT id, garmin_activity_id, provenance, reason, linked_at, linked_by FROM training_activity_links "
                                  "WHERE session_id = ? AND unlinked_at IS NULL ORDER BY id", (session_id,)):
        row = _activity_row(connection, link["garmin_activity_id"])
        out.append({"garmin_activity_id": link["garmin_activity_id"], "provenance": link["provenance"], "linked_at": link["linked_at"],
                    "reason": link["reason"], "activity": brief_activity(row) if row else None,
                    "activity_missing": row is None, "_row": row})
    return out


def link_activity(connection, params, context_):
    if not schema.actuals_present(connection):
        raise ValidationError("Training actuals are not set up yet. The owner must run: python -m services.actuals_admin migrate")
    session = plan._load(connection, params["session_id"])
    if session["deleted_at"]:
        raise ValidationError("That session was replaced or removed. Use get_training_week to find the current one.")
    garmin_id = params["garmin_activity_id"]
    now = context_.now.isoformat(timespec="seconds")
    active = _rows(connection, "SELECT l.id, l.session_id, s.session_uid, s.title, s.session_date FROM training_activity_links l "
                               "JOIN training_sessions s ON s.id = l.session_id WHERE l.garmin_activity_id = ? AND l.unlinked_at IS NULL", (garmin_id,))
    if params.get("unlink"):
        mine = [a for a in active if a["session_id"] == session["id"]]
        if not mine:
            raise ValidationError(f"Garmin activity {garmin_id} is not linked to session {session['uid']}.")
        connection.execute("UPDATE training_activity_links SET unlinked_at = ?, unlinked_by = ?, unlink_reason = ? WHERE id = ?",
                           (now, context_.actor.name, params.get("reason"), mine[0]["id"]))
        return {"session_id": session["uid"], "garmin_activity_id": garmin_id, "linked": False, "duplicate": False}
    row = _activity_row(connection, garmin_id)
    if row is None:
        raise ValidationError(f"No Garmin activity {garmin_id} is in Corre Cortes. Use a garmin_activity_id from get_training_context or the candidates list.")
    if not compatible(session["category"], row):
        raise ValidationError(f"Garmin activity {garmin_id} is a {type_name(row)}; it cannot be what a {session['category'].replace('_', ' ')} session was.")
    apart = abs((date.fromisoformat(row["local_date"]) - date.fromisoformat(session["session_date"])).days)
    if apart > MAX_DAYS_APART:
        raise ValidationError(f"Garmin activity {garmin_id} is on {row['local_date']}, {apart} days from the session on {session['session_date']}. "
                              f"Reschedule the session with update_planned_session first if that is really the one.")
    if active:
        if active[0]["session_id"] == session["id"]:
            return {"session_id": session["uid"], "garmin_activity_id": garmin_id, "linked": True, "duplicate": True, "message": "Already linked."}
        other = active[0]
        raise ValidationError(f"Garmin activity {garmin_id} is already linked to '{other['title']}' on {other['session_date']} ({other['session_uid']}). "
                              f"Unlink it there first (link_garmin_activity with unlink=true) if that link was wrong.")
    connection.execute("INSERT INTO training_activity_links(session_id, garmin_activity_id, provenance, reason, supplied_text, linked_at, linked_by) VALUES (?,?,?,?,?,?,?)",
                       (session["id"], garmin_id, params.get("provenance", "athlete_confirmed"), params.get("reason"), params.get("text"), now, context_.actor.name))
    return {"session_id": session["uid"], "garmin_activity_id": garmin_id, "linked": True, "duplicate": False,
            "provenance": params.get("provenance", "athlete_confirmed"), "activity": brief_activity(row),
            "note": "Linking records which activity was done; it does not change the session's status. Call get_planned_vs_actual to compare."}


OPERATIONS = [
    Operation("matching.link_activity", SCOPE, LINK_SCHEMA, link_activity, LINK_TABLES, tool_name="link_garmin_activity",
              description="Link a Garmin activity to a planned session (what was actually done for it), or end a wrong link with unlink=true. Link only after the athlete confirms "
                          "which activity it was; never guess between candidates. Garmin data is not changed and the session's status is not changed."),
]


# ---------- suggestions ----------

def _fit(actual, target, bounds):
    if actual is None or target in (None, 0):
        return None
    ratio = actual / target
    return {"ratio": round(ratio, 2), "within": bounds[0] <= ratio <= bounds[1]}


def _has_repeats(structure):
    return any("repeat" in block for block in structure.get("blocks", []))


def _same_day_siblings(connection, session):
    return [r["session_uid"] for r in _rows(connection, "SELECT session_uid FROM training_sessions WHERE session_date = ? AND category = ? AND deleted_at IS NULL AND id != ?",
                                            (session["session_date"], session["category"], session["id"]))]


def _interval_fit(connection, session, row):
    """Does the activity look like the planned interval session? Returns (reasons, is_conflict, structure kind). Distance alone never settles it."""
    result = workout_structure.analyze(row, _laps(connection, row["id"]), workout_structure.load_garmin_splits(connection, row["garmin_activity_id"]))
    kind = (result["structure"] or {}).get("kind")
    if kind not in ("garmin_structured_workout", "inferred_intervals"):
        return ["the plan has repeats but no intervals are visible in the laps; confirm with the athlete"], True, kind
    reps, _, _ = _actual_reps(result)
    slow_ends = [leg["work"].get("pace_s_per_mi_slow") or leg["work"].get("pace_s_per_mi_fast") for leg in _planned_legs(session["structure"])]
    slow_ends = [x for x in slow_ends if x]
    metres = sum(r["distance_m"] or 0 for r in reps or [])
    seconds = sum(r["duration_s"] or 0 for r in reps or [])
    if slow_ends and metres >= 100 and seconds:
        actual = seconds / (metres / METERS_PER_MILE)
        behind = actual - max(slow_ends)
        if behind > PACE_CONFLICT_SECONDS:
            return [f"the repetition pace was {workout_structure.mmss(actual)}/mi, {round(behind)} seconds per mile slower than the planned work pace"], True, kind
        return [f"intervals are visible in the laps, at {workout_structure.mmss(actual)}/mi"], False, kind
    return ["intervals are visible in the laps"], False, kind


def _rival_sessions(connection, session, candidate):
    """Other planned sessions the same day that this one activity would fit just as well (so it is unclear which session it belongs to)."""
    rivals = []
    for other in _rows(connection, "SELECT session_uid, target_distance_mi, target_duration_min FROM training_sessions WHERE session_date = ? AND category = ? AND deleted_at IS NULL AND id != ?",
                       (session["session_date"], session["category"], session["id"])):
        distance = _fit(candidate.get("distance_miles"), other["target_distance_mi"], DISTANCE_FIT)
        duration = _fit(candidate.get("duration_minutes"), other["target_duration_min"], DURATION_FIT)
        fits = [f["within"] for f in (distance, duration) if f is not None]
        if not fits or all(fits):
            rivals.append(other["session_uid"])
    return rivals


def suggest(connection, session):
    """Conservative candidates for one planned session. Same-day only count as candidates; adjacent days are listed apart. Never links."""
    day = date.fromisoformat(session["session_date"])
    candidates, nearby = [], []
    taken = {r["garmin_activity_id"] for r in _rows(connection, "SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL AND session_id != ?", (session["id"],))}
    mine = {r["garmin_activity_id"] for r in _rows(connection, "SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL AND session_id = ?", (session["id"],))}
    start, end = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat()
    for row in _rows(connection, "SELECT * FROM activities WHERE local_date BETWEEN ? AND ? ORDER BY start_time_local", (start, end)):
        if not compatible(session["category"], row) or row["garmin_activity_id"] in taken or row["garmin_activity_id"] in mine:
            continue
        entry = brief_activity(row)
        if row["local_date"] != session["session_date"]:
            entry["why_listed"] = f"on {row['local_date']}, a day {'before' if row['local_date'] < session['session_date'] else 'after'} the session; not a candidate unless the athlete says so"
            nearby.append(entry)
            continue
        distance = _fit(_miles(row["distance_m"]), session["target_distance_mi"], DISTANCE_FIT) if session["category"] in ("run", "cross_training") else None
        duration = _fit(_minutes(row["duration_seconds"]), session["target_duration_min"], DURATION_FIT)
        reasons, conflict = ["same day", f"{type_name(row)}"], False
        for name, fit in (("distance", distance), ("duration", duration)):
            if fit is None:
                continue
            reasons.append(f"{name} {fit['ratio']}x the plan")
            conflict = conflict or not fit["within"]
        if distance is None and duration is None:
            reasons.append("the plan has no distance or duration target to compare")
        if session["category"] == "run" and _has_repeats(session["structure"]) and context.is_run(row):
            extra, hard, kind = _interval_fit(connection, session, row)
            reasons += extra
            conflict = conflict or hard
            entry["structure_seen"] = kind
        entry.update(reasons=reasons, metric_conflict=conflict)
        candidates.append(entry)
    siblings = _same_day_siblings(connection, session)
    fitting = [c for c in candidates if not c["metric_conflict"]]
    rivals = _rival_sessions(connection, session, fitting[0]) if len(fitting) == 1 and siblings else []
    if not candidates:
        verdict, note = "none", "No unlinked Garmin activity of the right type on that day."
    elif len(fitting) > 1 or rivals:
        verdict, note = "ambiguous", "More than one activity or session could fit; ask the athlete which one it was."
    elif len(fitting) == 1:
        verdict, note = "likely", "One activity fits. Confirm with the athlete, then link it."
    else:
        verdict, note = "possible_mismatch", "The only activity that day differs a lot from the plan; ask before linking."
    for entry in candidates:
        entry["suggested"] = verdict == "likely" and not entry["metric_conflict"]
    return {"verdict": verdict, "note": note, "candidates": candidates, "adjacent_day_activities": nearby, "other_sessions_same_day": siblings}


def unmatched(connection, start, end):
    """Garmin activities in a date range that are not linked to any planned session. Facts only: unplanned is not wrong."""
    linked = {r["garmin_activity_id"] for r in _rows(connection, "SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL")}
    out = []
    for row in _rows(connection, "SELECT * FROM activities WHERE local_date BETWEEN ? AND ? ORDER BY start_time_local", (start, end)):
        if row["garmin_activity_id"] in linked or row["activity_type"] in IGNORED_FOR_UNMATCHED:
            continue
        out.append(brief_activity(row))
    return out


# ---------- run comparison ----------

def _planned_legs(structure):
    """The planned repetitions: each work leg, with the recovery that follows it, in order."""
    reps = []

    def leg(block):
        return {k: block[k] for k in ("label", "duration_min", "distance_mi", "pace_s_per_mi_fast", "pace_s_per_mi_slow", "hr_bpm_low", "hr_bpm_high", "rpe_low", "rpe_high", "effort") if block.get(k) is not None}
    for block in structure.get("blocks", []):
        if "repeat" in block:
            for _ in range(block["repeat"]):
                legs = block["blocks"]
                for index, inner in enumerate(legs):
                    if inner["kind"] == "work":
                        after = legs[index + 1] if index + 1 < len(legs) and legs[index + 1]["kind"] in ("recovery", "rest") else None
                        reps.append({"work": leg(inner), "recovery": leg(after) if after else None})
        elif block["kind"] == "work":
            reps.append({"work": leg(block), "recovery": None})
    return reps


def _actual_reps(result):
    """Repetitions Garmin or a clear lap pattern shows: [{...}], source, or None with the reason it cannot be done."""
    structure = result["structure"] or {}
    kind = structure.get("kind")
    if kind == "garmin_structured_workout":
        units, source = structure["segments"], "garmin"
    elif kind == "inferred_intervals":
        units, source = result["laps"], "inferred"
    else:
        return None, None, f"the activity shows no Garmin workout labels or recognizable manual-lap pattern ({kind}), so repetitions cannot be told apart reliably"
    reps = []
    for index, unit in enumerate(units):
        if unit.get("role") != "rep":
            continue
        after = units[index + 1] if index + 1 < len(units) and units[index + 1].get("role") == "recovery" else None
        reps.append({"duration_s": unit["duration_s"], "distance_m": unit["distance_m"], "pace_s": unit["pace_s"], "avg_hr": unit["avg_hr"],
                     "recovery_s": after["duration_s"] if after else None})
    return reps, source, None


def _pace_vs(actual_s, fast, slow):
    if actual_s is None or (fast is None and slow is None):
        return None
    low, high = fast if fast is not None else slow, slow if slow is not None else fast
    if actual_s < low:
        return {"result": "faster than the range", "seconds_outside": round(low - actual_s)}
    if actual_s > high:
        return {"result": "slower than the range", "seconds_outside": round(actual_s - high)}
    return {"result": "within the range"}


def _hr_vs(actual, low, high):
    if actual is None or (low is None and high is None):
        return None
    low, high = low if low is not None else high, high if high is not None else low
    if actual < low:
        return {"result": "below the range", "bpm_outside": round(low - actual)}
    if actual > high:
        return {"result": "above the range", "bpm_outside": round(actual - high)}
    return {"result": "within the range"}


def _pace_text(seconds):
    return None if seconds is None else workout_structure.mmss(seconds)


def _rep_level(connection, session, main):
    planned = _planned_legs(session["structure"])
    if not planned:
        return None
    result = workout_structure.analyze(main, _laps(connection, main["id"]), workout_structure.load_garmin_splits(connection, main["garmin_activity_id"]))
    reps, source, reason = _actual_reps(result)
    flags = result["structure"].get("flags", []) if result["structure"] else []
    if reps is None:
        return {"available": False, "planned_reps": len(planned), "reason": reason}
    if len(reps) != len(planned):
        return {"available": False, "planned_reps": len(planned), "detected_reps": len(reps), "source": source,
                "reason": "Garmin's labels or the lap pattern show a different number of repetitions than the plan, so they cannot be paired one to one.",
                "detected": [{"rep": n, "duration": _pace_text(r["duration_s"]), "miles": _miles(r["distance_m"]), "pace": _pace_text(r["pace_s"]),
                              "avg_hr": None if r["avg_hr"] is None else round(r["avg_hr"])} for n, r in enumerate(reps, 1)]}
    hr_meaningful = "short_reps_heart_rate_not_meaningful" not in flags
    rows = []
    for number, (want, got) in enumerate(zip(planned, reps), 1):
        work = want["work"]
        entry = {"rep": number, "planned": {k: v for k, v in work.items() if k != "label"},
                 "actual": {"duration": _pace_text(got["duration_s"]), "miles": _miles(got["distance_m"]), "pace": _pace_text(got["pace_s"]),
                            "avg_hr": None if got["avg_hr"] is None else round(got["avg_hr"])}}
        pace = _pace_vs(got["pace_s"], work.get("pace_s_per_mi_fast"), work.get("pace_s_per_mi_slow"))
        if pace:
            entry["pace_vs_target"] = pace
        if hr_meaningful:
            heart = _hr_vs(got["avg_hr"], work.get("hr_bpm_low"), work.get("hr_bpm_high"))
            if heart:
                entry["hr_vs_target"] = heart
        if work.get("duration_min") and got["duration_s"]:
            entry["duration_seconds_vs_plan"] = round(got["duration_s"] - work["duration_min"] * 60)
        if want["recovery"] and got["recovery_s"] is not None and want["recovery"].get("duration_min"):
            entry["recovery_seconds_vs_plan"] = round(got["recovery_s"] - want["recovery"]["duration_min"] * 60)
        rows.append(entry)
    out = {"available": True, "source": source, "reps": rows}
    if source == "inferred":
        out["caution"] = "Repetitions were inferred from manual laps, not defined by a Garmin workout."
    if not hr_meaningful:
        out["heart_rate_note"] = "Reps are too short for average heart rate to mean much, so it is not compared."
    return out


def _single_leaf(structure):
    blocks = structure.get("blocks", [])
    return blocks[0] if len(blocks) == 1 and "repeat" not in blocks[0] else None


def run_comparison(connection, session, links):
    """Planned versus what the linked Garmin activities show. Facts and differences only."""
    rows = [link["_row"] for link in links if link["_row"] is not None]
    if not rows:
        return None
    distance_m = sum(r["distance_m"] or 0 for r in rows) or None
    seconds = sum(r["duration_seconds"] or 0 for r in rows) or None
    pace_s = seconds / (distance_m / METERS_PER_MILE) if distance_m and seconds and distance_m >= 100 else None
    hr_rows = [(r["avg_heart_rate_bpm"], r["duration_seconds"] or 0) for r in rows if r["avg_heart_rate_bpm"] is not None]
    hr = sum(v * w for v, w in hr_rows) / sum(w for _, w in hr_rows) if hr_rows and sum(w for _, w in hr_rows) else None
    flags = sorted({f for r in rows for f in context.flags_for(r)})
    actual = {"distance_miles": _miles(distance_m), "duration_minutes": _minutes(seconds), "avg_pace": _pace_text(pace_s),
              "avg_heart_rate_bpm": None if hr is None else round(hr), "activities": len(rows)}
    planned = {"distance_miles": session["target_distance_mi"], "duration_minutes": session["target_duration_min"]}
    diff = {}
    if planned["distance_miles"] and actual["distance_miles"] is not None:
        ratio = actual["distance_miles"] / planned["distance_miles"]
        diff["distance"] = {"difference_miles": round(actual["distance_miles"] - planned["distance_miles"], 2), "actual_over_planned": round(ratio, 2),
                            "shorter_than_planned": ratio < PARTIAL_BELOW}
    if planned["duration_minutes"] and actual["duration_minutes"] is not None:
        diff["duration"] = {"difference_minutes": round(actual["duration_minutes"] - planned["duration_minutes"], 1),
                            "actual_over_planned": round(actual["duration_minutes"] / planned["duration_minutes"], 2)}
    leaf = _single_leaf(session["structure"])
    if leaf and (leaf.get("pace_s_per_mi_fast") or leaf.get("pace_s_per_mi_slow")):
        diff["average_pace_vs_target"] = _pace_vs(pace_s, leaf.get("pace_s_per_mi_fast"), leaf.get("pace_s_per_mi_slow"))
    elif any(b.get("pace_s_per_mi_fast") or b.get("pace_s_per_mi_slow") for b in _all_leaves(session["structure"])):
        diff["average_pace_vs_target"] = "not compared: the plan has parts with different pace targets, so one average pace does not answer it"
    if leaf and (leaf.get("hr_bpm_low") or leaf.get("hr_bpm_high")):
        diff["average_hr_vs_target"] = _hr_vs(hr, leaf.get("hr_bpm_low"), leaf.get("hr_bpm_high"))
    main = max(rows, key=lambda r: r["distance_m"] or 0)
    out = {"planned": {k: v for k, v in planned.items() if v is not None}, "actual": {k: v for k, v in actual.items() if v is not None}, "differences": diff}
    rep_level = _rep_level(connection, session, main) if context.is_run(main) else None
    if rep_level is not None:
        out["rep_level"] = rep_level
    if flags:
        out["flags"] = flags
        if "lap_distances_unreliable" in flags or "treadmill" in flags:
            out["flag_note"] = "Distance or lap paces may be approximate (treadmill calibration or adjusted laps)."
    return out


def _all_leaves(structure):
    for block in structure.get("blocks", []):
        if "repeat" in block:
            yield from block["blocks"]
        else:
            yield block
