"""WhatsApp Business Platform, Cloud API. Setup and what Meta's documentation says: docs/channels/whatsapp.md.

A person is known by the business-scoped user id (BSUID): it is in every webhook, while the phone number is missing when
the person has a username. The phone number, or without it the BSUID, is where answers go.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace

from .. import events
from ..config import Account, Secrets
from ..entrypoints import Referral, parse_referral
from ..meta import RATE_CODES, quota_pause_s
from . import refs
from .base import Channel, Result, Transport

log = logging.getLogger("dmtrigger.whatsapp")

BODY_MAX = 1024             # interactive messages and captions
TEXT_MAX = 4096             # plain texts and the body of a list
BUTTON_TITLE_MAX, ROW_TITLE_MAX = 20, 24
BUTTON_ID_MAX, ROW_ID_MAX = 256, 200
BUTTONS_MAX, ROWS_MAX = 3, 10

PAIR_LIMIT = 131056         # too many messages to one person
PAIR_WAIT_S = 6             # Meta allows one message every 6 seconds to the same person
LIMIT_CODES = RATE_CODES | {80007, 80008, 130429, 131048, 131064, PAIR_LIMIT}
TOKEN_CODES = {0, 102, 190}
UPGRADE_CODE = 131057       # the number is moved to a higher throughput: refused for about a minute
NOT_LISTED = 131030         # a test number of Meta writes only to the recipients entered for it
UNCLEAR_CODES = {1, 2, 131000, 131016}

LONG_ID = "dmtrigger-long:"      # a button id that stands for a longer payload in refs.py
_DIGITS = re.compile(r"[0-9]{1,25}")
_PHONE = re.compile(r"\+?([0-9]{5,20})")
_BRAZIL = re.compile(r"(55[1-9][0-9])(9?)([0-9]{8})")
_BSUID = re.compile(r"[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}")
_CYRILLIC = re.compile("[\u0400-\u04ff]")
_MEDIA = ("image", "video", "document", "audio", "voice", "sticker")
_KINDS = {"image": "image", "audio": "audio", "voice": "audio", "video": "video", "document": "file"}


class WhatsApp(Channel):
    name = "whatsapp"
    meta_codes = True
    choices_max = ROWS_MAX
    title = "WhatsApp"
    entry_triggers = ("ad_click",)
    digital_goods = "forbidden"
    link_room = BODY_MAX
    max_body = 3 << 20                  # Meta batches events up to 3 MB
    DRY = {"messaging_product": "whatsapp", "messages": [{"id": "wamid.dry"}]}

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        if not _DIGITS.fullmatch(account.ig_user_id):
            raise ValueError("account_id must be the phone number id, digits only")
        unknown = sorted(set(account.options) - {"waba_id", "mark_read"})
        if unknown:
            raise ValueError(f"unknown settings in [whatsapp]: {', '.join(unknown)}")
        self._waba = account.options.get("waba_id")
        if self._waba is not None and not (isinstance(self._waba, str) and _DIGITS.fullmatch(self._waba)):
            raise ValueError('whatsapp.waba_id must be a string of digits, for example "102290129340398"')
        self._mark_read = account.options.get("mark_read", False)
        if not isinstance(self._mark_read, bool):
            raise ValueError("whatsapp.mark_read must be true or false")
        self.base = f"{account.graph_host}/{account.graph_version}"
        super().__init__(account, secrets, transport)

    # ---- webhook ----
    def parse(self, envelope: object, account_id: str) -> list[events.Event]:
        out: list[events.Event] = []
        for value in _values(envelope, account_id):
            for code in _failed(value):
                # the send was accepted before, so this is the only trace of it
                log.warning("WhatsApp did not deliver a message (code %s)", code)
            for message in _messages(value):
                event = self._event(message, _profile(value, message))
                if event is not None:
                    out.append(event)
        return out

    def _event(self, message: dict, profile: dict) -> events.Event | None:
        content = _content(message)
        if content is None:
            return None
        bsuid, phone = _person(message, profile)
        if bsuid is None and phone is None:
            return None
        assert self.store is not None
        digits = _PHONE.fullmatch(phone)[1] if phone else None
        contact = refs.paired_contact_id(self.store, bsuid, digits)
        names = profile.get("profile")
        names = names if isinstance(names, dict) else {}
        who = {"username": _text(names.get("username")) or None, "first_name": _text(names.get("name")) or None}
        text, button, referral = content
        mid, at = _opaque(message["id"]), _seconds(message.get("timestamp"))
        if button is None:
            media = (_KINDS[message["type"]],) if message["type"] in _KINDS else ()
            return events.DirectText(mid, contact, text, at, referral, media=media, **who)
        if button.startswith(LONG_ID):
            button = refs.expand(self.store, button[len(LONG_ID):]) or button
        return events.Postback(mid, contact, button, at, text, referral, **who)

    def received(self, envelope: object) -> None:
        """Blue ticks. The newest message of a person also marks the earlier ones; what the bot ignored stays unread."""
        if not self._mark_read:
            return
        newest = {}
        for value in _values(envelope, self.ig):
            for message in _messages(value):
                person = _person(message, _profile(value, message))
                if any(person) and _content(message) is not None:
                    newest[person[0] or person[1]] = message["id"]
        for wamid in newest.values():
            r = self._call("POST", f"{self.ig}/messages", sends=False, body={
                "messaging_product": "whatsapp", "status": "read", "message_id": wamid})
            self.note(r)
            if not r.ok:
                log.warning("a message was not marked as read (code %s)", r.code)

    def start(self) -> bool:
        """Without this subscription Meta sends no messages of the account, even with a verified webhook."""
        if self._waba is None:
            return True
        r = self._call("POST", f"{self._waba}/subscribed_apps", sends=False)
        self.note(r)
        if r.outcome in ("rate_limit", "retry"):
            return False
        if not r.ok:
            log.error("the app could not subscribe to the WhatsApp Business account (code %s)", r.code)
        return True

    # ---- http ----
    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None,
              sends: bool | None = None) -> Result:
        return self.request(method, f"{self.base}/{path}", params=params, body=body, sends=sends,
                            headers={"Authorization": f"Bearer {self._token}"})

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        err = payload.get("error")
        code = err.get("code") if isinstance(err, dict) else None
        sub = err.get("error_subcode") if isinstance(err, dict) else None
        code = code if type(code) is int else None
        sub = sub if type(sub) is int else None
        wait = 0
        if 200 <= status < 300 and not err:
            outcome = "ok"
        elif sends and status >= 500:
            outcome = "unconfirmed"             # may have been delivered, whatever the code says
        elif status == 429 or code in LIMIT_CODES:
            outcome, wait = "rate_limit", PAIR_WAIT_S if code == PAIR_LIMIT else 0
        elif code in TOKEN_CODES:
            outcome = "token"
        elif code == UPGRADE_CODE:
            outcome = "retry"
        elif code in UNCLEAR_CODES or code is None or status >= 500:
            outcome = "unconfirmed" if sends else "retry"
        else:
            outcome = "permanent"               # 131047 window closed, 131026 undeliverable, 131051, 100, permissions...
        return Result(outcome, status, code, sub, payload if outcome == "ok" else None, quota_pause_s(headers), wait)

    # ---- sends ----
    def _send(self, contact: str, kind: str, content: dict) -> Result:
        assert self.store is not None
        address = refs.address(self.store, contact)

        def post(to: dict) -> Result:
            return self._call("POST", f"{self.ig}/messages", body={
                "messaging_product": "whatsapp", "recipient_type": "individual", **to, "type": kind, kind: content})

        if _BSUID.fullmatch(address):
            r = post({"recipient": address})
        else:
            # without the plus Meta may put the country code of the business in front of the number
            number = address.lstrip("+")
            r = post({"to": "+" + number})
            brazil = _BRAZIL.fullmatch(number)
            if brazil and r.outcome == "permanent" and r.code == NOT_LISTED:
                # webhooks name older Brazilian accounts without the ninth digit, the list of recipients has it
                r = post({"to": f"+{brazil[1]}{'' if brazil[2] else '9'}{brazil[3]}"})
        if r.ok and not any(_text(m.get("id")) for m in _dicts((r.data or {}).get("messages"))):
            return replace(r, outcome="unconfirmed")        # only the id says that Meta took the message
        return r

    def dm_text(self, contact: str, text: str) -> Result:
        return self._send(contact, "text", {"body": text})

    def dm_image(self, contact: str, url: str) -> Result:
        return self._send(contact, "image", {"link": url})

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        return self._compose(contact, text, buttons)

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self._compose(contact, text, replies)

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        """WhatsApp has no free-form carousel: one card keeps its image, several become a numbered text."""
        if len(elements) == 1:
            card = elements[0]
            return self._compose(contact, _card_text(card), card.get("buttons") or [], card.get("image_url"))
        repeated = Counter(b["title"] for card in elements for b in _postbacks(card.get("buttons") or []))
        parts, replies = [], []
        for number, card in enumerate(elements, 1):
            buttons = card.get("buttons") or []
            parts.append(_with_links(f"{number}. {_card_text(card)}", buttons, "\n"))
            for b in _postbacks(buttons):       # "Buy" under every card: the number tells which one
                suffix = f" {number}" if repeated[b["title"]] > 1 else ""
                replies.append({**b, "title": _fit(b["title"], BUTTON_TITLE_MAX - len(suffix)) + suffix})
        return self._compose(contact, "\n\n".join(parts), replies)

    def _compose(self, contact: str, text: str, buttons: list[dict], image: str | None = None) -> Result:
        """One message with everything in it. WhatsApp cannot mix links and reply buttons: then links go into the text."""
        replies = _postbacks(buttons)
        links = len(buttons) - len(replies)
        header = {"header": {"type": "image", "image": {"link": image}}} if image else {}
        if links == 1 and not replies and text.strip() and _size(text) <= BODY_MAX:
            return self._send(contact, "interactive", {
                "type": "cta_url", **header, "body": {"text": text}, "action": {"name": "cta_url", "parameters": {
                    "display_text": _fit(buttons[0]["title"], BUTTON_TITLE_MAX), "url": buttons[0]["url"]}}})
        body = _with_links(text, buttons, "\n\n")
        size = _size(body)
        if not replies:
            if image and size <= BODY_MAX:
                return self._send(contact, "image", {"link": image, "caption": body})
            return self.dm_text(contact, body) if size <= TEXT_MAX else Result("permanent")
        if len(replies) <= BUTTONS_MAX and size <= BODY_MAX:
            titles = _distinct([b["title"] for b in replies], BUTTON_TITLE_MAX)
            return self._send(contact, "interactive", {
                "type": "button", **header, "body": {"text": body}, "action": {"buttons": [
                    {"type": "reply", "reply": {"id": self._id(b["payload"], BUTTON_ID_MAX), "title": title}}
                    for b, title in zip(replies, titles)]}})
        if BUTTONS_MAX < len(replies) <= ROWS_MAX and size <= TEXT_MAX:
            label = "Выбрать" if _CYRILLIC.search(text) else "Choose"
            return self._send(contact, "interactive", {
                "type": "list", "body": {"text": body}, "action": {"button": label, "sections": [
                    {"title": label, "rows": [{"id": self._id(b["payload"], ROW_ID_MAX),
                                               "title": _fit(b["title"], ROW_TITLE_MAX)} for b in replies]}]}})
        return Result("permanent")

    def _id(self, payload: str, limit: int) -> str:
        if _size(payload) <= limit and not payload.startswith(LONG_ID):
            return payload
        assert self.store is not None
        return LONG_ID + refs.shorten(self.store, payload)

    # ---- reads ----
    def token_health(self) -> Result:
        return self._call("GET", self.ig, params={"fields": "id"})


# ---- reading a webhook ----
def _dicts(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _values(envelope: object, phone_number_id: str) -> Iterator[dict]:
    """Every "messages" change of our own number: one webhook address may serve several numbers."""
    if not isinstance(envelope, dict) or envelope.get("object") != "whatsapp_business_account":
        return
    for entry in _dicts(envelope.get("entry")):
        for change in _dicts(entry.get("changes")):
            value = change.get("value")
            metadata = value.get("metadata") if isinstance(value, dict) else None
            if (change.get("field") == "messages" and isinstance(metadata, dict)
                    and metadata.get("phone_number_id") == phone_number_id):
                yield value


def _messages(value: dict) -> list[dict]:
    # a message in a group is not a conversation with us
    return [m for m in _dicts(value.get("messages")) if _text(m.get("id")) and not m.get("group_id")]


def _failed(value: dict) -> Iterator[int]:
    for status in _dicts(value.get("statuses")):
        if status.get("status") == "failed":
            yield from (e["code"] for e in _dicts(status.get("errors")) if type(e.get("code")) is int)


def _profile(value: dict, message: dict) -> dict:
    """The entry of `contacts` that describes the sender."""
    contacts = _dicts(value.get("contacts"))
    for key, sender in (("user_id", message.get("from_user_id")), ("wa_id", message.get("from"))):
        for contact in contacts:
            if sender and contact.get(key) == sender:
                return contact
    # wa_id and the phone number of one person may differ; with a single entry there is nobody to confuse
    if len(contacts) == 1 and not (contacts[0].get("user_id") and message.get("from_user_id")):
        return contacts[0]
    return {}


def _person(message: dict, profile: dict) -> tuple[str | None, str | None]:
    """(BSUID, phone number), each None when it is missing."""
    def first(pattern: re.Pattern, *values: object) -> str | None:
        return next((v for v in values if isinstance(v, str) and pattern.fullmatch(v)), None)
    return (first(_BSUID, message.get("from_user_id"), profile.get("user_id")),
            first(_PHONE, message.get("from"), profile.get("wa_id")))


def _content(message: dict) -> tuple[str, str | None, Referral | None] | None:
    """(text or button title, id of a pressed button, ad). None: nothing the bot could answer."""
    kind = message.get("type")
    part = message.get(kind) if isinstance(kind, str) else None
    if not isinstance(part, dict):
        return None
    if kind == "interactive":
        reply = part.get(part["type"]) if part.get("type") in ("button_reply", "list_reply") else None
        button = _text(reply.get("id")) if isinstance(reply, dict) else ""
        return (_text(reply.get("title")), button, None) if button else None
    if kind == "button":
        # A quick reply of a template. The bot sends no templates, so the payload is not ours and Meta fills it with the
        # label by default: the press counts as writing the label, and code words and STOP work on it.
        text, referral = _text(part.get("text")), None
    elif kind == "text" or kind in _MEDIA:
        text, referral = _text(part.get("body" if kind == "text" else "caption")), _ad(message.get("referral"))
    else:
        return None
    return (text, None, referral) if text or referral or kind in _KINDS else None


def _ad(raw: object) -> Referral | None:
    if not isinstance(raw, dict) or raw.get("source_type") != "ad":
        return None
    return parse_referral({"ad_id": raw.get("source_id"), "source": "ADS"})


def _text(value: object) -> str:
    return value if isinstance(value, str) and value.strip() else ""


def _seconds(value: object) -> float:
    return float(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,11}", value) else 0.0


def _opaque(wamid: str) -> str:
    # The id contains the phone number in base64, and ids of handled messages outlive the erasure of a person.
    return hashlib.sha256(b"dmtrigger-wamid:" + wamid.encode("utf-8", "surrogatepass")).hexdigest()[:40]


# ---- writing a message ----
def _size(text: str) -> int:
    """UTF-16 units: Meta does not say how it counts, and this is never less than the number of characters."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _fit(title: str, limit: int) -> str:
    title = " ".join(title.split())
    if _size(title) <= limit:
        return title
    while _size(title) > limit - 1:
        title = title[:-1]
    return title.rstrip(" \u200d") + "\u2026"           # no half of a joined emoji


def _distinct(titles: list[str], limit: int) -> list[str]:
    """Meta refuses a message with two equal button titles."""
    out: list[str] = []
    for title in titles:
        fitted, number = _fit(title, limit), 2
        while fitted in out:
            fitted, number = f"{_fit(title, limit - 1 - len(str(number)))} {number}", number + 1
        out.append(fitted)
    return out


def _postbacks(buttons: list[dict]) -> list[dict]:
    return [b for b in buttons if "payload" in b]


def _with_links(text: str, buttons: list[dict], gap: str) -> str:
    lines = [f"{b['title']}: {b['url']}" for b in buttons if "payload" not in b]
    if not lines:
        return text
    return (text + gap if text.strip() else "") + "\n".join(lines)


def _card_text(card: dict) -> str:
    return "\n".join(part for part in (card["title"], card.get("subtitle")) if part)
