"""The journal "who did what": one row for a successful change, made through the API or the admin socket.

It names the key and the changed flow, code word or key, never a contact, a text or a message. A repeat of the same
change by the same key within ten minutes raises the row, so that autosaving does not fill the journal.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from .store import Store

log = logging.getLogger("dmtrigger.audit")
REPEAT_S = 600
MAX_OBJECT = 100
_FIELDS = ("key_id", "name", "role", "issuer", "action", "object")
# Where the answer to a creation names what was made; the path of such a route does not.
_CREATED = {"flow.save": ("data", "id"), "flow.import": ("data", "flow", "id"), "key.create": ("data", "record", "id")}


def record(db: Store, *, key_id: int | None, name: str, role: str, issuer: str | None, action: str,
           object: str | None, now: float) -> None:
    who = (key_id, name, role, issuer, action, object)
    with db.tx() as c:
        row = c.execute(f"SELECT id FROM audit WHERE {' AND '.join(f'{field} IS ?' for field in _FIELDS)} "
                        "AND at >= ? ORDER BY id DESC LIMIT 1", (*who, now - REPEAT_S)).fetchone()
        if row:
            c.execute("UPDATE audit SET at = MAX(at, ?), times = times + 1 WHERE id = ?", (now, row[0]))
        else:
            c.execute(f"INSERT INTO audit (at, first_at, times, {', '.join(_FIELDS)}) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)",
                      (now, now, *who))


def _text(value: Any) -> str | None:
    return str(value)[:MAX_OBJECT] if type(value) in (str, int) else None


def subject(route_log: str, params: Mapping[str, str], body: bytes) -> str | None:
    """What a route changed. Only ids of flows, code words and keys: other path parameters may name a person."""
    value: Any = params.get("flow_id")
    if "token_id" in params:
        value = int(params["token_id"])         # the route takes "007" too, and it is the same key
    if route_log.startswith("word."):
        value = params.get("key")
    if value is None and route_log in _CREATED:
        try:
            value = json.loads(body)
            for step in _CREATED[route_log]:
                value = value[step]
        except (ValueError, LookupError, TypeError, RecursionError):
            return None
    return _text(value)


def note(db: Store, caller: Mapping[str, Any], action: str, object_of: Callable[[], Any], now: float) -> None:
    """Write down a change that has happened. A journal that cannot be written never changes the answer."""
    try:
        record(db, key_id=caller.get("id"), name=caller["name"], role=caller["role"], issuer=caller.get("issuer"),
               action=action, object=_text(object_of()), now=now)
    except Exception as exc:
        log.warning("the journal could not be written: %s", type(exc).__name__)


def entries(db: Store, *, limit: int, before: int | None = None) -> tuple[list[dict[str, Any]], bool]:
    """The newest rows, older than the row ``before``, and whether there are more. A repeat raises the time of its row,
    so the order is that of the times. When the row ``before`` is gone, its id still tells roughly where it stood."""
    rows = db.q(f"SELECT id, at, first_at, times, {', '.join(_FIELDS[1:])} FROM audit "
                "WHERE ?1 IS NULL OR CASE WHEN EXISTS (SELECT 1 FROM audit WHERE id = ?1) "
                "THEN (at, id) < (SELECT at, id FROM audit WHERE id = ?1) ELSE id < ?1 END "
                "ORDER BY at DESC, id DESC LIMIT ?2", (before, limit + 1))
    return [dict(row) for row in rows[:limit]], len(rows) > limit
