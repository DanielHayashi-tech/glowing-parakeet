"""USDA FoodData Central client.

- The API key is read from the environment variable USDA_FDC_API_KEY, or from an owner-only file
  (default ~/.config/corre-cortes/usda.key, override with CORRE_USDA_KEY_FILE). A key file readable by anyone else is refused.
  The key is sent in the X-Api-Key header, never in the URL, and never appears in logs, errors, the cache or the database.
- A search merges a wide pool (100 SR Legacy, 50 Foundation, 25 Branded candidates) and ranks it (rank_candidates) before applying the caller's limit.
- Results are normalized (per 100 g or ml, household portions, serving size) and cached in a SEPARATE sqlite file
  (temp/usda_cache.db), so read tools never write to the production database. Stored foods snapshot from this cache.
  Foundation, SR Legacy and Survey foods do not change and never expire; Branded foods are refreshed after 90 days,
  searches after 30. If the API is unreachable, an expired cache entry is served and marked stale.
- Handlers in the write layer never call the network: they read this cache (cached_food) only.
"""

import json
import os
import re
import sqlite3
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = "https://api.nal.usda.gov/fdc/v1"
KEY_ENV = "USDA_FDC_API_KEY"
KEY_FILE_ENV = "CORRE_USDA_KEY_FILE"
CACHE_ENV = "CORRE_USDA_CACHE"
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 6_000_000  # a page of 100 search results with full nutrient lists is about 3 MB
SEARCH_TTL_DAYS, BRANDED_TTL_DAYS = 30, 90
STABLE_TYPES = {"Foundation", "SR Legacy", "Survey (FNDDS)"}
DEFAULT_TYPES = ("Foundation", "SR Legacy", "Branded")
ALL_TYPES = ("Foundation", "SR Legacy", "Survey (FNDDS)", "Branded")
ENERGY_NUMBERS = ("208", "957", "958")  # Energy (kcal), Atwater general, Atwater specific
NUTRIENT_NUMBERS = {"203": "protein_g", "204": "fat_g", "205": "carbs_g"}
UNIT_NAMES = {"cup": "cup", "tablespoon": "tbsp", "tbsp": "tbsp", "teaspoon": "tsp", "tsp": "tsp", "fl oz": "fl_oz", "fluid ounce": "fl_oz",
              "milliliter": "ml", "ml": "ml", "liter": "l", "ounce": "oz", "oz": "oz", "gram": "g", "g": "g", "pound": "lb", "lb": "lb"}
REPO_ROOT = Path(__file__).resolve().parent.parent


class UsdaError(Exception):
    """A failure that is safe to show: it never contains the key."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ---------- key ----------

def key_file_path():
    return Path(os.environ.get(KEY_FILE_ENV) or Path.home() / ".config" / "corre-cortes" / "usda.key")


def _clean_key(text):
    key = (text or "").strip()
    if not KEY_PATTERN.match(key):
        raise UsdaError("bad_key_format", "The USDA key does not look right: expected 16 to 128 letters, digits, - or _.")
    return key


def load_key():
    """(key, where) or raises UsdaError('no_key'|...). `where` is 'environment' or the file path, never the key."""
    env = os.environ.get(KEY_ENV)
    if env:
        return _clean_key(env), f"environment variable {KEY_ENV}"
    path = key_file_path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise UsdaError("no_key", f"No USDA key is configured. Run: python -m services.nutrition_admin set-usda-key  (file: {path})")
    if not stat.S_ISREG(info.st_mode):
        raise UsdaError("key_file_unsafe", f"{path} must be a regular file.")
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise UsdaError("key_file_unsafe", f"{path} must be owned by you and readable only by you: run chmod 600 on it.")
    return _clean_key(path.read_text()), str(path)


def write_key_file(key, path=None):
    """Create the owner-only key file (dir 700, file 600). Replaces an existing key atomically."""
    key = _clean_key(key)
    path = Path(path or key_file_path())
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(key + "\n")
    os.replace(temporary, path)
    os.chmod(path, 0o600)
    return path


# ---------- normalization ----------

def _calories_and_macros(nutrients):
    """nutrients: iterable of (number, unit, amount). Returns per-100 dict with None for anything absent."""
    out = {"calories": None, "protein_g": None, "carbs_g": None, "fat_g": None}
    for number, unit, amount in nutrients:
        if amount is None:
            continue
        if number in ENERGY_NUMBERS and str(unit).upper() == "KCAL":
            if out["calories"] is None or number == "208":
                out["calories"] = amount
        elif number in NUTRIENT_NUMBERS and str(unit).upper() == "G":
            out[NUTRIENT_NUMBERS[number]] = amount
    return out


def _basis_and_serving(food):
    unit = str(food.get("servingSizeUnit") or "").lower()
    basis = "ml" if unit in ("ml", "mlt") else "g"
    serving = None
    if food.get("servingSize") and unit in ("g", "grm", "ml", "mlt"):
        serving = {"amount": food["servingSize"], "unit": "ml" if basis == "ml" else "g", "household": food.get("householdServingFullText")}
    return basis, serving


def _portions(food):
    out = []
    for p in food.get("foodPortions") or []:
        base = p.get("gramWeight")
        if not base:
            continue
        measure = ((p.get("measureUnit") or {}).get("name") or "").lower()
        unit = UNIT_NAMES.get(measure)
        label = (p.get("portionDescription") or "").strip() or f"{p.get('amount') or 1} {p.get('modifier') or measure}".strip()
        out.append({"label": label[:80], "amount": p.get("amount") or 1, "unit": unit, "base": base})
    return out


def normalize_search_item(food):
    basis, serving = _basis_and_serving(food)
    numbers = [(str(n.get("nutrientNumber")), n.get("unitName"), n.get("value")) for n in food.get("foodNutrients") or []]
    return {"fdc_id": food.get("fdcId"), "description": food.get("description"), "data_type": food.get("dataType"),
            "brand": food.get("brandName") or food.get("brandOwner"), "basis": basis, "serving": serving,
            "per_100": _calories_and_macros(numbers)}


def normalize_food(food):
    basis, serving = _basis_and_serving(food)
    numbers = []
    for n in food.get("foodNutrients") or []:
        info = n.get("nutrient") or {}
        numbers.append((str(info.get("number") or n.get("nutrientNumber")), info.get("unitName") or n.get("unitName"), n.get("amount", n.get("value"))))
    return {"fdc_id": food.get("fdcId"), "description": food.get("description"), "data_type": food.get("dataType"),
            "brand": food.get("brandName") or food.get("brandOwner"), "basis": basis, "serving": serving,
            "per_100": _calories_and_macros(numbers), "portions": _portions(food)}


# ---------- cache ----------

def cache_path():
    return Path(os.environ.get(CACHE_ENV) or REPO_ROOT / "temp" / "usda_cache.db")


def _open_cache(path, create):
    if not create and not Path(path).exists():
        return None
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.execute("CREATE TABLE IF NOT EXISTS usda_cache (kind TEXT NOT NULL, key TEXT NOT NULL, fetched_at TEXT NOT NULL, "
                       "payload TEXT NOT NULL, PRIMARY KEY (kind, key))")
    return connection


def cached_food(path, fdc_id):
    """(normalized food, fetched_at) from the cache without touching the network, or None."""
    connection = _open_cache(path, create=False)
    if connection is None:
        return None
    try:
        row = connection.execute("SELECT payload, fetched_at FROM usda_cache WHERE kind='food' AND key=?", (str(fdc_id),)).fetchone()
    finally:
        connection.close()
    return (json.loads(row[0]), row[1]) if row else None


# ---------- client ----------

def _http_get(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise UsdaError({401: "key_rejected", 403: "key_rejected", 404: "not_found", 429: "rate_limited"}.get(error.code, "http_error"),
                        {401: "USDA rejected the API key.", 403: "USDA rejected the API key.", 404: "USDA has no such food.",
                         429: "USDA rate limit reached; try again later."}.get(error.code, f"USDA returned HTTP {error.code}."))
    except (urllib.error.URLError, TimeoutError, OSError):
        raise UsdaError("unreachable", "Could not reach USDA FoodData Central (network or timeout).")
    if len(body) > MAX_RESPONSE_BYTES:
        raise UsdaError("too_large", "USDA response was unexpectedly large.")
    try:
        return json.loads(body)
    except ValueError:
        raise UsdaError("bad_response", "USDA returned something that was not JSON.")


GENERIC_POOLS = (("SR Legacy", 100), ("Foundation", 50))  # (data type, candidates to fetch); each answers in about a second
BRANDED_POOL = 25
RESERVED_BRANDED = 2
TYPE_RANK = {"Foundation": 0, "SR Legacy": 1, "Survey (FNDDS)": 2}


def _stem(word):
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("oes") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _tokens(text):
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower())]


# Words that mark a prepared or processed product. Such entries are demoted unless the query itself uses the word.
PROCESSED = {_stem(w) for w in (
    "sliced roll deli lunchmeat luncheon breaded nuggets tenders patty patties flavored flavor dehydrated powder chips puffed crackers cakes snacks "
    "babyfood juice syrup soup sauce restaurant mix bar drink candy cereal pudding dressing seasoning seasoned stuffed cookie cookies pie sandwich").split()}


def rank_candidates(query, foods, limit):
    """Order a merged pool of generic and branded candidates, then cut to `limit` (the cut comes last).

    1. Candidates that contain every query word (anywhere in the description or brand) come first.
    2. Then those whose first comma-separated phrase, the food's own name, contains a query word:
       "Bananas, raw" before "Pepper, banana, raw".
    3. Then plain foods before prepared or processed products, unless the query asks for one ("chicken breast" before "Chicken breast, roll, sliced").
    4. Then fewer extra words in that first phrase: "Rice, white" before "Rice cakes".
    5. Then generic (Foundation, SR Legacy, Survey) before branded.
    6. Then simpler descriptions (fewer commas: "Bananas, raw" before "Bananas, overripe, raw"), Foundation before SR Legacy, then USDA's own order.
    Branded foods stay findable: when the cut would drop them all, the best branded candidates take the last slots."""
    wanted = set(_tokens(query))

    def key(entry):
        order, food = entry
        description = food.get("description") or ""
        head = _tokens(description.split(",")[0])
        everything = set(_tokens(description)) | set(_tokens(food.get("brand")))
        branded = food.get("data_type") not in TYPE_RANK
        processed = bool((set(_tokens(description)) & PROCESSED) - wanted)
        return (not wanted <= everything, not wanted & set(head), processed, len([t for t in head if t not in wanted]), branded,
                description.count(","), TYPE_RANK.get(food.get("data_type"), 3), order)

    ranked = [food for _, food in sorted(enumerate(foods), key=key)]
    top = ranked[:limit]
    branded = [f for f in ranked if f.get("data_type") not in TYPE_RANK]
    reserve = min(RESERVED_BRANDED, len(branded)) if limit >= 4 else 0
    have = [f for f in top if f.get("data_type") not in TYPE_RANK]
    if len(have) < reserve:
        extra = [f for f in branded if f not in top][: reserve - len(have)]
        top = top[: limit - len(extra)] + extra
    return top


class UsdaClient:
    def __init__(self, key=None, cache=None, http=None, clock=None, timeout=TIMEOUT_SECONDS, sleep=time.sleep):
        self._key = key
        self.cache = Path(cache) if cache else cache_path()
        self.http = http or _http_get
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout = timeout
        self.sleep = sleep

    def available(self):
        try:
            self._get_key()
            return True, None
        except UsdaError as error:
            return False, str(error)

    def _get_key(self):
        return self._key or load_key()[0]

    def _request(self, path, params):
        url = f"{BASE_URL}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"X-Api-Key": self._get_key(), "Accept": "application/json", "User-Agent": "corre-cortes-nutrition"}
        last = None
        for attempt in range(2):
            try:
                return self.http(url, headers, self.timeout)
            except UsdaError as error:
                last = error
                if error.code not in ("unreachable", "http_error") or attempt:
                    break
                self.sleep(1)
        raise last

    def _fresh(self, fetched_at, days):
        return days is None or self.clock() - datetime.fromisoformat(fetched_at) < timedelta(days=days)

    def _cached(self, connection, kind, key):
        row = connection.execute("SELECT payload, fetched_at FROM usda_cache WHERE kind=? AND key=?", (kind, key)).fetchone()
        return (json.loads(row[0]), row[1]) if row else (None, None)

    def _store(self, connection, kind, key, payload):
        connection.execute("INSERT OR REPLACE INTO usda_cache(kind, key, fetched_at, payload) VALUES (?,?,?,?)",
                           (kind, key, self.clock().isoformat(timespec="seconds"), json.dumps(payload)))
        connection.commit()

    def search(self, query, limit=8, data_types=None):
        query = " ".join(str(query).split())
        if not 1 <= len(query) <= 100 or any(ord(c) < 32 for c in query):
            raise UsdaError("bad_query", "Search text must be 1 to 100 characters.")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
            raise UsdaError("bad_query", "limit must be 1 to 25.")
        types = tuple(data_types or DEFAULT_TYPES)
        if not set(types) <= set(ALL_TYPES):
            raise UsdaError("bad_query", f"data types must be among: {', '.join(ALL_TYPES)}")
        cache_key = json.dumps(["v2", query.lower(), limit, sorted(types)])
        connection = _open_cache(self.cache, create=True)
        try:
            payload, fetched = self._cached(connection, "search", cache_key)
            if payload is not None and self._fresh(fetched, SEARCH_TTL_DAYS):
                return {"foods": payload, "from_cache": True, "stale": False, "fetched_at": fetched}
            try:
                pool, warning = self._pool(query, limit, data_types)
            except UsdaError as error:
                if payload is not None and error.code in ("unreachable", "http_error", "rate_limited"):
                    return {"foods": payload, "from_cache": True, "stale": True, "fetched_at": fetched, "warning": str(error)}
                raise
            foods = rank_candidates(query, pool, limit)
            result = {"foods": foods, "from_cache": False, "stale": False, "fetched_at": self.clock().isoformat(timespec="seconds")}
            if warning:  # a partial answer is shown but not cached, so the next search tries branded foods again
                result["warning"] = warning
            else:
                self._store(connection, "search", cache_key, foods)
            return result
        finally:
            connection.close()

    def _pool(self, query, limit, data_types):
        """Candidates to rank. Default: a wide generic search plus a branded search, merged. The caller's limit is applied after ranking."""
        def fetch(types, size):
            data = self._request("/foods/search", {"query": query, "pageSize": size, "dataType": ",".join(types)})
            return [normalize_search_item(f) for f in (data.get("foods") or []) if f.get("fdcId")]

        def unique(foods):
            seen = set()
            return [f for f in foods if not (f["fdc_id"] in seen or seen.add(f["fdc_id"]))]
        if data_types:
            return unique(fetch(tuple(data_types), 100)), None
        pool = []
        for data_type, size in GENERIC_POOLS:
            pool += fetch((data_type,), size)
        try:
            return unique(pool + fetch(("Branded",), BRANDED_POOL)), None
        except UsdaError as error:
            if error.code in ("key_rejected", "bad_query"):
                raise
            return unique(pool), f"Branded foods could not be searched: {error}"

    def food(self, fdc_id):
        if isinstance(fdc_id, bool) or not isinstance(fdc_id, int) or fdc_id < 1:
            raise UsdaError("bad_query", "fdc_id must be a positive integer.")
        connection = _open_cache(self.cache, create=True)
        try:
            payload, fetched = self._cached(connection, "food", str(fdc_id))
            if payload is not None:
                ttl = None if payload.get("data_type") in STABLE_TYPES else BRANDED_TTL_DAYS
                if self._fresh(fetched, ttl):
                    return {"food": payload, "from_cache": True, "stale": False, "fetched_at": fetched}
            try:
                data = self._request(f"/food/{fdc_id}", {})
            except UsdaError as error:
                if payload is not None and error.code in ("unreachable", "http_error", "rate_limited"):
                    return {"food": payload, "from_cache": True, "stale": True, "fetched_at": fetched, "warning": str(error)}
                raise
            if data.get("fdcId") != fdc_id:
                raise UsdaError("bad_response", "USDA returned a different food than requested.")
            food = normalize_food(data)
            self._store(connection, "food", str(fdc_id), food)
            return {"food": food, "from_cache": False, "stale": False, "fetched_at": self.clock().isoformat(timespec="seconds")}
        finally:
            connection.close()
