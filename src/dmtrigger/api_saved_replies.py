"""REST routes for the saved replies of the inbox."""
from __future__ import annotations

import re
from typing import Callable

from . import saved_replies
from .api import APIError, Request, Response, Route, json_ok

SAVED_REPLIES_PATH = "/api/v1/saved-replies"
_ID = re.compile(r"[1-9][0-9]{0,17}")


def _reply_id(req: Request) -> int:
    raw = req.params["id"]
    if _ID.fullmatch(raw) is None:
        raise APIError(404, "not_found", "saved reply not found")
    return int(raw)


def _handler(work: Callable[[Request], Response]) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        if req.query:
            raise APIError(422, "invalid_query", "unknown query parameter")
        try:
            return work(req)
        except saved_replies.SavedReplyError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _list(req: Request) -> Response:
    return json_ok(saved_replies.list_replies(req.store))


def _create(req: Request) -> Response:
    return json_ok(saved_replies.create_reply(req.store, req.json(), now=req.now), status=201)


def _update(req: Request) -> Response:
    return json_ok(saved_replies.update_reply(req.store, _reply_id(req), req.json(), now=req.now))


def _delete(req: Request) -> Response:
    saved_replies.delete_reply(req.store, _reply_id(req))
    return json_ok({"deleted": True})


def saved_reply_routes() -> tuple[Route, ...]:
    item = SAVED_REPLIES_PATH + "/{id}"
    return (
        Route("GET", SAVED_REPLIES_PATH, "read", _handler(_list)),
        Route("POST", SAVED_REPLIES_PATH, "operator", _handler(_create)),
        Route("PATCH", item, "operator", _handler(_update)),
        Route("DELETE", item, "operator", _handler(_delete)),
    )
