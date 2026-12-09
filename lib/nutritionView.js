// Presentation helpers for nutrition. Calculations stay in lib/nutrition.js and services/nutrition.py; this only words them.
// A null value means unknown and is shown as a dash, never as 0.

export const STATUS_LABEL = { verified: "Verified", estimated: "Estimated", incomplete: "Incomplete" };
export const MEAL_LABEL = {
  breakfast: "Breakfast",
  lunch: "Lunch",
  dinner: "Dinner",
  snack: "Snack",
  pre_workout: "Before workout",
  during_workout: "During workout",
  post_workout: "After workout",
  drink: "Drink"
};

export const kcal = (v) => (v === null || v === undefined ? "—" : Math.round(v).toLocaleString("en-US"));
export const grams = (v) => (v === null || v === undefined ? "—" : `${Math.round(v)} g`);

export function amountText(item) {
  if (item.amount === undefined || item.amount === null) return "no amount given";
  const unit = item.unit === "count" ? "" : ` ${item.unit}`;
  const portion = item.portion ? ` ${item.portion}` : item.unit === "count" ? " ×" : "";
  const range = item.amount_low !== undefined ? ` (${item.amount_low} to ${item.amount_high})` : "";
  return `${item.amount}${unit}${portion}${range}`.trim();
}

export function incompleteReasons(totals) {
  const reasons = [];
  if (totals.unknown_items?.length) reasons.push(`no usable amount for ${totals.unknown_items.join(", ")}`);
  if (totals.unspecified?.length) reasons.push(`not counted: ${totals.unspecified.join(", ")}`);
  for (const [nutrient, names] of Object.entries(totals.incomplete_nutrients || {})) {
    if (names.length) reasons.push(`${nutrient.replace("_g", "").replace("calories", "calorie")} unknown for ${names.join(", ")}`);
  }
  return reasons;
}

// The sentence that keeps a partial total honest: counted numbers are a floor, not what was eaten.
export function totalsCaveat(totals) {
  if (totals.status === "incomplete") {
    const reasons = incompleteReasons(totals);
    return `Incomplete: these are the minimum counted, not everything eaten${reasons.length ? ` (${reasons.join("; ")})` : ""}.`;
  }
  if (totals.status === "estimated") return `Includes estimates (${[...new Set(totals.estimated_items)].join(", ")}), so treat the numbers as approximate.`;
  return null;
}

// What to show for certainty. The stored status is untouched; this only decides wording.
//  partly_counted: something genuinely has no usable amount or nutrient value, so the numbers leave it out.
//  estimated: every food is counted but some quantities or values are estimates (this includes a stored "incomplete" that only carries a note about unknown restaurant weights).
//  verified: label or weighed values throughout.
export function certainty(totals) {
  const uncounted = Boolean(totals.unknown_items?.length) || Object.values(totals.incomplete_nutrients || {}).some((names) => names.length);
  if (uncounted) return "partly_counted";
  if (totals.status === "estimated" || totals.status === "incomplete") return "estimated";
  return "verified";
}

export const CERTAINTY_LABEL = { verified: "Verified", estimated: "Estimated", partly_counted: "Partly counted" };
export const CERTAINTY_CLASS = { verified: "cc-pill-ok", estimated: "cc-pill-est", partly_counted: "cc-pill-caution" };

// Day certainty is the weakest meal certainty.
export function dayCertainty(meals) {
  const order = ["verified", "estimated", "partly_counted"];
  return meals.map((m) => certainty(m.totals)).reduce((worst, c) => (order.indexOf(c) > order.indexOf(worst) ? c : worst), "verified");
}

// "usual oats breakfast — oats (estimated)" reads better as "oats". The full name stays in the expanded detail.
export function shortName(name) {
  const tail = String(name).split(" — ").pop();
  return tail.replace(/\s*\(estimated\)/i, "").trim();
}

export function mealDescription(meal, max = 3) {
  const names = meal.items.map((item) => shortName(item.name));
  const shown = names.slice(0, max).join(", ");
  return names.length > max ? `${shown} + ${names.length - max} more` : shown;
}

// Share of counted energy (4/4/9 kcal per gram) for the stacked bar. Shown as a proportion of what is counted, not a target.
export function macroShares(totals) {
  const parts = [
    { key: "carbs", name: "Carbs", g: totals.carbs_g, kcal: (totals.carbs_g ?? 0) * 4 },
    { key: "protein", name: "Protein", g: totals.protein_g, kcal: (totals.protein_g ?? 0) * 4 },
    { key: "fat", name: "Fat", g: totals.fat_g, kcal: (totals.fat_g ?? 0) * 9 }
  ];
  const energy = parts.reduce((sum, p) => sum + p.kcal, 0);
  return parts.map((p) => ({ ...p, pct: energy ? Math.round((p.kcal / energy) * 100) : 0 }));
}
