"""Authentication and authorization for production writes. Fails closed.

Config file (default ~/.config/corre-cortes/write-auth.json, must be readable by the owner only):
  {"writes_enabled": true,
   "clients":    {"web": {"token_sha256": "...", "scopes": ["plan:write"]}},
   "transports": {"mcp-stdio": {"scopes": ["notes:write"]}}}

- A client authenticates with a bearer token. Only the SHA-256 of the token is stored.
- A transport entry names a channel that is already authenticated outside this code (the Secure MCP Tunnel plus the
  signed-in ChatGPT account). It cannot be used with a token, and it gets exactly the scopes listed.
- `writes_enabled` is a kill switch, read on every call: set it to false and all writes stop at once.
- Missing, unreadable, malformed or group/world-readable config means no writes.
Tokens are never printed by this module, written to logs, or stored in the database.
"""

import hashlib
import hmac
import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from .errors import AuthError, WritesDisabled

DEFAULT_CONFIG = Path.home() / ".config" / "corre-cortes" / "write-auth.json"
TOKEN_PREFIX = "cc_"


@dataclass(frozen=True)
class Actor:
    name: str
    via: str  # "token" or the transport name
    scopes: frozenset


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token():
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def load_config(path=None):
    """Parsed config, or WritesDisabled when it is absent, unsafe or malformed."""
    path = Path(path or DEFAULT_CONFIG)
    try:
        info = path.stat()
    except OSError:
        raise WritesDisabled("Writes are not configured.")
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or info.st_uid != os.getuid():
        raise WritesDisabled("Write configuration has unsafe permissions; writes are off.")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(config, dict) and isinstance(config.get("clients", {}), dict) and isinstance(config.get("transports", {}), dict)
    except (OSError, ValueError, AssertionError):
        raise WritesDisabled("Write configuration is unreadable; writes are off.")
    if config.get("writes_enabled") is not True:
        raise WritesDisabled("Writes are switched off.")
    return config


def authenticate_token(config, token):
    """Actor for a bearer token. Compares against every client so timing does not reveal which one matched."""
    if not isinstance(token, str) or not token:
        raise AuthError("Missing credentials.")
    digest = hash_token(token)
    matched = None
    for name, entry in config.get("clients", {}).items():
        if hmac.compare_digest(str(entry.get("token_sha256", "")), digest):
            matched = (name, entry)
    if matched is None:
        raise AuthError("Invalid credentials.")
    return Actor(matched[0], "token", frozenset(matched[1].get("scopes", [])))


def transport_actor(config, transport):
    entry = config.get("transports", {}).get(transport)
    if entry is None:
        raise AuthError("This channel is not allowed to write.")
    return Actor(f"transport:{transport}", transport, frozenset(entry.get("scopes", [])))


def current_actor(config, actor):
    """Re-resolve an actor against the live config so a revoked client or a reduced scope list applies immediately."""
    if actor.via == "token":
        entry = config.get("clients", {}).get(actor.name)
        if entry is None:
            raise AuthError("Credentials were revoked.")
        return Actor(actor.name, "token", frozenset(entry.get("scopes", [])))
    return transport_actor(config, actor.via)


def write_config(path, config):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
    os.replace(temporary, path)
    os.chmod(path, 0o600)
