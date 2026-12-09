# Write services (P0-3)

The only door for client-initiated changes to production data. Read-only analytics (`training_context.py`, `mcp_server.py`, the
dashboard) stay read-only and are unchanged. Garmin ingestion is a separate path and is untouched. Code: `services/`. Tests:
`tests/test_write_services.py` (54).

## Status

Framework only. No production write operation is registered, no credentials are configured, and the MCP adapter is not wired into
`mcp_server.py`. Writes are therefore off. The first feature that needs a write registers an `Operation`, adds a scope, and the
operator turns writes on.

## Pieces

- **Operation** (`writer.py`): name, scope, parameter schema, handler, the tables it may write, and whether it is high impact.
- **Validation** (`validation.py`): strict and declarative. Unknown fields, wrong types (a boolean is not an integer), control characters,
  NaN, out-of-range numbers, bad dates and oversize payloads are refused before the database is touched.
- **Auth** (`auth.py`): config at `~/.config/corre-cortes/write-auth.json`, owner-only (anything else means writes off). Bearer-token
  clients store only a SHA-256 hash. A *transport* entry (for example `mcp-stdio`) names a channel authenticated outside this code (the tunnel
  plus the signed-in ChatGPT account) and grants exactly its listed scopes. `writes_enabled` is a kill switch checked on every call, and scopes
  and revocation are re-read on every call. No config, bad config or a switched-off config fails closed and does not touch the database.
- **Idempotency**: every write needs an `idempotency_key` (8 to 64 characters). Same key and same request returns the first result with
  `replayed: true` and writes nothing. Same key with a different request is refused. Failed requests are not remembered, so a corrected retry works.
  Keys are per client.
- **Transactions**: each write is `BEGIN IMMEDIATE`, the handler, its idempotency record and its success audit row, then `COMMIT`. Any error rolls
  all of it back. Refusals and failures are audited afterwards in their own transaction (not when writes are off).
- **Scope limits**: while a handler runs, SQLite's authorizer denies writes to any table the operation did not declare (so Garmin tables are out of
  reach), DDL, ATTACH, PRAGMA and transaction control. A preview used before a confirmation cannot write at all.
- **Propose then confirm**: high-impact operations cannot run directly. `propose` validates, authorizes and returns a preview, a proposal id and a
  one-time token (10 minutes, 3 wrong tries, token stored only as a hash, parameters purged once resolved). `confirm` re-checks authorization,
  applies the change once, and a repeated confirm replays the result without applying it again.
- **Audit** (`write_audit`): actor, operation, phase, outcome, error code, idempotency key, request hash, redacted parameters and duration.
  Database triggers make it append-only. Fields an operation marks `sensitive` are stored as length plus a short hash; names that look like
  secrets (token, key, password, authorization) are always `[redacted]`; long strings are truncated. Tokens are never stored.
- **MCP adapter** (`mcp_adapter.py`): builds honest tool definitions (`readOnlyHint` false, `destructiveHint` true for high-impact), one
  propose tool per high-impact operation and a shared `confirm_change`. Errors reach the model as clear messages.

## Concurrency with the Garmin sync

Measured on 2026-12-07: the database uses the default `delete` journal mode, so a writer and a reader exclude each other briefly. The sync writes in
short transactions (one per FIT file or wellness day) and its connections wait 5 seconds for a lock. The write service waits up to 30 seconds
(configurable), takes the write lock up front, and keeps transactions short. Tests cover interleaved writers, waiting for a held lock, giving up
cleanly with a retryable `busy` error and no partial rows, and a slow service write that does not starve a sync writer. A run against a copy of the
production database with FIT-sized sync transactions showed no errors and sub-10 ms transactions on both sides.

Rules for handlers: stay under about a second, no network calls, no loops over large tables. The dashboard's Node reader uses SQLite's default zero
busy timeout, so it can already show "database is locked" while the sync writes; that is existing behavior and was not changed. Switching to WAL
journal mode would remove most of this, but it changes the file layout (`-wal` and `-shm` files) and was left as a separate decision.

## Operating it

```bash
python -m services.admin migrate                 # create the three write-layer tables (done in production 2026-12-07)
python -m services.admin status                  # writes on or off, clients, transports
python -m services.admin writes on|off           # kill switch
python -m services.admin add-client NAME --scopes a,b --token-file PATH   # token goes to the file, never printed
python -m services.admin revoke-client NAME
python -m services.admin allow-transport mcp-stdio --scopes a,b
python -m services.admin audit 20                # last audit rows (redacted)
```

## Adding the first real operation (checklist for a coding agent)

1. Define the parameter schema (mark free text `sensitive`) and a handler that only touches its own tables.
2. Give it a scope; grant that scope to the `mcp-stdio` transport with `allow-transport`.
3. Make destructive or bulk changes `high_impact=True` with a `preview`.
4. Register it, build the tools with `build_tools`, add them to `mcp_server.py`'s `TOOLS` and `TOOL_LIST`, and keep the read-only tools as they are.
5. Tests: duplicate request, malformed input, wrong scope, rollback on error, and a concurrent write.
6. Turn writes on only after a fresh backup (`python backup.py`).
