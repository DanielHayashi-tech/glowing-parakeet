import Link from "next/link";

import { getLatestNutritionDate, getNeighborNutritionDates, getNutritionDay } from "@/lib/nutrition";
import {
  CERTAINTY_CLASS,
  CERTAINTY_LABEL,
  MEAL_LABEL,
  amountText,
  certainty,
  dayCertainty,
  grams,
  incompleteReasons,
  kcal,
  macroShares,
  mealDescription,
  shortName
} from "@/lib/nutritionView";
import { localToday } from "@/lib/plan";
import { longDate } from "@/lib/planView";

export const metadata = {
  title: "Nutrition | Corre Cortes"
};

export const dynamic = "force-dynamic";

function CertaintyPill({ totals }) {
  const c = certainty(totals);
  return <span className={`cc-pill ${CERTAINTY_CLASS[c]}`}>{CERTAINTY_LABEL[c]}</span>;
}

// The "how certain" detail for a set of meals: what was estimated and what, if anything, was genuinely left out. Stored statuses are quoted, never altered.
function Certainty({ meals }) {
  const estimated = [...new Set(meals.flatMap((m) => m.totals.estimated_items || []))].map(shortName);
  const uncounted = meals.flatMap((m) => [...(m.totals.unknown_items || []), ...Object.entries(m.totals.incomplete_nutrients || {}).flatMap(([n, names]) => names.map((name) => `${name} (${n.replace("_g", "")})`))]);
  const noted = [...new Set(meals.flatMap((m) => m.totals.unspecified || []))];
  return (
    <div className="nu-more-body">
      {estimated.length ? (
        <div>
          <strong>Estimated</strong> — quantities or nutrient values were not weighed or taken from a label:
          <p style={{ margin: "4px 0 0" }}>{estimated.join(", ")}.</p>
        </div>
      ) : null}
      {uncounted.length ? (
        <div>
          <strong>Left out of the numbers</strong> — no usable amount or value:
          <ul>{[...new Set(uncounted)].map((name) => <li key={name}>{name}</li>)}</ul>
        </div>
      ) : (
        <div>Every logged food has an amount and values, even where they are estimates, so none is left out of the totals.</div>
      )}
      {noted.length ? (
        <div>
          <strong>Also noted</strong> — saved with the meal as unknown:
          <ul>{noted.map((text) => <li key={text}>{text}</li>)}</ul>
        </div>
      ) : null}
    </div>
  );
}

function Meal({ meal }) {
  const reasons = incompleteReasons(meal.totals);
  const c = certainty(meal.totals);
  const hasNotes = meal.items.some((item) => item.note) || meal.corrections.length || meal.originalText;
  return (
    <details className="nu-meal">
      <summary>
        <span className="nu-meal-title">
          {MEAL_LABEL[meal.type] || meal.type}
          {meal.time ? <span className="nu-time">{meal.time}</span> : null}
          <CertaintyPill totals={meal.totals} />
        </span>
        <span className="nu-right">
          <span className="nu-kcal">
            {c !== "verified" && meal.totals.calories != null ? "≈ " : ""}
            {kcal(meal.totals.calories)}
            <small> kcal</small>
          </span>
          <span className="nu-macros-line">
            C {grams(meal.totals.carbs_g)} · P {grams(meal.totals.protein_g)} · F {grams(meal.totals.fat_g)}
          </span>
        </span>
        <span className="nu-desc">{mealDescription(meal)}</span>
      </summary>
      <div className="nu-body">
        {c === "partly_counted" && reasons.length ? <p className="cc-note">Partly counted, so these numbers leave something out: {reasons.join("; ")}.</p> : null}
        <ul className="nu-items">
          {meal.items.map((item) => (
            <li className="nu-item" key={item.key}>
              <span className="nu-item-name">
                {shortName(item.name)}
                {item.status === "unknown" ? " · amount unknown" : item.status === "estimated" ? " · estimated" : ""}
              </span>
              <span className="nu-item-amt">{amountText(item)}</span>
              <span className="nu-item-nums">
                <strong>{kcal(item.nutrients?.calories)} kcal</strong>
                <span>
                  C {grams(item.nutrients?.carbs_g)} · P {grams(item.nutrients?.protein_g)} · F {grams(item.nutrients?.fat_g)}
                </span>
              </span>
            </li>
          ))}
        </ul>
        {meal.excluded.length ? <p className="cc-note">Not eaten or replaced: {meal.excluded.map((e) => (e.replaced_by ? `${e.name} (→ ${e.replaced_by})` : e.name)).join(", ")}</p> : null}
        {hasNotes ? (
          <details className="nu-more">
            <summary>Notes, your words and sources{meal.corrections.length ? ` · ${meal.corrections.length} correction${meal.corrections.length === 1 ? "" : "s"}` : ""}</summary>
            <div className="nu-detail">
              <div>
                <h4>What you said</h4>
                <p className="nu-quote">“{meal.originalText}”</p>
                {meal.corrections.map((correction) => (
                  <p className="nu-quote" key={correction.revision}>
                    <em>Correction:</em> {correction.supplied_text}
                  </p>
                ))}
              </div>
              {meal.items.some((item) => item.note) ? (
                <div>
                  <h4>How each food was estimated</h4>
                  {meal.items
                    .filter((item) => item.note)
                    .map((item) => (
                      <p key={item.key} className="nu-quote">
                        <strong>{shortName(item.name)}:</strong> {item.note}
                      </p>
                    ))}
                </div>
              ) : null}
              <div>
                <h4>Stored status</h4>
                <p className="nu-quote">
                  {meal.totals.status}
                  {meal.totals.unspecified?.length ? ` · noted as unknown: ${meal.totals.unspecified.join("; ")}` : ""}
                  {meal.revision > 1 ? ` · revision ${meal.revision}` : ""}
                </p>
              </div>
            </div>
          </details>
        ) : null}
      </div>
    </details>
  );
}

export default async function NutritionPage({ searchParams }) {
  const params = await searchParams;
  const requested = typeof params?.date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(params.date) ? params.date : null;
  const date = requested || getLatestNutritionDate() || localToday();
  const day = getNutritionDay(date);
  const { previous, next } = getNeighborNutritionDates(date);
  const c = day.meals.length ? dayCertainty(day.meals) : null;

  return (
    <main className="cc-page">
      <header className="cc-pagehead">
        <div>
          <h1>Nutrition</h1>
          <p className="cc-muted">{longDate(date)}</p>
        </div>
        <nav className="cc-segment" aria-label="Choose a day">
          {previous ? (
            <Link href={`/nutrition?date=${previous}`} aria-label={`Earlier day, ${previous}`}>
              ← {previous.slice(5)}
            </Link>
          ) : null}
          {next ? (
            <Link href={`/nutrition?date=${next}`} aria-label={`Later day, ${next}`}>
              {next.slice(5)} →
            </Link>
          ) : null}
        </nav>
      </header>

      {!day.ready ? (
        <p className="cc-empty">Nutrition logging is not set up yet, so there is nothing to show.</p>
      ) : !day.meals.length ? (
        <p className="cc-empty">No meals logged for {date}. A day with nothing logged has unknown totals, not zero.</p>
      ) : (
        <>
          <section className="cc-card nu-summary" aria-label="Day total">
            <div>
              <span className="cc-label">{day.meals.length === 0 ? "No entries logged" : `${day.meals.length} ${day.meals.length === 1 ? "entry" : "entries"} logged`}</span>
              <div className="nu-cal">
                {c !== "verified" ? <span className="nu-approx" title="Approximate">≈</span> : null}
                {kcal(day.totals.calories)}
                <small>kcal</small>
              </div>
            </div>
            <div>
              <div className="nu-legend-big">
                {macroShares(day.totals).map((m) => (
                  <div key={m.key}>
                    <span className="cc-label">
                      <i className={`nu-c-${m.key}`} />
                      {m.name}
                    </span>
                    <div className="cc-metric-sm cc-num">
                      {m.g == null ? "—" : Math.round(m.g)}
                      <small>g</small>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </section>
          <p className="nu-approxline">
            <span className={`cc-pill ${CERTAINTY_CLASS[c]}`}>{CERTAINTY_LABEL[c]}</span>
            <span>
              {c === "verified"
                ? "Label or weighed values throughout."
                : c === "estimated"
                  ? "Totals are approximate: some portions are estimates."
                  : "Some foods have no usable amount and are left out of the totals."}
            </span>
          </p>
          <details className="nu-more">
            <summary>How certain are these numbers?</summary>
            <Certainty meals={day.meals} />
          </details>
          <h2 className="cc-section-title">Meals and snacks</h2>
          <div className="nu-meals">
            {day.meals.map((meal) => (
              <Meal meal={meal} key={meal.id} />
            ))}
          </div>
        </>
      )}
    </main>
  );
}
