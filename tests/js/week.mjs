// Prints the dashboard's evidence for each session of a week as JSON: node --import ./tests/js/register.mjs tests/js/week.mjs 2026-12-07
import { getTrainingWeek } from "../../lib/plan.js";

const week = getTrainingWeek(process.argv[2]);
const out = {};
for (const day of week.days) for (const s of day.sessions) out[s.id] = { evidence: s.evidence, partial: s.partial };
console.log(JSON.stringify({ sessions: out, unmatched: week.days.flatMap((d) => d.unmatched.map((a) => a.garminId)) }));
