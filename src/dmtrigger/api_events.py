"""Authenticated SSE stream of durable events.

The stream is mounted through the normal ``Route`` interface used by
``dmtrigger.api``. It reads committed rows from the Store ``events`` table in
ascending id pages of at most 100, never holds the Store lock during socket
writes or idle waits, and releases its independent stream slot in all exit
paths. Only notification-safe event fields are emitted; arbitrary ``meta`` and
``event_key`` values are never sent so raw input and secrets cannot leak.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from typing import Any

from . import analytics, mailings
from .api import APIError, Request, Response, Route, StreamResponse, json_ok
from .api_contacts import DEFAULT_LIMIT, MAX_OFFSET, _parse_page_param, _reject_unknown_query
from .api_observability import _parse_timestamp
from .api_tokens import is_live
from .contacts import ContactError, _check_id
from .flow_dispatch import dispatch
from .flow_runs import _canonical_json, _check_event_string

STREAM_PATH = "/api/v1/events/stream"
SSE_CONTENT_TYPE = "text/event-stream; charset=utf-8"
HEARTBEAT_FRAME = b": heartbeat\n\n"

MAX_STREAMS = 8
MAX_STREAMS_PER_KEY = 2
MAX_STREAMS_PER_PERSON = 4    # with all keys that one key elsewhere or one e-mail of the profile has brought here
WAIT_FOR_PLACE = 1.0         # a page that is loaded again comes back before its old stream has ended
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 100
DEFAULT_IDLE_WAIT = 0.25
DEFAULT_HEARTBEAT_INTERVAL = 15.0
DEFAULT_MAX_LIFETIME = 60.0

INT64_MAX = (1 << 63) - 1
_CURSOR_RE = re.compile(r"[0-9]+")

# Why a message failed, by the codes of the refused send (docs/meta-protocol.md, section 4).
_OUTCOME_REASONS = {"token": "not_connected", "thread_refused": "thread_refused",
                    "not_allowed": "user_unavailable", "too_long": "too_long"}
_SUBCODE_REASONS = {
    2018028: "window_closed",
    2534022: "window_closed",
    2018001: "user_unavailable",
    2534025: "comment_not_eligible",
    2534037: "other_app",
}


def event_routes() -> tuple[Route, ...]:
    return (
        Route("GET", "/api/v1/events", "read", _list_events),
        Route("POST", "/api/v1/events", "write", _create_external_event),
    )


def _hidden_type(req: Request) -> str:
    """Who has paid is not for a key that only looks, like the list of payments (api_payments.py)."""
    return "" if (req.caller or {}).get("role") in ("operator", "editor", "owner") else analytics.PAYMENT_PAID


def _failure_reason(result: str) -> str:
    """Name a stored job result by a fixed word; nothing of the stored text is passed on."""
    if result == "not sent after retries":
        return "not_sent"
    try:
        stored = json.loads(result)
    except ValueError:
        return "internal_error"                      # our own refusal: invalid params, an exception and so on
    if not isinstance(stored, dict):
        return "internal_error"
    code, subcode, outcome = stored.get("code"), stored.get("sub"), stored.get("outcome")
    if outcome in _OUTCOME_REASONS:
        return _OUTCOME_REASONS[outcome]
    if subcode in _SUBCODE_REASONS:
        return _SUBCODE_REASONS[subcode]
    if code == 551:
        return "user_unavailable"
    if code == 10 or isinstance(code, int) and 200 <= code <= 299:
        return "no_permission"
    return "rejected"


def _failure_reasons(store: Any, rows: list[Any]) -> dict[int, str]:
    """Reasons by event id; events without a recorded job result are absent."""
    jobs = {row["id"]: int(row["event_key"].split(":")[1]) for row in rows
            if row["type"] == analytics.MESSAGE_FAILED and re.fullmatch(r"job:[0-9]{1,18}:failed", row["event_key"] or "")}
    if not jobs:
        return {}
    results = dict(map(tuple, store.q(
        f"SELECT id, result FROM jobs WHERE status = 'failed' AND id IN ({','.join('?' for _ in jobs)})",
        tuple(jobs.values()),
    )))
    return {event_id: _failure_reason(results[job_id]) for event_id, job_id in jobs.items() if results.get(job_id)}


def _list_events(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, {"limit", "offset", "after", "type", "from", "to"})
        limit = _parse_page_param(req.query.get("limit", str(DEFAULT_LIMIT)),
                                  name="limit", minimum=1, maximum=200)
        offset = _parse_page_param(req.query.get("offset", "0"), name="offset",
                                   minimum=0, maximum=MAX_OFFSET)
        after = _parse_page_param(req.query.get("after", "0"), name="after",
                                  minimum=0, maximum=INT64_MAX)
        event_type = req.query.get("type")
        if event_type is not None:
            _check_event_string(event_type, "type")
        since = _parse_timestamp(req.query["from"], "from") if "from" in req.query else None
        until = _parse_timestamp(req.query["to"], "to") if "to" in req.query else None
        if since is not None and until is not None:
            analytics._check_range(since, until)
    except ContactError as exc:
        raise APIError(400, "invalid_query", str(exc)) from None
    filters = [("id>?", after), ("type<>?", _hidden_type(req)), ("type=?", event_type), ("at>=?", since), ("at<?", until)]
    filters = [(clause, value) for clause, value in filters if value is not None]
    rows = req.store.q(
        "SELECT id, event_key, at, type, contact_id, flow_id, node_id, button_id, meta FROM events "
        f"WHERE {' AND '.join(clause for clause, _ in filters)} ORDER BY id LIMIT ? OFFSET ?",
        (*(value for _, value in filters), limit, offset),
    )
    reasons = _failure_reasons(req.store, rows)
    events = []
    for row in rows:
        event = dict(row)
        del event["event_key"]
        event["meta"] = {} if event["type"] in ("external_event", "contact_send") else json.loads(event["meta"])
        if event["id"] in reasons:
            event["meta"]["reason"] = reasons[event["id"]]
        events.append(event)
    return json_ok(events)


def _create_external_event(req: Request) -> Response:
    raw = req.json()
    if req.query or not isinstance(raw, dict) or raw.keys() - {"id", "name", "contact_id", "data"}:
        raise APIError(422, "invalid_event", "Expected id, name, contact_id and optional data")
    try:
        event_id = "external:" + _check_event_string(raw.get("id"), "id")
        if len(event_id) > 255:
            raise ContactError("invalid_event", "Event id is too long")
        name = _check_event_string(raw.get("name"), "name")
        contact_id = _check_id(raw.get("contact_id"))
        data = raw.get("data", {})
        if not isinstance(data, dict):
            raise ContactError("invalid_event", "Event data must be an object")
        identity = {"name": name, "contact_id": contact_id, "data": data}
        fingerprint = hashlib.sha256(_canonical_json(identity).encode("utf-8")).hexdigest()
        now = req.now
        with req.store.tx() as c:
            previous = c.execute("SELECT meta FROM events WHERE event_key=?", (event_id,)).fetchone()
            if previous is not None:
                receipt = json.loads(previous[0])
                if receipt["fingerprint"] != fingerprint:
                    raise APIError(409, "conflict", "Event id already belongs to a different event")
                return json_ok({"id": event_id, "runs_started": receipt["runs_started"]}, status=202)
            exists = c.execute("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                               (contact_id,)).fetchone()
            if exists is None:
                raise APIError(404, "not_found", "Contact not found")
            event = {**identity, "id": event_id, "type": "external_event", "at": now}
            runs = dispatch(c, event, now=now, outside=True)
            analytics.record(c, "external_event", at=now, contact_id=contact_id, event_key=event_id,
                             meta={"fingerprint": fingerprint, "runs_started": runs})
    except ContactError as exc:
        raise APIError(422, "invalid_event", str(exc)) from None
    except mailings.Refused as exc:                  # not recorded: the same event may come again later
        raise APIError(409, exc.code, str(exc)) from None
    if runs:
        req.wake()
    return json_ok({"id": event_id, "runs_started": runs}, status=202)


def _positive_float(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive finite number") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


def _header_values(headers: Any, name: str) -> list[str]:
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        return [str(value) for value in getter(name)]
    if not hasattr(headers, "items"):
        return []
    values: list[str] = []
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            if isinstance(value, (list, tuple)):
                values.extend(str(item) for item in value)
            else:
                values.append(str(value))
    return values


def parse_last_event_id(headers: Any) -> int | None:
    """Return the exclusive replay cursor (None when absent).

    The cursor must be a single nonnegative ASCII decimal integer within the
    SQLite signed 64-bit range. Long digit strings are bounded by comparison
    before conversion so malformed input cannot become a 500.
    """
    values = _header_values(headers, "Last-Event-ID")
    if not values:
        return None
    if len(values) != 1:
        raise APIError(400, "invalid_request", "Invalid Last-Event-ID")
    raw = values[0].strip(" \t")
    if not raw or not _CURSOR_RE.fullmatch(raw):
        raise APIError(400, "invalid_request", "Invalid Last-Event-ID")
    digits = raw.lstrip("0") or "0"
    limit = str(INT64_MAX)
    if len(digits) > len(limit) or (len(digits) == len(limit) and digits > limit):
        raise APIError(400, "invalid_request", "Invalid Last-Event-ID")
    return int(digits)


def _start_cursor(req: Request) -> tuple[int, bool]:
    """The exclusive cursor to start after, and whether it is the current end of the stream.

    A reconnecting browser repeats the first URL, so its ``Last-Event-ID`` wins over ``after``.
    """
    try:
        _reject_unknown_query(req.query, {"after"})
        after = _parse_page_param(req.query["after"], name="after", minimum=0,
                                  maximum=INT64_MAX) if "after" in req.query else None
    except ContactError as exc:
        raise APIError(400, "invalid_query", str(exc)) from None
    cursor = parse_last_event_id(req.headers)
    if cursor is None:
        cursor = after
    if cursor is not None:
        return cursor, False
    return int(req.store.q1("SELECT COALESCE(MAX(id), 0) FROM events")[0]), True


def _fetch_events(store: Any, after_id: int, limit: int, hidden: str = "") -> list[dict[str, Any]]:
    rows = store.q(
        "SELECT id, at, type, contact_id, flow_id, node_id, button_id "
        "FROM events WHERE id > ? AND type <> ? ORDER BY id ASC LIMIT ?",
        (after_id, hidden, int(limit)),
    )
    return [
        {
            "id": row["id"],
            "at": row["at"],
            "type": row["type"],
            "contact_id": row["contact_id"],
            "flow_id": row["flow_id"],
            "node_id": row["node_id"],
            "button_id": row["button_id"],
        }
        for row in rows
    ]


def _encode_event(record: dict[str, Any]) -> bytes:
    payload = json.dumps(
        record, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return f"id: {record['id']}\ndata: {payload}\n\n".encode("utf-8")


def _event_frames(
    req: Request,
    cursor: int,
    *,
    announce: bool,
    idle_wait: float,
    heartbeat_interval: float,
    max_lifetime: float,
    page_size: int,
):
    shutdown = req.shutdown_event or threading.Event()
    started = time.monotonic()
    deadline = started + max_lifetime
    key_id = req.caller["id"]
    last_sent = started
    if announce:
        # an id without data fires no event, but a client that reconnects before the first event resumes from here
        yield f"id: {cursor}\n\n".encode("ascii")
    while not shutdown.is_set() and not req.gone():
        now = time.monotonic()
        if now >= deadline:
            return
        # Drain available rows in bounded pages. Store.q releases its lock
        # before returning rows, so neither the fetch nor the yields below hold
        # the DB mutex or a transaction across socket writes or idle waits.
        while True:
            if shutdown.is_set() or time.monotonic() >= deadline:
                return
            records = _fetch_events(req.store, cursor, page_size, _hidden_type(req))
            # The key was checked once, when the stream began. After the events, so that none newer than its end goes out.
            key = req.store.q1("SELECT revoked_at, expires_at FROM api_tokens WHERE id=?", (key_id,))
            if not is_live(key, req.now + time.monotonic() - started):
                return
            if not records:
                break
            for record in records:
                if shutdown.is_set() or time.monotonic() >= deadline:
                    return
                cursor = record["id"]
                yield _encode_event(record)
                last_sent = time.monotonic()
            if len(records) < page_size:
                break
        now = time.monotonic()
        if now >= deadline or shutdown.is_set():
            return
        elapsed = now - last_sent
        if elapsed >= heartbeat_interval:
            yield HEARTBEAT_FRAME
            last_sent = time.monotonic()
            continue
        wait_for = min(idle_wait, deadline - now, heartbeat_interval - elapsed)
        if wait_for > 0:
            shutdown.wait(wait_for)


def events_stream_route(
    *,
    idle_wait: float = DEFAULT_IDLE_WAIT,
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
    max_lifetime: float = DEFAULT_MAX_LIFETIME,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_streams: int = MAX_STREAMS,
) -> Route:
    """Build the GET ``/api/v1/events/stream`` route (read scope).

    The independent stream cap lives on the returned route instance so one
    server's 8 SSE streams cannot exhaust the ordinary HTTP connection budget.
    """
    idle_wait = _positive_float(idle_wait, "idle_wait")
    heartbeat_interval = _positive_float(heartbeat_interval, "heartbeat_interval")
    max_lifetime = _positive_float(max_lifetime, "max_lifetime")
    try:
        limit = int(page_size)
        max_streams = int(max_streams)
    except (TypeError, ValueError):
        raise ValueError("page_size and max_streams must be positive integers") from None
    if limit < 1:
        raise ValueError("page_size must be a positive integer")
    limit = min(limit, MAX_PAGE_SIZE)
    if max_streams < 1:
        raise ValueError("max_streams must be a positive integer")

    held: dict[int, int] = {}                   # open streams of each key
    persons: dict[tuple[str, int], int] = {}
    places = threading.Condition()

    def take(key_id: int, person: tuple[str, int] | None, by: int) -> None:
        for counts, who in ((held, key_id), (persons, person)):
            if who is not None:
                counts[who] = counts.get(who, 0) + by
                if not counts[who]:
                    del counts[who]

    def full(key_id: int, person: tuple[str, int] | None) -> bool:
        return held.get(key_id, 0) >= MAX_STREAMS_PER_KEY or persons.get(person, 0) >= MAX_STREAMS_PER_PERSON

    def release(key_id: int, person: tuple[str, int] | None) -> None:
        with places:
            take(key_id, person, -1)
            places.notify_all()

    def handler(req: Request) -> StreamResponse:
        cursor, at_end = _start_cursor(req)
        key_id = req.caller["id"]
        person = (req.caller["issuer_url"], req.caller["issuer_key"]) if req.caller["issuer"] is not None else None
        with places:
            if sum(held.values()) < max_streams:
                places.wait_for(lambda: not full(key_id, person), WAIT_FOR_PLACE)
            if sum(held.values()) >= max_streams:
                raise APIError(
                    503,
                    "service_unavailable",
                    "Too many event streams",
                    headers={"Retry-After": "1"},
                )
            if full(key_id, person):
                raise APIError(
                    429,
                    "rate_limited",
                    "Too many event streams with this key",
                    headers={"Retry-After": "1"},
                )
            take(key_id, person, 1)
        try:
            frames = _event_frames(
                req,
                cursor,
                announce=at_end,
                idle_wait=idle_wait,
                heartbeat_interval=heartbeat_interval,
                max_lifetime=max_lifetime,
                page_size=limit,
            )
            return StreamResponse(
                status=200,
                content_type=SSE_CONTENT_TYPE,
                chunks=frames,
                headers={
                    "Cache-Control": "no-store",
                    "X-Accel-Buffering": "no",
                },
                on_close=lambda: release(key_id, person),
            )
        except BaseException:
            release(key_id, person)
            raise

    return Route("GET", STREAM_PATH, "read", handler)
