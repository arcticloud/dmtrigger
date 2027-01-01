"""Authenticated REST routes for sequences and their contact subscriptions.

Routes are injected through ``dmtrigger.api.make_server(..., routes=sequence_routes())``
and delegate persistence to ``sequences``. Reads require ``read`` and mutations
require ``write``. List pagination reuses
the bounded ASCII decimal page parser from ``api_contacts``; every other route
rejects query parameters and request bodies. Updates accept only a full
definition whose body key equals the URL key. Subscriptions run in one Store
transaction with the transport clock and wake the worker only after a commit
that may have queued step work. The sequence dry-run route is read-only: it
validates a strict ``{contact_id}`` body inside one Store transaction, reuses
the delivery eligibility rules and never enqueues work or touches contacts.
"""
from __future__ import annotations

from . import contacts, mailings, sequence_delivery
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import (
    DEFAULT_LIMIT,
    DEFAULT_OFFSET,
    MAX_OFFSET,
    _parse_page_param,
    _reject_unknown_query,
)
from .contacts import ContactError
from .sequences import (
    SequenceError,
    _check_fields,
    _check_key,
    _sequence_shape,
    _validation_error,
    add_active_subscribers,
    delete_sequence,
    get_sequence,
    list_sequences,
    list_subscriptions,
    save_sequence,
    subscribe,
    unsubscribe,
)

SEQUENCES_PATH = "/api/v1/sequences"
SEQUENCE_PATH = "/api/v1/sequences/{sequence_key}"
DRY_RUN_PATH = "/api/v1/sequences/{sequence_key}/dry-run"
CONTACT_SEQUENCES_PATH = "/api/v1/contacts/{contact_id}/sequences"
CONTACT_SEQUENCE_PATH = "/api/v1/contacts/{contact_id}/sequences/{sequence_key}"

_LIST_QUERY_KEYS = frozenset(("limit", "offset"))
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_STATUS_BY_CODE = {
    "invalid_sequence": 422,
    "not_found": 404,
    "already_exists": 409,
    "conflict": 409,
    "used_by_flow": 409,
    "has_people": 409,
    mailings.CODE: 409,
}


def _api_error(exc: SequenceError) -> APIError:
    code = exc.code if exc.code in _STATUS_BY_CODE else "invalid_sequence"
    status = _STATUS_BY_CODE[code]
    message = exc.message or "Invalid sequence request"
    return APIError(status, code, message, exc.details)


def _invalid_sequence(exc: ContactError) -> SequenceError:
    message = str(exc) if str(exc) else "Invalid sequence request"
    return SequenceError("invalid_sequence", message)


def _check_query(req: Request, allowed: frozenset[str]) -> None:
    try:
        _reject_unknown_query(req.query, allowed)
    except ContactError as exc:
        raise _invalid_sequence(exc) from None


def _check_no_body(req: Request) -> None:
    if req.body:
        raise SequenceError("invalid_sequence", "request body must be empty")


def _page_from_query(req: Request) -> tuple[int, int]:
    _check_query(req, _LIST_QUERY_KEYS)
    try:
        limit = (
            _parse_page_param(req.query["limit"], name="limit", minimum=1, maximum=200)
            if "limit" in req.query
            else DEFAULT_LIMIT
        )
        offset = (
            _parse_page_param(req.query["offset"], name="offset", minimum=0, maximum=MAX_OFFSET)
            if "offset" in req.query
            else DEFAULT_OFFSET
        )
    except ContactError as exc:
        raise _invalid_sequence(exc) from None
    return limit, offset


def _list_sequences(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req)
        return json_ok(add_active_subscribers(
            req.store, list_sequences(req.store, limit=limit, offset=offset)))
    except SequenceError as exc:
        raise _api_error(exc) from None


def _create_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        sequence = save_sequence(req.store, req.json(), create=True)
        return json_ok(add_active_subscribers(req.store, [sequence])[0], status=201)
    except SequenceError as exc:
        raise _api_error(exc) from None


def _get_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        sequence = get_sequence(req.store, req.params["sequence_key"])
        return json_ok(add_active_subscribers(req.store, [sequence])[0])
    except SequenceError as exc:
        raise _api_error(exc) from None


def _update_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        payload = req.json()
        sequence_key = req.params["sequence_key"]
        if isinstance(payload, dict) and "key" in payload and payload["key"] != sequence_key:
            raise SequenceError(
                "invalid_sequence",
                "body key must match URL sequence key",
                [{"path": "/key", "message": "must match URL sequence key"}],
            )
        if isinstance(payload, dict):                # read-only: a fetched sequence can be sent back as it is
            payload = {name: value for name, value in payload.items() if name != "active_subscribers"}
        sequence = save_sequence(req.store, payload, create=False)
        return json_ok(add_active_subscribers(req.store, [sequence])[0])
    except SequenceError as exc:
        raise _api_error(exc) from None


def _list_contact_sequences(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req)
        return json_ok(list_subscriptions(req.store, req.params["contact_id"], limit=limit, offset=offset))
    except SequenceError as exc:
        raise _api_error(exc) from None


def _delete_sequence(req: Request) -> Response:
    try:
        _check_query(req, frozenset(("stop",)))
        _check_no_body(req)
        stop = req.query.get("stop", "false")
        if stop not in ("true", "false"):
            raise SequenceError("invalid_sequence", "stop must be true or false")
        deleted = delete_sequence(req.store, req.params["sequence_key"], stop=stop == "true", now=req.now)
        return json_ok({"deleted": deleted})
    except SequenceError as exc:
        raise _api_error(exc) from None


def _subscribe_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        sequence_key = req.params["sequence_key"]
        contact_id = req.params["contact_id"]
        with req.store.tx() as c:
            existing = c.execute(
                "SELECT 1 FROM sequence_subscriptions "
                "WHERE sequence_key = ? AND contact_id = ? AND state = 'active'",
                (sequence_key, contact_id),
            ).fetchone()
            subscription = subscribe(
                c, key=sequence_key, contact_id=contact_id, now=req.now
            )
        # A replay queues no new work; wake only after a commit that may have.
        if existing is None:
            req.wake()
        return json_ok(subscription)
    except SequenceError as exc:
        raise _api_error(exc) from None


def _unsubscribe_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        sequence_key = req.params["sequence_key"]
        contact_id = req.params["contact_id"]
        with req.store.tx() as c:
            deleted = unsubscribe(
                c, key=sequence_key, contact_id=contact_id, now=req.now
            )
        return json_ok({"deleted": bool(deleted)})
    except SequenceError as exc:
        raise _api_error(exc) from None


def _dry_run_contact_id(payload: object) -> str:
    if not isinstance(payload, dict):
        raise SequenceError(
            "invalid_sequence",
            "request body must be a JSON object",
            [{"path": "", "message": "request body must be a JSON object"}],
        )
    errs: list[tuple[str, str]] = []
    _check_fields(errs, "", payload, ("contact_id",))
    if "contact_id" in payload and not isinstance(payload["contact_id"], str):
        errs.append(("/contact_id", "contact_id must be a string"))
    if errs:
        raise _validation_error(errs)
    try:
        return contacts._check_id(payload["contact_id"])
    except ContactError as exc:
        message = str(exc) if str(exc) else "invalid contact id"
        raise SequenceError(
            "invalid_sequence",
            message,
            [{"path": "/contact_id", "message": message}],
        ) from None


def _dry_run_sequence(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        sequence_key = _check_key(req.params["sequence_key"])
        contact_id = _dry_run_contact_id(req.json())
        current = float(req.now)
        with req.store.tx() as c:
            sequence_row = c.execute(
                "SELECT key, name, active FROM sequences WHERE key = ? AND deleted_at IS NULL",
                (sequence_key,),
            ).fetchone()
            if sequence_row is None:
                raise SequenceError("not_found", "sequence not found")
            step_rows = c.execute(
                "SELECT delay_s, spec FROM sequence_steps "
                "WHERE sequence_key = ? ORDER BY position ASC",
                (sequence_key,),
            ).fetchall()
            sequence = _sequence_shape(
                sequence_row[0], sequence_row[1], sequence_row[2], step_rows
            )
            if contacts._load_from_conn(c, contact_id) is None:
                raise SequenceError("not_found", "contact not found")
            opted_out = contacts.opted_out(c, contact_id)
            paused = sequence_delivery._thread_paused(c, contact_id, current)
            try:
                sequence_delivery._window_deadline(c, contact_id, current)
                window_open = True
            except SequenceError as exc:
                if exc.code != "conflict":
                    raise
                window_open = False
            eligible = (
                bool(sequence["active"])
                and mailings.allowed(c)
                and not opted_out
                and not mailings.consent_missing(c, contact_id)
                and not paused
                and window_open
            )
            for step in sequence["steps"]:
                step["message"]["text"] = sequence_delivery.render_text(
                    c, contact_id, step["message"]["text"], now=current
                )
        return json_ok({"eligible": eligible, "steps": sequence["steps"]})
    except SequenceError as exc:
        raise _api_error(exc) from None


def sequence_routes() -> tuple[Route, ...]:
    """Return authenticated sequence and subscription routes."""
    return (
        Route("GET", SEQUENCES_PATH, "read", _list_sequences),
        Route("POST", SEQUENCES_PATH, "write", _create_sequence, log="sequence"),
        Route("GET", SEQUENCE_PATH, "read", _get_sequence),
        Route("PUT", SEQUENCE_PATH, "write", _update_sequence, log="sequence"),
        Route("DELETE", SEQUENCE_PATH, "write", _delete_sequence, log="sequence"),
        Route("POST", DRY_RUN_PATH, "read", _dry_run_sequence),
        Route("GET", CONTACT_SEQUENCES_PATH, "read", _list_contact_sequences),
        Route("POST", CONTACT_SEQUENCE_PATH, "operator", _subscribe_sequence),
        Route("DELETE", CONTACT_SEQUENCE_PATH, "operator", _unsubscribe_sequence),
    )
