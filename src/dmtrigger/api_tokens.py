"""API token persistence, scopes and Bearer authentication.

Only the SHA-256 hex digest of a token is stored. The clear token is returned once by
``create_token`` and is never logged or persisted. Scopes are explicit and hierarchical:
``admin`` implies ``write``, ``write`` implies ``operator`` and ``operator`` implies ``read``.
``operator`` is for a person who only answers people: conversations and one contact at a time.

``draft`` is the key of an AI agent and no level: it stands alone, implies nothing and opens only the routes that are
marked for agents, also where a level would be enough.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from typing import Any

from .store import Store

SCOPES = ("read", "operator", "write", "admin")
_SCOPE_IMPLIES = {
    "read": frozenset(("read", "operator", "write", "admin")),
    "operator": frozenset(("operator", "write", "admin")),
    "write": frozenset(("write", "admin")),
    "admin": frozenset(("admin",)),
}
# What the strongest scope of a key makes of the person who holds it.
ROLES = {"read": "viewer", "operator": "operator", "write": "editor", "admin": "owner"}
AGENT = "draft"             # not in the tables above: code reads them as an ordered hierarchy
AGENT_ROLE = "agent"

SESSION_S = 12 * 3600       # how long a key lives that came from the panel of another account
KEEP_EXPIRED_S = 3600       # an id is free again when its row is gone, and a started Meta login remembers the id

NAME_MAX = 100
MAX_AUTHORIZATION_LEN = 1024
MAX_TOKEN_LEN = 256
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]+$")


class TokenError(ValueError):
    """Invalid token creation input."""


class KeyKept(Exception):
    """close_key() did not close this key; the text is the error code of the API."""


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
    if AGENT in scopes:
        if any(scope != AGENT for scope in scopes):
            raise TokenError(f"scopes: {AGENT} cannot be combined with other scopes")
        return [AGENT]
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
    if parsed == [AGENT]:
        return [AGENT]
    if any(not isinstance(s, str) or s not in _SCOPE_IMPLIES for s in parsed):
        return []
    return [scope for scope in SCOPES if scope in set(parsed)]


def _load_accounts(raw: object) -> list[str] | None:
    """The panel addresses a key is limited to, None for all. What cannot be read means no other account, never all."""
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list) or any(not isinstance(a, str) or not a for a in parsed):
        return []
    return parsed


def _record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "scopes": _load_scopes(row["scopes"]),
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "revoked_at": row["revoked_at"],
        "shared": bool(row["shared"]),
        "expires_at": row["expires_at"],
        "signed_in_from": row["issuer"],
        "accounts": _load_accounts(row["only_accounts"]),
    }


def _insert(c: sqlite3.Connection, name: str, scopes: list[str], *, now: float, shared: bool = False,
            expires_at: float | None = None, issuer: str | None = None, issuer_url: str | None = None,
            issuer_key: int | None = None, accounts: list[str] | None = None) -> dict:
    token = secrets.token_urlsafe(32)
    cur = c.execute(
        "INSERT INTO api_tokens (name, token_hash, scopes, created_at, last_used_at, revoked_at, shared, expires_at, "
        "issuer, issuer_url, issuer_key, only_accounts) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)",
        (name, _token_hash(token), json.dumps(scopes, separators=(",", ":")), now, int(shared), expires_at, issuer,
         issuer_url, issuer_key, None if accounts is None else json.dumps(accounts, separators=(",", ":"))),
    )
    row = c.execute("SELECT * FROM api_tokens WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"token": token, "record": _record(row)}


def create_token(db: Store, name: str, scopes: list[str], *, now: float, shared: bool = False,
                 accounts: list[str] | None = None) -> dict:
    """``shared``: the key also opens the other accounts that account.toml lists, or only those in ``accounts``."""
    clean_name = _validate_name(name)
    clean_scopes = _validate_scopes(scopes)
    if type(shared) is not bool:
        raise TokenError("shared: must be true or false")
    with db.tx() as c:
        return _insert(c, clean_name, clean_scopes, now=now, shared=shared, accounts=accounts)


def create_session(db: Store, *, name: str, role: str, issuer: str, issuer_url: str, issuer_key: int, nonce: str,
                   ticket_expires_at: float, now: float, instead_of: str | None = None,
                   accounts: list[str] | None = None) -> dict | None:
    """The key for a person who comes from the panel of another account, or None when this ticket was used before or
    the key it was made with is closed.

    ``instead_of``: the Authorization header of the browser tab. If it has such a key from an earlier visit, that one ends.
    """
    scopes = [AGENT] if role == AGENT_ROLE else [scope for scope, its_role in ROLES.items() if its_role == role]
    if not scopes:
        return None
    with db.tx() as c:
        c.execute("DELETE FROM used_tickets WHERE expires_at < ?", (now - KEEP_EXPIRED_S,))
        c.execute("DELETE FROM api_tokens WHERE expires_at < ?", (now - KEEP_EXPIRED_S,))
        if c.execute("INSERT OR IGNORE INTO used_tickets (nonce, expires_at) VALUES (?, ?)",
                     (nonce, ticket_expires_at)).rowcount != 1:
            return None
        if c.execute("SELECT 1 FROM closed_elsewhere WHERE issuer_url=? AND issuer_key=?",
                     (issuer_url, issuer_key)).fetchone():
            return None
        c.execute("UPDATE api_tokens SET expires_at=? WHERE token_hash=? AND issuer IS NOT NULL AND expires_at>?",
                  (now, _token_hash(_parse_bearer(instead_of) or ""), now))
        return _insert(c, _validate_name(name), scopes, now=now, expires_at=now + SESSION_S, issuer=issuer,
                       issuer_url=issuer_url, issuer_key=issuer_key, accounts=accounts)


def end_sessions(db: Store, issuer_url: str, issuer_key: int, *, now: float) -> int:
    """A key was closed in the account it belongs to: nobody stays here with it, and nobody comes in with it any more."""
    with db.tx() as c:
        c.execute("DELETE FROM closed_elsewhere WHERE at < ?", (now - KEEP_EXPIRED_S,))
        c.execute("INSERT OR REPLACE INTO closed_elsewhere (issuer_url, issuer_key, at) VALUES (?, ?, ?)",
                  (issuer_url, issuer_key, now))
        return c.execute("UPDATE api_tokens SET expires_at=? WHERE issuer_url=? AND issuer_key=? AND expires_at>?",
                         (now, issuer_url, issuer_key, now)).rowcount


def is_live(row: sqlite3.Row | None, now: float) -> bool:
    """Neither closed nor expired; the row needs revoked_at and expires_at."""
    return row is not None and row["revoked_at"] is None and (row["expires_at"] is None or row["expires_at"] > now)


def list_tokens(db: Store, *, now: float | None = None) -> list[dict]:
    rows = db.q(
        "SELECT id, name, scopes, created_at, last_used_at, revoked_at, shared, expires_at, issuer, only_accounts "
        "FROM api_tokens WHERE expires_at IS NULL OR expires_at > ? ORDER BY id",
        (time.time() if now is None else now,),
    )
    return [_record(row) for row in rows]


def revoke_token(db: Store, token_id: int, *, now: float) -> bool:
    with db.tx() as c:
        cur = c.execute(
            "UPDATE api_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
            (now, token_id),
        )
        return cur.rowcount == 1


def close_key(db: Store, token_id: int, *, now: float, visitor: tuple[str | None, int | None] | None) -> bool:
    """revoke_token() for the panel, which cannot make a first key: somebody has to stay who can sign in as the owner.

    ``visitor``: the issuer_url and issuer_key of a caller who came from another account. Such a caller closes only the
    sign-ins made with the same key of the same account.
    """
    with db.tx() as c:
        row = c.execute("SELECT scopes, revoked_at, expires_at, issuer_url, issuer_key FROM api_tokens WHERE id=?",
                        (token_id,)).fetchone()
        if not is_live(row, now):
            return False
        if row["expires_at"] is None:
            if visitor is not None:
                raise KeyKept("session_key")
            others = c.execute("SELECT scopes FROM api_tokens WHERE id<>? AND revoked_at IS NULL AND expires_at IS NULL",
                               (token_id,)).fetchall()
            if "admin" in _load_scopes(row["scopes"]) and not any("admin" in _load_scopes(r["scopes"]) for r in others):
                raise KeyKept("last_owner_key")
        elif visitor is not None and (None in visitor or visitor != (row["issuer_url"], row["issuer_key"])):
            raise KeyKept("foreign_session")
        c.execute("UPDATE api_tokens SET revoked_at=? WHERE id=?", (now, token_id))
        return True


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


def is_key(text: object) -> bool:
    """Whether this could be a key at all."""
    return isinstance(text, str) and _parse_bearer(f"Bearer {text}") is not None


def authenticate(db: Store, authorization: str | None, required: str, *, now: float) -> bool:
    return identify(db, authorization, required, now=now) is not None


def identify(db: Store, authorization: str | None, required: str, *, now: float,
             agent: bool = False) -> dict[str, Any] | None:
    """Id, name and role of the calling key and what it may do in other accounts, or None when it may not do this.

    ``agent``: the route is open to agents. It decides for a ``draft`` key alone, a level key goes by its level."""
    if not isinstance(required, str) or required not in _SCOPE_IMPLIES:
        return None
    token = _parse_bearer(authorization)
    if token is None:
        return None
    digest = _token_hash(token)
    row = db.q1(
        "SELECT id, name, scopes, revoked_at, shared, expires_at, issuer, issuer_url, issuer_key, only_accounts "
        "FROM api_tokens WHERE token_hash=?",
        (digest,),
    )
    if not is_live(row, now):
        return None
    granted = _load_scopes(row["scopes"])
    if granted == [AGENT]:
        if agent is not True:
            return None
    elif not any(scope in _SCOPE_IMPLIES[required] for scope in granted):
        return None
    # Record usage only after the token, revocation and scope checks all pass.
    with db.tx() as c:
        cur = c.execute(
            "UPDATE api_tokens SET last_used_at=? WHERE id=? AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at>?)",
            (now, row["id"], now),
        )
        if cur.rowcount != 1:
            return None
    role = AGENT_ROLE if granted == [AGENT] else ROLES[granted[-1]]
    return {"id": row["id"], "name": row["name"], "role": role, "shared": bool(row["shared"]),
            "issuer": row["issuer"], "issuer_url": row["issuer_url"], "issuer_key": row["issuer_key"],
            "accounts": _load_accounts(row["only_accounts"])}
