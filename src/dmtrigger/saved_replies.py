"""Saved replies of the inbox: texts an operator picks, edits and sends by hand.

They hold no data about people, so erasing a person or changing the account keeps them.
"""
from __future__ import annotations

import sqlite3
import unicodedata
from typing import Any

from .inbox import _BIDI_CONTROLS, _REPLY_TEXT_BYTE_CAP
from .store import Store

TITLE_CAP = 60
BODY_BYTES = _REPLY_TEXT_BYTE_CAP     # a saved reply must fit into one manual reply
MAX_REPLIES = 200
_KEYS = ("title", "body")


class SavedReplyError(ValueError):
    def __init__(self, message: str, *, status: int = 422, code: str = "invalid_saved_reply",
                 path: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = [] if path is None else [{"path": path, "message": message}]


def _not_found() -> SavedReplyError:
    return SavedReplyError("saved reply not found", status=404, code="not_found")


def _check_characters(value: str, name: str, allowed: str = "") -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise SavedReplyError(f"{name} contains invalid Unicode", path="/" + name) from None
    if any(ch in _BIDI_CONTROLS or (unicodedata.category(ch) == "Cc" and ch not in allowed) for ch in value):
        raise SavedReplyError(f"{name} contains control characters", path="/" + name)
    return value


def _check_title(value: object) -> str:
    if not isinstance(value, str):
        raise SavedReplyError("title must be a string", path="/title")
    title = _check_characters(value, "title").strip()
    if not 1 <= len(title) <= TITLE_CAP:
        raise SavedReplyError(f"title must be 1 to {TITLE_CAP} characters", path="/title")
    return title


def _check_body(value: object) -> str:
    if not isinstance(value, str):
        raise SavedReplyError("body must be a string", path="/body")
    body = _check_characters(value.replace("\r\n", "\n"), "body", allowed="\n\r")
    if not body.strip():
        raise SavedReplyError("body must be nonblank", path="/body")
    if len(body.encode("utf-8")) > BODY_BYTES:
        raise SavedReplyError(f"body must be at most {BODY_BYTES} UTF-8 bytes", path="/body")
    return body


def _check_payload(payload: object, *, partial: bool) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise SavedReplyError("request body must be an object", path="")
    for key in payload:
        if key not in _KEYS:
            raise SavedReplyError("unknown field", path="/" + str(key).replace("~", "~0").replace("/", "~1"))
    if partial and not payload:
        raise SavedReplyError("nothing to change", path="")
    if not partial:
        for key in _KEYS:
            if key not in payload:
                raise SavedReplyError("missing required field", path="/" + key)
    checks = {"title": _check_title, "body": _check_body}
    return {key: checks[key](value) for key, value in payload.items()}


def _check_title_free(c: sqlite3.Connection, title: str, own_id: int = 0) -> None:
    if c.execute("SELECT 1 FROM saved_replies WHERE casefold(title) = casefold(?) AND id <> ?",
                 (title, own_id)).fetchone():
        raise SavedReplyError("saved reply title already exists", status=409, code="conflict")


def _shape(row: Any) -> dict[str, Any]:
    return {"id": row["id"], "title": row["title"], "body": row["body"], "updated_at": row["updated_at"]}


def list_replies(db: Store) -> list[dict[str, Any]]:
    rows = db.q("SELECT id, title, body, updated_at FROM saved_replies ORDER BY casefold(title), id")
    return [_shape(row) for row in rows]


def create_reply(db: Store, payload: object, *, now: float) -> dict[str, Any]:
    values = _check_payload(payload, partial=False)
    with db.tx() as c:
        if c.execute("SELECT COUNT(*) FROM saved_replies").fetchone()[0] >= MAX_REPLIES:
            raise SavedReplyError(f"at most {MAX_REPLIES} saved replies are allowed", path="")
        _check_title_free(c, values["title"])
        reply_id = c.execute("INSERT INTO saved_replies (title, body, updated_at) VALUES (?, ?, ?)",
                             (values["title"], values["body"], now)).lastrowid
    return {"id": reply_id, **values, "updated_at": now}


def update_reply(db: Store, reply_id: int, payload: object, *, now: float) -> dict[str, Any]:
    values = _check_payload(payload, partial=True)
    with db.tx() as c:
        row = c.execute("SELECT id, title, body FROM saved_replies WHERE id = ?", (reply_id,)).fetchone()
        if row is None:
            raise _not_found()
        title = values.get("title", row["title"])
        body = values.get("body", row["body"])
        _check_title_free(c, title, reply_id)
        c.execute("UPDATE saved_replies SET title = ?, body = ?, updated_at = ? WHERE id = ?",
                  (title, body, now, reply_id))
    return {"id": reply_id, "title": title, "body": body, "updated_at": now}


def delete_reply(db: Store, reply_id: int) -> None:
    with db.tx() as c:
        if not c.execute("DELETE FROM saved_replies WHERE id = ?", (reply_id,)).rowcount:
            raise _not_found()
