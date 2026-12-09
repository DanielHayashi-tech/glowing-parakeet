import Link from "next/link";

import { KindIcon } from "../Icons";
import { getActivityRows, getLinkedGarminIds } from "@/lib/activities";
import {
  KIND_LABEL, activityKind, applyFilters, dayLabel, formatDuration, formatHr, formatMiles, formatPaceMi,
  isIndoor, monthKey, monthLabel, parseFilters, summaryMetrics, typeLabel
} from "@/lib/activityView";

export const metadata = { title: "Activities | Corre Cortes" };
export const dynamic = "force-dynamic";

const PAGE = 90;

function query(filters, extra = {}) {
  const merged = { ...filters, ...extra };
  const p = new URLSearchParams();
  if (merged.type) p.set("type", merged.type);
  if (merged.place) p.set("place", merged.place);
  if (merged.link) p.set("link", merged.link);
  if (merged.from) p.set("from", merged.from);
  if (merged.to) p.set("to", merged.to);
  if (merged.minMi !== null && merged.minMi !== undefined && merged.minMi !== "") p.set("min", merged.minMi);
  if (merged.maxMi !== null && merged.maxMi !== undefined && merged.maxMi !== "") p.set("max", merged.maxMi);
  if (merged.limit) p.set("limit", merged.limit);
  const text = p.toString();
  return text ? `?${text}` : "";
}

export default async function ActivitiesPage({ searchParams }) {
  const params = await searchParams;
  const filters = parseFilters(params || {});
  const limit = Math.max(PAGE, Number(params?.limit) || PAGE);
  const all = getActivityRows();
  const linkedIds = getLinkedGarminIds();
  const rows = applyFilters(all, filters, linkedIds);
  const shown = rows.slice(0, limit);
  const groups = [];
  for (const row of shown) {
    const key = monthKey(row.local_date);
    let group = groups[groups.length - 1];
    if (!group || group.key !== key) groups.push((group = { key, rows: [] }));
    group.rows.push(row);
  }
  const anyFilter = Object.values(filters).some((v) => v !== "" && v !== null);
  const counts = {};
  for (const a of all) counts[activityKind(a.garmin_type_key, a.activity_type)] = (counts[activityKind(a.garmin_type_key, a.activity_type)] || 0) + 1;

  return (
    <main className="cc-page">
      <header className="cc-pagehead">
        <div>
          <h1>Activities</h1>
          <p className="cc-muted">
            {rows.length.toLocaleString("en-US")} {anyFilter ? "matching" : "recorded"} from Garmin. Open one for laps, heart rate and any linked plan.
          </p>
        </div>
      </header>

      <nav className="ac-chips" aria-label="Activity type">
        <Link href={`/activities${query({ ...filters, type: "" })}`} aria-current={!filters.type ? "true" : undefined}>All <span>{all.length}</span></Link>
        {Object.entries(KIND_LABEL).filter(([k]) => counts[k]).map(([k, label]) => (
          <Link key={k} href={`/activities${query({ ...filters, type: k })}`} aria-current={filters.type === k ? "true" : undefined}>
            <KindIcon kind={k} /> {label} <span>{counts[k]}</span>
          </Link>
        ))}
      </nav>

      <details className="ac-more" open={Boolean(filters.place || filters.link || filters.from || filters.to || filters.minMi !== null || filters.maxMi !== null)}>
        <summary>More filters</summary>
        <form method="get" className="ac-form">
          {filters.type ? <input type="hidden" name="type" value={filters.type} /> : null}
          <label>Setting
            <select name="place" defaultValue={filters.place}>
              <option value="">Any</option><option value="outdoor">Outdoor</option><option value="indoor">Indoor / treadmill / gym</option>
            </select>
          </label>
          <label>Plan link
            <select name="link" defaultValue={filters.link}>
              <option value="">Any</option><option value="linked">Linked to a planned session</option><option value="unlinked">Not linked</option>
            </select>
          </label>
          <label>From <input type="date" name="from" defaultValue={filters.from} /></label>
          <label>To <input type="date" name="to" defaultValue={filters.to} /></label>
          <label>Min miles <input type="number" step="0.1" min="0" name="min" defaultValue={filters.minMi ?? ""} /></label>
          <label>Max miles <input type="number" step="0.1" min="0" name="max" defaultValue={filters.maxMi ?? ""} /></label>
          <div className="ac-form-actions">
            <button type="submit" className="button-link primary">Apply</button>
            <Link className="button-link" href="/activities">Clear</Link>
          </div>
        </form>
      </details>

      {!rows.length ? (
        <div className="cc-empty">No activities match these filters. <Link className="cc-link" href="/activities">Clear them</Link>.</div>
      ) : (
        groups.map((group) => (
          <section key={group.key} className="ac-month">
            <h2 className="cc-section-title">{monthLabel(group.key)} <span className="cc-note">· {group.rows.length}{rows.length > shown.length && group === groups[groups.length - 1] ? "+" : ""}</span></h2>
            <ul className="ac-list">
              {group.rows.map((a) => {
                const kind = activityKind(a.garmin_type_key, a.activity_type);
                const metrics = summaryMetrics(a);
                return (
                  <li key={a.activity_id}>
                    <Link href={`/activities/${a.activity_id}`} className={`ac-row ac-${kind}`}>
                      <span className="ac-icon"><KindIcon kind={kind} /></span>
                      <span className="ac-id">
                        <strong>{a.activity_name || typeLabel(a.garmin_type_key, a.activity_type)}</strong>
                        <span className="cc-note">
                          {dayLabel(a.local_date)} · {typeLabel(a.garmin_type_key, a.activity_type)}{isIndoor(a.garmin_type_key) && kind !== "strength" ? " · indoor" : ""}
                          {linkedIds.has(a.garmin_activity_id) ? " · linked to plan" : ""}
                        </span>
                      </span>
                      <span className="ac-metrics">
                        {metrics.map((m) => (
                          <span key={m.label} className={m.label === "Distance" || m.label === "Time" ? "ac-m ac-m-key" : "ac-m"}>
                            <span className="cc-num">{m.value}{m.unit ? <small> {m.unit}</small> : null}</span>
                            <span className="ac-m-label">{m.label}</span>
                          </span>
                        ))}
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </section>
        ))
      )}

      {rows.length > shown.length ? (
        <p className="ac-more-link"><Link className="button-link" href={`/activities${query(filters, { limit: limit + PAGE })}`}>Show {Math.min(PAGE, rows.length - shown.length)} more</Link> <span className="cc-note">{shown.length} of {rows.length}</span></p>
      ) : null}

      <details className="ac-table">
        <summary>Table view ({shown.length} rows)</summary>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Date</th><th>Type</th><th>Distance</th><th>Time</th><th>Pace</th><th>Avg HR</th></tr></thead>
            <tbody>
              {shown.map((a) => (
                <tr key={a.activity_id}>
                  <td><Link href={`/activities/${a.activity_id}`}>{a.local_date}</Link></td>
                  <td>{typeLabel(a.garmin_type_key, a.activity_type)}</td>
                  <td className="cc-num">{formatMiles(a.distance_m) ? `${formatMiles(a.distance_m)} mi` : "—"}</td>
                  <td className="cc-num">{formatDuration(a.duration_seconds) || "—"}</td>
                  <td className="cc-num">{activityKind(a.garmin_type_key, a.activity_type) === "run" && formatPaceMi(a.distance_m, a.duration_seconds) ? `${formatPaceMi(a.distance_m, a.duration_seconds)} /mi` : "—"}</td>
                  <td className="cc-num">{formatHr(a.avg_heart_rate_bpm) || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </main>
  );
}
