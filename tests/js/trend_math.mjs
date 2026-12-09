// Unit checks for the pure Trends helpers. Prints JSON; tests/test_trends_math.py asserts on it.
import * as m from "../../lib/trendMath.js";

const rows = [
  { date: "2026-11-23", distanceM: 1609.344 * 10 },
  { date: "2026-11-30", distanceM: 1609.344 * 20 },
  { date: "2026-12-02", distanceM: 1609.344 * 5 },
  { date: "2026-12-07", distanceM: 1609.344 * 7.05 }
];
const weeks = m.weeklyMiles(rows, "2026-12-08", 3);
const points = Array.from({ length: 40 }, (_, i) => ({ date: m.addDays("2026-10-30", i), value: i % 2 ? 40 : 60 }));
console.log(JSON.stringify({
  weeks,
  avg2: m.recentCompleteAverage(weeks, 2),
  monday: m.mondayOf("2026-12-08"),
  sunday: m.mondayOf("2026-12-13"),
  median: [m.median([3, 1, 2]), m.median([4, 1, 3, 2]), m.median([])],
  rollNull: m.rollingMean(points.slice(0, 2), 7)[1].value,
  roll: m.rollingMean(points, 7)[39].value,
  baselineNeedsData: m.priorBaseline(points.slice(0, 5), points[4].date),
  baseline: m.priorBaseline(points, points[39].date),
  months: m.monthlyMedianPace([
    { date: "2026-10-01", paceSec: 500 }, { date: "2026-10-05", paceSec: 520 }, { date: "2026-10-09", paceSec: 510 }, { date: "2026-11-01", paceSec: 400 }
  ])
}));
