"""A chat on the owner's own site. There is no messenger outside: this server keeps the messages, browsers fetch them.

A send writes one row for the visitor and never touches the network. The public side is in webchat.py.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Callable
from urllib.parse import urlsplit

from ..config import Account, Secrets, _validate_origin
from ..events import DirectText, Event, Postback
from ..window import NO_WINDOW
from .base import Channel, Result, Transport

log = logging.getLogger("dmtrigger.web")

TITLE_MAX = 40
GREETING_MAX = 500
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_KEYS = {"allowed_origins", "title", "greeting", "color", "privacy_url"}
_LOCAL = ("localhost", "127.0.0.1", "::1")
_DEFAULT_PORT = {"https": 443, "http": 80}


def _origin(value: object) -> str:
    """An origin letter for letter as a browser sends it, or it would never match."""
    try:
        parts = urlsplit(_validate_origin(value))
    except ValueError:
        parts = None
    if (parts is None or not value.isascii() or value != value.lower() or parts.port == _DEFAULT_PORT[parts.scheme]
            or (parts.scheme == "http" and parts.hostname not in _LOCAL)):
        raise ValueError('web.allowed_origins must hold addresses like "https://example.com": https, small letters, no '
                         "path and no slash at the end; http is only for localhost")
    return value


def _text(options: dict, key: str, limit: int) -> str | None:
    value = options.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"web.{key} must be a text of 1-{limit} characters")
    return value.strip()


class Web(Channel):
    name = "web"
    title = "Website chat"
    dm_window = NO_WINDOW               # our own chat: the message waits until the visitor comes back
    allows_mailings = False             # nothing tells a visitor who has left that there is a new message
    needs_secrets = False
    max_body = 0                        # no webhooks: nothing of a stranger is read outside webchat.py

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        options = account.options
        unknown = set(options) - _KEYS
        if unknown:
            raise ValueError(f"unknown web keys: {', '.join(sorted(unknown))}")
        origins = options.get("allowed_origins", [])
        if not isinstance(origins, list):
            raise ValueError("web.allowed_origins must be a list")
        self.origins = tuple(dict.fromkeys(_origin(origin) for origin in origins))
        color, privacy_url = options.get("color"), options.get("privacy_url")
        if color is not None and not (isinstance(color, str) and _COLOR.fullmatch(color)):
            raise ValueError('web.color must look like "#1f6fe0"')
        if privacy_url is not None:
            parts = urlsplit(privacy_url) if isinstance(privacy_url, str) and privacy_url.isprintable() else None
            if parts is None or parts.scheme != "https" or not parts.hostname:
                raise ValueError("web.privacy_url must be an https address")
        if account.limits.follow_gate:
            raise ValueError("follow_gate has to be off: a visitor of a site follows nobody")
        self.look = {"title": _text(options, "title", TITLE_MAX), "greeting": _text(options, "greeting", GREETING_MAX),
                     "color": color, "privacy_url": privacy_url}
        self.dry_run = account.dry_run
        self.arrived: Callable[[], None] = lambda: None     # set by webchat.py: wakes the browsers that wait
        super().__init__(account, secrets, transport)

    def use(self, token: str, account_id: str) -> None:
        super().use("local", account_id)                    # there is no access to lose

    @property
    def site_chat(self) -> dict:
        base = self.public_url
        return {"script_url": base + "/chat.js" if base else None, "preview_url": base + "/chat/preview" if base else None,
                "allowed_origins": list(self.origins), **self.look}

    # ---- incoming: webchat.py puts its own envelopes into the inbox, nothing arrives as a webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        return False

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        return None

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        if not isinstance(envelope, dict) or "visitor" not in envelope:
            return []
        # the browser chooses the id of a message, so it counts only together with the visitor
        who, at = envelope["visitor"], envelope["at"]
        mid = f"{who}:{envelope['id']}"
        if "payload" in envelope:
            return [Postback(mid, who, envelope["payload"], at, envelope["text"])]
        return [DirectText(mid, who, envelope["text"], at)]

    # ---- sends ----
    def _put(self, contact: str, kind: str, **payload) -> Result:
        if self.dry_run:
            logging.getLogger("dmtrigger.dry").info("DRY web %s", kind)
            return Result("ok", 200)
        with self.store.tx() as c:
            stored = c.execute(
                "INSERT INTO web_messages (visitor, kind, payload, created_at) SELECT visitor, ?, ?, ? "
                "FROM web_sessions WHERE visitor=?",
                (kind, json.dumps(payload, ensure_ascii=False), self.store.clock(), contact)).rowcount
        if not stored:
            return Result("permanent", 410)                 # erased or expired: nobody can fetch it any more
        self.arrived()
        return Result("ok", 200)

    def dm_text(self, contact: str, text: str) -> Result:
        return self._put(contact, "text", text=text)

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        return self._put(contact, "buttons", text=text, buttons=buttons)

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self._put(contact, "quick_replies", text=text, replies=replies)

    def dm_image(self, contact: str, url: str) -> Result:
        return self._put(contact, "image", image=url)

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        return self._put(contact, "cards", cards=elements)

    # ---- reads ----
    def token_health(self) -> Result:
        return Result("ok", 200)
