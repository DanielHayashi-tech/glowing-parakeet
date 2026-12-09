// Pure helpers for the Trends page: dates are "YYYY-MM-DD" text, no database access, so they can be unit tested on their own.

const toDate = (text) => new Date(`${text}T00:00:00Z`);
const toText = (date) => date.toISOString().slice(0, 10);

export function addDays(text, days) {
  const d = toDate(text);
  d.setUTCDate(d.getUTCDate() + days);
  return toText(d);
}

export function mondayOf(text) {
  return addDays(text, -((toDate(text).getUTCDay() + 6) % 7));
}

export function median(values) {
  const v = values.filter((x) => typeof x === "number" && Number.isFinite(x)).sort((a, b) => a - b);
  if (!v.length) return null;
  const mid = Math.floor(v.length / 2);
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
}

export function mean(values) {
  const v = values.filter((x) => typeof x === "number" && Number.isFinite(x));
  return v.length ? v.reduce((s, x) => s + x, 0) / v.length : null;
}

// Weekly (Monday to Sunday) run miles for the `weeks` weeks ending with the week that contains `today`.
// A week is complete only once its Sunday is before today, so the week in progress is never treated as a finished week.
export function weeklyMiles(rows, today, weeks) {
  const thisWeek = mondayOf(today);
  const out = [];
  for (let i = weeks - 1; i >= 0; i -= 1) {
    const start = addDays(thisWeek, -7 * i);
    const end = addDays(start, 6);
    const inWeek = rows.filter((r) => r.date >= start && r.date <= end);
    out.push({
      start,
      end,
      complete: end < today,
      miles: Math.round((inWeek.reduce((s, r) => s + (r.distanceM || 0), 0) / 1609.344) * 100) / 100,
      runs: inWeek.length
    });
  }
  return out;
}

// Mean of the most recent `n` complete weeks (null when there are none).
export function recentCompleteAverage(weeks, n) {
  const done = weeks.filter((w) => w.complete).slice(-n);
  return done.length ? { value: mean(done.map((w) => w.miles)), weeks: done.length } : null;
}

// Trailing mean over the previous `windowDays` calendar days, using only days that have a value. Needs at least `minPoints` values.
export function rollingMean(points, windowDays, minPoints = 3) {
  return points.map((p) => {
    const from = addDays(p.date, -(windowDays - 1));
    const inside = points.filter((q) => q.date >= from && q.date <= p.date && typeof q.value === "number");
    return { date: p.date, value: inside.length >= minPoints ? mean(inside.map((q) => q.value)) : null };
  });
}

// Median of the 28 days before `date` (excluding it): an individual baseline that does not need a fixed target.
export function priorBaseline(points, date, days = 28, minPoints = 10) {
  const from = addDays(date, -days);
  const prior = points.filter((q) => q.date >= from && q.date < date && typeof q.value === "number");
  return prior.length >= minPoints ? median(prior.map((q) => q.value)) : null;
}

// Pace (seconds per mile) per month for runs inside a heart-rate band. Months with fewer than `minRuns` runs are reported with null so they are not over-read.
export function monthlyMedianPace(runs, minRuns = 3) {
  const byMonth = new Map();
  for (const r of runs) byMonth.set(r.date.slice(0, 7), [...(byMonth.get(r.date.slice(0, 7)) || []), r.paceSec]);
  return [...byMonth.entries()]
    .sort(([a], [b]) => (a < b ? -1 : 1))
    .map(([month, paces]) => ({ month, runs: paces.length, paceSec: paces.length >= minRuns ? median(paces) : null }));
}
