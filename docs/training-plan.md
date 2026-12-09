# Training plan and chalkboard

Status 2026-12-07: stage 1 is live in production (migration 0010, scope training_plan:write granted, planner empty). Stage 2 (below) is built and tested but NOT migrated and its scope is NOT granted.

The idea: ChatGPT is the coach and the interface. The app stores and validates what was prescribed and shows it. It never decides what to prescribe.

## Existing architecture (what this builds on)

- Garmin ingestion (hourly launchd `com.move2zero.sync`) writes SQLite `data_hub.db`. Untouched by this work.
- `mcp_server.py` serves read tools and write tools over stdio via the tunnel. Write tools go through the secure write framework in `services/`: fail-closed
  auth config, per-transport scopes re-read on every call, validation, idempotency keys, redacted append-only audit, propose-then-confirm, `BEGIN IMMEDIATE`
  transactions and an SQLite authorizer limiting each handler to its declared tables.
- Journal (`0008`) and nutrition (`0009`) are live. Each feature has its own migration run by an explicit admin command.
- The Next.js dashboard reads SQLite directly (`lib/*.js`) and never writes.

## Journal check for the Dec 6 run (Garmin ID 25311931010)

- Activity linkage: the activity exists locally (Austin Running, 2026-12-06, 15.05 mi) and notes link by Garmin ID. A scratch copy with a clearly labelled TEST note
  linked correctly and showed on the activity page under "Training notes" with the date and the exact text. Production has 0 notes; the real note is left for the
  athlete to dictate. Nothing was written to production.
- Issue seen again: the activity page shows average pace as `8.58 /mi` (decimal minutes) instead of about `8:35`. This is backlog B-1. Fixed in Stage 2: the activity list, detail page and lap table now use the shared `formatPace`
  (regression test `tests/test_pace_format.py`).

## Schema (migration `0010_training_plan`)

- `training_exercises`: stable identity (`x_xxxxxxxx`), name key, category, muscle groups, unilateral. Identity is immutable.
- `training_sessions`: stable id (`s_xxxxxxxx`), week start (Monday), date, optional local time, sort order (several sessions per day), category
  (run, strength, mobility, cross_training, rest), subtype, title, description, purpose, target duration and distance, intensity, planned RPE, validated JSON
  `structure`, a one-line summary, `status` (planned, completed, skipped, modified), `plan_state` (proposed, confirmed), revision, soft-delete timestamp.
- `training_session_revisions`: append-only before/after for create, update, status, confirm, replace, with the reason and the athlete's own words.
- Triggers block deleting sessions or exercises and editing revisions.

Run structure is a list of blocks. A block is warmup, work, recovery, cooldown, steady or rest with distance, duration or "run to N mi total", effort, a pace range
(seconds per mile), heart rate range and RPE range; or a repeat group (`repeat` plus inner `blocks`). Example: Tuesday 9 mi is a 2 mi easy warmup, 4 x (8 min
threshold, 2 min recovery jog), cooldown to 9 mi total. Strength structure is a list of exercises with warmup and working set groups, reps or a range or a hold,
weight and unit, per hand and per side flags, RPE or RIR, rest, superset letter. No new workout type needs a schema change.

## What the code does not do

No mileage rule, no pace table, no strength progression, no readiness score. `get_training_week` returns `coordination_facts`: where heavy lower-body lifting
and plyometrics sit next to runs (same day, day before, day after). They are facts. ChatGPT interprets them.

## MCP surface

- Read: `get_training_week(date?)` returns the Monday-to-Sunday week, the focus day in full ("what am I training tomorrow?"), planned run miles and a reading guide;
  `get_planned_workout(session_id)` returns one session with its revision history.
- Write (scope `training_plan:write`): `save_week_plan` (saved as proposed by default; refuses a week that already has sessions unless `replace`),
  `update_planned_session` (reschedule, edit, status; a confirmed prescription that changes becomes `modified`; repeated identical change is a no-op),
  `confirm_week_plan`. Retries with the same idempotency key replay and never duplicate. A session is never marked completed unless called with that status.

## Dashboard

`/chalkboard`: Monday-to-Sunday columns on desktop, one column on narrow screens. Each session is a card with category, time, title, targets, a Proposed badge for
drafts and a status badge for skipped, completed or modified. Click to expand the full prescription. Past and future weeks that have a saved plan are linked. It
only displays.

## Staged plan and acceptance tests

1. Stage 1 (built): plan, structure, MCP read and write, chalkboard. Acceptance: tests in `tests/test_plan.py` (49) cover validation, the Tuesday threshold and a
   squat session round trip, several sessions a day, revisions, proposed versus confirmed, idempotent retries, rollback, scope separation, kill switch, MCP end
   to end. Rehearsed on a scratch copy of production with a labelled TEST week; page rendered.
2. Stage 2: Garmin matching. Match by date, type and metrics; never auto-attach an ambiguous candidate; manual linking by conversation; show completed, partial,
   skipped, unmatched. Acceptance: an unambiguous run links, two candidates on one day stay unlinked and are listed, an unplanned run shows as unmatched.
3. Stage 3: strength actuals (manually reported sets, planned versus done), PR and progression history per exercise. Acceptance: a reported set is stored against
   the exercise identity and appears in history.
4. Stage 4: conversational revision flows beyond update and confirm, plus optional Hevy import.

## Production steps that need explicit approval (none have been run)

1. Verified backup: `python backup.py`.
2. `python -m services.plan_admin migrate`, then `python -m services.plan_admin status`.
3. Restart the tunnel (`com.move2zero.tunnel`) and refresh the ChatGPT connector so it sees the five new tools.
4. Grant the scope: `python -m services.admin allow-transport mcp-stdio --scopes journal:write,nutrition:write,training_plan:write`.

Rollback: the tables are new, so rolling back means ignoring them; do not drop them automatically. Revoke by re-running step 4 without `training_plan:write`
or with `python -m services.admin writes off`.


---

# Stage 2: planned versus actual, gym sets, strength history

Status: built and tested. Production still has no actuals tables; nothing was migrated, granted or created there.

## What the data can support (Garmin inspection)

- Reliable for comparison: Garmin session distance and duration, average heart rate, the `local_date`, and the activity type. Lap-level reps and recoveries are reliable
  only when Garmin labelled the laps (`warmup`, `interval`, `recovery`, `cooldown`) or the manual-lap pattern is clear; `workout_structure.analyze` already decides this and is reused.
- Not reliable: lap distances on treadmill or adjusted activities (flagged, paces called approximate); average heart rate on very short reps (not compared).
- Real finding: an easy 9 mile "Base" run is one Garmin "interval" lap at 8:30, the right length for a 9 mile threshold plan but not that workout. Distance alone no longer
  makes a candidate "likely"; planned repetition pace is checked against the detected reps (`PACE_CONFLICT_SECONDS`), and a plan with repeats needs visible intervals.
- Garmin strength activities carry duration and heart rate only, no sets. Sets exist only when the athlete reports them.

## Schema (migration `0011_training_actuals`, additive)

- `training_activity_links`: planned session to Garmin activity id, provenance (`athlete_confirmed` or `suggestion_accepted`), the athlete's words, who and when. Unlinking ends the
  row (kept). A partial unique index allows one active link per Garmin activity; a session may have several. No foreign key into `activities`, so ingestion is unaffected.
- `training_strength_logs`: a gym session, optionally tied to a planned session (one active log per session), so history works without a plan. `training_strength_entries`: one per
  exercise (performed or skipped). `training_strength_sets`: one row per set (warmup or working, reps or hold seconds, weight and unit, per hand, per side, RPE, RIR); unknown is NULL.
  `training_strength_log_revisions`: append-only before and after with the athlete's words. Logs and links cannot be deleted.

## Behavior

- Nothing links automatically. `get_planned_vs_actual` lists conservative candidates (same day, compatible type, not already linked) and says `likely`, `ambiguous`, `possible_mismatch` or `none`;
  adjacent-day activities are listed apart. Linking is an explicit call after the athlete agrees. It changes neither Garmin data nor the session's status.
- Three things stay separate: `declared_status` (what the athlete said), `evidence` (a linked activity or recorded sets), and the prescription. No evidence is "none yet", never "missed".
- Run comparison: distance, duration, pace and heart rate versus targets; repetition-by-repetition results only when the detected count equals the planned count, otherwise withheld with the reason.
  Shorter than 90 percent of target distance is reported as a fact (`PARTIAL_BELOW`), not a verdict.
- Strength comparison, per exercise: `as_prescribed`, `differs` (with set-level facts), `incomplete`, `skipped`, `not_reported` (the athlete did not mention it: not the same as skipped) or
  `unplanned`. Per-hand versus total loading and lb versus kg are never compared across.
- Dictation: sets arrive as `{repeat: 3, reps: 6, weight_value: 275, weight_unit: "lb"}` and are stored as three sets. A correction (`edits`: update, delete, add, skip by exercise and set number)
  revises the same record; a repeated identical correction is a no-op.
- History: last performed, sessions, weekly sets, calculated load (reps x weight, labelled calculated), personal records with explicit definitions (`heaviest_weight`, `best_set_load`,
  `estimated_1rm_epley` marked as an estimate, `most_reps_unweighted`), running and lifting frequency by week. No progression recommendations anywhere.
- Coaching context: `get_training_context` gains a short `training_plan` block (this week's evidence counts, unresolved matches, unmatched activities, last gym sessions).

## MCP tools

New read: `get_planned_vs_actual`, `get_strength_history`. New write (scope `training_actuals:write`): `link_garmin_activity`, `record_strength_session`, `correct_strength_session`.
The 19 earlier tools keep their names, arguments and definitions (golden file `tests/fixtures/mcp_tools_v19.json`); additive result fields are listed in `docs/mcp-server.md`.

## Chalkboard

Each session card shows Proposed or Confirmed, "Garmin linked", "Gym recorded", "Partial" or "Shorter than planned", and Skipped; the detail view has a "What was done" block with the linked
activity (distance, time, pace, heart rate, how it was matched) or the reported sets, with unreported exercises shown as not reported. Unlinked Garmin activities and unplanned gym sessions
appear on their day as "Not in the plan", only for weeks that have a plan. Mobile layout is the same single-column CSS as before; it was not checked on a phone.

## Known limits and open matching questions

- Matching is date-first. A session moved more than two days from its activity must be rescheduled before linking.
- Several planned runs on one day with similar targets stay `ambiguous` until the athlete says which.
- A run done as two activities can be linked as two (comparison sums them); rep-level results use the longest.
- The dashboard mirrors the evidence rules in JavaScript (`lib/plan.js`); it is now cross-checked against the Python result by `tests/test_evidence_crosscheck.py` (F-1, done in Stage 3).

## Adjustable heuristics (not coaching truths)

These constants exist so the app can say something concrete. They describe when a difference is worth flagging, not what is good training. The coach (ChatGPT) and the athlete decide
what a difference means, and the raw numbers are always returned beside any flag.

- `PARTIAL_BELOW = 0.9` (`services/matching.py`, mirrored in `lib/plan.js`): a linked run under 90 percent of its target distance is flagged "shorter than planned". A planned 5 mile run
  that was 4.4 miles is flagged; that may be perfectly fine. Change it once, in `evidence_rules.json` (F-1 done).
- `PACE_CONFLICT_SECONDS = 45` (`services/matching.py`): detected repetitions more than 45 seconds per mile slower than the slowest planned work pace make an activity a conflict when
  suggesting matches. It only lowers the confidence of a suggestion; it never blocks a link the athlete asks for.
- Also fixed, same spirit: `DISTANCE_FIT = (0.8, 1.25)` and `DURATION_FIT = (0.75, 1.33)` for candidate fit, `MAX_DAYS_APART = 2` for linking, and the 1 to 10 rep limit on the estimated one-rep max.

## Follow-up items

- **F-1 (DONE in Stage 3, see below): one source of truth for evidence rules.** The Python (`services/compare.py` `session_actual`, `services/matching.py`) and JavaScript (`lib/plan.js`
  `evidenceFor`) implementations of "garmin_linked / gym_recorded / partial" can drift. Either have the dashboard read a stored or Python-computed evidence value, or add an automated
  cross-check: build a fixture database, compute evidence in Python, run the same fixture through the Next data layer (needs a small module loader for the `@/` alias, or a copy of
  the rule in a plain ES module imported by both), and fail the suite when they differ. The thresholds above should move into one shared definition at the same time.

## Production activation checklist for Stage 2 (pending; run only after explicit approval)

Current production: migration 0010, scopes `journal:write`, `nutrition:write`, `training_plan:write` on `mcp-stdio`, no clients, planner in use. Migration `0011_training_actuals` is
deliberately pending until the first real week has been planned and confirmed. The code is already in the repository; the running tunnel still serves the earlier tool set.
If the tunnel restarts before activation (for example after a reboot) it will list the 24 tools: the two new reads then say actuals are not set up, and the three new writes
refuse (scope not granted). Nothing breaks, but the ChatGPT connector will need a refresh to match.

1. Before anything: `python -m unittest discover -s tests` passes; `python backup.py --verify` is good; `python -m services.admin status` shows the three scopes and no clients.
2. Backup: `python backup.py`, then `python backup.py --verify` (database integrity and archive mirror). Record table counts and the latest migration (0010).
3. Migrate: `python -m services.actuals_admin migrate`, then `status`. Expect five new tables, all empty, migration `0011_training_actuals` recorded.
4. Check nothing else moved: row counts of every existing table unchanged (including the saved real week), `pragma integrity_check` ok, `pragma foreign_key_check` empty.
5. Restart the tunnel: `launchctl kickstart -k gui/$(id -u)/com.move2zero.tunnel`. Verify 24 tools are listed, the 19 earlier ones unchanged (`tests/test_mcp_compat.py` covers it), and
   `get_training_week`, `get_planned_vs_actual` and `get_strength_history` return without error for the real week (no links yet, so evidence is "none yet").
6. Verify `/chalkboard` still renders the real week, with no "What was done" data yet, and `/activities` shows paces as m:ss.
7. Grant the scope last: `python -m services.admin allow-transport mcp-stdio --scopes journal:write,nutrition:write,training_plan:write,training_actuals:write`. Confirm the auth file is mode 600,
   no clients were added, and exactly four scopes are present. Confirm the kill switch still works (`writes off` then `on`, or rely on the test).
8. Tell the athlete to refresh the Corre Cortes connector in ChatGPT (fresh chat), then try one read (`get_planned_vs_actual` for a real session) before any write.
9. First real use: link a real Garmin activity only after the athlete confirms it, record real gym sets only from what the athlete says, and do not create test data in production.

Rollback: never restore the database automatically. To stop new writes, remove `training_actuals:write` with the same `allow-transport` command (without it), or `python -m services.admin writes off`.
The new tables can stay in place unused. Stop and report if any step fails.


# Stage 3: conversational training intelligence

The cycle is Plan, Perform, Log, Evaluate, Adapt. ChatGPT coaches; Corre Cortes stores, validates, calculates and keeps provenance. No new tool was added: the 24 contracts are unchanged
(new optional fields only; the golden test for the original 19 stays green).

## Phase A: audit of the 24 tools against real requests (simulated on scratch copies)

Already worked without change: "What's my workout tomorrow?" (`get_training_week` with `date`), "I finished my five-mile easy run" (`get_planned_vs_actual` for the session, link after the
athlete confirms, then `update_training_session` status), "What did I squat last time?" (`get_strength_history`), "last set was five reps" (`correct_strength_session`),
"How did I do compared with Tuesday?" (`get_planned_vs_actual` with `date`), "My legs feel heavy" (`add_training_note`).

Defects and gaps found, and what was done:
- **Defect: a confirmed prescription could be changed by one call** (`update_training_session`, `save_training_week` with `replace`). Fixed: those calls now return a proposal and need
  `confirm_change` when they would change a confirmed prescription. Status updates, no-op edits and edits to drafts stay direct. Concurrency: a proposal stores a guard (the session's revision, or for a week replacement the revisions of the week's sessions) and
  `confirm_change` re-checks it inside the confirming transaction. If anything changed meanwhile the proposal is marked `stale`, nothing is applied, and a fresh proposal must be made. A retry of an
  already-applied confirm still replays the stored result.
- **Gap: exercise identity.** "squat" or "RDLs" could create a duplicate or the wrong movement. Now: names are normalized (case, plurals, `ABBREVIATIONS`: rdl, bss, ohp, db, bb);
  an exact match resolves; a related but different name ("Squat" when Back squat and Goblet squat exist) is refused with the options and ids; `new_exercise: true` creates a distinct
  movement on purpose; `exercise_id` is always exact. History queries use the same resolution.
- **Gap: unplanned vs planned association.** A plain log on a day with a waiting planned gym session is refused with a question; `unplanned: true` says it is a different workout.
  Identical unplanned logs on the same day are refused as repeats (use `correct_strength_session`).
- **Gap: no whole-week answer.** `get_planned_vs_actual` gained `week` (a date in the week) and `weeks` (1 to 12). `week` returns the prescription, declared status counts, evidence counts,
  Garmin miles counted once (split into linked and not linked), long run, gym sessions and working sets, calculated load, lower-body working sets, unaccounted sessions, unmatched
  activities, possible duplicate activities and Garmin's recovery numbers. `weeks` gives per-week running, lifting and recovery facts and works without a plan.
- **Context size.** `get_training_context` is about 19 KB. It holds recovery, weekly mileage, quality sessions and the `training_plan` block, so it is sufficient for "how is the week
  going". Detail lives in the other tools; no tool was added. If data is stale, the freshness block says so and the weekly summary says when wellness rows are missing.

## The four concepts, kept apart
planned prescription (`prescription`, `session`), athlete-declared status (`declared_status`), recorded evidence (`evidence`, `running`, `gym`), coach interpretation (never stored; the
reading guides tell ChatGPT to interpret). Missing evidence is "none yet", never "missed". Recovery numbers are Garmin's, with a note that they do not diagnose anything.

## F-1 done
`evidence_rules.json` holds the threshold. `services/matching.py` and `lib/evidence.js` both read it; `lib/plan.js` uses the pure `evidenceFor`. A link whose Garmin row is missing is now
`garmin_linked` on both sides (the dashboard used to drop it). `tests/test_evidence_crosscheck.py` runs the real `lib/plan.js` under node (alias loader in `tests/js/`) against the same
scratch database and fails on any difference.

## Acceptance flows (tests/test_acceptance_flows.py, scratch databases only)
1. `get_training_week` with `date` returns the confirmed Heavy lower session. 2. `record_strength_session` with `session_id`, `text` (the athlete's words) and entries. 3. `correct_strength_session`
with `log_id` and `edits` revises the same record (revision 2, no second log). 4. `get_strength_history` with `exercise` shows the corrected set and the original words stay in the revision.
5. `get_planned_vs_actual` with `session_id` returns suggestions and links nothing. 6. `link_garmin_activity` only after the athlete says yes. 7. The same call now shows the comparison.
8 and 9. `get_planned_vs_actual` with `week` shows planned vs Garmin miles once, gym totals and recovery. 10. `update_training_session` on a confirmed session returns a proposal;
nothing changes until `confirm_change`. 11. `add_training_note` still works. 12. The dashboard and the backend agree on evidence.

## Production activation for Stage 3
No migration. The running tunnel still serves Stage 2 code, so restart `com.move2zero.tunnel` (and any MCP process) to load the approval gate, exercise resolution, the unplanned guard and the
weekly summary, then refresh the Corre Cortes connector in ChatGPT (new optional fields `new_exercise`, `unplanned`, and the `week` and `weeks` arguments). The dashboard dev server reloaded the
shared evidence module on its own. Nothing is committed.
