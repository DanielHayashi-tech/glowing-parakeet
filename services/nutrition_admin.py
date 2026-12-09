"""Operator commands for nutrition. The USDA key is never printed, logged or taken as a command-line argument.

    python -m services.nutrition_admin set-usda-key            type or paste the key at a hidden prompt
    pbpaste | python -m services.nutrition_admin set-usda-key --stdin     take it from the clipboard (then clear it: pbcopy </dev/null)
    python -m services.nutrition_admin check-usda              one real USDA request; says only whether it worked
    python -m services.nutrition_admin migrate                 create the nutrition tables (take a backup first: python backup.py)
    python -m services.nutrition_admin status                  tables present? key configured? counts
"""

import argparse
import getpass
import os
import sqlite3
import sys

from . import schema, usda
from .admin import DB


def _set_key(args):
    if args.stdin:
        raw = sys.stdin.read()
    else:
        raw = getpass.getpass("USDA FoodData Central API key (hidden): ")
    try:
        path = usda.write_key_file(raw)
    except usda.UsdaError as error:
        print(f"Not saved: {error}")
        return 1
    print(f"Saved to {path} (owner-only). Next: python -m services.nutrition_admin check-usda")
    if args.stdin:
        print("If you pasted from the clipboard, clear it now:  pbcopy </dev/null")
    return 0


def _check(args):
    client = usda.UsdaClient(cache=args.cache)
    ok, reason = client.available()
    if not ok:
        print(f"Key not usable: {reason}")
        return 1
    try:
        found = client.search("egg whole raw", limit=3, data_types=["Foundation", "SR Legacy"])
        top = found["foods"][0]
        detail = client.food(top["fdc_id"])["food"]
    except usda.UsdaError as error:
        print(f"USDA request failed: {error} ({error.code})")
        return 1
    except IndexError:
        print("USDA answered but returned no foods.")
        return 1
    where = usda.load_key()[1]
    print(f"USDA request worked (key from {where}).")
    print(f"Sample: FDC {detail['fdc_id']} {detail['description']!r}, {detail['data_type']}, per 100 {detail['basis']}: {detail['per_100']}, "
          f"{len(detail['portions'])} household portions. Cached in {client.cache}.")
    return 0


def _migrate(args):
    connection = sqlite3.connect(args.db, timeout=30)
    try:
        schema.ensure_nutrition(connection)
    finally:
        connection.close()
    print("Nutrition tables are in place.")
    return 0


def _status(args):
    connection = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=5)
    try:
        present = schema.nutrition_present(connection)
        print(f"nutrition tables: {'present' if present else 'not created (run migrate)'}")
        if present:
            for table in schema.NUTRITION_TABLES:
                print(f"  {table}: {connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
    finally:
        connection.close()
    try:
        _, where = usda.load_key()
        print(f"USDA key: configured ({where})")
    except usda.UsdaError as error:
        print(f"USDA key: {error}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="services.nutrition_admin")
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("--cache", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    key = sub.add_parser("set-usda-key")
    key.add_argument("--stdin", action="store_true")
    for name in ("check-usda", "migrate", "status"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    return {"set-usda-key": _set_key, "check-usda": _check, "migrate": _migrate, "status": _status}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
