"""REST routes for spam comments under posts. Hiding and bringing back happen in the job queue."""
from __future__ import annotations

from typing import Callable

from . import moderation
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import MAX_OFFSET, _api_error, _parse_page_param, _reject_unknown_query
from .contacts import ContactError

MODERATION_PATH = "/api/v1/moderation"
COMMENTS_PATH = MODERATION_PATH + "/comments"


def _handler(work: Callable[[Request], Response], query: frozenset[str] = frozenset()) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        try:
            _reject_unknown_query(req.query, query)
            return work(req)
        except ContactError as exc:
            raise _api_error(exc) from None
        except moderation.ModerationError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _get(req: Request) -> Response:
    return json_ok(moderation.view(req.store))


def _put(req: Request) -> Response:
    moderation.save(req.store, req.json(), now=req.now)
    return json_ok(moderation.view(req.store))


def _list(req: Request) -> Response:
    limit = _parse_page_param(req.query.get("limit", "50"), name="limit", minimum=1, maximum=200)
    offset = _parse_page_param(req.query.get("offset", "0"), name="offset", minimum=0, maximum=MAX_OFFSET)
    rows, total = moderation.list_comments(req.store, state=req.query.get("state"), limit=limit, offset=offset)
    return json_ok(rows, meta={"total": total})


def _decide(req: Request) -> Response:
    body = req.json()
    if not isinstance(body, dict) or body.keys() != {"action"}:
        raise moderation.ModerationError("expected an object with action", path="")
    row = moderation.decide(req.store, req.params["comment_id"], body["action"], now=req.now)
    req.wake()
    return json_ok(row)


def moderation_routes() -> tuple[Route, ...]:
    return (
        Route("GET", MODERATION_PATH, "read", _handler(_get)),
        Route("PUT", MODERATION_PATH, "write", _handler(_put), log="settings"),
        Route("GET", COMMENTS_PATH, "read", _handler(_list, frozenset(("state", "limit", "offset")))),
        Route("POST", COMMENTS_PATH + "/{comment_id}", "operator", _handler(_decide)),
    )
