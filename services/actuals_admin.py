"""Operator commands for training actuals (Garmin links and gym sets).

    python -m services.actuals_admin migrate     create the actuals tables (needs the plan tables; take a backup first: python backup.py)
    python -m services.actuals_admin status      tables present? counts
"""

import argparse
import sqlite3
import sys

from . import schema
from .admin import DB


def main(argv=None):
    parser = argparse.ArgumentParser(prog="services.actuals_admin")
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("command", choices=["migrate", "status"])
    args = parser.parse_args(argv)
    if args.command == "migrate":
        connection = sqlite3.connect(args.db, timeout=30)
        try:
            schema.ensure_actuals(connection)
        finally:
            connection.close()
        print("Training-actuals tables are in place.")
        return 0
    connection = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=5)
    try:
        present = schema.actuals_present(connection)
        print(f"training-actuals tables: {'present' if present else 'not created (run migrate)'}")
        if present:
            for table in schema.ACTUALS_TABLES:
                print(f"  {table}: {connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
