# Training journal (P1-3)

The athlete's own words about a workout, saved against the Garmin activity. First production use of the secure write layer
(`docs/write-services.md`). Code: `services/journal.py`. Tests: `tests/test_journal.py`.

## What the athlete experiences

They tell ChatGPT (typed, or dictated with Wispr Flow; Corre Cortes does no speech-to-text) something like "the first seven miles felt
amazing, I was climbing hills well, but I struggled through the last five into a strong headwind, and I underfueled." ChatGPT finds the run
(from `get_training_context`), calls `add_training_note` with the words verbatim plus its interpretation, and reads back what it saved.
Later: "actually the headwind started at mile ten" becomes `correct_training_note` on the same note, not a second note. "What did I say about
fueling last month?" becomes `get_training_notes`.

## MCP tools

- `get_training_notes` (read-only): filter by `garmin_activity_id`, `note_date`, `since_date`/`until_date`, `query` (plain text, matches the
  athlete's words and their corrections), `note_id`, `limit` (1 to 50, default 20). Newest first, with corrections. With more than 5 notes the
  texts are shortened and the response says so; ask for one `note_id` to read it fully.
- `add_training_note` (write, idempotent): `text` (verbatim, up to 4000 characters), then either `garmin_activity_id` (optionally with
  `activity_date` to catch a wrong ID) or `note_date` for a note about a day, plus an optional `structured` object and a required
  `idempotency_key`. The same words for the same run or day are never saved twice, even under a different key.
- `correct_training_note` (write, idempotent): `note_id`, the athlete's words for the correction, only the structured fields that change,
  optional `clear_fields` and `expected_revision`.
- `delete_training_note` (write, high impact): proposes only, with a preview. `confirm_change` applies it after the athlete agrees. Deleting hides the
  note; the row and its history stay in the database.

The write tools are always listed (so the ChatGPT connector sees a stable tool list) and fail closed with a clear message unless writes are on.

## Data

`journal_notes` (one row per note; `original_text` can never change, enforced by a trigger), `journal_note_revisions` (append-only: create,
correct, delete, each with the athlete's words for that step and the structured values before and after). Notes link to the run by Garmin's
activity ID, not our row ID, so a re-import cannot orphan them. Notes are never hard-deleted. The tables are created by
`python -m services.admin migrate` (done in production 2026-12-07, empty). They are included in the nightly backup because they live in `data_hub.db`.

Structured fields (all optional, all validated): `rpe` 1 to 10, `felt`, `fatigue` 1 to 10, `soreness`, `weather`, `terrain`, `fueling`,
`fueling_assessment` (well_fueled, underfueled, overfueled, gi_trouble), `recovery`, `highlights`, `struggles`, `segments` (miles from the start,
checked against the run's distance) and `confidence`. They are an interpretation of the words by the assistant, never inferred from Garmin data, and
later corrections win. Any answer should quote the athlete rather than restate interpretations as facts.

## Privacy

The athlete's text and the free-text structured fields are marked sensitive: the audit log stores only their length and a short hash. The notes
themselves live in `journal_notes`.

## Dashboard

Home page: a "Training notes" section with the five newest notes. Activity page: that run's notes. Each shows the words exactly as saved, any
corrections, and the interpretation. The dashboard only reads; it never writes notes.

## Turning it on (operator steps)

Writes are off. To authorize the journal:

```bash
python backup.py                                                            # fresh backup first
python -m services.admin allow-transport mcp-stdio --scopes journal:write   # the tunnel + signed-in ChatGPT channel may write notes
python -m services.admin writes on                                          # the kill switch; `writes off` stops all writes at once
launchctl kickstart -k gui/$(id -u)/com.move2zero.tunnel                    # restart the tunnel so the new MCP code is served
```

Then refresh the connector in ChatGPT so it picks up the new tools (ChatGPT freezes a connector's tool list). To roll back: `python -m services.admin writes off`.
The loopback HTTP mode of `mcp_server.py` identifies itself differently and is never granted write scope.
