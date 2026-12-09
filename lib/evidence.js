import rules from "../evidence_rules.json" with { type: "json" };

// The evidence rules shared with services/compare.py session_actual. Pure: no database access, so the cross-check test can run it directly.
// Words: none_yet, garmin_linked, gym_recorded, plus partial (a fact: less was done than prescribed, not a verdict).
export const PARTIAL_BELOW = rules.partial_below;
const METERS_PER_MILE = 1609.344;

const round2 = (value) => Math.round(value * 100) / 100;

// links: [{ present: boolean, distanceM: number|null }]; present is false when the Garmin activity row is missing.
function runIsPartial(session, links) {
  const present = links.filter((link) => link.present);
  if (!present.length || !session.distanceMi) return false;
  const totalM = present.reduce((sum, link) => sum + (link.distanceM || 0), 0);
  if (!totalM) return false; // distance unknown: nothing to compare
  return round2(totalM / METERS_PER_MILE) / session.distanceMi < PARTIAL_BELOW;
}

function plannedWorkingSets(exercise) {
  return (exercise.work || []).reduce((sum, group) => sum + group.sets, 0);
}

export function evidenceFor(session, links, gym) {
  if (session.category === "run" && links.length) return { evidence: "garmin_linked", partial: runIsPartial(session, links) };
  if (gym) {
    const byId = new Map(gym.entries.map((entry) => [entry.exerciseId, entry]));
    const partial = (session.structure.exercises || []).some((exercise) => {
      const entry = byId.get(exercise.exercise_id);
      if (!entry || entry.outcome === "skipped") return true;
      return entry.sets.filter((s) => s.kind === "working").length < plannedWorkingSets(exercise);
    });
    return { evidence: "gym_recorded", partial };
  }
  if (links.length) return { evidence: "garmin_linked", partial: false };
  return { evidence: "none_yet", partial: false };
}
