"""Authenticated REST routes for the contact registries.

Tags, custom fields and saved segments are exposed through the shared transport
and domain modules. List pagination and ``ContactError`` conversion are reused
from ``api_contacts`` so both route families accept the same bounded ASCII
decimal page parameters and return the same stable error envelopes.
"""
from __future__ import annotations

from typing import Any, Callable

from .api import Request, Response, Route, json_ok
from .api_contacts import (
    DEFAULT_LIMIT,
    DEFAULT_OFFSET,
    MAX_OFFSET,
    _api_error,
    _parse_page_param,
    _reject_unknown_query,
)
from .contact_attributes import (
    delete_field,
    delete_tag,
    list_fields,
    list_tags,
    save_field,
    save_tag,
)
from .contacts import ContactError
from .segments import (
    delete_segment,
    list_segments,
    save_segment,
)

_LIST_QUERY_KEYS = frozenset(("limit", "offset"))
_TAG_KEYS = frozenset(("key", "name"))
_FIELD_KEYS = frozenset(("key", "name", "type", "options"))
_SEGMENT_KEYS = frozenset(("key", "name", "filters"))


def _json_object(req: Request) -> dict[str, Any]:
    payload = req.json()
    if not isinstance(payload, dict):
        raise ContactError("invalid_contact", "request body must be an object")
    return payload


def _check_payload(
    payload: dict[str, Any],
    *,
    allowed: frozenset[str],
    required: tuple[str, ...] = (),
) -> None:
    for key in payload:
        if not isinstance(key, str) or key not in allowed:
            raise ContactError("invalid_contact", "unknown field")
    for key in required:
        if key not in payload:
            raise ContactError("invalid_contact", "missing required field")


def _body_key(req: Request, payload: dict[str, Any], *, create: bool, param: str) -> Any:
    key = payload["key"]
    if not create:
        path_key = req.params[param]
        if key != path_key:
            raise ContactError("invalid_contact", "key must match URL key")
        return path_key
    return key


def _page_from_query(req: Request) -> tuple[int, int]:
    _reject_unknown_query(req.query, _LIST_QUERY_KEYS)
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
    return limit, offset


def _list_registry(req: Request, lister: Callable[..., list[dict[str, Any]]]) -> Response:
    try:
        limit, offset = _page_from_query(req)
        return json_ok(lister(req.store, limit=limit, offset=offset))
    except ContactError as exc:
        raise _api_error(exc) from None


def _list_tags(req: Request) -> Response:
    return _list_registry(req, list_tags)


def _list_fields(req: Request) -> Response:
    return _list_registry(req, list_fields)


def _list_segments(req: Request) -> Response:
    return _list_registry(req, list_segments)


def _save_tag(req: Request, *, create: bool) -> Response:
    try:
        payload = _json_object(req)
        _check_payload(payload, allowed=_TAG_KEYS, required=("key", "name"))
        key = _body_key(req, payload, create=create, param="tag_key")
        tag = save_tag(req.store, key, payload["name"], create=create)
        return json_ok(tag, status=201 if create else 200)
    except ContactError as exc:
        raise _api_error(exc) from None


def _create_tag(req: Request) -> Response:
    return _save_tag(req, create=True)


def _update_tag(req: Request) -> Response:
    return _save_tag(req, create=False)


def _delete_tag(req: Request) -> Response:
    try:
        deleted = delete_tag(req.store, req.params["tag_key"])
        return json_ok({"deleted": bool(deleted)})
    except ContactError as exc:
        raise _api_error(exc) from None


def _options_value(payload: dict[str, Any]) -> list[str]:
    options = payload["options"]
    if not isinstance(options, list):
        raise ContactError("invalid_contact", "options must be an array of strings")
    return options


def _save_field(req: Request, *, create: bool) -> Response:
    try:
        payload = _json_object(req)
        _check_payload(payload, allowed=_FIELD_KEYS, required=("key", "name", "type"))
        key = _body_key(req, payload, create=create, param="field_key")
        options = _options_value(payload) if "options" in payload else []
        field = save_field(
            req.store,
            key,
            payload["name"],
            payload["type"],
            options,
            create=create,
        )
        return json_ok(field, status=201 if create else 200)
    except ContactError as exc:
        raise _api_error(exc) from None


def _create_field(req: Request) -> Response:
    return _save_field(req, create=True)


def _update_field(req: Request) -> Response:
    return _save_field(req, create=False)


def _delete_field(req: Request) -> Response:
    try:
        deleted = delete_field(req.store, req.params["field_key"])
        return json_ok({"deleted": bool(deleted)})
    except ContactError as exc:
        raise _api_error(exc) from None


def _save_segment(req: Request, *, create: bool) -> Response:
    try:
        payload = _json_object(req)
        _check_payload(payload, allowed=_SEGMENT_KEYS, required=("key", "name", "filters"))
        key = _body_key(req, payload, create=create, param="segment_key")
        segment = save_segment(
            req.store,
            key,
            payload["name"],
            payload["filters"],
            create=create,
        )
        return json_ok(segment, status=201 if create else 200)
    except ContactError as exc:
        raise _api_error(exc) from None


def _create_segment(req: Request) -> Response:
    return _save_segment(req, create=True)


def _update_segment(req: Request) -> Response:
    return _save_segment(req, create=False)


def _delete_segment(req: Request) -> Response:
    try:
        deleted = delete_segment(req.store, req.params["segment_key"])
        return json_ok({"deleted": bool(deleted)})
    except ContactError as exc:
        raise _api_error(exc) from None


def registry_routes() -> tuple[Route, ...]:
    """Return authenticated CRUD routes for tags, fields and saved segments."""
    return (
        Route("GET", "/api/v1/tags", "read", _list_tags, agent=True),
        Route("POST", "/api/v1/tags", "write", _create_tag, agent=True, log="settings"),
        Route("PUT", "/api/v1/tags/{tag_key}", "write", _update_tag, log="settings"),
        Route("DELETE", "/api/v1/tags/{tag_key}", "write", _delete_tag, log="settings"),
        Route("GET", "/api/v1/fields", "read", _list_fields, agent=True),
        Route("POST", "/api/v1/fields", "write", _create_field, agent=True, log="settings"),
        Route("PUT", "/api/v1/fields/{field_key}", "write", _update_field, log="settings"),
        Route("DELETE", "/api/v1/fields/{field_key}", "write", _delete_field, log="settings"),
        Route("GET", "/api/v1/segments", "read", _list_segments),
        Route("POST", "/api/v1/segments", "write", _create_segment, log="settings"),
        Route("PUT", "/api/v1/segments/{segment_key}", "write", _update_segment, log="settings"),
        Route("DELETE", "/api/v1/segments/{segment_key}", "write", _delete_segment, log="settings"),
    )
