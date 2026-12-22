"""Comment triggers that wait for the next post (`match.next_media`).

A published version is never rewritten, so the post lives in `trigger_media`, one row per flow and trigger: `since` is
the publication that began the wait, `media_id` the post once it is out. A bound row is never moved.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from typing import Any

from .store import Store
from .triggers import matches_trigger


def on_publish(c: sqlite3.Connection, flow_id: str, spec: dict[str, Any], *, live: bool, now: float) -> None:
    """Begin the wait of new triggers. ``live``: the flow was running until now, so a wait in progress goes on;
    after a stop it begins again, because a post published in between is not the next one."""
    ids = [trigger["id"] for trigger in spec["triggers"] if (trigger.get("match") or {}).get("next_media")]
    c.execute(f"DELETE FROM trigger_media WHERE flow_id=? AND trigger_id NOT IN ({','.join('?' * len(ids))})",
              (flow_id, *ids))
    c.executemany("INSERT INTO trigger_media (flow_id, trigger_id, since) VALUES (?, ?, ?) "
                  "ON CONFLICT(flow_id, trigger_id) DO UPDATE SET since=excluded.since WHERE media_id IS NULL AND ?",
                  [(flow_id, trigger_id, now, not live) for trigger_id in ids])


def waiting(db: Store) -> list[sqlite3.Row]:
    return db.q("SELECT t.flow_id, t.trigger_id, t.since FROM trigger_media t JOIN flow_defs d ON d.id=t.flow_id "
                "WHERE t.media_id IS NULL AND d.active_version IS NOT NULL AND d.deleted_at IS NULL")


def wanted(db: Store, event: dict[str, Any], *, skew: float | None) -> bool:
    """Whether a trigger that still waits would take this comment if its post were the next one. Without ``skew``
    nobody can say yet if the comment is older than the publication."""
    for row in db.q("SELECT t.trigger_id, t.since, v.spec FROM trigger_media t JOIN flow_defs d ON d.id=t.flow_id "
                    "JOIN flow_versions v ON v.flow_id=d.id AND v.version=d.active_version "
                    "WHERE t.media_id IS NULL AND d.deleted_at IS NULL"):
        if (skew is None or event["at"] >= counts_from(row["since"], skew)) and any(
                trigger["id"] == row["trigger_id"] and matches_trigger(trigger, event, next_media=event["media_id"])
                for trigger in json.loads(row["spec"])["triggers"]):
            return True
    return False


def is_later(at: float, since: float) -> bool:
    """Meta gives whole seconds, so a post of the same second counts as published after the flow."""
    return at >= math.floor(since)


def counts_from(since: float, skew: float) -> float:
    """The publication by Meta's clock, or by ours when that is earlier: a comment can carry either (flow.on_comment)."""
    return math.floor(since - max(skew, 0))


def connection(db: Store, graph: Any) -> tuple:
    """Names the account whose posts and comments are read. It differs after a disconnect, an erasure and the login of
    another account, but not after a renewal of the token: a comment that arrives just then must not be lost."""
    marker = db.q1("SELECT MAX(id) FROM events WHERE type='account_changed'")
    return graph.ig, marker[0]


def bind(db: Store, rows: list[sqlite3.Row], posts: list[tuple[str, float]], *, now: float, skew: float = 0,
         valid: Callable[[], bool] = lambda: True) -> bool:
    """Give each waiting trigger the earliest later post. ``posts``: id and time by our clock, newest first.

    Reading them took a while, so everything is looked at again here: ``valid`` is false when they belong to an account
    that is no longer connected, and the owner may have stopped the flow or published it anew."""
    found = []
    for row in rows:
        later = [(at, -place, media_id) for place, (media_id, at) in enumerate(posts) if is_later(at, row["since"])]
        if later:
            found.append((min(later)[2], now, counts_from(row["since"], skew),
                          row["flow_id"], row["trigger_id"], row["since"]))
    with db.tx() as c:
        if not valid():
            return False
        c.executemany("UPDATE trigger_media SET media_id=?, bound_at=?, counts_from=? WHERE flow_id=? AND trigger_id=? "
                      "AND since=? AND media_id IS NULL AND EXISTS (SELECT 1 FROM flow_defs d WHERE d.id=flow_id "
                      "AND d.active_version IS NOT NULL AND d.deleted_at IS NULL)", found)
    return True


def bound(c: sqlite3.Connection, flow_id: str, trigger_id: str, at: float) -> str | None:
    """The post of a trigger, for a comment written at that moment."""
    row = c.execute("SELECT media_id FROM trigger_media WHERE flow_id=? AND trigger_id=? AND counts_from<=?",
                    (flow_id, trigger_id, at)).fetchone()
    return row[0] if row else None


def states(c: sqlite3.Connection, flow_id: str) -> list[dict[str, Any]]:
    """For the API: what each trigger of a published flow waits for or is bound to."""
    return [dict(row) for row in c.execute("SELECT trigger_id, since, media_id, bound_at FROM trigger_media "
                                           "WHERE flow_id=? ORDER BY trigger_id", (flow_id,))]
