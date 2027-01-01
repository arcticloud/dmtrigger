"""REST routes for the code words: reading them, their drafts, publishing and switching off and on.

Mounted for Instagram accounts only. A key of an AI agent may read and write drafts, nothing else.
"""
from __future__ import annotations

from collections.abc import Callable

from . import words
from .api import APIError, Request, Response, Route, json_ok
from .api_flows import _expected_revision
from .flow_defs import FlowError

WORDS_PATH = "/api/v1/words"
WORD_PATH = "/api/v1/words/{key}"
DRAFT_PATH = "/api/v1/words/{key}/draft"
PUBLISH_PATH = "/api/v1/words/{key}/publish"
ACTIVE_PATH = "/api/v1/words/{key}/active"

_STATUS_BY_CODE = {"not_found": 404, "conflict": 409, "word_changed": 409, "invalid_word": 422,
                   "revision_required": 428}


def _handled(handler: Callable[[Request], object]) -> Callable[[Request], Response]:
    def run(req: Request) -> Response:
        try:
            if req.query:
                raise words.WordError("invalid_word", "unknown query parameter")
            return json_ok(handler(req))
        except words.WordError as exc:
            raise APIError(_STATUS_BY_CODE[exc.code], exc.code, exc.message, exc.details) from None
    return run


def _body(req: Request, *keys: str) -> dict:
    payload = req.json()
    if not isinstance(payload, dict) or payload.keys() != set(keys):
        raise words.WordError("invalid_word", "the body must be an object with exactly: " + ", ".join(keys))
    return payload


def _list(req: Request) -> list:
    return words.summaries(req.store)


def _get(req: Request) -> dict:
    return words.get(req.store, req.params["key"])


def _save(req: Request) -> dict:
    body = _body(req, "spec", "revision", "live")
    if not all(body[name] is None or isinstance(body[name], str) for name in ("revision", "live")):
        raise words.WordError("invalid_word", "revision and live must be strings or null")
    by_agent = req.caller is not None and req.caller["role"] == "agent"
    return words.save_draft(req.store, req.params["key"], body["spec"], body["revision"], body["live"],
                            agent=req.caller["name"] if by_agent else None, now=req.now)


def _discard(req: Request) -> dict:
    if req.body:
        raise words.WordError("invalid_word", "request body must be empty")
    try:
        seen = _expected_revision(req)
    except FlowError:                   # its one refusal: the header came twice
        raise words.WordError("invalid_word", "If-Match must be provided once") from None
    if seen is None:
        raise words.WordError("revision_required", "send If-Match with the revision of the draft that was read")
    words.delete_draft(req.store, req.params["key"], seen)
    return {"deleted": True}


def _publish(req: Request) -> dict:
    revision = _body(req, "revision")["revision"]
    if not isinstance(revision, str):
        raise words.WordError("invalid_word", "revision must be a string")
    published = words.publish(req.store, req.params["key"], revision, now=req.now)
    req.wake()
    return published


def _active(req: Request) -> dict:
    active = _body(req, "active")["active"]
    if type(active) is not bool:
        raise words.WordError("invalid_word", "active must be a boolean")
    switched = words.switch(req.store, req.params["key"], active)
    req.wake()
    return switched


def word_routes() -> tuple[Route, ...]:
    """Return the authenticated code-word routes."""
    return (
        Route("GET", WORDS_PATH, "read", _handled(_list), agent=True),
        Route("GET", WORD_PATH, "read", _handled(_get), agent=True),
        Route("PUT", DRAFT_PATH, "write", _handled(_save), agent=True, log="word.save"),
        Route("DELETE", DRAFT_PATH, "write", _handled(_discard), log="word.discard"),
        Route("POST", PUBLISH_PATH, "write", _handled(_publish), log="word.publish"),
        Route("POST", ACTIVE_PATH, "write", _handled(_active), log="word.switch"),
    )
