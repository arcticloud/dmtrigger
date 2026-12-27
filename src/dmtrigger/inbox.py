"""Inbox threads, inbound transcript, internal notes and human takeover.

Connection-taking helpers (`ensure_thread`, `record_inbound`, `is_paused`,
`set_pause`, `resume_elapsed`) participate in the caller's write transaction and
never start or commit one. Public reads that check thread existence and load
contents do so inside one Store transaction. Returned dicts use the OpenAPI
`Thread`, `Message`, and `Note` field names.
"""
from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from collections.abc import Mapping
from typing import Any

from .contact_attributes import _check_page
from .contacts import ContactError, _check_id, has_stopped_bot, opted_out
from .delivery import EnqueueConflict, enqueue
from .segments import validate_filters
from .store import Store
from .window import STATE_KEY as WINDOW_KEY, dm_window

_STATUSES = frozenset(("open", "closed", "snoozed"))
_PATCH_KEYS = frozenset(("status", "assignee"))
_ASSIGNEE_CAP = 120
_EXTERNAL_ID_CAP = 255
_MESSAGE_TEXT_CAP = 4096
_NOTE_BODY_CAP = 4096
_REPLY_TEXT_BYTE_CAP = 1000
_REQUEST_ID_CAP = 100
_MAX_SQLITE_INT = (1 << 63) - 1
_BAD_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Zl", "Zp"))
_FREEFORM_ALLOWED_CONTROLS = frozenset(("\n", "\r", "\t"))
_BIDI_CONTROLS = frozenset((
    "\u061c", "\u200e", "\u200f",
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
))

_THREAD_COLUMNS = (
    "id, contact_id, status, assignee, automation_paused_until, "
    "automation_paused_forever, created_at, updated_at"
)
_MESSAGE_SQL = (
    "SELECT m.id, m.thread_id, m.direction, m.author_type, m.status, m.text, m.created_at, "
    "m.payload, j.kind, j.params, m.media FROM messages m LEFT JOIN jobs j ON j.id = m.job_id"
)
_NOTE_COLUMNS = "id, thread_id, body, created_at"
_WINDOW_S = 86400

# The payload of an inbound row says what it is and who took it:
#   {} is a typed DM that nobody took, or one that an AI answer has handed back to a person;
#   {"run_id": N}: a flow run started from it or a waiting question consumed it;
#   {"flow_id": N}: a legacy code word did; {"stop": 1}: it was an opt-out;
#   {"type": "comment", "media_id": ...} or {"type": "press"}: not a DM;
#   {"type": "unsent"}: the person took the message back, and its text is gone.
# A person needs a reply while such an untaken DM is newer (by id) than the last manual reply that was
# not lost, and the person can still be answered (not deleted, no STOP, the bot not switched off). Other automatic messages,
# such as broadcasts and sequences, answer nobody. Expects threads t and contacts c.
_NEEDS_REPLY_SQL = (
    "(c.deleted_at IS NULL AND c.bot_stopped_at IS NULL AND EXISTS (SELECT 1 FROM messages n "
    "WHERE n.thread_id = t.id AND n.direction = 'in' AND n.payload = '{}' AND n.id > COALESCE(("
    "SELECT a.id FROM messages a WHERE a.thread_id = t.id AND a.author_type = 'agent' "
    "AND a.status NOT IN ('failed', 'expired', 'cancelled') ORDER BY a.id DESC LIMIT 1), 0)) "
    "AND NOT EXISTS (SELECT 1 FROM contact_optins o WHERE o.contact_id = c.igsid AND o.optin = 'out'))"
)
_THREAD_LIST_SQL = (
    "SELECT " + ", ".join("t." + name for name in _THREAD_COLUMNS.split(", ")) + ", "
    "c.username, c.first_name, c.last_user_action_at, "
    "CASE WHEN c.deleted_at IS NULL THEN (SELECT json_group_array(tag_key) FROM "
    "(SELECT tag_key FROM contact_tags WHERE contact_id = c.igsid ORDER BY tag_key)) ELSE '[]' END, "
    "m.direction, m.author_type, m.text, m.created_at, m.status, "
    + _NEEDS_REPLY_SQL + ", m.payload, j.kind, j.params, "
    f"(SELECT value FROM account_state WHERE key = '{WINDOW_KEY}'), m.media"
    " FROM threads t JOIN contacts c ON c.igsid = t.contact_id "
    "LEFT JOIN messages m ON m.id = (SELECT MAX(id) FROM messages WHERE thread_id = t.id) "
    "LEFT JOIN jobs j ON j.id = m.job_id"
)


def _check_thread_id(thread_id: object) -> int:
    if type(thread_id) is not int or not 1 <= thread_id <= _MAX_SQLITE_INT:
        raise ContactError("invalid_contact", "thread_id must be a positive 64-bit integer")
    return thread_id


def _check_status(status: object) -> str:
    if not isinstance(status, str) or status not in _STATUSES:
        raise ContactError("invalid_contact", "status must be open, closed or snoozed")
    return status


def _check_text(value: object, *, cap: int, field: str, freeform: bool = False) -> str:
    if not isinstance(value, str):
        raise ContactError("invalid_contact", f"{field} must be a string")
    if len(value) > cap:
        raise ContactError("invalid_contact", f"{field} must be at most {cap} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ContactError("invalid_contact", f"{field} contains invalid Unicode") from None
    if freeform:
        bad = any(
            (unicodedata.category(ch) == "Cc" and ch not in _FREEFORM_ALLOWED_CONTROLS)
            or ch in _BIDI_CONTROLS
            for ch in value
        )
    else:
        bad = any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in value)
    if bad:
        raise ContactError("invalid_contact", f"{field} contains control characters")
    return value


def _check_external_id(external_id: object) -> str:
    value = _check_text(external_id, cap=_EXTERNAL_ID_CAP, field="external_id")
    if not value.strip():
        raise ContactError("invalid_contact", "external_id must be nonblank")
    return value


def _check_reply_text(text: object) -> str:
    value = _check_text(text, cap=_REPLY_TEXT_BYTE_CAP, field="text", freeform=True)
    if not value.strip():
        raise ContactError("invalid_contact", "text must be nonblank")
    if len(value.encode("utf-8")) > _REPLY_TEXT_BYTE_CAP:
        raise ContactError(
            "invalid_contact", "text must be at most 1000 UTF-8 bytes"
        )
    return value


def _check_request_id(request_id: object) -> str:
    value = _check_text(request_id, cap=_REQUEST_ID_CAP, field="request_id")
    if not value.strip():
        raise ContactError("invalid_contact", "request_id must be nonempty")
    return value


def _check_assignee(assignee: object) -> str:
    return _check_text(assignee, cap=_ASSIGNEE_CAP, field="assignee")


def _thread_shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "contact_id": row[1],
        "status": row[2],
        "assignee": row[3],
        "automation_paused_until": row[4],
        "automation_paused_forever": bool(row[5]),
        "created_at": row[6],
        "updated_at": row[7],
    }


def _thread_item_shape(row: Any) -> dict[str, Any]:
    username, first_name, last_action, tags = row[8:12]
    return {
        **_thread_shape(row),
        "contact": {
            "id": row[1],
            "username": username,
            "first_name": first_name,
            "tags": json.loads(tags),
        },
        "last_message": None if row[12] is None else {
            "type": _content(row[18], row[19], row[20])["type"],
            "direction": row[12],
            "author_type": row[13],
            "text": row[14],
            "created_at": row[15],
            "status": row[16],
            **_media_field(row[22]),
        },
        "window_closes_at": last_action + float(row[21] or _WINDOW_S) if last_action else None,
        "needs_reply": bool(row[17]),
    }


def _buttons(raw: list[dict[str, Any]], links: dict[str, str]) -> list[dict[str, str]]:
    """Titles and links only: the payload of a button is a secret of its run.

    ``links``: the original of an address that counts clicks, or the owner would be counted as well.
    """
    return [{"title": b["title"], **({"url": links.get(b["url"], b["url"])} if "url" in b else {})} for b in raw]


def _content(payload: str, kind: str | None, raw_params: str | None) -> dict[str, Any]:
    """What a message is made of: an inbound one says it itself, an outbound one through its job."""
    stored = json.loads(payload)
    if "type" in stored:
        return {key: stored[key] for key in ("type", "media_id") if key in stored}
    try:
        params = json.loads(raw_params or "{}")
    except ValueError:                           # the send of such a job fails, its text is still shown
        params = {}
    links = params.get("links", {})
    if kind == "send_comment":
        return {"type": "comment"}
    if params.get("image"):
        return {"type": "image", "image_url": params["image"]}
    if params.get("cards"):
        return {"type": "cards", "cards": [
            {**card, **({"buttons": _buttons(card["buttons"], links)} if "buttons" in card else {})}
            for card in params["cards"]]}
    content: dict[str, Any] = {"type": "text"}
    if params.get("buttons"):
        content["buttons"] = _buttons(params["buttons"], links)
    if params.get("quick_replies"):
        content["quick_replies"] = [reply["title"] for reply in params["quick_replies"]]
    return content


def _media_field(raw: str | None) -> dict[str, list[str]]:
    return {"media": json.loads(raw)} if raw else {}


def _message_shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "thread_id": row[1],
        "direction": row[2],
        "author_type": row[3],
        "status": row[4],
        "text": row[5],
        "created_at": row[6],
        **_content(row[7], row[8], row[9]),
        **_media_field(row[10]),
    }


def _note_shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "thread_id": row[1],
        "body": row[2],
        "created_at": row[3],
    }


def _require_live_contact(c: Any, igsid: str) -> None:
    row = c.execute("SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)).fetchone()
    if row is None or row[0] is not None:
        raise ContactError("not_found", "contact not found")


def _require_thread(c: Any, thread_id: int) -> Any:
    row = c.execute(
        f"SELECT {_THREAD_COLUMNS} FROM threads WHERE id = ?", (thread_id,)
    ).fetchone()
    if row is None:
        raise ContactError("not_found", "thread not found")
    return row


def _thread_item(c: Any, thread_id: int) -> dict[str, Any]:
    """One thread in the same shape as an item of the list."""
    row = c.execute(f"{_THREAD_LIST_SQL} WHERE t.id = ?", (thread_id,)).fetchone()
    if row is None:
        raise ContactError("not_found", "thread not found")
    return _thread_item_shape(row)


def _touch_thread(c: Any, thread_id: int, *, now: float) -> None:
    c.execute(
        "UPDATE threads SET updated_at = CASE WHEN updated_at < ? THEN ? ELSE updated_at END "
        "WHERE id = ?",
        (now, now, thread_id),
    )


# --------------------------------------------------------------------------- human takeover

_TAKEOVER_KEY = "_takeover"
_LIVE_RUN_STATES = ("running", "waiting", "delayed")
_RESUME_WITH_JOB_STATES = frozenset(("running", "delayed"))


def _check_finite_time(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContactError("invalid_contact", f"{field} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise ContactError("invalid_contact", f"{field} must be a finite number") from None
    if not math.isfinite(number):
        raise ContactError("invalid_contact", f"{field} must be a finite number")
    return number


def _check_stored_due(value: object) -> float | None:
    if value is None:
        return None
    return _check_finite_time(value, "next_due_at")


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _load_run_data(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise ContactError("invalid_contact", "run data must be a JSON object")
    try:
        data = json.loads(raw, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, RecursionError):
        raise ContactError("invalid_contact", "run data must be valid JSON") from None
    if not isinstance(data, dict):
        raise ContactError("invalid_contact", "run data must be a JSON object")
    return data


def _dump_run_data(data: dict[str, Any]) -> str:
    try:
        encoded = json.dumps(
            data,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        encoded.encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeEncodeError):
        raise ContactError("invalid_contact", "run data must be valid canonical JSON") from None
    return encoded


def _write_thread_pause(c: Any, thread_id: int, *, until: float | None,
                        forever: int, now: float) -> None:
    c.execute(
        "UPDATE threads SET automation_paused_until = ?, automation_paused_forever = ?, "
        "updated_at = CASE WHEN updated_at < ? THEN ? ELSE updated_at END WHERE id = ?",
        (until, forever, now, now, thread_id),
    )


def _pause_snapshot(row: Any) -> tuple[int, str, str]:
    run_id = int(row[0])
    state = row[1]
    if state not in _LIVE_RUN_STATES:
        raise ContactError("invalid_contact", "run is not in a live state")
    due = _check_stored_due(row[3])
    data = _load_run_data(row[2])
    if _TAKEOVER_KEY in data:
        raise ContactError("invalid_contact", "live run already contains takeover data")
    data[_TAKEOVER_KEY] = {"state": state, "next_due_at": due}
    return run_id, state, _dump_run_data(data)


def _resume_plan(row: Any) -> tuple[int, str, float | None, str]:
    run_id = int(row[0])
    if row[1] != "paused":
        raise ContactError("invalid_contact", "run is not paused")
    due_column = _check_stored_due(row[3])
    data = _load_run_data(row[2])
    if _TAKEOVER_KEY not in data:
        raise ContactError("invalid_contact", "paused run is missing takeover data")
    snapshot = data[_TAKEOVER_KEY]
    if not isinstance(snapshot, dict):
        raise ContactError("invalid_contact", "takeover data must be an object")
    saved_state = snapshot.get("state")
    if not isinstance(saved_state, str) or saved_state not in _LIVE_RUN_STATES:
        raise ContactError("invalid_contact", "takeover state is invalid")
    if "next_due_at" in snapshot:
        saved_due = _check_stored_due(snapshot["next_due_at"])
        if saved_due != due_column:
            raise ContactError("invalid_contact", "takeover due time does not match the run")
        due = saved_due
    else:
        due = due_column
    restored = {key: value for key, value in data.items() if key != _TAKEOVER_KEY}
    return run_id, saved_state, due, _dump_run_data(restored)


def _resume_plans(c: Any, igsid: str) -> list[tuple[int, str, float | None, str]] | None:
    contact = c.execute(
        "SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)
    ).fetchone()
    if contact is None or contact[0] is not None or opted_out(c, igsid):
        return None
    rows = c.execute(
        "SELECT id, state, data, next_due_at FROM flow_runs "
        "WHERE contact_id = ? AND state = 'paused' ORDER BY id ASC",
        (igsid,),
    ).fetchall()
    return [_resume_plan(row) for row in rows]


def _apply_resume(c: Any, igsid: str, thread_id: int,
                  plans: list[tuple[int, str, float | None, str]] | None,
                  *, now: float) -> None:
    _write_thread_pause(c, thread_id, until=None, forever=0, now=now)
    if plans is None:
        return
    for run_id, saved_state, due, encoded in plans:
        cur = c.execute(
            "UPDATE flow_runs SET state = ?, data = ?, updated_at = ? "
            "WHERE id = ? AND state = 'paused'",
            (saved_state, encoded, now, run_id),
        )
        if cur.rowcount != 1:
            raise ContactError("conflict", "run state changed during resume")
        if saved_state in _RESUME_WITH_JOB_STATES:
            existing = c.execute(
                "SELECT id FROM jobs WHERE run_id = ? AND status IN ('pending', 'sending') "
                "ORDER BY id ASC LIMIT 1",
                (run_id,),
            ).fetchone()
            if existing is not None:
                continue
            max_row = c.execute(
                "SELECT COALESCE(MAX(id), 0) FROM jobs WHERE run_id = ?", (run_id,)
            ).fetchone()
            max_job_id = int(max_row[0]) if max_row is not None else 0
            dedupe_key = f"resume:{run_id}:{max_job_id}"
            due_at = now if due is None or due < now else due
            enqueue(
                c,
                "run_step",
                contact_id=igsid,
                dedupe_key=dedupe_key,
                due_at=due_at,
                now=now,
                params={},
                run_id=run_id,
            )


def is_paused(c: Any, igsid: str, *, now: float) -> bool:
    """Return whether the contact's thread has a live finite or infinite pause."""
    igsid = _check_id(igsid)
    now = _check_finite_time(now, "now")
    row = c.execute(
        "SELECT automation_paused_until, automation_paused_forever "
        "FROM threads WHERE contact_id = ?",
        (igsid,),
    ).fetchone()
    if row is None:
        return False
    if bool(row[1]):
        return True
    if row[0] is None:
        return False
    until = _check_finite_time(row[0], "automation_paused_until")
    return now < until


def set_pause(c: Any, igsid: str, *, paused: bool, until: float | None, now: float) -> None:
    """Pause or resume automation for a live contact without owning the transaction."""
    if type(paused) is not bool:
        raise ContactError("invalid_contact", "paused must be a boolean")
    now_value = _check_finite_time(now, "now")
    if paused:
        if until is None:
            clean_until: float | None = None
            forever = 1
        else:
            clean_until = _check_finite_time(until, "until")
            if clean_until <= now_value:
                raise ContactError("invalid_contact", "until must be greater than now")
            forever = 0
    else:
        if until is not None:
            raise ContactError("invalid_contact", "explicit resume requires until=None")
        clean_until = None
        forever = 0

    igsid = _check_id(igsid)
    _require_live_contact(c, igsid)
    if paused:
        rows = c.execute(
            "SELECT id, state, data, next_due_at FROM flow_runs "
            "WHERE contact_id = ? AND state IN ('running', 'waiting', 'delayed') "
            "ORDER BY id ASC",
            (igsid,),
        ).fetchall()
        snapshots = [_pause_snapshot(row) for row in rows]
        thread_id = ensure_thread(c, igsid, now=now_value)
        _write_thread_pause(
            c, thread_id, until=clean_until, forever=forever, now=now_value
        )
        for run_id, previous_state, encoded in snapshots:
            cur = c.execute(
                "UPDATE flow_runs SET state = 'paused', data = ?, updated_at = ? "
                "WHERE id = ? AND state = ?",
                (encoded, now_value, run_id, previous_state),
            )
            if cur.rowcount != 1:
                raise ContactError("conflict", "run state changed during pause")
        return

    plans = _resume_plans(c, igsid)
    thread_id = ensure_thread(c, igsid, now=now_value)
    _apply_resume(c, igsid, thread_id, plans, now=now_value)


def resume_elapsed(c: Any, *, now: float, limit: int = 100) -> int:
    """Resume up to `limit` finite pauses whose timeout has elapsed."""
    now_value = _check_finite_time(now, "now")
    if type(limit) is not int or not 1 <= limit <= _MAX_SQLITE_INT:
        raise ContactError("invalid_contact", "limit must be a positive integer")
    rows = c.execute(
        "SELECT id, contact_id FROM threads "
        "WHERE automation_paused_forever = 0 AND automation_paused_until IS NOT NULL "
        "AND automation_paused_until <= ? "
        "ORDER BY automation_paused_until ASC, id ASC LIMIT ?",
        (now_value, limit),
    ).fetchall()
    prepared = [
        (int(row[0]), row[1], _resume_plans(c, row[1]))
        for row in rows
    ]
    for thread_id, igsid, plans in prepared:
        _apply_resume(c, igsid, thread_id, plans, now=now_value)
    return len(prepared)


def ensure_thread(c: Any, igsid: str, *, now: float) -> int:
    """Return the contact's thread id, creating an open thread if needed."""
    igsid = _check_id(igsid)
    _require_live_contact(c, igsid)
    row = c.execute("SELECT id FROM threads WHERE contact_id = ?", (igsid,)).fetchone()
    if row is not None:
        return int(row[0])
    cur = c.execute(
        "INSERT INTO threads (contact_id, status, assignee, automation_paused_until, "
        "automation_paused_forever, created_at, updated_at) "
        "VALUES (?, 'open', NULL, NULL, 0, ?, ?)",
        (igsid, now, now),
    )
    return int(cur.lastrowid)


def clean_inbound(text: str) -> str:
    """What a person wrote without the characters the transcript refuses, and not longer than it keeps.

    Nobody types them: a number copied from a phone book or another messenger brings invisible direction marks along.
    """
    text = "".join(ch for ch in text if ch in _FREEFORM_ALLOWED_CONTROLS or not (
        ch in _BIDI_CONTROLS or unicodedata.category(ch) in ("Cc", "Cs")))
    return text if len(text) <= _MESSAGE_TEXT_CAP else text.strip()[:_MESSAGE_TEXT_CAP]


def record_inbound(c: Any, igsid: str, *, external_id: str, text: str, now: float,
                   kind: str | None = None, media_id: str | None = None, media: tuple[str, ...] = ()) -> bool:
    """Record an inbound contact message once per external id.

    ``kind`` is "comment" or "press" for what is not a typed DM: it asks for no reply and is not
    counted as a received message.
    """
    from .analytics import record

    igsid = _check_id(igsid)
    external_id = _check_external_id(external_id)
    text = _check_text(text, cap=_MESSAGE_TEXT_CAP, field="text", freeform=True)
    duplicate = c.execute(
        "SELECT 1 FROM messages WHERE external_id = ?", (external_id,)
    ).fetchone()
    if duplicate is not None:
        return False
    thread_id = ensure_thread(c, igsid, now=now)
    c.execute(
        "INSERT INTO messages (thread_id, direction, author_type, payload, external_id, "
        "job_id, text, status, created_at, media) "
        "VALUES (?, 'in', 'contact', ?, ?, NULL, ?, 'received', ?, ?)",
        (thread_id, json.dumps({key: value for key, value in (("type", kind), ("media_id", media_id)) if value}),
         external_id, text, now, json.dumps(media) if media else None),
    )
    _touch_thread(c, thread_id, now=now)
    if kind is None:
        record(c, "message_received", at=now, contact_id=igsid)
    return True


def message_mark(external_id: str) -> str:
    """Tells a message from a later one that got the same number after a deletion."""
    return hashlib.sha256(external_id.encode("utf-8")).hexdigest()[:32]


def mark_taken(c: Any, external_id: str, **by: int) -> None:
    """Note in the message what took it: ``run_id``, a legacy ``flow_id`` or ``stop=1``."""
    for key, value in by.items():
        c.execute("UPDATE messages SET payload = json_set(payload, '$.' || ?, ?) WHERE external_id = ?",
                  (key, value, external_id))


def manual_reply(
    db: Store, thread_id: int, text: str, *, request_id: str, now: float
) -> dict[str, Any]:
    """Queue one human-authored DM in a single transaction.

    The dedupe key is scoped to the thread and request ID. Replaying the same
    intent returns the original linked message in its current status without
    rechecking consent or the messaging window and without updating the pause.
    """
    thread_id = _check_thread_id(thread_id)
    text = _check_reply_text(text)
    request_id = _check_request_id(request_id)
    now_value = _check_finite_time(now, "now")
    dedupe_key = f"manual_reply:{thread_id}:{request_id}"
    params = {"text": text, "buttons": [], "author_type": "agent"}

    with db.tx() as c:
        thread = _require_thread(c, thread_id)
        igsid = thread[1]

        existing = c.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        if existing is not None:
            try:
                job_id = enqueue(
                    c,
                    "send_dm",
                    contact_id=igsid,
                    dedupe_key=dedupe_key,
                    due_at=now_value,
                    now=now_value,
                    params=params,
                )
            except EnqueueConflict:
                raise ContactError(
                    "conflict",
                    "request_id was already used with a different manual reply",
                ) from None
            row = c.execute(
                f"{_MESSAGE_SQL} WHERE m.thread_id = ? AND m.job_id = ?",
                (thread_id, job_id),
            ).fetchone()
            if row is None:
                raise ContactError("conflict", "manual reply message not found")
            return _message_shape(row)

        _require_live_contact(c, igsid)
        if has_stopped_bot(c, igsid):
            raise ContactError("conflict", "this person has stopped the bot")
        if opted_out(c, igsid):
            raise ContactError("conflict", "contact is opted out")

        contact = c.execute(
            "SELECT last_user_action_at FROM contacts WHERE igsid = ?", (igsid,)
        ).fetchone()
        last_action = contact[0] if contact is not None else None
        if isinstance(last_action, bool) or not isinstance(last_action, (int, float)):
            raise ContactError("conflict", "messaging window is closed")
        try:
            last_action = float(last_action)
        except (OverflowError, ValueError):
            raise ContactError("conflict", "messaging window is closed") from None
        if (
            not math.isfinite(last_action)
            or last_action == 0.0
            or now_value - last_action >= dm_window(c)
        ):
            raise ContactError("conflict", "messaging window is closed")
        deadline_at = last_action + dm_window(c)

        try:
            job_id = enqueue(
                c,
                "send_dm",
                contact_id=igsid,
                dedupe_key=dedupe_key,
                due_at=now_value,
                now=now_value,
                params=params,
                deadline_at=deadline_at,
            )
        except EnqueueConflict:
            raise ContactError(
                "conflict",
                "request_id was already used with a different manual reply",
            ) from None

        cur = c.execute(
            "INSERT INTO messages (thread_id, direction, author_type, payload, "
            "external_id, job_id, text, status, created_at) "
            "VALUES (?, 'out', 'agent', '{}', NULL, ?, ?, 'queued', ?)",
            (thread_id, job_id, text, now_value),
        )
        message_id = int(cur.lastrowid)
        _touch_thread(c, thread_id, now=now_value)
        set_pause(c, igsid, paused=True, until=None, now=now_value)
        row = c.execute(
            f"{_MESSAGE_SQL} WHERE m.id = ?", (message_id,)
        ).fetchone()
        assert row is not None
        return _message_shape(row)


def list_threads(db: Store, *, status: str | None = None, assignee: str | None = None,
                 q: str | None = None, needs_reply: bool | None = None, contact_id: str | None = None,
                 limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Newest threads first, each with its contact, last message and reply state."""
    limit, offset = _check_page(limit, offset)
    if status is not None:
        status = _check_status(status)
    if assignee is not None:
        assignee = _check_assignee(assignee)
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("t.status = ?")
        params.append(status)
    if assignee is not None:
        clauses.append("t.assignee = ?")
        params.append(assignee)
    if contact_id is not None:
        clauses.append("t.contact_id = ?")
        params.append(_check_id(contact_id))
    if q is not None:
        needle = validate_filters({"q": q})["q"].strip().removeprefix("@").casefold()
        if needle:
            clauses.append("(instr(casefold(c.username), ?) OR instr(casefold(c.first_name), ?))")
            params.extend((needle, needle))
    if needs_reply is not None:
        if type(needs_reply) is not bool:
            raise ContactError("invalid_contact", "needs_reply must be a boolean")
        clauses.append(_NEEDS_REPLY_SQL if needs_reply else "NOT " + _NEEDS_REPLY_SQL)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.q(
        f"{_THREAD_LIST_SQL}{where} ORDER BY t.updated_at DESC, t.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_thread_item_shape(row) for row in rows]


def create_thread(db: Store, igsid: str, *, now: float) -> dict[str, Any]:
    igsid = _check_id(igsid)
    with db.tx() as c:
        _require_live_contact(c, igsid)
        exists = c.execute(
            "SELECT 1 FROM threads WHERE contact_id = ?", (igsid,)
        ).fetchone()
        if exists is not None:
            raise ContactError("conflict", "thread already exists")
        thread_id = ensure_thread(c, igsid, now=now)
        return _thread_item(c, thread_id)


def get_thread(db: Store, thread_id: int) -> dict[str, Any]:
    thread_id = _check_thread_id(thread_id)
    with db.tx() as c:
        return _thread_item(c, thread_id)


def _validate_patch(patch: object) -> dict[str, Any]:
    if not isinstance(patch, Mapping):
        raise ContactError("invalid_contact", "patch must be an object")
    for key in patch:
        if not isinstance(key, str) or key not in _PATCH_KEYS:
            raise ContactError("invalid_contact", "unknown thread patch field")
    clean: dict[str, Any] = {}
    if "status" in patch:
        clean["status"] = _check_status(patch["status"])
    if "assignee" in patch:
        assignee = patch["assignee"]
        if assignee is not None:
            assignee = _check_assignee(assignee)
        clean["assignee"] = assignee
    return clean


def update_thread(db: Store, thread_id: int, patch: dict, *, now: float) -> dict[str, Any]:
    thread_id = _check_thread_id(thread_id)
    clean = _validate_patch(patch)
    with db.tx() as c:
        row = _require_thread(c, thread_id)
        sets: list[str] = []
        args: list[Any] = []
        if "status" in clean and clean["status"] != row[2]:
            sets.append("status = ?")
            args.append(clean["status"])
        if "assignee" in clean and clean["assignee"] != row[3]:
            sets.append("assignee = ?")
            args.append(clean["assignee"])
        if sets:
            if now > row[7]:
                sets.append("updated_at = ?")
                args.append(now)
            c.execute(
                f"UPDATE threads SET {', '.join(sets)} WHERE id = ?",
                (*args, thread_id),
            )
        return _thread_item(c, thread_id)


def list_messages(db: Store, thread_id: int, *, after: int | None = None, before: int | None = None,
                  order: str = "asc", limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Messages by id, both cursors exclusive; "desc" with ``before`` pages back from the newest."""
    thread_id = _check_thread_id(thread_id)
    if order not in ("asc", "desc"):
        raise ContactError("invalid_contact", "order must be asc or desc")
    where, args = "m.thread_id = ?", [thread_id]
    for name, sign, cursor in (("after", ">", after), ("before", "<", before)):
        if cursor is None:
            continue
        if type(cursor) is not int or not 0 <= cursor <= _MAX_SQLITE_INT:
            raise ContactError(
                "invalid_contact", f"{name} must be an integer between 0 and 2**63-1"
            )
        where += f" AND m.id {sign} ?"
        args.append(cursor)
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        _require_thread(c, thread_id)
        rows = c.execute(
            f"{_MESSAGE_SQL} WHERE {where} ORDER BY m.id {order.upper()} LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        return [_message_shape(row) for row in rows]


def list_notes(db: Store, thread_id: int, *, limit: int = 50,
               offset: int = 0) -> list[dict[str, Any]]:
    thread_id = _check_thread_id(thread_id)
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        _require_thread(c, thread_id)
        rows = c.execute(
            f"SELECT {_NOTE_COLUMNS} FROM thread_notes WHERE thread_id = ? "
            "ORDER BY id ASC LIMIT ? OFFSET ?",
            (thread_id, limit, offset),
        ).fetchall()
        return [_note_shape(row) for row in rows]


def add_note(db: Store, thread_id: int, body: str, *, now: float) -> dict[str, Any]:
    thread_id = _check_thread_id(thread_id)
    body = _check_text(body, cap=_NOTE_BODY_CAP, field="body", freeform=True)
    with db.tx() as c:
        _require_thread(c, thread_id)
        cur = c.execute(
            "INSERT INTO thread_notes (thread_id, body, created_at) VALUES (?, ?, ?)",
            (thread_id, body, now),
        )
        note_id = int(cur.lastrowid)
        _touch_thread(c, thread_id, now=now)
        row = c.execute(
            f"SELECT {_NOTE_COLUMNS} FROM thread_notes WHERE id = ?", (note_id,)
        ).fetchone()
        assert row is not None
        return _note_shape(row)
