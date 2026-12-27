"""Telegram through the Bot API: one bot, private chats only. https://core.telegram.org/bots/api

The token is part of every URL, so a URL must never be logged or put into an exception.
"""
from __future__ import annotations

import hmac
import logging
import re
from collections.abc import Mapping

from ..config import Account, Secrets
from ..connection import WEBHOOK_PATH
from ..entrypoints import parse_referral
from ..events import DirectText, Event, Postback
from ..window import NO_WINDOW
from . import refs
from .base import Channel, Result, Transport

log = logging.getLogger("dmtrigger.telegram")

API = "https://api.telegram.org"
TEXT_MAX = 4096
CAPTION_MAX = 1024
CALLBACK_BYTES = 64
CARD_NAME_MAX = 30                      # of a card title in front of a button title
_MEDIA = (("photo", "image"), ("voice", "audio"), ("audio", "audio"), ("video", "video"), ("video_note", "video"),
          ("document", "file"))
SHORT = "~"                             # callback_data that is a token of refs.py and not the payload itself

_TOKEN = re.compile(r"([0-9]{1,25}):[A-Za-z0-9_-]+")
# the only proof that a webhook is genuine, so a short one would be guessed
_SECRET = re.compile(r"[A-Za-z0-9_-]{24,256}")
_CHAT = re.compile(r"@[A-Za-z][A-Za-z0-9_]{3,31}|-100[0-9]{1,20}")
_START = re.compile(r"/start(?:\s+(.*))?", re.DOTALL)
_FOLLOWS = {"creator": True, "administrator": True, "member": True, "left": False, "kicked": False}


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _cut(text: str, limit: int) -> str:
    """Counted in UTF-16 units, the strictest way to count, and never through the middle of an emoji."""
    raw = text.encode("utf-16-le")
    return text if len(raw) <= limit * 2 else raw[:(limit - 1) * 2].decode("utf-16-le", "ignore") + "\u2026"


def _person(sender: dict, message: object) -> str | None:
    """The contact id when this is a private chat between a human and the bot."""
    chat, who = _dict(_dict(message).get("chat")), sender.get("id")
    if type(who) is not int or who <= 0 or sender.get("is_bot") is not False:
        return None
    return str(who) if chat.get("type") == "private" and chat.get("id") == who else None


def _pressed_title(message: dict, data: str) -> str:
    rows = _dict(message.get("reply_markup")).get("inline_keyboard")
    for row in rows if isinstance(rows, list) else []:
        for button in row if isinstance(row, list) else []:
            if _dict(button).get("callback_data") == data:
                return _str(button.get("text")) or ""
    return ""


def _card_text(card: dict) -> str:
    return "\n".join(filter(None, (card["title"], card.get("subtitle"))))


class Telegram(Channel):
    name = "telegram"
    title = "Telegram"
    choices_max = 10                # Telegram takes more, but every button is a row of its own
    entry_triggers = ("ref_link",)
    chat_link = "https://t.me/{}?start="
    ref_max = 64
    profile_link = "https://t.me/"
    digital_goods = "stars_only"
    dm_window = NO_WINDOW               # a bot may write until the person blocks it
    needs_app_secret = False
    DRY = {"ok": True, "result": {"message_id": 1}}

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        unknown = set(account.options) - {"subscribe_chat"}
        if unknown:
            raise ValueError(f"unknown telegram keys: {', '.join(sorted(unknown))}")
        chat = account.options.get("subscribe_chat")
        if type(chat) is int:
            chat = str(chat)
        if chat is not None and not (isinstance(chat, str) and _CHAT.fullmatch(chat)):
            raise ValueError('telegram.subscribe_chat must be "@name" or an id that starts with -100')
        self.subscribe_chat = chat
        self.knows_followers = chat is not None
        if secrets.verify_token and not _SECRET.fullmatch(secrets.verify_token):
            raise ValueError("verify_token must be 24-256 characters: Latin letters, digits, '_' and '-'")
        super().__init__(account, secrets, transport)

    def use(self, token: str, account_id: str) -> None:
        match = _TOKEN.fullmatch(token)
        if token and (match is None or match[1] != account_id):
            raise ValueError("access_token is not a token of this bot: account_id is the number before its colon")
        super().use(token, account_id)

    # ---- webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        got = headers.get("X-Telegram-Bot-Api-Secret-Token")
        if not got or not self.verify_token:
            return False
        return hmac.compare_digest(got.encode("utf-8", "replace"), self.verify_token.encode("utf-8"))

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        return None

    def start(self) -> bool:
        if not self.public_url or not self.verify_token:
            log.warning("no public_url or verify_token: the webhook is not registered, nothing will arrive")
            return True
        r = self._call("setWebhook", sends=False, url=self.public_url + WEBHOOK_PATH, secret_token=self.verify_token,
                       allowed_updates=["message", "callback_query"])
        self.note(r)
        if not r.ok:
            log.warning("webhook not registered: %s (code %s)", r.outcome, r.code)
        return r.ok

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        # An update does not name the bot. That it is ours follows from the secret checked in verify().
        update = _dict(envelope)
        event = self._press(_dict(update.get("callback_query"))) or self._message(_dict(update.get("message")))
        return [event] if event else []

    def _message(self, message: dict) -> DirectText | None:
        sender, number, at = _dict(message.get("from")), message.get("message_id"), message.get("date")
        who = _person(sender, message)
        text = _str(message.get("text")) or _str(message.get("caption")) or ""
        # a GIF ("animation") carries a document as well, for old clients
        media = () if "animation" in message else tuple(kind for field, kind in _MEDIA if field in message)
        if who is None or type(number) is not int or number <= 0 or not (text.strip() or media):
            return None
        referral, opened, start = None, "", _START.fullmatch(text.strip())
        if start:                       # t.me/<bot>?start=<ref> arrives as "/start <ref>"
            text, referral, opened = "/start", parse_referral({"ref": start[1]}), "link" if start[1] else "start"
        return DirectText(f"{who}:{number}", who, text, float(at) if type(at) is int else 0.0, referral,
                          username=_str(sender.get("username")), first_name=_str(sender.get("first_name")), opened=opened,
                          media=media)

    def _press(self, query: dict) -> Postback | None:
        sender, message = _dict(query.get("from")), _dict(query.get("message"))
        press, data, who = _str(query.get("id")), _str(query.get("data")), _person(sender, message)
        if who is None or press is None or data is None:
            return None
        payload = refs.expand(self.store, data[len(SHORT):]) if data.startswith(SHORT) else data
        if not payload:
            return None
        # Telegram does not say when a button was pressed; 0 means now
        return Postback(press, who, payload, 0.0, _pressed_title(message, data),
                        username=_str(sender.get("username")), first_name=_str(sender.get("first_name")))

    def received(self, envelope: object) -> None:
        """Stops the progress bar on the pressed button. Too late or failed: it disappears by itself."""
        press = _str(_dict(_dict(envelope).get("callback_query")).get("id"))
        if press:
            self.note(self._call("answerCallbackQuery", sends=False, callback_query_id=press))

    # ---- http ----
    def _call(self, method: str, *, sends: bool = True, **body) -> Result:
        return self.request("POST", f"{API}/bot{self._token}/{method}", body=body, sends=sends)

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        if payload.get("ok") is True:
            return Result("ok", status, data=payload)
        code = payload.get("error_code")
        code = code if type(code) is int else None
        if code == 429 or status == 429:
            wait = _dict(payload.get("parameters")).get("retry_after")
            return Result("rate_limit", status, code, retry_after=wait if type(wait) is int and wait > 0 else 0)
        if code in (401, 404):          # 404 is the answer to a token that does not exist
            return Result("token", status, code)
        if code is not None and 400 <= code < 500:
            # "Forbidden: bot was blocked by the user", "Forbidden: user is deactivated"
            gone = code == 403 and any(word in str(payload.get("description")) for word in ("blocked", "deactivated"))
            return Result("permanent", status, code, stopped=sends and gone)
        return Result("unconfirmed" if sends else "retry", status, code)

    # ---- sends ----
    def _button(self, button: dict) -> dict:
        if button.get("type") == "web_url":
            return {"text": button["title"], "url": button["url"]}
        data = button["payload"]
        if len(data.encode("utf-8")) > CALLBACK_BYTES or data.startswith(SHORT):
            data = SHORT + refs.shorten(self.store, data)
        return {"text": button["title"], "callback_data": data}

    def _send(self, method: str, contact: str, buttons: list[dict] = (), **body) -> Result:
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[self._button(b)] for b in buttons]}
        return self._call(method, chat_id=int(contact), **body)

    def dm_text(self, contact: str, text: str) -> Result:
        return self._send("sendMessage", contact, text=_cut(text, TEXT_MAX))

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        return self._send("sendMessage", contact, buttons, text=_cut(text, TEXT_MAX))

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self.dm_buttons(contact, text, replies)

    def dm_image(self, contact: str, url: str) -> Result:
        return self._send("sendPhoto", contact, photo=url)

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        """There is no carousel: one card is a photo with a caption, several are one text with all the buttons."""
        if len(elements) == 1 and elements[0].get("image_url"):
            card = elements[0]
            return self._send("sendPhoto", contact, card.get("buttons") or [], photo=card["image_url"],
                              caption=_cut(_card_text(card), CAPTION_MAX))
        buttons = [b if len(elements) == 1 else {**b, "title": f"{_cut(card['title'], CARD_NAME_MAX)}: {b['title']}"}
                   for card in elements for b in card.get("buttons") or []]
        return self.dm_buttons(contact, "\n\n".join(map(_card_text, elements)), buttons)

    # ---- reads ----
    def token_health(self) -> Result:
        r = self._call("getMe", sends=False)
        if r.ok and str(_dict(r.data.get("result")).get("id")) != self.ig:
            return Result("token", r.status)
        return r

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        if self.subscribe_chat is None:
            return super().follows_us(contact)
        r = self._call("getChatMember", sends=False, chat_id=self.subscribe_chat, user_id=int(contact))
        if not r.ok:
            if r.outcome == "permanent":
                log.warning("subscription unknown (code %s): is the bot an administrator of subscribe_chat?", r.code)
            return None, None, r
        member = _dict(r.data.get("result"))
        status = member.get("status")
        if status == "restricted":
            return member.get("is_member") is True, None, r
        return _FOLLOWS.get(status) if isinstance(status, str) else None, None, r
