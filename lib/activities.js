import { queryAll, queryOne } from "@/lib/db";

// Read-only queries for the activity browser and detail page. Nothing here writes.

export function getActivityRows() {
  return queryAll(
    `SELECT id AS activity_id, garmin_activity_id, activity_name, activity_type, garmin_type_key, sub_sport, local_date, start_time_local,
            distance_m, duration_seconds, avg_heart_rate_bpm, max_heart_rate_bpm, garmin_adjusted
     FROM activities ORDER BY COALESCE(start_time_local, started_at_utc) DESC`
  );
}

export function getLinkedGarminIds() {
  const has = queryOne("SELECT name FROM sqlite_master WHERE name = 'training_activity_links'");
  if (!has) return new Set();
  return new Set(queryAll("SELECT garmin_activity_id FROM training_activity_links WHERE unlinked_at IS NULL").map((r) => r.garmin_activity_id));
}

export function getActivityFull(activityId) {
  // Links elsewhere in the app sometimes carry the Garmin activity id (about 11 digits), so accept either; row ids are small and cannot collide.
  return queryOne("SELECT * FROM activities WHERE id = ? OR garmin_activity_id = ?", [activityId, activityId]);
}

export function getLapRows(activityId) {
  return queryAll(
    `SELECT lap_index, started_at_utc, duration_seconds, distance_m, avg_speed_mps, avg_heart_rate_bpm, max_heart_rate_bpm, avg_cadence_spm, intensity, lap_trigger, wkt_step_index
     FROM laps WHERE activity_id = ? ORDER BY lap_index`,
    [activityId]
  );
}

// Real recorded samples, thinned for plotting only (every Nth row). Nothing is interpolated or invented.
export function getTimeline(activityId, maxPoints = 400) {
  const rows = queryAll(
    "SELECT elapsed_seconds AS t, distance_m AS d, speed_mps AS v, heart_rate_bpm AS hr, power_watts AS w FROM activity_samples WHERE activity_id = ? ORDER BY elapsed_seconds",
    [activityId]
  );
  const step = Math.max(1, Math.ceil(rows.length / maxPoints));
  return { total: rows.length, points: rows.filter((_, i) => i % step === 0).map((r) => ({ t: r.t, d: r.d, v: r.v, hr: r.hr, w: r.w })), step };
}

export function getActivityLinks(garminId) {
  const has = queryOne("SELECT name FROM sqlite_master WHERE name = 'training_activity_links'");
  if (!has || !garminId) return [];
  return queryAll(
    `SELECT s.session_uid, s.session_date, s.title, s.category, s.target_distance_mi, s.target_duration_min, s.description, s.status, s.plan_state, l.provenance, l.reason
     FROM training_activity_links l JOIN training_sessions s ON s.id = l.session_id
     WHERE l.garmin_activity_id = ? AND l.unlinked_at IS NULL AND s.deleted_at IS NULL`,
    [garminId]
  );
}
