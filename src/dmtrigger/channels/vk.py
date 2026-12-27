"""A VK community: its messages and the comments under its posts. https://dev.vk.ru/ru/api/callback/getting-started

What VK's documentation says, with links, and what it leaves open is listed in docs/channels/vk.md.

- An answer is judged by ``error.error_code`` in the body: VK refuses with HTTP 200.
- Buttons are text buttons with a payload: a press is a message of the person, so it needs no acknowledgement, works in
  every client that shows keyboards and counts as the permission to write.
- ``random_id`` is VK's own guard against sending a message twice, see _send().
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets as pysecrets
from collections.abc import Mapping
from dataclasses import replace
from time import monotonic

from ..config import Account, Secrets
from ..connection import WEBHOOK_PATH
from ..contacts import is_stop
from ..entrypoints import parse_referral
from ..events import MEDIA_MAX, Comment, DirectText, Event, Permission, Postback
from ..window import NO_WINDOW
from . import refs
from .base import Channel, Result, Transport

log = logging.getLogger("dmtrigger.vk")

API = "https://api.vk.ru/method/"
VERSION = "5.199"
SERVER_TITLE = "DM Trigger"             # VK allows 14 characters
TEXT_MAX = 9000
LABEL_MAX = 40
PAYLOAD_MAX = 255
INLINE_MAX, INLINE_ROWS = 10, 6         # a keyboard inside the message: 10 buttons, 6 rows
CHAT_MAX, CHAT_ROWS = 40, 10            # the keyboard below the input field
CARD_NAME_MAX = 20                      # of a card title in front of a button title
NAMES_AGAIN = 60
NAMES_MOST = 10.0                       # of every NAMES_AGAIN seconds: a rush of new people must not hold the messages
REF_REPEATS = 86400.0                   # a ref seen again within this time belongs to the same opening

_MEDIA = {"photo": "image", "audio_message": "audio", "audio": "audio", "video": "video", "doc": "file"}
KEY = "dmt"                             # our payload is {"dmt": "..."}: VK wants a JSON object
SHORT = "~"                             # the value is a token of refs.py and not the payload itself

TOO_FAST = 6                            # more than 20 calls in a second
LIMIT_CODES = {TOO_FAST, 9, 14, 29, 32}     # flood control, a captcha, the quota of a method
TOKEN_CODES = {5, 27, 28, 1117}
TEMPORARY_CODES = {43, 601, 1105}       # refused, "temporary unavailable" or "try later" in VK's schema
UNCLEAR_CODES = {1, 10, 36, 995}        # unknown or internal error, timeout inside VK, "messenger degradation"
PARAMETER_MISSING = 100
NOT_ALLOWED = 901
NOT_ALLOWED_CODES = {NOT_ALLOWED, 902, 1021}        # the person neither wrote to the community nor allowed messages

# the two forms of flow_messages.py and flow.py; anything else was made up or belongs to another program
_OURS = re.compile(r"dmtrigger2?:[1-9][0-9]*:[A-Za-z0-9_-]+:[0-9a-f]+")
_ID = re.compile(r"[1-9][0-9]{0,18}")
# the only proof that a webhook is genuine, so a short one would be guessed
_SECRET = re.compile(r"[A-Za-z0-9_-]{24,50}")
_LINK = re.compile(r"https?://|www\.|\w\.[a-z]{2,24}(?:/|(?!\w))", re.IGNORECASE)
_CODE = re.compile(r"[A-Za-z0-9]{1,64}")


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int:
    """A positive id, or 0. Communities have negative ones."""
    return value if type(value) is int and 0 < value < 10 ** 19 else 0


def _object(raw: object) -> dict:
    """A JSON object that arrived as text."""
    try:
        return _dict(json.loads(raw)) if isinstance(raw, (str, bytes)) else {}
    except (ValueError, RecursionError):
        return {}


def _cut(text: str, limit: int) -> str:
    """Counted in UTF-16 units, the strictest way to count, and never through the middle of an emoji."""
    raw = text.encode("utf-16-le")
    return text if len(raw) <= limit * 2 else raw[:(limit - 1) * 2].decode("utf-16-le", "ignore") + "\u2026"


def _size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _shorten(text: str, limit: int) -> str | None:
    """None when that would cut a link in the text or lose it."""
    if _size(text) <= limit:
        return text
    short = _cut(text, limit) if limit > 0 else ""
    lost = (word[0] for word in re.finditer(r"\S+", text) if word.end() >= len(short))
    return None if any(_LINK.search(word) for word in lost) else short


def _with_links(text: str, links: list[tuple[str | None, str]]) -> str | None:
    """The message with every (title, address) on a line of its own. What does not fit goes in this order: the end of
    the text, then the titles. None when the links alone are too long."""
    for lines in ([f"{title}: {url}" if title else url for title, url in links], [url for _, url in links]):
        rest = "\n".join(lines)
        if _size(rest) <= TEXT_MAX:
            short = _shorten(text, TEXT_MAX - _size(rest) - 1 if rest else TEXT_MAX)
            if short is not None:
                return "\n".join(filter(None, (short, rest)))
    return None


def _multipart(fields: dict) -> tuple[str, bytes]:
    """VK takes no JSON, and wants this form for everything above 2 KB."""
    boundary = pysecrets.token_hex(16)
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
             for name, value in fields.items()]
    return f"multipart/form-data; boundary={boundary}", ("".join(parts) + f"--{boundary}--\r\n").encode("utf-8")


def _done(value: object) -> bool:
    return type(value) is int and value == 1


def _has_code(value: object) -> bool:
    code = _dict(value).get("code")
    return isinstance(code, str) and _CODE.fullmatch(code) is not None


def _has_groups(value: object) -> bool:
    groups = _dict(value).get("groups")
    return isinstance(groups, list) and all(_number(_dict(group).get("id")) for group in groups)


# What VK's schema promises for each method we call. A 200 with anything else is an unclear answer, not a success.
_SHAPES = {
    "messages.send": _number,
    "wall.createComment": lambda value: _number(_dict(value).get("comment_id")),
    "users.get": lambda value: isinstance(value, list),
    "groups.isMember": lambda value: type(value) is int and value in (0, 1),
    "groups.getTokenPermissions": lambda value: isinstance(_dict(value).get("permissions"), list),
    "groups.getById": _has_groups,
    "groups.getCallbackConfirmationCode": _has_code,
    "groups.getCallbackServers": lambda value: isinstance(_dict(value).get("items"), list),
    "groups.addCallbackServer": lambda value: _number(_dict(value).get("server_id")),
    "groups.editCallbackServer": _done,
    "groups.setCallbackSettings": _done,
}


class VK(Channel):
    name = "vk"
    title = "VK"
    entry_triggers = ("comment_keyword", "ref_link")
    chat_link = "https://vk.me/{}?ref="
    profile_link = "https://vk.com/"
    post_link = "https://vk.com/wall-{}_"
    choices_max = INLINE_MAX
    link_room = TEXT_MAX
    card_links = (INLINE_MAX, TEXT_MAX)
    dm_window = NO_WINDOW               # the consent of a person lasts until they take it back
    has_comments = True
    knows_followers = True
    needs_app_secret = False
    accepted = b"ok"
    DRY = {"response": 1}

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        unknown = set(account.options) - {"confirmation_code"}
        if unknown:
            raise ValueError(f"unknown vk keys: {', '.join(sorted(unknown))}")
        code = account.options.get("confirmation_code")
        if code is not None and not (isinstance(code, str) and _CODE.fullmatch(code)):
            raise ValueError("vk.confirmation_code must be the string that VK shows in the Callback API settings")
        if not _ID.fullmatch(account.ig_user_id):
            raise ValueError("account_id must be the numeric id of the community, without a minus")
        if secrets.verify_token and not _SECRET.fullmatch(secrets.verify_token):
            raise ValueError("verify_token must be 24-50 characters: Latin letters, digits, '_' and '-'")
        self._by_hand = code is not None
        self._code = code or ""
        self._dry = account.dry_run
        self._names_at = 0.0            # not asked before, after VK could not answer
        self._names_from = self._names_took = 0.0       # the seconds spent on names since then: see NAMES_MOST
        super().__init__(account, secrets, transport)

    def use(self, token: str, account_id: str) -> None:
        self._ours = False
        super().use(token, account_id)

    @property
    def ready(self) -> bool:
        """The queue is held until VK has said that the key belongs to our community: see _check_key()."""
        return super().ready and (self._ours or self._dry)

    # ---- webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        """The secret key is a field of the body."""
        event = _object(raw)
        if not self.verify_token or event.get("group_id") != int(self.ig):
            return False
        if self._by_hand and event.get("type") == "confirmation" and "secret" not in event:
            return True         # somebody may enter the address before the key; start() always sends both together
        secret = event.get("secret")
        return isinstance(secret, str) and hmac.compare_digest(
            secret.encode("utf-8", "replace"), self.verify_token.encode("utf-8"))

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        return None

    def confirm(self, raw: bytes) -> bytes | None:
        if _object(raw).get("type") != "confirmation":
            return None
        if not self._code:
            log.warning("VK asks to confirm the address, but the confirmation code is not known")
        return self._code.encode("ascii")

    def stored(self, raw: bytes) -> bytes:
        return json.dumps({name: value for name, value in _object(raw).items() if name != "secret"},
                          separators=(",", ":")).encode("ascii")

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        body = _dict(envelope)
        if str(body.get("group_id")) != account_id:
            return []
        found, kind = _dict(body.get("object")), body.get("type")
        event = (self._message(_dict(found.get("message"))) if kind == "message_new"
                 else self._comment(found) if kind == "wall_reply_new"
                 else self._permission(found, kind == "message_allow", body.get("event_id")) if kind in ("message_allow", "message_deny")
                 else None)
        return [event] if event else []

    def _permission(self, found: dict, allowed: bool, event_id: object) -> Permission | None:
        who = str(_number(found.get("user_id")))
        if not self.store.q1("SELECT 1 FROM contacts WHERE igsid=?", (who,)):
            return None             # nothing is planned for a stranger, and VK refuses the messages by itself
        # VK does not say when
        return Permission(who, allowed, 0.0, event_id if isinstance(event_id, str) else "")

    # ---- what we remember about a person ----
    # One row in channel_payloads, as in tiktok.py: an erasure removes it with the person. Written by accept() only.
    #   denied: since when messages are forbidden in VK; ref, ref_at, ref_number: see _opened()
    def _note(self, contact: str) -> dict:
        return json.loads(refs.expand(self.store, "contact:" + contact) or "{}")

    def accept(self, c, event: Event) -> Event:
        if isinstance(event, Comment):
            return event
        token = "contact:" + event.igsid
        row = c.execute("SELECT payload FROM channel_payloads WHERE token=?", (token,)).fetchone()
        before = json.loads(row["payload"]) if row else {}
        note = dict(before)
        if isinstance(event, Permission):
            note["denied"] = None if event.allowed else event.at
        else:
            if note.get("denied") and event.at >= int(note["denied"]):      # VK dates messages in whole seconds
                note["denied"] = None               # who writes may be answered, or VK will refuse
            number, pressed = int(event.mid.rpartition(":")[2]), isinstance(event, Postback)
            if event.referral and not self._opened(note, event.referral.ref, number, event.at, pressed):
                event = replace(event, referral=None)
        if note != before:
            c.execute("INSERT OR REPLACE INTO channel_payloads (token, payload, at) VALUES (?, ?, ?)",
                      (token, json.dumps(note), self.store.clock()))
        return event

    @staticmethod
    def _opened(note: dict, ref: str, number: int, at: float, pressed: bool) -> bool:
        """Whether this message is the first after the person followed a link. VK does not say if it repeats the ref
        in later messages, so we assume that it does."""
        if number <= note.get("ref_number", 0):
            return False                            # delivered late
        last, note["ref_number"] = note.get("ref_at", 0.0), number
        if ref == note.get("ref"):
            note["ref_at"] = max(at, last)
            return not pressed and at - last > REF_REPEATS
        if pressed:
            return False                            # an old button after a new link: the next message opens it
        note.update(ref=ref, ref_at=at)
        return True

    def _message(self, message: dict) -> DirectText | Postback | None:
        who, number = _number(message.get("from_id")), _number(message.get("conversation_message_id"))
        text = message.get("text")
        # in a chat with several people peer_id is the chat
        if (not who or message.get("peer_id") != who or not number or message.get("out") or message.get("action")
                or not isinstance(text, str)):
            return None
        mid, at = f"{who}:{number}", float(_number(message.get("date")))
        button = {} if is_stop(text) else _object(message.get("payload"))
        payload = button.get(KEY)
        if isinstance(payload, str) and payload.startswith(SHORT):
            payload = refs.expand(self.store, payload[len(SHORT):])
        pressed = isinstance(payload, str) and _OURS.fullmatch(payload) is not None
        referral, opened = parse_referral({"ref": message.get("ref")}), ""
        if pressed:
            username, first_name = self._name(who)
            return Postback(mid, str(who), payload, at, text, referral, username=username, first_name=first_name)
        if button.get("command") == "start":        # the Start button of an empty chat; its label is translated
            text, opened = "/start", "start"
        files = message.get("attachments")
        kinds = (_dict(a).get("type") for a in (files if isinstance(files, list) else ()))
        media = tuple(_MEDIA[k] for k in kinds if isinstance(k, str) and k in _MEDIA)[:MEDIA_MAX]
        if not text.strip() and referral is None and not media:
            return None
        username, first_name = self._name(who)
        return DirectText(mid, str(who), text, at, referral, username=username, first_name=first_name, opened=opened,
                          media=media)

    def _comment(self, comment: dict) -> Comment | None:
        who, number, post = (_number(comment.get(key)) for key in ("from_id", "id", "post_id"))
        text = comment.get("text")
        if not (who and number and post) or not isinstance(text, str):
            return None
        if any(comment.get(key, -int(self.ig)) != -int(self.ig) for key in ("owner_id", "post_owner_id")):
            return None
        # A private answer goes to the person and not to the comment, so the id carries both.
        username, first_name, _ = self._known(who)
        return Comment(f"{post}_{number}_{who}", str(who), username, str(post), text,
                       float(_number(comment.get("date"))), first_name=first_name)

    def _known(self, who: int) -> tuple[str | None, str | None, bool]:
        """(username, first name, whether VK need not be asked), as the contact has them."""
        row = self.store.q1("SELECT username, first_name, deleted_at FROM contacts WHERE igsid=?", (str(who),))
        return (row["username"], row["first_name"], bool(row["first_name"]) or row["deleted_at"] is not None) if row \
            else (None, None, False)

    def _name(self, who: int) -> tuple[str | None, str | None]:
        """(username, first name). Kept with the contact only, so that an erasure removes them."""
        username, first_name, known = self._known(who)
        now = self.store.clock()
        if now - self._names_from >= NAMES_AGAIN:
            self._names_from, self._names_took = now, 0.0
        if known or not self.ready or now < self._names_at or self._names_took >= NAMES_MOST:
            return username, first_name
        asked = monotonic()
        r = self._call("users.get", sends=False, user_ids=who, fields="screen_name")
        self._names_took += monotonic() - asked
        if not r.ok:
            self._names_at = self.store.clock() + NAMES_AGAIN       # messages must not wait for names one by one
            self.note(r)
            return username, first_name
        user = _dict(r.data["response"][0]) if r.data["response"] else {}
        username, first_name = user.get("screen_name"), user.get("first_name")
        return (username if isinstance(username, str) and username != f"id{who}" else None,
                first_name if isinstance(first_name, str) else None)

    # ---- http ----
    def _call(self, method: str, *, sends: bool = True, early: bool = False, **fields) -> Result:
        r = self.request("POST", API + method, headers={"Authorization": f"Bearer {self._token}"},
                         data=_multipart({**fields, "v": VERSION}), sends=sends, early=early)
        if r.ok and not _SHAPES[method](r.data["response"]) and not (self._dry and sends):
            return Result("unconfirmed" if sends else "retry", r.status)
        return r

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        code = _dict(payload.get("error")).get("error_code")
        code = code if type(code) is int else None
        if status == 200 and "response" in payload and "error" not in payload:
            return Result("ok", status, data=payload)
        if code in LIMIT_CODES or (code is None and status == 429):
            # The limit is counted per second; for the others VK does not say how long to wait.
            return Result("rate_limit", status, code, retry_after=1 if code == TOO_FAST else 0)
        if code in TOKEN_CODES:
            return Result("token", status, code)
        if code in TEMPORARY_CODES:
            return Result("retry", status, code)
        if code is not None and code not in UNCLEAR_CODES:
            return Result("permanent", status, code)
        return Result("unconfirmed" if sends else "retry", status, code)

    # ---- sends ----
    def _send(self, contact: str, text: str, buttons: list[dict] = (), image: str | None = None) -> Result:
        if self._note(contact).get("denied"):
            return Result("permanent", code=NOT_ALLOWED)
        links = [(None, image)] if image else []
        if len(buttons) > INLINE_MAX:           # links that find no place as buttons
            links += [(b["title"], b["url"]) for b in buttons if b.get("type") == "web_url"]
            buttons = [b for b in buttons if b.get("type") != "web_url"][:CHAT_MAX]
        text = _with_links(text, links)
        if text is None:
            log.warning("a message was not sent: its links do not fit into %d characters", TEXT_MAX)
            return Result("too_long")
        fields = {"peer_id": contact, "random_id": self._random_id(), "message": text}
        if buttons:
            fields["keyboard"] = self._keyboard(buttons)
        r = self._call("messages.send", **fields)
        if r.outcome != "unconfirmed" or (r.status == 200 and r.code is None):
            return r            # an answer nobody expected is no reason to ask again
        # VK compares random_id with the messages of the last hour in this chat, so asking again at once is safe. Later
        # it is not, and the queue does not promise when: still unclear means unconfirmed.
        if not self.still_wanted():
            return r            # the person said STOP or was erased meanwhile
        again = self._call("messages.send", **fields)
        if again.ok:
            return again
        self.note(again)
        return r

    def _random_id(self) -> int:
        """The same number for every attempt of one job; 0 would switch the check off."""
        key = self.send_key or pysecrets.token_hex(16)
        return int.from_bytes(hashlib.sha256(f"{self.ig}:{key}".encode()).digest()[:8], "big") % (2 ** 31 - 1) + 1

    def _button(self, button: dict) -> dict:
        label = _cut(button["title"], LABEL_MAX)
        if button.get("type") == "web_url":
            return {"action": {"type": "open_link", "link": button["url"], "label": label}}
        value = button["payload"]
        payload = json.dumps({KEY: value})
        if len(payload) > PAYLOAD_MAX or value.startswith(SHORT):
            payload = json.dumps({KEY: SHORT + refs.shorten(self.store, value)})
        return {"action": {"type": "text", "label": label, "payload": payload}}

    def _keyboard(self, buttons: list[dict]) -> str:
        inline = len(buttons) <= INLINE_MAX
        rows = INLINE_ROWS if inline else CHAT_ROWS
        width = -(-len(buttons) // rows) or 1
        made = [self._button(b) for b in buttons]
        return json.dumps({"one_time": not inline, "inline": inline, "buttons": [
            made[i:i + width] for i in range(0, len(made), width)]}, ensure_ascii=False)

    def dm_text(self, contact: str, text: str) -> Result:
        return self._send(contact, text)

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        return self._send(contact, text, buttons)

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self._send(contact, text, replies)

    def dm_image(self, contact: str, url: str) -> Result:
        """A photo has to be downloaded here and uploaded to VK in three more calls: send the link."""
        return self._send(contact, "", image=url)

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        """VK's carousel needs uploaded photos and a client that shows it: one text with all the buttons instead."""
        one = len(elements) == 1
        texts = ["\n".join(filter(None, (card["title"], card.get("subtitle")))) for card in elements]
        buttons = [b if one else {**b, "title": f"{_cut(card['title'], CARD_NAME_MAX)}: {b['title']}"}
                   for card in elements for b in card.get("buttons") or []]
        return self._send(contact, "\n\n".join(texts), buttons, elements[0].get("image_url") if one else None)

    def private_reply_button(self, comment_id: str, text: str, title: str, payload: str) -> Result:
        """An ordinary message to the author of the comment, which VK accepts only from people who allowed messages."""
        author = comment_id.rpartition("_")[2]
        r = self.dm_buttons(author, text, [{"type": "postback", "title": title, "payload": payload}])
        return replace(r, outcome="not_allowed") if r.code in NOT_ALLOWED_CODES else r

    def comment_reply(self, comment_id: str, text: str) -> Result:
        post, comment, _ = comment_id.split("_")
        r = self._call("wall.createComment", owner_id=f"-{self.ig}", post_id=post, reply_to_comment=comment,
                       from_group=self.ig, message=text, guid=self.send_key or pysecrets.token_hex(16))
        if r.outcome == "rate_limit" and r.code != TOO_FAST:
            log.warning("VK refuses replies under comments for now (code %s)", r.code)
            return replace(r, outcome="permanent")      # one lost reply; a pause would stop the messages as well
        return r

    # ---- reads ----
    def _check_key(self) -> Result:
        """Whose key it is: without a number groups.getById names the community of the key. "token": not ours."""
        r = self._call("groups.getById", sends=False, early=True)
        if r.ok:
            self._ours = [group["id"] for group in r.data["response"]["groups"]] == [int(self.ig)]
        # a key of a person has no community to name, so VK misses the number
        return Result("token", r.status) if r.code == PARAMETER_MISSING or (r.ok and not self._ours) else r

    def token_health(self) -> Result:
        """Whether this is a key of our community that may send messages."""
        r = self._check_key()
        if r.ok:
            r = self._call("groups.getTokenPermissions", sends=False)
        if not r.ok:
            return r
        if not any(_dict(right).get("name") == "messages" for right in r.data["response"]["permissions"]):
            return Result("permanent", r.status)
        return r

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        r = self._call("groups.isMember", sends=False, group_id=self.ig, user_id=contact)
        return bool(r.data["response"]) if r.ok else None, None, r

    def recent_media(self, limit: int, after: str | None = None) -> Result:
        """The key of a community may not read posts and comments, so a lost webhook cannot be made up for."""
        return Result("ok", 200, data={})

    def post_time(self, media_id: str) -> Result:
        """Not known either: a trigger that waits for the next post never finds one."""
        return Result("ok", 200, data={})

    # ---- setup, in the worker thread ----
    def start(self) -> bool:
        """Make sure of the key, enter our address in the community and choose the events. VK checks the address
        meanwhile: confirm()."""
        if self._dry:
            return True
        r = self._check_key()
        if not r.ok:
            self.note(r)
            if r.outcome == "token":
                log.error("the key does not work or does not belong to the community %s: nothing is sent", self.ig)
                return True         # nothing changes before the next start
            log.warning("VK did not say whose key it is: %s (code %s), nothing is sent until it does",
                        r.outcome, r.code)
            return False
        if self._by_hand:
            return True
        if not self.public_url or not self.verify_token:
            log.warning("no public_url or verify_token: the address is not registered, nothing will arrive")
            return True
        r = self._register()
        if r.ok:
            return True
        self.note(r)
        log.warning("the address for events is not registered: %s (code %s)", r.outcome, r.code)
        if r.outcome == "permanent":
            log.error("VK refused to register the address: the key needs the right to manage the community. "
                      "Create such a key and restart, or enter the address by hand")
        return r.outcome in ("permanent", "token")      # nothing changes before the next start

    def _register(self) -> Result:
        def call(method: str, **fields) -> Result:
            return self._call("groups." + method, sends=False, group_id=self.ig, **fields)

        r = call("getCallbackConfirmationCode")
        if not r.ok:
            return r
        self._code = r.data["response"]["code"]
        ours = {"url": self.public_url + WEBHOOK_PATH, "secret_key": self.verify_token}
        entered = False
        while True:
            r = call("getCallbackServers")
            if not r.ok:
                return r
            servers = map(_dict, r.data["response"]["items"])
            server = next((s for s in servers if s.get("url") == ours["url"]), {})
            current = server.get("secret_key") == ours["secret_key"]
            if current and server.get("status") == "ok":
                return call("setCallbackSettings", server_id=server.get("id"), api_version=VERSION,
                            message_new=1, message_allow=1, message_deny=1, wall_reply_new=1)
            if entered or (current and server.get("status") == "wait"):
                return Result("retry", r.status)        # not confirmed yet: look again in a minute
            r = (call("editCallbackServer", server_id=server.get("id"), title=SERVER_TITLE, **ours) if server
                 else call("addCallbackServer", title=SERVER_TITLE, **ours))
            if not r.ok:
                return r
            entered = True
