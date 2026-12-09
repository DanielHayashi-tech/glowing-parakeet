import Link from "next/link";

import { KindIcon } from "@/app/Icons";
import { formatPace } from "@/lib/format";
import { getNeighborPlanWeeks, getTrainingWeek, localToday, mondayOf } from "@/lib/plan";
import {
  CATEGORY_LABEL,
  PROVENANCE,
  STATUS_LABEL,
  activityLine,
  athleteReport,
  coreStructure,
  leafText,
  longDate,
  num,
  recordedRun,
  sessionState,
  setLine,
  setText,
  shortDate,
  targetText
} from "@/lib/planView";

export const metadata = {
  title: "Training week | Corre Cortes"
};

export const dynamic = "force-dynamic";

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const isRun = (activity) => /run/i.test(activity.type || "");

// The line under a chip's title: for a run with a Garmin link, what was recorded against what was planned; otherwise the plan.
function chipMeta(session) {
  const recorded = recordedRun(session);
  if (recorded?.miles && session.distanceMi) return `${num(recorded.miles)} of ${num(session.distanceMi)} mi`;
  if (recorded?.miles) return `${num(recorded.miles)} mi`;
  if (session.category === "run") return session.distanceMi ? `${num(session.distanceMi)} mi` : session.durationMin ? `${num(session.durationMin)} min` : "Run";
  if (session.category === "strength") return `${session.structure.exercises?.length || 0} exercises`;
  return session.durationMin ? `${num(session.durationMin)} min` : CATEGORY_LABEL[session.category];
}

// What a chip's status looks like without color: filled dot = a record exists, half dot = a partial record, hollow = no record (yet).
function chipState(session, state) {
  const partial = session.partial && (state.key === "evidence");
  const record = state.key === "evidence";
  return {
    cls: partial ? "is-partial" : record ? "is-ok" : state.key,
    glyph: partial ? "◐" : record ? "●" : "○",
    text: record ? (session.evidence === "gym_recorded" ? (partial ? "Partial gym log" : "Gym logged") : partial ? "Garmin linked · short of plan" : "Garmin linked") : state.text
  };
}

function Instructions({ session }) {
  const { blocks, exercises, notes } = session.structure;
  return (
    <div className="cc-instructions">
      {session.description ? <p>{session.description}</p> : null}
      {blocks?.length ? (
        <ol className="cc-steps">
          {blocks.map((block, index) =>
            block.repeat ? (
              <li key={index}>
                <strong>{block.repeat} ×</strong>
                {block.label ? ` ${block.label}` : ""}
                <ul>
                  {block.blocks.map((leaf, n) => (
                    <li key={n}>{leafText(leaf)}</li>
                  ))}
                </ul>
              </li>
            ) : (
              <li key={index}>
                {leafText(block)}
                {block.note ? <span className="cc-muted"> — {block.note}</span> : null}
              </li>
            )
          )}
        </ol>
      ) : null}
      {exercises?.length ? (
        <ul className="cc-steps">
          {exercises.map((exercise, index) => (
            <li key={index}>
              <strong>{exercise.name}</strong>
              {exercise.superset_group ? <span className="cc-muted"> · superset {exercise.superset_group}</span> : null}
              {exercise.warmup?.map((group, n) => (
                <div className="cc-muted" key={`w${n}`}>
                  warm-up: {setText(group)}
                </div>
              ))}
              {exercise.work.map((group, n) => (
                <div key={n}>{setText(group)}</div>
              ))}
              {exercise.note ? <div className="cc-muted">{exercise.note}</div> : null}
            </li>
          ))}
        </ul>
      ) : null}
      {notes ? <p className="cc-muted">{notes}</p> : null}
    </div>
  );
}

function RunResult({ session, recorded }) {
  const planned = session.distanceMi;
  return (
    <div className="cc-result" role="group" aria-label="Recorded run">
      <div className="cc-stat cc-stat-primary">
        <span className="cc-label">Distance</span>
        <div className="cc-metric-sm cc-num">
          {recorded.miles ? num(recorded.miles) : "—"}
          <small>mi</small>
        </div>
        {planned ? <span className="cc-vs">planned {num(planned)} mi</span> : null}
      </div>
      <div className="cc-stat">
        <span className="cc-label">Time</span>
        <div className="cc-metric-sm cc-num">
          {recorded.minutes ? Math.round(recorded.minutes) : "—"}
          <small>min</small>
        </div>
        {session.durationMin ? <span className="cc-vs">planned {num(session.durationMin)} min</span> : null}
      </div>
      <div className="cc-stat">
        <span className="cc-label">Avg pace</span>
        <div className="cc-metric-sm cc-num">
          {recorded.paceMinPerMile ? formatPace(recorded.paceMinPerMile) : "—"}
          <small>/mi</small>
        </div>
        <span className="cc-vs">whole run, incl. warm-up</span>
      </div>
      <div className="cc-stat">
        <span className="cc-label">Avg HR</span>
        <div className="cc-metric-sm cc-num">
          {recorded.avgHr ?? "—"}
          <small>bpm</small>
        </div>
      </div>
    </div>
  );
}

function GymRecorded({ session }) {
  const plannedIds = new Set((session.structure.exercises || []).map((exercise) => exercise.exercise_id));
  return (
    <div>
      <span className="cc-label">
        <span className="cc-source cc-source-you">You</span> Logged sets
      </span>
      {session.gym.entries.map((entry) => (
        <div key={entry.exerciseId} className="cc-lift">
          <strong>{entry.name}</strong>
          {!plannedIds.has(entry.exerciseId) ? <span className="cc-muted"> · not in the plan</span> : null}
          {entry.outcome === "skipped" ? <span className="cc-muted"> · skipped</span> : null}
          {entry.sets.map((set) => (
            <div key={set.set_no} className="cc-note">
              {set.set_no}. {setLine(set)}
            </div>
          ))}
        </div>
      ))}
      {(session.structure.exercises || [])
        .filter((exercise) => !session.gym.entries.some((entry) => entry.exerciseId === exercise.exercise_id))
        .map((exercise) => (
          <div key={exercise.exercise_id} className="cc-muted">
            {exercise.name}: not reported
          </div>
        ))}
    </div>
  );
}

function SessionPanel({ session, today }) {
  const state = sessionState(session, today);
  const recorded = recordedRun(session);
  const report = athleteReport(session);
  const steps = coreStructure(session);
  const target = targetText(session);
  const hasRecord = Boolean(recorded || session.gym);
  return (
    <article className={`cc-session cc-kind-${session.category}`}>
      <div className="cc-session-top">
        <div>
          <span className="cc-kindtag">
            <KindIcon kind={session.category} /> {CATEGORY_LABEL[session.category] || session.category}
            {session.time ? ` · ${session.time}` : ""}
          </span>
          <h3>{session.title}</h3>
          {session.purpose || session.summary ? <p className="cc-purpose">{session.purpose || session.summary}</p> : null}
        </div>
        <div className="cc-badges">
          <span className={`cc-pill ${session.planState === "proposed" ? "cc-pill-draft" : "cc-pill-plan"}`}>{session.planState === "proposed" ? "Draft plan" : "Confirmed plan"}</span>
          {session.status !== "planned" ? <span className="cc-pill cc-pill-declared">You declared: {STATUS_LABEL[session.status].toLowerCase()}</span> : null}
          <span className={`cc-pill ${session.partial && state.key === "evidence" ? "cc-pill-est" : state.ok ? "cc-pill-ok" : "cc-pill-quiet"}`} title={state.note}>
            {chipState(session, state).glyph} {chipState(session, state).text}
          </span>
        </div>
      </div>

      <div className={`cc-session-body${hasRecord ? " cc-has-record" : ""}`}>
        {hasRecord ? (
          <div className="cc-compare">
            <div className="cc-col cc-col-plan">
              <span className="cc-label">Planned · {target || "details below"}</span>
              <ul className="cc-structure">
                {steps.map((item, i) => (
                  <li key={i}>
                    <span className="cc-step">{item.step}</span>
                    <span>{item.text}</span>
                  </li>
                ))}
              </ul>
            </div>

          <div className="cc-col cc-col-actual">
            {recorded ? (
              <div>
                <span className="cc-label">
                  <span className="cc-source cc-source-garmin">Garmin</span> Recorded
                </span>
                {session.links.map((link) => (
                  <p className="cc-note cc-linkline" key={link.garminId}>
                    {link.name || link.type} · <Link className="cc-link" href={`/activities/${link.garminId}`}>Open activity →</Link>
                  </p>
                ))}
                <RunResult session={session} recorded={recorded} />
              </div>
            ) : null}

            {report ? (
              <div className="cc-callout">
                <span className="cc-label">
                  <span className="cc-source cc-source-you">You</span> Reported · not Garmin-measured
                </span>
                {report.highlights.length ? (
                  <ul>
                    {report.highlights.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                ) : null}
                {report.struggles.length ? (
                  <p className="cc-reason">
                    <strong>What changed:</strong> {report.struggles.join(" ")}
                  </p>
                ) : null}
              </div>
            ) : null}

            {session.gym ? <GymRecorded session={session} /> : null}
          </div>
          </div>
        ) : session.category !== "rest" || session.description ? (
          <div className="cc-prescription">
            <span className="cc-label">The plan{target ? ` · ${target}` : ""}</span>
            <Instructions session={session} />
            {state.key === "unrecorded" ? <p className="cc-note">Nothing linked yet. That is not the same as missed.</p> : null}
          </div>
        ) : null}

        {hasRecord ? (
          <details className="cc-disclose">
            <summary>Full instructions</summary>
            <Instructions session={session} />
          </details>
        ) : null}

        {(
          <details className="cc-disclose">
            <summary>Details and sources</summary>
            <div className="cc-disclose-body">
              {session.links?.map((link) => (
                <div key={link.garminId}>
                  <strong>Garmin activity {link.garminId}</strong> — {activityLine(link)}.
                  <br />
                  Linked: {PROVENANCE[link.provenance] || link.provenance}.{link.reason ? ` Reason saved: “${link.reason}”` : ""}
                  {link.present === false ? " This activity is no longer in the database." : ""}
                </div>
              ))}
              {report?.notes.map((note) => (
                <div key={note.note_uid}>
                  <strong>Your note, {note.note_date}</strong>
                  <p className="cc-quote">“{note.original_text}”</p>
                  {note.corrections.map((c) => (
                    <p className="cc-quote" key={c.revision}>
                      Correction: {c.supplied_text}
                    </p>
                  ))}
                </div>
              ))}
              {session.gym ? <div>Gym log {session.gym.id}, revision {session.gym.revision}, recorded {session.gym.date}. Only reported sets are shown.</div> : null}
              <dl className="cc-tech">
                <dt>Session</dt>
                <dd>
                  {session.id} · revision {session.revision}
                </dd>
                <dt>Evidence</dt>
                <dd>{session.evidence?.replace("_", " ") || "none yet"}</dd>
              </dl>
              <p>Linked Garmin data is evidence, not a declaration that you completed the plan. Reported paces and notes are your own words.</p>
            </div>
          </details>
        )}
      </div>
    </article>
  );
}

export default async function ChalkboardPage({ searchParams }) {
  const params = await searchParams;
  const now = localToday();
  const requested = typeof params?.week === "string" && DATE.test(params.week) ? params.week : null;
  const week = getTrainingWeek(requested || now);
  const { previous, next } = getNeighborPlanWeeks(week.start);
  const thisWeek = mondayOf(now);

  const pickedDay = typeof params?.day === "string" && DATE.test(params.day) && week.days.some((d) => d.date === params.day) ? params.day : null;
  const firstWithWork = week.days.find((d) => d.sessions.length || d.unmatched?.length)?.date;
  const selectedDate = pickedDay || (week.days.some((d) => d.date === now) ? now : firstWithWork || week.start);
  const selected = week.days.find((d) => d.date === selectedDate);

  const allSessions = week.days.flatMap((d) => d.sessions);
  const unmatchedRuns = week.days.flatMap((d) => d.unmatched || []).filter(isRun);
  const linkedMiles = allSessions.filter((s) => s.category === "run").flatMap((s) => s.links || []).reduce((sum, l) => sum + (l.miles || 0), 0);
  const recordedMiles = linkedMiles + unmatchedRuns.reduce((sum, a) => sum + (a.miles || 0), 0);
  const counted = allSessions.filter((s) => s.category !== "rest");
  const withEvidence = counted.filter((s) => s.evidence === "garmin_linked" || s.evidence === "gym_recorded").length;
  const partialCount = counted.filter((s) => s.partial && (s.evidence === "garmin_linked" || s.evidence === "gym_recorded")).length;
  const share = week.runMiles ? Math.min(100, Math.round((recordedMiles / week.runMiles) * 100)) : 0;
  const href = (day) => `/chalkboard?week=${week.start}&day=${day}`;

  return (
    <main className="cc-page">
      <header className="cc-pagehead cc-weekhead">
        <h1>Training week</h1>
        <div className="cc-weekrange">
          <nav className="cc-segment" aria-label="Choose a week">
            {previous ? (
              <Link href={`/chalkboard?week=${previous}`} aria-label={`Earlier week, ${previous}`}>
                ← Earlier
              </Link>
            ) : null}
            <span className="cc-segment-label" aria-current="date">
              {shortDate(week.start)} – {shortDate(week.end)}
              {week.start === thisWeek ? " · this week" : ""}
            </span>
            {next ? (
              <Link href={`/chalkboard?week=${next}`} aria-label={`Later week, ${next}`}>
                Later →
              </Link>
            ) : null}
          </nav>
          {week.start !== thisWeek ? <Link className="cc-link" href="/chalkboard">Back to this week</Link> : null}
        </div>
      </header>

      {!week.ready ? (
        <p className="cc-empty">The training plan is not set up yet, so there is nothing to show.</p>
      ) : !week.count ? (
        <p className="cc-empty">No plan is saved for this week. Ask your coach in ChatGPT to plan it; this page only shows what has been saved.</p>
      ) : (
        <>
          <section className="cc-summary-strip" aria-label="Week summary">
            <div className="cc-kind-run cc-summary-main">
              <span className="cc-label">Run miles · Garmin-recorded</span>
              <div className="cc-miles">
                <span className="cc-metric cc-num">{num(recordedMiles)}</span>
                <span className="cc-miles-of cc-num">
                  <span aria-hidden="true">/ </span>
                  <span className="cc-sr">of </span>
                  {week.runMiles ?? "—"} mi planned
                </span>
              </div>
              <div className="cc-bar cc-bar-lg" role="img" aria-label={`${num(recordedMiles)} of ${week.runMiles ?? "unknown"} planned miles recorded`}>
                <span style={{ width: `${share}%` }} />
              </div>
              <span className="cc-note">
                {week.runMiles ? `${share}% of planned miles recorded so far` : "No planned run miles to compare against"}
                {unmatchedRuns.length ? ` · includes ${unmatchedRuns.length} run${unmatchedRuns.length === 1 ? "" : "s"} not linked to a session` : ""}
              </span>
            </div>
            <div className="cc-summary-side">
              <span className="cc-label">Sessions with a record</span>
              <div className="cc-metric-sm cc-num">
                {withEvidence}
                <small>of {counted.length} planned</small>
              </div>
              <span className="cc-note">
                A Garmin link or gym log, not a finished workout
                {partialCount ? ` · ${partialCount} partial or short of plan` : ""}
              </span>
            </div>
            <div className="cc-summary-side">
              <span className="cc-label">Plan</span>
              <div>
                <span className={`cc-pill ${week.planState === "confirmed" ? "cc-pill-plan" : "cc-pill-draft"}`}>
                  {week.planState === "confirmed" ? "Confirmed" : week.planState === "proposed" ? "Draft" : "Mixed"}
                </span>
              </div>
              <span className="cc-note">Confirmed means accepted, not done.</span>
            </div>
          </section>

          <nav className="cc-days" aria-label="Days of the week">
            {week.days.map((day) => {
              const isToday = day.date === now;
              const current = day.date === selectedDate;
              const shown = day.sessions.slice(0, 3);
              const hidden = day.sessions.length - shown.length;
              const extras = (day.unmatched?.length || 0) + (day.unplannedGym?.length || 0);
              return (
                <Link
                  key={day.date}
                  href={href(day.date)}
                  className={`cc-day${current ? " cc-day-selected" : ""}${isToday ? " cc-day-today" : ""}`}
                  aria-current={current ? "date" : undefined}
                  aria-label={`${day.weekday} ${Number(day.date.slice(8))}${isToday ? ", today" : ""}${current ? ", viewing" : ""}`}
                  scroll={false}
                >
                  <span className="cc-day-head">
                    <span className="cc-day-num">{Number(day.date.slice(8))}</span>
                    <span className="cc-day-name">{day.weekday.slice(0, 3)}</span>
                    {isToday ? <span className="cc-day-tag">Today</span> : null}
                    {current ? <span className="cc-day-tag cc-day-tag-view">Viewing</span> : null}
                  </span>
                  {day.sessions.length ? (
                    shown.map((session) => {
                      const rawState = sessionState(session, now);
                      const st = chipState(session, rawState);
                      // The day header already says "Today"; only show a status that says something more specific.
                      const redundant = rawState.key === "today";
                      return (
                        <span className={`cc-chip cc-kind-${session.category}`} key={session.id}>
                          <span className="cc-chip-title">{session.title}</span>
                          <span className="cc-chip-meta">
                            <KindIcon kind={session.category} /> {chipMeta(session)}
                          </span>
                          {session.category !== "rest" && !redundant ? (
                            <span className={`cc-chip-state ${st.cls}`}>
                              <span aria-hidden="true">{st.glyph}</span> {st.text}
                            </span>
                          ) : null}
                        </span>
                      );
                    })
                  ) : (
                    <span className="cc-chip-empty">Nothing saved</span>
                  )}
                  {hidden > 0 ? <span className="cc-extra">+ {hidden} more</span> : null}
                  {extras ? <span className="cc-extra cc-extra-unplanned">+ {extras} not in plan</span> : null}
                </Link>
              );
            })}
          </nav>

          <section className="cc-detail" aria-live="polite" aria-label={`Details for ${longDate(selectedDate)}`}>
            <h2>{longDate(selectedDate)}</h2>
            {selected.sessions.length ? (
              selected.sessions.map((session) => <SessionPanel key={session.id} session={session} today={now} />)
            ) : (
              <p className="cc-muted">Nothing saved for this day. A day with no sessions is not necessarily a rest day.</p>
            )}
            {selected.unmatched?.map((activity) => (
              <article className="cc-session cc-kind-extra" key={activity.garminId}>
                <div className="cc-session-top">
                  <div>
                    <span className="cc-kindtag">Not in the plan</span>
                    <h3>{activity.name || activity.type}</h3>
                    <p className="cc-purpose">{activityLine(activity)}</p>
                  </div>
                  <span className="cc-pill cc-pill-quiet">Garmin activity, not linked</span>
                </div>
                <div className="cc-session-body">
                  <p className="cc-note">Garmin activity {activity.garminId}. It is not linked to a planned session; that can be done later in ChatGPT. <Link className="cc-link" href={`/activities/${activity.garminId}`}>Open activity →</Link></p>
                </div>
              </article>
            ))}
            {selected.unplannedGym?.map((log) => (
              <article className="cc-session cc-kind-extra" key={log.id}>
                <div className="cc-session-top">
                  <div>
                    <span className="cc-kindtag">Gym · not in the plan</span>
                  </div>
                </div>
                <div className="cc-session-body">
                  {log.entries.map((entry) => (
                    <div key={entry.exerciseId}>
                      <strong>{entry.name}</strong> {entry.outcome === "skipped" ? "skipped" : `${entry.sets.length} sets`}
                    </div>
                  ))}
                </div>
              </article>
            ))}
          </section>
        </>
      )}
    </main>
  );
}
