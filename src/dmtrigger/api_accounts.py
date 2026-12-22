"""Several accounts in one panel. Every account stays its own process with its own keys; a person who signed in to one with
a shared key walks over to another with a ticket (panel_tickets.py) and gets a key there that ends after a few hours, or at
once when the shared key is closed: the account it belongs to tells the others.
"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from . import panel_tickets
from .api import NO_KEY, APIError, Request, Response, Route, json_ok
from .api_tokens import SESSION_S, TokenError, create_session, end_sessions
from .config import Account, PanelAccount, panel_address
from .store import Store

log = logging.getLogger("dmtrigger.accounts")
ACCOUNTS_PATH = "/api/v1/accounts"
MAX_ENTERING = 4            # strangers can ask too, and they must not take the connections of the panel
TELL_S = 4                  # how long the person who closes a key waits for the other accounts
# What a key can still open and hold after it was closed.
STAY_S = panel_tickets.TICKET_S + panel_tickets.CLOCK_SKEW_S + SESSION_S
_NO_STORE = {"Cache-Control": "no-store"}


def _own_address(acc: Account) -> str:
    try:
        return panel_address(acc.panel_url, "panel_url") if acc.panel_url else ""
    except ValueError:                      # allowed for the login, but no ticket goes over plain http
        return ""


def _others(acc: Account, own: str) -> tuple[PanelAccount, ...]:
    return tuple(a for a in acc.panel_accounts if a.url != own)


def post_notice(url: str, notice: str) -> bool:
    """Whether the panel at this address of account.toml took the notice. Follows no redirect and reads little."""
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.hostname, parts.port, timeout=TELL_S)
    try:
        connection.request("POST", f"{parts.path}{ACCOUNTS_PATH}/closed", json.dumps({"notice": notice}).encode(),
                           {"Content-Type": "application/json"})
        answer = connection.getresponse()
        return answer.status == 200 and json.loads(answer.read(4096))["data"]["closed"] is True
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def closing(account: Callable[[], Account], secret: str, post: Callable[[str, str], bool] = post_notice):
    """What has to happen after a key was closed, whoever closed it: ``tell(store, key_id, now)``."""

    def tell(store: Store, key_id: int, now: float) -> dict | None:
        """The accounts where somebody may still be signed in with this key and until when, or None. Asking again tells
        them again."""
        acc = account()
        own = _own_address(acc)
        others = _others(acc, own)
        row = store.q1("SELECT revoked_at FROM api_tokens WHERE id=? AND shared=1 AND revoked_at IS NOT NULL", (key_id,))
        if not secret or not own or not others or row is None or row["revoked_at"] + STAY_S <= now:
            return None
        told: set[str] = set()

        def one(url: str) -> None:
            if post(url, panel_tickets.notice(secret, issuer=own, key=key_id, audience=url, now=now)):
                told.add(url)

        threads = [threading.Thread(target=one, args=(a.url,), daemon=True) for a in others]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + TELL_S
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        reached = frozenset(told)
        missing = [a.name for a in others if a.url not in reached]
        if not missing:
            return None
        log.warning("key %d is closed, but %d other accounts did not answer", key_id, len(missing))
        return {"accounts": missing, "until": row["revoked_at"] + STAY_S}

    return tell


def account_routes(account: Callable[[], Account], graph, secret: str) -> tuple[Route, ...]:
    slots = {path: threading.BoundedSemaphore(MAX_ENTERING) for path in ("/enter", "/closed")}

    def route(method: str, path: str, scope: str, answer) -> Route:
        def handler(req: Request) -> Response:
            if req.query:
                raise APIError(422, "invalid_query", "unknown query parameter")
            return json_ok(answer(req), headers=_NO_STORE)
        return Route(method, ACCOUNTS_PATH + path, scope, handler)

    def accounts(req: Request) -> dict:
        acc = account()
        own = _own_address(acc)
        name = next((a.name for a in acc.panel_accounts if a.url == own), None)
        others = [{"name": a.name, "url": a.url} for a in _others(acc, own)]
        return {
            "current": {"name": name or (f"@{acc.username}" if acc.username else acc.name), "url": own or None,
                        "channel": graph.name, "title": graph.title},
            "accounts": others,
            "can_share": bool(secret and others),
            "shared": bool(secret and req.caller["shared"]),
            "signed_in_from": req.caller["issuer"],
        }

    def ticket(req: Request) -> dict:
        body = req.json()
        if not isinstance(body, dict) or set(body) != {"url"} or not isinstance(body["url"], str):
            raise APIError(422, "invalid_request", "Expected an object with url")
        if not req.caller["shared"]:
            raise APIError(403, "not_shared", "This key works only in this account.")
        if not secret:
            raise APIError(409, "no_panel_secret", "Add panel_secret to the credentials of every account.")
        acc = account()
        own = _own_address(acc)
        if body["url"] not in {a.url for a in _others(acc, own)}:
            raise APIError(422, "unknown_account", "This address is not in the list of accounts.")
        return {"ticket": panel_tickets.issue(secret, issuer=own, key=req.caller["id"], audience=body["url"],
                                              name=req.caller["name"], role=req.caller["role"], now=req.now)}

    def brought(req: Request, field: str, purpose: str) -> tuple[dict | None, str]:
        """What a signed message of another account in the list says, with its name there, or the reason to refuse it."""
        try:
            body = req.json()
        except APIError:
            body = None
        acc = account()
        own = _own_address(acc)
        said, reason = panel_tickets.check(secret, body.get(field) if isinstance(body, dict) and len(body) == 1 else None,
                                           audience=own, now=req.now, purpose=purpose)
        if said is None:
            return None, reason
        name = next((a.name for a in _others(acc, own) if a.url == said["issuer"]), None)
        if name is None:
            return None, "the account it comes from is not in the list of this one"
        return {**said, "from": name}, ""

    def slot(path: str):
        if not slots[path].acquire(blocking=False):
            raise APIError(503, "service_unavailable", "Try again in a moment.", headers={"Retry-After": "1"})
        return slots[path]

    def enter(req: Request) -> dict:
        taken = slot("/enter")
        try:
            said, reason = brought(req, "ticket", panel_tickets.TICKET)
            session = said and create_session(req.store, name=said["name"], role=said["role"], issuer=said["from"],
                                              issuer_url=said["issuer"], issuer_key=said["key"], nonce=said["nonce"],
                                              ticket_expires_at=said["exp"], now=req.now,
                                              instead_of=req.headers.get("Authorization"))
        except TokenError:                  # signed, but written by a program that names keys differently
            session, reason = None, "unreadable"
        finally:
            taken.release()
        if not session:
            log.warning("a sign-in from another account was refused: %s", reason or "used before, or its key is closed")
            raise APIError(403, "ticket_refused", "This sign-in is not valid any more. Go back and choose the account "
                                                  "again.")
        return {"token": session["token"], "expires_at": session["record"]["expires_at"]}

    def closed(req: Request) -> dict:
        taken = slot("/closed")
        try:
            said, reason = brought(req, "notice", panel_tickets.NOTICE)
            if said is None:
                log.warning("a message about a closed key was refused: %s", reason)
                raise APIError(403, "notice_refused", "This message is not valid.")
            ended = end_sessions(req.store, said["issuer"], said["key"], now=req.now)
        finally:
            taken.release()
        log.info("a key of another account was closed there, sign-ins ended here: %d", ended)
        return {"closed": True}

    return (
        route("GET", "", "read", accounts),
        route("POST", "/ticket", "read", ticket),
        route("POST", "/enter", NO_KEY, enter),
        route("POST", "/closed", NO_KEY, closed),
    )
