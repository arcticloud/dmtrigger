"""Sequence definitions, ordered steps and subscriptions.

Definitions are validated against the OpenAPI ``Sequence``, ``Step`` and
``OutboundText`` schemas. Each public definition write owns one Store
transaction and replaces the full definition atomically; reads decode fresh
copies. Deleting hides the row, because ended subscriptions refer to it, and the
key can be used again. Step messages are stored as canonical JSON in ``sequence_steps.spec``
at zero-based positions. Changing the step layout is refused while an active
subscription exists.

Subscription helpers run on the caller's connection and never begin or commit
a transaction. Subscribing an eligible contact queues only the local
``sequence_step`` job for step zero; unsubscribing cancels the active
subscription and its pending jobs without touching in-flight work.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from . import contacts, delivery, mailings
from .flow_spec import (
    BUTTONS_MAX,
    BUTTON_TITLE_MAX,
    DELAY_SECONDS_MAX,
    ID_PATTERN,
    NAME_MAX,
    TEXT_BUTTONS_CHARS,
    TEXT_PLAIN_BYTES,
    _check_templates,
    _check_url,
)
from .store import Store

MAX_STEPS = 100
MAX_LIMIT = 200
MAX_OFFSET = (1 << 63) - 1
_ID_RE = re.compile(r"^" + ID_PATTERN + r"$")


class SequenceError(ValueError):
    """Typed sequence-definition error with a stable API-safe code and details."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: list[dict[str, str]] | None = None,
    ):
        self.code = str(code)
        self.message = str(message) if message is not None else self.code
        self.details = [dict(item) for item in details] if details else []
        self.errors = self.details
        super().__init__(self.message)


def _esc(key: object) -> str:
    text = key if isinstance(key, str) else str(key)
    return text.replace("~", "~0").replace("/", "~1")


def _utf8_ok(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _validation_error(errs: list[tuple[str, str]]) -> SequenceError:
    details = [{"path": path, "message": message} for path, message in errs]
    head = "; ".join(f"{path}: {message}" for path, message in errs[:5])
    return SequenceError(
        "invalid_sequence",
        f"{len(details)} error(s): {head}",
        details,
    )


def _check_fields(
    errs: list[tuple[str, str]],
    path: str,
    obj: dict,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> None:
    allowed = set(required) | set(optional)
    unknown: list[str] = []
    for key in obj:
        if not isinstance(key, str):
            errs.append((path, "object keys must be strings"))
        elif not _utf8_ok(key):
            errs.append((path, "object key contains a lone surrogate; must be UTF-8 encodable"))
        elif key not in allowed:
            unknown.append(key)
    for key in sorted(unknown):
        errs.append((f"{path}/{_esc(key)}", f"unknown field {key!r}"))
    for key in sorted(required):
        if key not in obj:
            errs.append((path, f"missing field {key!r}"))


def _check_key_value(errs: list[tuple[str, str]], path: str, value: object) -> str | None:
    if not isinstance(value, str):
        errs.append((path, "key must be a string"))
        return None
    if not _utf8_ok(value):
        errs.append((path, "key contains a lone surrogate; must be UTF-8 encodable"))
        return None
    if _ID_RE.fullmatch(value) is None:
        errs.append((path, f"key must match {ID_PATTERN}"))
        return None
    return value


def _check_name(errs: list[tuple[str, str]], path: str, value: object) -> str | None:
    if not isinstance(value, str):
        errs.append((path, "name must be a string"))
        return None
    if not _utf8_ok(value):
        errs.append((path, "name contains a lone surrogate; must be UTF-8 encodable"))
        return None
    if not value.strip():
        errs.append((path, "name must be nonblank"))
        return None
    if len(value.strip()) > NAME_MAX:
        errs.append((path, f"name must be at most {NAME_MAX} characters"))
        return None
    return value


def _check_button_title(
    errs: list[tuple[str, str]], path: str, value: object
) -> str | None:
    if not isinstance(value, str):
        errs.append((path, "button title must be a string"))
        return None
    if not _utf8_ok(value):
        errs.append((path, "button title contains a lone surrogate; must be UTF-8 encodable"))
        return None
    if not value.strip() or len(value.strip()) > BUTTON_TITLE_MAX:
        errs.append((path, f"button title must be 1-{BUTTON_TITLE_MAX} characters"))
        return None
    return value


def _check_button_url(errs: list[tuple[str, str]], path: str, value: object) -> str | None:
    if not isinstance(value, str):
        errs.append((path, "url must be a string"))
        return None
    if not _utf8_ok(value):
        errs.append((path, "url contains a lone surrogate; must be UTF-8 encodable"))
        return None
    if any(ch.isspace() for ch in value):
        errs.append((path, "URL must not contain whitespace"))
        return None
    local: list[tuple[str, str]] = []
    _check_url(local, path, value)
    if local:
        errs.extend(local)
        return None
    return value


def _validate_message(
    errs: list[tuple[str, str]], path: str, msg: object, *, stored: bool = False
) -> dict[str, Any] | None:
    """Collect the errors of an ``OutboundText``; one saved before templates were checked may name an unknown one."""
    if not isinstance(msg, dict):
        errs.append((path, "message must be an object"))
        return None
    _check_fields(errs, path, msg, ("text",), ("buttons",))

    text: str | None = None
    if "text" in msg:
        raw_text = msg["text"]
        if not isinstance(raw_text, str):
            errs.append((f"{path}/text", "text must be a string"))
        elif not _utf8_ok(raw_text):
            errs.append((f"{path}/text", "text contains a lone surrogate; must be UTF-8 encodable"))
        elif not raw_text.strip():
            errs.append((f"{path}/text", "text must be nonblank"))
        else:
            text = raw_text
            if not stored:
                _check_templates(errs, f"{path}/text", text)

    has_buttons = "buttons" in msg
    buttons: list[dict[str, str]] | None = None
    if has_buttons:
        raw_buttons = msg["buttons"]
        bp = f"{path}/buttons"
        if not isinstance(raw_buttons, list):
            errs.append((bp, "buttons must be an array"))
        else:
            if not 1 <= len(raw_buttons) <= BUTTONS_MAX:
                errs.append((bp, f"1-{BUTTONS_MAX} buttons required"))
            cleaned: list[dict[str, str]] = []
            for index, button in enumerate(raw_buttons):
                bpath = f"{bp}/{index}"
                if not isinstance(button, dict):
                    errs.append((bpath, "button must be an object"))
                    continue
                _check_fields(errs, bpath, button, ("title", "url"))
                title = (
                    _check_button_title(errs, f"{bpath}/title", button["title"])
                    if "title" in button
                    else None
                )
                url = (
                    _check_button_url(errs, f"{bpath}/url", button["url"])
                    if "url" in button
                    else None
                )
                if title is not None and url is not None:
                    cleaned.append({"title": title, "url": url})
            buttons = cleaned

    if text is not None:
        if has_buttons:
            if len(text) > TEXT_BUTTONS_CHARS:
                errs.append((
                    f"{path}/text",
                    f"text must be at most {TEXT_BUTTONS_CHARS} characters with buttons",
                ))
        elif len(text.encode("utf-8")) > TEXT_PLAIN_BYTES:
            errs.append((
                f"{path}/text",
                f"text must be at most {TEXT_PLAIN_BYTES} UTF-8 bytes",
            ))

    out: dict[str, Any] = {"text": text}
    if has_buttons:
        if buttons is not None:
            out["buttons"] = buttons
    return out


def _validate_delay(errs: list[tuple[str, str]], path: str, value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        errs.append((path, "delay_s must be an integer"))
        return None
    if not 0 <= value <= DELAY_SECONDS_MAX:
        errs.append((path, f"delay_s must be between 0 and {DELAY_SECONDS_MAX}"))
        return None
    return value


def _validate_spec(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise _validation_error([("", "a sequence must be a JSON object")])

    errs: list[tuple[str, str]] = []
    _check_fields(errs, "", raw, ("key", "name", "steps"), ("active",))

    key: str | None = None
    if "key" in raw:
        key = _check_key_value(errs, "/key", raw["key"])

    name: str | None = None
    if "name" in raw:
        name = _check_name(errs, "/name", raw["name"])

    active = True
    if "active" in raw:
        raw_active = raw["active"]
        if type(raw_active) is not bool:
            errs.append(("/active", "active must be a boolean"))
        else:
            active = raw_active

    steps: list[dict[str, Any]] = []
    if "steps" in raw:
        raw_steps = raw["steps"]
        if not isinstance(raw_steps, list):
            errs.append(("/steps", "steps must be an array"))
        else:
            if not raw_steps:
                errs.append(("/steps", "at least one step required"))
            elif len(raw_steps) > MAX_STEPS:
                errs.append(("/steps", f"at most {MAX_STEPS} steps allowed"))
            for index, raw_step in enumerate(raw_steps):
                spath = f"/steps/{index}"
                if not isinstance(raw_step, dict):
                    errs.append((spath, "step must be an object"))
                    continue
                _check_fields(errs, spath, raw_step, ("delay_s", "message"))
                delay: int | None = None
                if "delay_s" in raw_step:
                    delay = _validate_delay(errs, f"{spath}/delay_s", raw_step["delay_s"])
                message: dict[str, Any] | None = None
                if "message" in raw_step:
                    message = _validate_message(errs, f"{spath}/message", raw_step["message"])
                steps.append({"delay_s": delay, "message": message})

    if errs:
        raise _validation_error(errs)

    assert key is not None and name is not None
    return {"key": key, "name": name, "active": active, "steps": steps}


def _check_key(key: object) -> str:
    errs: list[tuple[str, str]] = []
    value = _check_key_value(errs, "/key", key)
    if value is None:
        raise _validation_error(errs)
    return value


def _check_page(limit: object, offset: object) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise SequenceError("invalid_sequence", f"limit must be between 1 and {MAX_LIMIT}")
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise SequenceError("invalid_sequence", "offset must be between 0 and 2**63-1")
    return limit, offset


def _check_mailings(c: sqlite3.Connection) -> None:
    if not mailings.allowed(c):
        raise SequenceError(mailings.CODE, mailings.MESSAGE)


def _canonical_message(message: dict[str, Any]) -> str:
    return json.dumps(
        message,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _decoded_message(raw: object) -> dict[str, Any]:
    stored = json.loads(raw)  # type: ignore[arg-type]
    message: dict[str, Any] = {"text": stored["text"]}
    if "buttons" in stored:
        message["buttons"] = [
            {"title": button["title"], "url": button["url"]}
            for button in stored["buttons"]
        ]
    return message


def _sequence_shape(
    key: str,
    name: str,
    active: object,
    step_rows: list[Any],
) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "active": bool(active),
        "steps": [
            {
                "delay_s": row[0],
                "message": _decoded_message(row[1]),
            }
            for row in step_rows
        ],
    }


def add_active_subscribers(db: Store, sequences: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add to each sequence how many people are in it right now."""
    keys = [sequence["key"] for sequence in sequences]
    people = dict(map(tuple, db.q(
        "SELECT sequence_key, COUNT(*) FROM sequence_subscriptions WHERE state = 'active' "
        f"AND sequence_key IN ({','.join('?' for _ in keys)}) GROUP BY sequence_key", keys,
    )))
    return [{**sequence, "active_subscribers": people.get(sequence["key"], 0)} for sequence in sequences]


def _layout_changed(old_rows: list[Any], new_steps: list[dict[str, Any]]) -> bool:
    if len(old_rows) != len(new_steps):
        return True
    for index, (row, step) in enumerate(zip(old_rows, new_steps)):
        if row[0] != index or row[1] != step["delay_s"]:
            return True
        try:
            stored = json.loads(row[2])
        except (TypeError, ValueError):
            return True
        if stored != step["message"]:
            return True
    return False


def list_sequences(db: Store, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Return sequences ordered by key, bounded by validated pagination."""
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        rows = c.execute(
            "SELECT key, name, active FROM sequences WHERE deleted_at IS NULL ORDER BY key ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        if not rows:
            return []
        keys = [row[0] for row in rows]
        placeholders = ",".join("?" for _ in keys)
        step_rows = c.execute(
            "SELECT sequence_key, delay_s, spec FROM sequence_steps "
            f"WHERE sequence_key IN ({placeholders}) "
            "ORDER BY sequence_key ASC, position ASC",
            keys,
        ).fetchall()
    grouped: dict[str, list[Any]] = {key: [] for key in keys}
    for step_row in step_rows:
        grouped[step_row[0]].append((step_row[1], step_row[2]))
    return [
        _sequence_shape(row[0], row[1], row[2], grouped[row[0]])
        for row in rows
    ]


def get_sequence(db: Store, key: str) -> dict[str, Any]:
    """Return one sequence and its ordered steps."""
    key = _check_key(key)
    with db.tx() as c:
        row = c.execute(
            "SELECT key, name, active FROM sequences WHERE key = ? AND deleted_at IS NULL",
            (key,),
        ).fetchone()
        if row is None:
            raise SequenceError("not_found", "sequence not found")
        step_rows = c.execute(
            "SELECT delay_s, spec FROM sequence_steps "
            "WHERE sequence_key = ? ORDER BY position ASC",
            (key,),
        ).fetchall()
    return _sequence_shape(row[0], row[1], row[2], step_rows)


def save_sequence(db: Store, spec: dict, *, create: bool) -> dict[str, Any]:
    """Create a sequence or atomically replace its full definition."""
    if type(create) is not bool:
        raise SequenceError("invalid_sequence", "create must be a boolean")
    normalized = _validate_spec(spec)
    key = normalized["key"]
    name = normalized["name"]
    active = 1 if normalized["active"] else 0
    with db.tx() as c:
        if active:
            _check_mailings(c)
        existing = c.execute(
            "SELECT 1 FROM sequences WHERE key = ? AND deleted_at IS NULL",
            (key,),
        ).fetchone()
        if create:
            if existing is not None:
                raise SequenceError("already_exists", "sequence already exists")
            c.execute(
                "INSERT INTO sequences (key, name, active) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "name = excluded.name, active = excluded.active, deleted_at = NULL",     # a deleted one had this key
                (key, name, active),
            )
        else:
            if existing is None:
                raise SequenceError("not_found", "sequence not found")
            old_rows = c.execute(
                "SELECT position, delay_s, spec FROM sequence_steps "
                "WHERE sequence_key = ? ORDER BY position ASC",
                (key,),
            ).fetchall()
            c.execute(
                "UPDATE sequences SET name = ?, active = ? WHERE key = ?",
                (name, active, key),
            )
            if not _layout_changed(old_rows, normalized["steps"]):
                return normalized
            active_subscription = c.execute(
                "SELECT 1 FROM sequence_subscriptions "
                "WHERE sequence_key = ? AND state = 'active' LIMIT 1",
                (key,),
            ).fetchone()
            if active_subscription is not None:
                raise SequenceError(
                    "conflict",
                    "cannot change sequence steps while active subscriptions exist",
                )
            c.execute("DELETE FROM sequence_steps WHERE sequence_key = ?", (key,))
        c.executemany(
            "INSERT INTO sequence_steps "
            "(sequence_key, position, delay_s, spec) VALUES (?, ?, ?, ?)",
            (
                (key, position, step["delay_s"], _canonical_message(step["message"]))
                for position, step in enumerate(normalized["steps"])
            ),
        )
    return normalized


def _published_flows_using(c: sqlite3.Connection, key: str) -> list[Any]:
    return c.execute(
        "SELECT DISTINCT d.id, d.name FROM flow_defs d "
        "JOIN flow_versions v ON v.flow_id = d.id AND v.version = d.active_version, json_tree(v.spec) t "
        "WHERE d.deleted_at IS NULL AND t.type = 'object' "
        "AND json_extract(t.value, '$.type') IN ('subscribe_sequence', 'unsubscribe_sequence') "
        "AND json_extract(t.value, '$.sequence') = ? ORDER BY d.name, d.id",
        (key,),
    ).fetchall()


def delete_sequence(db: Store, key: str, *, stop: bool, now: float) -> bool:
    """Delete a sequence no published flow uses; with ``stop`` the people inside leave it first."""
    key = _check_key(key)
    current = _check_now(now)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM sequences WHERE key = ? AND deleted_at IS NULL", (key,)).fetchone() is None:
            raise SequenceError("not_found", "sequence not found")
        flows = _published_flows_using(c, key)
        if flows:
            raise SequenceError(
                "used_by_flow",
                "published flows use this sequence: " + ", ".join(f'"{name}"' for _, name in flows),
                [{"path": f"/flows/{_esc(flow_id)}", "message": name} for flow_id, name in flows],
            )
        people = c.execute(
            "SELECT contact_id FROM sequence_subscriptions WHERE sequence_key = ? AND state = 'active'", (key,)
        ).fetchall()
        if people and not stop:
            raise SequenceError(
                "has_people", f"people inside this sequence: {len(people)}; repeat with stop=true to stop them"
            )
        for (contact_id,) in people:
            unsubscribe(c, key=key, contact_id=contact_id, now=current)
        c.execute("DELETE FROM sequence_steps WHERE sequence_key = ?", (key,))
        c.execute("UPDATE sequences SET active = 0, deleted_at = ? WHERE key = ?", (current, key))
    return True


_SUBSCRIPTION_COLUMNS = "id, sequence_key, contact_id, state, next_step, next_due_at, reason"


def _subscription_shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "sequence_key": row[1],
        "contact_id": row[2],
        "state": row[3],
        "next_step": row[4],
        "next_due_at": row[5],
        "reason": row[6],
    }


def list_subscriptions(db: Store, contact_id: str, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """The sequences one person is or was in: active ones first, then the newest."""
    contact_id = _check_contact_id(contact_id)
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        if contacts._load_from_conn(c, contact_id) is None:
            raise SequenceError("not_found", "contact not found")
        rows = c.execute(
            f"SELECT {_SUBSCRIPTION_COLUMNS}, created_at, "
            "(SELECT name FROM sequences WHERE key = sequence_key) AS sequence_name "
            "FROM sequence_subscriptions WHERE contact_id = ? "
            "ORDER BY state = 'active' DESC, id DESC LIMIT ? OFFSET ?",
            (contact_id, limit, offset),
        ).fetchall()
    return [{**_subscription_shape(row), "sequence_name": row["sequence_name"], "created_at": row["created_at"]}
            for row in rows]


def _check_contact_id(contact_id: object) -> str:
    try:
        return contacts._check_id(contact_id)
    except contacts.ContactError as exc:
        raise SequenceError("invalid_sequence", str(exc)) from None


def _check_now(now: object) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise SequenceError("invalid_sequence", "now must be a finite number")
    try:
        value = float(now)
    except OverflowError:
        raise SequenceError("invalid_sequence", "now must be a finite number") from None
    if not math.isfinite(value):
        raise SequenceError("invalid_sequence", "now must be a finite number")
    return value


def subscribe(
    c: sqlite3.Connection,
    *,
    key: str,
    contact_id: str,
    now: float,
) -> dict[str, Any]:
    """Subscribe an eligible contact or replay its existing active subscription.

    The caller owns the write transaction. A replay returns the stored row
    unchanged without moving its due time, adding a job or checking eligibility
    again. A new subscription queues only the local step-zero sequence job.
    """
    key = _check_key(key)
    contact_id = _check_contact_id(contact_id)
    current = _check_now(now)
    _check_mailings(c)

    existing = c.execute(
        f"SELECT {_SUBSCRIPTION_COLUMNS} FROM sequence_subscriptions "
        "WHERE sequence_key = ? AND contact_id = ? AND state = 'active'",
        (key, contact_id),
    ).fetchone()
    if existing is not None:
        return _subscription_shape(existing)

    sequence = c.execute(
        "SELECT active FROM sequences WHERE key = ? AND deleted_at IS NULL",
        (key,),
    ).fetchone()
    if sequence is None:
        raise SequenceError("not_found", "sequence not found")
    if not sequence[0]:
        raise SequenceError("conflict", "sequence is inactive")

    contact = contacts._load_from_conn(c, contact_id)
    if contact is None:
        raise SequenceError("not_found", "contact not found")
    if contacts.opted_out(c, contact_id):
        raise SequenceError("conflict", "contact has opted out")
    if mailings.consent_missing(c, contact_id):
        raise SequenceError("conflict", "contact has not agreed to mailings")

    first_step = c.execute(
        "SELECT delay_s FROM sequence_steps "
        "WHERE sequence_key = ? AND position = 0",
        (key,),
    ).fetchone()
    if first_step is None:
        raise SequenceError("conflict", "sequence has no first step")

    next_due_at = current + first_step[0]
    cur = c.execute(
        "INSERT INTO sequence_subscriptions "
        "(sequence_key, contact_id, state, next_step, next_due_at, created_at) "
        "VALUES (?, ?, 'active', 0, ?, ?)",
        (key, contact_id, next_due_at, current),
    )
    subscription_id = int(cur.lastrowid)
    delivery.enqueue(
        c,
        "sequence_step",
        contact_id=contact_id,
        dedupe_key=f"sequence:{subscription_id}:step:0",
        due_at=next_due_at,
        now=current,
        params={"subscription_id": subscription_id, "position": 0},
    )
    return {
        "id": subscription_id,
        "sequence_key": key,
        "contact_id": contact_id,
        "state": "active",
        "next_step": 0,
        "next_due_at": next_due_at,
        "reason": None,
    }


def unsubscribe(
    c: sqlite3.Connection,
    *,
    key: str,
    contact_id: str,
    now: float,
) -> bool:
    """Cancel the active matching subscription and its pending local work.

    The caller owns the write transaction. Only pending ``sequence_step`` and
    ``send_dm`` jobs for this contact and subscription are cancelled; sending,
    completed and unrelated jobs are left untouched. Returns whether an active
    subscription was cancelled, so repeated calls are safe.
    """
    key = _check_key(key)
    contact_id = _check_contact_id(contact_id)
    current = _check_now(now)

    row = c.execute(
        "SELECT id FROM sequence_subscriptions "
        "WHERE sequence_key = ? AND contact_id = ? AND state = 'active'",
        (key, contact_id),
    ).fetchone()
    if row is None:
        return False
    subscription_id = int(row[0])

    changed = c.execute(
        "UPDATE sequence_subscriptions "
        "SET state = 'cancelled', next_due_at = NULL "
        "WHERE id = ? AND state = 'active'",
        (subscription_id,),
    )
    if changed.rowcount != 1:
        return False

    pending = c.execute(
        "SELECT id, params FROM jobs "
        "WHERE contact_id = ? AND kind IN ('sequence_step', 'send_dm') "
        "AND status = 'pending'",
        (contact_id,),
    ).fetchall()
    cancelled_ids: list[int] = []
    for job in pending:
        try:
            params = json.loads(job[1])
        except (TypeError, ValueError):
            continue
        if not isinstance(params, dict):
            continue
        value = params.get("subscription_id")
        if type(value) is not int or value != subscription_id:
            continue
        cancelled_ids.append(int(job[0]))

    c.executemany(
        "UPDATE jobs SET status = 'cancelled', updated_at = ? WHERE id = ?",
        ((current, job_id) for job_id in cancelled_ids),
    )
    c.executemany(
        "UPDATE messages SET status = 'cancelled' WHERE status = 'queued' AND job_id = ?",
        ((job_id,) for job_id in cancelled_ids),
    )
    return True
