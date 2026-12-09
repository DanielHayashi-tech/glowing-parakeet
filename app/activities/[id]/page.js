import Link from "next/link";
import { notFound } from "next/navigation";

import { KindIcon } from "@/app/Icons";
import ActivityTimeline from "./ActivityTimeline";
import { getActivityFull, getActivityLinks, getLapRows, getTimeline } from "@/lib/activities";
import {
  KIND_LABEL, activityKind, dayLabel, formatDuration, formatHr, formatMiles, formatMinSec, formatMph, formatPaceFromSpeed,
  formatPaceMi, formatSwimPace, formatYards, isIndoor, typeLabel
} from "@/lib/activityView";
import { getNotesForGarminActivity } from "@/lib/journal";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }) {
  const { id } = await params;
  return { title: `Activity ${id} | Corre Cortes` };
}

const MILE = 1609.344;
const mi = (m) => (m ? (m / MILE).toFixed(2) : null);

// Laps that repeat the same length are worth pointing out, but Garmin labels every lap "interval" here, so this is a pattern in the recorded laps, not a recorded workout structure.
function lapPattern(laps) {
  const manual = laps.filter((l) => l.lap_trigger === "manual" && l.duration_seconds >= 60);
  const buckets = new Map();
  for (const l of manual) {
    const key = Math.round(l.duration_seconds / 10) * 10;
    buckets.set(key, [...(buckets.get(key) || []), l]);
  }
  const best = [...buckets.entries()].filter(([, ls]) => ls.length >= 3).sort((a, b) => b[1].length - a[1].length)[0];
  return best ? { count: best[1].length, seconds: best[0], laps: best[1].map((l) => l.lap_index) } : null;
}

function Stat({ label, value, unit, sub }) {
  if (value === null || value === undefined) return null;
  return (
    <div className="ad-stat">
      <span className="cc-label">{label}</span>
      <span className="cc-metric cc-num">{value}{unit ? <small>{unit}</small> : null}</span>
      {sub ? <span className="cc-note">{sub}</span> : null}
    </div>
  );
}

export default async function ActivityDetailPage({ params }) {
  const { id } = await params;
  const activityId = Number(id);
  const a = Number.isInteger(activityId) ? getActivityFull(activityId) : null;
  if (!a) notFound();

  const kind = activityKind(a.garmin_type_key, a.activity_type);
  const laps = getLapRows(a.id);
  const timeline = getTimeline(a.id);
  const notes = getNotesForGarminActivity(a.garmin_activity_id);
  const links = getActivityLinks(a.garmin_activity_id);

  const start = a.started_at_utc ? Date.parse(a.started_at_utc) : null;
  const lapMarks = laps
    .map((l) => ({ index: l.lap_index, offset: start && l.started_at_utc ? (Date.parse(l.started_at_utc) - start) / 1000 : null }))
    .filter((l) => l.offset !== null && l.offset > 5);
  const lapSum = laps.reduce((s, l) => s + (l.distance_m || 0), 0);
  const power = timeline.points.filter((p) => p.w > 0);
  const avgPower = power.length > 20 ? Math.round(power.reduce((s, p) => s + p.w, 0) / power.length) : null;

  const distanceGap = a.garmin_adjusted && a.fit_distance_m && a.distance_m ? a.distance_m - a.fit_distance_m : null;
  const noteText = notes.map((n) => n.original_text).join(" ");
  const mentionsCalibration = /calibrat/i.test(noteText) || notes.some((n) => (n.structured?.highlights || []).some((h) => /calibrat/i.test(h)));
  const pattern = lapPattern(laps);

  const pace = kind === "run" || kind === "walk" ? formatPaceMi(a.distance_m, a.duration_seconds) : null;
  const time = formatDuration(a.duration_seconds);
  const dateText = dayLabel(a.local_date);
  const clockText = a.start_time_local ? String(a.start_time_local).slice(11, 16) : null;

  return (
    <main className="cc-page ad-page">
      <p className="cc-note"><Link className="cc-link" href="/activities">← Activities</Link></p>
      <header className="ad-head">
        <span className={`ac-icon ad-icon ac-${kind}`}><KindIcon kind={kind} /></span>
        <div>
          <h1>{a.activity_name || typeLabel(a.garmin_type_key, a.activity_type)}</h1>
          <p className="cc-muted">
            {dateText}{clockText ? ` · ${clockText}` : ""} · {typeLabel(a.garmin_type_key, a.activity_type)}
            {isIndoor(a.garmin_type_key) && kind !== "strength" ? " · indoor" : ""} · from Garmin
          </p>
        </div>
      </header>

      <section className="cc-card ad-primary" aria-label="Key numbers">
        {kind === "swim" ? <Stat label="Distance" value={formatYards(a.distance_m)} /> : <Stat label="Distance" value={mi(a.distance_m)} unit="mi" />}
        <Stat label="Time" value={time} />
        {kind === "swim" ? <Stat label="Pace" value={formatSwimPace(a.distance_m, a.duration_seconds)} unit="/100 yd" /> : null}
        {kind === "bike" ? <Stat label="Speed" value={formatMph(a.distance_m, a.duration_seconds)} unit="mph" /> : null}
        {kind === "bike" && avgPower ? <Stat label="Avg power" value={avgPower} unit="W" sub="from recorded samples" /> : null}
        {pace ? <Stat label="Pace" value={pace} unit="/mi" /> : null}
        <Stat label="Avg HR" value={formatHr(a.avg_heart_rate_bpm)} unit="bpm" sub={formatHr(a.max_heart_rate_bpm) ? `max ${formatHr(a.max_heart_rate_bpm)}` : null} />
      </section>

      {distanceGap ? (
        <aside className="ad-callout" aria-label="Distance sources differ">
          <strong>Two distances were recorded for this activity.</strong>
          <p>
            Garmin&apos;s summary says <b>{mi(a.distance_m)} mi</b>. The file uploaded from the watch, and the laps inside it, total <b>{mi(a.fit_distance_m)} mi</b>
            {" "}({(Math.abs(distanceGap) / MILE).toFixed(2)} mi, {Math.abs((distanceGap / a.distance_m) * 100).toFixed(1)}% apart). Garmin marked the activity as adjusted, which usually means it corrected the distance after upload.
            {mentionsCalibration ? " Your note says the watch was not calibrated to the treadmill, which fits that." : ""}
          </p>
          <p className="cc-note">The numbers above are Garmin&apos;s summary, unchanged. Neither figure is independently verified, and nothing here has been overwritten.</p>
        </aside>
      ) : null}

      {timeline.points.length ? (
        <section className="cc-card">
          <h2>{kind === "strength" ? "Heart rate" : "Heart rate and pace"}</h2>
          <ActivityTimeline points={timeline.points} laps={lapMarks} showPace={kind !== "strength" && kind !== "swim"} />
          <p className="cc-fine">
            {timeline.total.toLocaleString("en-US")} recorded samples{timeline.step > 1 ? `, every ${timeline.step}th one plotted` : ""}. Dashed lines mark where a new lap started. Gaps mean nothing was recorded.
          </p>
        </section>
      ) : (
        <section className="cc-card"><h2>Timeline</h2><p className="cc-muted">No per-second samples were recorded for this activity, so there is no timeline to draw.</p></section>
      )}

      {links.length ? (
        <section className="cc-card">
          <h2>Planned, recorded and reported</h2>
          {links.map((l) => (
            <div key={l.session_uid} className="ad-triad">
              <div>
                <span className="cc-label">Planned · {l.session_date}</span>
                <strong>{l.title}</strong>
                <span className="cc-note">
                  {[l.target_distance_mi ? `${l.target_distance_mi} mi` : null, l.target_duration_min ? `${l.target_duration_min} min` : null].filter(Boolean).join(" · ") || "No target set"}
                </span>
              </div>
              <div>
                <span className="cc-label">Recorded by Garmin</span>
                <strong className="cc-num">{[mi(a.distance_m) ? `${mi(a.distance_m)} mi` : null, time, pace ? `${pace} /mi` : null].filter(Boolean).join(" · ")}</strong>
                <span className="cc-note">Linked: {l.provenance === "suggestion_accepted" ? "suggested, then you confirmed it" : "you confirmed it"}</span>
              </div>
              <div>
                <span className="cc-label">Reported by you</span>
                {notes.length ? <strong>{notes[0].structured?.felt ? `Felt ${String(notes[0].structured.felt).replaceAll("_", " ")}` : "Note on file"}</strong> : <span className="cc-note">No note for this activity</span>}
                <span className="cc-note">Not Garmin-verified</span>
              </div>
            </div>
          ))}
          <p className="cc-fine">A link is evidence that this activity belongs to the plan. It does not say the session was completed, and a different distance is not a failure.</p>
        </section>
      ) : null}

      {notes.length ? (
        <section className="cc-card">
          <h2>Your notes</h2>
          {notes.map((n) => (
            <div key={n.note_uid} className="ad-note">
              {n.structured?.highlights?.length ? (
                <ul className="ad-bullets">
                  {n.structured.highlights.map((h) => <li key={h}>{h}</li>)}
                </ul>
              ) : null}
              {n.structured?.struggles?.length ? (
                <ul className="ad-bullets ad-struggles">
                  {n.structured.struggles.map((h) => <li key={h}>{h}</li>)}
                </ul>
              ) : null}
              <p className="cc-note">Reported by you on {n.note_date}. Paces you report are not Garmin measurements and are kept separate from the lap table.</p>
              <details>
                <summary>Your original words</summary>
                <p className="nu-quote">{n.original_text}</p>
                {n.corrections?.map((c) => <p key={c.revision} className="nu-quote cc-muted">Correction: {c.supplied_text}</p>)}
              </details>
            </div>
          ))}
        </section>
      ) : null}

      {laps.length ? (
        <section className="cc-card">
          <h2>Laps</h2>
          {pattern ? (
            <p>
              {pattern.count} laps of about {formatMinSec(pattern.seconds)} (laps {pattern.laps.join(", ")}) repeat the same length, which looks like repeated efforts.
              <span className="cc-note"> This is a pattern in the recorded laps. Garmin tags every lap here as &quot;interval&quot;, so it is not a recorded workout structure.</span>
            </p>
          ) : (
            <p className="cc-muted">{laps.length} laps recorded. {laps.length > 2 ? "Their lengths don't repeat, so no structure is suggested." : ""}</p>
          )}
          <details className="ad-laps">
            <summary>Lap table</summary>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Lap</th><th>Time</th><th>Distance</th><th>Pace</th><th>Avg HR</th><th>Max HR</th><th>Cadence</th><th>Trigger</th></tr></thead>
                <tbody>
                  {laps.map((l) => (
                    <tr key={l.lap_index}>
                      <td>{l.lap_index}</td>
                      <td className="cc-num">{formatDuration(l.duration_seconds) || "—"}</td>
                      <td className="cc-num">{mi(l.distance_m) ? `${mi(l.distance_m)} mi` : "—"}</td>
                      <td className="cc-num">{formatPaceFromSpeed(l.avg_speed_mps) ? `${formatPaceFromSpeed(l.avg_speed_mps)} /mi` : "—"}</td>
                      <td className="cc-num">{formatHr(l.avg_heart_rate_bpm) || "—"}</td>
                      <td className="cc-num">{formatHr(l.max_heart_rate_bpm) || "—"}</td>
                      <td className="cc-num">{l.avg_cadence_spm ? Math.round(l.avg_cadence_spm) : "—"}</td>
                      <td>{l.lap_trigger || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="cc-fine">Lap paces come from the watch&apos;s recorded speed. They are not checked against any other source.</p>
          </details>
        </section>
      ) : null}

      <details className="cc-card ad-tech">
        <summary>Technical details</summary>
        <dl>
          <dt>Garmin activity ID</dt><dd>{a.garmin_activity_id ?? "—"}</dd>
          <dt>Type</dt><dd>{a.garmin_type_key || a.activity_type} ({KIND_LABEL[kind]})</dd>
          <dt>Summary distance (Garmin)</dt><dd>{a.distance_m ? `${(a.distance_m / MILE).toFixed(3)} mi` : "—"}</dd>
          <dt>Uploaded file distance</dt><dd>{a.fit_distance_m ? `${(a.fit_distance_m / MILE).toFixed(3)} mi` : "—"}</dd>
          <dt>Sum of laps</dt><dd>{lapSum ? `${(lapSum / MILE).toFixed(3)} mi` : "—"}</dd>
          <dt>Garmin adjusted</dt><dd>{a.garmin_adjusted ? "yes" : "no"}</dd>
          <dt>Training effect</dt><dd>{[a.aerobic_training_effect ? `aerobic ${a.aerobic_training_effect}` : null, a.anaerobic_training_effect ? `anaerobic ${a.anaerobic_training_effect}` : null, a.training_effect_label].filter(Boolean).join(" · ") || "—"}</dd>
          <dt>HR zone time</dt><dd>{[1, 2, 3, 4, 5].map((z) => a[`hr_zone${z}_seconds`] ? `Z${z} ${formatDuration(a[`hr_zone${z}_seconds`])}` : null).filter(Boolean).join(" · ") || "—"}</dd>
          <dt>Device</dt><dd>{a.device_name || "—"}</dd>
          <dt>Cadence / climb</dt><dd>{[a.avg_cadence_spm ? `${Math.round(a.avg_cadence_spm)} spm` : null, a.total_ascent_m ? `${Math.round(a.total_ascent_m * 3.28084)} ft up` : null].filter(Boolean).join(" · ") || "—"}</dd>
          <dt>Row ID</dt><dd>{a.id}</dd>
        </dl>
      </details>
    </main>
  );
}
