import { queryAll } from "@/lib/db";

// Meals are written only through the secure write service (services/nutrition.py); the dashboard only reads them.
// The tables exist only after `python -m services.nutrition_admin migrate`, so every read checks first.

const NUTRIENTS = ["calories", "protein_g", "carbs_g", "fat_g"];
const RANK = { verified: 0, estimated: 1, incomplete: 2 };

export function nutritionReady() {
  const rows = queryAll(
    "SELECT name FROM sqlite_master WHERE name IN ('nutrition_meals', 'nutrition_meal_revisions')"
  );
  return rows.length === 2;
}

function parse(text, fallback) {
  try {
    return JSON.parse(text);
  } catch {
    return fallback;
  }
}

// Same rule as the Python side: add what is known, never turn unknown into zero, carry estimation and incompleteness through.
export function addTotals(list) {
  const sums = Object.fromEntries(NUTRIENTS.map((n) => [n, null]));
  let status = "verified";
  const notes = { unknown_items: [], estimated_items: [], unspecified: [] };
  const incomplete = {};
  for (const total of list) {
    for (const n of NUTRIENTS) {
      if (total[n] !== null && total[n] !== undefined) {
        sums[n] = Math.round(((sums[n] ?? 0) + total[n]) * 10) / 10;
      }
    }
    if (RANK[total.status] > RANK[status]) status = total.status;
    for (const key of Object.keys(notes)) notes[key].push(...(total[key] || []));
    for (const [n, names] of Object.entries(total.incomplete_nutrients || {})) {
      (incomplete[n] ||= []).push(...names);
    }
  }
  return { ...sums, ...notes, incomplete_nutrients: incomplete, status };
}

export function getNutritionDay(date) {
  if (!nutritionReady()) {
    return { ready: false, date, meals: [], totals: null };
  }
  const rows = queryAll(
    `SELECT id, meal_uid, meal_type, time_local, original_text, items_json, excluded_json, unspecified_json, totals_json,
            revision, garmin_activity_id
     FROM nutrition_meals
     WHERE meal_date = ? AND deleted_at IS NULL
     ORDER BY COALESCE(time_local, '99:99'), id`,
    [date]
  );
  const meals = rows.map((row) => ({
    id: row.meal_uid,
    type: row.meal_type,
    time: row.time_local,
    revision: row.revision,
    garminActivityId: row.garmin_activity_id,
    originalText: row.original_text,
    items: parse(row.items_json, []),
    excluded: parse(row.excluded_json, []),
    unspecified: parse(row.unspecified_json, []),
    totals: parse(row.totals_json, {}),
    corrections: queryAll(
      `SELECT revision, supplied_text FROM nutrition_meal_revisions
       WHERE meal_id = ? AND kind = 'correct' ORDER BY revision`,
      [row.id]
    )
  }));
  return { ready: true, date, meals, totals: meals.length ? addTotals(meals.map((m) => m.totals)) : null };
}

export function getLatestNutritionDate() {
  if (!nutritionReady()) return null;
  const row = queryAll("SELECT MAX(meal_date) AS d FROM nutrition_meals WHERE deleted_at IS NULL")[0];
  return row?.d || null;
}

export function getNeighborNutritionDates(date) {
  if (!nutritionReady()) return { previous: null, next: null };
  const previous = queryAll("SELECT MAX(meal_date) AS d FROM nutrition_meals WHERE deleted_at IS NULL AND meal_date < ?", [date])[0]?.d;
  const next = queryAll("SELECT MIN(meal_date) AS d FROM nutrition_meals WHERE deleted_at IS NULL AND meal_date > ?", [date])[0]?.d;
  return { previous: previous || null, next: next || null };
}
