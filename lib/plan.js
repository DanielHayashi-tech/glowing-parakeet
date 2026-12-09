import { queryAll } from "@/lib/db";
import { evidenceFor } from "@/lib/evidence";
import { getNotesForGarminActivity } from "@/lib/journal";

// Plans are written only through the secure write service (services/plan.py); the dashboard only reads them.
// The tables exist only after `python -m services.plan_admin migrate`, so every read checks first.

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export function planReady() {
  const rows = queryAll(
    "SELECT name FROM sqlite_master WHERE name IN ('training_sessions', 'training_session_revisions', 'training_exercises')"
  );
  return rows.length === 3;
}

function parse(text, fallback) {
  try {
    return JSON.parse(text);
  } catch {
    return fallback;
  }
}

// Dates are plain YYYY-MM-DD strings handled at noon UTC so no timezone can move them to another day.
function toDate(text) {
  return new Date(`${text}T12:00:00Z`);
}

function toText(date) {
  return date.toISOString().slice(0, 10);
}

// The local calendar date, as YYYY-MM-DD. Pages are rendered on the athlete's own machine.
export function localToday() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function addDays(text, days) {
  const date = toDate(text);
  date.setUTCDate(date.getUTCDate() + days);
  return toText(date);
}

export function mondayOf(text) {
  const weekday = (toDate(text).getUTCDay() + 6) % 7; // Monday = 0
  return addDays(text, -weekday);
}

const METERS_PER_MILE = 1609.344;

export function actualsReady() {
  const rows = queryAll(
    "SELECT name FROM sqlite_master WHERE name IN ('training_activity_links', 'training_strength_logs', 'training_strength_entries', 'training_strength_sets')"
  );
  return rows.length === 4;
}

function activityView(row) {
  const miles = row.distance_m ? row.distance_m / METERS_PER_MILE : null;
  const minutes = row.duration_seconds ? row.duration_seconds / 60 : null;
  return {
    garminId: row.garmin_activity_id,
    date: row.local_date,
    name: row.activity_name,
    type: row.garmin_type_key || row.activity_type,
    miles,
    minutes,
    paceMinPerMile: miles && minutes && row.distance_m >= 100 ? minutes / miles : null,
    avgHr: row.avg_heart_rate_bpm ? Math.round(row.avg_heart_rate_bpm) : null
  };
}

// Gym sessions with their sets, keyed by log id. Nothing here is computed from the plan: these are the sets the athlete reported.
function gymLogs(where, args) {
  const logs = queryAll(
    `SELECT l.id, l.log_uid, l.session_id, l.log_date, l.time_local, l.notes, l.revision
     FROM training_strength_logs l WHERE l.deleted_at IS NULL AND ${where} ORDER BY l.log_date, l.id`,
    args
  );
  return logs.map((log) => {
    const entries = queryAll(
      `SELECT e.id, x.exercise_uid, x.name, e.outcome, e.superset_group, e.note
       FROM training_strength_entries e JOIN training_exercises x ON x.id = e.exercise_id WHERE e.log_id = ? ORDER BY e.position`,
      [log.id]
    ).map((entry) => ({
      exerciseId: entry.exercise_uid,
      name: entry.name,
      outcome: entry.outcome,
      supersetGroup: entry.superset_group,
      note: entry.note,
      sets: queryAll(
        `SELECT set_no, kind, reps, duration_s, weight_value, weight_unit, per_hand, per_side, rpe, rir
         FROM training_strength_sets WHERE entry_id = ? ORDER BY set_no`,
        [entry.id]
      )
    }));
    return { id: log.log_uid, dbId: log.id, sessionDbId: log.session_id, date: log.log_date, time: log.time_local, notes: log.notes, revision: log.revision, entries };
  });
}

export function getTrainingWeek(anyDate) {
  const start = mondayOf(anyDate);
  const end = addDays(start, 6);
  const days = WEEKDAYS.map((weekday, offset) => ({ date: addDays(start, offset), weekday, sessions: [] }));
  if (!planReady()) {
    return { ready: false, start, end, days, count: 0, planState: "none", runMiles: null };
  }
  const rows = queryAll(
    `SELECT session_uid, session_date, time_local, category, subtype, title, description, purpose, target_duration_min,
            target_distance_mi, intensity, planned_rpe, structure_json, summary, status, plan_state, revision
     FROM training_sessions
     WHERE session_date BETWEEN ? AND ? AND deleted_at IS NULL
     ORDER BY session_date, COALESCE(time_local, '99:99'), sort_order, id`,
    [start, end]
  );
  const sessions = rows.map((row) => ({
    id: row.session_uid,
    date: row.session_date,
    time: row.time_local,
    category: row.category,
    subtype: row.subtype,
    title: row.title,
    description: row.description,
    purpose: row.purpose,
    durationMin: row.target_duration_min,
    distanceMi: row.target_distance_mi,
    intensity: row.intensity,
    rpe: row.planned_rpe,
    structure: parse(row.structure_json, {}),
    summary: row.summary,
    status: row.status,
    planState: row.plan_state,
    revision: row.revision
  }));
  let unmatched = [];
  let unplannedGym = [];
  if (actualsReady()) {
    const linkRows = queryAll(
      `SELECT l.session_id, l.provenance, l.reason, l.garmin_activity_id AS linked_activity_id, a.garmin_activity_id, a.local_date, a.activity_name, a.activity_type, a.garmin_type_key, a.distance_m, a.duration_seconds, a.avg_heart_rate_bpm
       FROM training_activity_links l LEFT JOIN activities a ON a.garmin_activity_id = l.garmin_activity_id
       JOIN training_sessions s ON s.id = l.session_id
       WHERE l.unlinked_at IS NULL AND s.session_date BETWEEN ? AND ? AND s.deleted_at IS NULL`,
      [start, end]
    );
    const idRows = queryAll("SELECT id, session_uid FROM training_sessions WHERE session_date BETWEEN ? AND ? AND deleted_at IS NULL", [start, end]);
    const dbIdByUid = new Map(idRows.map((r) => [r.session_uid, r.id]));
    const logs = gymLogs("l.log_date BETWEEN ? AND ?", [start, end]);
    for (const session of sessions) {
      const dbId = dbIdByUid.get(session.id);
      session.links = linkRows.filter((r) => r.session_id === dbId).map((r) => ({
        ...activityView(r),
        garminId: r.linked_activity_id,
        present: r.garmin_activity_id !== null && r.local_date !== null,
        distanceM: r.distance_m,
        provenance: r.provenance,
        reason: r.reason,
        notes: getNotesForGarminActivity(r.linked_activity_id)
      }));
      session.gym = logs.find((log) => log.sessionDbId === dbId) || null;
      Object.assign(session, evidenceFor(session, session.links, session.gym));
    }
    unplannedGym = logs.filter((log) => !log.sessionDbId);
    if (sessions.length) {
      const linked = new Set(queryAll("SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL").map((r) => r.garmin_activity_id));
      unmatched = queryAll(
        `SELECT garmin_activity_id, local_date, activity_name, activity_type, garmin_type_key, distance_m, duration_seconds, avg_heart_rate_bpm
         FROM activities WHERE local_date BETWEEN ? AND ? AND activity_type != 'walking' ORDER BY start_time_local`,
        [start, end]
      )
        .filter((r) => !linked.has(r.garmin_activity_id))
        .map(activityView);
    }
  }
  for (const session of sessions) days.find((day) => day.date === session.date)?.sessions.push(session);
  for (const day of days) {
    day.unmatched = unmatched.filter((a) => a.date === day.date);
    day.unplannedGym = unplannedGym.filter((log) => log.date === day.date);
  }
  const states = [...new Set(sessions.map((s) => s.planState))];
  const runs = sessions.filter((s) => s.category === "run" && s.status !== "skipped" && s.distanceMi);
  return {
    ready: true,
    start,
    end,
    days,
    count: sessions.length,
    planState: !sessions.length ? "none" : states.length === 1 ? states[0] : "mixed",
    runMiles: runs.length ? Math.round(runs.reduce((sum, s) => sum + s.distanceMi, 0) * 100) / 100 : null
  };
}

// Weeks that have a saved plan, for moving between them.
export function getNeighborPlanWeeks(start) {
  if (!planReady()) return { previous: null, next: null };
  const before = queryAll("SELECT MAX(week_start) AS week FROM training_sessions WHERE week_start < ? AND deleted_at IS NULL", [start])[0];
  const after = queryAll("SELECT MIN(week_start) AS week FROM training_sessions WHERE week_start > ? AND deleted_at IS NULL", [start])[0];
  return { previous: before?.week || null, next: after?.week || null };
}
