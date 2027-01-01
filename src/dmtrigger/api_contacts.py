"""Authenticated contact REST routes.

Routes are injected through ``dmtrigger.api.make_server(..., routes=contact_routes())``
and re-use the transport for body framing, JSON parsing and Bearer auth. Only
the documented query parameters are accepted; pagination is parsed as bounded
ASCII decimal before conversion so malformed input never reaches SQLite or
int() with unbounded digits.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from . import mailings
from .api import APIError, Request, Response, Route, json_ok
from .contact_attributes import set_field, set_tag, unset_field
from .contact_csv import export_contacts, import_contacts
from .contacts import (
    ContactError,
    _load_from_conn,
    create_contact,
    delete_contact,
    get_contact,
    update_contact,
)
from .erasure import erase_contact
from .segments import contacts_page

MAX_OFFSET = (1 << 63) - 1
DEFAULT_LIMIT = 50
DEFAULT_OFFSET = 0
CSV_CONTENT_TYPE = "text/csv; charset=utf-8"
CSV_FILENAME = "contacts.csv"

_EXPORT_QUERY_KEYS = frozenset(("q", "segment", "tag", "optin", "fields"))
_LIST_QUERY_KEYS = _EXPORT_QUERY_KEYS | {"limit", "offset", "sort", "order"}
_DELETE_QUERY_KEYS = frozenset(("erase",))
_ASSIGNMENT_QUERY_KEYS: frozenset[str] = frozenset()
_TAG_BODY_KEYS = frozenset(("tag",))
_FIELD_BODY_KEYS = frozenset(("value",))
_ASCII_DECIMAL = re.compile(r"[0-9]+")
_STATUS_BY_CODE = {
    "invalid_contact": 422,
    "not_found": 404,
    "conflict": 409,
}


def _api_error(exc: ContactError) -> APIError:
    code = exc.code if exc.code in _STATUS_BY_CODE else "invalid_contact"
    status = _STATUS_BY_CODE[code]
    message = str(exc) if code == exc.code and str(exc) else "Invalid contact request"
    return APIError(status, code, message, [])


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


def _parse_page_param(raw: object, *, name: str, minimum: int, maximum: int) -> int:
    if not isinstance(raw, str) or _ASCII_DECIMAL.fullmatch(raw) is None:
        raise ContactError("invalid_contact", f"{name} must be an ASCII decimal integer")
    digits = raw.lstrip("0") or "0"
    bound = str(maximum)
    if len(digits) > len(bound) or (len(digits) == len(bound) and digits > bound):
        raise ContactError("invalid_contact", f"{name} is out of range")
    value = int(digits)
    if value < minimum:
        raise ContactError("invalid_contact", f"{name} is out of range")
    return value


def _parse_bool_param(raw: str, *, name: str) -> bool:
    if raw not in ("true", "false"):
        raise ContactError("invalid_contact", f"{name} must be true or false")
    return raw == "true"


def _reject_unknown_query(query: dict[str, str], allowed: frozenset[str]) -> None:
    for key in query:
        if key not in allowed:
            raise ContactError("invalid_contact", "unknown query parameter")


def _filters_from_query(query: dict[str, str]) -> dict[str, Any] | None:
    filters: dict[str, Any] = {}
    if "q" in query:
        filters["q"] = query["q"]
    if "tag" in query:
        filters["tags"] = query["tag"].split(",")
    if "optin" in query:
        filters["optin"] = query["optin"]
    if "fields" in query:
        try:
            filters["fields"] = json.loads(query["fields"])
        except (ValueError, RecursionError):
            raise ContactError("invalid_contact", "fields must be a JSON object") from None
    return filters or None


def _list_contacts(req: Request) -> Response:
    try:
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
        filters = _filters_from_query(req.query)
        segment = req.query["segment"] if "segment" in req.query else None
        contacts, total = contacts_page(
            req.store,
            filters=filters,
            segment=segment,
            sort=req.query.get("sort"),
            order=req.query.get("order"),
            limit=limit,
            offset=offset,
        )
        return json_ok(contacts, meta={"total": total})
    except ContactError as exc:
        raise _api_error(exc) from None


def _create_contact(req: Request) -> Response:
    try:
        payload = req.json()
        if not isinstance(payload, dict):
            raise ContactError("invalid_contact", "profile must be an object")
        igsid = payload.pop("id", None)
        contact = create_contact(req.store, igsid, payload, now=req.now)
        return json_ok(contact, status=201)
    except ContactError as exc:
        raise _api_error(exc) from None


def _get_contact(req: Request) -> Response:
    try:
        contact = get_contact(req.store, req.params["contact_id"])
        if contact is None:
            raise ContactError("not_found", "contact not found")
        return json_ok(contact)
    except ContactError as exc:
        raise _api_error(exc) from None


def _update_contact(req: Request) -> Response:
    try:
        payload = req.json()
        if not isinstance(payload, dict):
            raise ContactError("invalid_contact", "profile must be an object")
        contact = update_contact(
            req.store, req.params["contact_id"], payload, now=req.now
        )
        return json_ok(contact)
    except ContactError as exc:
        raise _api_error(exc) from None


def _delete_contact(req: Request, forget: Callable[[str], None]) -> Response:
    try:
        _reject_unknown_query(req.query, _DELETE_QUERY_KEYS)
        erase = _parse_bool_param(req.query.get("erase", "false"), name="erase")
        remove = erase_contact if erase else delete_contact
        deleted = remove(req.store, req.params["contact_id"], now=req.now)
        forget(req.params["contact_id"])
        return json_ok({"deleted": bool(deleted)})
    except ContactError as exc:
        raise _api_error(exc) from None


def _exact_object(req: Request, *, allowed: frozenset[str], required: str) -> dict[str, Any]:
    payload = req.json()
    if not isinstance(payload, dict):
        raise ContactError("invalid_contact", "request body must be an object")
    for key in payload:
        if not isinstance(key, str) or key not in allowed:
            raise ContactError("invalid_contact", "unknown field")
    if required not in payload:
        raise ContactError("invalid_contact", "missing required field")
    return payload


def _start_flows(c: Any, contact_id: str, kind: str, key: str, *, now: float) -> dict[str, str]:
    """Start the flow that waits for this change. The change itself stays when the flow may not start."""
    from .flow_dispatch import attribute_changed

    try:
        attribute_changed(c, contact_id, kind, key, now=now, outside=True)
    except mailings.Refused as exc:
        return {"flow_refused": exc.code}
    return {}


def _add_contact_tag(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _ASSIGNMENT_QUERY_KEYS)
        payload = _exact_object(req, allowed=_TAG_BODY_KEYS, required="tag")
        contact_id = req.params["contact_id"]
        tag_key = payload["tag"]
        if not isinstance(tag_key, str):
            raise ContactError("invalid_contact", "tag must be a string")
        with req.store.tx() as c:
            changed = set_tag(c, contact_id, tag_key, present=True, now=req.now)
            refused = _start_flows(c, contact_id, "tag_added", tag_key, now=req.now) if changed else {}
            contact = _load_from_conn(c, contact_id)
            if contact is None:
                raise ContactError("not_found", "contact not found")
        if changed:
            req.wake()
        return json_ok({**contact, **refused})
    except ContactError as exc:
        raise _api_error(exc) from None


def _remove_contact_tag(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _ASSIGNMENT_QUERY_KEYS)
        contact_id = req.params["contact_id"]
        tag_key = req.params["tag_key"]
        with req.store.tx() as c:
            set_tag(c, contact_id, tag_key, present=False, now=req.now)
            contact = _load_from_conn(c, contact_id)
            if contact is None:
                raise ContactError("not_found", "contact not found")
        return json_ok(contact)
    except ContactError as exc:
        raise _api_error(exc) from None


def _set_contact_field(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _ASSIGNMENT_QUERY_KEYS)
        payload = _exact_object(req, allowed=_FIELD_BODY_KEYS, required="value")
        contact_id = req.params["contact_id"]
        field_key = req.params["field_key"]
        with req.store.tx() as c:
            changed = set_field(c, contact_id, field_key, payload["value"], now=req.now)
            refused = _start_flows(c, contact_id, "field_changed", field_key, now=req.now) if changed else {}
            contact = _load_from_conn(c, contact_id)
            if contact is None:
                raise ContactError("not_found", "contact not found")
        if changed:
            req.wake()
        return json_ok({**contact, **refused})
    except ContactError as exc:
        raise _api_error(exc) from None


def _unset_contact_field(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _ASSIGNMENT_QUERY_KEYS)
        contact_id = req.params["contact_id"]
        field_key = req.params["field_key"]
        with req.store.tx() as c:
            changed = unset_field(c, contact_id, field_key)
            refused = _start_flows(c, contact_id, "field_changed", field_key, now=req.now) if changed else {}
            contact = _load_from_conn(c, contact_id)
            if contact is None:
                raise ContactError("not_found", "contact not found")
        if changed:
            req.wake()
        return json_ok({**contact, **refused})
    except ContactError as exc:
        raise _api_error(exc) from None


def _export_contacts(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _EXPORT_QUERY_KEYS)
        filters = _filters_from_query(req.query)
        segment = req.query["segment"] if "segment" in req.query else None
        text = export_contacts(req.store, filters=filters, segment=segment)
        return Response(
            200,
            text.encode("utf-8"),
            CSV_CONTENT_TYPE,
            {"Content-Disposition": f'attachment; filename="{CSV_FILENAME}"'},
        )
    except ContactError as exc:
        raise _api_error(exc) from None


def _require_csv_content_type(req: Request) -> None:
    values = _header_values(req.headers, "Content-Type")
    if len(values) != 1:
        raise APIError(415, "unsupported_media_type", "Content-Type must be text/csv")
    media, _, raw_params = values[0].partition(";")
    if media.strip().lower() != "text/csv":
        raise APIError(415, "unsupported_media_type", "Content-Type must be text/csv")
    for part in raw_params.split(";"):
        part = part.strip()
        if not part:
            continue
        name, sep, value = part.partition("=")
        if sep and name.strip().lower() == "charset":
            charset = value.strip().strip('"').strip("'").lower()
            if charset not in ("utf-8", "utf8"):
                raise APIError(
                    415, "unsupported_media_type", "Content-Type must be text/csv; charset=utf-8"
                )


def _import_contacts(req: Request) -> Response:
    _require_csv_content_type(req)
    try:
        try:
            text = req.body.decode("utf-8")
        except UnicodeDecodeError:
            raise ContactError("invalid_contact", "CSV input must be valid UTF-8") from None
        result = import_contacts(req.store, text, now=req.now)
        return json_ok(result)
    except ContactError as exc:
        raise _api_error(exc) from None


def contact_routes(forget: Callable[[str], None] = lambda contact_id: None) -> tuple[Route, ...]:
    """Return the authenticated contacts, CSV and assignment routes. ``forget`` drops what is kept outside the database."""
    return (
        Route("GET", "/api/v1/contacts", "read", _list_contacts),
        Route("POST", "/api/v1/contacts", "write", _create_contact, log="contacts"),
        Route("GET", "/api/v1/contacts/export", "read", _export_contacts),
        Route("POST", "/api/v1/contacts/import", "write", _import_contacts, log="contacts"),
        Route("GET", "/api/v1/contacts/{contact_id}", "read", _get_contact),
        Route("PATCH", "/api/v1/contacts/{contact_id}", "operator", _update_contact),
        Route("DELETE", "/api/v1/contacts/{contact_id}", "write",
              lambda req: _delete_contact(req, forget), log="contacts"),
        Route("POST", "/api/v1/contacts/{contact_id}/tags", "operator", _add_contact_tag),
        Route(
            "DELETE",
            "/api/v1/contacts/{contact_id}/tags/{tag_key}",
            "operator",
            _remove_contact_tag,
        ),
        Route(
            "PUT",
            "/api/v1/contacts/{contact_id}/fields/{field_key}",
            "operator",
            _set_contact_field,
        ),
        Route(
            "DELETE",
            "/api/v1/contacts/{contact_id}/fields/{field_key}",
            "operator",
            _unset_contact_field,
        ),
    )
