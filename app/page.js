import Link from "next/link";

import {
  getRecoveryDashboard
} from "@/lib/data";
import { getMileage } from "@/lib/trends";
import { formatHours } from "@/lib/format";
import { getBackupStatus, getSyncStatus } from "@/lib/ingestion";
import { getRecentNotes } from "@/lib/journal";
import { getLatestNutritionDate, getNutritionDay } from "@/lib/nutrition";
import { CERTAINTY_CLASS, CERTAINTY_LABEL, MEAL_LABEL, certainty, dayCertainty, grams, kcal, macroShares } from "@/lib/nutritionView";
import { addDays as addDay, getTrainingWeek, localToday } from "@/lib/plan";
import { KindIcon, RangeBar } from "@/app/Icons";
import { formatPace } from "@/lib/format";
import { CATEGORY_LABEL, athleteReport, coreStructure, longDate, num, recordedRun, sessionState, shortDate, shortText, targetText } from "@/lib/planView";

export const dynamic = "force-dynamic";

const isRun = (activity) => /run/i.test(activity.type || "");

function delta(current, previous, digits, unit) {
  if (current == null || previous == null) return null;
  const diff = Number((current - previous).toFixed(digits));
  if (diff === 0) return `same as 7-day avg`;
  return `${diff > 0 ? "▲" : "▼"} ${Math.abs(diff).toFixed(digits)}${unit ? ` ${unit}` : ""} vs 7-day avg`;
}

// Earlier-this-week facts only. Today's sessions and activities are already in the Today section, so nothing here repeats them.
// Nothing here claims a workout was missed.
function notable(week, today) {
  const items = [];
  const sessions = week.days.flatMap((d) => d.sessions);
  const waiting = sessions.filter((s) => s.category !== "rest" && s.date < today && s.status === "planned" && s.evidence === "none_yet");
  if (waiting.length) {
    items.push(
      <>
        {waiting.length === 1 ? "One earlier session has" : `${waiting.length} earlier sessions have`} no Garmin link or gym log yet:{" "}
        {waiting.map((s, i) => (
          <span key={s.id}>
            {i ? ", " : ""}
            <Link className="cc-link" href={`/chalkboard?week=${week.start}&day=${s.date}`}>{s.title} ({shortDate(s.date)})</Link>
          </span>
        ))}
        . Tell your coach what happened; this does not mean missed.
      </>
    );
  }
  const loose = week.days.flatMap((d) => d.unmatched || []).filter((a) => a.date < today);
  if (loose.length) {
    items.push(
      <>
        {loose.length} earlier Garmin {loose.length === 1 ? "activity" : "activities"} not linked to a planned session:{" "}
        {loose.map((a, i) => (
          <span key={a.garminId}>
            {i ? ", " : ""}
            <Link className="cc-link" href={`/activities/${a.garminId}`}>{a.name || a.type} ({shortDate(a.date)})</Link>
          </span>
        ))}
        .
      </>
    );
  }
  return items;
}

// Session-specific wording for a session with nothing linked. "No result linked" only when Garmin has an unlinked run recorded that day;
// otherwise it is simply "no record yet". Neither is "missed", and nothing is matched by proximity, distance or title.
function noRecordText(session, looseToday) {
  if (session.category === "run") return looseToday.some(isRun) ? "No result linked" : "No record yet";
  if (session.category === "strength") return "No gym log yet";
  return "No record yet";
}

function Hero({ session, today, week, looseToday }) {
  const state = sessionState(session, today);
  const noRecord = noRecordText(session, looseToday);
  const recorded = recordedRun(session);
  const report = athleteReport(session);
  const steps = coreStructure(session).slice(0, 4);
  return (
    <section className={`td-hero cc-kind-${session.category}`} aria-labelledby="h-hero">
      <div className="td-hero-left">
        <span className="cc-kindtag">
          <KindIcon kind={session.category} /> Today · {CATEGORY_LABEL[session.category]}
        </span>
        <h2 id="h-hero">{session.title}</h2>
        {session.purpose || session.summary ? <p className="td-purpose">{shortText(session.purpose || session.summary, 130)}</p> : null}
        {recorded ? (
          <div className="td-hero-metrics">
            <div>
              <div className="cc-metric cc-num">
                {recorded.miles ? num(recorded.miles) : "—"}
                <small>mi</small>
              </div>
              <span className="cc-vs">{session.distanceMi ? `of ${num(session.distanceMi)} planned` : "recorded"}</span>
            </div>
            <div>
              <div className="cc-metric cc-num">
                {recorded.minutes ? Math.round(recorded.minutes) : "—"}
                <small>min</small>
              </div>
              <span className="cc-vs">{recorded.paceMinPerMile ? `${formatPace(recorded.paceMinPerMile)} /mi avg` : "time"}</span>
            </div>
            {recorded.avgHr ? (
              <div>
                <div className="cc-metric cc-num">
                  {recorded.avgHr}
                  <small>bpm</small>
                </div>
                <span className="cc-vs">avg heart rate</span>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="td-hero-metrics">
            <div>
              <div className="cc-metric cc-num">{targetText(session) || "Planned"}</div>
              <span className="cc-vs">planned · {noRecord}</span>
              {session.category === "run" && looseToday.some(isRun) ? <span className="cc-vs">Garmin recorded {looseToday.filter(isRun).map((a) => `${num(a.miles || 0)} mi`).join(" and ")} today (below). It is not linked to this session.</span> : null}
            </div>
          </div>
        )}
        <p className="td-hero-sub" style={{ marginTop: 14 }}>
          <span className="cc-pill">{state.key === "today" || state.key === "upcoming" ? noRecord : state.text}</span>
          <span className="cc-pill">{week.planState === "confirmed" ? "Confirmed plan" : "Draft plan"}</span>
          <Link className="cc-link" href={`/chalkboard?week=${week.start}&day=${today}`}>
            Open plan →
          </Link>
          {session.links?.map((link) => (
            <Link key={link.garminId} className="cc-link" href={`/activities/${link.garminId}`}>
              Open activity →
            </Link>
          ))}
        </p>
      </div>
      <div className="td-hero-right">
        {report ? (
          <div className="td-hero-quote">
            <span className="cc-label">In your words · not Garmin-measured</span>
            {report.highlights[0] ? <p style={{ margin: "2px 0" }}>{shortText(report.highlights[0], 190)}</p> : null}
            {report.struggles[0] ? <p style={{ margin: "6px 0 0", color: "var(--hero-ink-2)" }}>{shortText(report.struggles[0], 150)}</p> : null}
          </div>
        ) : steps.length ? (
          <div>
            <span className="cc-label">The plan</span>
            <ul className="cc-structure">
              {steps.map((item, i) => (
                <li key={i}>
                  <span className="cc-step" style={{ color: "var(--hero-ink-2)" }}>{item.step}</span>
                  <span>{shortText(item.text, 90)}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </section>
  );
}

export default function HomePage() {
  const today = localToday();
  const week = getTrainingWeek(today);
  const recovery = getRecoveryDashboard();
  const { freshness } = getSyncStatus();
  const backup = getBackupStatus();
  const notes = getRecentNotes(1);
  const mileage = getMileage(8);

  const planned = week.ready && week.count > 0;
  const days = week.days;
  const todays = (days.find((d) => d.date === today)?.sessions || []).filter((s) => s.category !== "rest");
  const primary = todays.find((s) => s.evidence === "garmin_linked") || todays[0];
  const others = todays.filter((s) => s !== primary);
  const looseToday = days.find((d) => d.date === today)?.unmatched || [];
  const upcoming = planned
    ? days.flatMap((d) => d.sessions).filter((s) => s.date > today && s.category !== "rest" && s.status === "planned" && s.evidence === "none_yet")
    : [];
  const next = upcoming[0];

  const allSessions = days.flatMap((d) => d.sessions).filter((s) => s.category !== "rest");
  const withEvidence = allSessions.filter((s) => s.evidence === "garmin_linked" || s.evidence === "gym_recorded").length;
  const recordedMiles =
    days.flatMap((d) => d.sessions).filter((s) => s.category === "run").flatMap((s) => s.links || []).reduce((sum, l) => sum + (l.miles || 0), 0) +
    days.flatMap((d) => d.unmatched || []).filter(isRun).reduce((sum, a) => sum + (a.miles || 0), 0);
  const share = week.runMiles ? Math.min(100, Math.round((recordedMiles / week.runMiles) * 100)) : 0;

  const meals = getNutritionDay(today);
  const latestFood = meals.ready && !meals.meals.length ? getLatestNutritionDate() : null;
  const dayKind = meals.meals?.length ? dayCertainty(meals.meals) : null;
  const latest = recovery?.latest;
  const recDays = recovery?.days.slice(-30) || [];
  const heads = planned ? notable(week, today) : [];
  const rawNote = notes.ready ? notes.notes[0] : null;
  // The focal workout card already quotes the athlete's note when its activity is the one linked to today's session, so don't repeat it below.
  const heroNotes = new Set((primary?.links || []).map((l) => l.garminId));
  const note = rawNote && !heroNotes.has(rawNote.garmin_activity_id) ? rawNote : null;
  const dayLabel = (iso) => (iso === today ? "Today" : iso === addDay(today, 1) ? "Tomorrow" : longDate(iso).split(",")[0]);

  return (
    <main className="cc-page">
      <header className="cc-pagehead">
        <div>
          <h1>{longDate(today)}</h1>
        </div>
        <nav className="cc-segment" aria-label="Quick links">
          <Link href={`/chalkboard?week=${week.start}&day=${today}`}>Today&rsquo;s plan</Link>
          <Link href="/nutrition">Nutrition</Link>
          <Link href="/activities">Activities</Link>
        </nav>
      </header>

      {freshness.stale ? (
        <div className="stale-banner" role="status">
          {freshness.lastSuccessAt
            ? `Garmin data was last synced ${freshness.hoursSince < 48 ? `${Math.round(freshness.hoursSince)} hours` : `${Math.round(freshness.hoursSince / 24)} days`} ago. Recent activities may be missing.`
            : "No successful Garmin sync has been recorded yet."}
        </div>
      ) : null}
      {backup.needsAttention && backup.state !== "offsite_failed" ? (
        <div className="stale-banner" role="status">
          Backups need attention: {backup.message} <Link href="/ingestion">Details</Link>
        </div>
      ) : null}

      <div className="td-grid">
        {primary ? (
          <Hero session={primary} today={today} week={week} looseToday={looseToday} />
        ) : (
          <section className="td-hero" aria-labelledby="h-hero">
            <div className="td-hero-left">
              <span className="cc-label">Today</span>
              <h2 id="h-hero">{planned ? "Nothing is planned today" : "No plan saved for this week"}</h2>
              <p className="td-purpose">{next ? `Next up: ${next.title}, ${dayLabel(next.date)}.` : "Ask your coach in ChatGPT to plan the week."}</p>
            </div>
          </section>
        )}
        {others.length || looseToday.length ? (
          <section className="td-12 td-also-row" aria-label="Also today" style={{ gridColumn: "span 12", display: "grid", gap: 8 }}>
            {looseToday.map((a) => (
              <div key={a.garminId} className="td-mini cc-kind-extra">
                <KindIcon kind="run" />
                <div>
                  <strong>{a.name || a.type}</strong>
                  <span className="cc-note">{num(a.miles || 0)} mi · {Math.round(a.minutes || 0)} min{a.avgHr ? ` · avg HR ${a.avgHr}` : ""}</span>
                </div>
                <span className="cc-pill cc-pill-quiet">Recorded · not linked to a plan</span>
                <Link className="cc-link" href={`/activities/${a.garminId}`}>Open activity →</Link>
              </div>
            ))}
            {others.map((s) => {
              const st = sessionState(s, today);
              return (
                <div key={s.id} className={`td-mini cc-kind-${s.category}`}>
                  <KindIcon kind={s.category} />
                  <div>
                    <strong>{s.title}</strong>
                    <span className="cc-note">{CATEGORY_LABEL[s.category]} · {targetText(s) || "planned"} · on today&rsquo;s schedule</span>
                  </div>
                  <span className={`cc-pill ${st.ok ? "cc-pill-ok" : "cc-pill-quiet"}`}>{st.key === "today" ? noRecordText(s, looseToday) : st.text}</span>
                  <Link className="cc-link" href={`/chalkboard?week=${week.start}&day=${today}`}>Open plan →</Link>
                </div>
              );
            })}
          </section>
        ) : null}

        <section className="cc-card td-7" aria-labelledby="h-nut">
          <h2 id="h-nut">Nutrition today</h2>
          {meals.ready && meals.meals.length ? (
            <>
              <div className="nu-cal">
                {dayKind !== "verified" ? <span className="nu-approx" title="Approximate" aria-label="Approximate">≈</span> : null}
                {kcal(meals.totals.calories)}
                <small>kcal</small>
              </div>
              <div className="td-macro" role="img" aria-label="Share of counted calories from carbs, protein and fat">
                {macroShares(meals.totals).map((m) => (
                  <span key={m.key} className={`nu-c-${m.key}`} style={{ width: `${m.pct}%` }} />
                ))}
              </div>
              <div className="td-legend">
                {macroShares(meals.totals).map((m) => (
                  <span key={m.key}>
                    <i className={`nu-c-${m.key}`} />
                    {m.name} <strong>{grams(m.g)}</strong>
                  </span>
                ))}
              </div>
              <p className="cc-note" style={{ marginTop: 12 }}>
                {meals.meals.length} {meals.meals.length === 1 ? "entry" : "entries"} logged · <span className={`cc-pill ${CERTAINTY_CLASS[dayKind]}`}>{CERTAINTY_LABEL[dayKind]}</span> ·{" "}
                <Link className="cc-link" href={`/nutrition?date=${today}`}>
                  Meal details →
                </Link>
              </p>
            </>
          ) : (
            <>
              <p className="cc-muted">Nothing logged yet today. An empty day is unknown, not zero.</p>
              {latestFood ? <p><Link className="cc-link" href={`/nutrition?date=${latestFood}`}>Last logged: {latestFood} →</Link></p> : null}
            </>
          )}
        </section>

        <section className="cc-card td-5 td-next" aria-labelledby="h-next">
          <h2 id="h-next">Next up</h2>
          {next ? (
            <Link href={`/chalkboard?week=${week.start}&day=${next.date}`} className={`cc-kind-${next.category}`} style={{ display: "block" }}>
              <span className="td-next-day">{dayLabel(next.date)} · {shortDate(next.date)}</span>
              <h3>{next.title}</h3>
              <div className="cc-metric-sm cc-num">{targetText(next) || CATEGORY_LABEL[next.category]}</div>
              {next.purpose || next.summary ? <p className="cc-note" style={{ margin: "8px 0 0" }}>{shortText(next.purpose || next.summary, 120)}</p> : null}
            </Link>
          ) : (
            <p className="cc-muted">{planned ? "No more planned sessions this week." : "Ask your coach in ChatGPT to plan the week."}</p>
          )}
          {upcoming.length > 1 ? <p className="cc-note" style={{ marginTop: 12 }}>Then {upcoming.slice(1, 3).map((s) => `${s.title} (${dayLabel(s.date)})`).join(", ")}</p> : null}
        </section>

        <section className="cc-card td-7" aria-labelledby="h-rec">
          <h2 id="h-rec">Recovery{latest ? ` · ${shortDate(latest.iso)}` : ""}</h2>
          {latest ? (
            <div className="td-rec">
              <div className="td-rec-tile">
                <span className="cc-label">Sleep</span>
                <div className="cc-metric-sm cc-num">{formatHours(latest.sleepHours)}</div>
                <span className="td-delta">{delta(latest.sleepHours, recovery.priorSleepHours, 1, "h")}</span>
                <RangeBar values={recDays.map((d) => d.sleepHours)} unit="h" digits={1} label="Sleep" />
              </div>
              <div className="td-rec-tile">
                <span className="cc-label">Resting HR</span>
                <div className="cc-metric-sm cc-num">{latest.restingHr ?? "—"}<small>bpm</small></div>
                <span className="td-delta">{delta(latest.restingHr, recovery.priorRestingHr, 0, "bpm")}</span>
                <RangeBar values={recDays.map((d) => d.restingHr)} unit="bpm" label="Resting HR" />
              </div>
              <div className="td-rec-tile">
                <span className="cc-label">HRV overnight</span>
                <div className="cc-metric-sm cc-num">{latest.hrv ?? "—"}<small>ms</small></div>
                <span className="td-delta">{delta(latest.hrv, recovery.priorHrv, 0, "ms")}</span>
                {latest.hrvStatus ? <span className={`cc-pill ${/balanced/i.test(latest.hrvStatus) ? "cc-pill-ok" : "cc-pill-caution"}`}>Garmin: {latest.hrvStatus.toLowerCase()}</span> : null}
                <RangeBar values={recDays.map((d) => d.hrv)} unit="ms" label="HRV" band={latest.hrvLow && latest.hrvHigh ? [latest.hrvLow, latest.hrvHigh] : null} />
              </div>
              <div className="td-rec-tile">
                <span className="cc-label">Body battery at wake</span>
                <div className="cc-metric-sm cc-num">{latest.bodyBatteryAtWake ?? "—"}</div>
                <span className="td-delta">{delta(latest.bodyBatteryAtWake, recovery.priorBodyBattery, 0, "")}</span>
                <RangeBar values={recDays.map((d) => d.bodyBatteryAtWake)} unit="" label="Body battery" />
              </div>
            </div>
          ) : (
            <p className="cc-muted">No recovery data synced yet.</p>
          )}
        </section>

        <section className="cc-card td-5" aria-labelledby="h-week">
          <h2 id="h-week">This week</h2>
          {planned ? (
            <>
              <div className="td-week-row">
                <div className="cc-metric cc-num cc-kind-run">
                  {num(recordedMiles)}
                  <small>of {week.runMiles ?? "—"} mi planned · Garmin-recorded</small>
                </div>
              </div>
              <div className="cc-bar cc-kind-run" aria-hidden="true">
                <span style={{ width: `${share}%` }} />
              </div>
              <div className="td-pips" role="img" aria-label={`${withEvidence} of ${allSessions.length} sessions have a Garmin link or gym log`}>
                {allSessions.map((s) => (
                  <span key={s.id} className={`td-pip cc-kind-${s.category}${s.evidence === "garmin_linked" || s.evidence === "gym_recorded" ? " is-ok" : ""}`} />
                ))}
              </div>
              <p className="cc-note" style={{ margin: 0 }}>
                {withEvidence} of {allSessions.length} sessions have a Garmin link or gym log · {week.planState === "confirmed" ? "confirmed plan" : "draft plan"}
              </p>
            </>
          ) : (
            <p className="cc-muted">No plan saved for this week.</p>
          )}
        </section>

        {note ? (
          <section className={`cc-card ${heads.length ? "td-7" : "td-12"}`} aria-labelledby="h-note">
            <h2 id="h-note">Latest note · {note.note_date}{note.activity_name ? ` · ${note.activity_name}` : ""}</h2>
            <p className="td-notes-excerpt">“{note.original_text}”</p>
            <p className="cc-note" style={{ margin: 0 }}>
              {note.structured.felt ? <>Felt {String(note.structured.felt).replaceAll("_", " ")} · </> : null}
              {note.activity_row_id ? <Link className="cc-link" href={`/activities/${note.activity_row_id}`}>Read the full note →</Link> : null}
            </p>
          </section>
        ) : null}

        {heads.length ? (
          <section className={`cc-card ${note ? "td-5" : "td-12"}`} aria-labelledby="h-heads">
            <h2 id="h-heads">Earlier this week</h2>
            <ul className="td-list">
              {heads.map((text, i) => (
                <li key={i}>{text}</li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>

      <section className="cc-card td-trends-preview" aria-labelledby="h-trends">
        <div className="td-trends-head">
          <h2 id="h-trends">Trends</h2>
          <Link className="cc-link" href="/trends">All trends →</Link>
        </div>
        <div className="td-trends-body">
          <div className="td-weekbars" role="img" aria-label={`Run miles for the last ${mileage.series.length} weeks`}>
            {mileage.series.map((w) => {
              const top = Math.max(...mileage.series.map((x) => x.miles), 1);
              return <span key={w.start} className={w.complete ? "" : "is-open"} style={{ height: `${Math.max(4, (w.miles / top) * 100)}%` }} title={`Week of ${w.start}: ${w.miles.toFixed(1)} mi${w.complete ? "" : " (in progress)"}`} />;
            })}
          </div>
          <p className="cc-muted" style={{ margin: 0 }}>
            {mileage.lastComplete ? <>Last complete week <strong className="cc-num">{mileage.lastComplete.miles.toFixed(1)} mi</strong>{mileage.previousComplete ? `, the week before ${mileage.previousComplete.miles.toFixed(1)} mi` : ""}. </> : null}
            This week so far <strong className="cc-num">{mileage.current.miles.toFixed(1)} mi</strong> (open bar, not yet a complete week).
          </p>
        </div>
      </section>
    </main>
  );
}
