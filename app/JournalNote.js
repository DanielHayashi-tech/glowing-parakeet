import Link from "next/link";

const LABELS = {
  rpe: "RPE",
  felt: "Felt",
  fatigue: "Fatigue",
  fueling_assessment: "Fueling",
  weather: "Weather",
  terrain: "Terrain",
  recovery: "Recovery"
};

function chips(structured) {
  const items = [];
  for (const [key, label] of Object.entries(LABELS)) {
    if (structured[key] !== undefined && structured[key] !== null && structured[key] !== "") {
      items.push(`${label}: ${String(structured[key]).replaceAll("_", " ")}`);
    }
  }
  if (Array.isArray(structured.soreness) && structured.soreness.length) {
    items.push(`Sore: ${structured.soreness.join(", ")}`);
  }
  return items;
}

// One journal note: the athlete's own words exactly as saved, then what was understood from them, then any corrections.
export default function JournalNote({ note, showLink = false }) {
  const summary = chips(note.structured || {});
  return (
    <article className="card">
      <div className="metric-label">
        {note.note_date}
        {note.activity_name ? ` | ${note.activity_name}` : ""}
        {note.revision > 1 ? ` | revised ${note.revision - 1}x` : ""}
      </div>
      <p className="note-text">{note.original_text}</p>
      {note.corrections?.map((correction) => (
        <p className="note-text muted" key={correction.revision}>
          Correction: {correction.supplied_text}
        </p>
      ))}
      {summary.length ? <p className="muted">{summary.join(" | ")}</p> : null}
      {showLink && note.activity_row_id ? (
        <Link href={`/activities/${note.activity_row_id}`}>Open the run</Link>
      ) : null}
    </article>
  );
}
