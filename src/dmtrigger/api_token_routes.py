"""Authenticated REST routes for API token management.

Routes are injected through ``dmtrigger.api.make_server(..., routes=token_routes())``.
Every operation requires the ``admin`` scope enforced by the shared transport.
Plaintext tokens are returned only once by ``POST /api/v1/tokens`` with
``Cache-Control: no-store``; list and revoke responses use the safe token record
from ``api_tokens`` and never contain plaintext or hashes. There is no HTTP
bootstrap path: the first token must be created through the local CLI.
"""
from __future__ import annotations

import re
from typing import Any

from .api import APIError, Request, Response, Route, json_ok
from .api_tokens import TokenError, create_token, list_tokens, revoke_token
from .store import Store

TOKENS_PATH = "/api/v1/tokens"
TOKEN_PATH = "/api/v1/tokens/{token_id}"

MAX_TOKEN_ID = (1 << 63) - 1
_CREATE_KEYS = frozenset(("name", "scopes"))
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_ASCII_DECIMAL = re.compile(r"[0-9]+")


def _token_error(exc: TokenError) -> APIError:
    message = str(exc) or "Invalid token request"
    return APIError(422, "invalid_token", message, [])


def _reject_unknown_query(query: dict[str, str]) -> None:
    for key in query:
        if key not in _NO_QUERY_KEYS:
            raise TokenError("unknown query parameter")


def _parse_token_id(raw: object) -> int:
    if not isinstance(raw, str) or _ASCII_DECIMAL.fullmatch(raw) is None:
        raise TokenError("token_id must be a positive ASCII decimal integer")
    digits = raw.lstrip("0") or "0"
    bound = str(MAX_TOKEN_ID)
    if len(digits) > len(bound) or (len(digits) == len(bound) and digits > bound):
        raise TokenError("token_id is out of range")
    value = int(digits)
    if value < 1:
        raise TokenError("token_id is out of range")
    return value


def _json_object(req: Request) -> dict[str, Any]:
    payload = req.json()
    if not isinstance(payload, dict):
        raise TokenError("request body must be an object")
    return payload


def _create_payload(req: Request) -> tuple[Any, Any]:
    payload = _json_object(req)
    for key in payload:
        if key not in _CREATE_KEYS:
            raise TokenError("unknown body field")
    for key in ("name", "scopes"):
        if key not in payload:
            raise TokenError(f"{key}: required")
    return payload["name"], payload["scopes"]


def _list_tokens(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query)
        return json_ok(list_tokens(req.store))
    except TokenError as exc:
        raise _token_error(exc) from None


def _create_token(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query)
        name, scopes = _create_payload(req)
        created = create_token(req.store, name, scopes, now=req.now)
        return json_ok(
            created,
            status=201,
            headers={"Cache-Control": "no-store"},
        )
    except TokenError as exc:
        raise _token_error(exc) from None


def _delete_token(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query)
        token_id = _parse_token_id(req.params.get("token_id"))
        deleted = revoke_token(req.store, token_id, now=req.now)
        return json_ok({"deleted": bool(deleted)})
    except TokenError as exc:
        raise _token_error(exc) from None


def token_routes() -> tuple[Route, ...]:
    return (
        Route("GET", TOKENS_PATH, "admin", _list_tokens),
        Route("POST", TOKENS_PATH, "admin", _create_token),
        Route("DELETE", TOKEN_PATH, "admin", _delete_token),
    )
