import Link from "next/link";

import TrendChart from "./TrendChart";
import { getAerobic, getConsistency, getMileage, getRecoveryTrends } from "@/lib/trends";

export const metadata = { title: "Trends | Corre Cortes" };
export const dynamic = "force-dynamic";

const mm = (sec) => (sec == null ? null : `${Math.floor(Math.round(sec) / 60)}:${String(Math.round(sec) % 60).padStart(2, "0")}`);
const short = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const one = (v) => (v == null ? "—" : v.toFixed(1));

function Stat({ label, value, unit, sub }) {
  return (
    <div className="tr-stat">
      <span className="cc-label">{label}</span>
      <span className="cc-metric-sm cc-num">{value}{unit ? <small>{unit}</small> : null}</span>
      {sub ? <span className="cc-note">{sub}</span> : null}
    </div>
  );
}

function Module({ id, question, children }) {
  return (
    <section className="cc-card tr-module" aria-labelledby={id}>
      <h2 id={id} className="tr-q">{question}</h2>
      {children}
    </section>
  );
}

export default async function TrendsPage({ searchParams }) {
  const params = await searchParams;
  const lo = Number(params?.hr_lo) || 135;
  const hi = Number(params?.hr_hi) || 150;
  const mileage = getMileage(12);
  const aerobic = getAerobic(Math.min(lo, hi), Math.max(lo, hi));
  const recovery = getRecoveryTrends(90);
  const consistency = getConsistency(12);

  const weekPoints = mileage.series.map((w) => ({
    date: w.start, y: w.miles, partial: !w.complete,
    marker: !w.complete && mileage.plannedMiles ? mileage.plannedMiles : undefined
  }));

  return (
    <main className="cc-page">
      <header className="cc-pagehead">
        <div>
          <h1>Trends</h1>
          <p className="cc-muted">What the recorded data shows over weeks and months. Descriptions only: no scores, predictions or plan changes.</p>
        </div>
      </header>

      <div className="tr-grid">
        <Module id="m-mileage" question="Is my running volume building?">
          <TrendChart kind="bars" unit="mi" points={weekPoints} zeroBased valueLabel="Run miles per week (Mon–Sun)" markerLabel={mileage.plannedMiles ? "Planned this week" : null}
            ariaLabel="Weekly run miles for the last 12 weeks" />
          <div className="tr-stats">
            <Stat label="Last complete week" value={one(mileage.lastComplete?.miles)} unit=" mi" sub={mileage.lastComplete ? `week of ${short(mileage.lastComplete.start)}` : null} />
            <Stat label="Week before" value={one(mileage.previousComplete?.miles)} unit=" mi" sub={mileage.previousComplete ? `week of ${short(mileage.previousComplete.start)}` : null} />
            <Stat label="Average, last 4 complete" value={one(mileage.avg4?.value)} unit=" mi" sub={mileage.avg4 ? `${mileage.avg4.weeks} weeks` : null} />
            <Stat label="This week so far" value={one(mileage.current.miles)} unit=" mi" sub={mileage.plannedMiles ? `plan: ${mileage.plannedMiles} mi (${mileage.planState})` : "no plan saved"} />
          </div>
          <p className="tr-read">
            {mileage.lastComplete && mileage.previousComplete
              ? `The last complete week was ${one(mileage.lastComplete.miles)} mi, against ${one(mileage.previousComplete.miles)} mi the week before. `
              : ""}
            The current week is still in progress, so it is drawn open and left out of every average.
          </p>
          <details className="tr-method"><summary>How this is calculated</summary>
            <p>Run miles are Garmin&apos;s activity distances for running and treadmill running, summed by local calendar week (Monday to Sunday). A week counts as complete only after its Sunday has passed. Treadmill distances are Garmin&apos;s summary values, which can differ from the recorded file when Garmin adjusts them.</p>
            <table><thead><tr><th>Week of</th><th>Miles</th><th>Runs</th><th></th></tr></thead><tbody>
              {mileage.series.map((w) => <tr key={w.start}><td>{w.start}</td><td className="cc-num">{w.miles.toFixed(2)}</td><td>{w.runs}</td><td>{w.complete ? "" : "in progress"}</td></tr>)}
            </tbody></table>
          </details>
        </Module>

        <Module id="m-aerobic" question="Am I running faster at the same heart rate?">
          <p className="tr-badge">Exploratory</p>
          <TrendChart kind="dots" unit="pace" invert points={aerobic.runs.map((r) => ({ date: r.date, y: r.paceSec, note: `${r.miles.toFixed(1)} mi at ${r.hr} bpm avg` }))} valueLabel={`Outdoor runs, avg HR ${aerobic.hrLo}–${aerobic.hrHi} bpm`}
            ariaLabel="Pace of outdoor runs within a heart-rate band over time" />
          <div className="tr-stats">
            <Stat label="Runs in band" value={aerobic.runs.length} sub={`${aerobic.minMiles}+ mi, outdoor`} />
            <Stat label="Median, last 8 weeks" value={mm(aerobic.recent.paceSec) ?? "—"} unit={aerobic.recent.paceSec ? " /mi" : ""} sub={`${aerobic.recent.n} runs`} />
            <Stat label="Median, 8 weeks before" value={mm(aerobic.earlier.paceSec) ?? "—"} unit={aerobic.earlier.paceSec ? " /mi" : ""} sub={`${aerobic.earlier.n} runs`} />
          </div>
          <p className="tr-read">
            {aerobic.recent.paceSec && aerobic.earlier.paceSec
              ? `Within ${aerobic.hrLo}–${aerobic.hrHi} bpm average heart rate, the median pace was ${mm(aerobic.recent.paceSec)}/mi over the last 8 weeks and ${mm(aerobic.earlier.paceSec)}/mi over the 8 weeks before. `
              : "Not enough runs in this heart-rate band in one of the two windows to compare them. "}
            This is a pattern in the data, not a measure of fitness: heat, hills, wind, fatigue and workout type all move pace at a given heart rate.
          </p>
          <details className="tr-method"><summary>How this is calculated</summary>
            <p>Outdoor runs of at least {aerobic.minMiles} mi whose average heart rate falls between {aerobic.hrLo} and {aerobic.hrHi} bpm. Runs Garmin marked as adjusted are left out, and so are all treadmill runs ({aerobic.treadmillExcluded} of at least {aerobic.minMiles} mi), because treadmill distance is calibrated differently. Pace is Garmin&apos;s summary time over distance. Workout types are not separated, so intervals and easy runs with a similar average heart rate are mixed. Change the band with <code>?hr_lo=130&amp;hr_hi=145</code>.</p>
            <table><thead><tr><th>Month</th><th>Runs</th><th>Median pace</th></tr></thead><tbody>
              {aerobic.months.map((m) => <tr key={m.month}><td>{m.month}</td><td>{m.runs}</td><td className="cc-num">{m.paceSec ? `${mm(m.paceSec)} /mi` : "too few runs"}</td></tr>)}
            </tbody></table>
          </details>
        </Module>

        {recovery ? (
          <Module id="m-recovery" question="How is recovery trending against my own baseline?">
            <h3 className="tr-sub">Heart-rate variability (overnight)</h3>
            <TrendChart kind="line" unit="ms" points={recovery.hrv.map((p) => ({ date: p.date, y: p.value ?? undefined, lo: p.lo ?? undefined, hi: p.hi ?? undefined, m: p.mean7 ?? undefined }))}
              valueLabel="Nightly HRV" overlayLabel="7-day average" bandLabel="Garmin balanced range" ariaLabel="Nightly heart-rate variability with Garmin's balanced range" />
            <h3 className="tr-sub">Resting heart rate</h3>
            <TrendChart kind="line" unit="bpm" points={recovery.rhr.map((p) => ({ date: p.date, y: p.value ?? undefined, base: p.base ?? undefined }))} valueLabel="Resting HR" baselineLabel="Your 28-day median" ariaLabel="Resting heart rate with a 28-day median baseline" />
            <h3 className="tr-sub">Sleep</h3>
            <TrendChart kind="line" unit="h" points={recovery.sleep.map((p) => ({ date: p.date, y: p.value ?? undefined, base: p.base ?? undefined }))} valueLabel="Hours asleep" baselineLabel="Your 28-day median" ariaLabel="Hours asleep with a 28-day median baseline" />
            <div className="tr-stats">
              <Stat label="Latest HRV" value={recovery.latest.hrv?.value ?? "—"} unit=" ms" sub={recovery.latest.hrv?.lo ? `Garmin range ${recovery.latest.hrv.lo}–${recovery.latest.hrv.hi}${recovery.latest.hrv.status ? `, status ${recovery.latest.hrv.status.toLowerCase()}` : ""}` : null} />
              <Stat label="Resting HR, 7 days" value={one(recovery.rhrMean7)} unit=" bpm" sub={recovery.rhrBase ? `your 28-day median ${one(recovery.rhrBase)}` : null} />
              <Stat label="Sleep, 7 nights" value={one(recovery.sleepMean7)} unit=" h" sub={recovery.sleepBase ? `your 28-day median ${one(recovery.sleepBase)}` : null} />
            </div>
            <p className="tr-read">
              {recovery.statusDays
                ? `Of the last ${recovery.statusDays} nights with a Garmin HRV status: ${Object.entries(recovery.statusCounts).map(([k, v]) => `${v} ${k.toLowerCase()}`).join(", ")}. `
                : ""}
              Garmin&apos;s balanced range and status are shown as Garmin reports them. No recovery score is calculated here.
            </p>
            <details className="tr-method"><summary>How this is calculated</summary>
              <p>HRV is Garmin&apos;s overnight average with Garmin&apos;s own balanced range for that day. The 7-day line is a plain average of nights that have a value. Resting heart rate and sleep are compared with your own median of the previous 28 days, drawn only when at least 10 of those days have data. Days without a reading are gaps, not zeros. Data window: last {recovery.days} days to {recovery.newest}.</p>
            </details>
          </Module>
        ) : null}

        <Module id="m-consistency" question="How consistently am I training?">
          <TrendChart kind="bars" unit="days" zeroBased points={consistency.series.map((w) => ({ date: w.start, y: w.activeDays, partial: !w.complete }))} valueLabel="Days with a recorded workout, per week" ariaLabel="Active days per week for the last 12 weeks" />
          <div className="tr-stats">
            <Stat label="Active days, last 4 complete weeks" value={consistency.complete.length ? one(consistency.complete.slice(-4).reduce((s, w) => s + w.activeDays, 0) / consistency.complete.slice(-4).length) : "—"} unit=" / wk" />
            <Stat label="Runs, last 4 complete weeks" value={consistency.complete.length ? consistency.complete.slice(-4).reduce((s, w) => s + w.runs, 0) : "—"} sub={`${consistency.complete.slice(-4).length} weeks`} />
            <Stat label="Strength sessions, last 4" value={consistency.complete.length ? consistency.complete.slice(-4).reduce((s, w) => s + w.strength, 0) : "—"} sub="from Garmin" />
          </div>
          {consistency.execution ? (
            <p className="tr-read">
              This week&apos;s plan ({consistency.execution.planState}) has {consistency.execution.planned} sessions: {consistency.execution.withEvidence} with a Garmin link or gym log and {consistency.execution.withoutRecordEarlier + consistency.execution.withoutRecordTodayOrLater} without a record ({consistency.execution.withoutRecordEarlier} on earlier days, {consistency.execution.withoutRecordTodayOrLater} today or later). Without a record is not the same as missed.
            </p>
          ) : (
            <p className="tr-read">No training plan is saved for this week, so there is nothing to compare against yet. {consistency.planFrom ? `Plans are only stored from ${consistency.planFrom} on, so there is no history of planned-versus-done yet.` : "No plan has been saved yet."}</p>
          )}
          <details className="tr-method"><summary>How this is calculated</summary>
            <p>An active day is a calendar day with at least one recorded Garmin activity other than walking. Weeks run Monday to Sunday and the week in progress is drawn open and excluded from the averages. Planned-session execution uses the same evidence rule as the Training week page: a Garmin link or gym log is evidence, a missing one is only &quot;no record yet&quot;.</p>
          </details>
        </Module>
      </div>
      <p className="cc-fine"><Link className="cc-link" href="/">Back to Today</Link></p>
    </main>
  );
}
