"""Durable analytics events and aggregate overview.

`record` participates in the caller's write transaction: it validates its
arguments, then inserts one row into the migrated `events` table using bound
parameters. A non-null `event_key` is unique; a duplicate insert returns None
and leaves the original row untouched.

`overview` validates its half-open ``[since, until)`` bounds, then runs two SQL
aggregate queries inside one Store transaction so totals and the funnel see the
same snapshot. Raw event rows and metadata are never fetched or returned.
``timeseries``, ``flow_totals`` and ``flow_stats`` use the same bounds and the same
definition of runs, delivered, clicks and errors.
"""
from __future__ import annotations

import json
import math
import unicodedata
from collections.abc import Mapping
from typing import Any

from .contacts import ContactError
from .store import Store

RUN_STARTED = "run_started"
NODE_VISITED = "node_visited"
MESSAGE_DELIVERED = "message_delivered"
MESSAGE_FAILED = "message_failed"
MESSAGE_EXPIRED = "message_expired"
MESSAGE_UNCONFIRMED = "message_unconfirmed"
BUTTON_CLICKED = "button_clicked"
LINK_CLICKED = "link_clicked"        # the first press of one link button by one person (links.py)
RUN_FAILED = "run_failed"
PAYMENT_PAID = "payment_paid"         # a payment service confirmed an order (payments.py)
# Only for runs that passed a random split before, as goals to compare its branches by (variants.py)
SPLIT_TAG = "split_tag"
SPLIT_FINISHED = "split_finished"
CONTACT_CREATED = "contact_created"
ANSWER_RECEIVED = "answer_received"     # a question got a fitting answer; the text itself is only in the messages
FLOW_COMPLETED = "flow_completed"

_ERROR_TYPES = (MESSAGE_FAILED, MESSAGE_EXPIRED, MESSAGE_UNCONFIRMED, RUN_FAILED)
_FUNNEL_TYPES = (
    NODE_VISITED,
    MESSAGE_DELIVERED,
    MESSAGE_FAILED,
    MESSAGE_EXPIRED,
    MESSAGE_UNCONFIRMED,
    BUTTON_CLICKED,
    RUN_FAILED,
)
_COUNTERS = {
    RUN_STARTED: "runs",
    MESSAGE_DELIVERED: "delivered",
    BUTTON_CLICKED: "clicks",
    **dict.fromkeys(_ERROR_TYPES, "errors"),
}
BUCKET_SECONDS = {"hour": 3600, "day": 86400}
MAX_BUCKETS = 400
MIN_TZ_OFFSET, MAX_TZ_OFFSET = -720, 840
_TYPE_CAP = 64
_OPTIONAL_CAP = 255
_BAD_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Zl", "Zp"))

_TOTALS_SQL = (
    "SELECT "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type IN (?, ?, ?, ?) THEN 1 ELSE 0 END), 0) "
    "FROM events WHERE at >= ? AND at < ?"
)

_FUNNEL_SQL = (
    "SELECT flow_id, node_id, "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type = ? THEN 1 ELSE 0 END), 0), "
    " COALESCE(SUM(CASE WHEN type IN (?, ?, ?, ?) THEN 1 ELSE 0 END), 0) "
    "FROM events "
    "WHERE flow_id IS NOT NULL AND at >= ? AND at < ? "
    " AND type IN (?, ?, ?, ?, ?, ?, ?) "
    "GROUP BY flow_id, node_id "
    "ORDER BY flow_id ASC, node_id ASC"
)

# Opened links are counted in runs, so three links or a loop make nobody three people.
_OPENS = (
    "WITH opens AS (SELECT flow_id, node_id, button_id, COALESCE(json_extract(meta, '$.group'), -id) AS run, "
    "json_extract(meta, '$.started_at') AS started FROM events WHERE type = :type AND at >= :start AND at < :end) "
)


def _check_utf8(value: str, field: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ContactError("invalid_contact", f"{field} contains invalid Unicode") from None
    return value


def _check_timestamp(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContactError("invalid_contact", f"{field} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise ContactError("invalid_contact", f"{field} must be a finite number") from None
    if not math.isfinite(number):
        raise ContactError("invalid_contact", f"{field} must be a finite number")
    return number


def _check_type(value: object) -> str:
    if not isinstance(value, str):
        raise ContactError("invalid_contact", "event type must be a string")
    if len(value) > _TYPE_CAP:
        raise ContactError("invalid_contact", f"event type must be at most {_TYPE_CAP} characters")
    if not value.strip():
        raise ContactError("invalid_contact", "event type must be nonempty")
    _check_utf8(value, "event type")
    if any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in value):
        raise ContactError("invalid_contact", "event type contains control characters")
    return value


def _check_optional(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContactError("invalid_contact", f"{field} must be a string or null")
    if len(value) > _OPTIONAL_CAP:
        raise ContactError("invalid_contact", f"{field} must be at most {_OPTIONAL_CAP} characters")
    _check_utf8(value, field)
    if any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in value):
        raise ContactError("invalid_contact", f"{field} contains control characters")
    return value


def _clean_json_value(value: object, field: str) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ContactError("invalid_contact", f"{field} values must be finite")
        return value
    if isinstance(value, str):
        return _check_utf8(value, field)
    if isinstance(value, (list, tuple)):
        return [_clean_json_value(item, field) for item in value]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ContactError("invalid_contact", f"{field} keys must be strings")
            _check_utf8(key, field)
            out[key] = _clean_json_value(item, field)
        return out
    raise ContactError("invalid_contact", f"{field} must contain only JSON values")


def _encode_meta(meta: object) -> str:
    if meta is None:
        return "{}"
    if not isinstance(meta, Mapping):
        raise ContactError("invalid_contact", "meta must be a JSON object")
    try:
        clean = _clean_json_value(meta, "meta")
        encoded = json.dumps(
            clean,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        encoded.encode("utf-8")
    except RecursionError:
        raise ContactError("invalid_contact", "meta must contain only JSON values") from None
    except (TypeError, ValueError, OverflowError, UnicodeEncodeError):
        raise ContactError("invalid_contact", "meta must be valid JSON") from None
    return encoded


def record(c: Any, type: str, *, at: float, contact_id: Any = None, flow_id: Any = None,
           node_id: Any = None, button_id: Any = None, meta: Any = None,
           event_key: Any = None) -> int | None:
    """Insert one durable event on the caller's connection; dedupe by event_key.

    An event of a run that has a group (see variants.py) gets the same group.
    """
    clean_type = _check_type(type)
    clean_at = _check_timestamp(at, "at")
    clean_contact = _check_optional(contact_id, "contact_id")
    clean_flow = _check_optional(flow_id, "flow_id")
    clean_node = _check_optional(node_id, "node_id")
    clean_button = _check_optional(button_id, "button_id")
    clean_key = _check_optional(event_key, "event_key")
    encoded_meta = _encode_meta(meta)
    group, run_id = (meta.get("group"), meta.get("run_id")) if meta else (None, None)

    cur = c.execute(
        "INSERT INTO events "
        "(event_key, at, type, contact_id, flow_id, node_id, button_id, meta, run_group) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, (SELECT run_group FROM flow_runs WHERE id = ?))) "
        "ON CONFLICT(event_key) DO NOTHING",
        (clean_key, clean_at, clean_type, clean_contact, clean_flow,
         clean_node, clean_button, encoded_meta, group, run_id),
    )
    if cur.rowcount != 1:
        return None
    return int(cur.lastrowid)


def _check_range(since: object, until: object) -> tuple[float, float]:
    start = _check_timestamp(since, "since")
    end = _check_timestamp(until, "until")
    if start > end:
        raise ContactError("invalid_contact", "since must not be greater than until")
    return start, end


def overview(db: Store, *, since: float, until: float) -> dict[str, Any]:
    """Return the OpenAPI Overview for events in the half-open [since, until)."""
    start, end = _check_range(since, until)

    with db.tx() as c:
        totals = c.execute(
            _TOTALS_SQL,
            (
                RUN_STARTED,
                MESSAGE_DELIVERED,
                BUTTON_CLICKED,
                *_ERROR_TYPES,
                start,
                end,
            ),
        ).fetchone()
        assert totals is not None
        runs = int(totals[0])
        delivered = int(totals[1])
        clicks = int(totals[2])
        errors = int(totals[3])

        funnel_rows = c.execute(
            _FUNNEL_SQL,
            (
                NODE_VISITED,
                MESSAGE_DELIVERED,
                BUTTON_CLICKED,
                *_ERROR_TYPES,
                start,
                end,
                *_FUNNEL_TYPES,
            ),
        ).fetchall()
        opened = c.execute(
            _OPENS + "SELECT flow_id, COUNT(DISTINCT run), "
            "COUNT(DISTINCT CASE WHEN started >= :start AND started < :end THEN run END) "
            "FROM opens WHERE flow_id IS NOT NULL GROUP BY flow_id ORDER BY flow_id",
            {"type": LINK_CLICKED, "start": start, "end": end},
        ).fetchall()

    funnel = [
        {
            "flow_id": row[0],
            "node_id": row[1],
            "visits": int(row[2]),
            "delivered": int(row[3]),
            "clicks": int(row[4]),
            "errors": int(row[5]),
        }
        for row in funnel_rows
    ]
    ctr = (clicks / delivered) if delivered else 0.0
    return {
        "runs": runs,
        "delivered": delivered,
        "errors": errors,
        "clicks": clicks,
        "ctr": ctr,
        "funnel": funnel,
        # of_started: how many of them started the flow in the same period, the only ones to compare with `runs`
        "opened": {row[0]: {"people": row[1], "of_started": row[2]} for row in opened},
    }


def _placeholders(items: Any) -> str:
    return ",".join("?" * len(items))


def timeseries(db: Store, *, since: float, until: float, bucket: str = "day",
               tz_offset_min: int = 0) -> list[dict[str, Any]]:
    """Count events and new contacts of [since, until) per local hour or day, empty buckets included.

    ``tz_offset_min`` is added to UTC to get local time. ``at`` is the bucket start, so
    the first one may be earlier than ``since``.
    """
    start, end = _check_range(since, until)
    size = BUCKET_SECONDS.get(bucket) if isinstance(bucket, str) else None
    if size is None:
        raise ContactError("invalid_contact", "bucket must be day or hour")
    if type(tz_offset_min) is not int or not MIN_TZ_OFFSET <= tz_offset_min <= MAX_TZ_OFFSET:
        raise ContactError(
            "invalid_contact", f"tz_offset_min must be between {MIN_TZ_OFFSET} and {MAX_TZ_OFFSET}")
    if start == end:
        return []
    offset = tz_offset_min * 60
    first = math.floor((start + offset) / size)
    count = math.ceil((end + offset) / size) - first
    if count > MAX_BUCKETS:
        raise ContactError("invalid_contact", f"the period must have at most {MAX_BUCKETS} buckets")
    origin = first * size - offset
    buckets = [
        {"at": origin + index * size, "runs": 0, "delivered": 0, "clicks": 0, "errors": 0, "new_contacts": 0}
        for index in range(count)
    ]
    position = "CAST((at - ?) / ? AS INTEGER)"
    span = (float(origin), float(size), start, end)
    with db.tx() as c:
        events = c.execute(
            f"SELECT {position} AS position, type, COUNT(*) FROM events "
            f"WHERE at >= ? AND at < ? AND type IN ({_placeholders(_COUNTERS)}) GROUP BY position, type",
            (*span, *_COUNTERS),
        ).fetchall()
        arrivals = c.execute(
            f"SELECT {position} AS position, COUNT(*) FROM contact_arrivals "
            "WHERE at >= ? AND at < ? GROUP BY position",
            span,
        ).fetchall()
    for index, event_type, total in events:
        buckets[index][_COUNTERS[event_type]] += total
    for index, total in arrivals:
        buckets[index]["new_contacts"] = total
    return buckets


def _empty_totals() -> dict[str, int]:
    return {"runs": 0, "delivered": 0, "clicks": 0, "errors": 0}


def flow_totals(db: Store, flow_ids: list[str], *, since: float, until: float) -> dict[str, dict[str, int]]:
    """Return runs, delivered, clicks and errors of every given flow with one query."""
    start, end = _check_range(since, until)
    totals = {flow_id: _empty_totals() for flow_id in flow_ids}
    if not totals:
        return totals
    rows = db.q(
        f"SELECT flow_id, type, COUNT(*) FROM events WHERE flow_id IN ({_placeholders(totals)}) "
        "AND at >= ? AND at < ? GROUP BY flow_id, type",
        (*totals, start, end),
    )
    for flow_id, event_type, count in rows:
        if event_type in _COUNTERS:
            totals[flow_id][_COUNTERS[event_type]] += count
    return totals


def flow_stats(db: Store, flow_id: str, *, since: float, until: float) -> dict[str, Any]:
    """Return the flow totals and the same numbers per node; nodes without events are absent.

    ``opened`` counts people, not presses: a start of the flow counts once, however many links were opened in it.
    ``links`` has the same for every link button.
    """
    start, end = _check_range(since, until)
    rows = db.q(
        "SELECT node_id, button_id, type, COUNT(*) FROM events "
        "WHERE flow_id = ? AND at >= ? AND at < ? GROUP BY node_id, button_id, type "
        "ORDER BY node_id, button_id",
        (flow_id, start, end),
    )
    opened = db.q(
        _OPENS + ", mine AS (SELECT * FROM opens WHERE flow_id = :flow) "
        "SELECT NULL, NULL, COUNT(DISTINCT run) FROM mine "
        "UNION ALL SELECT node_id, NULL, COUNT(DISTINCT run) FROM mine GROUP BY node_id "
        "UNION ALL SELECT node_id, button_id, COUNT(DISTINCT run) FROM mine GROUP BY node_id, button_id",
        {"flow": flow_id, "type": LINK_CLICKED, "start": start, "end": end},
    )
    people = {(node_id, button_id): count for node_id, button_id, count in opened}
    totals = _empty_totals()
    nodes: dict[str, dict[str, Any]] = {}

    def of(node_id: str) -> dict[str, Any]:
        return nodes.setdefault(node_id, {
            "visits": 0, "delivered": 0, "clicks": 0, "opened": people.get((node_id, None), 0), "errors": 0,
            "buttons": {}, "links": {}})

    for (node_id, button_id), count in people.items():
        if button_id is not None:
            of(node_id)["links"][button_id] = count
    for node_id, button_id, event_type, count in rows:
        counter = "visits" if event_type == NODE_VISITED else _COUNTERS.get(event_type)
        if counter is None:
            continue
        if counter != "visits":
            totals[counter] += count
        if node_id is None or counter == "runs":
            continue
        node = of(node_id)
        node[counter] += count
        if counter == "clicks" and button_id is not None:
            node["buttons"][button_id] = node["buttons"].get(button_id, 0) + count
    return {**totals, "opened": people[None, None], "nodes": nodes}
