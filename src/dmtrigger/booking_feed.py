"""The bookings as a calendar the owner's own calendar app reads: `<public_url>/bookings/feed/<secret>.ics`.

Whoever has the address can read it, so it carries times and titles of services only. A new address ends the old one.
"""
from __future__ import annotations

import hmac
import json
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .booking import _WORDS, language
from .store import Store

STATE_KEY = "booking_feed"
PAST_S = 31 * 86400
_PATH = "/bookings/feed/"
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")          # secrets.token_urlsafe(32)


def view(db: Store, public_url: str) -> dict:
    """`url` is None while the feed is off, or when the server has no public address."""
    secret = db.get_state(STATE_KEY)
    return {"available": bool(public_url), "url": f"{public_url}{_PATH}{secret}.ics" if secret and public_url else None}


def replace(db: Store) -> None:
    with db.tx() as c:
        Store.set_state(c, STATE_KEY, secrets.token_urlsafe(32))


def turn_off(db: Store) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM account_state WHERE key=?", (STATE_KEY,))


def _escape(text: str) -> str:
    return re.sub(r"([\\;,])", r"\\\1", text).replace("\n", "\\n")


def _fold(line: str) -> str:
    """At most 75 bytes in a line, never through the middle of a character."""
    parts, current, size = [], "", 0
    for ch in line:
        width = len(ch.encode("utf-8"))
        if size + width > 75:
            parts.append(current)
            current, size = " ", 1
        current, size = current + ch, size + width
    return "\r\n".join([*parts, current])


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def calendar(db: Store, *, now: float) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DM Trigger//Bookings//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH"]
    for row in db.q("SELECT b.*, s.spec FROM bookings b JOIN booking_services s ON s.id=b.service_id "
                    "WHERE b.state<>'cancelled' AND b.ends_at>? ORDER BY b.starts_at, b.id", (now - PAST_S,)):
        title = json.loads(row["spec"])["title"]
        if row["block"]:
            title = _WORDS[language(title)]["block"].format(title)
        lines += ["BEGIN:VEVENT", f"UID:booking-{row['id']}-{int(row['created_at'])}@dmtrigger",
                  f"DTSTAMP:{_utc(now)}", f"DTSTART:{_utc(row['starts_at'])}",
                  f"DTEND:{_utc(row['ends_at'])}",
                  f"SUMMARY:{_escape(title)}", f"STATUS:{'TENTATIVE' if row['state'] == 'pending' else 'CONFIRMED'}",
                  "END:VEVENT"]
    return "".join(_fold(line) + "\r\n" for line in [*lines, "END:VCALENDAR"])


class Feed:
    """The public side: GET /bookings/feed/<secret>.ics, whether or not the web server strips the path of public_url."""

    def __init__(self, store: Store, public_url: str):
        self.store = store
        self._prefix = urlsplit(public_url).path

    def answer(self, path: str) -> bytes | None:
        """None: not our path. Empty: a wrong or replaced secret. Raises sqlite3.Error."""
        rest = path[len(self._prefix):] if self._prefix and path.startswith(self._prefix + _PATH) else path
        if not rest.startswith(_PATH) or not rest.endswith(".ics"):
            return None
        given, saved = rest[len(_PATH):].removesuffix(".ics"), self.store.get_state(STATE_KEY)
        if not saved or not _SECRET.fullmatch(given) or not hmac.compare_digest(given, saved):
            return b""
        return calendar(self.store, now=self.store.clock()).encode("utf-8")
