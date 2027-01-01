"""Authenticated REST routes for broadcasts and their controls.

Routes are injected through ``dmtrigger.api.make_server(..., routes=broadcast_routes())``
and delegate persistence, validation and state transitions to ``broadcasts``.
Reads and dry-run require ``read`` and mutations require ``write``. Only the
documented ``limit``/``offset`` query parameters are accepted on the collection;
every item and control route rejects query parameters and unexpected bodies.
Pagination reuses the bounded ASCII decimal parser and query guard from
``api_contacts``. Invalid bodies, IDs and queries map to HTTP 400, missing
broadcasts and segments to 404 and invalid transitions to 409. Scheduling
accepts a strict ``{at: number}`` body; dry-run is read-only and never queues
or mutates. Resume and schedule wake the worker after a committed change.
"""
from __future__ import annotations

from . import mailings
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import (
    DEFAULT_LIMIT,
    DEFAULT_OFFSET,
    MAX_OFFSET,
    _parse_page_param,
    _reject_unknown_query,
)
from .broadcasts import (
    BroadcastError,
    cancel_broadcast,
    delete_broadcast,
    dry_run_broadcast,
    get_broadcast,
    list_broadcasts,
    pause_broadcast,
    resume_broadcast,
    save_broadcast,
    schedule_broadcast,
    validate_schedule,
)
from .contacts import ContactError

BROADCASTS_PATH = "/api/v1/broadcasts"
BROADCAST_PATH = "/api/v1/broadcasts/{broadcast_id}"
DRY_RUN_PATH = "/api/v1/broadcasts/{broadcast_id}/dry-run"
SCHEDULE_PATH = "/api/v1/broadcasts/{broadcast_id}/schedule"
PAUSE_PATH = "/api/v1/broadcasts/{broadcast_id}/pause"
RESUME_PATH = "/api/v1/broadcasts/{broadcast_id}/resume"
CANCEL_PATH = "/api/v1/broadcasts/{broadcast_id}/cancel"

_LIST_QUERY_KEYS = frozenset(("limit", "offset"))
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_STATUS_BY_CODE = {
    "invalid_broadcast": 400,
    "not_found": 404,
    "conflict": 409,
    mailings.CODE: 409,
}


def _api_error(exc: BroadcastError) -> APIError:
    code = exc.code if exc.code in _STATUS_BY_CODE else "invalid_broadcast"
    status = _STATUS_BY_CODE[code]
    message = exc.message if exc.code == code and exc.message else "Invalid broadcast request"
    details = exc.details if code == exc.code else []
    return APIError(status, code, message, details)


def _invalid_broadcast(exc: ContactError, default: str) -> BroadcastError:
    message = str(exc) if str(exc) else default
    return BroadcastError("invalid_broadcast", message)


def _check_query(req: Request, allowed: frozenset[str]) -> None:
    try:
        _reject_unknown_query(req.query, allowed)
    except ContactError as exc:
        raise _invalid_broadcast(exc, "Invalid broadcast request") from None


def _page_from_query(req: Request) -> tuple[int, int]:
    _check_query(req, _LIST_QUERY_KEYS)
    try:
        limit = (
            _parse_page_param(req.query["limit"], name="limit", minimum=1, maximum=200)
            if "limit" in req.query
            else DEFAULT_LIMIT
        )
        offset = (
            _parse_page_param(
                req.query["offset"], name="offset", minimum=0, maximum=MAX_OFFSET
            )
            if "offset" in req.query
            else DEFAULT_OFFSET
        )
    except ContactError as exc:
        raise _invalid_broadcast(exc, "Invalid broadcast request") from None
    return limit, offset


def _parse_broadcast_id(raw: object) -> int:
    try:
        return _parse_page_param(
            raw, name="broadcast_id", minimum=1, maximum=MAX_OFFSET
        )
    except ContactError as exc:
        raise _invalid_broadcast(exc, "invalid broadcast id") from None


def _check_no_body(req: Request) -> None:
    if req.body:
        raise BroadcastError("invalid_broadcast", "request body must be empty")


def _list_broadcast(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req)
        return json_ok(list_broadcasts(req.store, limit=limit, offset=offset))
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _create_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        broadcast = save_broadcast(req.store, req.json(), now=req.now)
        return json_ok(broadcast, status=201)
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _get_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        return json_ok(get_broadcast(req.store, broadcast_id))
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _update_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        payload = req.json()
        broadcast = save_broadcast(
            req.store, payload, broadcast_id=broadcast_id, now=req.now
        )
        return json_ok(broadcast)
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _dry_run_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        result = dry_run_broadcast(req.store, broadcast_id, now=req.now)
        return json_ok(result)
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _schedule_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        at = validate_schedule(req.json())
        broadcast = schedule_broadcast(
            req.store, broadcast_id, at=at, now=req.now
        )
    except BroadcastError as exc:
        raise _api_error(exc) from None
    req.wake()
    return json_ok(broadcast, status=202)


def _pause_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        broadcast = pause_broadcast(req.store, broadcast_id, now=req.now)
        return json_ok(broadcast)
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _resume_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        broadcast = resume_broadcast(req.store, broadcast_id, now=req.now)
    except BroadcastError as exc:
        raise _api_error(exc) from None
    req.wake()
    return json_ok(broadcast)


def _cancel_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        broadcast = cancel_broadcast(req.store, broadcast_id, now=req.now)
        return json_ok(broadcast)
    except BroadcastError as exc:
        raise _api_error(exc) from None


def _delete_broadcast(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        broadcast_id = _parse_broadcast_id(req.params["broadcast_id"])
        return json_ok({"deleted": delete_broadcast(req.store, broadcast_id, now=req.now)})
    except BroadcastError as exc:
        raise _api_error(exc) from None


def broadcast_routes() -> tuple[Route, ...]:
    """Return authenticated broadcast draft and control routes."""
    return (
        Route("GET", BROADCASTS_PATH, "read", _list_broadcast),
        Route("POST", BROADCASTS_PATH, "write", _create_broadcast, log="broadcast"),
        Route("GET", BROADCAST_PATH, "read", _get_broadcast),
        Route("PUT", BROADCAST_PATH, "write", _update_broadcast, log="broadcast"),
        Route("DELETE", BROADCAST_PATH, "write", _delete_broadcast, log="broadcast"),
        Route("POST", DRY_RUN_PATH, "read", _dry_run_broadcast),
        Route("POST", SCHEDULE_PATH, "write", _schedule_broadcast, log="broadcast"),
        Route("POST", PAUSE_PATH, "write", _pause_broadcast, log="broadcast"),
        Route("POST", RESUME_PATH, "write", _resume_broadcast, log="broadcast"),
        Route("POST", CANCEL_PATH, "write", _cancel_broadcast, log="broadcast"),
    )
