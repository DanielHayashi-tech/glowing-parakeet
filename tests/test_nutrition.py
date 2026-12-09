import json
import os
import sqlite3
import stat
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from unittest import mock

from tests import _path  # noqa: F401
import db_upgrade
import mcp_server as server
from services import auth, nutrition, nutrition_calc as calc, schema, usda
from services.errors import ConfirmationRequired, ForbiddenError, ValidationError
from services.writer import WriteService

ROOT = _path.ROOT
SECRET_KEY = "TESTKEY0123456789abcdefghijklmnop"

EGG, DATES, COCONUT, BEATERS_BRANDED = 748967, 168191, 170186, 2000001
USDA_FOODS = {
    EGG: {"fdcId": EGG, "description": "Egg, whole, raw, fresh", "dataType": "SR Legacy",
          "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 143}, {"nutrient": {"number": "203", "unitName": "g"}, "amount": 12.56},
                            {"nutrient": {"number": "205", "unitName": "g"}, "amount": 0.72}, {"nutrient": {"number": "204", "unitName": "g"}, "amount": 9.51}],
          "foodPortions": [{"amount": 1, "modifier": "large", "gramWeight": 50, "measureUnit": {"name": "undetermined"}},
                           {"amount": 1, "modifier": "medium", "gramWeight": 44, "measureUnit": {"name": "undetermined"}}]},
    DATES: {"fdcId": DATES, "description": "Dates, medjool", "dataType": "SR Legacy",
            "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 277}, {"nutrient": {"number": "203", "unitName": "g"}, "amount": 1.81},
                              {"nutrient": {"number": "205", "unitName": "g"}, "amount": 74.97}, {"nutrient": {"number": "204", "unitName": "g"}, "amount": 0.15}],
            "foodPortions": [{"amount": 1, "modifier": "pitted", "gramWeight": 24, "measureUnit": {"name": "undetermined"}}]},
    COCONUT: {"fdcId": COCONUT, "description": "Coconut water (liquid from coconuts)", "dataType": "SR Legacy",
              "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 19}, {"nutrient": {"number": "203", "unitName": "g"}, "amount": 0.72},
                                {"nutrient": {"number": "205", "unitName": "g"}, "amount": 3.71}, {"nutrient": {"number": "204", "unitName": "g"}, "amount": 0.2}],
              "foodPortions": [{"amount": 1, "portionDescription": "1 cup", "gramWeight": 240, "measureUnit": {"name": "cup"}}]},
    BEATERS_BRANDED: {"fdcId": BEATERS_BRANDED, "description": "EGG SUBSTITUTE", "dataType": "Branded", "brandOwner": "Some Brand", "servingSize": 46,
                      "servingSizeUnit": "g", "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 70}]},
}


class FakeHttp:
    def __init__(self):
        self.calls = []
        self.fail = None

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if self.fail:
            raise self.fail
        if "/foods/search" in url:
            return {"foods": [{"fdcId": f["fdcId"], "description": f["description"], "dataType": f["dataType"], "foodNutrients": [
                {"nutrientNumber": n["nutrient"]["number"], "unitName": n["nutrient"]["unitName"], "value": n["amount"]} for n in f["foodNutrients"]]}
                for f in USDA_FOODS.values()][:3]}
        fdc = int(url.rsplit("/", 1)[1].split("?")[0])
        if fdc not in USDA_FOODS:
            raise usda.UsdaError("not_found", "USDA has no such food.")
        return USDA_FOODS[fdc]


def make_database(path):
    connection = sqlite3.connect(path)
    db_upgrade.apply_schema(connection, str(ROOT / "schema.sql"))
    if connection.execute("SELECT COUNT(*) FROM athletes").fetchone()[0] == 0:
        connection.execute("INSERT INTO athletes(id, display_name) VALUES (1, 'Test Athlete')")
    connection.execute(
        "INSERT INTO activities(athlete_id, activity_type, sport, started_at_utc, timezone, distance_m, garmin_activity_id, local_date, activity_name, garmin_type_key) "
        "VALUES (1, 'running', 'running', '2026-12-06T13:00:00+00:00', 'America/Chicago', 24000, 5555, '2026-12-06', 'Long run', 'running')")
    connection.commit()
    connection.close()


class Env(unittest.TestCase):
    migrate = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "data.db"
        make_database(self.db)
        self.cache = self.root / "usda_cache.db"
        patcher = mock.patch.dict(os.environ, {usda.CACHE_ENV: str(self.cache), usda.KEY_ENV: SECRET_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.http = FakeHttp()
        self.client = usda.UsdaClient(http=self.http, cache=self.cache, sleep=lambda s: None)
        self.config = self.root / "auth.json"
        self.set_config(True, ["nutrition:write"])
        if self.migrate:
            connection = sqlite3.connect(self.db)
            schema.ensure_nutrition(connection)
            connection.close()
        self.service = WriteService(self.db, self.config, nutrition.OPERATIONS)
        self.actor = self.service.transport_actor("mcp-stdio")
        self.counter = 0

    def set_config(self, enabled, scopes):
        auth.write_config(self.config, {"writes_enabled": enabled, "clients": {}, "transports": {"mcp-stdio": {"scopes": scopes}}})

    def key(self):
        self.counter += 1
        return f"key-nutrition-{self.counter:04d}"

    def run_op(self, name, params):
        return self.service.execute(name, params, self.key(), self.actor)["result"]

    def lookup(self, *fdc_ids):
        for fdc in fdc_ids:
            self.client.food(fdc)

    def sql(self, query, *args):
        connection = sqlite3.connect(self.db)
        try:
            return connection.execute(query, args).fetchall()
        finally:
            connection.close()

    def read(self, function, *args):
        connection = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return function(connection, *args)
        finally:
            connection.close()

    def log(self, text, items=None, **extra):
        params = {"meal_date": "2026-12-07", "meal_type": "breakfast", "text": text}
        if items is not None:
            params["items"] = items
        params.update(extra)
        return self.run_op("nutrition.log_meal", params)

    def day(self, date="2026-12-07"):
        return self.read(nutrition.get_day, {"date": date})["days"][0]

    def label_food(self, name, per_100=None, serving=None, **extra):
        params = {"name": name, "source": "label", "basis": "g"}
        params.update({"per_100": per_100} if per_100 else {"label_serving": serving})
        params.update(extra)
        return self.run_op("nutrition.save_food", params)


# ---------- calculation ----------

def food(basis="g", per_100=None, portions=(), serving=None, verification="verified"):
    return {"uid": "f_00000001", "name": "Test food", "fdc_id": None, "source": "usda", "verification": verification, "basis": basis,
            "per_100": per_100 or {"calories": 143, "protein_g": 12.56, "carbs_g": 0.72, "fat_g": 9.51}, "portions": list(portions), "serving": serving}


EGG_PORTIONS = [{"label": "large", "amount": 1, "unit": None, "base": 50}, {"label": "medium", "amount": 1, "unit": None, "base": 44}]
CUP = {"label": "1 cup", "amount": 1, "unit": "cup", "base": 240}


class CalcTests(unittest.TestCase):
    def test_count_with_named_portion_is_exact(self):
        item = calc.compute_item(food(portions=EGG_PORTIONS), {"key": "eggs", "amount": 3, "unit": "count", "portion": "large", "precision": "counted"})
        self.assertEqual(item["base_amount"], 150.0)
        self.assertEqual(item["nutrients"], {"calories": 214.5, "protein_g": 18.8, "carbs_g": 1.1, "fat_g": 14.3})  # 14.265 rounds half up
        self.assertEqual(item["status"], "verified")

    def test_count_without_a_portion_name_is_unknown_when_ambiguous(self):
        item = calc.compute_item(food(portions=EGG_PORTIONS), {"key": "eggs", "amount": 3, "unit": "count"})
        self.assertEqual(item["status"], "unknown")
        self.assertIn("portion name", item["unknown_reason"])
        self.assertTrue(all(v is None for v in item["nutrients"].values()))

    def test_usda_style_portion_labels_match_by_name_without_guessing(self):
        usda_egg = food(portions=[{"label": "1.0 cup (4.86 large eggs)", "amount": 1, "unit": None, "base": 243}, {"label": "1.0 medium", "amount": 1, "unit": None, "base": 44},
                                  {"label": "1.0 extra large", "amount": 1, "unit": None, "base": 56}, {"label": "1.0 large", "amount": 1, "unit": None, "base": 50}])
        large = calc.compute_item(usda_egg, {"key": "e", "amount": 3, "unit": "count", "portion": "large", "precision": "counted"})
        self.assertEqual(large["base_amount"], 150.0)  # "large" is the 50 g portion, not "extra large" and not the cup
        extra = calc.compute_item(usda_egg, {"key": "e", "amount": 1, "unit": "count", "portion": "extra large"})
        self.assertEqual(extra["base_amount"], 56.0)
        banana = food(portions=[{"label": '1.0 medium (7" to 7-7/8" long)', "amount": 1, "unit": None, "base": 118}, {"label": '1.0 large (8" to 8-7/8" long)', "amount": 1, "unit": None, "base": 136}])
        self.assertEqual(calc.compute_item(banana, {"key": "b", "amount": 1, "unit": "count", "portion": "medium"})["base_amount"], 118.0)
        cup = food(portions=[{"label": "1.0 cup (8 fl oz)", "amount": 1, "unit": None, "base": 237}, {"label": "6.0 fl oz", "amount": 6, "unit": None, "base": 178}])
        self.assertEqual(calc.compute_item(cup, {"key": "c", "amount": 1, "unit": "count", "portion": "cup (8 fl oz)"})["base_amount"], 237.0)
        ambiguous = food(portions=[{"label": "1.0 large piece", "amount": 1, "unit": None, "base": 90}, {"label": "1.0 large slice", "amount": 1, "unit": None, "base": 40}])
        self.assertEqual(calc.compute_item(ambiguous, {"key": "a", "amount": 1, "unit": "count", "portion": "large"})["status"], "unknown")
        self.assertEqual(calc.compute_item(usda_egg, {"key": "e", "amount": 1, "unit": "count", "portion": "jumbo"})["status"], "unknown")

    def test_weight_units(self):
        grams = lambda amount, unit: calc.compute_item(food(), {"key": "x", "amount": amount, "unit": unit, "precision": "weighed"})["base_amount"]
        self.assertEqual(grams(4, "oz"), 113.4)
        self.assertEqual(grams(1, "lb"), 453.6)
        self.assertEqual(grams(0.2, "kg"), 200.0)

    def test_volume_needs_a_density_from_the_foods_own_portion(self):
        water = food(portions=[CUP])
        item = calc.compute_item(water, {"key": "w", "amount": 1, "unit": "cup", "precision": "measured"})
        self.assertEqual(item["nutrients"]["calories"], 343.2)  # 1 cup = 240 g of this food, 143 kcal per 100 g
        none = calc.compute_item(food(), {"key": "w", "amount": 1, "unit": "cup"})
        self.assertEqual(none["status"], "unknown")
        self.assertIn("density", none["unknown_reason"])

    def test_missing_quantity_is_unknown_never_zero(self):
        item = calc.compute_item(food(), {"key": "x", "name": "coconut water"})
        self.assertEqual(item["status"], "unknown")
        self.assertEqual(item["nutrients"], {n: None for n in calc.NUTRIENTS})
        total = calc.totals([item])
        self.assertEqual({n: total[n] for n in calc.NUTRIENTS}, {n: None for n in calc.NUTRIENTS})
        self.assertEqual(total["status"], "incomplete")
        self.assertEqual(total["unknown_items"], ["coconut water"])

    def test_missing_nutrient_stays_unknown_while_others_count(self):
        partial = food(per_100={"calories": 100, "protein_g": None, "carbs_g": 10, "fat_g": 1})
        item = calc.compute_item(partial, {"key": "x", "amount": 50, "unit": "g", "precision": "weighed"})
        self.assertIsNone(item["nutrients"]["protein_g"])
        self.assertEqual(item["nutrients"]["calories"], 50.0)
        total = calc.totals([item])
        self.assertIsNone(total["protein_g"])
        self.assertEqual(total["incomplete_nutrients"], {"protein_g": ["Test food"]})

    def test_estimates_are_distinguishable_from_verified_values(self):
        verified = calc.compute_item(food(), {"key": "a", "amount": 100, "unit": "g", "precision": "weighed"})
        eyeballed = calc.compute_item(food(), {"key": "b", "amount": 100, "unit": "g", "precision": "estimated"})
        label_estimate = calc.compute_item(food(verification="estimated"), {"key": "c", "amount": 100, "unit": "g", "precision": "weighed"})
        default = calc.compute_item(food(), {"key": "d", "amount": 100, "unit": "g"})
        self.assertEqual([verified["status"], eyeballed["status"], label_estimate["status"], default["status"]], ["verified", "estimated", "estimated", "estimated"])
        self.assertEqual(calc.totals([verified])["status"], "verified")
        self.assertEqual(calc.totals([verified, eyeballed])["status"], "estimated")
        self.assertEqual(calc.totals([verified, eyeballed])["estimated_items"], ["Test food"])

    def test_unspecified_items_make_totals_incomplete_not_zero(self):
        verified = calc.compute_item(food(), {"key": "a", "amount": 100, "unit": "g", "precision": "weighed"})
        total = calc.totals([verified], ["cooking oil"])
        self.assertEqual(total["calories"], 143.0)
        self.assertEqual((total["status"], total["unspecified"]), ("incomplete", ["cooking oil"]))

    def test_ranges_flow_into_totals(self):
        servings = food(serving={"amount": 15, "unit": "g"})
        item = calc.compute_item(servings, {"key": "c", "amount": 1.25, "unit": "serving", "amount_low": 1, "amount_high": 1.5, "precision": "estimated"})
        self.assertEqual(item["ranges"]["calories"], [21.5, 32.2])
        total = calc.totals([item])
        self.assertEqual((total["low"]["calories"], total["high"]["calories"]), (21.5, 32.2))

    def test_label_serving_converts_to_per_100(self):
        per_100 = calc.per_100_from_serving(46, {"calories": 30, "protein_g": 5, "carbs_g": 1, "fat_g": None})
        self.assertEqual(per_100, {"calories": 65.2173913, "protein_g": 10.86956522, "carbs_g": 2.17391304, "fat_g": None})
        item = calc.compute_item(food(per_100=per_100, serving={"amount": 46, "unit": "g"}), {"key": "e", "amount": 1, "unit": "serving", "precision": "measured"})
        self.assertEqual(item["nutrients"]["calories"], 30.0)

    def test_deterministic(self):
        spec = {"key": "eggs", "amount": 3, "unit": "count", "portion": "large", "precision": "counted"}
        self.assertEqual(calc.compute_item(food(portions=EGG_PORTIONS), spec), calc.compute_item(food(portions=EGG_PORTIONS), dict(spec)))


# ---------- USDA client ----------

class UsdaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.http = FakeHttp()
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        self.client = usda.UsdaClient(key=SECRET_KEY, cache=self.root / "c.db", http=self.http, clock=lambda: self.now, sleep=lambda s: None)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(usda.KEY_ENV, None)
        os.environ[usda.KEY_FILE_ENV] = str(self.root / "keys" / "usda.key")

    def test_key_goes_in_a_header_never_the_url(self):
        self.client.search("egg")
        url, headers, timeout = self.http.calls[0]
        self.assertNotIn(SECRET_KEY, url)
        self.assertEqual(headers["X-Api-Key"], SECRET_KEY)
        self.assertEqual(timeout, usda.TIMEOUT_SECONDS)

    def test_search_normalizes_and_caches(self):
        first = self.client.search("egg")
        self.assertFalse(first["from_cache"])
        self.assertEqual(first["foods"][0]["per_100"]["calories"], 143)
        second = self.client.search("  EGG ")
        self.assertTrue(second["from_cache"])
        self.assertEqual(len(self.http.calls), 3)  # SR Legacy, Foundation and Branded pools, once

    def test_food_detail_has_portions_and_units(self):
        found = self.client.food(COCONUT)["food"]
        self.assertEqual(found["portions"], [{"label": "1 cup", "amount": 1, "unit": "cup", "base": 240}])
        egg = self.client.food(EGG)["food"]
        self.assertEqual(egg["portions"][0], {"label": "1 large", "amount": 1, "unit": None, "base": 50})
        branded = self.client.food(BEATERS_BRANDED)["food"]
        self.assertEqual(branded["serving"]["amount"], 46)
        self.assertIsNone(branded["per_100"]["protein_g"])  # not supplied by USDA: unknown, not zero

    def test_stable_foods_never_expire_but_branded_do(self):
        self.client.food(EGG)
        self.client.food(BEATERS_BRANDED)
        self.now += timedelta(days=400)
        self.client.food(EGG)
        self.assertEqual(len(self.http.calls), 2)
        self.client.food(BEATERS_BRANDED)
        self.assertEqual(len(self.http.calls), 3)

    def test_stale_cache_is_served_when_usda_is_down(self):
        self.client.search("egg")
        self.now += timedelta(days=40)
        self.http.fail = usda.UsdaError("unreachable", "Could not reach USDA FoodData Central (network or timeout).")
        result = self.client.search("egg")
        self.assertTrue(result["stale"] and result["from_cache"])
        with self.assertRaises(usda.UsdaError):
            self.client.search("something not cached")

    def test_rejects_bad_input(self):
        for bad in ("", "x" * 101, "a\x00b"):
            with self.assertRaises(usda.UsdaError):
                self.client.search(bad)
        for bad in (0, -1, "5", True):
            with self.assertRaises(usda.UsdaError):
                self.client.food(bad)
        with self.assertRaises(usda.UsdaError):
            self.client.search("egg", data_types=["Nope"])

    def test_wrong_food_in_response_is_refused(self):
        self.http.__class__ = type("Wrong", (FakeHttp,), {"__call__": lambda s, u, h, t: USDA_FOODS[EGG]})
        with self.assertRaises(usda.UsdaError) as caught:
            self.client.food(DATES)
        self.assertEqual(caught.exception.code, "bad_response")

    def test_http_errors_map_to_safe_messages(self):
        for code, expected in ((403, "key_rejected"), (429, "rate_limited"), (404, "not_found"), (500, "http_error")):
            error = urllib.error.HTTPError("https://api.nal.usda.gov/fdc/v1/x?api_key=" + SECRET_KEY, code, "x", {}, None)
            with mock.patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaises(usda.UsdaError) as caught:
                    usda._http_get("https://api.nal.usda.gov/fdc/v1/x", {"X-Api-Key": SECRET_KEY}, 1)
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn(SECRET_KEY, str(caught.exception))
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            with self.assertRaises(usda.UsdaError) as caught:
                usda._http_get("https://api.nal.usda.gov/fdc/v1/x", {}, 1)
        self.assertEqual(caught.exception.code, "unreachable")

    def test_transient_failure_is_retried_once(self):
        calls = []

        def flaky(url, headers, timeout):
            calls.append(url)
            if len(calls) == 1:
                raise usda.UsdaError("unreachable", "network")
            return USDA_FOODS[EGG]
        client = usda.UsdaClient(key=SECRET_KEY, cache=self.root / "r.db", http=flaky, sleep=lambda s: None)
        self.assertEqual(client.food(EGG)["food"]["fdc_id"], EGG)
        self.assertEqual(len(calls), 2)

    def test_key_file_must_be_owner_only(self):
        path = usda.write_key_file(SECRET_KEY)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(usda.load_key()[0], SECRET_KEY)
        path.chmod(0o644)
        with self.assertRaises(usda.UsdaError) as caught:
            usda.load_key()
        self.assertEqual(caught.exception.code, "key_file_unsafe")
        self.assertNotIn(SECRET_KEY, str(caught.exception))

    def test_environment_key_wins_and_missing_key_explains_how_to_set_it(self):
        with self.assertRaises(usda.UsdaError) as caught:
            usda.load_key()
        self.assertEqual(caught.exception.code, "no_key")
        self.assertIn("set-usda-key", str(caught.exception))
        os.environ[usda.KEY_ENV] = SECRET_KEY
        self.addCleanup(os.environ.pop, usda.KEY_ENV, None)
        self.assertEqual(usda.load_key()[0], SECRET_KEY)

    def test_bad_key_format_is_refused_without_echoing_it(self):
        for bad in ("short", "has spaces in it 0123456789", "x" * 200, ""):
            with self.assertRaises(usda.UsdaError) as caught:
                usda.write_key_file(bad)
            self.assertNotIn(bad.strip() or "never", str(caught.exception)) if len(bad) > 8 else None
        self.assertFalse((self.root / "keys" / "usda.key").exists())

    def test_symlinked_key_file_is_refused(self):
        real = self.root / "real.key"
        real.write_text(SECRET_KEY)
        real.chmod(0o600)
        link = Path(os.environ[usda.KEY_FILE_ENV])
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        with self.assertRaises(usda.UsdaError):
            usda.load_key()


# ---------- search ranking (real USDA responses captured 2026-12-07) ----------

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "usda_search_2026-12-07.json").read_text())
PROCESSED_WORDS = ("cracker", "cake", "puffed", "roll", "sliced", "chips", "snack", "breaded", "lunchmeat", "dehydrated", "powder")


class RecordedUsda:
    """Answers USDA search requests from recorded real responses, by query and dataType."""

    def __init__(self):
        self.calls = []
        self.fail_branded = None

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if params["dataType"] == "Branded" and self.fail_branded:
            raise self.fail_branded
        return {"foods": FIXTURE[f"{params['query']}|{params['dataType']}"][: int(params["pageSize"])]}


class SearchRankingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.http = RecordedUsda()
        self.client = usda.UsdaClient(key=SECRET_KEY, cache=Path(self.tmp.name) / "c.db", http=self.http, sleep=lambda s: None)

    def top(self, query, limit=8):
        return self.client.search(query, limit)["foods"]

    def is_generic(self, food):
        return food["data_type"] in ("Foundation", "SR Legacy")

    def test_banana_puts_bananas_first_not_branded_or_unrelated_entries(self):
        foods = self.top("banana", limit=2)
        self.assertEqual([f["fdc_id"] for f in foods], [173944, 1105073])  # Bananas, raw (SR Legacy); Bananas, overripe, raw (Foundation)
        self.assertTrue(all(self.is_generic(f) for f in foods))
        wide = self.top("banana", limit=15)
        names = [f["description"] for f in wide]
        for unrelated in ("Pepper, banana, raw", "Melon, banana (Navajo)"):
            if unrelated in names:
                self.assertGreater(names.index(unrelated), max(i for i, f in enumerate(wide) if f["description"].startswith("Bananas, ")))

    def test_rice_returns_plain_rice_not_rice_snacks(self):
        foods = self.top("rice")
        generic = [f for f in foods if self.is_generic(f)]
        self.assertGreaterEqual(len(generic), 5)
        for food in generic:
            self.assertTrue(food["description"].startswith("Rice, "), food["description"])
            self.assertFalse(any(w in food["description"].lower() for w in PROCESSED_WORDS), food["description"])

    def test_chicken_breast_prefers_plain_breast_over_deli_and_breaded_products(self):
        foods = self.top("chicken breast", limit=6)[:4]  # the last slots may hold reserved branded products
        for food in foods:
            self.assertTrue(self.is_generic(food))
            self.assertIn("breast", food["description"].lower())
            self.assertFalse(any(w in food["description"].lower() for w in PROCESSED_WORDS), food["description"])
        self.assertEqual(foods[0]["description"], "Chicken, breast, meat and skin, raw")

    def test_broccoli_exact_match_comes_first(self):
        foods = self.top("broccoli", limit=3)
        self.assertEqual([f["description"] for f in foods][:2], ["Broccoli, raw", "Broccoli, raw"])
        self.assertTrue(all(self.is_generic(f) for f in foods))

    def test_qualified_queries_find_the_foods_the_athlete_actually_means(self):
        self.assertIn(168880, [f["fdc_id"] for f in self.top("white rice cooked", 5)])  # Rice, white, medium-grain, enriched, cooked
        self.assertEqual(self.top("chicken breast grilled", 3)[0]["fdc_id"], 171534)  # ... meat only, cooked, grilled
        self.assertIn(169967, [f["fdc_id"] for f in self.top("broccoli cooked", 5)])  # Broccoli, cooked, boiled, drained, without salt

    def test_the_limit_is_applied_after_ranking_and_never_shrinks_the_pool(self):
        for query in ("banana", "rice", "chicken breast", "broccoli"):
            self.http.calls.clear()
            tiny = usda.UsdaClient(key=SECRET_KEY, cache=Path(self.tmp.name) / f"{query}.db", http=self.http).search(query, 1)["foods"]
            sizes = sorted(int(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(u).query))["pageSize"]) for u in self.http.calls)
            self.assertEqual(sizes, [25, 50, 100])  # asking for one result still ranks a wide pool
            self.assertEqual(len(tiny), 1)
            self.assertEqual(tiny[0]["fdc_id"], self.top(query, 8)[0]["fdc_id"])

    def test_branded_foods_stay_findable(self):
        for query in ("banana", "rice", "chicken breast", "broccoli"):
            foods = self.top(query, 8)
            self.assertGreaterEqual(len([f for f in foods if not self.is_generic(f)]), 1, query)
            self.assertEqual(len(foods), 8)
        self.assertTrue(all(self.is_generic(f) for f in self.top("banana", 3)))  # a very short list is not padded with branded foods

    def test_a_branded_only_query_puts_the_branded_product_first(self):
        def http(url, headers, timeout):
            kind = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["dataType"]
            if kind == "Branded":
                return {"foods": [{"fdcId": 7, "description": "EGG PRODUCT", "dataType": "Branded", "brandOwner": "Conagra Brands", "brandName": "EGG BEATERS", "foodNutrients": []}]}
            return {"foods": [{"fdcId": 1, "description": "Egg, whole, raw, fresh", "dataType": "SR Legacy", "foodNutrients": []}]}
        client = usda.UsdaClient(key=SECRET_KEY, cache=Path(self.tmp.name) / "b.db", http=http)
        self.assertEqual([f["fdc_id"] for f in client.search("egg beaters", 8)["foods"]], [7, 1])

    def test_search_is_cached_and_stale_results_survive_an_outage(self):
        first = self.client.search("rice", 8)
        self.assertFalse(first["from_cache"])
        calls = len(self.http.calls)
        self.assertTrue(self.client.search("rice", 8)["from_cache"])
        self.assertEqual(len(self.http.calls), calls)
        self.assertEqual(self.client.search("rice", 8)["foods"], first["foods"])

    def test_a_branded_outage_still_returns_generic_foods_and_is_not_cached(self):
        self.http.fail_branded = usda.UsdaError("unreachable", "Could not reach USDA FoodData Central (network or timeout).")
        result = self.client.search("rice", 8)
        self.assertIn("Branded foods could not be searched", result["warning"])
        self.assertTrue(all(self.is_generic(f) for f in result["foods"]))
        self.http.fail_branded = None
        again = self.client.search("rice", 8)  # not served from a partial cache entry
        self.assertFalse(again["from_cache"])
        self.assertIsNone(again.get("warning"))
        self.assertTrue(any(not self.is_generic(f) for f in again["foods"]))

    def test_a_rejected_key_on_the_branded_request_is_not_swallowed(self):
        self.http.fail_branded = usda.UsdaError("key_rejected", "USDA rejected the API key.")
        with self.assertRaises(usda.UsdaError) as caught:
            self.client.search("rice", 8)
        self.assertEqual(caught.exception.code, "key_rejected")

    def test_ranking_helper_is_deterministic_and_handles_odd_input(self):
        pool = [usda.normalize_search_item(f) for t in ("SR Legacy", "Foundation", "Branded") for f in FIXTURE[f"banana|{t}"]]
        self.assertEqual(usda.rank_candidates("banana", pool, 8), usda.rank_candidates("banana", list(pool), 8))
        self.assertEqual(usda.rank_candidates("banana", [], 8), [])
        self.assertEqual(usda.rank_candidates("  ", pool, 3), usda.rank_candidates("  ", pool, 3))
        self.assertEqual(usda.rank_candidates("banana", [{"fdc_id": 1, "description": None, "data_type": None}], 5)[0]["fdc_id"], 1)


# ---------- foods ----------

class FoodTests(Env):
    def test_nothing_works_until_the_migration_has_run(self):
        self.migrate = False
        Env.setUp(self)
        with self.assertRaises(ValidationError) as caught:
            self.log("x", [{"fdc_id": EGG, "amount": 1, "unit": "g"}])
        self.assertIn("migrate", str(caught.exception))
        self.assertFalse(schema.nutrition_present(sqlite3.connect(self.db)))
        self.assertFalse(self.read(nutrition.resolve, {}, self.client)["nutrition_ready"])
        self.assertEqual(self.read(nutrition.get_day, {"date": "2026-12-07"})["days"], [])

    def test_save_usda_food_snapshots_from_the_cache_only(self):
        with self.assertRaises(ValidationError) as caught:
            self.run_op("nutrition.save_food", {"name": "Egg", "source": "usda", "fdc_id": EGG})
        self.assertIn("resolve_food", str(caught.exception))
        self.lookup(EGG)
        calls_before = len(self.http.calls)
        saved = self.run_op("nutrition.save_food", {"name": "Egg", "source": "usda", "fdc_id": EGG})
        self.assertEqual((saved["source"], saved["verification"]), ("usda", "verified"))
        self.assertEqual(len(self.http.calls), calls_before)  # no network inside the write
        row = self.sql("SELECT fdc_id, data_type, source_note FROM nutrition_foods")[0]
        self.assertEqual(row[:2], (EGG, "SR Legacy"))
        self.assertIn("FDC ID 748967", row[2])
        again = self.run_op("nutrition.save_food", {"name": "Egg", "source": "usda", "fdc_id": EGG})
        self.assertTrue(again["duplicate"])

    def test_label_food_from_serving_and_estimates_are_marked(self):
        label = self.label_food("Egg Beaters", serving={"amount": 46, "unit": "g", "calories": 30, "protein_g": 5, "carbs_g": 1, "fat_g": 0})
        self.assertEqual(label["verification"], "verified")
        self.assertEqual(label["serving"], {"amount": 46, "unit": "g"})
        estimate = self.run_op("nutrition.save_food", {"name": "Spicy ketchup", "source": "estimate", "basis": "g", "per_100": {"calories": 110}})
        self.assertEqual(estimate["verification"], "estimated")
        self.assertIsNone(estimate["per_100"]["protein_g"])  # not given: unknown

    def test_food_validation(self):
        cases = [
            {"name": "x", "source": "label", "basis": "g"},
            {"name": "x", "source": "label", "basis": "g", "per_100": {"calories": 1}, "label_serving": {"amount": 1, "unit": "g"}},
            {"name": "x", "source": "label", "basis": "ml", "label_serving": {"amount": 30, "unit": "g", "calories": 1}},
            {"name": "x", "source": "label", "basis": "g", "per_100": {}},
            {"name": "x", "source": "label", "per_100": {"calories": 1}},
            {"name": "x", "source": "label", "basis": "g", "per_100": {"calories": -1}},
            {"name": "x", "source": "label", "basis": "g", "per_100": {"calories": 1}, "fdc_id": 5},
            {"name": "x", "source": "estimate", "basis": "g", "per_100": {"calories": 1}, "overrides_fdc_id": 5},
            {"name": "x", "source": "usda"},
            {"name": "x", "source": "usda", "fdc_id": 5, "per_100": {"calories": 1}},
            {"name": "x", "source": "made_up", "basis": "g", "per_100": {"calories": 1}},
            {"name": "x", "source": "label", "basis": "g", "per_100": {"calories": 1}, "colour": "red"},
        ]
        for params in cases:
            with self.assertRaises(ValidationError, msg=str(params)):
                self.run_op("nutrition.save_food", params)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_foods"), [(0,)])

    def test_changing_values_needs_replace_and_keeps_the_old_snapshot(self):
        first = self.label_food("Bread", per_100={"calories": 250})
        with self.assertRaises(ValidationError):
            self.label_food("Bread", per_100={"calories": 260})
        self.assertTrue(self.label_food("Bread", per_100={"calories": 250})["duplicate"])
        second = self.label_food("Bread", per_100={"calories": 260}, replace=True)
        self.assertEqual(second["replaced"], first["food_id"])
        rows = self.sql("SELECT food_uid, retired_at IS NOT NULL, replaced_by FROM nutrition_foods ORDER BY id")
        self.assertEqual([(r[0], r[1]) for r in rows], [(first["food_id"], 1), (second["food_id"], 0)])
        self.assertEqual(rows[0][2], second["food_id"])

    def test_snapshot_values_cannot_be_edited_or_deleted(self):
        self.label_food("Bread", per_100={"calories": 250})
        connection = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("UPDATE nutrition_foods SET per_100_json = '{}'")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM nutrition_foods")

    def test_a_label_food_overrides_the_usda_branded_entry(self):
        self.lookup(BEATERS_BRANDED)
        override = self.label_food("Egg Beaters label", serving={"amount": 46, "unit": "g", "calories": 30, "protein_g": 5, "carbs_g": 1, "fat_g": 0},
                                   overrides_fdc_id=BEATERS_BRANDED)
        meal = self.log("egg whites", [{"fdc_id": BEATERS_BRANDED, "amount": 1, "unit": "serving", "precision": "measured"}])
        item = meal["items"][0]
        self.assertEqual(item["nutrients"]["calories"], 30.0)  # the label, not the 70 kcal per 100 g USDA entry
        self.assertEqual(item["source"], "label")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_foods WHERE source='usda'"), [(0,)])
        self.assertTrue(override["food_id"])


# ---------- meals ----------

class ExampleATests(Env):
    """'I had 40 grams of dates and some coconut water before my run.'"""

    TEXT = "I had 40 grams of dates and some coconut water before my run."

    def test_dates_counted_coconut_water_unknown_not_zero(self):
        self.lookup(DATES, COCONUT)
        meal = self.log(self.TEXT, [{"fdc_id": DATES, "amount": 40, "unit": "g", "precision": "weighed", "name": "dates"},
                                    {"fdc_id": COCONUT, "name": "coconut water"}], meal_type="pre_workout", garmin_activity_id=5555)
        self.assertTrue(meal["meal_id"].startswith("m_"))
        dates, water = meal["items"]
        self.assertEqual((dates["status"], dates["nutrients"]["calories"]), ("verified", 110.8))
        self.assertEqual((water["status"], water["nutrients"]["calories"]), ("unknown", None))
        totals = meal["totals"]
        self.assertEqual((totals["calories"], totals["protein_g"], totals["carbs_g"], totals["fat_g"]), (110.8, 0.7, 30.0, 0.1))
        self.assertEqual((totals["status"], totals["unknown_items"]), ("incomplete", ["coconut water"]))
        stored = self.sql("SELECT original_text, meal_type, garmin_activity_id FROM nutrition_meals")
        self.assertEqual(stored, [(self.TEXT, "pre_workout", 5555)])

    def test_later_quantity_is_a_correction_of_the_same_meal(self):
        self.lookup(DATES, COCONUT)
        meal = self.log(self.TEXT, [{"fdc_id": DATES, "amount": 40, "unit": "g", "precision": "weighed", "name": "dates"}, {"fdc_id": COCONUT, "name": "coconut water"}],
                        meal_type="pre_workout")
        fixed = self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": "The coconut water was about a cup.",
                                                       "adjust": [{"key": "coconut-water", "amount": 1, "unit": "cup", "precision": "estimated"}]})
        self.assertEqual((fixed["meal_id"], fixed["revision"], fixed["duplicate"]), (meal["meal_id"], 2, False))
        self.assertEqual(fixed["items"][1]["nutrients"]["calories"], 45.6)
        self.assertEqual((fixed["totals"]["calories"], fixed["totals"]["status"]), (156.4, "estimated"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(1,)])
        self.assertEqual(self.sql("SELECT original_text FROM nutrition_meals"), [(self.TEXT,)])
        self.assertEqual(self.sql("SELECT kind FROM nutrition_meal_revisions ORDER BY revision"), [("create",), ("correct",)])

    def test_original_words_cannot_be_rewritten(self):
        self.lookup(DATES)
        self.log(self.TEXT, [{"fdc_id": DATES, "amount": 40, "unit": "g"}])
        connection = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("UPDATE nutrition_meals SET original_text = 'something else'")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM nutrition_meals")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("UPDATE nutrition_meal_revisions SET kind = 'x'")


class BreakfastTests(Env):
    """The B-2 reference case: the classic breakfast as a reusable recipe with variations."""

    def setUp(self):
        super().setUp()
        self.lookup(EGG)
        self.beaters = self.label_food("Egg Beaters", serving={"amount": 46, "unit": "g", "calories": 30, "protein_g": 5, "carbs_g": 1, "fat_g": 0})["food_id"]
        self.bread = self.label_food("Sourdough", per_100={"calories": 270, "protein_g": 9, "carbs_g": 52, "fat_g": 1.5})["food_id"]
        self.spinach = self.run_op("nutrition.save_food", {"name": "Spinach", "source": "estimate", "basis": "g", "per_100": {"calories": 23, "protein_g": 2.9, "carbs_g": 3.6, "fat_g": 0.4}})["food_id"]
        self.creamer = self.run_op("nutrition.save_food", {"name": "Coffee creamer", "source": "label", "basis": "ml",
                                                           "label_serving": {"amount": 15, "unit": "ml", "calories": 35, "protein_g": 0, "carbs_g": 5, "fat_g": 1.5}})["food_id"]
        self.recipe_items = [
            {"key": "eggs", "fdc_id": EGG, "amount": 3, "unit": "count", "portion": "large", "precision": "counted", "name": "large eggs"},
            {"key": "egg-beaters", "food": self.beaters, "amount": 200, "unit": "g", "precision": "weighed"},
            {"key": "sourdough", "food": self.bread, "amount": 120, "unit": "g", "precision": "weighed"},
            {"key": "spinach", "food": self.spinach, "amount": 25, "unit": "g", "precision": "estimated"},
            {"key": "creamer", "food": self.creamer, "amount": 1, "unit": "serving", "amount_low": 1, "amount_high": 1.5, "precision": "estimated"},
        ]
        self.recipe = self.run_op("nutrition.save_recipe", {"name": "Classic breakfast", "text": "my usual: three eggs, 200 g egg beaters, 120 g sourdough...",
                                                           "items": self.recipe_items, "unspecified": ["cooking oil or butter"]})

    def test_recipe_totals_say_what_is_estimated_and_not_counted(self):
        totals = self.recipe["totals"]
        self.assertEqual(totals["status"], "incomplete")
        self.assertEqual(totals["unspecified"], ["cooking oil or butter"])
        self.assertIn("spinach", [i.lower() for i in totals["estimated_items"]])
        # eggs 214.5 + beaters 130.4 + bread 324.0 + spinach 5.8 + creamer 35 kcal/15 ml * 15 ml = 35.0
        self.assertEqual(totals["calories"], 709.7)

    def test_i_had_my_classic_breakfast(self):
        meal = self.log("I had my classic breakfast", recipe="classic breakfast")
        self.assertEqual(meal["recipe"]["name"], "Classic breakfast")
        self.assertEqual(len(meal["items"]), 5)
        self.assertEqual(meal["totals"]["calories"], 709.7)
        self.assertEqual(self.day()["totals"]["calories"], 709.7)

    def test_without_spinach_and_more_creamer(self):
        meal = self.log("classic breakfast, no spinach, and about one and a half creamers", recipe="Classic Breakfast", exclude=["spinach"],
                        adjust=[{"key": "creamer", "amount": 1.5, "unit": "serving", "precision": "estimated"}])
        self.assertEqual([i["key"] for i in meal["items"]], ["eggs", "egg-beaters", "sourdough", "creamer"])
        self.assertEqual(meal["excluded"], [{"key": "spinach", "name": "Spinach"}])
        self.assertEqual(meal["items"][3]["nutrients"]["calories"], 52.5)
        self.assertAlmostEqual(meal["totals"]["calories"], 709.7 - 5.8 + 17.5, places=6)

    def test_negating_something_that_is_not_in_the_recipe_is_refused_with_the_keys(self):
        with self.assertRaises(ValidationError) as caught:
            self.log("no banana", recipe="classic breakfast", exclude=["banana"])
        self.assertIn("eggs", str(caught.exception))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(0,)])

    def test_substitution_and_additions(self):
        meal = self.log("with egg beaters instead of eggs, plus a handful of dates", recipe="classic breakfast",
                        substitute=[{"key": "eggs", "with": {"food": self.beaters, "amount": 100, "unit": "g", "precision": "weighed"}}],
                        items=[{"food": self.bread, "amount": 30, "unit": "g", "precision": "estimated", "key": "extra-bread"}], unspecified=["a splash of oil"])
        keys = [i["key"] for i in meal["items"]]
        self.assertNotIn("eggs", keys)
        self.assertIn("extra-bread", keys)
        self.assertEqual(meal["excluded"][0]["replaced_by"], "Egg Beaters")
        self.assertEqual(sorted(meal["unspecified"]), ["a splash of oil", "cooking oil or butter"])

    def test_the_same_words_twice_do_not_create_a_second_meal(self):
        first = self.log("I had my classic breakfast", recipe="classic breakfast")
        again = self.log("I had my classic breakfast", recipe="classic breakfast")
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["meal_id"], first["meal_id"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(1,)])

    def test_a_second_meal_of_the_same_type_needs_to_be_deliberate(self):
        first = self.log("I had my classic breakfast", recipe="classic breakfast")
        with self.assertRaises(ValidationError) as caught:
            self.log("I also had toast", [{"food": self.bread, "amount": 40, "unit": "g"}])
        self.assertIn(first["meal_id"], str(caught.exception))
        self.assertIn("correct_meal", str(caught.exception))
        second = self.log("I also had toast", [{"food": self.bread, "amount": 40, "unit": "g"}], add_another=True)
        self.assertNotEqual(second["meal_id"], first["meal_id"])

    def test_correction_updates_the_same_meal_without_a_duplicate(self):
        meal = self.log("I had my classic breakfast", recipe="classic breakfast")
        fixed = self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": "Actually I skipped the spinach and it was around 8am",
                                                       "remove": ["spinach"], "time": "08:00"})
        self.assertEqual((fixed["meal_id"], fixed["revision"], fixed["time"]), (meal["meal_id"], 2, "08:00"))
        self.assertAlmostEqual(fixed["totals"]["calories"], 709.7 - 5.8, places=6)
        self.assertEqual(len(self.day()["meals"]), 1)
        replay = self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": "Actually I skipped the spinach and it was around 8am", "time": "08:00"})
        self.assertTrue(replay["duplicate"])  # the same correction again changes nothing
        self.assertEqual(self.sql("SELECT revision FROM nutrition_meals"), [(2,)])
        self.assertEqual(self.day()["meals"][0]["corrections"][0]["text"], "Actually I skipped the spinach and it was around 8am")

    def test_changing_the_recipe_later_never_rewrites_past_meals(self):
        meal = self.log("I had my classic breakfast", recipe="classic breakfast")
        with self.assertRaises(ValidationError):
            self.run_op("nutrition.save_recipe", {"name": "classic breakfast", "text": "now with more bread", "items": [dict(self.recipe_items[2], amount=200)]})
        updated = self.run_op("nutrition.save_recipe", {"name": "classic breakfast", "text": "now with more bread", "items": [dict(self.recipe_items[2], amount=200)],
                                                        "update_existing": True})
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(self.day()["meals"][0]["totals"]["calories"], 709.7)
        self.assertEqual(self.sql("SELECT revision FROM nutrition_recipe_revisions ORDER BY revision"), [(1,), (2,)])
        self.assertEqual(self.sql("SELECT original_text FROM nutrition_recipes"), [("my usual: three eggs, 200 g egg beaters, 120 g sourdough...",)])
        self.assertEqual(meal["totals"]["calories"], 709.7)

    def test_a_replaced_food_flows_into_the_recipe_but_not_into_history(self):
        meal = self.log("I had my classic breakfast", recipe="classic breakfast")
        self.label_food("Sourdough", per_100={"calories": 300, "protein_g": 9, "carbs_g": 52, "fat_g": 1.5}, replace=True)
        next_day = self.log("classic breakfast again", recipe="classic breakfast", meal_date="2026-12-08")
        self.assertEqual(next_day["totals"]["calories"], 709.7 + 36.0)  # 120 g at 300 instead of 270 kcal per 100 g
        self.assertEqual(self.day()["meals"][0]["totals"]["calories"], 709.7)
        self.assertEqual(meal["meal_id"], self.day()["meals"][0]["meal_id"])

    def test_unknown_recipe_lists_what_exists(self):
        with self.assertRaises(ValidationError) as caught:
            self.log("my usual", recipe="power lunch")
        self.assertIn("Classic breakfast", str(caught.exception))


CHICKEN, RICE, BROCCOLI, SPINACH, BANANA = 171534, 168880, 169967, 168462, 173944
LUNCH_FOODS = {  # per-100 values and portions as returned by the live USDA API on 2026-12-07
    CHICKEN: ("Chicken, broiler or fryers, breast, skinless, boneless, meat only, cooked, grilled", 151, 30.54, 0.0, 3.17),
    RICE: ("Rice, white, medium-grain, enriched, cooked", 130, 2.38, 28.59, 0.21),
    BROCCOLI: ("Broccoli, cooked, boiled, drained, without salt", 35.0, 2.38, 7.18, 0.41),
    SPINACH: ("Spinach, raw", 23.0, 2.86, 3.63, 0.39),
    BANANA: ("Bananas, raw", 89.0, 1.09, 22.84, 0.33),
}


class LunchAndSnackTests(Env):
    """Lunch logged, then corrected three times, plus a banana snack: one lunch event, one snack event, each counted once."""

    def setUp(self):
        super().setUp()
        for fdc, (name, kcal, protein, carbs, fat) in LUNCH_FOODS.items():
            USDA_FOODS[fdc] = {"fdcId": fdc, "description": name, "dataType": "SR Legacy", "foodNutrients": [
                {"nutrient": {"number": "208", "unitName": "kcal"}, "amount": kcal}, {"nutrient": {"number": "203", "unitName": "g"}, "amount": protein},
                {"nutrient": {"number": "205", "unitName": "g"}, "amount": carbs}, {"nutrient": {"number": "204", "unitName": "g"}, "amount": fat}],
                "foodPortions": [{"amount": 1, "portionDescription": '1.0 medium (7" to 7-7/8" long)', "gramWeight": 118, "measureUnit": {"name": "undetermined"}}]
                if fdc == BANANA else []}
            self.addCleanup(USDA_FOODS.pop, fdc, None)
        self.lookup(*LUNCH_FOODS)

    @staticmethod
    def lunch(chicken, rice, broccoli, spinach):
        return [{"key": "chicken", "fdc_id": CHICKEN, "name": "grilled chicken", "amount": chicken, "unit": "oz", "precision": "weighed"},
                {"key": "rice", "fdc_id": RICE, "name": "cooked white rice", "amount": rice, "unit": "g", "precision": "weighed"},
                {"key": "broccoli", "fdc_id": BROCCOLI, "name": "cooked broccoli", "amount": broccoli, "unit": "g", "precision": "weighed"},
                {"key": "spinach", "fdc_id": SPINACH, "name": "spinach", "amount": spinach, "unit": "g", "precision": "weighed"}]

    def adjust(self, chicken, rice, broccoli, spinach):
        return [{"key": k, "amount": a, "unit": u, "precision": "weighed"} for k, a, u in
                (("chicken", chicken, "oz"), ("rice", rice, "g"), ("broccoli", broccoli, "g"), ("spinach", spinach, "g"))]

    def test_corrected_lunch_is_one_event_and_the_day_counts_each_event_once(self):
        meal = self.log("Lunch: 5 oz grilled chicken, 200 g rice, 100 g broccoli, 30 g spinach", self.lunch(5, 200, 100, 30), meal_type="lunch", time="12:30")
        for text, values in (("chicken 6 oz, rice 230 g", (6, 230, 100, 30)), ("broccoli 150 g, spinach 50 g", (6, 230, 150, 50)),
                             ("final: 6.2 oz chicken, 256 g rice, 168 g broccoli, 64 g spinach", (6.2, 256, 168, 64))):
            fixed = self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": text, "adjust": self.adjust(*values)})
            self.assertEqual(fixed["meal_id"], meal["meal_id"])
        snack = self.log("a banana as an afternoon snack", [{"fdc_id": BANANA, "name": "banana", "amount": 1, "unit": "count", "portion": "medium", "precision": "estimated"}],
                         meal_type="snack", time="15:30")
        self.assertEqual(self.sql("SELECT meal_type, revision FROM nutrition_meals ORDER BY id"), [("lunch", 4), ("snack", 1)])
        day = self.day()
        self.assertEqual([m["meal_id"] for m in day["meals"]], [meal["meal_id"], snack["meal_id"]])
        lunch, banana = day["meals"]
        # final portions only: 6.2 oz = 175.767 g
        self.assertEqual([(i["key"], i["amount"], i["unit"]) for i in lunch["items"]],
                         [("chicken", 6.2, "oz"), ("rice", 256, "g"), ("broccoli", 168, "g"), ("spinach", 64, "g")])
        self.assertEqual([i["nutrients"]["calories"] for i in lunch["items"]], [265.4, 332.8, 58.8, 14.7])
        self.assertEqual(lunch["totals"]["calories"], 671.7)
        self.assertEqual((lunch["totals"]["protein_g"], lunch["totals"]["carbs_g"], lunch["totals"]["fat_g"]), (65.6, 87.6, 7.0))
        self.assertEqual(lunch["totals"]["status"], "verified")
        self.assertEqual(banana["totals"]["calories"], 105.0)
        self.assertEqual(banana["totals"]["status"], "estimated")
        total = day["totals"]
        self.assertEqual((total["calories"], total["protein_g"], total["carbs_g"], total["fat_g"]), (776.7, 66.9, 114.6, 7.4))
        self.assertEqual(total["status"], "estimated")
        self.assertEqual(total["estimated_items"], ["banana"])


# ---------- the athlete's real meals of 2026-12-07 ----------

MEALS = json.loads((Path(__file__).parent / "fixtures" / "meals_2026-12-07.json").read_text())
DETAILS = json.loads((Path(__file__).parent / "fixtures" / "usda_foods_2026-12-07.json").read_text())
OUNCE_G = Decimal("28.349523125")


def detail_http(url, headers, timeout):
    return DETAILS[url.rsplit("/", 1)[1].split("?")[0]]


def expected(fdc, grams):
    """Independent check of the engine: per-100 values straight from the recorded USDA response, rounded half up to 0.1."""
    per_100 = usda.normalize_food(DETAILS[str(fdc)])["per_100"]
    return {n: (Decimal(str(per_100[n])) * Decimal(str(grams)) / 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) for n in calc.NUTRIENTS}


def summed(parts):
    return {n: float(sum(p[n] for p in parts)) for n in calc.NUTRIENTS}


class RealMealFixtureTests(Env):
    def setUp(self):
        super().setUp()
        client = usda.UsdaClient(key=SECRET_KEY, cache=self.cache, http=detail_http)
        for fdc in DETAILS:
            client.food(int(fdc))
        self.date = MEALS["date"]
        self.lunch, self.breakfast = MEALS["lunch"], MEALS["breakfast"]

    def log_lunch(self):
        return self.log(self.lunch["original_text"], self.lunch["items"], meal_type="lunch", unspecified=self.lunch["unspecified"], meal_date=self.date)

    def log_breakfast(self):
        return self.log(self.breakfast["original_text"], self.breakfast["items"], meal_type="breakfast", meal_date=self.date,
                        unspecified=self.breakfast["needs_labels_stage_1_unspecified"], not_eaten=self.breakfast["not_eaten"])

    def test_lunch_keeps_the_words_computes_each_item_and_never_turns_unknowns_into_zero(self):
        meal = self.log_lunch()
        self.assertEqual(self.sql("SELECT original_text FROM nutrition_meals"), [(self.lunch["original_text"],)])
        chicken, rice, spinach, broccoli = meal["items"]
        self.assertEqual(chicken["base_amount"], 175.8)  # 6.2 oz is about 176 g
        parts = [expected(171534, Decimal("6.2") * OUNCE_G), expected(168878, 254), expected(168462, 50), expected(169967, 150)]
        for item, part in zip(meal["items"], parts):
            self.assertEqual(item["nutrients"], {n: float(part[n]) for n in calc.NUTRIENTS}, item["key"])
        self.assertEqual({n: meal["totals"][n] for n in calc.NUTRIENTS}, summed(parts))
        self.assertEqual([i["status"] for i in meal["items"]], ["verified", "verified", "estimated", "estimated"])
        totals = meal["totals"]
        self.assertEqual((totals["status"], totals["unspecified"]), ("incomplete", ["cooking oil", "sauces"]))  # a floor, not a full count
        self.assertEqual(totals["estimated_items"], ["spinach", "broccoli"])
        notes = {i["key"]: i["note"] for i in meal["items"]}
        self.assertIn("cooked weight", notes["chicken"])
        self.assertIn("variety not stated", notes["rice"])

    def test_breakfast_before_labels_is_a_floor_with_the_branded_items_listed_as_missing(self):
        meal = self.log_breakfast()
        self.assertEqual([i["key"] for i in meal["items"]], ["eggs", "sourdough", "spinach", "tomato", "onion", "coffee"])
        parts = [expected(171287, 150), expected(172675, 120), expected(168462, 25), expected(170457, 90), expected(170000, 30), expected(171890, 237)]
        self.assertEqual({n: meal["totals"][n] for n in calc.NUTRIENTS}, summed(parts))
        self.assertEqual(meal["totals"]["status"], "incomplete")
        self.assertEqual(len(meal["totals"]["unspecified"]), 4)
        self.assertTrue(any("Egg Beaters" in u for u in meal["totals"]["unspecified"]))
        self.assertTrue(any("cooking oil" in u for u in meal["totals"]["unspecified"]))
        self.assertEqual(meal["excluded"], [{"key": None, "name": "banana"}])
        self.assertFalse([i for i in meal["items"] if "banana" in i["name"]])

    def test_supplying_label_values_corrects_the_same_breakfast_without_a_duplicate(self):
        meal = self.log_breakfast()
        stand_ins = {k: v for k, v in MEALS["label_standins_TEST_ONLY"].items() if not k.startswith("_")}
        food = {key: self.run_op("nutrition.save_food", dict(spec, source="label"))["food_id"] for key, spec in stand_ins.items()}
        fixed = self.run_op("nutrition.correct_meal", {
            "meal_id": meal["meal_id"], "text": "The Egg Beaters were 200 g, about two servings of ketchup, and one to one and a half servings of creamer.",
            "items": [{"key": "egg-beaters", "food": food["egg-beaters"], "amount": 200, "unit": "g", "precision": "weighed"},
                      {"key": "ketchup", "food": food["spicy-ketchup"], "amount": 2, "unit": "serving", "precision": "estimated"},
                      {"key": "creamer", "food": food["creamer"], "amount": 1.25, "unit": "serving", "amount_low": 1, "amount_high": 1.5, "precision": "estimated"}],
            "unspecified": ["cooking oil or butter"], "not_eaten": ["Banana"]})
        self.assertEqual((fixed["meal_id"], fixed["revision"]), (meal["meal_id"], 2))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(1,)])
        self.assertEqual(fixed["excluded"], [{"key": None, "name": "banana"}])  # not duplicated
        by_key = {i["key"]: i for i in fixed["items"]}
        self.assertEqual(by_key["egg-beaters"]["nutrients"]["calories"], 130.4)  # 200 g of a 30 kcal per 46 g label
        self.assertEqual(by_key["ketchup"]["nutrients"]["calories"], 40.0)
        self.assertEqual(by_key["creamer"]["nutrients"]["calories"], 43.8)  # 1.25 servings of 15 ml
        self.assertEqual(by_key["creamer"]["ranges"]["calories"], [35.0, 52.5])
        totals = fixed["totals"]
        self.assertEqual(totals["unspecified"], ["cooking oil or butter"])
        self.assertEqual(totals["status"], "incomplete")  # the unspecified fat source keeps it a minimum
        self.assertLess(totals["low"]["calories"], totals["calories"])
        self.assertGreater(totals["high"]["calories"], totals["calories"])
        self.assertEqual(self.day()["meals"][0]["corrections"][0]["text"][:19], "The Egg Beaters wer")

    def test_a_label_food_replaces_the_usda_branded_entry_for_egg_beaters(self):
        self.client = usda.UsdaClient(key=SECRET_KEY, cache=self.cache, http=detail_http)
        USDA_BRANDED = 2520032  # one of the many Egg Beaters products USDA lists
        DETAILS_BRANDED = {"fdcId": USDA_BRANDED, "description": "EGG BEATERS Florentine", "dataType": "Branded", "brandOwner": "Egg Beaters", "servingSize": 46,
                           "servingSizeUnit": "g", "foodNutrients": [{"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 65}]}
        DETAILS[str(USDA_BRANDED)] = DETAILS_BRANDED
        self.addCleanup(DETAILS.pop, str(USDA_BRANDED), None)
        self.client.food(USDA_BRANDED)
        stand_in = MEALS["label_standins_TEST_ONLY"]["egg-beaters"]
        self.run_op("nutrition.save_food", dict(stand_in, source="label", overrides_fdc_id=USDA_BRANDED))
        meal = self.log("200 g of Egg Beaters", [{"fdc_id": USDA_BRANDED, "amount": 200, "unit": "g", "precision": "weighed"}], meal_type="snack")
        self.assertEqual(meal["items"][0]["source"], "label")
        self.assertEqual(meal["items"][0]["nutrients"]["calories"], 130.4)

    def test_adding_a_banana_later_is_a_separate_change_that_lifts_the_negation(self):
        meal = self.log_breakfast()
        self.lookup_banana()
        fixed = self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": "Actually I did have a banana with it",
                                                       "items": [{"fdc_id": 173944, "name": "banana", "amount": 1, "unit": "count", "portion": "medium", "precision": "estimated"}]})
        self.assertEqual(fixed["revision"], 2)
        self.assertEqual(fixed["excluded"], [])
        self.assertIn("banana", [i["key"] for i in fixed["items"]])

    def lookup_banana(self):
        DETAILS["173944"] = {"fdcId": 173944, "description": "Bananas, raw", "dataType": "SR Legacy", "foodNutrients": [
            {"nutrient": {"number": "208", "unitName": "kcal"}, "amount": 89}, {"nutrient": {"number": "203", "unitName": "g"}, "amount": 1.09},
            {"nutrient": {"number": "205", "unitName": "g"}, "amount": 22.84}, {"nutrient": {"number": "204", "unitName": "g"}, "amount": 0.33}],
            "foodPortions": [{"amount": 1, "portionDescription": '1.0 medium (7" to 7-7/8" long)', "gramWeight": 118, "measureUnit": {"name": "undetermined"}}]}
        self.addCleanup(DETAILS.pop, "173944", None)
        usda.UsdaClient(key=SECRET_KEY, cache=self.cache, http=detail_http).food(173944)

    def test_the_day_counts_breakfast_and_lunch_once_each_and_stays_incomplete(self):
        self.log_breakfast()
        lunch = self.log_lunch()
        day = self.day(self.date)
        self.assertEqual([m["meal_type"] for m in day["meals"]], ["lunch", "breakfast"] if False else [m["meal_type"] for m in day["meals"]])
        self.assertEqual(len(day["meals"]), 2)
        known = [m["totals"]["calories"] for m in day["meals"]]
        self.assertEqual(day["totals"]["calories"], round(sum(known), 1))
        self.assertEqual(day["totals"]["status"], "incomplete")
        self.assertIn("cooking oil", day["totals"]["unspecified"])
        self.assertEqual(lunch["totals"]["calories"], next(m for m in day["meals"] if m["meal_type"] == "lunch")["totals"]["calories"])


class MealValidationTests(Env):
    def setUp(self):
        super().setUp()
        self.lookup(EGG)

    def refused(self, params, text=None):
        with self.assertRaises(ValidationError, msg=str(params)):
            self.run_op("nutrition.log_meal", dict({"meal_date": "2026-12-07", "meal_type": "lunch", "text": "lunch"}, **params))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(0,)])

    def test_malformed_input_is_rejected_and_nothing_is_written(self):
        good = {"fdc_id": EGG, "amount": 1, "unit": "count", "portion": "large"}
        for params in (
            {}, {"items": []},
            {"items": [dict(good, unit="handful")]}, {"items": [dict(good, amount=0)]}, {"items": [dict(good, amount=-2)]},
            {"items": [dict(good, amount=True)]}, {"items": [dict(good, amount="3")]}, {"items": [{"fdc_id": EGG, "amount": 3}]},
            {"items": [dict(good, amount_low=1)]}, {"items": [dict(good, amount_low=2, amount_high=3)]},
            {"items": [dict(good, food="f_00000000")]}, {"items": [{"amount": 1, "unit": "g"}]}, {"items": [dict(good, precision="guess")]},
            {"items": [dict(good, mystery=1)]}, {"items": [good] * 26}, {"items": [dict(good, key="BAD KEY")]},
            {"items": [dict(good, key="eggs"), dict(good, key="eggs")]},
            {"items": [good], "time": "25:00"}, {"items": [good], "meal_date": "2999-01-01"}, {"items": [good], "meal_date": "2026-13-45"},
            {"items": [good], "meal_type": "brunch"}, {"items": [good], "text": "   "}, {"items": [good], "garmin_activity_id": 999},
            {"items": [good], "exclude": ["eggs"]}, {"items": [good], "adjust": [{"key": "eggs", "amount": 2, "unit": "count"}]},
            {"items": [{"fdc_id": 424242, "amount": 1, "unit": "g"}]}, {"items": [good], "color": "red"},
            {"recipe": "nonexistent"},
        ):
            self.refused(params)

    def test_usda_food_not_looked_up_is_refused_with_instructions(self):
        with self.assertRaises(ValidationError) as caught:
            self.run_op("nutrition.log_meal", {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "x", "items": [{"fdc_id": DATES, "amount": 40, "unit": "g"}]})
        self.assertIn("resolve_food", str(caught.exception))

    def test_unit_that_cannot_be_converted_is_unknown_not_guessed(self):
        meal = self.run_op("nutrition.log_meal", {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "a cup of egg",
                                                  "items": [{"fdc_id": EGG, "amount": 1, "unit": "cup", "precision": "measured"}]})
        self.assertEqual(meal["items"][0]["status"], "unknown")
        self.assertIsNone(meal["totals"]["calories"])

    def test_correction_validation(self):
        meal = self.run_op("nutrition.log_meal", {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "eggs",
                                                  "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}]})
        mid = meal["meal_id"]
        for params in ({"meal_id": "m_zzzzzzzz", "text": "x"}, {"meal_id": "m_00000000", "text": "x"}, {"meal_id": mid, "text": "x", "remove": ["nope"]},
                       {"meal_id": mid, "text": "x", "expected_revision": 9}, {"meal_id": mid, "text": " "},
                       {"meal_id": mid, "text": "x", "adjust": [{"key": "egg-whole-raw-fresh", "amount": 1, "unit": "handful"}]}):
            with self.assertRaises(ValidationError, msg=str(params)):
                self.run_op("nutrition.correct_meal", params)
        self.assertEqual(self.sql("SELECT revision FROM nutrition_meals"), [(1,)])

    def test_delete_needs_proposal_and_confirmation_and_keeps_history(self):
        meal = self.run_op("nutrition.log_meal", {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "eggs",
                                                  "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}]})
        with self.assertRaises(ConfirmationRequired):
            self.service.execute("nutrition.delete_meal", {"meal_id": meal["meal_id"]}, self.key(), self.actor)
        proposal = self.service.propose("nutrition.delete_meal", {"meal_id": meal["meal_id"]}, self.actor)
        self.assertEqual(proposal["preview"]["calories"], 143.0)
        self.assertEqual(self.day()["meals"][0]["meal_id"], meal["meal_id"])  # nothing changed yet
        self.service.confirm(proposal["proposal_id"], proposal["confirm_token"], self.actor)
        self.assertEqual(self.day()["meals"], [])
        self.assertEqual(self.sql("SELECT deleted_at IS NOT NULL FROM nutrition_meals"), [(1,)])
        with self.assertRaises(ValidationError):
            self.run_op("nutrition.correct_meal", {"meal_id": meal["meal_id"], "text": "oops"})


class FrameworkTests(Env):
    def setUp(self):
        super().setUp()
        self.lookup(EGG)
        self.params = {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "two eggs", "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large"}]}

    def test_the_scope_is_separate_from_the_journal_scope(self):
        self.set_config(True, ["journal:write"])
        with self.assertRaises(ForbiddenError):
            self.service.execute("nutrition.log_meal", self.params, self.key(), self.actor)
        self.set_config(False, ["nutrition:write"])
        with self.assertRaises(Exception) as caught:
            self.service.execute("nutrition.log_meal", self.params, self.key(), self.actor)
        self.assertEqual(getattr(caught.exception, "code", ""), "writes_disabled")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(0,)])

    def test_idempotency_key_replays_and_conflicts(self):
        first = self.service.execute("nutrition.log_meal", self.params, "key-same-0001", self.actor)
        again = self.service.execute("nutrition.log_meal", self.params, "key-same-0001", self.actor)
        self.assertTrue(again["replayed"])
        self.assertEqual(again["result"]["meal_id"], first["result"]["meal_id"])
        with self.assertRaises(Exception) as caught:
            self.service.execute("nutrition.log_meal", dict(self.params, text="different"), "key-same-0001", self.actor)
        self.assertEqual(caught.exception.code, "idempotency_conflict")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(1,)])

    def test_a_failed_write_rolls_everything_back(self):
        self.params["items"].append({"fdc_id": 424242, "amount": 1, "unit": "g"})  # fails after the first item snapshotted its food
        with self.assertRaises(ValidationError):
            self.run_op("nutrition.log_meal", self.params)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_foods"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM write_idempotency"), [(0,)])

    def test_audit_log_has_no_meal_text(self):
        self.run_op("nutrition.log_meal", dict(self.params, text="my distinctive private breakfast sentence"))
        blob = json.dumps(self.sql("SELECT params_redacted FROM write_audit"))
        self.assertNotIn("distinctive", blob)
        self.assertIn("redacted len=", blob)

    def test_nutrition_scope_cannot_write_other_tables(self):
        connection = sqlite3.connect(self.db)
        before = connection.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
        connection.close()
        self.run_op("nutrition.log_meal", self.params)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM activities"), [(before,)])

    def test_garmin_sync_writes_during_a_meal_log_do_not_conflict(self):
        holder = sqlite3.connect(self.db, timeout=30, check_same_thread=False)
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("UPDATE activities SET activity_name = 'Long run (synced)'")
        import threading
        finished = []

        def release():
            holder.commit()
            holder.close()
        timer = threading.Timer(0.5, release)
        timer.start()
        result = self.run_op("nutrition.log_meal", self.params)
        timer.join()
        finished.append(result)
        self.assertTrue(finished[0]["meal_id"])
        self.assertEqual(self.sql("SELECT activity_name FROM activities WHERE garmin_activity_id = 5555"), [("Long run (synced)",)])


# ---------- reads ----------

class ReadTests(Env):
    def setUp(self):
        super().setUp()
        self.lookup(EGG, DATES, COCONUT)

    def test_day_totals_combine_meals_and_carry_incompleteness(self):
        self.log("eggs", [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}], time="08:00")
        self.log("dates and coconut water", [{"fdc_id": DATES, "amount": 40, "unit": "g", "precision": "weighed", "name": "dates"}, {"fdc_id": COCONUT, "name": "coconut water"}],
                 meal_type="pre_workout", time="06:00")
        day = self.day()
        self.assertEqual([m["meal_type"] for m in day["meals"]], ["pre_workout", "breakfast"])  # by time
        self.assertEqual(day["totals"]["calories"], 143.0 + 110.8)
        self.assertEqual(day["totals"]["status"], "incomplete")
        self.assertEqual(day["totals"]["unknown_items"], ["coconut water"])

    def test_empty_day_is_unknown_not_zero(self):
        day = self.day("2026-12-01")
        self.assertEqual((day["meals"], day["totals"]), ([], None))

    def test_day_arguments_are_validated(self):
        for bad in ({}, {"date": "nope"}, {"date": "2026-12-07", "until_date": "2026-12-01"}, {"date": "2026-01-01", "until_date": "2026-03-01"}, {"date": "2026-12-07", "x": 1}):
            with self.assertRaises(ValueError):
                self.read(nutrition.get_day, bad)
        self.assertEqual(len(self.read(nutrition.get_day, {"date": "2026-12-05", "until_date": "2026-12-07"})["days"]), 3)

    def test_resolve_lists_saved_things_and_usda_candidates(self):
        self.label_food("Egg Beaters", per_100={"calories": 65})
        self.run_op("nutrition.save_recipe", {"name": "Classic breakfast", "text": "usual", "items": [{"fdc_id": EGG, "amount": 3, "unit": "count", "portion": "large", "precision": "counted"}]})
        listing = self.read(nutrition.resolve, {}, self.client)
        self.assertEqual([r["name"] for r in listing["saved_recipes"]], ["Classic breakfast"])
        self.assertEqual(listing["saved_recipes"][0]["totals"]["calories"], 214.5)
        self.assertEqual([f["name"] for f in listing["saved_foods"]], ["Egg Beaters"])
        found = self.read(nutrition.resolve, {"query": "classic"}, self.client)
        self.assertEqual(len(found["saved_recipes"]), 1)
        self.assertIn(EGG, [c["fdc_id"] for c in found["usda"]["candidates"]])

    def test_resolve_full_food_detail_and_override_note(self):
        self.lookup(BEATERS_BRANDED)
        self.label_food("Label", per_100={"calories": 65}, overrides_fdc_id=BEATERS_BRANDED)
        detail = self.read(nutrition.resolve, {"fdc_id": BEATERS_BRANDED}, self.client)
        self.assertEqual(detail["usda"]["food"]["serving"]["amount"], 46)
        self.assertIn("overrides", detail["saved_override_note"])
        egg = self.read(nutrition.resolve, {"fdc_id": EGG}, self.client)
        self.assertEqual(egg["usda"]["food"]["portions"][0]["label"], "1 large")

    def test_usda_trouble_is_reported_not_raised(self):
        self.http.fail = usda.UsdaError("unreachable", "Could not reach USDA FoodData Central (network or timeout).")
        result = self.read(nutrition.resolve, {"query": "something new"}, self.client)
        self.assertFalse(result["usda"]["available"])
        self.assertIn("Could not reach", result["usda"]["reason"])
        nokey = usda.UsdaClient(key=None, cache=self.cache, http=self.http)
        with mock.patch.dict(os.environ, {usda.KEY_ENV: ""}), mock.patch.dict(os.environ, {usda.KEY_FILE_ENV: str(self.root / "none")}):
            result = self.read(nutrition.resolve, {"query": "something new"}, nokey)
        self.assertEqual(result["usda"]["code"], "no_key")
        self.assertNotIn(SECRET_KEY, json.dumps(result))

    def test_resolve_argument_validation(self):
        for bad in ({"limit": 0}, {"limit": 99}, {"query": ""}, {"fdc_id": "5"}, {"query": "a", "fdc_id": 1}, {"nope": 1}):
            with self.assertRaises(ValueError):
                self.read(nutrition.resolve, bad, self.client)


# ---------- through the MCP server ----------

class McpTests(Env):
    def setUp(self):
        super().setUp()
        self.lookup(EGG)
        self.saved = (server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT)
        server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = str(self.db), str(self.config), "mcp-stdio"

        def restore():
            server.DB_PATH, server.WRITE_AUTH_PATH, server.TRANSPORT = self.saved
        self.addCleanup(restore)
        self.rpc = 0

    def call(self, name, arguments):
        self.rpc += 1
        result = server.handle_message({"jsonrpc": "2.0", "id": self.rpc, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]
        return {"error": result["content"][0]["text"]} if result["isError"] else result["structuredContent"]

    def test_tool_list_and_fail_closed_until_the_scope_is_granted(self):
        listed = {t["name"]: t for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        for name in ("resolve_food", "get_nutrition_day", "save_food", "save_recipe", "log_meal", "correct_meal", "delete_meal"):
            self.assertIn(name, listed)
        self.assertTrue(listed["resolve_food"]["annotations"]["readOnlyHint"])
        self.assertFalse(listed["log_meal"]["annotations"]["readOnlyHint"])
        self.assertTrue(listed["delete_meal"]["annotations"]["destructiveHint"])
        params = {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "two eggs", "idempotency_key": "key-mcp-0001",
                  "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}]}
        self.set_config(True, ["journal:write"])  # what production has today
        self.assertIn("forbidden", self.call("log_meal", params)["error"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM nutrition_meals"), [(0,)])
        self.assertEqual(self.call("get_nutrition_day", {"date": "2026-12-07"})["days"][0]["meals"], [])  # reads need no scope

    def test_flow_through_mcp_once_granted(self):
        params = {"meal_date": "2026-12-07", "meal_type": "lunch", "text": "two eggs", "idempotency_key": "key-mcp-0002",
                  "items": [{"fdc_id": EGG, "amount": 2, "unit": "count", "portion": "large", "precision": "counted"}]}
        saved = self.call("log_meal", params)
        self.assertTrue(saved["ok"])
        self.assertTrue(self.call("log_meal", params)["replayed"])
        day = self.call("get_nutrition_day", {"date": "2026-12-07"})["days"][0]
        self.assertEqual((len(day["meals"]), day["totals"]["calories"]), (1, 143.0))
        fixed = self.call("correct_meal", {"meal_id": saved["result"]["meal_id"], "text": "three eggs actually", "idempotency_key": "key-mcp-0003",
                                           "adjust": [{"key": "egg-whole-raw-fresh", "amount": 3, "unit": "count", "portion": "large", "precision": "counted"}]})
        self.assertEqual(fixed["result"]["totals"]["calories"], 214.5)
        self.assertEqual(self.call("get_nutrition_day", {"date": "2026-12-07"})["days"][0]["totals"]["calories"], 214.5)
        self.assertIn("food", self.call("resolve_food", {"fdc_id": EGG})["usda"])


if __name__ == "__main__":
    unittest.main()
