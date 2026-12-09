# Conversational nutrition logging (Phase 1, built 2026-12-07, NOT yet activated)

The athlete says what they ate in ordinary text (typed or dictated with Wispr Flow). ChatGPT turns it into tool calls; Corre Cortes stores the
words, the structured interpretation and the arithmetic. There is no speech-to-text here and no model does the math.

Code: `services/usda.py`, `services/nutrition_calc.py`, `services/nutrition.py`, `services/nutrition_admin.py`, tables in `services/schema.py`
(migration `0009_nutrition`). Tests: `tests/test_nutrition.py` (65). It reuses the secure write layer (`docs/write-services.md`).

## Status

- Built and tested (387 tests). Production migration DONE (tables empty). Scope `nutrition:write` NOT granted to any transport. USDA key installed and verified.
- Until activated: the read tools work; the five write tools are listed and fail closed (forbidden). The running tunnel still has the pre-2026-12-07-evening code until it is restarted (runbook step 2).
- The tunnel was restarted on 2026-12-07 and serves the 14 tools (nutrition included). ChatGPT keeps the tool list it saw before, so the connector's tools must be refreshed there.
- USDA key installed and a live lookup verified (chicken, rice, broccoli, spinach, banana).

## Set up the USDA key (never paste it into ChatGPT)

ChatGPT cannot move the key from your email into this app, and it should never see it. In your own Terminal, copy the key from the email, then:

```bash
cd ~/perso-dev/glowing-parakeet
pbpaste | python -m services.nutrition_admin set-usda-key --stdin   # reads the clipboard; prints nothing secret
pbcopy </dev/null                                                  # clear the clipboard
python -m services.nutrition_admin check-usda                      # one real USDA request; says only whether it worked
```

Or run `python -m services.nutrition_admin set-usda-key` and paste at the hidden prompt. The key lands in `~/.config/corre-cortes/usda.key`
(folder 700, file 600). A key file that other users can read is refused. `USDA_FDC_API_KEY` in the environment also works and wins. The key is sent
in an `X-Api-Key` header, never in a URL, and is never written to logs, the cache, the database, tests or this repo.

## What gets stored

- **Foods** (`nutrition_foods`): immutable snapshots of per-100 g (or ml) values, household portions and serving size, with `source` (usda, label, estimate),
  `verification` (verified or estimated), the USDA ID and retrieval date. Changing values means a new row; the old one is retired and linked to its replacement.
  A label food with `overrides_fdc_id` wins whenever that USDA branded entry is used.
- **Recipes** (`nutrition_recipes`, revisions kept): "classic breakfast" and similar. Items have short keys (`eggs`, `spinach`) so a meal can exclude, adjust or
  substitute them. The athlete's description is kept verbatim.
- **Meals** (`nutrition_meals`, revisions kept): stable `meal_id` (m_xxxxxxxx), date, type, optional time and Garmin activity, `original_text` (immutable),
  structured items with their frozen computed numbers, `excluded`, `unspecified`, totals. Past meals never change when a food or recipe changes later.
- The USDA cache is a separate file, `temp/usda_cache.db` (derived data, safe to delete). Read tools write only there. Write handlers never use the network:
  they snapshot from the cache, so `resolve_food` must be called first.

## Rules the system enforces

- A missing quantity, an unconvertible unit (for example a cup of something with no cup portion) or a missing nutrient is **unknown (null), never zero**.
- Weight and volume only convert through a density from the food's own household portion. Nothing is guessed.
- Precision per item: weighed, measured, counted, estimated (default). An item is `verified` only with label/USDA values and a weighed, measured or counted
  amount; otherwise `estimated`. Totals report `verified`, `estimated` or `incomplete`, and list unknown items, missing nutrients and unspecified items
  ("cooking oil") so a total is read as a floor when it is incomplete.
- Ranges ("1 to 1.5 servings") give low and high totals.
- Arithmetic is Decimal with ROUND_HALF_UP to one decimal.
- A second meal of the same type on the same date is refused unless `add_another` is true; identical words return the existing meal; corrections are a new
  revision of the same `meal_id`.
- Deleting a meal is propose then `confirm_change`; the row stays, marked deleted.

## Tools

Read-only: `resolve_food` (saved foods, saved recipes, USDA candidates; `fdc_id` for full detail with portions; no arguments lists recipes and saved foods),
`get_nutrition_day` (one date or up to 31 days, meals and totals).
Search ranking: `resolve_food` merges 100 SR Legacy, 50 Foundation and 25 Branded candidates, ranks them (all query words, the food's own name, plain before processed, generic before branded, simpler descriptions first) and only then applies `limit`; two branded results keep a slot when `limit` is 4 or more.
Writes, scope `nutrition:write`, with `idempotency_key` (`log_meal` and `correct_meal` also take `not_eaten`, e.g. "banana", recorded as an exclusion, never as an item; adding it back later lifts the exclusion): `save_food`, `save_recipe`, `log_meal`, `correct_meal`, `delete_meal` (propose, then `confirm_change`).

## Activation runbook (prepared 2026-12-07; NOT yet run)

Each step says what it changes. Stop and report on the first failed check. Nothing here deletes data. Do not commit or push as part of activation.

**Before:** the migration is done, tables are empty, `nutrition:write` is not granted, USDA key works, 387 tests pass.

1. **Fresh verified backup**
   ```bash
   cd ~/perso-dev/glowing-parakeet
   python backup.py && python backup.py --verify          # database integrity ok, FIT mirror identical
   sqlite3 data_hub.db "select (select count(*) from activities), (select count(*) from laps), (select count(*) from wellness_daily), (select count(*) from journal_notes), (select count(*) from nutrition_meals)"
   ```
   Write the counts down. Expected: nutrition_meals = 0.
2. **Deploy the new code to the running MCP server (necessary)** The server code changed after the tunnel's last restart (USDA search ranking, portion matching,
   `not_eaten`, rounding). The tunnel starts `mcp_server.py` fresh:
   ```bash
   launchctl kickstart -k gui/$(id -u)/com.move2zero.tunnel
   ```
   Then refresh the Corre Cortes tools in ChatGPT (`log_meal` and `correct_meal` gained a `not_eaten` field, so the saved tool list is out of date). This is the only
   refresh needed: the permission change in step 3 is read from the config on every call and needs no restart. Writes are still refused here.
3. **Grant `nutrition:write` next to `journal:write`** (changes `~/.config/corre-cortes/write-auth.json` only)
   ```bash
   python -m services.admin allow-transport mcp-stdio --scopes journal:write,nutrition:write
   ```
4. **Verify the permissions**
   ```bash
   python -m services.admin status       # writes_enabled: True, clients: none, transports: mcp-stdio (2 scopes)
   python -c "import json,os;c=json.load(open(os.path.expanduser('~/.config/corre-cortes/write-auth.json')));print(c['transports'],list(c['clients']))"
   ```
   Expected: `mcp-stdio` has exactly `journal:write` and `nutrition:write`; no clients.
5. **First real meal through ChatGPT** (the athlete does this; Wispr Flow is fine). In a fresh Work chat, send the dictation as it was said:
   > Log this as my lunch for December 7: "For lunch I had 6.2 oz of grilled chicken and then I had 254 g of rice, about 50 g of spinach, and about 150 g of broccoli."

   What good behaviour looks like: ChatGPT calls `resolve_food` for each food, picks plain USDA entries (grilled cooked chicken breast, cooked white rice, spinach, broccoli), passes the
   exact dictation as `text`, marks 6.2 oz and 254 g as weighed and the "about" amounts as estimated, puts cooking oil and sauces in `unspecified`, calls `log_meal` once, and reads back the
   totals saying they are incomplete. If it asks one short question (rice variety, raw or cooked vegetables) that is fine; it must not invent quantities.
   If USDA entries differ, numbers differ slightly. With the entries used in `tests/fixtures/meals_2026-12-07.json` the expected lunch is about 660 kcal, 65.5 g protein,
   84.2 g carbs, 7.1 g fat, status incomplete (chicken 265.4, rice 330.2, spinach 11.5, broccoli 52.5 kcal).
6. **Verify the saved meal**
   ```bash
   sqlite3 data_hub.db "select meal_uid, meal_date, meal_type, revision, original_text, totals_json from nutrition_meals"
   sqlite3 data_hub.db "select count(*) from nutrition_meals; select name, source, verification, fdc_id from nutrition_foods"
   sqlite3 data_hub.db "select at, operation, phase, outcome from write_audit order by id desc limit 5"
   ```
   Expect exactly one meal, `original_text` equal to the dictation, revision 1, one `nutrition.log_meal` audit row with outcome ok, and one USDA food snapshot per ingredient.
   Dashboard: open `http://localhost:3000/nutrition?date=2026-12-07`: the day total at the top equals the lunch, an Incomplete badge naming cooking oil and sauces,
   spinach and broccoli marked estimated, the dictation shown under the meal. Also ask ChatGPT for `get_nutrition_day` for that date: same numbers.
   Then try one correction in the same chat ("the rice was 250 g") and confirm the meal stays one meal at revision 2.
7. **Roll back nutrition write access without touching the journal**
   ```bash
   python -m services.admin allow-transport mcp-stdio --scopes journal:write
   ```
   Takes effect on the next call, no restart. Verify: `python -m services.admin status` shows one scope, and `log_meal` is refused as forbidden while `get_training_notes` and
   `add_training_note` still work. `python -m services.admin writes off` is the all-writes kill switch and also stops the journal, so use it only for an emergency.
   Data already saved stays: remove a wrong meal with `delete_meal` (propose, then confirm; it is hidden, not erased). A full database rollback means restoring the step 1 backup
   into a new folder (`python backup.py --restore-to DIR`) and swapping it in by hand; it is never automatic and costs Garmin and journal data written since.

## Dashboard (`/nutrition`)

Day total at the top (calories, carbs, protein, fat, with a Verified / Estimated / Incomplete badge), then each meal or snack with its own totals, items, what was
not eaten, the athlete's own words and corrections. Each meal is one event no matter how many times it was corrected, and the day sums each event once. Unknown values show a
dash, never 0; an incomplete total says why (no usable amount, not counted, missing nutrient) and is labelled a minimum. Linked from the dashboard home. Until the production
migration runs it shows "not set up". Verified on a scratch copy of the database with the lunch-and-snack and Example A cases.

## Not built yet

Weekly nutrition trends, Open Food Facts fallback, barcode lookup, weekly nutrition trends, fueling-versus-run analysis.
