"""Conversational nutrition logging: saved foods, saved recipes, meals, corrections, daily totals.

Write operations (through the secure write framework, scope nutrition:write, never granted to a transport by default):
  save_food, save_recipe, log_meal, correct_meal, delete_meal (propose, then confirm).
Reads (read-only MCP tools): resolve_food, get_nutrition_day.

Principles
- The athlete's words are stored verbatim (original_text) and never change. The structured items are an interpretation
  that can be corrected; every revision is kept.
- Numbers come from a food snapshot: USDA (looked up first with resolve_food), a label the athlete read out, or an
  explicit estimate. Estimates are marked estimated and stay distinguishable from verified values everywhere.
- A quantity or nutrient that is not known stays unknown (null). It is never filled with zero or a guess.
- Arithmetic is deterministic (nutrition_calc). Handlers never use the network: USDA data comes from the local cache.
- A meal has a stable ID. A correction is a new revision of that meal, never a second meal.
"""

import json
import re
import secrets
from datetime import date, timedelta

from . import nutrition_calc as calc, schema, usda
from .errors import ValidationError
from .writer import Operation

SCOPE = "nutrition:write"
TABLES = schema.NUTRITION_TABLES
UID_FOOD, UID_RECIPE, UID_MEAL = r"f_[0-9a-f]{8}", r"r_[0-9a-f]{8}", r"m_[0-9a-f]{8}"
KEY_PATTERN = r"[a-z0-9][a-z0-9-]{0,29}"
MEAL_TYPES = ["breakfast", "lunch", "dinner", "snack", "pre_workout", "during_workout", "post_workout", "drink"]
EARLIEST_DATE = "2020-01-01"
MAX_ITEMS = 25
INPUT_KEYS = ("key", "food_uid", "name", "amount", "unit", "portion", "precision", "amount_low", "amount_high", "note")

NUTRIENT_VALUE = {"type": "number", "minimum": 0, "maximum": 100000}
NUTRIENT_FIELDS = {"calories": dict(NUTRIENT_VALUE, description="kcal"), "protein_g": NUTRIENT_VALUE, "carbs_g": NUTRIENT_VALUE, "fat_g": NUTRIENT_VALUE}
NOTE = {"type": "string", "min_length": 1, "max_length": 200, "sensitive": True}
TEXT = {"type": "string", "min_length": 1, "max_length": 2000, "sensitive": True}
QUANTITY_FIELDS = {
    "amount": {"type": "number", "minimum": 0.001, "maximum": 100000,
               "description": "How much, in `unit`. Leave out entirely when the athlete gave no quantity ('some'): it then stays unknown, never zero."},
    "unit": {"type": "enum", "values": calc.UNITS, "description": "g, kg, oz, lb, ml, l, fl_oz, cup, tbsp, tsp, serving (the food's own serving size), or count (use with portion)"},
    "portion": {"type": "string", "min_length": 1, "max_length": 60, "description": "For unit=count: which size, as named in the food's portions, e.g. 'large' or 'slice'"},
    "precision": {"type": "enum", "values": calc.PRECISIONS,
                  "description": "weighed (scale or stated grams), measured (cup/spoon), counted (whole units), estimated (eyeballed, 'about', 'some'). Default estimated."},
    "amount_low": {"type": "number", "minimum": 0.001, "maximum": 100000, "description": "Optional lower end when the athlete gave a range ('1 to 1.5 servings')"},
    "amount_high": {"type": "number", "minimum": 0.001, "maximum": 100000, "description": "Optional upper end of the range"},
    "note": NOTE,
}
ITEM = {"type": "object", "fields": {
    "key": {"type": "string", "pattern": KEY_PATTERN, "description": "Short handle for this item, e.g. 'eggs'. Optional: made from the food name."},
    "food": {"type": "string", "pattern": UID_FOOD, "description": "A saved food's food_id from resolve_food"},
    "fdc_id": {"type": "integer", "minimum": 1, "description": "A USDA FoodData Central ID you looked up with resolve_food first"},
    "name": {"type": "string", "min_length": 1, "max_length": 80, "description": "Optional display name in the athlete's words"},
    **QUANTITY_FIELDS}}
ADJUST = {"type": "object", "required": ["key"], "fields": {"key": {"type": "string", "pattern": KEY_PATTERN}, **QUANTITY_FIELDS}}
SUBSTITUTE = {"type": "object", "required": ["key", "with"], "fields": {
    "key": {"type": "string", "pattern": KEY_PATTERN, "description": "The item being replaced"}, "with": ITEM}}
KEY_LIST = {"type": "array", "items": {"type": "string", "pattern": KEY_PATTERN}, "max_items": MAX_ITEMS}
NOT_EATEN = {"type": "array", "max_items": 10, "items": {"type": "string", "min_length": 1, "max_length": 60, "sensitive": True},
             "description": "Things the athlete explicitly said they did NOT have ('no banana'). Recorded as not eaten, never as an item or a zero."}
UNSPECIFIED = {"type": "array", "max_items": 10, "items": {"type": "string", "min_length": 1, "max_length": 120, "sensitive": True},
               "description": "Things the athlete said they had but gave no usable amount for (e.g. 'cooking oil'). They are listed as not counted, never guessed."}
TIME = {"type": "string", "pattern": r"([01][0-9]|2[0-3]):[0-5][0-9]", "description": "Local time HH:MM, only if the athlete said it"}

SAVE_FOOD_SCHEMA = {"fields": {
    "name": {"type": "string", "min_length": 1, "max_length": 80, "description": "The name to save it under, e.g. 'Egg Beaters' or 'Maurten Gel 100'"},
    "source": {"type": "enum", "values": ["usda", "label", "estimate"],
               "description": "usda: a FoodData Central entry (give fdc_id). label: values the athlete read from the package. estimate: your own approximate values."},
    "fdc_id": {"type": "integer", "minimum": 1, "description": "For source=usda: the ID from resolve_food"},
    "overrides_fdc_id": {"type": "integer", "minimum": 1, "description": "For a label food that should replace this USDA entry whenever it is used"},
    "brand": {"type": "string", "max_length": 80},
    "basis": {"type": "enum", "values": ["g", "ml"], "description": "Whether the values are per 100 g or per 100 ml (label and estimate only)"},
    "per_100": {"type": "object", "fields": NUTRIENT_FIELDS, "description": "Values per 100 of the basis. Leave out any nutrient the athlete did not give."},
    "label_serving": {"type": "object", "required": ["amount", "unit"], "description": "Alternative to per_100: the values for one serving as printed on the package",
                      "fields": {"amount": {"type": "number", "minimum": 0.1, "maximum": 5000}, "unit": {"type": "enum", "values": ["g", "ml"]}, **NUTRIENT_FIELDS}},
    "portions": {"type": "array", "max_items": 10, "description": "Household measures: '1 large' = 50 g, '3 tbsp' = 46 g",
                 "items": {"type": "object", "required": ["label", "base"], "fields": {
                     "label": {"type": "string", "min_length": 1, "max_length": 60},
                     "amount": {"type": "number", "minimum": 0.001, "maximum": 1000, "description": "How many of the measure the label describes (default 1)"},
                     "unit": {"type": "enum", "values": list(calc.VOLUME_ML) + list(calc.WEIGHT_G), "description": "Only for a measure like cup or tbsp; leave out for counts like 'large'"},
                     "base": {"type": "number", "minimum": 0.001, "maximum": 100000, "description": "Its weight in g (or volume in ml, if the basis is ml)"}}}},
    "text": dict(TEXT, description="The athlete's own words about this food, verbatim"),
    "note": NOTE,
    "replace": {"type": "boolean", "description": "Set true to replace an existing saved food of the same name with new values"}},
    "required": ["name", "source"]}

SAVE_RECIPE_SCHEMA = {"fields": {
    "name": {"type": "string", "min_length": 1, "max_length": 60, "description": "e.g. 'classic breakfast'"},
    "text": dict(TEXT, description="The athlete's own description of the recipe, verbatim"),
    "items": {"type": "array", "min_items": 1, "max_items": MAX_ITEMS, "items": ITEM},
    "unspecified": UNSPECIFIED,
    "update_existing": {"type": "boolean", "description": "Set true to save a new revision of a recipe that already exists"}},
    "required": ["name", "text", "items"]}

EDIT_FIELDS = {
    "adjust": {"type": "array", "max_items": MAX_ITEMS, "items": ADJUST, "description": "Change the quantity of items by key (e.g. 'more creamer')"},
    "substitute": {"type": "array", "max_items": MAX_ITEMS, "items": SUBSTITUTE, "description": "Replace an item by key with a different food"},
    "items": {"type": "array", "max_items": MAX_ITEMS, "items": ITEM, "description": "Additional foods not in the recipe"},
    "time": TIME}

LOG_MEAL_SCHEMA = {"fields": {
    "meal_date": {"type": "date", "description": "The local date the athlete ate it"},
    "meal_type": {"type": "enum", "values": MEAL_TYPES},
    "text": dict(TEXT, description="The athlete's own words about the meal, exactly as said. Not a summary."),
    "recipe": {"type": "string", "min_length": 1, "max_length": 60, "description": "A saved recipe's name or recipe_id, e.g. 'classic breakfast'"},
    "exclude": dict(KEY_LIST, description="Recipe items the athlete did NOT have ('no banana'), by item key"),
    "unspecified": UNSPECIFIED,
    "not_eaten": NOT_EATEN,
    "garmin_activity_id": {"type": "integer", "minimum": 1, "description": "Optional: the run this meal was before, during or after"},
    "add_another": {"type": "boolean", "description": "Set true only when the athlete really had a second meal of this type on this date"},
    **EDIT_FIELDS}, "required": ["meal_date", "meal_type", "text"]}

CORRECT_MEAL_SCHEMA = {"fields": {
    "meal_id": {"type": "string", "pattern": UID_MEAL},
    "text": dict(TEXT, description="The athlete's own words for this correction, verbatim"),
    "remove": dict(KEY_LIST, description="Items the athlete did not actually have, by item key"),
    "unspecified": dict(UNSPECIFIED, description="Replaces the whole list of not-counted items; an empty list clears it"),
    "not_eaten": dict(NOT_EATEN, description="More things the athlete says they did not have; added to the existing list"),
    "meal_date": {"type": "date"}, "meal_type": {"type": "enum", "values": MEAL_TYPES},
    "expected_revision": {"type": "integer", "minimum": 1, "description": "The revision you last saw"},
    **EDIT_FIELDS}, "required": ["meal_id", "text"]}

DELETE_MEAL_SCHEMA = {"fields": {"meal_id": {"type": "string", "pattern": UID_MEAL}}, "required": ["meal_id"]}


# ---------- small helpers ----------

def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def name_key(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30].strip("-") or "item"


def _uid(connection, prefix, table, column):
    for _ in range(8):
        uid = prefix + secrets.token_hex(4)
        if connection.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (uid,)).fetchone() is None:
            return uid
    raise RuntimeError("could not allocate an id")


def _require_tables(connection):
    if not schema.nutrition_present(connection):
        raise ValidationError("Nutrition is not set up yet. The owner must run: python -m services.nutrition_admin migrate")


def _athlete_id(connection):
    row = connection.execute("SELECT id FROM athletes ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise ValidationError("No athlete is set up yet.")
    return row[0]


def _check_date(value, context):
    if not EARLIEST_DATE <= value <= (context.now.astimezone().date() + timedelta(days=1)).isoformat():
        raise ValidationError("meal_date must be a real date, not in the future.")


def _check_range(spec, where):
    low, high, amount = spec.get("amount_low"), spec.get("amount_high"), spec.get("amount")
    if (low is None) != (high is None):
        raise ValidationError(f"{where}: give both amount_low and amount_high, or neither.")
    if low is not None:
        if amount is None or not low <= amount <= high:
            raise ValidationError(f"{where}: amount must sit between amount_low and amount_high.")
    if amount is not None and not spec.get("unit"):
        raise ValidationError(f"{where}: an amount needs a unit.")


# ---------- foods ----------

FOOD_COLUMNS = ("id, food_uid, name, brand, source, verification, fdc_id, basis, per_100_json, serving_json, portions_json, "
                "retired_at, replaced_by, data_type, overrides_fdc_id, source_note")


def _food(row):
    return {"id": row[0], "uid": row[1], "name": row[2], "brand": row[3], "source": row[4], "verification": row[5], "fdc_id": row[6],
            "basis": row[7], "per_100": json.loads(row[8]), "serving": json.loads(row[9]) if row[9] else None,
            "portions": json.loads(row[10]), "retired_at": row[11], "replaced_by": row[12], "data_type": row[13],
            "overrides_fdc_id": row[14], "source_note": row[15]}


def _load_food(connection, uid, follow):
    for _ in range(10):
        row = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE food_uid = ?", (uid,)).fetchone()
        if row is None:
            raise ValidationError(f"No saved food {uid}. Use resolve_food to find the food_id.")
        food = _food(row)
        if follow and food["replaced_by"]:
            uid = food["replaced_by"]
            continue
        return food
    raise ValidationError(f"Food {uid} has a replacement chain that is too long.")


def _insert_food(connection, context, *, name, brand, source, verification, fdc_id=None, data_type=None, overrides_fdc_id=None, basis,
                 per_100, serving=None, portions=(), source_note=None, original_text=None):
    uid = _uid(connection, "f_", "nutrition_foods", "food_uid")
    key = name_key(name)
    if connection.execute("SELECT 1 FROM nutrition_foods WHERE name_key = ? AND retired_at IS NULL", (key,)).fetchone():
        if fdc_id is None:
            raise ValidationError(f"A saved food named '{name}' already exists.")
        name = f"{name[:60]} (FDC {fdc_id})"
        key = name_key(name)
    connection.execute(
        "INSERT INTO nutrition_foods(food_uid, name, name_key, brand, source, verification, fdc_id, data_type, overrides_fdc_id, basis, per_100_json, "
        "serving_json, portions_json, source_note, original_text, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, name, key, brand, source, verification, fdc_id, data_type, overrides_fdc_id, basis, _dump(per_100), _dump(serving) if serving else None,
         _dump(list(portions)), source_note, original_text, context.now.isoformat(timespec="seconds"), context.actor.name))
    return _load_food(connection, uid, follow=False)


def _snapshot_usda(connection, context, fdc_id):
    cached = usda.cached_food(usda.cache_path(), fdc_id)
    if cached is None:
        raise ValidationError(f"USDA food {fdc_id} has not been looked up yet. Call resolve_food with fdc_id={fdc_id} first.")
    food, fetched = cached
    serving = {"amount": food["serving"]["amount"], "unit": food["serving"]["unit"]} if food.get("serving") else None
    note = f"USDA FoodData Central, FDC ID {fdc_id} ({food.get('data_type')}), retrieved {fetched[:10]}"
    return _insert_food(connection, context, name=(food.get("description") or f"USDA food {fdc_id}").strip()[:80], brand=food.get("brand"), source="usda",
                        verification="verified", fdc_id=fdc_id, data_type=food.get("data_type"), basis=food["basis"], per_100=food["per_100"],
                        serving=serving, portions=food.get("portions", []), source_note=note)


def _food_for_fdc(connection, context, fdc_id):
    """A saved branded override wins; otherwise the existing USDA snapshot; otherwise snapshot from the cache."""
    for where in ("overrides_fdc_id = ?", "fdc_id = ? AND source = 'usda'"):
        row = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE {where} AND retired_at IS NULL ORDER BY id DESC LIMIT 1", (fdc_id,)).fetchone()
        if row:
            return _food(row)
    return _snapshot_usda(connection, context, fdc_id)


def _resolve(connection, context, spec, follow):
    if spec.get("food_uid"):
        return _load_food(connection, spec["food_uid"], follow)
    if (spec.get("food") is None) == (spec.get("fdc_id") is None):
        raise ValidationError(f"Item '{spec.get('name') or spec.get('key') or '?'}': give exactly one of food (saved food_id) or fdc_id (USDA).")
    if spec.get("food"):
        return _load_food(connection, spec["food"], follow=True)
    return _food_for_fdc(connection, context, spec["fdc_id"])


def _compute(connection, context, spec, follow, taken):
    _check_range(spec, spec.get("name") or spec.get("key") or "item")
    food = _resolve(connection, context, spec, follow)
    spec = dict(spec)
    spec["key"] = _free_key(spec.get("key"), spec.get("name") or food["name"], taken)
    taken.add(spec["key"])
    return calc.compute_item(food, spec)


def _free_key(wanted, name, taken):
    if wanted:
        if wanted in taken:
            raise ValidationError(f"Two items share the key '{wanted}'. Give each item its own key.")
        return wanted
    base = slug(name)
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base[:26]}-{n}", n + 1
    return candidate


def _spec(item):
    return {k: item[k] for k in INPUT_KEYS if item.get(k) is not None}


def _find(items, key):
    for index, item in enumerate(items):
        if item["key"] == key:
            return index
    raise ValidationError(f"No item '{key}' here. Items: {', '.join(i['key'] for i in items) or '(none)'}")


def _apply_edits(connection, context, base_specs, params, follow_base):
    """Start from item specs (a recipe's or a meal's), apply exclusions/removals, adjustments, substitutions and additions,
    and return (computed items, excluded)."""
    specs = [dict(s) for s in base_specs]
    excluded, replaced = [], []
    for key in list(params.get("exclude", [])) + list(params.get("remove", [])):
        index = _find(specs, key)
        excluded.append({"key": key, "name": specs.pop(index).get("name")})
    for adjustment in params.get("adjust", []):
        spec = specs[_find(specs, adjustment["key"])]
        changed = {k: v for k, v in adjustment.items() if k != "key"}
        if {"amount", "unit"} & set(changed):
            for stale in ("amount_low", "amount_high"):
                spec.pop(stale, None)
            if "unit" in changed and "portion" not in changed:
                spec.pop("portion", None)  # a new unit makes the old portion name meaningless
            changed.setdefault("precision", "estimated")
        spec.update(changed)
    for substitution in params.get("substitute", []):
        index = _find(specs, substitution["key"])
        old = specs[index]
        new = dict(substitution["with"])
        specs[index] = new
        replaced.append((len(excluded), index))
        excluded.append({"key": old["key"], "name": old.get("name")})
    specs.extend(dict(s) for s in params.get("items", []))
    if len(specs) > MAX_ITEMS:
        raise ValidationError(f"A meal can have at most {MAX_ITEMS} items.")
    taken = set()
    for spec in specs:  # explicit keys claim their names first
        if spec.get("key"):
            if spec["key"] in taken:
                raise ValidationError(f"Two items share the key '{spec['key']}'.")
            taken.add(spec["key"])
    computed = []
    for spec in specs:
        wanted = spec.get("key")
        local = set(taken) - {wanted} if wanted else set(taken)
        item = _compute(connection, context, spec, follow=follow_base and bool(spec.get("food_uid")), taken=local)
        if not wanted:
            taken.add(item["key"])
        computed.append(item)
    for position, index in replaced:  # say what each swapped-out item was replaced with, by the new item's own name
        excluded[position]["replaced_by"] = computed[index]["name"]
    return computed, excluded


def _with_not_eaten(excluded, names):
    """Add athlete-stated negations ('no banana') to the exclusions once each."""
    known = {(e.get("name") or "").lower() for e in excluded}
    return excluded + [{"key": None, "name": n.strip()} for n in names if n.strip() and n.strip().lower() not in known]


def _brief(item):
    keep = ("key", "name", "amount", "unit", "portion", "precision", "amount_low", "amount_high", "base_amount", "basis", "nutrients", "ranges",
            "status", "unknown_reason", "missing_nutrients", "fdc_id", "source", "food_verification", "note")
    return {k: item[k] for k in keep if k in item}


# ---------- save_food ----------

def save_food(connection, params, context):
    _require_tables(connection)
    source = params["source"]
    name = params["name"].strip()
    if not name:
        raise ValidationError("name must not be empty.")
    if source == "usda":
        for field in ("per_100", "label_serving", "basis", "overrides_fdc_id"):
            if field in params:
                raise ValidationError(f"{field} does not go with source=usda: values come from USDA itself.")
        if "fdc_id" not in params:
            raise ValidationError("source=usda needs fdc_id from resolve_food.")
        existing = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE fdc_id = ? AND source = 'usda' AND retired_at IS NULL", (params["fdc_id"],)).fetchone()
        if existing:
            return _saved(_food(existing), duplicate=True)
        return _saved(_snapshot_usda(connection, context, params["fdc_id"]), duplicate=False)
    if "fdc_id" in params:
        raise ValidationError("fdc_id only goes with source=usda. Use overrides_fdc_id to replace a USDA entry with label values.")
    if "basis" not in params:
        raise ValidationError("basis (g or ml) is required for label and estimate foods.")
    if ("per_100" in params) == ("label_serving" in params):
        raise ValidationError("Give exactly one of per_100 or label_serving.")
    basis, serving = params["basis"], None
    if "label_serving" in params:
        label = params["label_serving"]
        if label["unit"] != basis:
            raise ValidationError("label_serving.unit must match basis.")
        per_100 = calc.per_100_from_serving(label["amount"], {n: label.get(n) for n in calc.NUTRIENTS})
        serving = {"amount": label["amount"], "unit": label["unit"]}
    else:
        per_100 = {n: params["per_100"].get(n) for n in calc.NUTRIENTS}
    if all(v is None for v in per_100.values()):
        raise ValidationError("Give at least one nutrient value.")
    portions = [{"label": p["label"], "amount": p.get("amount", 1), "unit": p.get("unit"), "base": p["base"]} for p in params.get("portions", [])]
    verification = "verified" if source == "label" else "estimated"
    values = dict(source=source, verification=verification, basis=basis, per_100=per_100, serving=serving, portions=portions)
    if source == "estimate" and params.get("overrides_fdc_id"):
        raise ValidationError("An estimate cannot override a USDA entry; only label values can.")

    active = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE name_key = ? AND retired_at IS NULL", (name_key(name),)).fetchone()
    old = _food(active) if active else None
    if old:
        same = all(old[k] == v for k, v in values.items() if k in old) and old["overrides_fdc_id"] == params.get("overrides_fdc_id")
        if same:
            return _saved(old, duplicate=True)
        if not params.get("replace"):
            raise ValidationError(f"A saved food named '{name}' exists ({old['uid']}) with different values. Set replace=true to supersede it.")
    if old:  # retire first so the unique active name is free; the replacement is linked afterwards
        connection.execute("UPDATE nutrition_foods SET retired_at = ? WHERE id = ?", (context.now.isoformat(timespec="seconds"), old["id"]))
    new = _insert_food(connection, context, name=name, brand=params.get("brand"), overrides_fdc_id=params.get("overrides_fdc_id"),
                       source_note=params.get("note"), original_text=params.get("text"), **values)
    if old:
        connection.execute("UPDATE nutrition_foods SET replaced_by = ? WHERE id = ?", (new["uid"], old["id"]))
    return _saved(new, duplicate=False, replaced=old["uid"] if old else None)


def _saved(food, duplicate, replaced=None):
    out = {"food_id": food["uid"], "name": food["name"], "source": food["source"], "verification": food["verification"], "basis": food["basis"],
           "per_100": food["per_100"], "duplicate": duplicate}
    if food["serving"]:
        out["serving"] = food["serving"]
    if replaced:
        out["replaced"] = replaced
    return out


# ---------- recipes ----------

def _recipe_row(connection, ref):
    column = "recipe_uid" if re.fullmatch(UID_RECIPE, ref) else "name_key"
    value = ref if column == "recipe_uid" else name_key(ref)
    row = connection.execute("SELECT id, recipe_uid, name, items_json, unspecified_json, revision FROM nutrition_recipes WHERE " + column + " = ?", (value,)).fetchone()
    if row is None:
        names = [r[0] for r in connection.execute("SELECT name FROM nutrition_recipes ORDER BY name")]
        raise ValidationError(f"No saved recipe '{ref}'. Saved recipes: {', '.join(names) or '(none yet)'}. Save it first with save_recipe.")
    return {"id": row[0], "uid": row[1], "name": row[2], "items": json.loads(row[3]), "unspecified": json.loads(row[4]), "revision": row[5]}


def save_recipe(connection, params, context):
    _require_tables(connection)
    name = params["name"].strip()
    computed, _ = _apply_edits(connection, context, [], {"items": params["items"]}, follow_base=False)
    specs = [_spec(i) for i in computed]
    unspecified = params.get("unspecified", [])
    now = context.now.isoformat(timespec="seconds")
    row = connection.execute("SELECT id, recipe_uid, items_json, unspecified_json, revision FROM nutrition_recipes WHERE name_key = ?", (name_key(name),)).fetchone()
    preview = calc.totals(computed, unspecified)
    if row is None:
        uid = _uid(connection, "r_", "nutrition_recipes", "recipe_uid")
        cursor = connection.execute(
            "INSERT INTO nutrition_recipes(recipe_uid, name, name_key, original_text, items_json, unspecified_json, revision, created_at, updated_at, created_by) "
            "VALUES (?,?,?,?,?,?,1,?,?,?)", (uid, name, name_key(name), params["text"], _dump(specs), _dump(unspecified), now, now, context.actor.name))
        connection.execute("INSERT INTO nutrition_recipe_revisions(recipe_id, revision, supplied_text, items_json, unspecified_json, created_at, actor) VALUES (?,1,?,?,?,?,?)",
                           (cursor.lastrowid, params["text"], _dump(specs), _dump(unspecified), now, context.actor.name))
        return {"recipe_id": uid, "name": name, "revision": 1, "duplicate": False, "items": [_brief(i) for i in computed], "totals": preview}
    if row[2] == _dump(specs) and row[3] == _dump(unspecified):
        return {"recipe_id": row[1], "name": name, "revision": row[4], "duplicate": True, "message": "This recipe is already saved exactly like this.", "totals": preview}
    if not params.get("update_existing"):
        raise ValidationError(f"A recipe named '{name}' already exists ({row[1]}). Set update_existing=true to save a new revision of it.")
    revision = row[4] + 1
    connection.execute("INSERT INTO nutrition_recipe_revisions(recipe_id, revision, supplied_text, items_json, unspecified_json, created_at, actor) VALUES (?,?,?,?,?,?,?)",
                       (row[0], revision, params["text"], _dump(specs), _dump(unspecified), now, context.actor.name))
    connection.execute("UPDATE nutrition_recipes SET items_json = ?, unspecified_json = ?, revision = ?, updated_at = ? WHERE id = ?",
                       (_dump(specs), _dump(unspecified), revision, now, row[0]))
    return {"recipe_id": row[1], "name": name, "revision": revision, "duplicate": False, "items": [_brief(i) for i in computed], "totals": preview}


# ---------- meals ----------

def _meal_state(meal_date, meal_type, time_local, items, excluded, unspecified, totals):
    return {"meal_date": meal_date, "meal_type": meal_type, "time": time_local, "items": items, "excluded": excluded, "unspecified": unspecified, "totals": totals}


def _meal_result(uid, revision, state, **extra):
    return {"meal_id": uid, "revision": revision, "meal_date": state["meal_date"], "meal_type": state["meal_type"], "time": state["time"],
            "items": [_brief(i) for i in state["items"]], "excluded": state["excluded"], "unspecified": state["unspecified"], "totals": state["totals"], **extra}


def _load_meal(connection, uid):
    row = connection.execute(
        "SELECT id, meal_uid, meal_date, meal_type, time_local, garmin_activity_id, recipe_uid, recipe_revision, original_text, items_json, excluded_json, "
        "unspecified_json, totals_json, revision, deleted_at FROM nutrition_meals WHERE meal_uid = ?", (uid,)).fetchone()
    if row is None:
        raise ValidationError(f"No meal {uid}. Use get_nutrition_day to find the meal_id.")
    return {"id": row[0], "uid": row[1], "state": _meal_state(row[2], row[3], row[4], json.loads(row[9]), json.loads(row[10]), json.loads(row[11]), json.loads(row[12])),
            "garmin_activity_id": row[5], "recipe_uid": row[6], "recipe_revision": row[7], "text": row[8], "revision": row[13], "deleted_at": row[14]}


def _check_activity(connection, garmin_id):
    if connection.execute("SELECT 1 FROM activities WHERE garmin_activity_id = ?", (garmin_id,)).fetchone() is None:
        raise ValidationError(f"No activity with Garmin ID {garmin_id} is in Corre Cortes. Use a garmin_activity_id from get_training_context.")


def log_meal(connection, params, context):
    _require_tables(connection)
    if not params["text"].strip():
        raise ValidationError("text must contain the athlete's words.")
    _check_date(params["meal_date"], context)
    if params.get("garmin_activity_id"):
        _check_activity(connection, params["garmin_activity_id"])
    recipe = None
    base = []
    if params.get("recipe"):
        recipe = _recipe_row(connection, params["recipe"])
        base = [dict(s) for s in recipe["items"]]
    elif params.get("exclude") or params.get("adjust") or params.get("substitute"):
        raise ValidationError("exclude, adjust and substitute only apply to a saved recipe. List foods in items instead.")
    if not base and not params.get("items"):
        raise ValidationError("A meal needs a recipe or at least one item.")

    meals = connection.execute("SELECT meal_uid, original_text, revision FROM nutrition_meals WHERE deleted_at IS NULL AND meal_date = ? AND meal_type = ?",
                               (params["meal_date"], params["meal_type"])).fetchall()
    for uid, text, revision in meals:
        if text == params["text"]:
            existing = _load_meal(connection, uid)
            return _meal_result(uid, revision, existing["state"], duplicate=True, message="These exact words are already logged for this meal; nothing new was added.")
    if meals and not params.get("add_another"):
        raise ValidationError(f"A {params['meal_type']} is already logged for {params['meal_date']} ({meals[0][0]}). If the athlete is fixing or adding to it, use correct_meal. "
                              f"If it is truly a second one, set add_another=true.")

    computed, excluded = _apply_edits(connection, context, base, params, follow_base=True)
    excluded = _with_not_eaten(excluded, params.get("not_eaten", []))
    unspecified = list(params.get("unspecified", [])) + (recipe["unspecified"] if recipe else [])
    totals = calc.totals(computed, unspecified)
    state = _meal_state(params["meal_date"], params["meal_type"], params.get("time"), computed, excluded, unspecified, totals)
    uid = _uid(connection, "m_", "nutrition_meals", "meal_uid")
    now = context.now.isoformat(timespec="seconds")
    cursor = connection.execute(
        "INSERT INTO nutrition_meals(meal_uid, athlete_id, meal_date, meal_type, time_local, garmin_activity_id, recipe_uid, recipe_revision, original_text, items_json, "
        "excluded_json, unspecified_json, totals_json, revision, created_at, updated_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
        (uid, _athlete_id(connection), params["meal_date"], params["meal_type"], params.get("time"), params.get("garmin_activity_id"),
         recipe["uid"] if recipe else None, recipe["revision"] if recipe else None, params["text"], _dump(computed), _dump(excluded), _dump(unspecified),
         _dump(totals), now, now, context.actor.name))
    connection.execute("INSERT INTO nutrition_meal_revisions(meal_id, revision, kind, supplied_text, state_before, state_after, created_at, actor) VALUES (?,1,'create',?,NULL,?,?,?)",
                       (cursor.lastrowid, params["text"], _dump(state), now, context.actor.name))
    extra = {"duplicate": False}
    if recipe:
        extra["recipe"] = {"recipe_id": recipe["uid"], "name": recipe["name"], "revision": recipe["revision"]}
    return _meal_result(uid, 1, state, **extra)


def correct_meal(connection, params, context):
    _require_tables(connection)
    meal = _load_meal(connection, params["meal_id"])
    if meal["deleted_at"]:
        raise ValidationError("That meal was deleted. Log a new meal instead.")
    if params.get("expected_revision") not in (None, meal["revision"]):
        raise ValidationError(f"The meal is now at revision {meal['revision']}, not {params['expected_revision']}. Read it again with get_nutrition_day first.")
    if not params["text"].strip():
        raise ValidationError("text must contain the athlete's words.")
    before = meal["state"]
    meal_date = params.get("meal_date", before["meal_date"])
    _check_date(meal_date, context)
    specs = [_spec(i) for i in before["items"]]
    computed, removed = _apply_edits(connection, context, specs, params, follow_base=False)
    unspecified = params["unspecified"] if "unspecified" in params else before["unspecified"]
    totals = calc.totals(computed, unspecified)
    excluded = _with_not_eaten(before["excluded"] + removed, params.get("not_eaten", []))
    added = [i["name"].lower() for i in computed]  # adding back something that was "not eaten" is a new change: the negation no longer holds
    excluded = [e for e in excluded if not (e.get("key") is None and any(e["name"].lower() in name for name in added))]
    after = _meal_state(meal_date, params.get("meal_type", before["meal_type"]), params.get("time", before["time"]), computed, excluded, unspecified, totals)
    last = connection.execute("SELECT supplied_text, state_after FROM nutrition_meal_revisions WHERE meal_id = ? ORDER BY revision DESC LIMIT 1", (meal["id"],)).fetchone()
    if last and last[0] == params["text"] and last[1] == _dump(after):
        return _meal_result(meal["uid"], meal["revision"], before, duplicate=True, message="This correction is already recorded; nothing changed.")
    revision = meal["revision"] + 1
    now = context.now.isoformat(timespec="seconds")
    connection.execute("INSERT INTO nutrition_meal_revisions(meal_id, revision, kind, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,'correct',?,?,?,?,?)",
                       (meal["id"], revision, params["text"], _dump(before), _dump(after), now, context.actor.name))
    connection.execute("UPDATE nutrition_meals SET meal_date=?, meal_type=?, time_local=?, items_json=?, excluded_json=?, unspecified_json=?, totals_json=?, revision=?, updated_at=? WHERE id=?",
                       (after["meal_date"], after["meal_type"], after["time"], _dump(computed), _dump(after["excluded"]), _dump(unspecified), _dump(totals), revision, now, meal["id"]))
    return _meal_result(meal["uid"], revision, after, duplicate=False)


def delete_meal_preview(connection, params):
    _require_tables(connection)
    meal = _load_meal(connection, params["meal_id"])
    if meal["deleted_at"]:
        raise ValidationError("That meal is already deleted.")
    state = meal["state"]
    return {"meal_id": meal["uid"], "meal_date": state["meal_date"], "meal_type": state["meal_type"], "revision": meal["revision"],
            "starts_with": meal["text"][:120], "calories": state["totals"].get("calories"),
            "effect": "The meal will be hidden from daily totals. It stays in the database, marked deleted."}


def delete_meal(connection, params, context):
    _require_tables(connection)
    meal = _load_meal(connection, params["meal_id"])
    if meal["deleted_at"]:
        return {"meal_id": meal["uid"], "deleted": True, "already": True}
    now = context.now.isoformat(timespec="seconds")
    revision = meal["revision"] + 1
    connection.execute("INSERT INTO nutrition_meal_revisions(meal_id, revision, kind, supplied_text, state_before, state_after, created_at, actor) VALUES (?,?,'delete',NULL,?,NULL,?,?)",
                       (meal["id"], revision, _dump(meal["state"]), now, context.actor.name))
    connection.execute("UPDATE nutrition_meals SET deleted_at = ?, revision = ?, updated_at = ? WHERE id = ?", (now, revision, now, meal["id"]))
    return {"meal_id": meal["uid"], "deleted": True, "already": False}


OPERATIONS = [
    Operation("nutrition.save_food", SCOPE, SAVE_FOOD_SCHEMA, save_food, TABLES, tool_name="save_food",
              description="Save a food so it can be reused: a USDA entry (source=usda with fdc_id from resolve_food), values the athlete read from a package label "
                          "(source=label, per serving or per 100 g/ml; use overrides_fdc_id so the label replaces a USDA branded entry), or your own approximate values "
                          "(source=estimate, which stays marked as an estimate). Never invent values: leave out any nutrient the athlete did not give."),
    Operation("nutrition.save_recipe", SCOPE, SAVE_RECIPE_SCHEMA, save_recipe, TABLES, tool_name="save_recipe",
              description="Save a reusable recipe such as 'classic breakfast' from the athlete's own description. Each item names a food (saved food_id or a USDA fdc_id looked up "
                          "with resolve_food) and a quantity; leave out the amount if the athlete gave none. Returns the recipe's totals with what is unknown or estimated."),
    Operation("nutrition.log_meal", SCOPE, LOG_MEAL_SCHEMA, log_meal, TABLES, tool_name="log_meal",
              description="Log a meal for a date. Pass the athlete's own words in text. Either use a saved recipe (with exclude for things they did not have, adjust for different "
                          "quantities, substitute for swaps) or list foods in items; items can also add extras to a recipe. Quantities not given stay unknown, not zero. "
                          "Repeating the same words is safe. A second meal of the same type on the same date needs add_another=true; to fix a meal already logged use correct_meal."),
    Operation("nutrition.correct_meal", SCOPE, CORRECT_MEAL_SCHEMA, correct_meal, TABLES, tool_name="correct_meal",
              description="Correct a meal already logged (same meal_id, new revision, no duplicate meal): change quantities (adjust), remove items they did not have, swap foods "
                          "(substitute), add items, or change date, type or time. Give the athlete's correction words in text. The original words are kept."),
    Operation("nutrition.delete_meal", SCOPE, DELETE_MEAL_SCHEMA, delete_meal, TABLES, high_impact=True, preview=delete_meal_preview, tool_name="delete_meal",
              description="Remove a meal from the log (it is hidden, not erased). Needs confirmation."),
]


# ---------- reads ----------

RESOLVE_ARGUMENTS = {"query", "fdc_id", "limit"}
DAY_ARGUMENTS = {"date", "until_date"}
MAX_DAYS = 31


def tables_exist(connection):
    return schema.nutrition_present(connection)


def _saved_food_view(food):
    out = {"food_id": food["uid"], "name": food["name"], "source": food["source"], "verification": food["verification"], "basis": food["basis"],
           "per_100": food["per_100"]}
    for key in ("brand", "serving", "overrides_fdc_id", "fdc_id"):
        if food.get(key):
            out[key] = food[key]
    if food["portions"]:
        out["portions"] = food["portions"]
    return out


def _recipe_view(connection, recipe):
    computed = []
    for spec in recipe["items"]:
        try:
            food = _load_food(connection, spec["food_uid"], follow=True)
            computed.append(calc.compute_item(food, dict(spec, key=spec.get("key"))))
        except ValidationError:
            continue
    return {"recipe_id": recipe["uid"], "name": recipe["name"], "revision": recipe["revision"],
            "items": [_brief(i) for i in computed], "unspecified": recipe["unspecified"], "totals": calc.totals(computed, recipe["unspecified"])}


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def resolve(connection, arguments, client):
    """Saved foods and recipes, plus USDA candidates (or full detail for one fdc_id). Read-only for the production database."""
    arguments = arguments or {}
    unknown = set(arguments) - RESOLVE_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    limit = arguments.get("limit", 8)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 15:
        raise ValueError("limit must be an integer from 1 to 15")
    query = arguments.get("query")
    if query is not None and (not isinstance(query, str) or not 1 <= len(query.strip()) <= 100):
        raise ValueError("query must be 1 to 100 characters")
    fdc_id = arguments.get("fdc_id")
    if fdc_id is not None and (isinstance(fdc_id, bool) or not isinstance(fdc_id, int) or fdc_id < 1):
        raise ValueError("fdc_id must be a positive integer")
    if query and fdc_id:
        raise ValueError("Give query or fdc_id, not both.")

    ready = tables_exist(connection)
    result = {"nutrition_ready": ready}
    if not ready:
        result["note"] = "Nutrition logging is not set up yet, so nothing can be saved. USDA lookups still work."
    saved, recipes = [], []
    if ready:
        if fdc_id:
            rows = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE (fdc_id = ? OR overrides_fdc_id = ?) AND retired_at IS NULL", (fdc_id, fdc_id)).fetchall()
        elif query:
            rows = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE retired_at IS NULL AND (name_key LIKE ? ESCAPE '\\' OR brand LIKE ? ESCAPE '\\') "
                                      "ORDER BY name LIMIT ?", (_like(name_key(query)), _like(query.strip()), limit)).fetchall()
        else:
            rows = connection.execute(f"SELECT {FOOD_COLUMNS} FROM nutrition_foods WHERE retired_at IS NULL AND source != 'usda' ORDER BY name LIMIT 50").fetchall()
        saved = [_saved_food_view(_food(r)) for r in rows]
        if not fdc_id:
            where, args = "", ()
            if query:
                where, args = "WHERE name_key LIKE ? ESCAPE '\\'", (_like(name_key(query)),)
            recipe_rows = connection.execute(f"SELECT id, recipe_uid, name, items_json, unspecified_json, revision FROM nutrition_recipes {where} ORDER BY name LIMIT 20", args).fetchall()
            recipes = [_recipe_view(connection, {"id": r[0], "uid": r[1], "name": r[2], "items": json.loads(r[3]), "unspecified": json.loads(r[4]), "revision": r[5]}) for r in recipe_rows]
    result["saved_foods"] = saved
    if not fdc_id:
        result["saved_recipes"] = recipes
    if query or fdc_id:
        try:
            if fdc_id:
                found = client.food(fdc_id)
                food = found["food"]
                result["usda"] = {"food": {**food, "verification": "verified (USDA FoodData Central)"}, "from_cache": found["from_cache"], "stale": found["stale"],
                                  "retrieved_at": found["fetched_at"]}
                if any(f.get("overrides_fdc_id") == fdc_id for f in saved):
                    result["saved_override_note"] = "A saved label food overrides this USDA entry and will be used instead when you log it by fdc_id."
            else:
                found = client.search(query.strip(), limit)
                result["usda"] = {"candidates": found["foods"], "from_cache": found["from_cache"], "stale": found["stale"]}
        except usda.UsdaError as error:
            result["usda"] = {"available": False, "reason": str(error), "code": error.code}
    result["guidance"] = ("Prefer a saved food or recipe when one matches. For a USDA candidate, call resolve_food with its fdc_id to get portions before using it in log_meal or "
                          "save_recipe. Candidate values are per 100 g (or ml) of the food. Ask the athlete rather than guess when several candidates differ or a quantity is missing.")
    return result


def _meal_day_view(row, corrections):
    state = json.loads(row[5])
    out = {"meal_id": row[0], "meal_type": row[1], "time": row[2], "revision": row[3], "original_text": row[4],
           "items": [_brief(i) for i in state], "excluded": json.loads(row[6]), "unspecified": json.loads(row[7]), "totals": json.loads(row[8])}
    if row[9]:
        out["garmin_activity_id"] = row[9]
    if corrections:
        out["corrections"] = corrections
    return out


def get_day(connection, arguments):
    """Meals and totals for a date (or a short range). Read-only."""
    arguments = arguments or {}
    unknown = set(arguments) - DAY_ARGUMENTS
    if unknown:
        raise ValueError(f"Unknown argument(s): {', '.join(sorted(unknown))}")
    try:
        start = date.fromisoformat(arguments["date"])
        end = date.fromisoformat(arguments.get("until_date", arguments["date"]))
    except (KeyError, TypeError, ValueError):
        raise ValueError("date is required and must look like 2026-12-07 (until_date is optional)")
    if end < start or (end - start).days >= MAX_DAYS:
        raise ValueError(f"until_date must not be before date, and the range at most {MAX_DAYS} days")
    if not tables_exist(connection):
        return {"days": [], "note": "Nutrition logging is not set up yet."}
    days = []
    current = start
    while current <= end:
        rows = connection.execute(
            "SELECT meal_uid, meal_type, time_local, revision, original_text, items_json, excluded_json, unspecified_json, totals_json, garmin_activity_id, id "
            "FROM nutrition_meals WHERE deleted_at IS NULL AND meal_date = ? ORDER BY COALESCE(time_local, '99:99'), id", (current.isoformat(),)).fetchall()
        meals = []
        for row in rows:
            corrections = [{"revision": r[0], "at": r[1], "text": r[2]} for r in connection.execute(
                "SELECT revision, created_at, supplied_text FROM nutrition_meal_revisions WHERE meal_id = ? AND kind = 'correct' ORDER BY revision", (row[10],))]
            meals.append(_meal_day_view(row, corrections))
        entry = {"date": current.isoformat(), "meals": meals}
        entry["totals"] = calc.add_totals([m["totals"] for m in meals]) if meals else None
        days.append(entry)
        current += timedelta(days=1)
    return {"days": days, "reading_guide": (
        "totals are sums of what is known. status verified means label/USDA values with weighed, measured or counted amounts; estimated means at least one estimate; "
        "incomplete means something was unknown or not counted (see unknown_items, incomplete_nutrients, unspecified) so the totals are a floor, not a full count. "
        "A null value is unknown, not zero. original_text is the athlete's own words; the latest correction wins.")}
