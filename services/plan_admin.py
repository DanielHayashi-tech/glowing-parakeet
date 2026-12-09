"""Operator commands for the training plan.

    python -m services.plan_admin migrate     create the training-plan tables (take a backup first: python backup.py)
    python -m services.plan_admin status      tables present? counts
"""

import argparse
import sqlite3
import sys

from . import schema
from .admin import DB


def main(argv=None):
    parser = argparse.ArgumentParser(prog="services.plan_admin")
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("command", choices=["migrate", "status"])
    args = parser.parse_args(argv)
    if args.command == "migrate":
        connection = sqlite3.connect(args.db, timeout=30)
        try:
            schema.ensure_plan(connection)
        finally:
            connection.close()
        print("Training-plan tables are in place.")
        return 0
    connection = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=5)
    try:
        present = schema.plan_present(connection)
        print(f"training-plan tables: {'present' if present else 'not created (run migrate)'}")
        if present:
            for table in schema.PLAN_TABLES:
                print(f"  {table}: {connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
