"""Photos of the people and of the connected account, for the panel.

The bot never needs them, so they are asked for only when somebody looks at the person, and they are kept in memory
only: nothing to erase from the disk or from a backup. Instagram's own links end after a while and would tell it who
opens the panel, so the picture goes through this server.
"""
from __future__ import annotations

import base64
import copy
import http.client
import logging
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from .api import APIError, Request, Response, Route, json_ok
from .contacts import _check_id, ContactError
from .meta import Graph, Result
from .outbound_http import TOTAL_SECONDS, OutboundError, _PinnedConnection, _target
from .store import Store

log = logging.getLogger("dmtrigger.faces")

CONTACT_PATH = "/api/v1/contacts/{contact_id}/photo"
ACCOUNT_PATH = "/api/v1/account/photo"
HOSTS = (".cdninstagram.com", ".fbcdn.net")
MAX_PHOTO = 512 * 1024
KEEP_S = 86400
KEEP_BYTES = 16 << 20
AGAIN_S = 600               # after a failure, or when a person without a photo has written again
REST_S = 3600               # after Meta asked to slow down: messages need the allowance more than photos
AT_ONCE = 4
WAIT_S = 10
_KINDS = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))


def download(url: str) -> bytes:
    """A picture from the servers of Instagram, and from nowhere else."""
    host = (urlsplit(url).hostname or "").lower()
    if not host.endswith(HOSTS):
        raise OutboundError("https_host_not_allowed")
    host, path = _target(url, frozenset((host,)))
    connection = _PinnedConnection(host, time.monotonic() + TOTAL_SECONDS)
    try:
        connection.request("GET", path, headers={"Accept": "image/jpeg, image/png", "Connection": "close"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise OutboundError("https_status_error", status=response.status)
            raw = response.read(MAX_PHOTO + 1)
            # a transfer cut short by the deadline would be half of a picture
            if response.length:
                raise OutboundError("https_timeout")
    except (OSError, http.client.HTTPException):
        raise OutboundError("https_request_failed") from None
    finally:
        if connection.watchdog is not None:
            connection.watchdog.cancel()
        connection.close()
    if len(raw) > MAX_PHOTO:
        raise OutboundError("https_response_too_large")
    return raw


def _as_data(raw: bytes) -> str | None:
    """The address of the picture for <img>. The first bytes decide what it is, not the answer of the other server."""
    for start, kind in _KINDS:
        if raw.startswith(start):
            return f"data:{kind};base64,{base64.b64encode(raw).decode('ascii')}"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return f"data:image/webp;base64,{base64.b64encode(raw).decode('ascii')}"
    return None


class Faces:
    def __init__(self, graph, db: Store, *, clock: Callable[[], float] = time.time,
                 fetch: Callable[[str], bytes] = download):
        self._graph, self._db, self._clock, self._fetch = graph, db, clock, fetch
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._busy: dict[tuple[str, str], threading.Lock] = {}
        # (account, person) -> when it was asked, until when it holds, the last action of the person, the photo
        self._kept: dict[tuple[str, str], tuple[float, float, float | None, str | None]] = {}
        self._rest_until = 0.0

    def forget(self, contact_id: str) -> None:
        with self._lock:
            for key in [key for key in self._kept if key[1] == contact_id]:
                del self._kept[key]

    def _known(self, key: tuple[str, str], acted: float | None) -> tuple[bool, str | None]:
        now = self._clock()
        with self._lock:
            self._kept = {k: v for k, v in self._kept.items() if v[0] <= now < v[1]}
            found = self._kept.get(key)
            if found is None or (found[3] is None and found[2] != acted and now - found[0] >= AGAIN_S):
                return False, None
            return True, found[3]

    def _keep(self, key: tuple[str, str], acted: float | None, photo: str | None, seconds: float) -> None:
        now = self._clock()
        with self._lock:
            self._kept.pop(key, None)
            self._kept[key] = (now, now + seconds, acted, photo)
            size = sum(len(v[3] or "") for v in self._kept.values())
            while size > KEEP_BYTES or len(self._kept) > 5000:
                size -= len(self._kept.pop(next(iter(self._kept)))[3] or "")

    def _may_ask(self) -> bool:
        now = self._clock()
        return (now >= self._rest_until and not self._db.get_state("token_blocked")
                and all(now >= float(self._db.get_state(name, 0) or 0)
                        for name in ("pause_all_until", "pause_messages_until")))

    def _ask(self, path: str, fields: str) -> tuple[Result, bool]:
        # a copy: the worker reads the notes that a call leaves on the channel it sends through
        result = copy.copy(self._graph).get(path, {"fields": fields})
        if result.outcome in ("rate_limit", "blocked"):
            self._rest_until = self._clock() + max(REST_S, float(result.pause_s or 0))
            log.warning("reading a photo was refused: %s, code %s", result.outcome, result.code)
        return result, result.ok and isinstance(result.data, dict)

    def _photo(self, key: tuple[str, str], acted: float | None, path: str, fields: str, link: str,
               learn: Callable[[dict], None] = lambda data: None) -> str | None:
        known, photo = self._known(key, acted)
        if known or not self._may_ask():
            return photo
        with self._lock:
            one = self._busy.setdefault(key, threading.Lock())
        if not self._slots.acquire(timeout=WAIT_S):
            raise APIError(503, "busy", "Too many photos are being loaded. Try again.")
        try:
            with one:                               # two open tabs make one request
                known, photo = self._known(key, acted)
                if known or not self._may_ask():
                    return photo
                result, answered = self._ask(path, fields)
                if not answered:
                    # a person who never wrote has not agreed to show the profile: Meta says no until they do
                    self._keep(key, acted, None, KEEP_S if result.outcome == "permanent" else AGAIN_S)
                    return None
                learn(result.data)
                url, keep = result.data.get(link), KEEP_S
                if isinstance(url, str) and url:
                    try:
                        photo = _as_data(self._fetch(url))
                    except OutboundError as exc:
                        log.info("a photo was not loaded: %s", exc)
                        keep = AGAIN_S
                self._keep(key, acted, photo, keep)
                return photo
        finally:
            self._slots.release()
            with self._lock:
                self._busy.pop(key, None)

    def _ready(self) -> bool:
        return bool(getattr(self._graph, "has_photos", False) and self._graph.ready)

    def person(self, contact_id: str) -> dict:
        """``named``: the username was not known, or was another one, until now."""
        row = self._db.q1("SELECT last_user_action_at FROM contacts WHERE igsid=? AND deleted_at IS NULL", (contact_id,))
        if row is None:
            self.forget(contact_id)
            raise APIError(404, "not_found", "contact not found")
        named = False

        def learn(data: dict) -> None:
            nonlocal named
            from .flow import _clean_name

            name = data.get("username")
            name = _clean_name(name, 100) if isinstance(name, str) else None
            if name:
                with self._db.tx() as c:
                    named = c.execute("UPDATE contacts SET username=? WHERE igsid=? AND deleted_at IS NULL "
                                      "AND username IS NOT ?", (name, contact_id, name)).rowcount == 1

        # every id of Instagram is digits: nothing else may become a part of the address
        if not self._ready() or not (contact_id.isascii() and contact_id.isdigit()):
            return {"photo": None, "named": False}
        photo = self._photo((self._graph.ig, contact_id), row["last_user_action_at"], contact_id,
                            "username,profile_pic", "profile_pic", learn)
        if self._db.q1("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL", (contact_id,)) is None:
            self.forget(contact_id)                 # erased while the photo was loading
            raise APIError(404, "not_found", "contact not found")
        return {"photo": photo, "named": named}

    def account(self) -> dict:
        if not self._ready():
            return {"photo": None}
        path = "me" if self._graph.login == "instagram" else self._graph.ig
        return {"photo": self._photo((self._graph.ig, ""), None, path, "profile_picture_url", "profile_picture_url")}


def face_routes(faces: Faces) -> tuple[Route, ...]:
    def checked(req: Request) -> None:
        if req.query:
            raise APIError(422, "invalid_query", "unknown query parameter")

    def person(req: Request) -> Response:
        checked(req)
        try:
            contact_id = _check_id(req.params["contact_id"])
        except ContactError as exc:
            raise APIError(422, "invalid_contact", str(exc)) from None
        return json_ok(faces.person(contact_id))

    def account(req: Request) -> Response:
        checked(req)
        return json_ok(faces.account())

    return Route("GET", CONTACT_PATH, "read", person), Route("GET", ACCOUNT_PATH, "read", account)
