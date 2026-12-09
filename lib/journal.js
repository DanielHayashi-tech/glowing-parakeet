import { queryAll } from "@/lib/db";

// Journal notes are written only through the secure write service (services/journal.py); the dashboard only reads them.
// The tables may not exist until `python -m services.admin migrate` has run, so every read checks first.

function journalReady() {
  const rows = queryAll(
    "SELECT name FROM sqlite_master WHERE name IN ('journal_notes', 'journal_note_revisions')"
  );
  return rows.length === 2;
}

function shape(rows) {
  return rows.map((row) => {
    let structured = {};
    try {
      structured = JSON.parse(row.structured_json || "{}");
    } catch {
      structured = {};
    }
    return { ...row, structured, corrections: [] };
  });
}

function attachCorrections(notes) {
  for (const note of notes) {
    note.corrections = queryAll(
      `SELECT revision, created_at, supplied_text
       FROM journal_note_revisions
       WHERE note_id = ? AND kind = 'correct'
       ORDER BY revision`,
      [note.id]
    );
  }
  return notes;
}

export function getNotesForGarminActivity(garminActivityId) {
  if (!garminActivityId || !journalReady()) {
    return [];
  }
  return attachCorrections(
    shape(
      queryAll(
        `SELECT id, note_uid, note_date, original_text, structured_json, revision, created_at, updated_at
         FROM journal_notes
         WHERE garmin_activity_id = ? AND deleted_at IS NULL
         ORDER BY id DESC`,
        [garminActivityId]
      )
    )
  );
}

export function getRecentNotes(limit = 5) {
  if (!journalReady()) {
    return { ready: false, notes: [] };
  }
  const notes = shape(
    queryAll(
      `SELECT n.id, n.note_uid, n.note_date, n.garmin_activity_id, n.original_text, n.structured_json, n.revision,
              n.created_at, n.updated_at, a.id AS activity_row_id, a.activity_name
       FROM journal_notes n
       LEFT JOIN activities a ON a.garmin_activity_id = n.garmin_activity_id
       WHERE n.deleted_at IS NULL
       ORDER BY n.note_date DESC, n.id DESC
       LIMIT ?`,
      [limit]
    )
  );
  return { ready: true, notes: attachCorrections(notes) };
}
