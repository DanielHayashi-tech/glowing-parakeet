# Corre Cortes: Architecture Review, Feature Backlog, and AI Roadmap

Written 2026-12-07. Planning only: no application code, schema or deployment was changed.
The repository is the source of truth for "what exists". Research items are tagged
**[V]** verified on an official page, **[R]** reported by third parties, **[?]** not verified.
Raw research notes: not stored in the repo (summarized here).
The older `Roadmap.md` is untouched; it still describes the Garmin-era ideas list.

Guiding principle (unchanged): Garmin tells us what happened. The athlete tells us what Garmin
couldn't know. Together, we use both to make better training decisions.

---

## 1. What exists today (from the repository)

**Shape.** One Mac, one athlete, no cloud. SQLite file `data_hub.db` (335 MB, gitignored), raw FIT
archive `raw/garmin/archive` (147 MB, gitignored), Python 3.12 standard library only for ingestion
and the MCP server, Next.js 16 / React 19 dashboard on 127.0.0.1:3000. 170 unit tests (stdlib
`unittest`), a validator (`validate_garmin.py`) and two validation reports in `docs/reports`.

**Data in the database now.** 651 activities (373 runs, 123 strength, 51 cycling, 50 walking,
41 swimming, others), 2025-04-06 to 2026-12-06. 4,167 laps, about 1.7 M per-second samples,
612 days of wellness. One athlete row. `annotations` table exists and is empty.

**Ingestion (working, keep as is).**
- `sync_garmin_api.py`, `sync_garmin_wellness.py`, `run_sync.py`: Garmin Personal API (pull-only),
  original FIT download, wellness JSON (summary, sleep, HRV, heart rate).
- `import_garmin_fit.py`, `fit_summary.py`: parse FIT, idempotent by file hash and Garmin activity ID.
- `reprocess_workout_details.py`, `workout_structure.py`, `hr_settings.py`: laps, Garmin workout steps,
  structure classification, effort, GPS-glitch handling, HR settings.
- Scheduling: launchd `com.move2zero.sync` (hourly, on load), `com.move2zero.tunnel` (always on).
- Known behavior: a run can reach Garmin's servers after a sync; the next hourly run picks it up
  (seen 2026-12-03).

**Schema** (`schema.sql` plus `db_upgrade.py`, additive migrations): `athletes`, `data_sources`,
`source_files`, `ingestion_runs`, `ingestion_run_files`, `activities` (about 50 columns incl. Garmin
ID, local date, training effect, HR zone seconds), `laps`, `activity_samples`, `workout_steps`,
`wellness_daily` (about 30 columns), `wellness_raw` (Garmin JSON, so more fields can be extracted
later), `garmin_activity_raw`, `wellness_fetch_log`, `annotations`, `schema_migrations`.

**MCP server** (`mcp_server.py`, stdlib, hand-written MCP over stdio or Streamable HTTP):
- Two tools, both read-only: `get_training_context`, `get_workout_details`.
- DB opened read-only (enforced by SQLite). HTTP binds 127.0.0.1 and checks Host/Origin.
- **No authentication of its own.** Reached from ChatGPT through the OpenAI Secure MCP Tunnel
  (`tunnel-client`, profile in `~/.config/tunnel-client`, restricted key file).

**Web UI** (Next.js): `/` dashboard (training, recovery, latest-run map, running trend, current-week
calendar of *actual* activities), `/activities`, `/activities/[id]`, `/ingestion` (sync button).
API routes: `/api/summary`, `/api/activities`, `/api/fit-json`, `/api/ingestion`, `/api/tiles`.
The UI reads SQLite directly through `lib/data.js`; the Python and Node sides do not share a service layer.

**Other.** `docs/` has architecture, schema, Garmin notes, MCP and milestone documents.
`analytics/starter_queries.sql`. No backup job exists anywhere in the repo (finding below).

### Findings that change the plan

1. **No backup.** The database and raw archive are gitignored and unbacked. Today they can be rebuilt
   from Garmin; once nutrition, plans and notes are stored, they cannot. Backup is a prerequisite
   for any write feature.
2. **MCP is read-only by construction** (read-only SQLite handle). Write tools need a separate,
   narrow write path, not a loosened connection.
3. **No auth on the MCP server**; safety today rests on the tunnel. Adding writes raises the stakes.
4. **Two codebases read the database** (Python and Node). New write logic should live in one place
   (Python service layer), with the Next.js UI and the MCP both calling it. Otherwise business rules
   (plan revisions, macro math) will be duplicated.
5. **The athlete's side of the principle is missing.** The `annotations` table is unused, and
   `get_training_context` says so in its `missing` list. This is the cheapest high-value gap.
6. **Strength is thin.** 123 sessions are stored as duration and HR only. Garmin FIT does carry set
   messages, but they are not parsed (message 225 is not read) and, per reports **[R]**, exercise
   names and weights are often missing from Garmin files.
7. **Wellness gaps** (not fetched; Personal API availability unverified **[?]**): training readiness,
   VO2 max, training status, body weight, race predictions, acute/chronic load. Stored but not
   surfaced: stress and respiration detail inside `wellness_raw`; pulse-ox endpoint never called.

---

## 2. Feature inventory

Status: **Done**, **Partial**, **Missing**.

| Feature | Status | Notes |
|---|---|---|
| Garmin activity ingestion, FIT archive, idempotency, validation | Done | Keep untouched |
| Lap / interval / recovery analysis | Done | `get_workout_details` |
| Garmin planned steps for completed workouts | Done | `workout_steps` (history only, not a plan) |
| Quality-session / effort classification | Done | Physiological only; intent not inferred |
| Sleep, HRV, RHR, body battery, stress (daily) | Done | `wellness_daily` |
| Training readiness, VO2 max, weight, training status | Missing | Needs endpoint check |
| Lactate threshold / max HR | Partial | Read from FIT, shown with source date |
| Weekly calendar (actual only) | Partial | `getCurrentWeekCalendar`, current week, no plan |
| Weekly mileage totals | Done | MCP + dashboard |
| Training plan (planned workouts, targets) | Missing | New |
| Plan editing, revision history | Missing | New |
| Planned vs actual, completion status | Missing | Depends on plan |
| Historical weekly plans | Missing | Depends on plan |
| MCP write tools | Missing | Needs auth + write path |
| Workout journal / notes | Partial | Empty `annotations` table only |
| Structured RPE / soreness / weather extraction | Missing | |
| Nutrition logging, foods, recipes, dashboard | Missing | New |
| Fueling during/around workouts | Missing | Depends on nutrition + journal |
| Strength sets / reps / weights / PRs | Missing | Needs Hevy or FIT sets |
| Strava | Missing | Terms risk, see section 8 |
| Voice / Siri / Telegram | Missing | |
| Multi-athlete | Partial | Schema has `athlete_id`; nothing else is multi-user |
| Backup and recovery | Missing | Prerequisite |
| Audit log of writes | Missing | Prerequisite |

---

## 3. Where the AI should live (recommendation)

**Recommendation: Option D (hybrid), starting as ChatGPT + MCP and keeping the backend client-agnostic.**
Do not build a standalone agent until a spike shows ChatGPT cannot do the job.

The backend is the product: a Python service layer (plans, nutrition, notes, audit) behind one
authenticated HTTP API. MCP tools, the web portal, Telegram and Shortcuts are thin clients over it.
The LLM only interprets language and picks tools; plan edits and nutrition arithmetic are deterministic code.

### Option A: ChatGPT subscription + MCP
- No per-query API bill for chatting: ChatGPT use is covered by the plan; the custom MCP does not
  need API billing **[V]**. The Secure MCP Tunnel needs a Platform API key for the client **[V]**;
  its cost and plan availability are not stated **[?]** (it works today, so it is already set up).
- **Big open question: write tools.** OpenAI's help page says full MCP (including write tools) is
  Business and Enterprise/Edu only, and Pro gets read/fetch only (Plus is not named; a third party says
  read-only) **[V/R]**. A newer "Plugins > Add custom MCP server" path does not need Developer Mode;
  whether it permits write tools on Plus/Pro is not stated **[?]**. Everything in Phase 1 that writes
  (plan edits, meal logging) depends on this answer.
- Write tools trigger confirmation prompts, and some actions may be blocked **[V]**. Good for safety,
  friction for "log my breakfast".
- Mobile: the FAQ says custom MCP is web only **[V, may be stale]**. ChatGPT Voice can use plugins since
  2026-09-23, but custom MCP in voice is not stated, and approvals are on-screen only **[V/R]**.
- Auth options: none, OAuth, OIDC; server must be public HTTPS unless tunneled **[V]**. Tunnel limits:
  600 req/min, 120 s deadline, 10 MiB **[V]**.
- Usage caps: official Plus/Pro message limits could not be retrieved **[?]**; 5 to 50 interactions a
  day is very likely well inside Plus text limits (inference). Check Settings > Usage.
- Tool snapshot is frozen at connection; breaking tool changes need a refresh **[V]**. Plan for versioned tools.

### Option B: Local app + Amazon Bedrock inference
"Local" means the app, database and tools stay on the Mac; only prompts and tool results go to AWS
for the model. Nothing is hosted in AWS except the model call.
- Claude on Bedrock **[V]**: Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5 and others; tool use and
  prompt caching supported (Converse via `bedrock-runtime`, Messages via `bedrock-mantle`).
  Sonnet 5.5 and Haiku 5.5 may need console model-access approval.
- Price per 1M tokens in/out: Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10, Opus 5.5 $4/$20 (Anthropic
  list **[V]**; Bedrock global pricing equal, regional +10% **[R]**).
- Credentials on a Mac: IAM Identity Center short-lived login (best), or a dedicated least-privilege
  IAM user in the Keychain, plus a budget alarm. Long-lived Bedrock API keys are discouraged by AWS **[V]**.
- Needs its own client (web portal or Telegram) because it replaces ChatGPT. More code, but full
  control, real write confirmation, voice via Telegram.

### Option C: Local open-weight model
Weakest evidence **[R/?]**. 20 to 35 B models (gpt-oss-20b, Qwen 3.x, Gemma 4) can parse "two eggs
and a banana" into JSON when constrained decoding is used, but are weaker at multi-step tool loops
and at refusing to invent macros. Needs 32 GB for comfort, model churn, tool-template quirks.
Use only as an optional offline text-to-JSON fallback. Test on 50 to 100 of your own food phrases before trusting.

### Option D: Hybrid (recommended)
- Primary: ChatGPT + MCP (zero marginal LLM cost, best conversational UX, already working).
- Same backend also serves a web portal and, if needed, a small Telegram/Shortcuts agent that calls
  Bedrock (Haiku 5.5 for parsing, Sonnet 5.5 for harder turns).
- Decision gate (Phase 0 spike, about one hour): create a throwaway write tool and try it from the
  existing ChatGPT account on web and phone. Outcomes:
  1. Works with acceptable confirmation: ChatGPT is primary; no agent needed.
  2. Blocked or read-only on this plan: choose between upgrading the plan (Business is the documented
     full-MCP tier) and the Bedrock agent. Bedrock costs less than a plan upgrade at this usage (see costs).
  3. Works on web but not voice/mobile: keep ChatGPT for planning and review; add Telegram for fast logging.

### Write-tool feasibility test, 2026-12-07 (actual results)

**Tested [T] means observed in this test.** Everything else in this document remains documentation-based.

What was done: a throwaway stdio MCP server (`experiments/write_probe_mcp.py`) replaced the production server
behind the existing tunnel for about one hour. It used only a scratch database, was unarmed by default, and was
armed for the write window only. The tunnel profile was backed up first and restored afterward. The probe had one
read-only tool, one idempotent write tool and one destructive tool with a server-side two-step confirmation.

Results through the athlete's own ChatGPT account (the athlete described it as Plus; the plan tier was not
independently checked here):
- **[T] Discovery works.** After a connector refresh, all three probe tools were visible and callable.
- **[T] Write tools run.** `probe_create_record` (not read-only) created a record; the same request key returned
  the same record with `created=false` (idempotency held).
- **[T] Server-side refusal reaches the model intact.** While unarmed, the write was refused with the server's own
  message and nothing changed.
- **[T] Two-step destructive flow works.** The first delete returned `needs_confirmation`; ChatGPT asked the athlete
  and only then made the second call, which deleted the record. Final state: no live records.
- **[T] No separate ChatGPT approval prompt was observed** on the write calls. Unknown why (a remembered choice, an
  account setting or the Plugins path may all explain it). So the platform's own confirmation cannot be relied on as a safety control; the server must
  enforce its own (arming, idempotency keys, propose then confirm, audit).
- **[T] Audit trail worked.** Every call, including refused and duplicate ones, was recorded (15 rows by the end of the
  ChatGPT phase), with an argument hash and no token values.
- **[T] Production restored.** Tunnel config restored from backup, agent restarted, `/readyz` ready, production server
  running, and `get_training_context` and `get_workout_details` listed and callable (not stale). `mcp_server.py` is
  unchanged from the last commit and all 170 tests pass.
- **Charges:** no separate model API charge is known for this test, and OpenAI's pages mention none for custom
  MCP or the tunnel. This was **not verified against a bill**: the tunnel client uses a Platform API key, so check
  the Platform usage page once to confirm $0. The ChatGPT side ran under the subscription.

Not tested, still uncertain: phone and ChatGPT Voice; whether the connector survives a tool-list change without
re-adding it (the athlete refreshed it manually); behavior in a brand-new conversation after "remember my choice";
write calls larger than a few fields; a write at the same moment the hourly sync runs; any Authorization header
(none was needed over the stdio tunnel, and none was tested).

Conclusions for the architecture:
- **ChatGPT + MCP can be the primary interface for writes on this account.** Option A stands, and a standalone
  Bedrock agent is not needed to get writes. Keep Option D as a later add-on for phone, voice or fast logging.
- **Authorization model:** identity and transport are the tunnel plus the signed-in ChatGPT account; they are not
  fine-grained. Real controls live in our server: arming or write-enable switch, idempotency keys, propose then confirm
  for destructive tools, validation and an append-only audit log. Treat ChatGPT's confirmation prompts as a bonus.
- **Tool design:** keep write tools few and coarse; set `readOnlyHint` correctly; version tool names because ChatGPT
  freezes the tool list per connector.
- **Operational:** the probe replaced the production server during the test. Production should serve read and write
  tools from one server with writes gated by a switch, so no config swap is needed again.

### Sign in with ChatGPT
Official **[V]**: OpenID Connect plus PKCE for identity (name, email, picture). An optional "plan
usage" layer lets an app's model calls draw on the user's ChatGPT allowance without an API key. It
gives no conversation or memory access and no tool/connector surface. Availability: identity sign-in is a
limited trial for selected commercial partners; plan usage is for open-source partners and selected
private clients; the help page lists Go/Plus/Pro/Business while the quickstart says Plus/Pro **[V]**.
Self-serve for a private personal app is not confirmed **[?]**, so it likely needs OpenAI approval.
Verdict: not the path now. It would solve "model calls without an API bill" for a standalone app, but
ChatGPT + MCP already does that without any approval, and a single-user app does not need identity sign-in.
Revisit only if a standalone app becomes necessary and OpenAI opens it to personal projects.

---

## 4. Cost estimates (personal system, USD/month, rough)

Assumptions: about 2.5 model calls per interaction, about 3 k input and 0.5 k output tokens per call
(Bedrock math from vendor list prices; caching ignored; sparse use means the 5-minute cache rarely helps).

**Fixed costs**
- Hosting: $0 (the Mac). Storage: $0 (local; add an external or cloud backup, about $0 to $3).
- Tunnel: no separate fee stated **[?]**; needs a Platform API key, which may need a funded org **[?]**.
- ChatGPT plan: your existing plan; $0 incremental unless Business/Enterprise is needed for writes.
- Monitoring: $0 (launchd logs, existing validator).
- Nutrition data: $0 (USDA FoodData Central free, Open Food Facts free).

**Usage costs by approach** (5 / 20 / 50 interactions a day)

| Approach | 5/day | 20/day | 50/day | Notes |
|---|---|---|---|---|
| A: ChatGPT + MCP | $0 | $0 | $0 | No token charge; plan caps apply; write-tool eligibility unresolved |
| B: Bedrock Haiku 5.5 | about $0.15 | about $0.60 | about $1.50 | Fine for parsing |
| B: Bedrock Sonnet 5.5 | about $3 | about $12 | about $30 | Better for multi-step tool turns |
| C: Local model | $0 | $0 | $0 | Electricity only; reliability risk |
| D: A primary, Bedrock Haiku for Telegram | $0 to $1 | $0 to $2 | $0 to $5 | Recommended |
| OpenAI API (small models) | under $1 | under $3 | under $7 | Same ballpark; model tool support unconfirmed |

**Other usage items.** Speech-to-text: none (the athlete's own dictation tool, Wispr Flow, produces the text; Corre Cortes builds no
speech engine). For reference only, OpenAI transcription was $0.0045/min **[V]**. Telegram bot API free **[V]**.
USDA and Open Food Facts free; Spoonacular, Nutritionix, Edamam are paid or restrictive and not recommended.

Takeaway: model cost is negligible next to the plan question. Pick on reliability, not price.
Approaches that run without incremental token charges: A (subject to plan limits and write eligibility)
and C (subject to quality).

---

## 5. Nutrition data sources

- **USDA FoodData Central (primary)** **[V]**: free key, 1,000 requests/hour/IP, CC0 (data may be stored
  and cached indefinitely). Types: Foundation and SR Legacy (lab-analysed generics, best for eggs, rice,
  bananas), Branded (label data, monthly updates, self-reported so can be stale), FNDDS (mixed dishes).
- **Open Food Facts (fallback)** **[V]**: ODbL, crowdsourced, strong for barcodes, patchy quality. Limits
  15 product reads/min, 10 searches/min; custom User-Agent required; share-alike applies only if you publish derived data.
- **Not recommended:** Nutritionix (free tier ended, about $499/month **[R]**), Edamam (pricing unclear/retired **[?]**),
  FatSecret (terms unclear **[?]**), Spoonacular (cache limit of one hour).
- Existing MCP servers for FoodData Central exist **[R]**; writing two thin tools ourselves is simpler and keeps provenance in our schema.
- **Design rule:** the LLM resolves a phrase to a food candidate and quantity; a deterministic service
  fetches per-100 g values, converts units, and does all arithmetic. Every value stores source, record ID,
  serving size, `verified|estimated|user_corrected`, confidence, and fetch date. A personal "my foods"
  table overrides databases (label-verified branded foods, recipes). If USDA is down, fall back to
  cached/my-foods; if nothing matches, store an `estimated` entry flagged for correction, never silent.

---

## 6. Data model and API changes required

All additive migrations through `db_upgrade.py`; no change to existing ingestion tables.

**Plan.** `plan_weeks` (week start Monday, status, source), `plan_days`, `plan_workouts`
(type, distance, target pace and HR low/high, intensity), `plan_workout_steps` (warmup, rep, recovery,
cooldown, same shape as `workout_steps`), `plan_strength_items` (exercise, sets, reps, weight),
`plan_revisions` (who/what changed, before/after JSON, reason, timestamp, actor = chatgpt|web|telegram),
`plan_activity_links` (planned workout to Garmin activity, with match status: auto, manual, skipped).
Plans are versioned: edits create a revision, never overwrite.

**Nutrition.** `foods` (name, source, source_id, per-100 g macros, fiber, sodium, verified flag),
`food_servings`, `recipes` and `recipe_items`, `meals` (date, type, source text, idempotency key),
`meal_items` (food, grams, resolved quantity, provenance, confidence), `nutrition_daily` (derived,
rebuildable), `hydration_and_fuel_events` (time, item, carbs, caffeine, sodium, fluid, optionally linked to an activity).

**Journal.** Use `annotations` (extend with a structured payload) or a new `journal_entries`:
original text (never edited), activity link, extracted RPE, fatigue, soreness, weather, fueling, GI,
with extraction confidence and `extractor` version so notes can be re-interpreted later.

**Strength.** `exercises`, `strength_sessions`, `strength_sets` (warmup flag, reps, weight, RPE), source
= hevy|garmin|manual. Personal records computed, not stored.

**Cross-cutting.** `audit_log` (every write, actor, tool, arguments hash, result), `idempotency_keys`,
daily backup record.

**API.** One Python service layer (new modules, same repo) exposed as an authenticated local HTTP API
(token in header, loopback bind). MCP tools and the Next.js UI call it; the UI keeps reading SQLite for
existing views. Write calls go through a writer connection that is separate from the read-only MCP handle.
Check SQLite journal mode and busy timeout before the first writer exists (the sync job writes hourly).

---

## 7. Security and reliability design

- **Tool tiers.** Read tools (as today). Low-risk writes (log a meal, add a note): validated, idempotent,
  auto-allowed. Plan edits: allowed, always produce a revision and a diff in the reply. Destructive
  (delete meal, delete plan week, restore): two-step `propose` then `confirm(token)`. No tool can touch
  ingestion tables, credentials or configuration.
- **Idempotency.** Meals and journal entries carry a client key (date, meal type, hash of text);
  repeated calls return the existing record. Corrections target an entry ID, so "the rice was 250 g, not
  150" updates the existing item (and writes a revision) rather than creating a meal.
- **Validation.** Strict schemas, unit whitelist, sane ranges (for example a single item over 3 kg needs confirmation), dates inside a window.
- **Auth.** Add a bearer token to the local API and MCP HTTP mode before the first write tool. The
  tunnel stays the only exposure path; keep the existing health port and keep credentials out of logs and git.
- **Audit and history.** Append-only `audit_log` plus revision tables give "undo" and "what changed".
- **Backup.** Nightly SQLite online backup (`.backup`) to a dated file, encrypted copy off-machine,
  retention 30 days, and a restore test. Raw FIT archive is re-downloadable from Garmin only while history is available; treat it as backed-up data too.
- **Prompt injection.** Notes, food names and Garmin text are data. Tool descriptions state this; no tool
  executes instructions found in stored text.
- **Provider outages.** Nutrition API down: use cache/my-foods and mark `estimated`. Garmin down: existing stale-data banner and `freshness` field.
- **Separation.** The model never computes calories; it proposes foods and grams, code computes and stores.

---

## 8. Integrations

- **Hevy (strength).** API key needs Hevy Pro **[R]**; REST for workouts, routines, templates, body
  measurements **[R]**; no delete endpoints and retried creates can duplicate **[R]**; webhooks unverified **[?]**.
  Cleaner sets, reps and weights than Garmin FIT. Recommended strength source; use polling by "since" with idempotency on Hevy workout ID.
- **Garmin strength sets.** FIT has set messages but exercise names/weights are often absent **[R]**;
  inspect your own archive before deciding (one query over 123 sessions answers it).
- **Strava: avoid for now.** Single-player mode and rate limits are fine **[V]**, but the 2026 API
  agreement and secondary reports indicate restrictions on AI use of Strava data **[R]**; Garmin already
  provides the same activities. Get written clearance before sending Strava data to any model.
- **Telegram.** Free, long polling needs no public URL, voice notes under 20 MB **[V]**. Good second client.
- **Apple Shortcuts/Siri.** Can POST JSON with a bearer header **[V]**, but needs an endpoint reachable
  from the phone (HTTPS, Tailscale or tunnel) **[?]**. Dictation is on-device and free; send text, not audio.
- **Speech-to-text.** Not our job. The client (Wispr Flow, keyboard dictation, ChatGPT) sends text; Corre Cortes accepts text from any source.

---

## 9. Phased roadmap

I mostly agree with your preferred order, with two changes: add a small **Phase 0** (nothing safe can
write without it), and pull the **journal** forward into Phase 1 because it is cheap and is the
"athlete's side" of the guiding principle.

Complexity: S (a day or less), M (several days), L (a week or more).

### Phase 0: Foundations (before any write feature)

**P0-1 Backup and restore. DONE 2026-12-07 (local only; off-machine copy still open). See `docs/backup-and-restore.md`.** Scope: nightly SQLite `.backup`, encrypted off-machine copy, retention,
restore script. Deps: none. Complexity: S. Acceptance: backup file passes `PRAGMA integrity_check`; a restore into a scratch path reproduces row counts; failure surfaces in `/ingestion` or the sync notification.

**P0-2 Write-tool spike (decision gate). DONE 2026-12-07: passed, see "Write-tool feasibility test" in section 3.** Scope: one throwaway write tool on a scratch database
exposed through the existing tunnel; test from ChatGPT web, iOS, and Voice on the current plan. Deps: none.
Complexity: S. Acceptance: written result of what works (call, confirmation prompt, mobile, voice, tool refresh behavior) and a recorded decision between Options A, A+upgrade, B/D. Nothing from the spike is kept.

**P0-3 Service layer, write path, auth, audit. DONE 2026-12-07 (framework only). See `docs/write-services.md`.**
Delivered: `services/` package (validation, auth with a kill switch, idempotency, redacted append-only audit, propose/confirm,
scope-limited write transactions, an MCP adapter, operator CLI) and 54 tests. Created the three write-layer tables in production
(additive; no Garmin table touched). Deliberately not done: no production write operations are registered yet, no client or
transport credentials are configured (so writes are off), the MCP adapter is not wired into `mcp_server.py`, and there is no HTTP
write API yet. Those arrive with the first feature that needs them (P1-3 journal is the smallest).
Open risk carried forward: the journal mode stays `delete`, so a long write could make the Garmin sync wait; handlers must stay under about a second.

**P0-1b Off-machine encrypted backup (required, not done).** Scope: a destination (external drive or a personal cloud account; never the NODA
OneDrive), client-side encryption before upload, wired through `CORRE_BACKUP_OFFSITE_COMMAND`. Deps: P0-1, a decision on the destination.
Complexity: S to M. Acceptance: a restore from the off-machine copy alone reproduces the database and archive (rehearsed once); the copy is
unreadable without the key; the key is stored separately from the copy; a failed upload raises the existing warning notification.

**P0-1c Backup freshness monitoring. DONE 2026-12-07 (dashboard card and banner, `freshness.backup` in the MCP context, `backup.py --status`). Original scope:** Scope: surface "last good backup" and "last off-machine copy" where the athlete
already looks (`/ingestion` and a `backup` block in `get_training_context` freshness), and alert when no good backup is newer than 36 hours even if
the nightly job never ran (a Mac that stays off or asleep produces no failure notification today). Deps: P0-1. Complexity: S.
Acceptance: stopping the nightly agent for two days produces a visible warning; `--status` and the UI agree; the check is read-only.

### Phase 1: Core experience

**P1-1 Training plan model and chalkboard (highest-value next feature).** Scope: plan tables, a seed
import of the current week, a Monday to Sunday dashboard page showing planned mileage, workout type,
targets, steps, strength items; actuals from Garmin beside the plan; weekly totals; expandable day;
recovery beside training; past weeks. Reuse `getCurrentWeekCalendar` and the recovery charts.
Deps: P0-3. Complexity: L. Acceptance: any past or future week renders; planned vs actual miles per day and week are correct against Garmin totals (validator-style check); an unmatched Garmin run shows as unplanned; a missed workout shows as missed; every revision is visible.

**P1-2 Plan-management MCP tools.** Scope: `get_training_plan(week)`, `propose_plan_change(instruction-as-structured-args)`,
`apply_plan_change(token)`, `move_workout`, `replace_workout`, `rebalance_weekly_mileage(target)`,
`list_plan_revisions`, `revert_revision`. The model supplies structured arguments; code validates
(for example weekly mileage within a tolerance of the target) and returns a before/after diff. Deps: P1-1, P0-2 outcome. Complexity: M. Acceptance: "Move my threshold workout from Tuesday to Wednesday" results in one revision and the new schedule; "Change Friday to hill repeats and keep weekly mileage around 53" yields a proposal within the stated tolerance and applies only after confirmation; revert restores the exact prior plan; unknown days or ambiguous requests return a question, not a guess.

**P1-3 Journal (athlete notes). DONE 2026-12-07, writes still switched off. See `docs/journal.md`.** Delivered: add, correct and (confirmed) delete
operations, verbatim text that can never change, structured interpretation validated by code, duplicate protection, `get_training_notes` with text search,
dashboard visibility, 76 tests incl. end-to-end through the MCP server. Requires the operator steps in `docs/journal.md` before use.
Original scope and acceptance, kept for reference: Scope: `add_activity_note`, `search_notes`, link to an activity (default:
latest run if unambiguous, else ask), verbatim text stored, structured fields extracted by the client
model and validated by code (RPE 1 to 10, fatigue, soreness, weather, fueling, perceived performance),
confidence and extractor version stored; show notes on the activity page and in `get_workout_details`;
remove the "not recorded" caveat in `get_training_context` only where notes exist. Deps: P0-3.
Complexity: S to M. Acceptance: original text is preserved byte for byte; editing structured fields never alters the original; search returns notes by phrase and date range; `get_training_context` never treats a note as Garmin data (kept in a separate, labeled section).

**P1-4 / P1-5 status (2026-12-07, evening): BUILT, TESTED (387), MIGRATED, NOT ACTIVATED.** USDA search ranking fixed and covered by recorded real responses; real breakfast and lunch fixtures in `tests/fixtures/`; activation runbook in `docs/nutrition.md`. USDA client, calculation engine, saved foods and recipes, meals with revisions, five write tools and two read tools; 65 tests, 366 total passing. Details and activation steps: `docs/nutrition.md`. Remaining: install the USDA key and run one real request, migrate production after a backup, grant `nutrition:write`, restart the tunnel, refresh the connector. Open Food Facts fallback is not built.

**P1-1 status (2026-12-07): STAGE 1 BUILT, TESTED (435), NOT MIGRATED, NOT ACTIVATED.** Weekly plan with structured runs and strength, three write tools under the new `training_plan:write` scope, two read tools, and a `/chalkboard` page. Not yet built: Garmin matching and planned-versus-actual, strength actuals and PR history, conversational revision flows beyond update/confirm, Hevy. Details, staged plan and acceptance tests: `docs/training-plan.md`.

**P1-1 Stage 2 status (2026-12-07): BUILT, TESTED, NOT MIGRATED, NOT ACTIVATED.** Garmin links, planned versus actual, gym sets, strength history, five new MCP tools, chalkboard evidence. Migration `0011_training_actuals`, new scope `training_actuals:write`. See `docs/training-plan.md`, Stage 2.

**P1-4 Nutrition service and food lookup.** Scope: USDA client with cache, Open Food Facts fallback,
`foods`/`servings`/`my_foods`, unit conversion (g, oz, cup, tbsp, "large egg"), deterministic macro
calculation, provenance fields. Deps: P0-3. Complexity: M. Acceptance: 30 reference foods match USDA per-100 g values within rounding; unit tests cover conversions; API outage returns cached or `estimated` values with a flag; no value is computed by a model.

**P1-5 Conversational meal logging and corrections.** Interface: ordinary ChatGPT text messages, from typing or any dictation tool such as Wispr Flow (see "Phase 1 nutrition interface" below). No forms, no manual nutrient entry, no dedicated voice agent. Scope: tools `log_meal(items[], meal_type, date)`,
`resolve_food(text)`, `correct_meal_item`, `delete_meal` (confirmed), idempotent; saved recipes
(`save_recipe`, `log_recipe(overrides)`), personal foods. Deps: P1-4. Complexity: M to L. Acceptance: the breakfast example (four eggs, half a cup of Egg Beaters, 100 g sourdough, a banana) stores four items and one meal with provenance; "my usual protein oats" resolves to the saved recipe or asks; "the rice was 250 g, not 150" updates the existing item and records a revision; a retried call creates no duplicate; ambiguous foods are returned as choices.

**P1-6 Nutrition dashboard.** Scope: daily totals, meals and ingredients, saved recipes, weekly trend,
estimated vs verified markers, one-click correction. Deps: P1-5. Complexity: M. Acceptance: totals equal the sum of items; estimated entries are visibly flagged; editing in the UI writes the same revision and audit trail as the MCP tools.

**P1-7 Plan-aware coaching context.** Scope: add today's and this week's plan, completion status and
plan deviations to `get_training_context` while keeping it compact (current size about 16 KB; budget stays under about 18 KB). Deps: P1-1. Complexity: S. Acceptance: context size within budget; plan data labeled as plan, never mixed with Garmin actuals.

#### Phase 1 nutrition interface (decision, updated 2026-12-07)

**Plain text in, structured records out. Corre Cortes builds no speech-to-text.**
- The athlete dictates with Wispr Flow (which already transcribes very well), types, or uses any other tool. All of it arrives as an ordinary
  ChatGPT message, so the backend only ever receives text and must not care where it came from.
- Corre Cortes is responsible for interpreting that text (ChatGPT does the language understanding and calls our tools), resolving saved meals and
  quantities, and persisting structured records. No forms, no manual nutrient entry, no custom speech engine, no dedicated voice agent.
- Live voice conversation is a future enhancement, not an MVP dependency. Whether custom MCP tools work in ChatGPT Voice is untested.
- Dictation errors still happen (a brand misheard), so replies echo what was understood (items, grams, totals) and corrections are one sentence;
  low-confidence matches come back as choices, not guesses.
- No speech cost or speech infrastructure in any phase. Earlier mentions of whisper.cpp or OpenAI transcription in this document are superseded.

**Nutrition product requirements (apply to P1-4 to P1-6; not P0-3 work).** The experience must support:
1. Informal meal descriptions ("my usual protein oats", "about six ounces of ground beef with rice").
2. Saved recipes with exact ingredient quantities, resolved by name.
3. Variable quantities and ranges ("1 to 1.5 servings").
4. Partial measurements ("three-quarters of a tomato", "half a cup").
5. Ingredient substitutions that override one item without rebuilding the meal.
6. Negations ("no banana"), kept so a later correction cannot bring the item back.
7. Conversational corrections that update the existing entry and keep revision history.
8. Estimated versus verified nutrition values, with source and confidence on every value.
9. Stable meal identities so a repeated or corrected description never creates a duplicate meal.
10. Free text accepted exactly as given, including filler words, missing punctuation and transcription quirks.
Acceptance for all of these includes the B-2 breakfast fixture entered as one dictated-style message.

#### Shortest path to "I had my classic breakfast" (recommendation, 2026-12-07)

The shortest route is a thin slice of P1-4 and P1-5 built around saved meals, not a full food database first.
1. **Saved meals and the log (small).** Tables for foods (per-100 g values with source, verified flag and fetch date), recipes with ingredient grams, meals and meal items
   with a stable meal identity. Reuse the write framework; add scope `nutrition:write`.
2. **Deterministic macro service.** Code converts units and sums per-ingredient values; the model never does arithmetic. Unknown or unspecified items are stored
   as unknown, not zero.
3. **Four tools:** `resolve_food` (read: saved foods first, then USDA FoodData Central with a local cache), `save_recipe`, `log_meal` (by recipe name or items, with overrides
   and negations, idempotent per meal identity), `correct_meal_item`. Deleting a meal is propose then confirm.
4. **Seed it from one real conversation.** Dictate the classic breakfast once (the B-2 fixture is the test), ChatGPT resolves each ingredient (label values you read out, or
   USDA), and `save_recipe` stores it as "classic breakfast". After that, "I had my classic breakfast" is one `log_meal` call; "but with 150 g of rice" is an override.
5. **Then the dashboard** (daily totals, meals, estimated versus verified markers).
Needs from the athlete: a free USDA FoodData Central API key, and the exact classic-breakfast ingredients with label values for branded items.
Estimated size: one focused milestone for steps 1 to 4, a second for the dashboard. Nothing here needs new infrastructure.

### Phase 2: Performance intelligence

**P2-1 Fueling model.** Scope: fuel/fluid/caffeine/electrolyte events tied to a workout (before, during, after), `get_workout_fueling(activity)`,
`compare_fueling(activities)`. Deps: P1-3, P1-5. Complexity: M. Acceptance: "How much carbohydrate did I consume during Sunday's 15-mile run?" is answered from logged events, with "none logged" instead of zero when nothing exists; results label measured vs logged vs estimated.

**P2-2 Strength tracking via Hevy.** Scope: Hevy poller (key in Keychain, Pro required), exercises, sets, PRs, progression,
planned vs actual lifting; place sessions on the calendar. Deps: P1-1; Hevy Pro. Complexity: M. Acceptance: re-running the poller creates no duplicates; sets match Hevy for a sample of 10 workouts; PRs computed by a deterministic rule with the formula stated.

**P2-3 Wellness expansion.** Scope: confirm availability and fetch training readiness, VO2 max, weight,
training status, pulse ox, stress and respiration detail (already in `wellness_raw`), add to `wellness_daily` additively. Deps: none (can start anytime). Complexity: M. Acceptance: each new field validated against Garmin for 14 days; missing endpoints documented; existing validator unchanged.

**P2-4 Longitudinal trends and correlations.** Scope: block-over-block mileage, HR at pace, fueling vs performance.
Output always labeled "observed pattern, not proven cause" with n and date range. Deps: P2-1, P2-3. Complexity: M. Acceptance: every correlation shows sample size and a caution; no tool states causation.

**P2-5 Training-based nutrition needs.** Scope: a rule-based estimate (labeled estimate) of daily energy and carbohydrate range from the plan and Garmin calories. Deps: P1-6, P1-1. Complexity: S. Acceptance: formula and inputs are shown; user can override.

### Phase 3: Expanded interfaces

**P3-1 Telegram client** (text only; voice notes would be transcribed by the client or not supported, never by Corre Cortes). Live voice interaction is a future enhancement, not an MVP dependency. Deps: P0-3, P1-5. Complexity: M. Acceptance: logging a meal by text produces the same records as the MCP path; allow-list of one chat ID.

**P3-2 Standalone agent (only if the P0-2 spike says ChatGPT cannot write or is too slow).** Bedrock Converse with Haiku 5.5 for parsing and Sonnet 5.5 for harder turns; same service layer; IAM Identity Center or least-privilege IAM user; budget alarm. Deps: P0-3. Complexity: M. Acceptance: same tool contract as MCP; monthly spend alarm at a set limit; no direct DB access.

**P3-3 Siri Shortcuts.** Deps: P0-3 plus a reachable HTTPS endpoint. Complexity: S to M. Acceptance: "Log breakfast" dictation posts text and returns the saved meal and totals.

**P3-4 Additional integrations and multi-athlete.** Strava only with written clearance; multi-athlete requires per-athlete auth and row-level scoping, which is a redesign, not a flag. Complexity: L.

### Dependency summary
P0-1 and P0-2 first (parallel). P0-3 next. Then P1-1 and P1-4 in parallel, followed by P1-2, P1-5, P1-6, P1-3 (journal can start right after P0-3). P2-3 is independent and can fill gaps. Phase 3 follows the P0-2 decision.

---

## 9a. Backlog items recorded 2026-12-07 (not scheduled, not started)

These are recorded only. They are separate from the Phase 0 to 3 work above, and nothing here is
implemented while the MCP write-tool test is still running.

### B-1 Dashboard pace shows decimal minutes (bug, small) - FIXED 2026-12-07 (activity list, detail and lap table use formatPace; regression test tests/test_pace_format.py)

**Observed.** `/activities` shows pace as decimal minutes. Example: Garmin activity `25311931010`
(2026-12-06), 15.05 mi, shown as `8.58 min/mi`; expected about `8:35/mi`.

**Read-only look at the code (no changes made).**
- `app/activities/page.js:65` and `app/activities/[id]/page.js:36,61` print `activity.pace_min_per_mile`
  directly, with a "min/mi" or "/mi" suffix.
- `lib/format.js` already has `formatPace(minutesPerMile)` that converts to `M:SS`, and the home
  dashboard uses it. So the fix is likely to apply the existing helper on the activities pages, not new math.
- The numbers themselves look right. For this run the database has 129.07 min duration (also the FIT
  duration) and 128.92 min moving time. Duration over distance gives 8.576, which is `8:35`; moving time gives
  `8:34`. So the display is decimal, and the open question is only which time basis the pace should use.

**Desired behavior (later).**
- Show `MM:SS/mi` everywhere pace appears; no decimal-minute pace anywhere.
- Label the time basis where it matters (moving, elapsed, activity duration) and use one basis per metric.
- No Garmin data is changed; this is display only.
- Tests: pace conversion and rounding, including `x:59.5` rollover to the next minute, zero or missing distance, and
  a seconds value that rounds to 60.
- Also check chart tooltips and the `lib/data.js` paces for the same decimal formatting.

**Acceptance.** Activity `25311931010` shows `8:35/mi` (or `8:34/mi` if moving time is chosen, stated on the page);
a search of the app finds no pace printed as a bare decimal; unit tests cover the cases above.
**Complexity:** S. **Depends on:** nothing (independent of Phase 0).

### B-2 Nutrition reference case: breakfast on 2026-12-07 (acceptance test for P1-4, P1-5, P1-6)

A real meal for testing the future conversational logger. The athlete first described the meal, then corrected
the egg count and changed several quantities, so it exercises corrections as well as parsing.

**Meal.** Date 2026-12-07, breakfast. Ingredients, with how sure the quantity is:
- 3 large whole eggs (counted)
- 200 g Egg Beaters (weighed)
- 120 g sourdough bread (weighed)
- spinach, about 25 g (estimated)
- tomato, about 90 g, three-quarters of a tomato (estimated)
- onion, about 30 g, one-quarter of an onion (estimated)
- spicy ketchup, about 2 servings (estimated; brand and serving size to be confirmed)
- one coffee (counted)
- Chobani Coffee Cake creamer, 1 to 1.5 servings (estimated range)
- banana: none (explicitly not eaten; must not be added)
- cooking oil or butter: not specified (unknown, must not be assumed to be zero)

**Provisional estimate from the earlier chat, not verified:** about 690 kcal, 46 g protein, 82 g carbohydrate,
21 g fat. These are placeholders only. The stored totals must be computed from ingredient-level data
with sources, and will probably differ from this estimate.

**Acceptance for this case (when the nutrition system exists).**
1. The meal is stored once, with date, meal type and every ingredient above, each with its quantity and unit.
2. Each quantity carries a basis: weighed, counted, or estimated (and a low/high range where the athlete gave one).
3. Each ingredient has per-100 g values with source, record ID and verified/estimated status; totals are computed by code.
4. The unspecified fat source is recorded as "unknown", and the meal is flagged as possibly under-counting fat.
5. Replaying the conversation (initial description, then the egg and quantity corrections) leaves one meal, with
   the corrections applied to existing items and a revision history showing before and after; no duplicate meal.
6. "No banana" is respected; a later "add a banana" is a new, separate change.
7. The meal appears on the nutrition dashboard with estimated items visibly marked.

**Where it goes.** It is a fixture for the nutrition tests under P1-4 and P1-5, and a manual acceptance check for
P1-6. It must not be inserted into the write-probe scratch database or into `data_hub.db` before the backup and
secure-write prerequisites (P0-1, P0-3) are done.

### Architectural requirements these items add

B-1 adds none beyond one rule: a single shared pace formatter, used by every page and chart.

B-2 adds these to the nutrition design in section 6:
- **Quantity basis and range per item.** Store `basis` (weighed, counted, estimated) and optional low/high, not just one number.
  "About 1 to 1.5 servings" needs a range and a chosen point value, with the choice recorded.
- **Unknown versus zero.** An unspecified ingredient (cooking fat) is stored as an explicit "unspecified" item or a
  meal-level completeness flag, never as zero. Totals report that they may be incomplete.
- **Serving-size resolution for branded and informal units.** "Servings" of a creamer or ketchup, "three-quarters of a
  tomato" and "large egg" need a unit table plus branded-food lookups (Egg Beaters, Chobani, ketchup).
- **Conversation-level corrections.** A correction in the same session must target the existing meal, so the logger needs
  a stable meal identity and a draft state for the current meal; revisions record the old and new value.
- **Negations.** "No banana" is information; the parser output should be able to carry excluded items so a later
  correction does not resurrect them.
- **Provisional estimates stay separate from computed totals.** Any model-stated estimate is stored as a labeled
  estimate and is replaced, not blended, when ingredient-level totals are computed.

---

## 10. Risks and open questions

1. **ChatGPT write-tool eligibility**: resolved for this account by the 2026-12-07 test (writes work). Still open: phone, voice, connector refresh after tool changes, and whether OpenAI changes plan rules later.
2. **Voice and mobile for custom MCP** unverified; approvals on-screen only.
3. **Tunnel**: cost, beta status and plan availability not stated; the setup works today.
4. **Hevy needs Pro**; official docs could not be read.
5. **Garmin Personal API terms/key expiry** (see `docs/garmin-personal-api-notes.md`).
6. **Strava terms** may bar AI use of its data.
7. **Single point of failure**: one Mac, unbacked data (P0-1).
8. **Model drift**: frozen tool snapshots in ChatGPT; version tool names and keep schemas backward compatible.
9. **Nutrition accuracy**: Branded records can be wrong; hence provenance and one-click correction.
10. **Free-text trust**: LLM-extracted RPE or soreness is a suggestion with confidence, not a measurement.

---

## 11. Executive summary

**Built so far.** A reliable, validated Garmin pipeline (651 activities, 612 wellness days), lap and
interval analysis, effort and quality-session classification, a dashboard, and a read-only MCP server that
ChatGPT reaches through a launchd-managed tunnel. All of it is read-only and local.

**Highest-value next feature.** The weekly training chalkboard with a persistent, revisioned plan and
planned-vs-actual (P1-1, P1-2). Garmin actuals already exist, so the plan is the missing half, and it is
what makes coaching conversations actionable. Do the backup, write-path and auth foundations first (Phase 0).

**Where the intelligence should live.** In ChatGPT through MCP for conversation, with all rules and math
in a deterministic Python service layer so any other client (web, Telegram, Shortcuts, a Bedrock agent)
can reuse them.

**Can you mainly use your ChatGPT subscription?** Yes. The 2026-12-07 test showed this account can discover and
call write tools through the existing tunnel, with no separate model API charge known (confirm once on the
Platform usage page). OpenAI's docs conflict on plan eligibility, so the test result, not the docs, is the
evidence; phone and voice remain untested. Sign in with ChatGPT does not help here.

**Ongoing costs.** Fixed: essentially $0 beyond the existing ChatGPT plan, plus about $0 to $3 for off-site backup.
Usage: $0 with ChatGPT; with a Bedrock agent about $0.15 to $1.50 a month on Haiku or $3 to $30 on Sonnet
at 5 to 50 interactions a day; no speech cost; food data free.

**Recommended sequence.** Phase 0 (backup, write-tool spike, service layer with auth and audit) then plan
chalkboard and plan tools, journal, nutrition service, meal logging and dashboard, then fueling, Hevy strength
and wellness expansion, and finally Telegram or a Bedrock agent only if the spike shows ChatGPT is not enough.
