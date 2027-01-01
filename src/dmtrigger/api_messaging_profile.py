"""REST routes for conversation starters and the menu in the chat. Saving is local; the worker tells Meta."""
from __future__ import annotations

from . import messaging_profile
from .api import APIError, Request, Response, Route, json_ok

MESSAGING_PROFILE_PATH = "/api/v1/messaging-profile"


def _check_query(req: Request) -> None:
    if req.query:
        raise APIError(422, "invalid_query", "unknown query parameter")


def _get(req: Request) -> Response:
    _check_query(req)
    return json_ok(messaging_profile.view(req.store))


def _put(req: Request) -> Response:
    _check_query(req)
    try:
        messaging_profile.save(req.store, req.json())
    except messaging_profile.ProfileError as exc:
        raise APIError(422, "invalid_messaging_profile", str(exc), exc.details) from None
    req.wake()
    return json_ok(messaging_profile.view(req.store))


def messaging_profile_routes() -> tuple[Route, ...]:
    return (Route("GET", MESSAGING_PROFILE_PATH, "read", _get),
            Route("PUT", MESSAGING_PROFILE_PATH, "write", _put, log="settings"))
