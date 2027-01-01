"""Several accounts in one panel. Every account stays its own process with its own keys; a person who signed in to one with
a shared key walks over to another with a ticket (panel_tickets.py) and gets a key there that ends after a few hours, or at
once when the shared key is closed: the account it belongs to tells the others.
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from . import panel_tickets
from .api import NO_KEY, APIError, Request, Response, Route, json_ok
from .api_tokens import SESSION_S, TokenError, create_session, end_sessions, is_key
from .config import Account, PanelAccount, panel_address
from .store import Store

log = logging.getLogger("dmtrigger.accounts")
ACCOUNTS_PATH = "/api/v1/accounts"
MAX_ENTERING = 4            # strangers can ask too, and they must not take the connections of the panel
TELL_S = 4                  # how long the person who closes a key waits for the other accounts
# What a key can still open and hold after it was closed.
STAY_S = panel_tickets.TICKET_S + panel_tickets.CLOCK_SKEW_S + SESSION_S
_NO_STORE = {"Cache-Control": "no-store"}
WANTED = "accounts_wanted"  # account_state: the accounts the owner asked for, [{"username", "at"}]
MAX_WANTED = 20
KEY_S = 6                   # somebody waits at the sign-in form
FACE_S = 12                 # the other panel may have to ask Instagram first
MAX_FACE = 1 << 20          # a photo of api_faces.MAX_PHOTO as base64, with room around it
_USERNAME = re.compile(r"[a-z0-9_](?:[a-z0-9._]{0,28}[a-z0-9_])?")


def _own_address(acc: Account) -> str:
    try:
        return panel_address(acc.panel_url, "panel_url") if acc.panel_url else ""
    except ValueError:                      # allowed for the login, but no ticket goes over plain http
        return ""


def _others(acc: Account, own: str) -> tuple[PanelAccount, ...]:
    return tuple(a for a in acc.panel_accounts if a.url != own)


def _account_id(url: str) -> str:
    return url.split("://", 1)[1] if url else "local"


def known_panels(account: Callable[[], Account]) -> Callable[[], tuple[str, tuple[str, ...]]]:
    """The own address and the listed ones: what a key can be limited to (api_token_routes.py)."""

    def known() -> tuple[str, tuple[str, ...]]:
        acc = account()
        return _own_address(acc), tuple(a.url for a in acc.panel_accounts)

    return known


def _send(url: str, path: str, body: dict, most: int, timeout: float, key: str = "") -> tuple[int, object]:
    """Status and data of the answer from the panel at this address of account.toml, (0, None) without one. Follows no
    redirect."""
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.hostname, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    try:
        connection.request("POST", f"{parts.path}{ACCOUNTS_PATH}{path}", json.dumps(body).encode(), headers)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read(most))["data"] if answer.status == 200 else None
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return 0, None
    finally:
        connection.close()


def _post(url: str, path: str, notice: str, most: int, timeout: float) -> object:
    """What the other panel answers to a signed message, or None."""
    return _send(url, path, {"notice": notice}, most, timeout)[1]


def ask_ticket(url: str, key: str, audience: str) -> tuple[bool, str | None]:
    """Whether the panel at this address answered, and its ticket to ``audience`` when the key is a shared one of it."""
    status, said = _send(url, "/ticket", {"url": audience}, panel_tickets.MAX_LEN + 4096, KEY_S, key)
    ticket = said.get("ticket") if isinstance(said, dict) else None
    return status in (200, 401, 403, 422), ticket if isinstance(ticket, str) else None


def post_notice(url: str, notice: str) -> bool:
    """Whether the other panel took the notice about a closed key."""
    said = _post(url, "/closed", notice, 4096, TELL_S)
    return isinstance(said, dict) and said.get("closed") is True


def ask_photo(url: str, notice: str) -> dict | None:
    """The photo of the account behind this address, None in it when there is none. Without an answer: None."""
    said = _post(url, "/face", notice, MAX_FACE, FACE_S)
    if not isinstance(said, dict) or "photo" not in said:
        return None
    photo = said["photo"]
    return {"photo": photo if isinstance(photo, str) and photo.startswith("data:image/") else None}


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


def account_routes(account: Callable[[], Account], graph, secret: str, face: Callable[[], dict] = lambda: {"photo": None},
                   ask: Callable[[str, str], dict | None] = ask_photo,
                   ask_key: Callable[[str, str, str], tuple[bool, str | None]] = ask_ticket) -> tuple[Route, ...]:
    slots = {path: threading.BoundedSemaphore(MAX_ENTERING) for path in ("/enter", "/closed", "/face", "/key")}

    def route(method: str, path: str, scope: str, answer, agent: bool = False, log: str = "") -> Route:
        def handler(req: Request) -> Response:
            if req.query:
                raise APIError(422, "invalid_query", "unknown query parameter")
            return json_ok(answer(req), headers=_NO_STORE)
        return Route(method, ACCOUNTS_PATH + path, scope, handler, agent, log)

    def may_add(req: Request) -> bool:
        """An owner of all accounts here, also one who came over from another of them. Who came from the profile asks
        there."""
        caller = req.caller
        return bool(account().panel_add and caller["role"] == "owner" and caller["accounts"] is None
                    and (caller["shared"] or caller["issuer"] is not None)
                    and caller["issuer_url"] != account().panel_profile)

    def wanted(req: Request) -> list[dict]:
        """Without those that are in the list by now."""
        acc = account()
        there = {a.name.lstrip("@").lower() for a in acc.panel_accounts} | {acc.username.lower()}
        return [one for one in req.store.get_state(WANTED, []) if one["username"] not in there]

    def asked_name(req: Request) -> str:
        if not may_add(req):
            raise APIError(403, "not_allowed", "Only an owner whose key works in all accounts can do this.")
        body = req.json()
        name = body.get("username") if isinstance(body, dict) and set(body) == {"username"} else None
        name = name.strip().removeprefix("@").lower() if isinstance(name, str) else ""
        if not _USERNAME.fullmatch(name) or ".." in name:
            raise APIError(422, "invalid_username", "This is not a username of Instagram.")
        return name

    def want(req: Request) -> dict:
        name, acc = asked_name(req), account()
        if name in {a.name.lstrip("@").lower() for a in acc.panel_accounts} | {acc.username.lower()}:
            raise APIError(409, "already_here", "This account is already in the list.")
        with req.store.tx() as c:
            waiting = wanted(req)
            if all(one["username"] != name for one in waiting):
                if len(waiting) >= MAX_WANTED:
                    raise APIError(409, "too_many", "Too many accounts are waiting already.")
                waiting.append({"username": name, "at": req.now})
                req.store.set_state(c, WANTED, waiting)
                log.warning("another account is wanted in the panel, waiting: %d", len(waiting))
        return {"wanted": waiting}

    def unwant(req: Request) -> dict:
        name = asked_name(req)
        with req.store.tx() as c:
            waiting = [one for one in wanted(req) if one["username"] != name]
            req.store.set_state(c, WANTED, waiting)
        return {"wanted": waiting}

    def seen(req: Request) -> list[PanelAccount]:
        """The other accounts this key may know about."""
        acc = account()
        allowed, home = req.caller["accounts"], req.caller["issuer_url"]
        # the panel a sign-in came from stays reachable: only that one sends the person further
        return [a for a in _others(acc, _own_address(acc)) if allowed is None or a.url in allowed or a.url == home]

    def photo(req: Request) -> Response:
        """The photo of another account of the list. Its panel asks Instagram and remembers the answer."""
        asked = req.query.get("url") if set(req.query) == {"url"} else None
        if asked is None or asked not in {a.url for a in seen(req)}:
            raise APIError(422, "unknown_account", "This address is not in the list of accounts.")
        own = _own_address(account())
        if not secret or not own:
            return json_ok({"photo": None}, headers=_NO_STORE)
        found = ask(asked, panel_tickets.notice(secret, issuer=own, key=req.caller["id"], audience=asked, now=req.now,
                                                purpose=panel_tickets.PHOTO))
        if found is None:
            raise APIError(503, "service_unavailable", "The other account does not answer.")
        return json_ok(found, headers=_NO_STORE)

    def accounts(req: Request) -> dict:
        acc = account()
        own = _own_address(acc)
        name = next((a.name for a in acc.panel_accounts if a.url == own), None)
        others = [{"id": _account_id(a.url), "name": a.name, "url": a.url} for a in seen(req)]
        return {
            "current": {"id": _account_id(own), "name": name or (f"@{acc.username}" if acc.username else acc.name),
                        "url": own or None, "channel": graph.name, "title": graph.title},
            "accounts": others,
            "can_share": bool(secret and _others(acc, own)),
            "shared": bool(secret and req.caller["shared"]),
            "limited": req.caller["accounts"] is not None,
            "signed_in_from": req.caller["issuer"],
            "can_add": may_add(req),
            "wanted": wanted(req) if may_add(req) else [],
            "profile": profile(),
        }

    def profile() -> str | None:
        """Only where a sign-in from there can work: without the secret the panel would send people there for nothing."""
        acc = account()
        return acc.panel_profile if acc.panel_profile and secret and _own_address(acc) else None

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
        allowed = req.caller["accounts"]
        # one answer for an address outside the list of the key and for an unknown one, so nothing is learned
        if body["url"] not in {a.url for a in _others(acc, own)} or (allowed is not None and body["url"] not in allowed):
            raise APIError(422, "unknown_account", "This address is not in the list of accounts.")
        return {"ticket": panel_tickets.issue(secret, issuer=own, key=req.caller["id"], audience=body["url"],
                                              name=req.caller["name"], role=req.caller["role"], now=req.now,
                                              accounts=allowed)}

    def brought(req: Request, field: str, purpose: str) -> tuple[dict | None, str]:
        """What a signed message of the profile or of another account in the list says, with its name there, or the reason
        to refuse it."""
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
        if name is None and said["issuer"] == acc.panel_profile:
            name = "profile"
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
                                              instead_of=req.headers.get("Authorization"),
                                              accounts=said["accounts"])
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

    def find_key(req: Request) -> dict:
        """A person pasted a key here that another account of the list gave out. Only the addresses of account.toml get to
        see it, and the ticket of the one that knows it opens this account like any other."""
        try:
            body = req.json()
        except APIError:
            body = None
        key = body.get("key") if isinstance(body, dict) and set(body) == {"key"} else None
        acc = account()
        own = _own_address(acc)
        others = _others(acc, own)
        unknown = APIError(403, "unknown_key", "No account of the list knows this key as one for all accounts.")
        if not secret or not own or not others or not is_key(key):
            raise unknown
        taken = slot("/key")
        answers: dict[str, tuple[bool, str | None]] = {}
        done = threading.Semaphore(0)

        def one(url: str) -> None:
            try:
                answers[url] = ask_key(url, key, own)
            finally:
                done.release()

        try:
            for other in others:
                threading.Thread(target=one, args=(other.url,), daemon=True).start()
            deadline = time.monotonic() + KEY_S
            for _ in others:
                if not done.acquire(timeout=max(0.0, deadline - time.monotonic())):
                    break
                found = next(((url, said[1]) for url, said in answers.copy().items() if said[1]), None)
                if found:
                    return {"ticket": found[1], "from": found[0]}
        finally:
            taken.release()
        said = answers.copy()
        if all(said.get(other.url, (False, None))[0] for other in others):
            raise unknown
        raise APIError(503, "service_unavailable", "Another account does not answer.")

    def own_face(req: Request) -> dict:
        taken = slot("/face")
        try:
            said, reason = brought(req, "notice", panel_tickets.PHOTO)
            if said is None:
                log.warning("a question of another account for the photo was refused: %s", reason)
                raise APIError(403, "notice_refused", "This message is not valid.")
            return face()
        finally:
            taken.release()

    return (
        route("GET", "", "read", accounts, agent=True),
        route("GET", "/door", NO_KEY, lambda req: {"profile": profile()}),
        Route("GET", ACCOUNTS_PATH + "/photo", "read", photo),
        route("POST", "/ticket", "read", ticket, agent=True),
        route("POST", "/wanted", "admin", want, log="accounts"),
        route("POST", "/wanted/cancel", "admin", unwant, log="accounts"),
        route("POST", "/enter", NO_KEY, enter),
        route("POST", "/closed", NO_KEY, closed),
        route("POST", "/face", NO_KEY, own_face),
        route("POST", "/key", NO_KEY, find_key),
    )
