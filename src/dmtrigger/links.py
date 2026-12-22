"""Link buttons of flows that lead through our own address, so that opening them can be counted.

The short address is `<public_url>/r/<token>`. The row is written in the transaction that queues the message, so a retry
of the job carries the same address. Where a token leads comes from the database only, never from the request.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import analytics
from .store import Store

log = logging.getLogger("dmtrigger.links")

STATE_KEY = "track_links"           # account_state: written by the engine at start, None when links stay direct
CARD_LINKS_KEY = "card_links"       # account_state: Channel.card_links, written in the same way
KEEP = 365 * 86400.0                # after that the short address answers 404
TOKEN_CHARS = 22                    # secrets.token_urlsafe(16)
WAIT_S = 1.0                        # for a busy database
REPEAT_S = 3.0                      # a press of the same link counts again after this long
MAX_COUNTED_PER_S = 20              # presses written down for the whole account; the redirect works above it too
ASSUMED = {"base": "", "room": None}  # for a simulation without a server: every link is counted
MAX_WRITERS = 4                     # requests that may wait for the database; the others only redirect
_TOKEN = re.compile(r"[A-Za-z0-9_-]{%d}" % TOKEN_CHARS)
_ROW_CHARS = 4                      # a channel may put a number, ": " or line breaks around every part
# The browsers inside Instagram (Mozilla ... Instagram ...), Telegram and TikTok (BytedanceWebview, musical_ly) are
# people, and so is the owner of a CUBOT phone.
_ROBOT = re.compile(r"(?<!cu)bot(?![a-z])|crawl|spider|preview|external(?:hit|agent|fetcher)|facebookcatalog|"
                    r"^whatsapp/|^instagram\b|slurp|embedly|vkshare|slack-imgproxy", re.IGNORECASE)
_URL_CHARS = "%!$&'()*+,;=:@/?#[]~-._"


def setting(public_url: str, room: int | None) -> dict | None:
    """What queue_message needs. ``room``: UTF-16 units of a message in a channel that writes links into the text."""
    return {"base": public_url + "/r/", "room": room} if public_url else None


def location(url: str) -> str | None:
    """The address as a Location header may carry it; None when it cannot, then the button keeps it as it is."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host:
            return None
        if url.isascii() and url.isprintable() and " " not in url:
            return url
        netloc = parts.netloc
        if not netloc.isascii():
            if any(ch in host for ch in "\u00df\u03c2\u200c\u200d"):      # Python's older IDNA would name another host
                return None
            netloc = host.encode("idna").decode("ascii") + (f":{parts.port}" if parts.port else "")
        return quote(parts._replace(netloc=netloc).geturl(), safe=_URL_CHARS)
    except ValueError:                                                   # UnicodeError included
        return None


def _length(params: dict) -> int:
    """At least what a channel without link buttons makes of the message, in UTF-16 units."""
    cards = params.get("cards", [])
    rows = [*params["buttons"], *params.get("quick_replies", []), *cards,
            *(button for card in cards for button in card.get("buttons", []))]
    keys = ("title", "subtitle", "image_url", "url")
    parts = [params["text"], *(row[key] for row in rows for key in keys if key in row)]
    return sum(len(part.encode("utf-16-le", "surrogatepass")) // 2 + _ROW_CHARS for part in parts)


def counted(params: dict, buttons: list[tuple[str, dict]], tracking: dict | None) -> list[tuple[str, dict]]:
    """Those of the link buttons that get our address; ``tracking`` is what `setting` returned."""
    if not tracking or not buttons:
        return []
    room, short = tracking["room"], len(tracking["base"]) + TOKEN_CHARS
    longer = sum(max(0, short - len(button["url"])) for _, button in buttons)
    fits = room is None or _length(params) + longer <= room              # a message that arrives beats a counted one
    return [(button_id, button) for button_id, button in buttons
            if location(button["url"]) is not None and (fits or len(button["url"]) >= short)]


def limits(c) -> dict:
    """What decides whether the links of a message fit into it: the settings the engine wrote at its last start."""
    return {row[0]: json.loads(row[1]) for row in c.execute(
        "SELECT key, value FROM account_state WHERE key IN (?, ?)", (STATE_KEY, CARD_LINKS_KEY))}


def never_fit(node: dict, limits: dict) -> bool:
    """Whether the links that the channel writes into the text of a valid message are too long whatever it says."""
    if not limits.get(CARD_LINKS_KEY):
        return False
    most, room = limits[CARD_LINKS_KEY]
    tracking = limits.get(STATE_KEY)
    short = len(tracking["base"]) + TOKEN_CHARS if tracking else None
    for block in node["blocks"]:
        cards = block.get("cards", [block] if block["type"] == "image" else [])
        buttons = [button for card in cards for button in card.get("buttons", ())]
        # the address of a product is known only when the message is sent
        found = []
        for url in (button["url"] for button in buttons if "url" in button and len(buttons) > most):
            size = len(url.encode("utf-16-le", "surrogatepass")) // 2
            found.append(min(size, short) if short is not None and location(url) is not None else size)
        if len(cards) == 1:
            picture = cards[0].get("image_url") or cards[0].get("url") or ""
            found += [len(picture.encode("utf-16-le", "surrogatepass")) // 2] if picture else []
        if sum(found) + len(found) - 1 > room:
            return True
    return False


def opened(c, run_id: int) -> dict[str, bool]:
    """The counted link buttons this run has sent, as `<node id>.<button id>`, and whether the person opened them."""
    return {f"{row[0]}.{row[1]}": bool(row[2]) for row in c.execute(
        "SELECT node_id, button_id, MAX(first_click_at IS NOT NULL) FROM tracked_links WHERE run_id=? "
        "GROUP BY node_id, button_id", (run_id,))}


def track(c, params: dict, buttons: list[tuple[str, dict]], *, run_id: int, flow_id: str, node_id: str,
          contact_id: str, now: float) -> None:
    """Give the link buttons of a message that is about to be queued our address.

    ``buttons`` are (id, button inside ``params``); ``params["links"]`` keeps the original addresses.
    """
    row = c.execute("SELECT value FROM account_state WHERE key=?", (STATE_KEY,)).fetchone()
    current = json.loads(row[0]) if row else None
    chosen = counted(params, buttons, current)
    if not chosen:
        return
    run = c.execute("SELECT r.created_at, COALESCE(r.run_group, (SELECT l.run_group FROM tracked_links l "
                    "WHERE l.run_id=r.id LIMIT 1)) FROM flow_runs r WHERE r.id=?", (run_id,)).fetchone()
    started_at, group = run[0], run[1] or secrets.token_hex(8)
    links = {}
    for button_id, button in chosen:
        url, token = button["url"], secrets.token_urlsafe(16)
        c.execute("INSERT INTO tracked_links (token, run_id, flow_id, node_id, button_id, url, contact_id, created_at, "
                  "run_group, run_started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (token, run_id, flow_id, node_id, button_id, url, contact_id, now, group, started_at))
        button["url"] = current["base"] + token
        links[button["url"]] = url
    params["links"] = links


def is_robot(user_agent: str) -> bool:
    """Programs that open a link to draw its preview."""
    return _ROBOT.search(user_agent) is not None


def is_prefetch(headers: Mapping[str, str]) -> bool:
    """A browser that loads the page in advance, before anybody pressed."""
    asked = " ".join(headers.get(name) or "" for name in ("Sec-Purpose", "Purpose", "X-Moz")).lower()
    return "prefetch" in asked or "prerender" in asked


class Links:
    """The public side: what GET /r/<token> needs. Works also while the setting is off, for links sent before."""

    def __init__(self, store: Store, public_url: str, *, clock=time.monotonic):
        self.store = store
        self._prefix = urlsplit(public_url).path
        self._clock = clock
        self._lock = threading.Lock()
        self._writers = threading.BoundedSemaphore(MAX_WRITERS)
        self._counted: OrderedDict[str, float] = OrderedDict()      # of the last REPEAT_S, oldest first

    def token(self, path: str) -> str | None:
        """What follows /r/, whether or not the reverse proxy strips the prefix of public_url; None for other paths.

        The prefix may itself begin with /r: below it only <prefix>/r/ is ours, the rest is the webhook and the login.
        """
        inside = bool(self._prefix) and (path == self._prefix or path.startswith(self._prefix + "/"))
        rest = path[len(self._prefix):] if inside else path
        if rest.startswith("/r/"):
            return rest[3:] if _TOKEN.fullmatch(rest[3:]) else ""
        if inside and self._prefix == "/r" and _TOKEN.fullmatch(rest[1:]):
            return rest[1:]                          # the prefix was stripped and this /r is the one of the link
        return None

    def address(self, token: str) -> str | None:
        """Read past the lock of the store: a person must not wait for a long write."""
        if not token:
            return None
        sql, args = "SELECT url FROM tracked_links WHERE token=?", (token,)
        if self.store.path == ":memory:":
            row = self.store.q1(sql, args)
        else:
            con = sqlite3.connect(Path(self.store.path).absolute().as_uri() + "?mode=ro", uri=True, timeout=WAIT_S)
            try:
                row = con.execute(sql, args).fetchone()
            finally:
                con.close()
        return location(row[0]) if row else None

    def _may_count(self, token: str) -> bool:
        """Whoever has one valid link must not be able to keep the database busy."""
        now = self._clock()
        with self._lock:
            while self._counted and next(iter(self._counted.values())) <= now - REPEAT_S:
                self._counted.popitem(last=False)
            last = next(islice(reversed(self._counted.values()), MAX_COUNTED_PER_S - 1, None), None)
            if token in self._counted or last is not None and last > now - 1:
                return False
            self._counted[token] = now
            return True

    def clicked(self, token: str) -> None:
        """Count a press. A lost one is only a smaller number, so this never raises."""
        if not self._writers.acquire(blocking=False):
            return
        try:
            if self._may_count(token):
                self._count(token)
        finally:
            self._writers.release()

    def _count(self, token: str) -> None:
        try:
            with self.store.tx(wait=WAIT_S) as c:
                row = c.execute("SELECT * FROM tracked_links WHERE token=?", (token,)).fetchone()
                if row is None:
                    return
                now = self.store.clock()
                c.execute("UPDATE tracked_links SET clicks=clicks+1, first_click_at=COALESCE(first_click_at, ?) "
                          "WHERE token=?", (now, token))
                if row["first_click_at"] is None:
                    meta = {"button_id": row["button_id"], "group": row["run_group"],
                            "started_at": row["run_started_at"]}
                    if row["run_id"] is not None:
                        meta["run_id"] = row["run_id"]
                    analytics.record(c, analytics.LINK_CLICKED, at=now, contact_id=row["contact_id"],
                                     flow_id=row["flow_id"], node_id=row["node_id"], button_id=row["button_id"],
                                     meta=meta, event_key=f"link:{token}")
        except Exception as exc:
            log.warning("a click was not counted: %s", type(exc).__name__)
