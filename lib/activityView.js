// Pure presentation helpers for activities (no database access). Rule: a metric that is missing is omitted, never shown as zero or as a bare unit.

const MILE = 1609.344;
const YARD = 0.9144;

export function activityKind(typeKey, activityType) {
  const key = typeKey || activityType || "";
  if (key === "running" || key === "treadmill_running") return "run";
  if (key.includes("cycling")) return "bike";
  if (key === "strength_training" || activityType === "training") return "strength";
  if (key.includes("swimming")) return "swim";
  if (key === "walking" || key === "hiking") return "walk";
  return "other";
}

export const KIND_LABEL = { run: "Run", bike: "Cycling", strength: "Strength", swim: "Swim", walk: "Walk / hike", other: "Other" };

export function isIndoor(typeKey) {
  return ["treadmill_running", "indoor_cycling", "lap_swimming", "indoor_rowing", "strength_training"].includes(typeKey);
}

export function typeLabel(typeKey, activityType) {
  const key = typeKey || activityType || "unknown";
  const names = {
    running: "Run", treadmill_running: "Treadmill run", strength_training: "Strength", walking: "Walk", hiking: "Hike",
    indoor_cycling: "Indoor cycling", cycling: "Cycling", lap_swimming: "Pool swim", open_water_swimming: "Open-water swim",
    resort_snowboarding: "Snowboarding", indoor_rowing: "Indoor rowing", kayaking_v2: "Kayaking"
  };
  return names[key] || key.split("_").map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(" ");
}

const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

export function formatDuration(seconds) {
  const s = num(seconds);
  if (s === null || s <= 0) return null;
  const total = Math.round(s);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const sec = total % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}

export function formatMiles(meters, digits = 2) {
  const m = num(meters);
  return m !== null && m >= 50 ? (m / MILE).toFixed(digits) : null;
}

export function formatPaceMi(meters, seconds) {
  const m = num(meters), s = num(seconds);
  if (m === null || s === null || m < 100 || s <= 0) return null;
  return formatMinSec(s / (m / MILE));
}

export function formatMinSec(totalSeconds) {
  const t = Math.round(totalSeconds);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

export function formatPaceFromSpeed(mps) {
  const v = num(mps);
  return v && v > 0.3 ? formatMinSec(MILE / v) : null;
}

export function formatSwimPace(meters, seconds) {
  const m = num(meters), s = num(seconds);
  if (m === null || s === null || m < 25 || s <= 0) return null;
  return formatMinSec(s / (m / (100 * YARD)));
}

export function formatYards(meters) {
  const m = num(meters);
  return m !== null && m >= 25 ? `${Math.round(m / YARD).toLocaleString("en-US")} yd` : null;
}

export function formatMph(meters, seconds) {
  const m = num(meters), s = num(seconds);
  if (m === null || s === null || m < 500 || s <= 0) return null;
  return ((m / MILE) / (s / 3600)).toFixed(1);
}

export function formatHr(bpm) {
  const v = num(bpm);
  return v && v > 30 ? String(Math.round(v)) : null;
}

// The few metrics worth showing in a list row, in order. Each is {label, value, unit}; missing ones are not included.
export function summaryMetrics(a) {
  const kind = activityKind(a.garmin_type_key, a.activity_type);
  const out = [];
  const push = (label, value, unit) => { if (value !== null && value !== undefined) out.push({ label, value, unit }); };
  const dur = formatDuration(a.duration_seconds);
  const hr = formatHr(a.avg_heart_rate_bpm);
  if (kind === "run") {
    push("Distance", formatMiles(a.distance_m), "mi");
    push("Time", dur);
    push("Pace", formatPaceMi(a.distance_m, a.duration_seconds), "/mi");
    push("Avg HR", hr, "bpm");
  } else if (kind === "bike") {
    push("Distance", formatMiles(a.distance_m), "mi");
    push("Time", dur);
    push("Speed", formatMph(a.distance_m, a.duration_seconds), "mph");
    push("Avg HR", hr, "bpm");
  } else if (kind === "strength") {
    push("Time", dur);
    push("Avg HR", hr, "bpm");
  } else if (kind === "swim") {
    push("Distance", formatYards(a.distance_m));
    push("Time", dur);
    push("Pace", formatSwimPace(a.distance_m, a.duration_seconds), "/100 yd");
    push("Avg HR", hr, "bpm");
  } else {
    push("Distance", formatMiles(a.distance_m), "mi");
    push("Time", dur);
    push("Avg HR", hr, "bpm");
  }
  return out;
}

export function monthKey(date) {
  return date ? String(date).slice(0, 7) : "unknown";
}

export function monthLabel(key) {
  if (!/^\d{4}-\d{2}$/.test(key)) return "Undated";
  const [y, m] = key.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleString("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
}

export function dayLabel(date) {
  if (!date) return "";
  const [y, m, d] = String(date).slice(0, 10).split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
}

// Parse the URL filters once so the page and its tests agree.
export function parseFilters(params) {
  const pick = (k) => (Array.isArray(params[k]) ? params[k][0] : params[k]) || "";
  const type = pick("type");
  const place = pick("place");
  const link = pick("link");
  const from = /^\d{4}-\d{2}-\d{2}$/.test(pick("from")) ? pick("from") : "";
  const to = /^\d{4}-\d{2}-\d{2}$/.test(pick("to")) ? pick("to") : "";
  const minMi = Number(pick("min"));
  const maxMi = Number(pick("max"));
  return {
    type: Object.keys(KIND_LABEL).includes(type) ? type : "",
    place: ["indoor", "outdoor"].includes(place) ? place : "",
    link: ["linked", "unlinked"].includes(link) ? link : "",
    from, to,
    minMi: pick("min") !== "" && Number.isFinite(minMi) && minMi >= 0 ? minMi : null,
    maxMi: pick("max") !== "" && Number.isFinite(maxMi) && maxMi > 0 ? maxMi : null
  };
}

export function applyFilters(rows, f, linkedIds) {
  return rows.filter((a) => {
    if (f.type && activityKind(a.garmin_type_key, a.activity_type) !== f.type) return false;
    if (f.place && (isIndoor(a.garmin_type_key) ? "indoor" : "outdoor") !== f.place) return false;
    if (f.link && (linkedIds.has(a.garmin_activity_id) ? "linked" : "unlinked") !== f.link) return false;
    if (f.from && (a.local_date || "") < f.from) return false;
    if (f.to && (a.local_date || "") > f.to) return false;
    const mi = a.distance_m ? a.distance_m / MILE : 0;
    if (f.minMi !== null && mi < f.minMi) return false;
    if (f.maxMi !== null && mi > f.maxMi) return false;
    return true;
  });
}
