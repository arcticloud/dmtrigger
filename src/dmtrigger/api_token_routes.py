"""Authenticated REST routes for API token management.

Routes are injected through ``dmtrigger.api.make_server(..., routes=token_routes())``.
Every operation on keys requires the ``admin`` scope enforced by the shared transport.
``GET /api/v1/me`` needs only ``read``, is open to agents and tells a key its own name and role.
Plaintext tokens are returned only once by ``POST /api/v1/tokens`` with
``Cache-Control: no-store``; list and revoke responses use the safe token record
from ``api_tokens`` and never contain plaintext or hashes. There is no HTTP
bootstrap path: the first token must be created through the local CLI.
"""
from __future__ import annotations

import re
from typing import Any

from .api import APIError, Request, Response, Route, json_ok
from .api_tokens import KeyKept, TokenError, close_key, create_token, list_tokens
from .config import panel_address
from .store import Store

TOKENS_PATH = "/api/v1/tokens"
TOKEN_PATH = "/api/v1/tokens/{token_id}"
ME_PATH = "/api/v1/me"

MAX_TOKEN_ID = (1 << 63) - 1
_CREATE_KEYS = frozenset(("name", "scopes", "shared", "accounts"))
MAX_ACCOUNTS = 50
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_KEPT = {
    "session_key": (403, "You came here from another account, and such a sign-in cannot close the keys of this one. "
                         "Sign in with a key of this account."),
    "foreign_session": (403, "You came here from another account, and such a sign-in can close only the sign-ins made with the "
                             "same key. Sign in with a key of this account to close this one."),
    "last_owner_key": (409, "This is the last key of an owner, and without it nobody could manage this account. "
                            "Create another owner key first, or close this one on the server."),
}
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


def _create_payload(req: Request) -> tuple[Any, Any, Any, list | None]:
    payload = _json_object(req)
    for key in payload:
        if key not in _CREATE_KEYS:
            raise TokenError("unknown body field")
    for key in ("name", "scopes"):
        if key not in payload:
            raise TokenError(f"{key}: required")
    if "accounts" in payload and (payload.get("shared") is not True or not isinstance(payload["accounts"], list)):
        raise TokenError("accounts: a list, and only for a key with shared: true")
    return payload["name"], payload["scopes"], payload.get("shared", False), payload.get("accounts")


def _chosen_accounts(raw: list, own: str, known: tuple[str, ...]) -> list[str]:
    """The addresses for a new key in their normalised spelling, the own one among them."""
    if not own or not known:
        raise TokenError("accounts: this panel has no panel_url or no list of accounts")
    if not 1 <= len(raw) <= MAX_ACCOUNTS:
        raise TokenError(f"accounts: 1 to {MAX_ACCOUNTS} addresses")
    chosen: list[str] = []
    for entry in raw:
        try:
            address = panel_address(entry, "accounts")
        except ValueError:
            address = ""
        if address != own and address not in known:
            raise TokenError("accounts: every address must be one of [panel] accounts")
        if address in chosen:
            raise TokenError("accounts: an address is named twice")
        chosen.append(address)
    return chosen if own in chosen else [*chosen, own]


def _list_tokens(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query)
        return json_ok(list_tokens(req.store, now=req.now))
    except TokenError as exc:
        raise _token_error(exc) from None


def _create_token(req: Request, panels) -> Response:
    if req.caller["issuer"] is not None:
        # such a key ends by itself after a few hours, and nothing made with it may outlive it
        raise APIError(403, "session_key", "You came here from another account, and such a sign-in cannot create keys. "
                                           "Sign in with a key of this account.")
    try:
        _reject_unknown_query(req.query)
        name, scopes, shared, accounts = _create_payload(req)
        allowed = req.caller["accounts"]
        if allowed is not None and shared is True and accounts is None:
            raise APIError(403, "not_shared", "This key works only in chosen accounts. Name the accounts of the new key.")
        if shared is True and not req.caller["shared"]:
            # an owner of this account is not yet an owner of the others
            raise APIError(403, "not_shared", "Only a key that works in all accounts can create another such key. Create the "
                                              "first one on the server: dmtrigger token create NAME --scope admin --shared")
        if accounts is not None:
            accounts = _chosen_accounts(accounts, *panels())
            if allowed is not None and not set(accounts) <= set(allowed):
                raise APIError(403, "not_shared", "A new key can get only accounts that this key works in.")
        created = create_token(req.store, name, scopes, now=req.now, shared=shared, accounts=accounts)
        return json_ok(
            created,
            status=201,
            headers={"Cache-Control": "no-store"},
        )
    except TokenError as exc:
        raise _token_error(exc) from None


def _delete_token(req: Request, tell) -> Response:
    try:
        _reject_unknown_query(req.query)
        token_id = _parse_token_id(req.params.get("token_id"))
        caller = req.caller
        visitor = None if caller["issuer"] is None else (caller["issuer_url"], caller["issuer_key"])
        deleted = close_key(req.store, token_id, now=req.now, visitor=visitor)
        elsewhere = tell(req.store, token_id, req.now)
        return json_ok({"deleted": deleted, **({"open_elsewhere": elsewhere} if elsewhere else {})})
    except KeyKept as exc:
        status, message = _KEPT[str(exc)]
        raise APIError(status, str(exc), message) from None
    except TokenError as exc:
        raise _token_error(exc) from None


def _me(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query)
        return json_ok({"name": req.caller["name"], "role": req.caller["role"]}, headers={"Cache-Control": "no-store"})
    except TokenError as exc:
        raise _token_error(exc) from None


def token_routes(tell=lambda store, token_id, now: None, panels=lambda: ("", ())) -> tuple[Route, ...]:
    """``tell``: what the other accounts have to know about a closed key, api_accounts.closing().
    ``panels``: the own and the listed addresses, api_accounts.known_panels()."""
    return (
        Route("GET", TOKENS_PATH, "admin", _list_tokens),
        Route("POST", TOKENS_PATH, "admin", lambda req: _create_token(req, panels), log="key.create"),
        Route("DELETE", TOKEN_PATH, "admin", lambda req: _delete_token(req, tell), log="key.close"),
        Route("GET", ME_PATH, "read", _me, agent=True),
    )
