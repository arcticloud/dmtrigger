"""Transactional delivery and completion of sequence steps.

``process_step`` runs when a subscription's local ``sequence_step`` job is due:
it checks the live subscription, sequence definition, contact consent, thread
takeover pause and the 24 h messaging window, then queues one ordinary
``send_dm`` job and its linked inbox message. ``complete_step`` applies a
terminal send result: only a definitive ``done`` advances the subscription,
queues the next delayed local step or marks the subscription ``done``. Any
other result ends the subscription as ``failed`` with one of ``REASONS``:
nothing is sent again and the sequence can be edited. ``settle_job`` and
``close_stuck`` are how the queue and a restart get there.

These functions run on the caller's connection and never begin, commit or roll
back a transaction; they never touch the network. A paused local step returns
a distinct ``deferred`` outcome without any write. Replays never duplicate a
send job or its linked outbound message, and a cancelled subscription is never
resurrected by a stale or replayed completion.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any

from . import contacts, delivery, mailings
from .delivery import EnqueueConflict
from .booking import context as booking_context, mentioned
from .runtime import render_for_contact
from .window import dm_window
from .sequences import SequenceError

_JOB_KEY = re.compile(r"sequence:(\d{1,19}):(step|send):(\d{1,19})")
_MAX_SQLITE_INT = (1 << 63) - 1
_TERMINAL_STATUSES = frozenset(("done", "failed", "unconfirmed", "cancelled", "expired"))

REASONS = (
    "window_closed",         # 24 hours since the person's last message were over
    "rejected",              # Meta refused the message
    "unconfirmed",           # Meta did not say whether the message arrived
    "not_connected",         # Meta no longer accepted the access token
    "opted_out",             # the person wrote STOP, was deleted or never agreed where that is needed
    "sequence_off",          # the sequence was turned off or deleted
    mailings.CODE,           # the messenger does not allow mailings, or no longer
    "not_sent",              # anything else, for example the retries ran out
)
_STATUS_REASONS = {"unconfirmed": "unconfirmed", "expired": "window_closed"}
_OUTCOME_REASONS = {"permanent": "rejected", "thread_refused": "rejected", "token": "not_connected"}

_SUBSCRIPTION_COLUMNS = "id, sequence_key, contact_id, state, next_step, next_due_at"


def _check_subscription_id(subscription_id: object) -> int:
    if (
        type(subscription_id) is not int
        or not 1 <= subscription_id <= _MAX_SQLITE_INT
    ):
        raise SequenceError(
            "invalid_sequence", "subscription_id must be a positive 64-bit integer"
        )
    return subscription_id


def _check_position(position: object) -> int:
    if (
        type(position) is not int
        or not 0 <= position <= _MAX_SQLITE_INT
    ):
        raise SequenceError(
            "invalid_sequence", "position must be a nonnegative 64-bit integer"
        )
    return position


def _check_now(now: object) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise SequenceError("invalid_sequence", "now must be a finite number")
    try:
        value = float(now)
    except (OverflowError, ValueError):
        raise SequenceError("invalid_sequence", "now must be a finite number") from None
    if not math.isfinite(value):
        raise SequenceError("invalid_sequence", "now must be a finite number")
    return value


def _check_status(status: object) -> str:
    if not isinstance(status, str) or status not in _TERMINAL_STATUSES:
        raise SequenceError(
            "invalid_sequence",
            "status must be done, failed, unconfirmed, cancelled or expired",
        )
    return status


def _load_subscription(c: sqlite3.Connection, subscription_id: int) -> sqlite3.Row:
    row = c.execute(
        f"SELECT {_SUBSCRIPTION_COLUMNS} FROM sequence_subscriptions WHERE id = ?",
        (subscription_id,),
    ).fetchone()
    if row is None:
        raise SequenceError("not_found", "subscription not found")
    return row


def _check_subscription_position(row: sqlite3.Row, position: int) -> None:
    if row[3] == "cancelled":
        raise SequenceError("conflict", "subscription is cancelled")
    if row[3] != "active":
        raise SequenceError("conflict", "subscription is not active")
    next_step = row[4]
    if position < next_step:
        raise SequenceError("conflict", "step position is stale")
    if position > next_step:
        raise SequenceError("conflict", "wrong step position")


def check_send(c: sqlite3.Connection, job: sqlite3.Row, params: dict) -> None:
    """Recheck the subscription before a send or retry, including explicit unsubscribe."""
    subscription_id = _check_subscription_id(params.get("subscription_id"))
    position = _check_position(params.get("position"))
    subscription = _load_subscription(c, subscription_id)
    _check_subscription_position(subscription, position)
    if (subscription[2] != job["contact_id"]
            or job["dedupe_key"] != f"sequence:{subscription_id}:send:{position}"):
        raise SequenceError("conflict", "sequence job does not match subscription")
    _check_contact(c, subscription[2])
    text, buttons = _load_step(c, subscription, position)
    if params.get("template", params.get("text")) != text or params.get("buttons") != buttons:
        raise SequenceError("conflict", "sequence job does not match step")


def _load_step(
    c: sqlite3.Connection, subscription: sqlite3.Row, position: int
) -> tuple[str, list[dict[str, Any]]]:
    sequence_key = subscription[1]
    sequence = c.execute(
        "SELECT active FROM sequences WHERE key = ?", (sequence_key,)
    ).fetchone()
    if sequence is None:
        raise SequenceError("not_found", "sequence not found")
    if not sequence[0]:
        raise SequenceError("conflict", "sequence is inactive")
    step = c.execute(
        "SELECT spec FROM sequence_steps WHERE sequence_key = ? AND position = ?",
        (sequence_key, position),
    ).fetchone()
    if step is None:
        raise SequenceError("conflict", "sequence step not found")
    try:
        stored = json.loads(step[0])
        if not isinstance(stored, dict):
            raise ValueError("bad step")
        text = stored["text"]
        raw_buttons = stored.get("buttons", [])
        if not isinstance(text, str) or not text.strip() or not isinstance(raw_buttons, list):
            raise ValueError("bad step")
        buttons = []
        for button in raw_buttons:
            if not isinstance(button, dict):
                raise ValueError("bad button")
            url = button["url"]
            title = button["title"]
            if not isinstance(url, str) or not isinstance(title, str):
                raise ValueError("bad button")
            buttons.append({"type": "web_url", "url": url, "title": title})
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        raise SequenceError("conflict", "sequence step is malformed") from None
    return text, buttons


def _check_contact(c: sqlite3.Connection, contact_id: str) -> None:
    contact = contacts._load_from_conn(c, contact_id)
    if contact is None:
        raise SequenceError("not_found", "contact not found")
    if contacts.opted_out(c, contact_id):
        raise SequenceError("conflict", "contact has opted out")
    if mailings.consent_missing(c, contact_id):
        raise SequenceError("conflict", "contact has not agreed to mailings")


def render_text(c: sqlite3.Connection, contact_id: str, template: str, *, now: float,
                booking: dict | None = None) -> str:
    """Fill in the variables of a message for one live contact. ``booking``: the message is about this one."""
    if "{{" not in template:
        return template
    if mentioned(template):
        booking = {**booking_context(c, contact_id, now=now, text=template), **(booking or {})}
    return render_for_contact(template, contacts._load_from_conn(c, contact_id) or {}, contact_id, now=now,
                              booking=booking)


def _thread_paused(c: sqlite3.Connection, contact_id: str, now: float) -> bool:
    row = c.execute(
        "SELECT automation_paused_until, automation_paused_forever "
        "FROM threads WHERE contact_id = ?",
        (contact_id,),
    ).fetchone()
    if row is None:
        return False
    if bool(row[1]):
        return True
    until = row[0]
    if until is None:
        return False
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        return True
    try:
        until_value = float(until)
    except (OverflowError, ValueError):
        return True
    if not math.isfinite(until_value):
        return True
    return now < until_value


def _window_deadline(c: sqlite3.Connection, contact_id: str, now: float) -> float:
    row = c.execute(
        "SELECT last_user_action_at FROM contacts WHERE igsid = ?", (contact_id,)
    ).fetchone()
    last_action = row[0] if row is not None else None
    if isinstance(last_action, bool) or not isinstance(last_action, (int, float)):
        raise SequenceError("conflict", "messaging window is closed")
    try:
        last_value = float(last_action)
    except (OverflowError, ValueError):
        raise SequenceError("conflict", "messaging window is closed") from None
    if (
        not math.isfinite(last_value)
        or last_value == 0.0
        or now - last_value >= dm_window(c)
    ):
        raise SequenceError("conflict", "messaging window is closed")
    return last_value + dm_window(c)


def _ensure_thread(c: sqlite3.Connection, contact_id: str, *, now: float) -> int:
    """Return the contact's thread id, creating an open thread when absent."""
    row = c.execute(
        "SELECT id FROM threads WHERE contact_id = ?", (contact_id,)
    ).fetchone()
    if row is not None:
        return int(row[0])
    cur = c.execute(
        "INSERT INTO threads (contact_id, status, assignee, automation_paused_until, "
        "automation_paused_forever, created_at, updated_at) "
        "VALUES (?, 'open', NULL, NULL, 0, ?, ?)",
        (contact_id, now, now),
    )
    return int(cur.lastrowid)


def _linked_message(
    c: sqlite3.Connection,
    *,
    contact_id: str,
    job_id: int,
    text: str,
    now: float,
) -> int:
    """Return the outbound inbox message linked to ``job_id``, creating it once. Its author is the one of the job."""
    existing = c.execute(
        "SELECT id FROM messages WHERE job_id = ?", (job_id,)
    ).fetchone()
    if existing is not None:
        return int(existing[0])
    thread_id = _ensure_thread(c, contact_id, now=now)
    cur = c.execute(
        "INSERT INTO messages (thread_id, direction, author_type, payload, "
        "external_id, job_id, text, status, created_at) "
        "VALUES (?, 'out', COALESCE((SELECT json_extract(params, '$.author_type') FROM jobs WHERE id = ?), "
        "'automation'), '{}', NULL, ?, ?, 'queued', ?)",
        (thread_id, job_id, job_id, text, now),
    )
    message_id = int(cur.lastrowid)
    c.execute(
        "UPDATE threads SET updated_at = CASE WHEN updated_at < ? THEN ? ELSE updated_at END "
        "WHERE id = ?",
        (now, now, thread_id),
    )
    return message_id


def process_step(
    c: sqlite3.Connection,
    *,
    subscription_id: int,
    position: int,
    now: float,
) -> dict[str, Any]:
    """Queue the ordinary DM for one due sequence step in the caller's transaction.

    Returns ``{"outcome": "deferred", ...}`` without writing when human takeover
    has paused the contact's thread. Otherwise validates the active subscription,
    current position, active sequence, live consented contact and open 24 h
    window, then enqueues one ``send_dm`` job and one linked outbound inbox
    message. Replaying the call reuses both rows.
    """
    subscription_id = _check_subscription_id(subscription_id)
    position = _check_position(position)
    current = _check_now(now)

    subscription = _load_subscription(c, subscription_id)
    _check_subscription_position(subscription, position)
    contact_id = subscription[2]

    text, buttons = _load_step(c, subscription, position)
    _check_contact(c, contact_id)

    if _thread_paused(c, contact_id, current):
        return {
            "outcome": "deferred",
            "reason": "paused",
            "subscription_id": subscription_id,
            "position": position,
            "job_id": None,
            "message_id": None,
            "deadline_at": None,
        }

    deadline_at = _window_deadline(c, contact_id, current)
    template, text = text, render_text(c, contact_id, text, now=current)
    params = {
        "text": text,
        **({"template": template} if text != template else {}),
        "buttons": buttons,
        "author_type": "automation",
        "subscription_id": subscription_id,
        "position": position,
    }
    dedupe_key = f"sequence:{subscription_id}:send:{position}"
    try:
        job_id = delivery.enqueue(
            c,
            "send_dm",
            contact_id=contact_id,
            dedupe_key=dedupe_key,
            due_at=current,
            now=current,
            params=params,
            deadline_at=deadline_at,
        )
    except EnqueueConflict:
        raise SequenceError(
            "conflict", "sequence send conflicts with existing work"
        ) from None
    except delivery.EnqueueError:
        raise SequenceError(
            "conflict", "sequence send could not be queued"
        ) from None

    message_id = _linked_message(
        c,
        contact_id=contact_id,
        job_id=job_id,
        text=text,
        now=current,
    )
    return {
        "outcome": "queued",
        "subscription_id": subscription_id,
        "position": position,
        "job_id": job_id,
        "message_id": message_id,
        "deadline_at": deadline_at,
    }


def complete_step(
    c: sqlite3.Connection,
    *,
    subscription_id: int,
    position: int,
    status: str,
    now: float,
    reason: str = "not_sent",
) -> dict[str, Any]:
    """Apply a terminal send result to a subscription in the caller's transaction.

    Only ``status="done"`` (definitive delivery) advances the subscription: it
    queues exactly one next ``sequence_step`` job at completion time plus the
    next step's ``delay_s``, or marks the subscription ``done`` and clears its
    due time after the last step. ``failed``, ``expired``, ``unconfirmed`` and
    ``cancelled`` end the subscription as ``failed`` with ``reason``. Stale, wrong-position, inactive and cancelled
    subscriptions are rejected without writes, preserving cancellation on replay.
    """
    subscription_id = _check_subscription_id(subscription_id)
    position = _check_position(position)
    status = _check_status(status)
    current = _check_now(now)

    subscription = _load_subscription(c, subscription_id)
    _check_subscription_position(subscription, position)
    contact_id = subscription[2]

    if status != "done":
        c.execute(
            "UPDATE sequence_subscriptions SET state = 'failed', reason = ?, next_due_at = NULL "
            "WHERE id = ?",
            (reason, subscription_id),
        )
        return {
            "outcome": "stopped",
            "subscription_id": subscription_id,
            "position": position,
            "state": "failed",
            "reason": reason,
            "next_step": position,
            "next_due_at": None,
            "job_id": None,
        }

    # A definitive delivery may only continue a live, active sequence and consent.
    sequence = c.execute(
        "SELECT active FROM sequences WHERE key = ?", (subscription[1],)
    ).fetchone()
    if sequence is None:
        raise SequenceError("not_found", "sequence not found")
    if not sequence[0]:
        raise SequenceError("conflict", "sequence is inactive")
    _check_contact(c, contact_id)

    next_position = position + 1
    next_step = c.execute(
        "SELECT delay_s FROM sequence_steps WHERE sequence_key = ? AND position = ?",
        (subscription[1], next_position),
    ).fetchone()
    if next_step is not None:
        due_at = current + float(next_step[0])
        try:
            next_job_id = delivery.enqueue(
                c,
                "sequence_step",
                contact_id=contact_id,
                dedupe_key=f"sequence:{subscription_id}:step:{next_position}",
                due_at=due_at,
                now=current,
                params={
                    "subscription_id": subscription_id,
                    "position": next_position,
                },
            )
        except EnqueueConflict:
            raise SequenceError(
                "conflict", "next sequence step conflicts with existing work"
            ) from None
        except delivery.EnqueueError:
            raise SequenceError(
                "conflict", "next sequence step could not be queued"
            ) from None
        c.execute(
            "UPDATE sequence_subscriptions SET next_step = ?, next_due_at = ? WHERE id = ?",
            (next_position, due_at, subscription_id),
        )
        return {
            "outcome": "advanced",
            "subscription_id": subscription_id,
            "position": position,
            "state": "active",
            "next_step": next_position,
            "next_due_at": due_at,
            "job_id": next_job_id,
        }

    changed = c.execute(
        "UPDATE sequence_subscriptions SET state = 'done', next_step = ?, next_due_at = NULL "
        "WHERE id = ? AND state = 'active' AND next_step = ?",
        (next_position, subscription_id, position),
    )
    if changed.rowcount != 1:
        raise SequenceError("conflict", "subscription changed")
    return {
        "outcome": "done",
        "subscription_id": subscription_id,
        "position": position,
        "state": "done",
        "next_step": next_position,
        "next_due_at": None,
        "job_id": None,
    }


def _failure_reason(c: sqlite3.Connection, subscription: sqlite3.Row, job: Any, now: float) -> str:
    """Name why the job of the current step did not lead to the next one."""
    if job is not None:
        if job["status"] in _STATUS_REASONS:
            return _STATUS_REASONS[job["status"]]
        if job["result"] == mailings.CODE:
            return mailings.CODE
        try:
            outcome = json.loads(job["result"])["outcome"]
        except (KeyError, TypeError, ValueError):
            outcome = None
        if outcome in _OUTCOME_REASONS:
            return _OUTCOME_REASONS[outcome]
    try:
        _check_contact(c, subscription[2])
    except SequenceError:
        return "opted_out"
    sequence = c.execute(
        "SELECT 1 FROM sequences WHERE key = ? AND active <> 0", (subscription[1],)
    ).fetchone()
    if sequence is None:
        return "sequence_off"
    try:
        _window_deadline(c, subscription[2], now)
    except SequenceError:
        return "window_closed"
    return "not_sent"


def settle_job(c: sqlite3.Connection, job_id: int) -> None:
    """End the subscription whose current step can no longer be sent by this finished job.

    A no-op for every other job, for work the queue still holds and for a
    subscription that has moved on or was cancelled.
    """
    job = c.execute(
        "SELECT dedupe_key, status, result, updated_at FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    match = _JOB_KEY.fullmatch(job["dedupe_key"] or "") if job is not None else None
    if match is None or job["status"] not in _TERMINAL_STATUSES:
        return
    if match[2] == "step" and job["status"] == "done":
        return                                       # its send job carries on
    subscription = c.execute(
        f"SELECT {_SUBSCRIPTION_COLUMNS} FROM sequence_subscriptions "
        "WHERE id = ? AND state = 'active' AND next_step = ?", (int(match[1]), int(match[3])),
    ).fetchone()
    if subscription is not None:
        _end(c, subscription, job, float(job["updated_at"]))


def _end(c: sqlite3.Connection, subscription: sqlite3.Row, job: Any, now: float) -> None:
    complete_step(c, subscription_id=subscription[0], position=subscription[4], status="failed", now=now,
                  reason=_failure_reason(c, subscription, job, now))


def close_stuck(c: sqlite3.Connection, *, now: float) -> int:
    """End active subscriptions that no queued job will ever continue; returns how many.

    Earlier versions left a subscription active when its step failed for good.
    """
    stuck = c.execute(
        f"SELECT {_SUBSCRIPTION_COLUMNS} FROM sequence_subscriptions s WHERE state = 'active' "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.status IN ('pending', 'sending') AND j.dedupe_key IN "
        "('sequence:' || s.id || ':step:' || s.next_step, 'sequence:' || s.id || ':send:' || s.next_step))"
    ).fetchall()
    for subscription in stuck:
        prefix = f"sequence:{subscription[0]}:"
        job = c.execute(
            "SELECT status, result FROM jobs WHERE dedupe_key IN (?, ?) ORDER BY id DESC LIMIT 1",
            (f"{prefix}step:{subscription[4]}", f"{prefix}send:{subscription[4]}"),
        ).fetchone()
        _end(c, subscription, job, now)
    return len(stuck)


__all__ = ["REASONS", "close_stuck", "complete_step", "process_step", "settle_job"]
