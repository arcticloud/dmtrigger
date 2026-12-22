"""Broadcasts: strict input validation, draft reads and control transitions.

``BroadcastInput`` validation reuses the existing ``OutboundText`` message
validator from ``sequences`` and the saved ``Filters`` validator from
``segments``. Drafts are stored with canonical JSON in the existing
``broadcasts`` table. A row can be replaced with a full body until its fan-out
starts; a scheduled one keeps its time and freezes the new snapshot. The worker
starts the fan-out in one transaction, so an edit lands before it or conflicts.
Scheduling freezes the canonical message/filter snapshot, marks the row
``scheduled`` and enqueues exactly one account-level ``broadcast_fanout`` job
through ``delivery.enqueue`` in the same transaction. Dry-run resolves the
frozen selectors read-only and counts contacts that are explicitly opted in,
inside the live 24 h DM window and not paused by human takeover. Pause retains
pending work, resume returns a paused campaign to its active state and cancel
terminally marks the campaign and cancels its pending fan-out/send jobs.
Reads return the OpenAPI ``Broadcast`` shape with private storage columns
omitted and delivery statistics are derived from recipient jobs: expired sends
count as failed, cancelled ones only as recipients. Deleting only hides a row:
its id is never reused, so the dedupe keys of its sends keep preventing repeats.
"""
from __future__ import annotations

import json
import math
from typing import Any

from . import delivery, mailings, segments
from .contact_attributes import _canonical, _check_key, _check_page, _validate_name
from .contacts import ContactError, has_stopped_bot
from .delivery import EnqueueConflict, EnqueueError
from .sequences import SequenceError, _check_fields, _validate_message
from .store import Store

MAX_BROADCAST_ID = (1 << 63) - 1
_BROADCAST_COLUMNS = (
    "id, name, spec, status, scheduled_at, started_at, finished_at, "
    "(SELECT json_object("
    "'recipients', COUNT(*), "
    "'delivered', COUNT(CASE WHEN status = 'done' THEN 1 END), "
    "'failed', COUNT(CASE WHEN status IN ('failed', 'expired') THEN 1 END), "
    "'unconfirmed', COUNT(CASE WHEN status = 'unconfirmed' THEN 1 END), "
    "'pending', COUNT(CASE WHEN status IN ('pending', 'sending') THEN 1 END)) FROM jobs "
    "WHERE dedupe_key >= ('broadcast:' || broadcasts.id || ':send:') "
    "AND dedupe_key < ('broadcast:' || broadcasts.id || ':send;') "
    "AND kind='send_dm') AS stats, reason"
)


class BroadcastError(ValueError):
    """Typed broadcast error with a stable API-safe code and details."""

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


def _validation_error(errs: list[tuple[str, str]]) -> BroadcastError:
    details = [{"path": path, "message": message} for path, message in errs]
    head = "; ".join(f"{path}: {message}" for path, message in errs[:5])
    return BroadcastError(
        "invalid_broadcast",
        f"{len(details)} error(s): {head}",
        details,
    )


def validate_broadcast(raw: object, *, stored: bool = False) -> dict[str, Any]:
    """Validate a strict ``BroadcastInput`` and return a detached normalized copy."""
    if not isinstance(raw, dict):
        raise _validation_error([("", "a broadcast must be a JSON object")])

    errs: list[tuple[str, str]] = []
    _check_fields(errs, "", raw, ("name", "message"), ("segment", "filters"))

    name: str | None = None
    if "name" in raw:
        try:
            name = _validate_name(raw["name"])
        except ContactError as exc:
            errs.append(("/name", str(exc)))

    message: dict[str, Any] | None = None
    if "message" in raw:
        message = _validate_message(errs, "/message", raw["message"], stored=stored)

    has_segment = "segment" in raw
    segment: str | None = None
    if has_segment:
        raw_segment = raw["segment"]
        if raw_segment is None:
            pass
        elif not isinstance(raw_segment, str):
            errs.append(("/segment", "segment must be a string or null"))
        else:
            try:
                segment = _check_key(raw_segment)
            except ContactError as exc:
                errs.append(("/segment", str(exc)))

    has_filters = "filters" in raw
    filters: dict[str, Any] | None = None
    if has_filters:
        try:
            filters = segments.validate_filters(raw["filters"])
        except ContactError as exc:
            errs.append(("/filters", str(exc) or "invalid filters"))

    if errs:
        raise _validation_error(errs)

    assert name is not None and message is not None
    normalized: dict[str, Any] = {"name": name, "message": message}
    if has_segment:
        normalized["segment"] = segment
    if has_filters:
        normalized["filters"] = filters
    return normalized


def _check_broadcast_id(broadcast_id: object) -> int:
    if (
        type(broadcast_id) is not int
        or not 1 <= broadcast_id <= MAX_BROADCAST_ID
    ):
        raise BroadcastError(
            "invalid_broadcast",
            "broadcast_id must be a positive signed 64-bit integer",
        )
    return broadcast_id


def _check_now(now: object) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise BroadcastError(
            "invalid_broadcast", "now must be a finite Unix timestamp"
        )
    try:
        value = float(now)
    except (OverflowError, ValueError):
        raise BroadcastError(
            "invalid_broadcast", "now must be a finite Unix timestamp"
        ) from None
    if not math.isfinite(value):
        raise BroadcastError(
            "invalid_broadcast", "now must be a finite Unix timestamp"
        )
    return value


def _decode_spec(raw: object) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise BroadcastError("conflict", "stored broadcast spec is invalid") from None
    try:
        if isinstance(parsed, dict):
            parsed.pop("_audience", None)
        return validate_broadcast(parsed, stored=True)
    except BroadcastError:
        raise BroadcastError("conflict", "stored broadcast spec is invalid") from None


def _broadcast_shape(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "name": row[1],
        "status": row[3],
        "spec": _decode_spec(row[2]),
        "scheduled_at": row[4],
        "started_at": row[5],
        "finished_at": row[6],
        "stats": json.loads(row[7]),
        "reason": row[8],
    }


def _row(c: Any, broadcast_id: int) -> Any:
    return c.execute(
        f"SELECT {_BROADCAST_COLUMNS} FROM broadcasts WHERE id = ? AND deleted_at IS NULL",
        (broadcast_id,),
    ).fetchone()


def save_broadcast(
    db: Store,
    spec: object,
    *,
    broadcast_id: int | None = None,
    now: float,
) -> dict[str, Any]:
    """Create a draft broadcast or replace the full body of one that has not started."""
    timestamp = _check_now(now)
    if broadcast_id is not None:
        broadcast_id = _check_broadcast_id(broadcast_id)
    normalized = validate_broadcast(spec)
    encoded = _canonical(normalized)

    with db.tx() as c:
        if broadcast_id is None:
            cur = c.execute(
                "INSERT INTO broadcasts "
                "(name, spec, status, scheduled_at, started_at, finished_at, created_at) "
                "VALUES (?, ?, 'draft', NULL, NULL, NULL, ?)",
                (normalized["name"], encoded, timestamp),
            )
            new_id = int(cur.lastrowid)
        else:
            existing = _stored_row(c, broadcast_id)
            _check_mutable_status(existing, "changed", ("draft", "scheduled", "paused"))
            if existing[5] is not None:
                raise BroadcastError("conflict", "broadcast has already started")
            if existing[3] != "draft":
                encoded = _frozen(c, normalized)
            c.execute(
                "UPDATE broadcasts SET name = ?, spec = ? WHERE id = ?",
                (normalized["name"], encoded, broadcast_id),
            )
            new_id = broadcast_id
        row = _row(c, new_id)
        assert row is not None
        return _broadcast_shape(row)


def get_broadcast(db: Store, broadcast_id: int) -> dict[str, Any]:
    """Return one broadcast in OpenAPI shape or raise ``not_found``."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    row = db.q1(
        f"SELECT {_BROADCAST_COLUMNS} FROM broadcasts WHERE id = ? AND deleted_at IS NULL",
        (broadcast_id,),
    )
    if row is None:
        raise BroadcastError("not_found", "broadcast not found")
    return _broadcast_shape(row)


def list_broadcasts(
    db: Store, *, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Return broadcasts ordered by id descending with bounded pagination."""
    try:
        limit, offset = _check_page(limit, offset)
    except ContactError as exc:
        raise BroadcastError("invalid_broadcast", str(exc)) from None
    rows = db.q(
        f"SELECT {_BROADCAST_COLUMNS} FROM broadcasts "
        "WHERE deleted_at IS NULL ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [_broadcast_shape(row) for row in rows]


def _check_schedule_at(at: object) -> float:
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        raise BroadcastError(
            "invalid_broadcast", "at must be a finite Unix timestamp"
        )
    try:
        value = float(at)
    except (OverflowError, ValueError):
        raise BroadcastError(
            "invalid_broadcast", "at must be a finite Unix timestamp"
        ) from None
    if not math.isfinite(value):
        raise BroadcastError(
            "invalid_broadcast", "at must be a finite Unix timestamp"
        )
    return value


def validate_schedule(raw: object) -> float:
    """Validate the strict schedule body ``{at: number}`` and return ``at``."""
    if not isinstance(raw, dict):
        raise _validation_error([("", "a schedule request must be a JSON object")])
    errs: list[tuple[str, str]] = []
    _check_fields(errs, "", raw, ("at",), ())
    at: float | None = None
    if "at" in raw:
        value = raw["at"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errs.append(("/at", "at must be a finite Unix timestamp"))
        else:
            try:
                number = float(value)
            except (OverflowError, ValueError):
                errs.append(("/at", "at must be a finite Unix timestamp"))
            else:
                if not math.isfinite(number):
                    errs.append(("/at", "at must be a finite Unix timestamp"))
                else:
                    at = number
    if errs:
        raise _validation_error(errs)
    assert at is not None
    return at


def _stored_row(c: Any, broadcast_id: int) -> Any:
    row = _row(c, broadcast_id)
    if row is None:
        raise BroadcastError("not_found", "broadcast not found")
    return row


def _check_mutable_status(row: Any, action: str, allowed: tuple[str, ...]) -> None:
    if row[3] not in allowed:
        raise BroadcastError(
            "conflict", f"broadcast cannot be {action} in its current state"
        )


def _check_mailings(c: Any) -> None:
    if not mailings.allowed(c):
        raise BroadcastError(mailings.CODE, mailings.MESSAGE)


def _frozen(c: Any, spec: dict[str, Any]) -> str:
    """The stored form of a scheduled broadcast: later changes of its segment do not reach it."""
    return _canonical({**spec, "_audience": _audience_groups(c, spec)})


def schedule_broadcast(
    db: Store,
    broadcast_id: int,
    *,
    at: float,
    now: float,
) -> dict[str, Any]:
    """Freeze a draft and enqueue its single initial fan-out job.

    On one that is already planned another time moves the job, and a paused one
    stays paused; the same time changes nothing.
    """
    broadcast_id = _check_broadcast_id(broadcast_id)
    timestamp = _check_now(now)
    due_at = _check_schedule_at(at)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        _check_mailings(c)
        spec = _decode_spec(row[2])
        status = row[3]
        if status == "scheduled" or (status == "paused" and row[5] is None):
            if row[4] != due_at:
                c.execute("UPDATE broadcasts SET scheduled_at = ? WHERE id = ?", (due_at, broadcast_id))
                c.execute("UPDATE jobs SET due_at = ?, updated_at = ? WHERE dedupe_key = ? AND status = 'pending'",
                          (due_at, timestamp, f"broadcast:{broadcast_id}:fanout:start"))
        elif status == "draft":
            encoded = _frozen(c, validate_broadcast(spec))
            changed = c.execute(
                "UPDATE broadcasts SET name = ?, spec = ?, status = 'scheduled', "
                "scheduled_at = ?, started_at = NULL, finished_at = NULL "
                "WHERE id = ? AND status = 'draft'",
                (spec["name"], encoded, due_at, broadcast_id),
            )
            if changed.rowcount != 1:
                raise BroadcastError(
                    "conflict", "broadcast cannot be scheduled in its current state"
                )
        else:
            raise BroadcastError(
                "conflict", "broadcast cannot be scheduled in its current state"
            )

        try:
            delivery.enqueue(
                c,
                "broadcast_fanout",
                contact_id=None,
                dedupe_key=f"broadcast:{broadcast_id}:fanout:start",
                due_at=due_at,
                now=timestamp,
                params={"broadcast_id": broadcast_id, "cursor": None},
            )
        except EnqueueConflict:
            raise BroadcastError(
                "conflict", "broadcast fan-out conflicts with existing work"
            ) from None
        except EnqueueError:
            raise BroadcastError(
                "conflict", "broadcast fan-out could not be queued"
            ) from None

        return _broadcast_shape(_stored_row(c, broadcast_id))


def pause_broadcast(
    db: Store,
    broadcast_id: int,
    *,
    now: float,
) -> dict[str, Any]:
    """Pause a scheduled/running broadcast while retaining pending jobs."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    _check_now(now)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        if row[3] == "paused":
            return _broadcast_shape(row)
        _check_mutable_status(row, "paused", ("scheduled", "running"))
        changed = c.execute(
            "UPDATE broadcasts SET status = 'paused' "
            "WHERE id = ? AND status IN ('scheduled', 'running')",
            (broadcast_id,),
        )
        if changed.rowcount != 1:
            raise BroadcastError(
                "conflict", "broadcast cannot be paused in its current state"
            )
        return _broadcast_shape(_stored_row(c, broadcast_id))


def resume_broadcast(
    db: Store,
    broadcast_id: int,
    *,
    now: float,
) -> dict[str, Any]:
    """Resume a paused broadcast, restoring scheduled or running state."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    _check_now(now)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        _check_mailings(c)
        status = row[3]
        if status in ("scheduled", "running"):
            return _broadcast_shape(row)
        if status != "paused":
            raise BroadcastError(
                "conflict", "broadcast cannot be resumed in its current state"
            )
        target = "running" if row[5] is not None else "scheduled"
        changed = c.execute(
            "UPDATE broadcasts SET status = ? WHERE id = ? AND status = 'paused'",
            (target, broadcast_id),
        )
        if changed.rowcount != 1:
            raise BroadcastError(
                "conflict", "broadcast cannot be resumed in its current state"
            )
        return _broadcast_shape(_stored_row(c, broadcast_id))


def _cancel_pending_broadcast_jobs(
    c: Any, broadcast_id: int, now: float
) -> None:
    pattern = f"broadcast:{broadcast_id}:*"
    pending = "SELECT id FROM jobs WHERE status='pending' AND dedupe_key GLOB ? AND kind IN ('broadcast_fanout','send_dm')"
    c.execute(
        f"UPDATE messages SET status='cancelled' WHERE status='queued' AND job_id IN ({pending})",
        (pattern,),
    )
    c.execute(
        f"UPDATE jobs SET status='cancelled', updated_at=? WHERE id IN ({pending})", (now, pattern),
    )


def cancel_broadcast(
    db: Store,
    broadcast_id: int,
    *,
    now: float,
) -> dict[str, Any]:
    """Terminally cancel a broadcast and its pending fan-out/send jobs."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    timestamp = _check_now(now)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        status = row[3]
        if status == "cancelled":
            _cancel_pending_broadcast_jobs(c, broadcast_id, timestamp)
            return _broadcast_shape(row)
        _check_mutable_status(
            row, "cancelled", ("draft", "scheduled", "running", "paused")
        )
        changed = c.execute(
            "UPDATE broadcasts SET status = 'cancelled', finished_at = ? "
            "WHERE id = ? AND status IN ('draft', 'scheduled', 'running', 'paused')",
            (timestamp, broadcast_id),
        )
        if changed.rowcount != 1:
            raise BroadcastError(
                "conflict", "broadcast cannot be cancelled in its current state"
            )
        _cancel_pending_broadcast_jobs(c, broadcast_id, timestamp)
        return _broadcast_shape(_stored_row(c, broadcast_id))


def _audience_groups(c: Any, spec: dict[str, Any]) -> list[dict[str, Any]]:
    if "_audience" in spec:
        return spec["_audience"]
    groups: list[dict[str, Any]] = []
    segment_key = spec.get("segment")
    if segment_key is not None:
        row = c.execute(
            "SELECT filters FROM segments WHERE key = ?", (segment_key,)
        ).fetchone()
        if row is None:
            raise BroadcastError("not_found", "segment not found")
        try:
            groups.append(segments._decode_filters(row[0]))
        except ContactError as exc:
            raise BroadcastError(
                "conflict", str(exc) if str(exc) else "stored segment filters are invalid"
            ) from None
    inline = spec.get("filters")
    if inline is not None:
        groups.append(inline)
    return groups


def delete_broadcast(db: Store, broadcast_id: int, *, now: float) -> bool:
    """Hide a broadcast that sends nothing any more; the send log and the send marks stay."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    timestamp = _check_now(now)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        _check_mutable_status(row, "deleted", ("draft", "done", "cancelled", "failed"))
        c.execute("UPDATE broadcasts SET deleted_at = ? WHERE id = ?", (timestamp, broadcast_id))
    return True


def _dry_run_eligible(c: Any, contact_id: str, now: float) -> bool:
    from . import sequence_delivery

    if not mailings.allowed(c):
        return False
    consent = c.execute(
        "SELECT optin FROM contact_optins WHERE contact_id = ?", (contact_id,)
    ).fetchone()
    if consent is None or consent[0] != "in" or has_stopped_bot(c, contact_id):
        return False
    if sequence_delivery._thread_paused(c, contact_id, now):
        return False
    try:
        sequence_delivery._window_deadline(c, contact_id, now)
    except SequenceError:
        return False
    return True


def dry_run_broadcast(
    db: Store,
    broadcast_id: int,
    *,
    now: float,
) -> dict[str, int]:
    """Count matched and currently eligible recipients without any writes."""
    broadcast_id = _check_broadcast_id(broadcast_id)
    current = _check_now(now)

    with db.tx() as c:
        row = _stored_row(c, broadcast_id)
        _decode_spec(row[2])
        groups = _audience_groups(c, json.loads(row[2]))
        matched = 0
        eligible = 0
        after: str | None = None
        while True:
            ids = segments._query_page(
                c, groups, after=after, limit=200, offset=0
            )
            if not ids:
                break
            matched += len(ids)
            for igsid in ids:
                if _dry_run_eligible(c, igsid, current):
                    eligible += 1
            after = ids[-1]
            if len(ids) < 200:
                break
        return {
            "matched": matched,
            "eligible": eligible,
            "excluded": matched - eligible,
        }


__all__ = [
    "BroadcastError",
    "validate_broadcast",
    "validate_schedule",
    "save_broadcast",
    "get_broadcast",
    "list_broadcasts",
    "dry_run_broadcast",
    "schedule_broadcast",
    "pause_broadcast",
    "resume_broadcast",
    "cancel_broadcast",
    "delete_broadcast",
]
