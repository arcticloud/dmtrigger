"""Winners of a giveaway among the people with a tag.

The whole list of participants is stored with the draw, so later changes of tags do not change it. A draw is never
edited or deleted: a repeated choice is one more row in the history. An erased person leaves an entry without an id.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from .store import Store
from .window import dm_window

MAX_WINNERS = 100
MAX_TITLE = 120

_random = secrets.SystemRandom()

_COLUMNS = ("id, tag_key, title, created_at, winners_wanted, participants, excluded, list_hash, "
            "exclude_tag, exclude_previous")


class DrawError(ValueError):
    def __init__(self, code: str, message: str, details: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or []


def _check_tag(c: Any, key: object, name: str) -> str:
    if not isinstance(key, str) or c.execute("SELECT 1 FROM tags WHERE key=?", (key,)).fetchone() is None:
        raise DrawError("invalid_draw", f"{name} must be an existing tag")
    return key


def _people(c: Any, tag: str, exclude_tag: str | None, exclude_previous: bool) -> tuple[list[str], int]:
    """Ids of the participants in a fixed order, and how many people with the tag are left out."""
    rows = c.execute(
        "SELECT c.igsid, "
        " EXISTS(SELECT 1 FROM contact_tags x WHERE x.contact_id=c.igsid AND x.tag_key=:without) "
        " OR (:previous AND EXISTS(SELECT 1 FROM draw_entries e JOIN draws d ON d.id=e.draw_id "
        "     WHERE e.contact_id=c.igsid AND e.place IS NOT NULL AND d.tag_key=:tag)) "
        "FROM contact_tags t JOIN contacts c ON c.igsid=t.contact_id "
        "WHERE t.tag_key=:tag AND c.deleted_at IS NULL ORDER BY c.igsid",
        {"tag": tag, "without": exclude_tag, "previous": exclude_previous},
    ).fetchall()
    ids = [row[0] for row in rows if not row[1]]
    return ids, len(rows) - len(ids)


def preview(store: Store, tag: str, *, exclude_tag: str | None = None, exclude_previous: bool = True) -> dict[str, int]:
    with store.tx() as c:
        _check_tag(c, tag, "tag")
        if exclude_tag is not None:
            _check_tag(c, exclude_tag, "exclude_tag")
        ids, excluded = _people(c, tag, exclude_tag, exclude_previous)
        visitors = {row[0] for row in c.execute("SELECT visitor FROM web_sessions")}
    return {"participants": len(ids), "excluded": excluded, "web_visitors": sum(igsid in visitors for igsid in ids)}


def _list_hash(ids: list[str]) -> str:
    # the salt is thrown away: nobody can test afterwards whether a known id was on the list
    return hashlib.sha256(secrets.token_bytes(32) + "\n".join(ids).encode("ascii")).hexdigest()


def draw(store: Store, tag: str, count: int, exclude_tag: str | None = None, exclude_previous: bool = True,
         title: str | None = None, *, now: float, request_id: str | None = None) -> dict[str, Any]:
    """Choose ``count`` winners. The same ``request_id`` answers with the draw it has already made."""
    if type(count) is not int or not 1 <= count <= MAX_WINNERS:
        raise DrawError("invalid_draw", f"count must be a whole number from 1 to {MAX_WINNERS}")
    if type(exclude_previous) is not bool:
        raise DrawError("invalid_draw", "exclude_previous must be true or false")
    if title is not None:
        if not isinstance(title, str) or len(title.strip()) > MAX_TITLE:
            raise DrawError("invalid_draw", f"title must be a string of at most {MAX_TITLE} characters")
        title = title.strip() or None
    fingerprint = hashlib.sha256(
        json.dumps([tag, count, exclude_tag, exclude_previous, title]).encode("ascii")).hexdigest()
    with store.tx() as c:
        if request_id is not None:
            previous = c.execute("SELECT id, fingerprint FROM draws WHERE request_id=?", (request_id,)).fetchone()
            if previous is not None:
                if previous[1] != fingerprint:
                    raise DrawError("conflict", "Idempotency-Key already belongs to a different request")
                return _load(c, previous[0], now)
        _check_tag(c, tag, "tag")
        if exclude_tag is not None:
            _check_tag(c, exclude_tag, "exclude_tag")
        ids, excluded = _people(c, tag, exclude_tag, exclude_previous)
        if len(ids) < count:
            raise DrawError("not_enough_participants", f"Only {len(ids)} people take part",
                            [{"path": "/count", "message": str(len(ids))}])
        winners = _random.sample(ids, count)
        draw_id = c.execute(
            "INSERT INTO draws (tag_key, title, created_at, winners_wanted, participants, excluded, list_hash, "
            "exclude_tag, exclude_previous, request_id, fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (tag, title, now, count, len(ids), excluded, _list_hash(ids), exclude_tag, int(exclude_previous),
             request_id, fingerprint),
        ).lastrowid
        places = {igsid: place for place, igsid in enumerate(winners, 1)}
        c.executemany("INSERT INTO draw_entries (draw_id, contact_id, place) VALUES (?,?,?)",
                      [(draw_id, igsid, places.get(igsid)) for igsid in ids])
        return _load(c, draw_id, now)


def _shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0], "tag": row[1], "title": row[2], "created_at": row[3], "winners_wanted": row[4],
        "participants": row[5], "excluded": row[6], "list_hash": row[7], "exclude_tag": row[8],
        "exclude_previous": bool(row[9]),
    }


def _load(c: Any, draw_id: int, now: float) -> dict[str, Any]:
    row = c.execute(f"SELECT {_COLUMNS} FROM draws WHERE id=?", (draw_id,)).fetchone()
    if row is None:
        raise DrawError("not_found", "draw not found")
    # visitors of the chat on a site: every browser is one, so the same person may be there many times
    web_visitors = c.execute("SELECT COUNT(*) FROM draw_entries e JOIN web_sessions s ON s.visitor=e.contact_id "
                             "WHERE e.draw_id=?", (draw_id,)).fetchone()[0]
    window = dm_window(c)
    winners = []
    for place, igsid, username, first_name, last_action, optin, stopped in c.execute(
        "SELECT e.place, c.igsid, c.username, c.first_name, c.last_user_action_at, o.optin, c.bot_stopped_at FROM draw_entries e "
        "LEFT JOIN contacts c ON c.igsid=e.contact_id AND c.deleted_at IS NULL "
        "LEFT JOIN contact_optins o ON o.contact_id=c.igsid "
        "WHERE e.draw_id=? AND e.place IS NOT NULL ORDER BY e.place", (draw_id,),
    ):
        winners.append({
            "place": place, "id": igsid, "username": username, "first_name": first_name,
            "opted_out": optin == "out",
            "window_open": bool(last_action) and stopped is None and now - last_action < window,
        })
    return {**_shape(row), "web_visitors": web_visitors, "winners": winners}


def get_draw(store: Store, draw_id: int, *, now: float) -> dict[str, Any]:
    with store.tx() as c:
        return _load(c, draw_id, now)


def list_draws(store: Store, *, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    with store.tx() as c:
        rows = c.execute(f"SELECT {_COLUMNS} FROM draws ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
        return [_shape(row) for row in rows], c.execute("SELECT COUNT(*) FROM draws").fetchone()[0]
