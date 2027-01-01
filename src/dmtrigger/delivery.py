"""Transactional enqueue for the shared product job queue.

`enqueue` takes the caller's SQLite connection and participates in its existing
transaction. It never begins, commits or rolls back a transaction and never
touches the network. Re-delivery of the same dedupe key is idempotent: an
identical intent returns the existing job ID without retiming or requeuing it,
while a different intent raises a stable domain error.
"""
from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

# Explicit queue priorities shared with Worker wiring. Keep this mapping as the
# single source of truth for product job priorities.
KIND_PRIORITY: dict[str, int] = {
    "send_dm": 0,
    "send_private": 2,
    "send_comment": 3,
    "run_step": 5,
    "action_http": 5,
    "sequence_step": 5,
    "broadcast_fanout": 5,
    "owner_alert": 5,
    "meta_request": 5,
    "hide_comment": 6,           # nobody waits for it: after every answer to a person
}

# What a run waits for without any effect on people, so a crash puts it back in the queue.
READ_PRIORITY: dict[str, int] = {"read_follower": 0, "ai_answer": 5}

# A broadcast or sequence DM waits for everything that answers somebody, including the steps that prepare an answer.
CAMPAIGN_PRIORITY = 6
CAMPAIGN_KEYS = ("broadcast:", "sequence:")

# A message a flow sends after a pause this long: nobody sits and waits for it, so what people have just asked for goes
# first. A short pause before the material is a part of the answer.
FOLLOW_UP_AFTER_S = 900
FOLLOW_UP_PRIORITY = 5
# It is not worth much later: after this long in the queue it is dropped.
FOLLOW_UP_WAIT_S = 3600.0
FOLLOW_UP_DROPPED = "follow_up_dropped"

# These account-level jobs may be enqueued without a contact.
ACCOUNT_LEVEL_KINDS = frozenset({"broadcast_fanout", "owner_alert", "meta_request"})

_INT64_MAX = (1 << 63) - 1


class EnqueueError(ValueError):
    """Invalid enqueue request or run/contact association."""


class EnqueueConflict(EnqueueError):
    """A dedupe key already belongs to a different (or legacy) job."""


def _validate_kind(kind: object) -> str:
    if not isinstance(kind, str) or kind not in KIND_PRIORITY and kind not in READ_PRIORITY:
        raise EnqueueError(f"unknown job kind: {kind!r}")
    return kind


def _validate_dedupe_key(dedupe_key: object) -> str:
    if not isinstance(dedupe_key, str) or not dedupe_key.strip():
        raise EnqueueError("dedupe_key must be a nonempty string")
    return dedupe_key


def _validate_timestamp(name: str, value: object, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EnqueueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise EnqueueError(f"{name} must be a finite number") from None
    if not math.isfinite(number):
        raise EnqueueError(f"{name} must be a finite number")
    return number


def _check_json_keys(value: object, seen: set[int]) -> None:
    """Reject non-string object keys before json.dumps would coerce them."""
    if not isinstance(value, (dict, list, tuple)):
        return
    ident = id(value)
    if ident in seen:
        # Let json.dumps report the circular reference consistently.
        return
    seen.add(ident)
    try:
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise EnqueueError("params object keys must be strings")
                _check_json_keys(item, seen)
        else:
            for item in value:
                _check_json_keys(item, seen)
    finally:
        seen.remove(ident)


def _canonical_params(params: object) -> str:
    if not isinstance(params, dict):
        raise EnqueueError("params must be an object")
    try:
        _check_json_keys(params, set())
        text = json.dumps(
            params,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        # Stored SQLite TEXT must be valid UTF-8.
        text.encode("utf-8")
    except EnqueueError:
        raise
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeEncodeError):
        raise EnqueueError("params must be canonical JSON") from None
    return text


def _validate_contact(c: sqlite3.Connection, kind: str, contact_id: object) -> str | None:
    if contact_id is None:
        if kind not in ACCOUNT_LEVEL_KINDS:
            raise EnqueueError(f"contact_id is required for kind {kind!r}")
        return None
    if not isinstance(contact_id, str) or not contact_id.strip():
        raise EnqueueError("contact_id must be a nonempty string")
    row = c.execute("SELECT 1 FROM contacts WHERE igsid = ?", (contact_id,)).fetchone()
    if row is None:
        raise EnqueueError(f"unknown contact_id: {contact_id!r}")
    return contact_id


def _validate_run(
    c: sqlite3.Connection,
    run_id: object,
    contact_id: str | None,
) -> int | None:
    if run_id is None:
        return None
    if (isinstance(run_id, bool) or not isinstance(run_id, int)
            or run_id <= 0 or run_id > _INT64_MAX):
        raise EnqueueError("run_id must be a positive integer")
    row = c.execute("SELECT contact_id FROM flow_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise EnqueueError(f"unknown run_id: {run_id}")
    if row[0] != contact_id:
        raise EnqueueError("run_id belongs to a different contact")
    return run_id


def _same_intent(
    row: sqlite3.Row | tuple[Any, ...],
    *,
    kind: str,
    contact_id: str | None,
    run_id: int | None,
    params: str,
) -> bool:
    # row columns: id, flow_id, kind, contact_id, run_id, params
    return (
        row[1] is None
        and row[2] == kind
        and row[3] == contact_id
        and row[4] == run_id
        and row[5] == params
    )


def is_follow_up(c: sqlite3.Connection, run_id: int | None, contact_id: str | None, now: float) -> bool:
    """The run went on after a long pause, and the person has done nothing since the pause began."""
    return run_id is not None and c.execute(
        "SELECT 1 FROM jobs WHERE run_id=? AND kind='run_step' AND status<>'cancelled' AND due_at<=? "
        "AND due_at-created_at>=? "
        "AND created_at>=COALESCE((SELECT last_user_action_at FROM contacts WHERE igsid=?), 0) LIMIT 1",
        (run_id, now, FOLLOW_UP_AFTER_S, contact_id)).fetchone() is not None


def enqueue(
    c: sqlite3.Connection,
    kind: str,
    *,
    contact_id: str | None,
    dedupe_key: str,
    due_at: float,
    now: float,
    params: dict,
    run_id: int | None = None,
    deadline_at: float | None = None,
) -> int:
    """Insert a pending job in the caller's transaction or return the replay ID.

    Existing intents are compared on kind, contact, run and canonical params;
    scheduling timestamps are ignored on replay and the stored row is never
    updated, retimed or requeued. A legacy row (non-NULL flow_id) or any
    field mismatch under the same dedupe key raises EnqueueConflict.
    """
    kind = _validate_kind(kind)
    dedupe_key = _validate_dedupe_key(dedupe_key)
    due_at = _validate_timestamp("due_at", due_at)
    now = _validate_timestamp("now", now)
    deadline_at = _validate_timestamp("deadline_at", deadline_at, optional=True)
    params_text = _canonical_params(params)
    contact_id = _validate_contact(c, kind, contact_id)
    run_id = _validate_run(c, run_id, contact_id)

    if kind == "send_dm" and dedupe_key.startswith(CAMPAIGN_KEYS):
        priority = CAMPAIGN_PRIORITY
    elif kind == "send_dm" and is_follow_up(c, run_id, contact_id, now):
        priority = FOLLOW_UP_PRIORITY
    else:
        priority = KIND_PRIORITY[kind] if kind in KIND_PRIORITY else READ_PRIORITY[kind]
    insert = c.execute(
        "INSERT INTO jobs ("
        "flow_id, run_id, contact_id, kind, due_at, deadline_at, status, attempts,"
        " dedupe_key, priority, params, result, created_at, updated_at"
        ") VALUES (NULL, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, NULL, ?, ?)"
        " ON CONFLICT(dedupe_key) DO NOTHING",
        (
            run_id,
            contact_id,
            kind,
            due_at,
            deadline_at,
            dedupe_key,
            priority,
            params_text,
            now,
            now,
        ),
    )
    if insert.rowcount == 1:
        return int(insert.lastrowid)

    existing = c.execute(
        "SELECT id, flow_id, kind, contact_id, run_id, params"
        " FROM jobs WHERE dedupe_key = ?",
        (dedupe_key,),
    ).fetchone()
    if existing is None:
        raise EnqueueError("could not enqueue job")
    if not _same_intent(
        existing,
        kind=kind,
        contact_id=contact_id,
        run_id=run_id,
        params=params_text,
    ):
        raise EnqueueConflict(
            f"dedupe key {dedupe_key!r} belongs to a different job"
        )
    return int(existing[0])


__all__ = [
    "ACCOUNT_LEVEL_KINDS",
    "FOLLOW_UP_DROPPED",
    "FOLLOW_UP_PRIORITY",
    "KIND_PRIORITY",
    "READ_PRIORITY",
    "EnqueueConflict",
    "EnqueueError",
    "enqueue",
]
