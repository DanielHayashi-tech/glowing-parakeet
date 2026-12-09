"""Tables owned by the write layer. Additive and idempotent; touches nothing that Garmin ingestion owns.

Applied on first use (or with `python -m services.admin migrate`), not by the Garmin sync.
"""

WRITE_TABLES = ("write_audit", "write_idempotency", "write_proposals", "journal_notes", "journal_note_revisions")
MIGRATION = "0007_write_layer"
MIGRATIONS = (MIGRATION, "0008_training_journal")

SQL = """
CREATE TABLE IF NOT EXISTS write_audit (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    operation TEXT NOT NULL,
    phase TEXT NOT NULL,
    outcome TEXT NOT NULL,
    error_code TEXT,
    idempotency_key TEXT,
    request_hash TEXT,
    params_redacted TEXT,
    result_summary TEXT,
    duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_write_audit_at ON write_audit(at);
CREATE INDEX IF NOT EXISTS idx_write_audit_operation ON write_audit(operation);

CREATE TRIGGER IF NOT EXISTS write_audit_no_update BEFORE UPDATE ON write_audit
BEGIN SELECT RAISE(ABORT, 'write_audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS write_audit_no_delete BEFORE DELETE ON write_audit
BEGIN SELECT RAISE(ABORT, 'write_audit is append-only'); END;

CREATE TABLE IF NOT EXISTS write_idempotency (
    actor TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    operation TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (actor, idempotency_key)
);

CREATE TABLE IF NOT EXISTS write_proposals (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    operation TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    params_json TEXT,
    preview_json TEXT,
    token_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_write_proposals_actor_status ON write_proposals(actor, status);

-- Training journal. A note is linked to its run by Garmin's activity ID (not our row ID), so it survives a re-import.
-- original_text is the athlete's own words and can never change; later corrections are revisions.
CREATE TABLE IF NOT EXISTS journal_notes (
    id INTEGER PRIMARY KEY,
    note_uid TEXT NOT NULL UNIQUE,
    athlete_id INTEGER NOT NULL,
    garmin_activity_id INTEGER,
    note_date TEXT NOT NULL,
    original_text TEXT NOT NULL,
    structured_json TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    deleted_at TEXT,
    FOREIGN KEY (athlete_id) REFERENCES athletes(id)
);
CREATE INDEX IF NOT EXISTS idx_journal_notes_activity ON journal_notes(garmin_activity_id);
CREATE INDEX IF NOT EXISTS idx_journal_notes_date ON journal_notes(note_date);

CREATE TABLE IF NOT EXISTS journal_note_revisions (
    id INTEGER PRIMARY KEY,
    note_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    supplied_text TEXT,
    structured_before TEXT,
    structured_after TEXT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE (note_id, revision),
    FOREIGN KEY (note_id) REFERENCES journal_notes(id)
);

CREATE TRIGGER IF NOT EXISTS journal_original_text_is_immutable BEFORE UPDATE OF original_text ON journal_notes
WHEN NEW.original_text IS NOT OLD.original_text
BEGIN SELECT RAISE(ABORT, 'the original text of a note cannot change'); END;
CREATE TRIGGER IF NOT EXISTS journal_revisions_no_update BEFORE UPDATE ON journal_note_revisions
BEGIN SELECT RAISE(ABORT, 'journal revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS journal_revisions_no_delete BEFORE DELETE ON journal_note_revisions
BEGIN SELECT RAISE(ABORT, 'journal revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS journal_notes_no_delete BEFORE DELETE ON journal_notes
BEGIN SELECT RAISE(ABORT, 'notes are soft-deleted, never removed'); END;
"""


def ensure(connection):
    """Create the tables if missing. Safe to call every time."""
    connection.executescript(SQL)
    if _has(connection, "schema_migrations"):
        for version in MIGRATIONS:
            connection.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (version,))
    connection.commit()


def present(connection):
    """True when every write-layer table and the audit triggers already exist (so no write lock is needed to check)."""
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'write_%'")}
    names |= {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'journal_%'")}
    return set(WRITE_TABLES) | {"write_audit_no_update", "write_audit_no_delete", "journal_notes_no_delete"} <= names


def _has(connection, table):
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# ---------- nutrition (migration 0009) ----------
# Separate from the write-layer tables on purpose: nothing creates these until `python -m services.nutrition_admin migrate`.

NUTRITION_TABLES = ("nutrition_foods", "nutrition_recipes", "nutrition_recipe_revisions", "nutrition_meals", "nutrition_meal_revisions")
NUTRITION_MIGRATION = "0009_nutrition"

NUTRITION_SQL = """
-- A food is an immutable snapshot of its nutrient values (USDA, a label the athlete read, or an estimate).
-- Changing values means a new row; the old one is retired and points at its replacement. Past meals keep their own frozen numbers.
CREATE TABLE IF NOT EXISTS nutrition_foods (
    id INTEGER PRIMARY KEY,
    food_uid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    brand TEXT,
    source TEXT NOT NULL CHECK (source IN ('usda','label','estimate')),
    verification TEXT NOT NULL CHECK (verification IN ('verified','estimated')),
    fdc_id INTEGER,
    data_type TEXT,
    overrides_fdc_id INTEGER,
    basis TEXT NOT NULL CHECK (basis IN ('g','ml')),
    per_100_json TEXT NOT NULL,
    serving_json TEXT,
    portions_json TEXT NOT NULL DEFAULT '[]',
    source_note TEXT,
    original_text TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    retired_at TEXT,
    replaced_by TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_nutrition_foods_active_name ON nutrition_foods(name_key) WHERE retired_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_nutrition_foods_fdc ON nutrition_foods(fdc_id);
CREATE INDEX IF NOT EXISTS idx_nutrition_foods_overrides ON nutrition_foods(overrides_fdc_id);

CREATE TABLE IF NOT EXISTS nutrition_recipes (
    id INTEGER PRIMARY KEY,
    recipe_uid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    original_text TEXT NOT NULL,
    items_json TEXT NOT NULL,
    unspecified_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nutrition_recipe_revisions (
    id INTEGER PRIMARY KEY,
    recipe_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    supplied_text TEXT NOT NULL,
    items_json TEXT NOT NULL,
    unspecified_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE (recipe_id, revision),
    FOREIGN KEY (recipe_id) REFERENCES nutrition_recipes(id)
);

-- A meal has a stable ID. original_text is what the athlete said and never changes; items_json is the structured
-- interpretation (with frozen computed numbers) and may be revised; every revision is kept.
CREATE TABLE IF NOT EXISTS nutrition_meals (
    id INTEGER PRIMARY KEY,
    meal_uid TEXT NOT NULL UNIQUE,
    athlete_id INTEGER NOT NULL,
    meal_date TEXT NOT NULL,
    meal_type TEXT NOT NULL,
    time_local TEXT,
    garmin_activity_id INTEGER,
    recipe_uid TEXT,
    recipe_revision INTEGER,
    original_text TEXT NOT NULL,
    items_json TEXT NOT NULL,
    excluded_json TEXT NOT NULL DEFAULT '[]',
    unspecified_json TEXT NOT NULL DEFAULT '[]',
    totals_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    deleted_at TEXT,
    FOREIGN KEY (athlete_id) REFERENCES athletes(id)
);
CREATE INDEX IF NOT EXISTS idx_nutrition_meals_date ON nutrition_meals(meal_date);
CREATE TABLE IF NOT EXISTS nutrition_meal_revisions (
    id INTEGER PRIMARY KEY,
    meal_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    supplied_text TEXT,
    state_before TEXT,
    state_after TEXT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE (meal_id, revision),
    FOREIGN KEY (meal_id) REFERENCES nutrition_meals(id)
);

CREATE TRIGGER IF NOT EXISTS nutrition_foods_values_immutable BEFORE UPDATE ON nutrition_foods
WHEN NEW.food_uid IS NOT OLD.food_uid OR NEW.name IS NOT OLD.name OR NEW.name_key IS NOT OLD.name_key OR NEW.source IS NOT OLD.source
  OR NEW.verification IS NOT OLD.verification OR NEW.fdc_id IS NOT OLD.fdc_id OR NEW.overrides_fdc_id IS NOT OLD.overrides_fdc_id
  OR NEW.basis IS NOT OLD.basis OR NEW.per_100_json IS NOT OLD.per_100_json OR NEW.serving_json IS NOT OLD.serving_json
  OR NEW.portions_json IS NOT OLD.portions_json OR NEW.original_text IS NOT OLD.original_text
BEGIN SELECT RAISE(ABORT, 'a food snapshot cannot change; save a replacement instead'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_foods_no_delete BEFORE DELETE ON nutrition_foods
BEGIN SELECT RAISE(ABORT, 'foods are retired, never removed'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_recipe_text_immutable BEFORE UPDATE OF original_text ON nutrition_recipes
WHEN NEW.original_text IS NOT OLD.original_text
BEGIN SELECT RAISE(ABORT, 'the original text of a recipe cannot change'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_recipes_no_delete BEFORE DELETE ON nutrition_recipes
BEGIN SELECT RAISE(ABORT, 'recipes are never removed'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_recipe_revisions_no_update BEFORE UPDATE ON nutrition_recipe_revisions
BEGIN SELECT RAISE(ABORT, 'recipe revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_recipe_revisions_no_delete BEFORE DELETE ON nutrition_recipe_revisions
BEGIN SELECT RAISE(ABORT, 'recipe revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_meal_text_immutable BEFORE UPDATE OF original_text ON nutrition_meals
WHEN NEW.original_text IS NOT OLD.original_text
BEGIN SELECT RAISE(ABORT, 'the original text of a meal cannot change'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_meals_no_delete BEFORE DELETE ON nutrition_meals
BEGIN SELECT RAISE(ABORT, 'meals are soft-deleted, never removed'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_meal_revisions_no_update BEFORE UPDATE ON nutrition_meal_revisions
BEGIN SELECT RAISE(ABORT, 'meal revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS nutrition_meal_revisions_no_delete BEFORE DELETE ON nutrition_meal_revisions
BEGIN SELECT RAISE(ABORT, 'meal revisions are append-only'); END;
"""


def ensure_nutrition(connection):
    """Create the nutrition tables (needs the write layer's tables for the audit log). Idempotent."""
    ensure(connection)
    connection.executescript(NUTRITION_SQL)
    if _has(connection, "schema_migrations"):
        connection.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (NUTRITION_MIGRATION,))
    connection.commit()


def nutrition_present(connection):
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'nutrition_%'")}
    return set(NUTRITION_TABLES) | {"nutrition_meals_no_delete", "nutrition_foods_values_immutable"} <= names


# ---------- training plan (migration 0010) ----------
# Prescribed training only. What was actually done stays in the Garmin tables; links between the two are a later stage.

PLAN_TABLES = ("training_exercises", "training_sessions", "training_session_revisions")
PLAN_MIGRATION = "0010_training_plan"

PLAN_SQL = """
-- An exercise has a stable identity so a squat is the same squat in every week and in later progression history.
CREATE TABLE IF NOT EXISTS training_exercises (
    id INTEGER PRIMARY KEY,
    exercise_uid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    muscle_groups_json TEXT NOT NULL DEFAULT '[]',
    unilateral INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL
);

-- One planned session. The relational columns are what the dashboard and tools filter on; structure_json holds the
-- validated workout instructions (run blocks or strength exercises), so a new workout shape needs no schema change.
CREATE TABLE IF NOT EXISTS training_sessions (
    id INTEGER PRIMARY KEY,
    session_uid TEXT NOT NULL UNIQUE,
    athlete_id INTEGER NOT NULL,
    week_start TEXT NOT NULL,
    session_date TEXT NOT NULL,
    time_local TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL CHECK (category IN ('run','strength','mobility','cross_training','rest')),
    subtype TEXT,
    title TEXT NOT NULL,
    description TEXT,
    purpose TEXT,
    target_duration_min REAL,
    target_distance_mi REAL,
    intensity TEXT,
    planned_rpe REAL,
    structure_json TEXT NOT NULL DEFAULT '{}',
    summary TEXT,
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','completed','skipped','modified')),
    plan_state TEXT NOT NULL DEFAULT 'proposed' CHECK (plan_state IN ('proposed','confirmed')),
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    deleted_at TEXT,
    FOREIGN KEY (athlete_id) REFERENCES athletes(id)
);
CREATE INDEX IF NOT EXISTS idx_training_sessions_date ON training_sessions(session_date);
CREATE INDEX IF NOT EXISTS idx_training_sessions_week ON training_sessions(week_start);

CREATE TABLE IF NOT EXISTS training_session_revisions (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT,
    supplied_text TEXT,
    state_before TEXT,
    state_after TEXT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE (session_id, revision),
    FOREIGN KEY (session_id) REFERENCES training_sessions(id)
);

CREATE TRIGGER IF NOT EXISTS training_sessions_no_delete BEFORE DELETE ON training_sessions
BEGIN SELECT RAISE(ABORT, 'planned sessions are soft-removed, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS training_exercises_no_delete BEFORE DELETE ON training_exercises
BEGIN SELECT RAISE(ABORT, 'exercises are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS training_exercises_identity_immutable BEFORE UPDATE ON training_exercises
WHEN NEW.exercise_uid IS NOT OLD.exercise_uid OR NEW.name_key IS NOT OLD.name_key
BEGIN SELECT RAISE(ABORT, 'an exercise identity cannot change'); END;
CREATE TRIGGER IF NOT EXISTS training_session_revisions_no_update BEFORE UPDATE ON training_session_revisions
BEGIN SELECT RAISE(ABORT, 'session revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS training_session_revisions_no_delete BEFORE DELETE ON training_session_revisions
BEGIN SELECT RAISE(ABORT, 'session revisions are append-only'); END;
"""


def ensure_plan(connection):
    """Create the training-plan tables (needs the write layer's tables for the audit log). Idempotent."""
    ensure(connection)
    connection.executescript(PLAN_SQL)
    if _has(connection, "schema_migrations"):
        connection.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (PLAN_MIGRATION,))
    connection.commit()


def plan_present(connection):
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'training_%'")}
    return set(PLAN_TABLES) | {"training_sessions_no_delete", "training_session_revisions_no_update"} <= names


# ---------- training actuals: links from planned sessions to Garmin activities, and strength sets actually done ----------

ACTUALS_TABLES = ("training_activity_links", "training_strength_logs", "training_strength_entries", "training_strength_sets", "training_strength_log_revisions")
ACTUALS_MIGRATION = "0011_training_actuals"

ACTUALS_SQL = """
-- A link says "this Garmin activity is what was done for this planned session". The Garmin rows are never touched.
-- Unlinking keeps the row (with who and why), so the history of a correction is visible. One Garmin activity can be
-- actively linked to only one session; one session may have several activities (for example a separate warm-up jog).
CREATE TABLE IF NOT EXISTS training_activity_links (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL,
    garmin_activity_id INTEGER NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('athlete_confirmed','suggestion_accepted')),
    reason TEXT,
    supplied_text TEXT,
    linked_at TEXT NOT NULL,
    linked_by TEXT NOT NULL,
    unlinked_at TEXT,
    unlinked_by TEXT,
    unlink_reason TEXT,
    FOREIGN KEY (session_id) REFERENCES training_sessions(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_training_activity_links_active ON training_activity_links(garmin_activity_id) WHERE unlinked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_training_activity_links_session ON training_activity_links(session_id);

-- A completed gym session: what the athlete reported doing. It may belong to a planned session or stand alone, so history
-- works without a plan. Sets are stored one by one; anything not reported is NULL, never zero.
CREATE TABLE IF NOT EXISTS training_strength_logs (
    id INTEGER PRIMARY KEY,
    log_uid TEXT NOT NULL UNIQUE,
    athlete_id INTEGER NOT NULL,
    session_id INTEGER,
    log_date TEXT NOT NULL,
    time_local TEXT,
    notes TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    deleted_at TEXT,
    FOREIGN KEY (athlete_id) REFERENCES athletes(id),
    FOREIGN KEY (session_id) REFERENCES training_sessions(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_training_strength_logs_session ON training_strength_logs(session_id) WHERE session_id IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_training_strength_logs_date ON training_strength_logs(log_date);

CREATE TABLE IF NOT EXISTS training_strength_entries (
    id INTEGER PRIMARY KEY,
    log_id INTEGER NOT NULL,
    exercise_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    outcome TEXT NOT NULL DEFAULT 'performed' CHECK (outcome IN ('performed','skipped')),
    superset_group TEXT,
    note TEXT,
    UNIQUE (log_id, exercise_id),
    UNIQUE (log_id, position),
    FOREIGN KEY (log_id) REFERENCES training_strength_logs(id),
    FOREIGN KEY (exercise_id) REFERENCES training_exercises(id)
);
CREATE INDEX IF NOT EXISTS idx_training_strength_entries_exercise ON training_strength_entries(exercise_id);

CREATE TABLE IF NOT EXISTS training_strength_sets (
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,
    set_no INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('warmup','working')),
    reps INTEGER,
    duration_s INTEGER,
    weight_value REAL,
    weight_unit TEXT CHECK (weight_unit IS NULL OR weight_unit IN ('lb','kg','bodyweight')),
    per_hand INTEGER NOT NULL DEFAULT 0,
    per_side INTEGER NOT NULL DEFAULT 0,
    rpe REAL,
    rir REAL,
    note TEXT,
    UNIQUE (entry_id, set_no),
    FOREIGN KEY (entry_id) REFERENCES training_strength_entries(id)
);

CREATE TABLE IF NOT EXISTS training_strength_log_revisions (
    id INTEGER PRIMARY KEY,
    log_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT,
    supplied_text TEXT,
    state_before TEXT,
    state_after TEXT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE (log_id, revision),
    FOREIGN KEY (log_id) REFERENCES training_strength_logs(id)
);

CREATE TRIGGER IF NOT EXISTS training_activity_links_no_delete BEFORE DELETE ON training_activity_links
BEGIN SELECT RAISE(ABORT, 'links are unlinked, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS training_activity_links_identity_immutable BEFORE UPDATE ON training_activity_links
WHEN NEW.session_id IS NOT OLD.session_id OR NEW.garmin_activity_id IS NOT OLD.garmin_activity_id OR NEW.provenance IS NOT OLD.provenance
     OR (OLD.unlinked_at IS NOT NULL AND NEW.unlinked_at IS NOT OLD.unlinked_at)
BEGIN SELECT RAISE(ABORT, 'a link can only be ended once; make a new link instead'); END;
CREATE TRIGGER IF NOT EXISTS training_strength_logs_no_delete BEFORE DELETE ON training_strength_logs
BEGIN SELECT RAISE(ABORT, 'gym sessions are soft-removed, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS training_strength_log_revisions_no_update BEFORE UPDATE ON training_strength_log_revisions
BEGIN SELECT RAISE(ABORT, 'gym session revisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS training_strength_log_revisions_no_delete BEFORE DELETE ON training_strength_log_revisions
BEGIN SELECT RAISE(ABORT, 'gym session revisions are append-only'); END;
"""


def ensure_actuals(connection):
    """Create the actuals tables (needs the training-plan tables). Idempotent."""
    ensure_plan(connection)
    connection.executescript(ACTUALS_SQL)
    if _has(connection, "schema_migrations"):
        connection.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (ACTUALS_MIGRATION,))
    connection.commit()


def actuals_present(connection):
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'training_%'")}
    return set(ACTUALS_TABLES) | {"training_activity_links_no_delete", "training_strength_log_revisions_no_update"} <= names
