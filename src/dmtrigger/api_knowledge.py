"""REST routes for the owner's texts that AI answers are taken from."""
from __future__ import annotations

import re
from typing import Callable

from . import knowledge
from .api import APIError, Request, Response, Route, json_ok

KNOWLEDGE_PATH = "/api/v1/knowledge"
_ID = re.compile(r"[1-9][0-9]{0,17}")


def _text_id(req: Request) -> int:
    raw = req.params["id"]
    if _ID.fullmatch(raw) is None:
        raise APIError(404, "not_found", "text not found")
    return int(raw)


def _handler(work: Callable[[Request], Response]) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        if req.query:
            raise APIError(422, "invalid_query", "unknown query parameter")
        try:
            return work(req)
        except knowledge.KnowledgeError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _list(req: Request) -> Response:
    return json_ok(knowledge.list_texts(req.store))


def _create(req: Request) -> Response:
    return json_ok(knowledge.create_text(req.store, req.json(), now=req.now), status=201)


def _update(req: Request) -> Response:
    return json_ok(knowledge.update_text(req.store, _text_id(req), req.json(), now=req.now))


def _delete(req: Request) -> Response:
    knowledge.delete_text(req.store, _text_id(req))
    return json_ok({"deleted": True})


def knowledge_routes() -> tuple[Route, ...]:
    item = KNOWLEDGE_PATH + "/{id}"
    return (
        Route("GET", KNOWLEDGE_PATH, "read", _handler(_list)),
        Route("POST", KNOWLEDGE_PATH, "write", _handler(_create), log="settings"),
        Route("PATCH", item, "write", _handler(_update), log="settings"),
        Route("DELETE", item, "write", _handler(_delete), log="settings"),
    )
