"""Planned versus actual, read-only. Puts the plan, the linked Garmin activities and the recorded gym sets side by side.

Three different things are kept apart everywhere:
  declared status  what the athlete said happened (planned, completed, skipped, modified), set only by an explicit call
  evidence         what the data shows: a linked Garmin activity, a recorded gym session
  prescription     what was planned
A session with no link and no record may still have happened; that is "no evidence yet", not "missed".
"""

import re
from datetime import date, datetime, timedelta

from . import journal, matching, plan, schema, strength
from .errors import ValidationError

ARGUMENTS = {"session_id", "date", "week", "weeks"}
MAX_WEEKS = 12
CONTEXT_UNMATCHED_SHOWN = 5
CONTEXT_GYM_SHOWN = 3


def _db_session(connection, uid):
    try:
        return plan._load(connection, uid)
    except ValidationError as error:
        raise ValueError(str(error))


def session_actual(connection, session):
    """The compact evidence for one planned session: linked Garmin activities, the recorded gym session, and a one-word reading."""
    links = matching.links_for(connection, session["id"])
    out = {"garmin_activity_ids": [l["garmin_activity_id"] for l in links], "gym_log_id": None}
    log = strength.strength_log_for_session(connection, session["id"]) if session["category"] in ("strength", "mobility") else None
    if log:
        out["gym_log_id"] = log["log_uid"]
    evidence, partial = "none_yet", False
    if session["category"] == "run" and links:
        comparison = matching.run_comparison(connection, session, links)
        evidence = "garmin_linked"
        partial = bool(comparison and comparison["differences"].get("distance", {}).get("shorter_than_planned"))
    elif log:
        state = strength._state(connection, dict(log, session_uid=session["uid"]))
        overall = strength.strength_comparison(session, state)["overall"]
        evidence, partial = "gym_recorded", overall == "partial"
    elif links:
        evidence = "garmin_linked"
    out.update(evidence=evidence, partial=partial)
    return out


def _clean_links(links):
    return [{k: v for k, v in link.items() if k != "_row"} for link in links]


def _compare_session(connection, session):
    links = matching.links_for(connection, session["id"])
    out = {"session": plan._public(session, True), "declared_status": session["status"], "plan_state": session["plan_state"],
           "evidence": session_actual(connection, session),
           "reading_guide": ("declared_status is what the athlete said; evidence is what the data shows. No link and no record means no evidence yet, which is not the same as "
                             "missed. Differences are facts for the coach to interpret, not verdicts.")}
    if session["category"] == "rest":
        return out
    out["linked_activities"] = _clean_links(links)
    if links:
        comparison = matching.run_comparison(connection, session, links) if session["category"] == "run" else None
        if comparison:
            out["comparison"] = comparison
        elif session["category"] != "run":
            out["comparison_note"] = "Garmin shows that an activity happened; it carries no prescribed-versus-done detail for this kind of session."
        if journal.tables_exist(connection):
            notes = []
            for link in links:
                notes += journal.get_notes(connection, {"garmin_activity_id": link["garmin_activity_id"], "limit": 3}).get("notes", [])
            if notes:
                out["journal_notes"] = notes
    elif matching.actuals_ready(connection):
        out["suggestions"] = matching.suggest(connection, session)
    if session["category"] in ("strength", "mobility") and matching.actuals_ready(connection):
        log = strength.strength_log_for_session(connection, session["id"])
        if log:
            view = strength.log_view(connection, log, session["uid"])
            out["recorded_gym_session"] = view
            out["strength_comparison"] = strength.strength_comparison(session, strength._state(connection, dict(log, session_uid=session["uid"])))
        else:
            out["recorded_gym_session"] = None
            out["strength_note"] = "No gym sets have been recorded for this session. Do not assume the prescription was done."
    return out


def get_planned_vs_actual(connection, arguments, today):
    """One planned session (session_id) or every session on a day (date) against what the data shows. Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    if len(arguments) > 1:
        raise ValueError("Give only one of session_id, date, week or weeks.")
    if "weeks" in arguments:
        return weekly_trend(connection, arguments["weeks"], today)
    if "week" in arguments:
        try:
            focus = date.fromisoformat(arguments["week"])
        except (TypeError, ValueError):
            raise ValueError("week must be a date inside the week, like 2026-12-08")
        return weekly_execution(connection, plan._monday(focus), today)
    if not plan.tables_exist(connection):
        raise ValueError("The training plan is not set up yet.")
    ready = matching.actuals_ready(connection)
    note = None if ready else "Garmin matching and gym recording are not set up yet, so there is no actual data to compare."
    if "session_id" in arguments:
        uid = arguments["session_id"]
        if not isinstance(uid, str) or not re.fullmatch(plan.UID_SESSION, uid):
            raise ValueError("session_id looks like s_1a2b3c4d")
        session = _db_session(connection, uid)
        if not ready:
            return {"session": plan._public(session, True), "declared_status": session["status"], "note": note}
        return _compare_session(connection, session)
    try:
        day = date.fromisoformat(arguments["date"]) if "date" in arguments else today
    except (TypeError, ValueError):
        raise ValueError("date must look like 2026-12-08")
    rows = [plan._row(r) for r in connection.execute(f"SELECT {plan.COLUMNS} FROM training_sessions WHERE session_date = ? AND deleted_at IS NULL ORDER BY COALESCE(time_local, '99:99'), sort_order, id",
                                                     (day.isoformat(),))]
    out = {"date": day.isoformat(), "sessions": [_compare_session(connection, r) if ready else {"session": plan._public(r, False)} for r in rows]}
    if ready:
        out["unmatched_activities"] = matching.unmatched(connection, day.isoformat(), day.isoformat()) if rows else []
    if not rows:
        out["note"] = "No session is planned for that day."
    if note:
        out["note"] = note
    return out


def annotate_week(connection, week):
    """Add evidence to a get_training_week result (additive: every existing field is left as it was)."""
    if not week.get("plan_available") or not matching.actuals_ready(connection):
        return week
    by_uid = {}
    for day in week["days"]:
        for item in day["sessions"]:
            row = connection.execute(f"SELECT {plan.COLUMNS} FROM training_sessions WHERE session_uid = ?", (item["session_id"],)).fetchone()
            if row:
                item["actual"] = by_uid[item["session_id"]] = session_actual(connection, plan._row(row))
    for item in week["focus"]["sessions"]:
        if item["session_id"] in by_uid:
            item["actual"] = by_uid[item["session_id"]]
    start, end = week["week_start"], week["week_end"]
    runs = connection.execute("SELECT COALESCE(SUM(distance_m), 0) FROM activities WHERE activity_type = 'running' AND local_date BETWEEN ? AND ?", (start, end)).fetchone()[0]
    week["actual_run_miles_garmin"] = round(runs / 1609.344, 2)
    if week["session_count"]:
        week["unmatched_activities"] = matching.unmatched(connection, start, end)
    week["actuals_note"] = ("'actual' on a session is evidence (a linked Garmin activity or recorded gym sets), not a declared status. No evidence yet does not mean missed. "
                            "Use get_planned_vs_actual for the comparison.")
    return week


def coaching_summary(connection, today):
    """A short block for get_training_context: this week's plan against evidence, unresolved matches, and recent gym sessions."""
    if not plan.tables_exist(connection):
        return None
    week = plan.get_week(connection, {}, today)
    out = {"week_start": week["week_start"], "plan_state": week["plan_state"], "session_count": week["session_count"], "planned_run_miles": week["planned_run_miles"]}
    ready = matching.actuals_ready(connection)
    if not ready:
        out["note"] = "Garmin matching and gym recording are not set up yet."
        return out
    week = annotate_week(connection, week)
    out["actual_run_miles_garmin"] = week["actual_run_miles_garmin"]
    counts, pending, unresolved = {}, [], []
    for day in week["days"]:
        for item in day["sessions"]:
            if item["category"] == "rest":
                continue
            evidence = item["actual"]["evidence"]
            counts[evidence] = counts.get(evidence, 0) + 1
            if evidence == "none_yet" and day["date"] <= today.isoformat() and item["category"] in ("run", "strength"):
                row = connection.execute(f"SELECT {plan.COLUMNS} FROM training_sessions WHERE session_uid = ?", (item["session_id"],)).fetchone()
                verdict = matching.suggest(connection, plan._row(row))["verdict"]
                if verdict != "none":
                    unresolved.append({"session_id": item["session_id"], "date": day["date"], "title": item["title"], "suggestion": verdict})
            if item["status"] == "planned" and day["date"] >= today.isoformat():
                pending.append(item["session_id"])
    out["evidence_counts"] = counts
    out["upcoming_session_ids"] = pending
    if unresolved:
        out["unresolved_matches"] = unresolved
    unmatched = week.get("unmatched_activities", [])
    if unmatched:
        out["unmatched_activities"] = {"count": len(unmatched), "recent": unmatched[-CONTEXT_UNMATCHED_SHOWN:]}
    logs = connection.execute("SELECT log_uid, log_date FROM training_strength_logs WHERE deleted_at IS NULL ORDER BY log_date DESC, id DESC LIMIT ?", (CONTEXT_GYM_SHOWN,)).fetchall()
    if logs:
        out["recent_gym_sessions"] = []
        for uid, day in logs:
            view = strength.log_view(connection, strength._load_log(connection, uid))
            out["recent_gym_sessions"].append({"log_id": uid, "date": day, "exercises": [f"{e['name']}: {e['summary']}" for e in view["entries"]]})
    out["detail"] = "get_planned_vs_actual compares one session; get_strength_history has the full lifting history."
    return out


# ---------- weekly execution ----------

RECOVERY_COLUMNS = ("resting_hr_bpm", "sleep_seconds", "sleep_score", "hrv_last_night_avg", "hrv_status", "body_battery_at_wake", "avg_stress")


def _average(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(sum(values) / len(values), 1) if values else None


def _recovery_facts(connection, start, end):
    """Garmin's own wellness numbers for the days, as reported. No reading of what they mean."""
    exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'wellness_daily'").fetchone()
    if not exists:
        return {"available": False, "note": "No wellness data is stored."}
    columns = {r[1] for r in connection.execute("PRAGMA table_info(wellness_daily)")}
    wanted = [c for c in RECOVERY_COLUMNS if c in columns]
    rows = connection.execute(f"SELECT calendar_date, {', '.join(wanted)} FROM wellness_daily WHERE calendar_date BETWEEN ? AND ? ORDER BY calendar_date", (start, end)).fetchall()
    if not rows:
        return {"available": False, "note": "Garmin has no wellness rows for these days (not synced yet, or none recorded)."}
    days = [dict(zip(["date"] + wanted, row)) for row in rows]
    sleep = [d.get("sleep_seconds") for d in days]
    return {"available": True, "days_with_data": len(days), "days": days,
            "averages": {"resting_hr_bpm": _average([d.get("resting_hr_bpm") for d in days]), "sleep_hours": _average([v / 3600 for v in sleep if v]),
                         "hrv_last_night_avg": _average([d.get("hrv_last_night_avg") for d in days]), "body_battery_at_wake": _average([d.get("body_battery_at_wake") for d in days])},
            "note": "Garmin's numbers as recorded. They are context for the athlete's own report, not a diagnosis."}


def _overlap(a, b):
    return a[0] < b[1] and b[0] < a[1]


def _possible_duplicates(rows):
    """Activities whose time windows overlap on the same day, which usually means two devices recorded one effort. Reported, never merged or dropped."""
    out = []
    spans = []
    for row in rows:
        try:
            begin = datetime.fromisoformat(row["start_time_local"])
        except (TypeError, ValueError):
            continue
        spans.append((row, begin.timestamp(), begin.timestamp() + (row["duration_seconds"] or 0)))
    for i, (a, a_start, a_end) in enumerate(spans):
        for b, b_start, b_end in spans[i + 1:]:
            if a["local_date"] == b["local_date"] and _overlap((a_start, a_end), (b_start, b_end)):
                out.append({"garmin_activity_ids": [a["garmin_activity_id"], b["garmin_activity_id"]], "date": a["local_date"], "note": "Overlapping times: possibly one effort recorded twice. Both are counted until the athlete says otherwise."})
    return out


def _gym_totals(connection, start, end):
    logs = connection.execute("SELECT COUNT(*) FROM training_strength_logs WHERE deleted_at IS NULL AND log_date BETWEEN ? AND ?", (start, end)).fetchone()[0]
    sets = strength._history_sets(connection, "l.log_date BETWEEN ? AND ?", (start, end))
    working = [s for s in sets if s["kind"] == "working"]
    lower = [s for s in working if s["category"] in plan.LOWER_BODY_CATEGORIES]
    volume = strength._volume(sets)
    return {"sessions_recorded": logs, "working_sets": len(working), "lower_body_working_sets": len(lower),
            "calculated_load": volume["calculated_load"], "load_note": volume["note"]}


def _run_actuals(connection, start, end):
    linked = {r[0] for r in connection.execute("SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL")}
    rows = [dict(zip(("garmin_activity_id", "local_date", "start_time_local", "duration_seconds", "distance_m"), r)) for r in connection.execute(
        "SELECT garmin_activity_id, local_date, start_time_local, duration_seconds, distance_m FROM activities WHERE activity_type = 'running' AND local_date BETWEEN ? AND ? ORDER BY start_time_local", (start, end))]
    miles = lambda subset: round(sum((r["distance_m"] or 0) for r in subset) / matching.METERS_PER_MILE, 2)
    in_plan = [r for r in rows if r["garmin_activity_id"] in linked]
    out_plan = [r for r in rows if r["garmin_activity_id"] not in linked]
    longest = max(rows, key=lambda r: r["distance_m"] or 0, default=None)
    return {"runs": len(rows), "actual_miles": miles(rows), "miles_linked_to_plan": miles(in_plan), "miles_not_linked": miles(out_plan),
            "long_run_miles": round((longest["distance_m"] or 0) / matching.METERS_PER_MILE, 2) if longest else None,
            "counting_note": "Each Garmin run is counted once: linked and not-linked miles partition the total."}, rows


def weekly_execution(connection, monday, today):
    """One coherent week: the prescription, what the athlete declared, the recorded evidence, kept apart. Read-only."""
    start, end = monday.isoformat(), (monday + timedelta(days=6)).isoformat()
    through = min(today, monday + timedelta(days=6))
    out = {"week_start": start, "week_end": end, "through_date": through.isoformat(), "is_current_week": monday <= today <= monday + timedelta(days=6)}
    ready = matching.actuals_ready(connection)
    planned = plan.get_week(connection, {"date": start}, today) if plan.tables_exist(connection) else {"plan_available": False}
    runs, run_rows = _run_actuals(connection, start, end)
    out["running"] = dict(runs)
    out["running"]["possible_duplicate_activities"] = _possible_duplicates(run_rows)
    out["gym"] = _gym_totals(connection, start, end) if ready else {"available": False, "note": "Gym recording is not set up yet."}
    out["recovery"] = _recovery_facts(connection, start, end)
    if not planned.get("plan_available") or not planned.get("session_count"):
        out["prescription"] = {"plan_saved": False, "note": "No plan is saved for this week; only recorded evidence is shown."}
        return out
    if ready:
        planned = annotate_week(connection, planned)
    sessions, status_counts, evidence_counts, unaccounted, planned_through = [], {}, {}, [], 0.0
    for day in planned["days"]:
        for item in day["sessions"]:
            if item["category"] == "rest":
                continue
            evidence = item.get("actual", {}).get("evidence") if ready else None
            status_counts[item["status"]] = status_counts.get(item["status"], 0) + 1
            if evidence:
                evidence_counts[evidence] = evidence_counts.get(evidence, 0) + 1
            if item["category"] == "run" and item["status"] != "skipped" and item.get("target_distance_mi") and day["date"] <= through.isoformat():
                planned_through += item["target_distance_mi"]
            if ready and evidence == "none_yet" and item["status"] == "planned" and day["date"] <= today.isoformat():
                unaccounted.append(item["session_id"])
            sessions.append({"session_id": item["session_id"], "date": day["date"], "title": item["title"], "category": item["category"], "plan_state": item["plan_state"],
                             "declared_status": item["status"], "evidence": evidence, "partial": item.get("actual", {}).get("partial") if ready else None})
    out["prescription"] = {"plan_saved": True, "plan_state": planned["plan_state"], "planned_run_miles_week": planned["planned_run_miles"], "planned_run_miles_through_today": round(planned_through, 2),
                           "planned_strength_sessions": planned["strength_sessions"]}
    out["declared_status_counts"] = status_counts
    out["evidence_counts"] = evidence_counts
    out["sessions"] = sessions
    out["unaccounted_sessions"] = {"session_ids": unaccounted, "note": "Dated today or earlier, still 'planned', with no link or gym record. Ask the athlete what happened; this is not a miss."}
    out["unmatched_activities"] = planned.get("unmatched_activities", [])
    out["reading_guide"] = ("prescription = planned; declared_status = what the athlete said; evidence = what Garmin or gym records show; interpretation is yours. "
                            "running.actual_miles is Garmin-recorded, never the prescribed total.")
    return out


def weekly_trend(connection, weeks, today):
    """Compact per-week running, lifting and recovery facts for the last N weeks. Works without a plan."""
    if not isinstance(weeks, int) or isinstance(weeks, bool) or not 1 <= weeks <= MAX_WEEKS:
        raise ValueError(f"weeks must be a whole number from 1 to {MAX_WEEKS}")
    ready = matching.actuals_ready(connection)
    first = plan._monday(today) - timedelta(days=7 * (weeks - 1))
    out = []
    for n in range(weeks):
        monday = first + timedelta(days=7 * n)
        start, end = monday.isoformat(), (monday + timedelta(days=6)).isoformat()
        runs, _ = _run_actuals(connection, start, end)
        recovery = _recovery_facts(connection, start, end)
        item = {"week_start": start, "runs": runs["runs"], "actual_run_miles": runs["actual_miles"], "long_run_miles": runs["long_run_miles"],
                "recovery_averages": recovery.get("averages"), "recovery_days_with_data": recovery.get("days_with_data", 0)}
        if ready:
            gym = _gym_totals(connection, start, end)
            item["gym"] = {k: gym[k] for k in ("sessions_recorded", "working_sets", "lower_body_working_sets")}
        if plan.tables_exist(connection):
            week = plan.get_week(connection, {"date": start}, today)
            item["planned_run_miles"] = week.get("planned_run_miles")
        out.append(item)
    return {"weeks": out, "through_date": today.isoformat(), "note": "Facts by week, oldest first. The current week is still in progress. Interpretation is yours."}
