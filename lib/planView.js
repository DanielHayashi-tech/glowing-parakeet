import { formatPace } from "@/lib/format";

// Presentation helpers for planned sessions. Nothing here decides what happened: it only words what the data says.

export const CATEGORY_LABEL = { run: "Run", strength: "Strength", mobility: "Mobility", cross_training: "Cross-training", rest: "Rest" };
export const STATUS_LABEL = { planned: "Planned", completed: "Completed", skipped: "Skipped", modified: "Modified" };
export const PROVENANCE = { athlete_confirmed: "you confirmed it", suggestion_accepted: "suggested, then you confirmed it" };

export const shortText = (text, max = 160) => (text && text.length > max ? `${text.slice(0, max).replace(/\s+\S*$/, "")}…` : text);

export const num = (value) => String(Math.round(value * 100) / 100);
export const label = (text) => String(text).replace(/_/g, " ");
const pace = (secondsPerMile) => formatPace(secondsPerMile / 60);

export function targetText(session) {
  const parts = [];
  if (session.distanceMi) parts.push(`${num(session.distanceMi)} mi`);
  if (session.durationMin) parts.push(`${num(session.durationMin)} min`);
  if (session.intensity) parts.push(label(session.intensity));
  if (session.rpe) parts.push(`RPE ${num(session.rpe)}`);
  return parts.join(" · ");
}

export function leafText(leaf) {
  const amount =
    leaf.to_total_mi !== undefined
      ? `to ${num(leaf.to_total_mi)} mi total`
      : leaf.distance_mi !== undefined
        ? `${num(leaf.distance_mi)} mi`
        : `${num(leaf.duration_min)} min`;
  const bits = [amount, leaf.effort ? label(leaf.effort) : label(leaf.kind)];
  if (leaf.pace_s_per_mi_fast || leaf.pace_s_per_mi_slow) {
    const range = [leaf.pace_s_per_mi_fast, leaf.pace_s_per_mi_slow].filter(Boolean).map(pace);
    bits.push(`${range.join("–")}/mi`);
  }
  if (leaf.hr_bpm_low || leaf.hr_bpm_high) bits.push(`HR ${[leaf.hr_bpm_low, leaf.hr_bpm_high].filter(Boolean).join("–")}`);
  if (leaf.rpe_low || leaf.rpe_high) bits.push(`RPE ${[leaf.rpe_low, leaf.rpe_high].filter(Boolean).map(num).join("–")}`);
  return bits.join(" · ");
}

export function setText(group) {
  const reps = group.reps !== undefined ? group.reps : group.reps_low !== undefined ? `${group.reps_low}–${group.reps_high}` : `${group.duration_s}s`;
  const bits = [`${group.sets} × ${reps}${group.per_side ? " each side" : ""}`];
  if (group.weight_unit === "bodyweight") bits.push("bodyweight");
  else if (group.weight_value !== undefined) bits.push(`${num(group.weight_value)} ${group.weight_unit}${group.per_hand ? " each hand" : ""}`);
  if (group.rpe !== undefined) bits.push(`RPE ${num(group.rpe)}`);
  if (group.rir !== undefined) bits.push(`${num(group.rir)} RIR`);
  if (group.rest_s !== undefined) bits.push(`rest ${group.rest_s}s`);
  if (group.tempo) bits.push(`tempo ${group.tempo}`);
  if (group.note) bits.push(group.note);
  return bits.join(" · ");
}

export function activityLine(activity) {
  const bits = [];
  if (activity.miles) bits.push(`${num(activity.miles)} mi`);
  if (activity.minutes) bits.push(`${Math.round(activity.minutes)} min`);
  if (activity.paceMinPerMile) bits.push(`${formatPace(activity.paceMinPerMile)} /mi`);
  if (activity.avgHr) bits.push(`avg HR ${activity.avgHr}`);
  return bits.join(" · ");
}

export function setLine(set) {
  const reps = set.reps !== null ? `${set.reps}` : set.duration_s !== null ? `${set.duration_s}s` : "reps not reported";
  const bits = [`${reps}${set.per_side ? " each side" : ""}`];
  if (set.weight_unit === "bodyweight") bits.push("bodyweight");
  else if (set.weight_value !== null) bits.push(`${num(set.weight_value)} ${set.weight_unit}${set.per_hand ? " each hand" : ""}`);
  if (set.rpe !== null) bits.push(`RPE ${num(set.rpe)}`);
  if (set.rir !== null) bits.push(`${num(set.rir)} RIR`);
  return `${set.kind === "warmup" ? "warmup: " : ""}${bits.join(" · ")}`;
}

// How much of the planned distance Garmin recorded across the linked activities. A fact for the athlete to read, not a verdict.
export function distanceFacts(session) {
  if (session.category !== "run" || !session.links?.length || !session.distanceMi) return null;
  const miles = session.links.reduce((sum, link) => sum + (link.miles || 0), 0);
  if (!miles) return null;
  return { actual: miles, planned: session.distanceMi, share: miles / session.distanceMi };
}

// One honest state per session, in this order: what the athlete declared, then what the evidence shows, then where it sits in time.
// "No record yet" is deliberately not "missed": missing data never means a missed workout. A shorter-than-planned run is still just "Garmin linked":
// distance is shown beside it as a fact, because shorter does not mean failed.
export function sessionState(session, today) {
  if (session.status === "skipped") return { key: "skipped", text: "Skipped", ok: false, note: "You said you skipped it" };
  if (session.status === "completed") return { key: "done", text: "Completed", ok: true, note: "You said you did it" };
  if (session.evidence === "garmin_linked" || session.evidence === "gym_recorded") {
    const what = session.evidence === "garmin_linked" ? "Garmin linked" : "Gym logged";
    const detail = session.evidence === "gym_recorded" && session.partial ? " · partial" : "";
    return { key: "evidence", text: `${what}${detail}`, ok: true, note: "Evidence is recorded. It is not a declaration that the session is complete." };
  }
  if (session.date > today) return { key: "upcoming", text: "Upcoming", ok: false, note: "Not yet due" };
  if (session.date === today) return { key: "today", text: "Today", ok: false, note: "Due today" };
  return { key: "unrecorded", text: "No record yet", ok: false, note: "No link or gym log. That is not the same as missed." };
}

// Totals across a session's linked Garmin activities. Pace is derived from total distance and time, as the dashboard did before.
export function recordedRun(session) {
  if (session.category !== "run" || !session.links?.length) return null;
  const miles = session.links.reduce((sum, l) => sum + (l.miles || 0), 0);
  const minutes = session.links.reduce((sum, l) => sum + (l.minutes || 0), 0);
  const hrs = session.links.filter((l) => l.avgHr);
  return {
    miles: miles || null,
    minutes: minutes || null,
    paceMinPerMile: miles && minutes ? minutes / miles : null,
    avgHr: hrs.length ? Math.round(hrs.reduce((s, l) => s + l.avgHr, 0) / hrs.length) : null,
    name: session.links.map((l) => l.name || l.type).join(", ")
  };
}

// What the athlete said about a run, from journal notes on its linked activities. These are the athlete's reports, never Garmin measurements.
export function athleteReport(session) {
  const notes = (session.links || []).flatMap((link) => link.notes || []);
  if (!notes.length) return null;
  const highlights = notes.flatMap((n) => n.structured.highlights || []);
  const struggles = notes.flatMap((n) => n.structured.struggles || []);
  const felt = notes.map((n) => n.structured.felt).find(Boolean) || null;
  return { notes, highlights, struggles, felt };
}

// The prescription as short labelled steps: enough to know the workout without opening the full instructions.
export function coreStructure(session) {
  const { blocks, exercises } = session.structure;
  const steps = [];
  const stepName = (leaf) => ({ warmup: "Warm-up", cooldown: "Cool-down", work: "Work", recovery: "Recovery" })[leaf.kind] || label(leaf.kind);
  for (const block of blocks || []) {
    if (block.repeat) steps.push({ step: `${block.repeat} ×`, text: block.blocks.map(leafText).join("  →  ") });
    else steps.push({ step: stepName(block), text: leafText(block) });
  }
  for (const exercise of exercises || []) steps.push({ step: exercise.name, text: (exercise.work || []).map(setText).join(" · ") });
  return steps;
}

export function shortDate(text) {
  const [, month, day] = text.split("-");
  return `${Number(month)}/${Number(day)}`;
}

export function longDate(text) {
  return new Date(`${text}T12:00:00Z`).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" });
}
