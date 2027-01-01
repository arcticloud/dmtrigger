"""REST routes for the working hours of the account."""
from __future__ import annotations

from . import hours
from .api import APIError, Request, Response, Route, json_ok
from .flow_spec import ValidationError

HOURS_PATH = "/api/v1/hours"


def _check_query(req: Request) -> None:
    if req.query:
        raise APIError(422, "invalid_query", "unknown query parameter")


def _get(req: Request) -> Response:
    _check_query(req)
    return json_ok(hours.view(req.store, now=req.now))


def _put(req: Request) -> Response:
    _check_query(req)
    try:
        hours.save(req.store, req.json())
    except ValidationError as exc:
        raise APIError(422, "invalid_hours", "The working hours are not valid", exc.errors) from None
    return json_ok(hours.view(req.store, now=req.now))


def _delete(req: Request) -> Response:
    _check_query(req)
    return json_ok({"deleted": hours.delete(req.store)})


def hours_routes() -> tuple[Route, ...]:
    return (Route("GET", HOURS_PATH, "read", _get), Route("PUT", HOURS_PATH, "write", _put, log="settings"),
            Route("DELETE", HOURS_PATH, "write", _delete, log="settings"))
