"""Authenticated inbox REST routes for threads, transcripts and human takeover.

Routes are mounted through ``dmtrigger.api.make_server(..., routes=inbox_routes())``.
Pagination bounds, unknown-query rejection and ``ContactError`` conversion are
reused from ``api_contacts``. Message ``after`` and ``before`` are exclusive
message-id cursors applied before ``limit``/``offset``. Manual replies reuse the thread and
request-ID idempotency of ``inbox.manual_reply``; pause and resume run in one
Store transaction so the thread shape reflects the applied takeover.
"""
from __future__ import annotations

from typing import Any

from .api import Request, Response, Route, json_ok
from .api_contacts import (
    DEFAULT_LIMIT,
    DEFAULT_OFFSET,
    MAX_OFFSET,
    _api_error,
    _header_values,
    _parse_bool_param,
    _parse_page_param,
    _reject_unknown_query,
)
from .contacts import ContactError
from .inbox import (
    _require_thread,
    _thread_item,
    add_note,
    create_thread,
    get_thread,
    list_messages,
    list_notes,
    list_threads,
    manual_reply,
    set_pause,
    update_thread,
)

_LIST_THREADS_QUERY_KEYS = frozenset(("limit", "offset", "status", "q", "needs_reply", "contact_id"))
_LIST_MESSAGES_QUERY_KEYS = frozenset(("limit", "offset", "after", "before", "order"))
_LIST_NOTES_QUERY_KEYS = frozenset(("limit", "offset"))
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_CREATE_THREAD_KEYS = frozenset(("contact_id",))
_PATCH_THREAD_KEYS = frozenset(("status", "assignee"))
_REPLY_KEYS = frozenset(("text",))
_PAUSE_KEYS = frozenset(("until",))
_NOTE_KEYS = frozenset(("body",))


def _thread_id(req: Request) -> int:
    return _parse_page_param(
        req.params["thread_id"], name="thread_id", minimum=1, maximum=MAX_OFFSET
    )


def _exact_object(
    req: Request,
    *,
    allowed: frozenset[str],
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    payload = req.json()
    if not isinstance(payload, dict):
        raise ContactError("invalid_contact", "request body must be an object")
    for key in payload:
        if not isinstance(key, str) or key not in allowed:
            raise ContactError("invalid_contact", "unknown field")
    for key in required:
        if key not in payload:
            raise ContactError("invalid_contact", "missing required field")
    return payload


def _page_from_query(
    req: Request, allowed: frozenset[str]
) -> tuple[int, int]:
    _reject_unknown_query(req.query, allowed)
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
    return limit, offset


def _list_threads(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req, _LIST_THREADS_QUERY_KEYS)
        needs_reply = (
            _parse_bool_param(req.query["needs_reply"], name="needs_reply")
            if "needs_reply" in req.query
            else None
        )
        threads = list_threads(
            req.store,
            status=req.query.get("status"),
            q=req.query.get("q"),
            needs_reply=needs_reply,
            contact_id=req.query.get("contact_id"),
            limit=limit,
            offset=offset,
        )
        return json_ok(threads)
    except ContactError as exc:
        raise _api_error(exc) from None


def _create_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        payload = _exact_object(
            req, allowed=_CREATE_THREAD_KEYS, required=("contact_id",)
        )
        thread = create_thread(req.store, payload["contact_id"], now=req.now)
        return json_ok(thread, status=201)
    except ContactError as exc:
        raise _api_error(exc) from None


def _get_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread = get_thread(req.store, _thread_id(req))
        return json_ok(thread)
    except ContactError as exc:
        raise _api_error(exc) from None


def _update_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread_id = _thread_id(req)
        payload = _exact_object(req, allowed=_PATCH_THREAD_KEYS)
        thread = update_thread(req.store, thread_id, payload, now=req.now)
        return json_ok(thread)
    except ContactError as exc:
        raise _api_error(exc) from None


def _list_messages(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req, _LIST_MESSAGES_QUERY_KEYS)
        cursors = {
            name: _parse_page_param(req.query[name], name=name, minimum=0, maximum=MAX_OFFSET)
            for name in ("after", "before")
            if name in req.query
        }
        messages = list_messages(
            req.store,
            _thread_id(req),
            **cursors,
            order=req.query.get("order", "asc"),
            limit=limit,
            offset=offset,
        )
        return json_ok(messages)
    except ContactError as exc:
        raise _api_error(exc) from None


def _reply_to_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread_id = _thread_id(req)
        keys = _header_values(req.headers, "Idempotency-Key")
        if len(keys) != 1:
            raise ContactError(
                "invalid_contact", "Idempotency-Key header must be provided once"
            )
        payload = _exact_object(req, allowed=_REPLY_KEYS, required=("text",))
        message = manual_reply(
            req.store,
            thread_id,
            payload["text"],
            request_id=keys[0],
            now=req.now,
        )
        req.wake()
        return json_ok(message, status=202)
    except ContactError as exc:
        raise _api_error(exc) from None


def _pause_until(req: Request) -> Any:
    if req.body == b"":
        return None
    payload = _exact_object(req, allowed=_PAUSE_KEYS)
    return payload.get("until")


def _change_pause(
    req: Request, thread_id: int, *, paused: bool, until: Any
) -> Response:
    with req.store.tx() as c:
        row = _require_thread(c, thread_id)
        set_pause(c, row[1], paused=paused, until=until, now=req.now)
        return json_ok(_thread_item(c, thread_id))


def _pause_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread_id = _thread_id(req)
        until = _pause_until(req)
        return _change_pause(req, thread_id, paused=True, until=until)
    except ContactError as exc:
        raise _api_error(exc) from None


def _resume_thread(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread_id = _thread_id(req)
        if req.body:
            raise ContactError("invalid_contact", "request body must be empty")
        response = _change_pause(req, thread_id, paused=False, until=None)
        req.wake()
        return response
    except ContactError as exc:
        raise _api_error(exc) from None


def _list_notes(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req, _LIST_NOTES_QUERY_KEYS)
        notes = list_notes(
            req.store, _thread_id(req), limit=limit, offset=offset
        )
        return json_ok(notes)
    except ContactError as exc:
        raise _api_error(exc) from None


def _add_note(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _NO_QUERY_KEYS)
        thread_id = _thread_id(req)
        payload = _exact_object(req, allowed=_NOTE_KEYS, required=("body",))
        note = add_note(req.store, thread_id, payload["body"], now=req.now)
        return json_ok(note, status=201)
    except ContactError as exc:
        raise _api_error(exc) from None


def inbox_routes() -> tuple[Route, ...]:
    """Return the authenticated inbox thread, transcript and takeover routes."""
    return (
        Route("GET", "/api/v1/inbox/threads", "read", _list_threads),
        Route("POST", "/api/v1/inbox/threads", "operator", _create_thread),
        Route("GET", "/api/v1/inbox/threads/{thread_id}", "read", _get_thread),
        Route("PATCH", "/api/v1/inbox/threads/{thread_id}", "operator", _update_thread),
        Route(
            "GET",
            "/api/v1/inbox/threads/{thread_id}/messages",
            "read",
            _list_messages,
        ),
        Route(
            "POST",
            "/api/v1/inbox/threads/{thread_id}/messages",
            "operator",
            _reply_to_thread,
        ),
        Route(
            "POST",
            "/api/v1/inbox/threads/{thread_id}/pause",
            "operator",
            _pause_thread,
        ),
        Route(
            "POST",
            "/api/v1/inbox/threads/{thread_id}/resume",
            "operator",
            _resume_thread,
        ),
        Route(
            "GET",
            "/api/v1/inbox/threads/{thread_id}/notes",
            "read",
            _list_notes,
        ),
        Route(
            "POST",
            "/api/v1/inbox/threads/{thread_id}/notes",
            "operator",
            _add_note,
        ),
    )
