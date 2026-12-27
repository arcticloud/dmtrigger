"""MAX through its Bot API: one bot, private dialogs only. https://dev.max.ru/docs-api

Field names come from the documentation and from github.com/max-messenger/api-schema.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections.abc import Mapping
from time import monotonic, sleep

from ..config import Account, Secrets
from ..connection import WEBHOOK_PATH
from ..entrypoints import parse_referral
from ..events import MEDIA_KINDS, MEDIA_MAX, BotStopped, DirectText, Event, Postback
from ..window import NO_WINDOW
from .base import Channel, Result, Transport, fingerprint, transport_trusting
from .max_ca import ROOT_PEM
from .telegram import CARD_NAME_MAX, _card_text, _cut, _dict, _str

log = logging.getLogger("dmtrigger.max")

API = "https://platform-api2.max.ru"
TEXT_MAX = 4000
BUTTON_TEXT_MAX = 128
ROWS_MAX = 30
ATTACHMENTS_MAX = 12
CHECK_EVERY = 3600.0                    # MAX drops a webhook that failed for 8 hours and tells nobody
UPDATES = ["message_created", "message_callback", "bot_started", "bot_stopped", "bot_added"]
NOT_READY = "attachment.not.ready"      # 400: MAX is still loading the image, the message was not sent
REFUSED = (400, 403, 404, 405)
DIALOG_GAP = 0.5                        # MAX takes two messages a second in one dialog
ANSWER_GAP = 0.1                        # and 30 requests a second in total, which leaves enough for the messages

# the only proof that a webhook is genuine, so a short one would be guessed
_SECRET = re.compile(r"[A-Za-z0-9-]{24,256}")
_CHAT = re.compile(r"-?[0-9]{1,20}")
_CODE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")


def _seconds(value: object) -> float:
    return value / 1000 if type(value) is int and value > 0 else 0.0


def _person(user: dict) -> str | None:
    """The contact id of a human. ``is_bot`` is missing in one documented example of bot_started."""
    who = user.get("user_id")
    return str(who) if type(who) is int and who > 0 and user.get("is_bot") in (None, False) else None


def _pressed_title(message: dict, payload: str) -> str:
    attachments = _dict(message.get("body")).get("attachments")
    for item in attachments if isinstance(attachments, list) else []:
        rows = _dict(_dict(item).get("payload")).get("buttons")
        for row in rows if isinstance(rows, list) else []:
            for button in row if isinstance(row, list) else []:
                if _dict(button).get("payload") == payload:
                    return _str(button.get("text")) or ""
    return ""


def _message_id(answer: dict) -> str | None:
    return _str(_dict(_dict(answer.get("message")).get("body")).get("mid"))


# What a 200 must say before it counts as done. Anything else is unclear.
_DONE = {
    ("GET", "/me"): lambda answer: type(answer.get("user_id")) is int,
    ("GET", "/subscriptions"): lambda answer: isinstance(answer.get("subscriptions"), list),
    ("POST", "/subscriptions"): lambda answer: answer.get("success") is True,
    ("POST", "/answers"): lambda answer: answer.get("success") is True,
    ("POST", "/messages"): _message_id,
}


def _button(button: dict) -> dict:
    text = _cut(button["title"], BUTTON_TEXT_MAX)
    if button.get("type") == "web_url":
        return {"type": "link", "text": text, "url": button["url"]}
    return {"type": "callback", "text": text, "payload": button["payload"]}


def _all_updates(subscription: dict) -> bool:
    """Whether MAX will tell us everything we asked for; it may also leave the list out."""
    listed = subscription.get("update_types")
    return not isinstance(listed, list) or set(UPDATES) <= {kind for kind in listed if isinstance(kind, str)}


class Max(Channel):
    name = "max"
    title = "MAX"
    entry_triggers = ("ref_link",)
    chat_link = "https://max.ru/{}?start="
    ref_max = 128
    choices_max = 10                    # MAX takes more, but every button is a row of its own
    dm_window = NO_WINDOW               # the documentation names no window; the person can stop the bot
    allows_mailings = False             # requirements 1.5: no mass messages without a contract with MAX
    mailings_need_consent = True
    needs_app_secret = False
    DRY = {"success": True, "message": {"body": {"mid": "mid.dry"}}}

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        unknown = set(account.options) - {"subscribe_chat", "mailings_allowed"}
        if unknown:
            raise ValueError(f"unknown max keys: {', '.join(sorted(unknown))}")
        chat = account.options.get("subscribe_chat")
        if type(chat) is int:
            chat = str(chat)
        if chat is not None and not (isinstance(chat, str) and _CHAT.fullmatch(chat)):
            raise ValueError("max.subscribe_chat must be the number of a channel or group chat")
        self.subscribe_chat = chat
        self.knows_followers = chat is not None
        allowed = account.options.get("mailings_allowed", False)
        if type(allowed) is not bool:
            raise ValueError("max.mailings_allowed must be true or false")
        self.allows_mailings = allowed
        self._dry = account.dry_run
        if secrets.verify_token and not _SECRET.fullmatch(secrets.verify_token):
            raise ValueError("verify_token must be 24-256 characters: Latin letters, digits and '-'")
        if re.search(r":[0-9]+(/|$)", account.public_url):
            raise ValueError("public_url must not name a port: MAX only sends to 443")
        super().__init__(account, secrets, transport)
        self._hook = self.public_url + WEBHOOK_PATH
        self._registered = False
        self._answered: dict[str, float] = {}       # contact -> when a press was acknowledged, only the last moments
        self.start_every = CHECK_EVERY if self.public_url and self.verify_token else 0

    @classmethod
    def network(cls) -> Transport:
        return transport_trusting(ROOT_PEM)

    def use(self, token: str, account_id: str) -> None:
        if not (account_id.isascii() and account_id.isdigit()):
            raise ValueError("account_id must be the user_id of the bot, a number")
        super().use(token, account_id)
        self._proven = False
        if token:                       # another number for the same token deserves another try: see token_blocked
            self.token_fp = fingerprint(f"{account_id} {token}")

    @property
    def ready(self) -> bool:
        """The token does not name its bot: nothing is sent before MAX has said that it is ours."""
        return super().ready and (self._proven or self._dry)

    # ---- webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        got = headers.get("X-Max-Bot-Api-Secret")
        if not got or not self.verify_token:
            return False
        return hmac.compare_digest(got.encode("utf-8", "replace"), self.verify_token.encode("utf-8"))

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        return None

    def start(self) -> bool:
        """Ask whose token this is, then register the webhook. Later only look whether MAX still has the webhook."""
        if not self._proven and not self._dry:
            health = self.token_health()
            self.note(health)
            if not health.ok:
                return health.outcome == "token"        # it stays wrong until somebody changes the settings
        if not self.start_every:
            log.warning("no public_url or verify_token: the webhook is not registered, nothing will arrive")
            return True
        if self._dry:
            return True
        listed = self._call("GET", "/subscriptions")
        self.note(listed)
        if not listed.ok:
            return False
        rows = [_dict(row) for row in listed.data["subscriptions"]]
        urls = {_str(row.get("url")) for row in rows}
        if self._registered and any(row.get("url") == self._hook and _all_updates(row) for row in rows):
            return True
        if self._registered:
            log.warning("MAX dropped the webhook or a part of its events: registering it again")
        elif urls - {self._hook, None}:
            log.warning("this bot has another webhook too: a second program may answer the same people")
        r = self._call("POST", "/subscriptions",
                       body={"url": self._hook, "update_types": UPDATES, "secret": self.verify_token})
        self.note(r)
        if not r.ok:
            log.warning("webhook not registered: %s (status %s, code %s)", r.outcome, r.status, _error(r))
            return False
        self._registered = True
        return True

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        update = _dict(envelope)
        kind = update.get("update_type")
        event = None
        if kind == "message_created":
            event = self._message(_dict(update.get("message")), account_id)
        elif kind == "message_callback":
            event = self._press(update, account_id)
        elif kind == "bot_started":
            event = self._started(update)
        elif kind == "bot_stopped":             # also when the dialog is deleted: dialog_removed comes along with it
            who, at = _person(_dict(update.get("user"))), _seconds(update.get("timestamp"))
            event = BotStopped(who, at) if who and at else None
        elif kind == "bot_added" and type(update.get("chat_id")) is int:
            log.info("the bot was added to the %s %d: this is the number for subscribe_chat",
                     "channel" if update.get("is_channel") is True else "group chat", update["chat_id"])
        return [event] if event else []

    # Every id below starts with the contact id: erasure.py finds what is remembered about a person by this prefix.
    def _message(self, message: dict, account_id: str) -> DirectText | None:
        sender, to, body = (_dict(message.get(key)) for key in ("sender", "recipient", "body"))
        who, mid, text = _person(sender), _str(body.get("mid")), _str(body.get("text")) or ""
        files = body.get("attachments")
        media = tuple(a["type"] for a in map(_dict, files if isinstance(files, list) else ())
                      if a.get("type") in MEDIA_KINDS)[:MEDIA_MAX]
        if who is None or mid is None or not (text.strip() or media) or to.get("chat_type") != "dialog":
            return None
        if to.get("user_id") is not None and str(to["user_id"]) != account_id:
            return None
        return DirectText(f"{who}:{mid}", who, text, _seconds(message.get("timestamp")),
                          username=_str(sender.get("username")), first_name=_str(sender.get("first_name")),
                          media=media)

    def _started(self, update: dict) -> DirectText | None:
        """The Start button, or max.ru/<bot>?start=<ref> at any time. It has no id, but a repeated delivery is equal."""
        user, at = _dict(update.get("user")), _seconds(update.get("timestamp"))
        who, payload = _person(user), _str(update.get("payload")) or ""
        if who is None or not at:
            return None
        digest = hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        return DirectText(f"{who}:start:{update['timestamp']}:{digest}", who, "/start", at,
                          parse_referral({"ref": payload}),
                          username=_str(user.get("username")), first_name=_str(user.get("first_name")),
                          opened="link" if payload else "start")

    def _press(self, update: dict, account_id: str) -> Postback | None:
        press = _dict(update.get("callback"))
        user, message = _dict(press.get("user")), update.get("message")
        who, press_id, payload = _person(user), _str(press.get("callback_id")), _str(press.get("payload"))
        if who is None or press_id is None or payload is None:
            return None
        if message is not None:                 # null when it was deleted meanwhile, maybe in a group: see private
            sender, to = _dict(_dict(message).get("sender")), _dict(_dict(message).get("recipient"))
            if to.get("chat_type") != "dialog" or str(sender.get("user_id")) != account_id:
                return None
        # The schema calls callback_id the "current keyboard identifier": the time tells two presses apart in any case.
        return Postback(f"{who}:{press_id}:{press.get('timestamp')}", who, payload, _seconds(press.get("timestamp")),
                        _pressed_title(_dict(message), payload),
                        username=_str(user.get("username")), first_name=_str(user.get("first_name")),
                        private=message is not None)

    def received(self, envelope: object) -> None:
        """Tells MAX that the press arrived. An empty answer changes nothing in the chat, so one too many is left out."""
        update = _dict(envelope)
        press = self._press(update, self.ig) if update.get("update_type") == "message_callback" else None
        if press is None:
            return
        now = monotonic()
        self._answered = {who: at for who, at in self._answered.items() if now - at < DIALOG_GAP}
        if press.igsid in self._answered:
            return
        wait = max(self._answered.values(), default=0.0) + ANSWER_GAP - now
        if wait > 0:
            sleep(wait)
        self._answered[press.igsid] = monotonic()
        self.note(self._call("POST", "/answers", params={"callback_id": update["callback"]["callback_id"]}, body={}))

    # ---- http ----
    def _call(self, method: str, path: str, *, sends: bool = False, **kw) -> Result:
        r = self.request(method, API + path, headers={"Authorization": self._token}, sends=sends, **kw)
        if r.ok and (method, path) in _DONE and not _DONE[method, path](r.data):
            return Result("unconfirmed" if sends else "retry", r.status)
        return r

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        # Error codes are words here, Result.code is a number: the word stays in data for our own log lines.
        code = payload.get("code")
        said = {"error": code} if isinstance(code, str) and _CODE.fullmatch(code) else None
        if status == 200 and payload.get("success") is False and not sends:
            return Result("permanent", status, data=said)
        if status == 200 and (not sends or _message_id(payload)):
            return Result("ok", status, data=payload)
        if status == 429:                       # the documentation promises no time to wait
            return Result("rate_limit", status, data=said)
        if status == 401:
            return Result("token", status, data=said)
        if status == 400 and code == NOT_READY:
            return Result("retry", status, data=said)
        if status in REFUSED:                   # 403: the person stopped the bot or deleted the dialog
            return Result("permanent", status, data=said, stopped=sends and status == 403)
        return Result("unconfirmed" if sends else "retry", status, data=said)

    # ---- sends ----
    def _send(self, contact: str, text: str = "", images: list[str] = (), buttons: list[dict] = ()) -> Result:
        attachments = [{"type": "image", "payload": {"url": url}} for url in images[:ATTACHMENTS_MAX - 1]]
        if buttons:
            attachments.append({"type": "inline_keyboard", "payload": {
                "buttons": [[_button(b)] for b in buttons[:ROWS_MAX]]}})
        body = {"text": _cut(text, TEXT_MAX)} if text else {}
        if attachments:
            body["attachments"] = attachments
        return self._call("POST", "/messages", params={"user_id": contact}, body=body, sends=True)

    def dm_text(self, contact: str, text: str) -> Result:
        return self._send(contact, text)

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        return self._send(contact, text, buttons=buttons)

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self._send(contact, text, buttons=replies)

    def dm_image(self, contact: str, url: str) -> Result:
        return self._send(contact, images=[url])

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        """There is no carousel: one message with all the images, the texts below each other and all the buttons."""
        buttons = [b if len(elements) == 1 else {**b, "title": f"{_cut(card['title'], CARD_NAME_MAX)}: {b['title']}"}
                   for card in elements for b in card.get("buttons") or []]
        return self._send(contact, "\n\n".join(map(_card_text, elements)),
                          [card["image_url"] for card in elements if card.get("image_url")], buttons)

    # ---- reads ----
    def token_health(self) -> Result:
        r = self._call("GET", "/me", early=True)
        if not r.ok:
            return r
        bot = r.data["user_id"]
        if str(bot) != self.ig:
            log.error("the access token belongs to the bot %d: write this number into account_id", bot)
            return Result("token", r.status)
        self._proven = True
        return r

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        if self.subscribe_chat is None:
            return super().follows_us(contact)
        r = self._call("GET", f"/chats/{self.subscribe_chat}/members", params={"user_ids": contact})
        members = r.data.get("members") if r.ok else None
        if not isinstance(members, list):
            if r.outcome == "permanent":
                log.warning("subscription unknown (status %s, code %s): is the bot an administrator of subscribe_chat?",
                            r.status, _error(r))
            return None, None, r
        return any(str(_dict(member).get("user_id")) == contact for member in members), None, r


def _error(r: Result) -> str | None:
    return (r.data or {}).get("error")
