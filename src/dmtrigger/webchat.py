"""The public side of the chat on the owner's site (channels/web.py): the script and the requests of visitors.

A visitor is known by a random key that stays in the browser; the server keeps only its hash. The contact id comes from
another random number, so neither leads to the other. A message goes into the inbox like a webhook and wakes the worker.

Origin keeps the pages of other sites out. A program can send any Origin it likes, so the limits are for programs.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.message import Message
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

from .contacts import derived_id
from .inbox import clean_inbound

log = logging.getLogger("dmtrigger.webchat")

MAX_BODY = 16 * 1024
TEXT_MAX = 1000
WAIT_S = 20.0                       # one long poll
LOOK_S = 1.0                        # how often a poll looks whether its browser is still there
MAX_WAITING = 12                    # browsers that wait at once; the others are answered at once and ask again
MAX_WAITING_EACH = 3                # tabs of one visitor, and browsers of one address
MAX_BODIES_EACH = 2                 # messages of one address that are still arriving; one visitor has one at a time
SESSIONS_PER_HOUR = 5               # of one address
SESSIONS_PER_HOUR_NETWORK = 50      # of one network, see _network
LIVE_PER_ADDRESS = 20               # conversations of one address in which somebody wrote within a day
MESSAGES_PER_MINUTE = 20            # of one visitor
MESSAGES_PER_DAY = 300              # of one visitor
MESSAGES_PER_HOUR_ADDRESS = 400     # of all visitors with one address
MESSAGES_PER_HOUR_NETWORK = 800     # of all visitors from one network, see _network
MESSAGES_PER_HOUR = 2000            # of all visitors together
POLLS_PER_MINUTE = 120              # of one visitor
MAX_SILENT = 2000                   # conversations in which the visitor has not written yet
SILENT_S = 900                      # the script writes right after it opens one, so older ones are of no use
DAY = 86400
KEY_IDLE_S = 30 * DAY               # a key nobody has written with for so long opens nothing any more
PAGE = 100                          # messages in one answer
ADDRESSES_KEPT = 10_000
PATHS = {"/chat.js": "script", "/chat/session": "session", "/chat/messages": "messages", "/chat/preview": "preview"}
METHODS = {"script": ("GET",), "preview": ("GET",), "session": ("POST",), "messages": ("GET", "POST")}
VISITOR = "visitor"                 # kind of a row the visitor wrote; the other kinds are ours

_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43})")
_BREAK = re.compile(r"\r\n?")
_NUMBER = re.compile(r"[0-9]{1,18}")
_JSON = "application/json; charset=utf-8"


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes = b""
    content_type: str = _JSON
    headers: dict[str, str] = field(default_factory=dict)


class Refused(Exception):
    def __init__(self, status: int, code: str, *, retry_after: float = 0):
        self.status, self.code, self.retry_after = status, code, retry_after
        super().__init__(code)


class Rate:
    """At most ``limit`` per ``window`` seconds for each key. In memory only: an address is never written down."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float]):
        self.limit, self.window, self._clock = limit, window, clock
        self._seen: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        """Refuse like ``take``, and count nothing."""
        now = self._clock()
        with self._lock:
            times = [at for at in self._seen.get(key, ()) if at > now - self.window]
        if len(times) >= self.limit:
            raise Refused(429, "too_many", retry_after=times[0] + self.window - now)

    def take(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            times = self._seen.setdefault(key, deque())
            self._seen.move_to_end(key)
            while times and times[0] <= now - self.window:
                times.popleft()
            if len(times) >= self.limit:
                raise Refused(429, "too_many", retry_after=times[0] + self.window - now)
            times.append(now)
            while len(self._seen) > ADDRESSES_KEPT:
                self._seen.popitem(last=False)


def buttons_of(payload: dict) -> Iterator[dict]:
    """The buttons of a stored message in the order in which the browser numbers them."""
    yield from payload.get("buttons", ())
    yield from payload.get("replies", ())
    for card in payload.get("cards", ()):
        yield from card.get("buttons", ())


def _view(row: Any) -> dict:
    """A message for the browser. Payloads of buttons stay here: the browser names a button by its place."""
    payload = json.loads(row["payload"])
    out = {"id": row["id"], "at": round(row["created_at"]), "from": "visitor" if row["kind"] == VISITOR else "bot"}
    if row["client_id"]:
        out["client_id"] = row["client_id"]
    places = {id(button): place for place, button in enumerate(buttons_of(payload))}

    def show(button: dict) -> dict:
        target = {"url": button["url"]} if "url" in button else {"press": places[id(button)]}
        return {"title": button["title"], **target}

    for key in ("text", "image"):
        if payload.get(key):
            out[key] = payload[key]
    for key in ("buttons", "replies"):
        if payload.get(key):
            out[key] = [show(button) for button in payload[key]]
    if "cards" in payload:
        out["cards"] = [{**card, "buttons": [show(button) for button in card.get("buttons", ())]}
                        for card in payload["cards"]]
    return out


class WebChat:
    def __init__(self, engine, *, wake: Callable[[], None], monotonic: Callable[[], float] = time.monotonic):
        self.engine, self.db, self.channel = engine, engine.db, engine.graph
        self._wake_worker = wake
        self._prefix = urlsplit(self.channel.public_url).path
        site = urlsplit(self.channel.public_url)
        # where the preview lives, as a browser writes it: without the port that https has anyway
        self._own = f"{site.scheme}://{site.netloc}".lower().removesuffix(":443") if site.netloc else ""
        self._sessions = Rate(SESSIONS_PER_HOUR, 3600, monotonic)
        self._sessions_network = Rate(SESSIONS_PER_HOUR_NETWORK, 3600, monotonic)
        self._polls = Rate(POLLS_PER_MINUTE, 60, monotonic)
        self._from_address = Rate(MESSAGES_PER_HOUR_ADDRESS, 3600, monotonic)
        self._from_network = Rate(MESSAGES_PER_HOUR_NETWORK, 3600, monotonic)
        self._from_all = Rate(MESSAGES_PER_HOUR, 3600, monotonic)
        self._opened: OrderedDict[str, list[str]] = OrderedDict()      # address: its visitors; in memory only, like Rate
        self._changed = threading.Condition()
        self._generation = 0
        self._waiting: Counter[str] = Counter()
        self._waiting_at: Counter[str] = Counter()          # the same by address
        self._bodies: Counter[str] = Counter()              # by the hash of the key and by address
        self._bodies_lock = threading.Lock()
        self._stopped = False
        self._told = False
        self.channel.arrived = self.arrived

    def arrived(self) -> None:
        """A message was written: those who wait look whether it is theirs."""
        with self._changed:
            self._generation += 1
            self._changed.notify_all()

    def stop(self) -> None:
        with self._changed:
            self._stopped = True
            self._changed.notify_all()

    # ------------------------------------------------------------------ http
    def find(self, path: str) -> str | None:
        """The name of our path, whether or not the reverse proxy strips the prefix of public_url."""
        if self._prefix and path.startswith(self._prefix + "/") and path[len(self._prefix):] in PATHS:
            return PATHS[path[len(self._prefix):]]
        return PATHS.get(path)

    def body_limit(self, method: str, name: str, headers: Message) -> int:
        """How much of a body is worth reading: nothing unless a known visitor sends a message from an allowed page."""
        if method != "POST" or name != "messages":
            return 0
        try:
            self._origin(headers)
            self._visitor(self._key(headers))
        except Refused:
            return 0
        return MAX_BODY

    @contextmanager
    def body_place(self, headers: Message, peer: str) -> Iterator[bool]:
        """Whether this visitor may send a body now. Nobody holds the places of the others with slow requests."""
        key, address = self._key(headers), self._address(peer, headers)
        with self._bodies_lock:
            free = not self._bodies[key] and self._bodies[address] < MAX_BODIES_EACH
            if free:
                self._bodies.update((key, address))
        try:
            yield free
        finally:
            with self._bodies_lock:
                if free:
                    self._bodies.subtract((key, address))
                self._bodies += Counter()                   # drops the zeros

    def handle(self, method: str, name: str, query: dict[str, str], headers: Message, body: bytes,
               peer: str, gone: Callable[[], bool] = lambda: False) -> Answer:
        shared = {"X-Content-Type-Options": "nosniff"}
        if name in ("script", "preview"):
            if method not in METHODS[name]:
                return Answer(405, headers={**shared, "Allow": ", ".join(METHODS[name])})
            return self._script(headers) if name == "script" else self._preview(query, headers)
        shared.update({"Cache-Control": "no-store", "Vary": "Origin"})
        try:
            origin = self._origin(headers)
            shared["Access-Control-Allow-Origin"] = origin
            shared["Access-Control-Expose-Headers"] = "Retry-After"
            if method == "OPTIONS":
                return Answer(204, headers={**shared, "Access-Control-Allow-Methods": ", ".join(METHODS[name]),
                                            "Access-Control-Allow-Headers": "Authorization, Content-Type",
                                            "Access-Control-Max-Age": "7200"})
            if method not in METHODS[name]:
                raise Refused(405, "method")
            if name == "session":
                status, out = 201, self._open(self._address(peer, headers))
            elif method == "POST":
                status, out = 202, self._receive(self._key(headers), body, self._address(peer, headers))
            else:
                status, out = 200, self._messages(self._key(headers), query, gone, self._address(peer, headers))
        except Refused as exc:
            if exc.retry_after:
                shared["Retry-After"] = str(max(1, round(exc.retry_after)))
            status, out = exc.status, {"error": exc.code}
        return Answer(status, json.dumps(out, ensure_ascii=False).encode("utf-8"), headers=shared)

    def _origin(self, headers: Message) -> str:
        origin = headers.get("Origin")
        if origin is None and headers.get("Sec-Fetch-Site") == "same-origin" and self._own:
            return self._own                # a browser leaves Origin out of a GET to the same site: the preview page
        if origin and (origin in self.channel.origins or origin == self._own):
            return origin
        raise Refused(403, "origin")

    def _address(self, peer: str, headers: Message) -> str:
        """The address to count by. Only a proxy on this machine is believed; the last entry is the one it added."""
        address = ipaddress.ip_address(peer.partition("%")[0])
        forwarded = ",".join(headers.get_all("X-Forwarded-For") or ())
        if forwarded and address.is_loopback:
            try:
                address = ipaddress.ip_address(forwarded.rpartition(",")[2].strip())
            except ValueError:
                pass
        elif forwarded and not self._told:
            self._told = True
            log.warning("the proxy is not on this machine: all visitors count as one address")
        address = getattr(address, "ipv4_mapped", None) or address
        if address.version == 6:                                        # one home has a whole /64
            return str(ipaddress.ip_network((address, 64), strict=False))
        return str(address)

    @staticmethod
    def _key(headers: Message) -> str:
        match = _BEARER.fullmatch(headers.get("Authorization") or "")
        if match is None:
            raise Refused(401, "session")
        return _hash(match[1])

    # ------------------------------------------------------------------ visitors
    def _open(self, address: str) -> dict:
        now = self.db.clock()
        self._sessions_network.check(_network(address))     # who is refused here uses up nothing of the others
        self._sessions.take(address)
        self._sessions_network.take(_network(address))
        key, visitor = secrets.token_urlsafe(32), derived_id("web:" + secrets.token_hex(16))
        with self.db.tx() as c:                 # its lock also guards self._opened
            living = self._living(c, address, now)
            c.execute("DELETE FROM web_sessions WHERE last_at IS NULL AND created_at<=?", (now - SILENT_S,))
            silent, oldest = c.execute("SELECT COUNT(*), MIN(created_at) FROM web_sessions WHERE last_at IS NULL").fetchone()
            if silent >= MAX_SILENT:
                log.warning("no more new visitors for now: %d have not written yet", silent)
                raise Refused(429, "full", retry_after=oldest + SILENT_S - now)
            c.execute("INSERT INTO web_sessions (visitor, key_hash, created_at) VALUES (?, ?, ?)",
                      (visitor, _hash(key), now))
            self._opened[address] = [*living, visitor]
            self._opened.move_to_end(address)
            while len(self._opened) > ADDRESSES_KEPT:
                self._opened.popitem(last=False)
        return {"key": key}

    def _living(self, c: Any, address: str, now: float) -> list[str]:
        """The visitors of this address whose conversations go on. Refuses when there are too many of them."""
        known = self._opened.get(address, [])
        living = [row[0] for row in c.execute(
            f"SELECT visitor FROM web_sessions WHERE visitor IN ({','.join('?' * len(known))}) "
            "AND COALESCE(last_at, created_at)>?", (*known, now - DAY))]
        if len(living) >= LIVE_PER_ADDRESS:
            raise Refused(429, "too_many", retry_after=3600)
        return living

    def _visitor(self, key: str) -> str:
        """Whose key it is. The lock of the database is taken again inside a transaction."""
        row = self.db.q1("SELECT visitor FROM web_sessions WHERE key_hash=? AND COALESCE(last_at, created_at)>?",
                         (key, self.db.clock() - KEY_IDLE_S))
        if row is None:
            raise Refused(401, "session")
        return row[0]

    def _receive(self, key: str, body: bytes, address: str) -> dict:
        now = self.db.clock()
        self._visitor(key)                                  # first: the body of a stranger was not even read
        client_id, text, press = _parse(body)
        with self.db.tx() as c:
            visitor = self._visitor(key)
            known = c.execute("SELECT id FROM web_messages WHERE visitor=? AND client_id=?",
                              (visitor, client_id)).fetchone()
            if known:
                return {"id": known[0]}                     # the browser did not hear the first answer
            recent = c.execute("SELECT COUNT(*), MIN(created_at) FROM web_messages WHERE visitor=? AND kind=? "
                               "AND created_at>?", (visitor, VISITOR, now - 60)).fetchone()
            if recent[0] >= MESSAGES_PER_MINUTE:
                raise Refused(429, "too_many", retry_after=recent[1] + 60 - now)
            today = c.execute("SELECT COUNT(*), MIN(created_at) FROM web_messages WHERE visitor=? AND kind=? "
                              "AND created_at>?", (visitor, VISITOR, now - DAY)).fetchone()
            if today[0] >= MESSAGES_PER_DAY:
                raise Refused(429, "too_many", retry_after=today[1] + DAY - now)
            event = {"visitor": visitor, "id": client_id, "at": now}
            if press is not None:
                button = _pressed(c, visitor, *press)
                text, event["payload"] = button["title"], button["payload"]
            event["text"] = text
            self._from_all.check("")                        # who is refused here uses up nothing of the others
            self._from_network.check(_network(address))
            self._from_address.take(address)
            self._from_network.take(_network(address))
            self._from_all.take("")
            number = c.execute("INSERT INTO web_messages (visitor, kind, payload, client_id, created_at) "
                               "VALUES (?, ?, ?, ?, ?)", (visitor, VISITOR, json.dumps({"text": text}, ensure_ascii=False),
                                                          client_id, now)).lastrowid
            c.execute("UPDATE web_sessions SET last_at=? WHERE visitor=?", (now, visitor))
            self.engine.keep(c, json.dumps(event, ensure_ascii=False).encode("utf-8"))
        self._wake_worker()
        self.arrived()                                      # for the other tabs of this visitor
        return {"id": number}

    def _messages(self, key: str, query: dict[str, str], gone: Callable[[], bool], address: str) -> dict:
        after = query.get("after", "0")
        if not _NUMBER.fullmatch(after):
            raise Refused(422, "after")
        after, deadline = int(after), time.monotonic() + WAIT_S
        wait, holds, visitor = query.get("wait") != "0", False, None
        try:
            while True:
                with self._changed:
                    generation = self._generation
                rows, visitor = self._read(key, after)
                if not holds:
                    self._polls.take(visitor)
                left = deadline - time.monotonic()
                if rows or not wait or left <= 0:
                    return {"messages": [_view(row) for row in rows]}
                with self._changed:
                    if not holds:
                        if (self._waiting.total() >= MAX_WAITING or self._waiting[visitor] >= MAX_WAITING_EACH
                                or self._waiting_at[address] >= MAX_WAITING_EACH):
                            return {"messages": []}
                        self._waiting[visitor] += 1
                        self._waiting_at[address] += 1
                        holds = True
                    while not self._stopped and self._generation == generation:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            break
                        if gone():                          # the tab was closed: the place is for somebody else
                            return {"messages": []}
                        self._changed.wait(min(left, LOOK_S))
                    if self._stopped:
                        return {"messages": []}
        finally:
            if holds:
                with self._changed:
                    self._waiting[visitor] -= 1
                    if not self._waiting[visitor]:
                        del self._waiting[visitor]
                    self._waiting_at[address] -= 1
                    if not self._waiting_at[address]:
                        del self._waiting_at[address]

    def _read(self, key: str, after: int) -> tuple[list[Any], str]:
        """The next messages; from the start only the newest ones."""
        visitor = self._visitor(key)
        rows = self.db.q("SELECT id, kind, payload, client_id, created_at FROM web_messages WHERE visitor=? AND id>? "
                         f"ORDER BY id {'' if after else 'DESC'} LIMIT ?", (visitor, after, PAGE))
        return (rows if after else rows[::-1]), visitor

    # ------------------------------------------------------------------ files
    @cached_property
    def script(self) -> tuple[bytes, str]:
        source = (Path(__file__).parent / "webchat.js").read_text(encoding="utf-8")
        body = source.replace("/* settings */ {}", json.dumps(self.channel.look), 1).encode("utf-8")
        return body, f'"{hashlib.sha256(body).hexdigest()[:20]}"'

    def _script(self, headers: Message) -> Answer:
        body, version = self.script
        shared = {"ETag": version, "Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff",
                  "Cross-Origin-Resource-Policy": "cross-origin"}
        known = {tag.strip().removeprefix("W/") for tag in (headers.get("If-None-Match") or "").split(",")}
        if version in known:                                # a proxy that compresses makes the tag a weak one
            return Answer(304, content_type="text/javascript; charset=utf-8", headers=shared)
        return Answer(200, body, "text/javascript; charset=utf-8", shared)

    def _preview(self, query: dict[str, str], headers: Message) -> Answer:
        lang = query.get("lang") or (headers.get("Accept-Language") or "").strip()[:2].lower()
        page = _PREVIEW % {"css": _PREVIEW_CSS, **_PREVIEW_TEXT["ru" if lang == "ru" else "en"]}
        style = base64.b64encode(hashlib.sha256(_PREVIEW_CSS.encode("utf-8")).digest()).decode()
        return Answer(200, page.encode("utf-8"), "text/html; charset=utf-8", {
            "Content-Security-Policy": f"default-src 'none'; script-src 'self'; connect-src 'self'; img-src https: http:; "
                                       f"style-src 'sha256-{style}'; base-uri 'none'; frame-ancestors 'none'",
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex",
            "Referrer-Policy": "same-origin"})     # with no-referrer a browser would send Origin: null


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def _network(address: str) -> str:
    """The network around an address of WebChat._address: what one customer of a provider can easily have."""
    network = ipaddress.ip_network(address)
    return str(network.supernet(new_prefix=48 if network.version == 6 else 24))


def _parse(body: bytes) -> tuple[str, str, tuple[int, int] | None]:
    """(client id, text, None) or (client id, "", (message, place of the button))."""
    try:
        data = json.loads(body)
        client_id = data["id"]
        if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id):
            raise ValueError
        if data.keys() == {"id", "message", "button"}:
            press = data["message"], data["button"]
            if not all(type(number) is int and 0 <= number < 10**18 for number in press):
                raise ValueError
            return client_id, "", press
        if data.keys() != {"id", "text"} or not isinstance(data["text"], str):
            raise ValueError
        data["text"].encode("utf-8")                        # a lone half of an emoji cannot be stored
        text = _BREAK.sub("\n", clean_inbound(data["text"])).strip()
        if not text or len(text) > TEXT_MAX:
            raise ValueError
        return client_id, text, None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused(422, "message") from None


def _pressed(c, visitor: str, message: int, place: int) -> dict:
    """The button of a message this visitor really got."""
    row = c.execute("SELECT payload FROM web_messages WHERE id=? AND visitor=? AND kind<>?",
                    (message, visitor, VISITOR)).fetchone()
    buttons = list(buttons_of(json.loads(row[0]))) if row else []
    if place >= len(buttons) or "payload" not in buttons[place]:
        raise Refused(422, "button")
    return buttons[place]


_PREVIEW_CSS = """
:root { color-scheme: light dark; --line: #e0e2e6; --soft: #f1f2f4; --text: #17181b; --muted: #5a5d66; --bg: #fff; }
@media (prefers-color-scheme: dark) {
  :root { --line: #2a2c31; --soft: #1f2024; --text: #f1f0ec; --muted: #a2a4ab; --bg: #141518; }
}
* { box-sizing: border-box; margin: 0; }
body { background: var(--bg); color: var(--text); font: 16px/1.55 system-ui, sans-serif; }
main { max-width: 680px; margin: 0 auto; padding: 12vh 24px 120px; display: grid; gap: 18px; }
h1 { font-size: 30px; line-height: 1.2; letter-spacing: -.02em; }
p { color: var(--muted); }
i { display: block; height: 14px; border-radius: 7px; background: var(--soft); }
i:nth-of-type(3n) { width: 62%; }
hr { width: 100%; border: 0; border-top: 1px solid var(--line); margin: 14px 0; }
"""
_PREVIEW_TEXT = {
    "en": {"lang": "en", "title": "Preview of the chat", "head": "This is how the chat looks on a page",
           "text": "Press the button in the corner and write something. The chat is real: your flows answer, and the "
                   "conversation appears in the inbox of the panel."},
    "ru": {"lang": "ru", "title": "Предпросмотр чата", "head": "Так чат выглядит на странице",
           "text": "Нажмите на кнопку в углу и напишите что-нибудь. Чат настоящий: вам ответят ваши сценарии, а разговор "
                   "появится в панели, в разделе «Диалоги»."},
}
_PREVIEW = """<!doctype html>
<html lang="%(lang)s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title><style>%(css)s</style></head>
<body><main><h1>%(head)s</h1><p>%(text)s</p><hr><i></i><i></i><i></i><i></i><i></i><i></i></main>
<script src="../chat.js" async></script></body></html>
"""
