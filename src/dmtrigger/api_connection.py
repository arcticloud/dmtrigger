"""REST routes for the Instagram connection. The browser callback is public and lives on the webhook listener."""
from __future__ import annotations

from .api import APIError, Request, Response, Route, json_ok
from .api_tokens import _parse_bearer, _token_hash
from .connection import Connection, ConnectError

CONNECTION_PATH = "/api/v1/connection"
_NO_STORE = {"Cache-Control": "no-store"}


def _token_id(req: Request) -> int:
    """Id of the API token that made this request; the transport has already authenticated it."""
    row = req.store.q1("SELECT id FROM api_tokens WHERE token_hash=? AND revoked_at IS NULL "
                       "AND (expires_at IS NULL OR expires_at>?)",
                       (_token_hash(_parse_bearer(req.headers.get("Authorization")) or ""), req.now))
    if row is None:
        raise APIError(401, "unauthorized", "Authentication required")
    return row["id"]


def connection_routes(connection: Connection) -> tuple[Route, ...]:
    def route(method: str, path: str, scope: str, action, *, query: frozenset[str] = frozenset()) -> Route:
        def handler(req: Request) -> Response:
            if req.query.keys() - query:
                raise APIError(422, "invalid_query", "unknown query parameter")
            try:
                return json_ok(action(req), headers=_NO_STORE)
            except ConnectError as exc:
                raise APIError(exc.status, exc.code, exc.message) from None
        return Route(method, path, scope, handler, log="" if method == "GET" else "connection")

    def start(req: Request) -> dict:
        body = req.json() if req.body else {}
        if not isinstance(body, dict) or body.keys() - {"erase_previous"} \
                or type(body.get("erase_previous", False)) is not bool:
            raise APIError(422, "invalid_request", "Expected an object with an optional boolean erase_previous")
        erase = body.get("erase_previous", False)
        url = connection.start(_token_id(req), erase_previous=erase)
        return {"authorize_url": url, "previous_username": connection.previous_username(), "erase_previous": erase}

    def refresh(req: Request) -> dict:
        connection.refresh()
        return connection.status()

    def disconnect(req: Request) -> dict:
        erase = req.query.get("erase", "false")
        if erase not in ("true", "false"):
            raise APIError(422, "invalid_query", "erase must be true or false")
        connection.disconnect(erase=erase == "true")
        return connection.status()

    return (
        route("GET", CONNECTION_PATH, "read", lambda req: connection.status()),
        route("POST", CONNECTION_PATH + "/start", "admin", start),
        route("POST", CONNECTION_PATH + "/refresh", "admin", refresh),
        route("DELETE", CONNECTION_PATH, "admin", disconnect, query=frozenset(("erase",))),
    )
