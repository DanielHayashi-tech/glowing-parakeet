"""Operator commands for the write layer. Tokens are written to a file, never printed.

    python -m services.admin migrate                      create the write-layer tables (idempotent)
    python -m services.admin status                       is writing enabled, who can write, audit summary
    python -m services.admin writes on|off                the kill switch
    python -m services.admin add-client NAME --scopes a,b --token-file PATH
    python -m services.admin revoke-client NAME
    python -m services.admin allow-transport mcp-stdio --scopes a,b
    python -m services.admin audit [N]                    last N audit rows (redacted)
"""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import auth, schema

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "data_hub.db"


def read_config(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"writes_enabled": False, "clients": {}, "transports": {}}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="services.admin")
    parser.add_argument("--config", default=str(auth.DEFAULT_CONFIG))
    parser.add_argument("--db", default=str(DB))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("status")
    writes = sub.add_parser("writes")
    writes.add_argument("state", choices=["on", "off"])
    add = sub.add_parser("add-client")
    add.add_argument("name")
    add.add_argument("--scopes", required=True)
    add.add_argument("--token-file", required=True)
    revoke = sub.add_parser("revoke-client")
    revoke.add_argument("name")
    allow = sub.add_parser("allow-transport")
    allow.add_argument("name")
    allow.add_argument("--scopes", required=True)
    log = sub.add_parser("audit")
    log.add_argument("count", nargs="?", type=int, default=20)
    args = parser.parse_args(argv)

    if args.command == "migrate":
        connection = sqlite3.connect(args.db, timeout=30)
        try:
            schema.ensure(connection)
        finally:
            connection.close()
        print("Write-layer tables are in place.")
        return 0
    if args.command == "audit":
        connection = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
        for row in connection.execute("SELECT at, actor, operation, phase, outcome, error_code, idempotency_key FROM write_audit ORDER BY id DESC LIMIT ?", (args.count,)):
            print(" | ".join("" if v is None else str(v) for v in row))
        return 0

    config = read_config(args.config)
    config.setdefault("clients", {})
    config.setdefault("transports", {})
    if args.command == "status":
        print(f"writes_enabled: {config.get('writes_enabled') is True}")
        print(f"clients: {', '.join(config['clients']) or 'none'}")
        print(f"transports: {', '.join(f'{k} ({len(v.get('scopes', []))} scopes)' for k, v in config['transports'].items()) or 'none'}")
        return 0
    if args.command == "writes":
        config["writes_enabled"] = args.state == "on"
    elif args.command == "add-client":
        token = auth.new_token()
        descriptor = os.open(args.token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(token + "\n")
        config["clients"][args.name] = {"token_sha256": auth.hash_token(token), "scopes": sorted(set(args.scopes.split(",")))}
        print(f"Client {args.name} added. Its token is in {args.token_file} (owner-only). It is not shown here.")
    elif args.command == "revoke-client":
        config["clients"].pop(args.name, None)
    elif args.command == "allow-transport":
        config["transports"][args.name] = {"scopes": sorted(set(args.scopes.split(",")))}
    config.setdefault("writes_enabled", False)
    auth.write_config(args.config, config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
