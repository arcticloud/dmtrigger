"""The journal of changes over REST, for owners."""
from __future__ import annotations

from . import audit
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import _parse_page_param, _reject_unknown_query
from .contacts import ContactError

AUDIT_PATH = "/api/v1/audit"
INT64_MAX = (1 << 63) - 1


def _list(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset(("limit", "before")))
        limit = _parse_page_param(req.query.get("limit", "50"), name="limit", minimum=1, maximum=200)
        before = None
        if "before" in req.query:
            before = _parse_page_param(req.query["before"], name="before", minimum=1, maximum=INT64_MAX)
    except ContactError as exc:
        raise APIError(422, "invalid_query", str(exc)) from None
    items, more = audit.entries(req.store, limit=limit, before=before)
    return json_ok({"items": items, "more": more})


def audit_routes() -> tuple[Route, ...]:
    return (Route("GET", AUDIT_PATH, "admin", _list),)
