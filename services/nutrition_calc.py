"""Deterministic nutrition math. No database, no network, no randomness.

A food holds per-100 values in its `basis` (g or ml): calories, protein_g, carbs_g, fat_g. Any value may be None = unknown.
An item is a quantity of a food: amount + unit (+ portion name for counts) + how precisely it was known.

Rules
- A missing quantity or a quantity that cannot be converted gives unknown (None), never zero.
- Weight units convert to grams, volume units to millilitres. Crossing between weight and volume needs a density, which is only
  taken from one of the food's own household portions (for example "1 cup" = 240 g). Nothing is guessed.
- Decimal arithmetic, ROUND_HALF_UP to one decimal place (after clearing storage noise at four decimals), so the same input always gives the same output.
- Item status: unknown (cannot be computed), estimated (the food values or the quantity are an estimate), verified
  (label/USDA values and a weighed, measured or counted quantity).
"""

import re
from decimal import Decimal, ROUND_HALF_UP

NUTRIENTS = ("calories", "protein_g", "carbs_g", "fat_g")
WEIGHT_G = {"g": Decimal(1), "kg": Decimal(1000), "oz": Decimal("28.349523125"), "lb": Decimal("453.59237")}
VOLUME_ML = {"ml": Decimal(1), "l": Decimal(1000), "fl_oz": Decimal("29.5735295625"), "cup": Decimal("236.5882365"),
             "tbsp": Decimal("14.78676478125"), "tsp": Decimal("4.92892159375")}
UNITS = list(WEIGHT_G) + list(VOLUME_ML) + ["serving", "count"]
PRECISIONS = ["weighed", "measured", "counted", "estimated"]
RELIABLE = {"weighed", "measured", "counted"}
ONE_DECIMAL = Decimal("0.1")
EIGHT_DECIMALS = Decimal("0.00000001")
FOUR_DECIMALS = Decimal("0.0001")


def D(value):
    return None if value is None else Decimal(str(value))


def round1(value):
    return None if value is None else value.quantize(ONE_DECIMAL, rounding=ROUND_HALF_UP)


def num(value):
    """Decimal -> float for JSON (one decimal, so the float repr is exact enough to be reparsed identically)."""
    return None if value is None else float(value)


def per_100_from_serving(amount, values):
    """Label values per serving of `amount` (g or ml) -> per 100, kept to eight decimals so that rounding does not compound."""
    amount = D(amount)
    return {n: (None if values.get(n) is None else float((D(values[n]) * 100 / amount).quantize(EIGHT_DECIMALS, rounding=ROUND_HALF_UP)))
            for n in NUTRIENTS}


# ---------- unit conversion ----------

def _density(food):
    """Portion-derived conversion between weight and volume: returns (kind, factor) or None.
    basis g with a volume portion -> ('g_per_ml', x); basis ml with a weight portion -> ('ml_per_g', x)."""
    for portion in food.get("portions", []):
        unit, base, amount = portion.get("unit"), portion.get("base"), portion.get("amount") or 1
        if not unit or not base:
            continue
        if food["basis"] == "g" and unit in VOLUME_ML:
            return "g_per_ml", D(base) / (D(amount) * VOLUME_ML[unit])
        if food["basis"] == "ml" and unit in WEIGHT_G:
            return "ml_per_g", D(base) / (D(amount) * WEIGHT_G[unit])
    return None


def _plain(label):
    """A USDA portion label without its leading number: '1.0 large' -> 'large'."""
    return re.sub(r"^[\d./\s]+", "", label.strip().lower()).strip()


def _without_parentheses(text):
    return re.sub(r"\s*\(.*?\)", "", text).strip(" ,")


def _count_portion(food, name):
    """Pick the portion a count refers to ('large' egg, 'medium' banana). Never guesses between several."""
    portions = food.get("portions", [])
    counted = [p for p in portions if not p.get("unit")]
    if name:
        wanted = name.strip().lower()
        for same in (lambda p: _plain(p["label"]) == wanted,                      # "1.0 large" is "large"
                     lambda p: _without_parentheses(_plain(p["label"])) == wanted,  # '1.0 medium (7" long)' is "medium"
                     lambda p: set(re.findall(r"[a-z0-9]+", wanted)) <= set(re.findall(r"[a-z0-9]+", p["label"].lower()))):
            matches = [p for p in portions if same(p)]
            if len(matches) == 1:
                return matches[0], None
            if len(matches) > 1:
                return None, f"portion '{name}' matches several sizes"
        return None, f"no portion matching '{name}'"
    if len(counted) == 1:
        return counted[0], None
    return None, "needs a portion name (for example 'large' or 'slice')" if counted else "this food has no counted portions"


def base_quantity(food, amount, unit, portion=None):
    """Quantity in the food's basis (g or ml) as a Decimal, or (None, reason)."""
    amount = D(amount)
    basis = food["basis"]
    if unit in WEIGHT_G:
        grams = amount * WEIGHT_G[unit]
        if basis == "g":
            return grams, None
        density = _density(food)
        if density and density[0] == "ml_per_g":
            return grams * density[1], None
        return None, "weight given for a food measured by volume, and no household portion gives its density"
    if unit in VOLUME_ML:
        ml = amount * VOLUME_ML[unit]
        if basis == "ml":
            return ml, None
        density = _density(food)
        if density and density[0] == "g_per_ml":
            return ml * density[1], None
        return None, "volume given for a food measured by weight, and no household portion gives its density"
    if unit == "serving":
        serving = food.get("serving")
        if not serving:
            return None, "this food has no serving size"
        return amount * D(serving["amount"]), None
    if unit == "count":
        chosen, reason = _count_portion(food, portion)
        if chosen is None:
            return None, reason
        return amount * D(chosen["base"]) / D(chosen.get("amount") or 1), None
    return None, f"unknown unit {unit}"


# ---------- items ----------

def _scaled(food, base):
    # Clear the last digits of stored per-100 values (4 decimals) before the one-decimal rounding, so an exact half such as 43.75
    # from a label serving is not pushed down to 43.7 by storage precision.
    return {n: (None if food["per_100"].get(n) is None else round1((D(food["per_100"][n]) * base / 100).quantize(FOUR_DECIMALS, rounding=ROUND_HALF_UP)))
            for n in NUTRIENTS}


def compute_item(food, item):
    """item: {amount?, unit?, portion?, precision?, amount_low?, amount_high?, name?, key?, note?}.
    Returns the item's inputs plus nutrients (floats or None), status and, when known, a low/high range."""
    out = {k: item[k] for k in ("key", "amount", "unit", "portion", "precision", "amount_low", "amount_high", "note") if item.get(k) is not None}
    out.update({"food_uid": food["uid"], "name": item.get("name") or food["name"], "fdc_id": food.get("fdc_id"), "source": food["source"],
                "food_verification": food["verification"], "basis": food["basis"]})
    out["precision"] = item.get("precision") or "estimated"
    reason, base = None, None
    if item.get("amount") is None:
        reason = "no quantity given"
    else:
        base, reason = base_quantity(food, item["amount"], item.get("unit"), item.get("portion"))
    if base is None:
        out.update({"nutrients": {n: None for n in NUTRIENTS}, "status": "unknown", "unknown_reason": reason})
        return out
    nutrients = _scaled(food, base)
    out["base_amount"] = num(round1(base))
    out["nutrients"] = {n: num(v) for n, v in nutrients.items()}
    reliable = food["verification"] == "verified" and out["precision"] in RELIABLE
    out["status"] = "verified" if reliable else "estimated"
    if item.get("amount_low") is not None and item.get("amount_high") is not None:
        low, _ = base_quantity(food, item["amount_low"], item["unit"], item.get("portion"))
        high, _ = base_quantity(food, item["amount_high"], item["unit"], item.get("portion"))
        if low is not None and high is not None:
            lo, hi = _scaled(food, low), _scaled(food, high)
            out["ranges"] = {n: [num(lo[n]), num(hi[n])] for n in NUTRIENTS if lo[n] is not None}
    missing = [n for n in NUTRIENTS if nutrients[n] is None]
    if missing:
        out["missing_nutrients"] = missing
    return out


# ---------- totals ----------

def totals(items, unspecified=()):
    """Sum what is known. A nutrient nobody could supply stays None, not 0. Says what is missing or estimated."""
    sums = {n: None for n in NUTRIENTS}
    low = {n: None for n in NUTRIENTS}
    high = {n: None for n in NUTRIENTS}
    incomplete = {}
    unknown_items, estimated_items = [], []
    for item in items:
        if item["status"] == "unknown":
            unknown_items.append(item["name"])
            continue
        if item["status"] == "estimated":
            estimated_items.append(item["name"])
        for n in NUTRIENTS:
            value = item["nutrients"][n]
            if value is None:
                incomplete.setdefault(n, []).append(item["name"])
                continue
            rng = item.get("ranges", {}).get(n, [value, value])
            sums[n] = D(value) + (sums[n] or 0)
            low[n] = D(rng[0]) + (low[n] or 0)
            high[n] = D(rng[1]) + (high[n] or 0)
    result = {n: num(round1(sums[n])) for n in NUTRIENTS}
    if any(low[n] != sums[n] or high[n] != sums[n] for n in NUTRIENTS if sums[n] is not None):
        result["low"] = {n: num(round1(low[n])) for n in NUTRIENTS}
        result["high"] = {n: num(round1(high[n])) for n in NUTRIENTS}
    if unknown_items:
        result["unknown_items"] = unknown_items
    if estimated_items:
        result["estimated_items"] = estimated_items
    if incomplete:
        result["incomplete_nutrients"] = incomplete
    if unspecified:
        result["unspecified"] = list(unspecified)
    result["status"] = "incomplete" if (unknown_items or incomplete or unspecified) else "estimated" if estimated_items else "verified"
    return result


def add_totals(totals_list):
    """Combine several totals (for a day). Known parts are added; incompleteness and estimation carry through."""
    sums = {n: None for n in NUTRIENTS}
    status_rank = {"verified": 0, "estimated": 1, "incomplete": 2}
    worst = "verified"
    notes = {"unknown_items": [], "estimated_items": [], "unspecified": []}
    incomplete = {}
    for t in totals_list:
        for n in NUTRIENTS:
            if t.get(n) is not None:
                sums[n] = D(t[n]) + (sums[n] or 0)
        if status_rank[t["status"]] > status_rank[worst]:
            worst = t["status"]
        for key in notes:
            notes[key] += t.get(key, [])
        for n, names in t.get("incomplete_nutrients", {}).items():
            incomplete.setdefault(n, []).extend(names)
    result = {n: num(round1(sums[n])) for n in NUTRIENTS}
    result.update({k: v for k, v in notes.items() if v})
    if incomplete:
        result["incomplete_nutrients"] = incomplete
    result["status"] = worst
    return result
