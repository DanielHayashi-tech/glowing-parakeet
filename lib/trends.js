import { queryAll } from "@/lib/db";
import { getTrainingWeek, localToday, planReady } from "@/lib/plan";
import { getRecoveryDashboard } from "@/lib/data";
import { addDays, mean, median, mondayOf, monthlyMedianPace, priorBaseline, recentCompleteAverage, rollingMean, weeklyMiles } from "@/lib/trendMath";

// Read-only. Everything here is computed from recorded rows; nothing is stored back.
const MILE = 1609.344;
const RUN_TYPES = "('running', 'treadmill_running')";

export function getMileage(weeks = 12) {
  const today = localToday();
  const from = addDays(mondayOf(today), -7 * (weeks - 1));
  const rows = queryAll(
    `SELECT local_date AS date, distance_m AS distanceM FROM activities WHERE garmin_type_key IN ${RUN_TYPES} AND local_date >= ? AND distance_m IS NOT NULL`,
    [from]
  );
  const series = weeklyMiles(rows, today, weeks);
  const current = series[series.length - 1];
  const plan = planReady() ? getTrainingWeek(today) : null;
  const complete = series.filter((w) => w.complete);
  return {
    series,
    current,
    plannedMiles: plan?.runMiles ?? null,
    planState: plan?.planState ?? "none",
    lastComplete: complete.at(-1) || null,
    previousComplete: complete.at(-2) || null,
    avg4: recentCompleteAverage(series, 4),
    best: complete.length ? complete.reduce((a, b) => (b.miles > a.miles ? b : a)) : null,
    today
  };
}

export function getAerobic(hrLo = 135, hrHi = 150, minMiles = 3) {
  const rows = queryAll(
    `SELECT local_date AS date, distance_m, duration_seconds, avg_heart_rate_bpm AS hr FROM activities
     WHERE garmin_type_key = 'running' AND distance_m >= ? AND avg_heart_rate_bpm BETWEEN ? AND ? AND COALESCE(garmin_adjusted, 0) = 0
     ORDER BY local_date`,
    [minMiles * MILE, hrLo, hrHi]
  );
  const runs = rows.map((r) => ({ date: r.date, paceSec: r.duration_seconds / (r.distance_m / MILE), hr: Math.round(r.hr), miles: r.distance_m / MILE }));
  const months = monthlyMedianPace(runs);
  const today = localToday();
  const recent = runs.filter((r) => r.date > addDays(today, -56));
  const earlier = runs.filter((r) => r.date <= addDays(today, -56) && r.date > addDays(today, -112));
  const treadmill = queryAll("SELECT COUNT(*) AS n FROM activities WHERE garmin_type_key = 'treadmill_running' AND distance_m >= ?", [minMiles * MILE])[0].n;
  return {
    runs, months, hrLo, hrHi, minMiles, treadmillExcluded: treadmill,
    recent: { n: recent.length, paceSec: recent.length >= 3 ? median(recent.map((r) => r.paceSec)) : null },
    earlier: { n: earlier.length, paceSec: earlier.length >= 3 ? median(earlier.map((r) => r.paceSec)) : null }
  };
}

export function getRecoveryTrends(days = 90) {
  const rows = queryAll(
    `SELECT calendar_date AS date, sleep_seconds, resting_hr_bpm, hrv_last_night_avg, hrv_balanced_low, hrv_balanced_upper, hrv_status
     FROM wellness_daily WHERE calendar_date > (SELECT date(MAX(calendar_date), ?) FROM wellness_daily) ORDER BY calendar_date`,
    [`-${days} day`]
  );
  if (!rows.length) return null;
  const hrv = rows.map((r) => ({ date: r.date, value: r.hrv_last_night_avg ?? null, lo: r.hrv_balanced_low ?? null, hi: r.hrv_balanced_upper ?? null, status: r.hrv_status ?? null }));
  const rhr = rows.map((r) => ({ date: r.date, value: r.resting_hr_bpm ?? null }));
  const sleep = rows.map((r) => ({ date: r.date, value: r.sleep_seconds ? Number((r.sleep_seconds / 3600).toFixed(2)) : null }));
  const newest = rows.at(-1).date;
  const last = (list, n) => list.slice(-n).map((p) => p.value).filter((v) => v !== null);
  const last28 = hrv.slice(-28);
  return {
    newest,
    days: rows.length,
    hrv: hrv.map((p, i) => ({ ...p, mean7: rollingMean(hrv, 7)[i].value })),
    rhr: rhr.map((p) => ({ ...p, base: priorBaseline(rhr, p.date) })),
    sleep: sleep.map((p) => ({ ...p, base: priorBaseline(sleep, p.date) })),
    latest: { hrv: hrv.at(-1), rhr: rhr.at(-1).value, sleep: sleep.at(-1).value },
    hrvMean7: mean(last(hrv, 7)),
    rhrMean7: mean(last(rhr, 7)),
    sleepMean7: mean(last(sleep, 7)),
    rhrBase: priorBaseline(rhr, addDays(newest, 1)),
    sleepBase: priorBaseline(sleep, addDays(newest, 1)),
    statusCounts: last28.reduce((acc, p) => (p.status ? { ...acc, [p.status]: (acc[p.status] || 0) + 1 } : acc), {}),
    statusDays: last28.filter((p) => p.status).length
  };
}

export function getConsistency(weeks = 12) {
  const today = localToday();
  const from = addDays(mondayOf(today), -7 * (weeks - 1));
  const rows = queryAll(
    "SELECT local_date AS date, garmin_type_key AS type, distance_m FROM activities WHERE local_date >= ? AND garmin_type_key NOT IN ('walking')",
    [from]
  );
  const series = [];
  for (let i = weeks - 1; i >= 0; i -= 1) {
    const start = addDays(mondayOf(today), -7 * i);
    const end = addDays(start, 6);
    const w = rows.filter((r) => r.date >= start && r.date <= end);
    series.push({
      start,
      complete: end < today,
      activeDays: new Set(w.map((r) => r.date)).size,
      runs: w.filter((r) => r.type === "running" || r.type === "treadmill_running").length,
      strength: w.filter((r) => r.type === "strength_training").length
    });
  }
  const complete = series.filter((w) => w.complete);
  // Planned-session execution only exists for weeks with a saved plan. We read the current week's evidence as recorded; "no record yet" is not "missed".
  let execution = null;
  if (planReady()) {
    const week = getTrainingWeek(today);
    const sessions = week.days.flatMap((d) => d.sessions).filter((s) => s.category !== "rest" && s.status !== "skipped");
    if (sessions.length) {
      execution = {
        weekStart: week.start,
        planned: sessions.length,
        withEvidence: sessions.filter((s) => s.evidence === "garmin_linked" || s.evidence === "gym_recorded").length,
        // Dates are compared with today, so earlier days and today-or-later are separate counts. Neither means missed.
        withoutRecordEarlier: sessions.filter((s) => s.date < today && !["garmin_linked", "gym_recorded"].includes(s.evidence) && s.status !== "completed").length,
        withoutRecordTodayOrLater: sessions.filter((s) => s.date >= today && !["garmin_linked", "gym_recorded"].includes(s.evidence) && s.status !== "completed").length,
        planState: week.planState
      };
    }
  }
  const planFrom = planReady() ? queryAll("SELECT MIN(session_date) AS d FROM training_sessions WHERE deleted_at IS NULL")[0].d : null;
  return { series, complete, execution, planFrom };
}
