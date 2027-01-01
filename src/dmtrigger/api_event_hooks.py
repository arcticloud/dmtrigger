"""REST routes for the addresses that receive events (event_hooks.py).

An address may contain a key, so the list shows only the id and the host. The whole address is only in the answer
for one hook, and it takes the scope `write`. Adding, changing and deleting a hook takes `admin`: a hook sends personal
data away for as long as it exists, also after the key that made it was revoked.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from . import event_hooks
from .api import APIError, Request, Response, Route, json_ok

EVENT_HOOKS_PATH = "/api/v1/event-hooks"
_ID = re.compile(r"[1-9][0-9]{0,17}")


def _hook_id(req: Request) -> int:
    raw = req.params["id"]
    if _ID.fullmatch(raw) is None:
        raise APIError(404, "not_found", "event hook not found")
    return int(raw)


def _handler(work: Callable[[Request], Any], status: int = 200) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        if req.query:
            raise APIError(422, "invalid_query", "unknown query parameter")
        try:
            return json_ok(work(req), status=status, headers={"Cache-Control": "no-store"})
        except event_hooks.EventHookError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _delete(req: Request) -> dict[str, bool]:
    event_hooks.delete_hook(req.store, _hook_id(req))
    return {"deleted": True}


def event_hook_routes() -> tuple[Route, ...]:
    item = EVENT_HOOKS_PATH + "/{id}"
    return (
        Route("GET", EVENT_HOOKS_PATH, "read", _handler(lambda req: event_hooks.list_hooks(req.store))),
        Route("POST", EVENT_HOOKS_PATH, "admin",
              _handler(lambda req: event_hooks.create_hook(req.store, req.json(), now=req.now), 201), log="settings"),
        Route("GET", item, "write", _handler(lambda req: event_hooks.get_hook(req.store, _hook_id(req)))),
        Route("PATCH", item, "admin",
              _handler(lambda req: event_hooks.update_hook(req.store, _hook_id(req), req.json(), now=req.now)),
              log="settings"),
        Route("DELETE", item, "admin", _handler(_delete), log="settings"),
        Route("POST", item + "/rotate-secret", "admin",
              _handler(lambda req: event_hooks.rotate_secret(req.store, _hook_id(req))), log="settings"),
        Route("POST", item + "/test", "write",
              _handler(lambda req: event_hooks.queue_test(req.store, _hook_id(req), now=req.now), 202)),
        Route("GET", item + "/test/{test_id}", "read",
              _handler(lambda req: event_hooks.get_test(req.store, _hook_id(req), req.params["test_id"]))),
    )
