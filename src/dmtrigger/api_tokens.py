"""API token persistence, scopes and Bearer authentication.

Only the SHA-256 hex digest of a token is stored. The clear token is returned once by
``create_token`` and is never logged or persisted. Scopes are explicit and hierarchical:
``admin`` implies ``write`` and ``read``; ``write`` implies ``read``.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from typing import Any

from .store import Store

SCOPES = ("read", "write", "admin")
_SCOPE_IMPLIES = {
    "read": frozenset(("read", "write", "admin")),
    "write": frozenset(("write", "admin")),
    "admin": frozenset(("admin",)),
}

NAME_MAX = 100
MAX_AUTHORIZATION_LEN = 1024
MAX_TOKEN_LEN = 256
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]+$")


class TokenError(ValueError):
    """Invalid token creation input."""


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _validate_name(name: object) -> str:
    if not isinstance(name, str):
        raise TokenError("name: must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise TokenError("name: control characters are not allowed")
    clean = name.strip()
    if not clean:
        raise TokenError("name: must not be empty")
    if len(clean) > NAME_MAX:
        raise TokenError(f"name: at most {NAME_MAX} characters")
    return clean


def _validate_scopes(scopes: object) -> list[str]:
    if not isinstance(scopes, list):
        raise TokenError("scopes: must be a list")
    if not scopes:
        raise TokenError("scopes: must not be empty")
    seen: set[str] = set()
    for scope in scopes:
        if not isinstance(scope, str) or scope not in _SCOPE_IMPLIES:
            raise TokenError("scopes: unknown scope")
        seen.add(scope)
    # Canonical hierarchy order, deduplicated; never expand implied scopes.
    return [scope for scope in SCOPES if scope in seen]


def _load_scopes(raw: object) -> list[str]:
    if not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    if any(not isinstance(s, str) or s not in _SCOPE_IMPLIES for s in parsed):
        return []
    return [scope for scope in SCOPES if scope in set(parsed)]


def _record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "scopes": _load_scopes(row["scopes"]),
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "revoked_at": row["revoked_at"],
    }


def create_token(db: Store, name: str, scopes: list[str], *, now: float) -> dict:
    clean_name = _validate_name(name)
    clean_scopes = _validate_scopes(scopes)
    token = secrets.token_urlsafe(32)
    digest = _token_hash(token)
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO api_tokens (name, token_hash, scopes, created_at, last_used_at, revoked_at) "
            "VALUES (?, ?, ?, ?, NULL, NULL)",
            (clean_name, digest, json.dumps(clean_scopes, separators=(",", ":")), now),
        )
        row = c.execute("SELECT * FROM api_tokens WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"token": token, "record": _record(row)}


def list_tokens(db: Store) -> list[dict]:
    rows = db.q(
        "SELECT id, name, scopes, created_at, last_used_at, revoked_at "
        "FROM api_tokens ORDER BY id"
    )
    return [_record(row) for row in rows]


def revoke_token(db: Store, token_id: int, *, now: float) -> bool:
    with db.tx() as c:
        cur = c.execute(
            "UPDATE api_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
            (now, token_id),
        )
        return cur.rowcount == 1


def _parse_bearer(authorization: object) -> str | None:
    if not isinstance(authorization, str):
        return None
    if not authorization or len(authorization) > MAX_AUTHORIZATION_LEN:
        return None
    parts = authorization.split(" ")
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != "bearer":
        return None
    if not token or len(token) > MAX_TOKEN_LEN or not _TOKEN_RE.fullmatch(token):
        return None
    return token


def authenticate(db: Store, authorization: str | None, required: str, *, now: float) -> bool:
    if not isinstance(required, str) or required not in _SCOPE_IMPLIES:
        return False
    token = _parse_bearer(authorization)
    if token is None:
        return False
    digest = _token_hash(token)
    row = db.q1(
        "SELECT id, scopes, revoked_at FROM api_tokens WHERE token_hash=?",
        (digest,),
    )
    if row is None or row["revoked_at"] is not None:
        return False
    granted = _load_scopes(row["scopes"])
    if not any(scope in _SCOPE_IMPLIES[required] for scope in granted):
        return False
    # Record usage only after the token, revocation and scope checks all pass.
    with db.tx() as c:
        cur = c.execute(
            "UPDATE api_tokens SET last_used_at=? WHERE id=? AND revoked_at IS NULL",
            (now, row["id"]),
        )
        return cur.rowcount == 1
