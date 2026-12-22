"""TikTok direct messages through the official Business Messaging API.

Every endpoint, field and code comes from TikTok's documentation, with links in docs/channels/tiktok.md.

- An answer is judged by ``code`` in the body: TikTok refuses with HTTP 200.
- A person is known by ``unique_identifier``; a send needs the ``conversation_id``, which refs.py keeps as the address.
- A real button exists only on a Q&A card: a question of up to 40 characters with 1-3 answers. Anything else becomes a
  numbered list, and the number (or title) the person writes back is turned into the press.
- The access token lives for a day. With a ``refresh_token`` credential it is renewed here; the renewed pair lives in
  ``tiktok.json`` in the state directory and replaces the credentials it came from.

Request bodies carry tokens and the app secret, so bodies and exception texts are never logged: only codes are.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace

from ..connection import WEBHOOK_PATH, write_private
from ..contacts import derived_id, erased_since, is_stop
from ..entrypoints import AD_ID, REF, Referral
from ..events import DirectText, Event, Postback
from . import refs
from .base import Channel, NotSent, Result, check_token, fingerprint

log = logging.getLogger("dmtrigger.tiktok")

API = "https://business-api.tiktok.com/open_api/v1.3/"
DAY = 86400.0
SIGNATURE_TOLERANCE = 300       # TikTok suggests 5 s, which a clock a little off would already break
REFRESH_BELOW = 6 * 3600        # of the 24 hours an access token lives
JUST_REFRESHED = 600
RATE_WAIT = 300                 # documented wait after the per-minute limit
REGISTER_AGAIN = 3600           # after a refusal
REFERRAL_KEEP = DAY
READ_KEEP = 20                  # messages of one person whose reading is remembered
CLOCK_MARGIN = 30               # between TikTok's clock and ours, where being wrong costs a press and not a wrong one

TEXT_MAX = 6000
CARD_TITLE_MAX = 40
CARD_BUTTONS_MAX = 3
CARD_BUTTON_MAX = 20

RATE_CODES = frozenset({40016, 40100, 40132, 40133})
TOKEN_CODES = frozenset({40101, 40102, 40103, 40104, 40105, 40106, 40107, 40108, 40110, 40113, 40115, 40131})
REFUSED_CODES = frozenset({
    40000, 40001, 40002, 40006, 40007, 40008, 40010, 40051,     # parameters, permission, no such object or endpoint
    40064,                                                      # blocked by the direct message rules (window, limits)
    40116, 40117, 40118, 40124, 40125, 40908, 41000, 41001, 41002})

_SIGNATURE = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP = re.compile(r"[0-9]{1,12}")
_NUMBER = re.compile(r"([0-9]{1,3})[.)]?")
_CYRILLIC = re.compile("[\u0400-\u04ff]")


@dataclass(frozen=True)
class Grant:
    access_token: str = field(repr=False)
    refresh_token: str = field(default="", repr=False)
    issued_at: float = 0.0
    expires_at: float = 0.0         # 0: unknown, the tokens come from the credentials directory


class TikTok(Channel):
    name = "tiktok"
    knows_followers = True
    title = "TikTok"
    entry_triggers = ("ref_link", "ad_click")
    chat_link = "https://tiktok.me/{}?ref="
    profile_link = "https://www.tiktok.com/@"
    dm_window = 48 * 3600.0
    choices_max = 10                        # a numbered list in the text
    link_room = TEXT_MAX - 202              # button_hint and the empty line before it
    # Comment webhooks exist, but a DM may only answer a comment TikTok itself picked, so code words cannot rely on it.
    has_comments = False
    DRY = {"code": 0, "message": "OK", "data": {"message": {"message_id": "dry"}}}

    def __init__(self, account, secrets, transport=None):
        super().__init__(account, secrets, transport)
        unknown = set(self.options) - {"button_hint", "register_webhook"}
        if unknown:
            raise ValueError(f"unknown tiktok keys: {', '.join(sorted(unknown))}")
        self._hint = self.options.get("button_hint")
        if self._hint is not None and (not isinstance(self._hint, str) or len(self._hint) > 200):
            raise ValueError("tiktok.button_hint must be a string of at most 200 characters")
        register = self.options.get("register_webhook", True)
        if type(register) is not bool:
            raise ValueError("tiktok.register_webhook must be true or false")
        self.app_id = account.app_id
        if secrets.refresh_token and not self.app_id:
            raise ValueError("app_id is needed to refresh the TikTok access token")
        check_token(secrets.refresh_token)
        self._dry = account.dry_run
        self._registered = not (register and self.public_url and self.app_id)
        self._register_at = 0.0
        self._path = account.state_dir / "tiktok.json"
        self._seed = fingerprint(secrets.refresh_token)
        self._dead = False              # TikTok refused the refresh for good: every call answers "token"
        self._rejected = False          # the access token was refused and is waiting for a refresh
        self._unsaved = False
        self._refresh_at = 0.0          # not before, after a rate limit
        self._adopt(self._load() or Grant(secrets.access_token, secrets.refresh_token))

    def _now(self) -> float:
        return self.store.clock() if self.store is not None else time.time()

    # ---- webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        """``TikTok-Signature: t=<unix seconds>,s=<hex HMAC-SHA256 of "<t>.<body>" with the app secret>``."""
        header = next((value for name, value in headers.items() if name.lower() == "tiktok-signature"), "")
        parts = [part.strip().partition("=")[::2] for part in header.split(",")]
        if sorted(name for name, _ in parts if name in ("t", "s")) != ["s", "t"]:
            return False                # each exactly once
        sent_at, signature = dict(parts)["t"], dict(parts)["s"]
        if not _TIMESTAMP.fullmatch(sent_at) or not _SIGNATURE.fullmatch(signature):
            return False
        message = sent_at.encode("ascii") + b"." + raw
        genuine = any([
            hmac.compare_digest(hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest(), signature)
            for secret in (self._secrets.app_secret,) if secret])
        return genuine and abs(self._now() - int(sent_at)) <= SIGNATURE_TOLERANCE

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        return None                     # TikTok documents no check of the address

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        if not isinstance(envelope, dict) or envelope.get("user_openid") != account_id:
            return []
        kind, content = envelope.get("event"), envelope.get("content")
        if kind not in ("im_receive_msg", "im_send_msg", "im_referral_msg") or not isinstance(content, str):
            return []
        content = json.loads(content)
        if not isinstance(content, dict):
            return []
        us, them = ("from_user", "to_user") if kind == "im_send_msg" else ("to_user", "from_user")
        person, conversation = content.get("unique_identifier"), content.get("conversation_id")
        if _id(content, us) != account_id or account_id in (_id(content, them), person) or not _known(conversation):
            return []
        if not _known(person):                  # documented as always there; another id would make a second contact
            log.warning("a TikTok event (%s) without unique_identifier was ignored", kind)
            return []
        # Without a time of its own (sent = 0) an event changes nothing that depends on the order of events.
        sent = _seconds(content.get("timestamp"), 1000)
        contact = derived_id(person)
        note = self._note(contact)
        if kind == "im_send_msg":
            tag = content.get("message_tag")
            if (isinstance(tag, dict) and tag.get("source") in ("APP", "WEB") and note.get("menu")
                    and (not sent or sent >= note["menu_from"] - CLOCK_MARGIN)):
                self._keep(contact, {**note, "menu": None})     # a human wrote: a "1" now answers them, not our list
            return []
        known, events = bool(note), []
        if kind == "im_receive_msg":
            events = self._message(contact, content, note, sent, sent or _seconds(envelope.get("create_time"), 1))
        else:
            referral = _referral(content.get("referral"))
            with self.store.tx() as c:
                late = erased_since(c, contact, sent)
            if referral is not None and not late and sent > (note.get("referral") or {}).get("at", 0):
                # Only a person who wrote may be answered, so the link or ad counts with their next message.
                note["referral"] = {"kind": referral.kind, **referral.fields(), "at": sent, "mid": None}
        if not known and not events and "referral" not in note:
            return []                           # nothing to remember about somebody we do not know
        if sent > note.get("at", 0) or not known:       # a late or repeated webhook must not bring back older facts
            note["at"] = sent
            refs.contact_id(self.store, person, conversation)
            if type(content.get("is_follower")) is bool:
                note["follower"] = content["is_follower"]
        self._keep(contact, note)
        for event in events:                    # after the note: a crash in between reads the message again from there
            refs.mark(self.store, _mark(event.mid, "press" if isinstance(event, Postback) else "text"))
        return events

    def _message(self, contact: str, content: dict, note: dict, sent: float, at: float) -> list[Event]:
        mid, kind = content.get("message_id"), content.get("type")
        if not _known(mid) or kind == "reaction":
            return []
        body = content.get("text") if kind == "text" else None
        text = body.get("body") if isinstance(body, dict) else ""
        text = text if isinstance(text, str) else ""
        # TikTok may deliver a message again, and by then another list can be the last one: decide only once. The core
        # knows a repeated text and a repeated press apart, so a message must also stay what it was.
        read, first = note.setdefault("read", []), False
        decided = dict(read)
        if mid in decided:
            payload = decided[mid]
        elif refs.marked(self.store, _mark(mid, "press")):
            payload = ""                        # which button is forgotten by now, the core only needs the message id
        elif refs.marked(self.store, _mark(mid, "text")):
            payload = None
        else:
            first, payload = True, self._pressed(content, text, note, sent) if text else None
            read.append((mid, payload))
            del read[:-READ_KEEP]
        referral, came = None, note.get("referral")
        if came and sent - came["at"] < REFERRAL_KEEP and (
                came["mid"] == mid or (came["mid"] is None and first and sent >= came["at"])):
            came["mid"] = mid                   # kept, so that the same delivery read again gives the same event
            referral = Referral(came["kind"], came.get("ref"), came.get("ad_id"))
        username = content.get("from")
        more = {"referral": referral, "username": username if isinstance(username, str) else None}
        if payload is not None:
            return [Postback(mid, contact, payload, at, title=text, **more)]
        return [DirectText(mid, contact, text, at, **more)] if text.strip() or referral else []

    def _pressed(self, content: dict, text: str, note: dict, sent: float) -> str | None:
        """The payload of the button a message stands for: TikTok names it on a card, a numbered list is ours to read."""
        source = content.get("reply_source_payload")
        token = source.get("reply_source_unique_id") if isinstance(source, dict) else None
        if isinstance(token, str):
            payload = refs.expand(self.store, token)
            if payload is not None:
                return payload
        # A menu exists only while our list is surely the last message the person got. What was written before it
        # arrived answers something else.
        menu = note.get("menu")
        if not menu or is_stop(text) or sent < note["menu_at"]:
            return None
        quoted = content.get("referenced_message_info")
        if isinstance(quoted, dict) and quoted.get("referenced_message_id") not in (None, note.get("menu_mid")):
            return None
        answer = text.strip().casefold()
        number = _NUMBER.fullmatch(answer) if note["menu_numbered"] else None
        meant = [payload for n, (title, payload) in enumerate(menu, 1)
                 if title.strip().casefold() == answer or (number and int(number[1]) == n)]
        return meant[0] if len(meant) == 1 else None

    # ---- what we remember about a person ----
    # One row in channel_payloads; an erasure removes it with the person.
    def _note(self, contact: str) -> dict:
        return json.loads(refs.expand(self.store, "contact:" + contact) or "{}")

    def _keep(self, contact: str, note: dict) -> None:
        with self.store.tx() as c:              # not for a person erased while a send was in flight
            c.execute("INSERT INTO channel_payloads (token, payload, at) SELECT ?, ?, ? "
                      "WHERE EXISTS (SELECT 1 FROM channel_contacts WHERE contact_id=?) "
                      "ON CONFLICT(token) DO UPDATE SET payload=excluded.payload, at=excluded.at",
                      ("contact:" + contact, json.dumps(note), self.store.clock(), contact))

    # ---- http ----
    @property
    def ready(self) -> bool:
        """False while a dead access token waits for its refresh: the queue is held instead of using up its attempts."""
        waiting = self._grant.refresh_token and (self._rejected or 0 < self._grant.expires_at <= self._now())
        return super().ready and (self._dead or not waiting)

    def request(self, method: str, url: str, **kw) -> Result:
        if self._dead:
            return Result("token")
        result = super().request(method, url, **kw)
        if result.outcome != "token" or not self._grant.refresh_token or self.store is None:
            return result
        if self._now() - self._grant.issued_at < JUST_REFRESHED:
            return result                       # a new token is refused as well: the authorization itself is gone
        self._rejected = True
        self._refresh()
        return Result("token" if self._dead else "retry", result.status, result.code)

    def _app_call(self, path: str, body: dict) -> Result:
        """A call signed with the app secret instead of the access token; none of them reaches a person."""
        try:
            status, headers, raw = self.transport("POST", API + path, {"Content-Type": "application/json"},
                                                  json.dumps(body).encode("utf-8"))
            payload = json.loads(raw.decode("utf-8"))
        except (NotSent, ValueError):
            return Result("retry")
        except Exception as exc:                # type only: the text could carry the request
            log.warning("TikTok could not be reached: %s", type(exc).__name__)
            return Result("retry")
        return self.classify(status, payload if isinstance(payload, dict) else {}, headers, sends=False)

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        code = payload.get("code")
        code = code if type(code) is int else None
        if code == 0 and status == 200:
            return Result("ok", status, code, data=payload)
        if code in RATE_CODES or (code is None and status == 429):
            return Result("rate_limit", status, code, retry_after=RATE_WAIT)
        if code in TOKEN_CODES:
            return Result("token", status, code)
        if code in REFUSED_CODES or (code is None and status == 404):       # 404: wrong path or method
            return Result("permanent", status, code)
        return Result("unconfirmed" if sends else "retry", status, code)

    # ---- sends ----
    def dm_text(self, contact: str, text: str) -> Result:
        return self._send(contact, [], "TEXT", text={"body": text})

    def dm_image(self, contact: str, url: str) -> Result:
        """TikTok wants a file uploaded in a call of its own and shows images only in some countries: send the link."""
        return self.dm_text(contact, url)

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        choices = [(b["title"], b["payload"]) for b in buttons if "payload" in b]
        links = [f"{b['title']}: {b['url']}" for b in buttons if "payload" not in b]
        if (not links and 1 <= len(choices) <= CARD_BUTTONS_MAX and len(text) <= CARD_TITLE_MAX and "\n" not in text
                and all(len(title) <= CARD_BUTTON_MAX for title, _ in choices)):
            replies = [{"type": "REPLY", "title": title, "id": refs.shorten(self.store, payload)}
                       for title, payload in choices]
            return self._send(contact, choices, "TEMPLATE",
                              template={"type": "QA_BUTTON_CARD", "title": text, "buttons": replies})
        numbered = [f"{n}. {title}" for n, (title, _) in enumerate(choices, 1)]
        return self._list(contact, choices, [text, "\n".join(links), "\n".join(numbered)])

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        return self.dm_buttons(contact, text, replies)

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        choices, blocks = [], []
        for card in elements:
            lines = [card.get("title"), card.get("subtitle"), card.get("image_url")]
            for button in card.get("buttons") or []:
                if "payload" in button:
                    choices.append((button["title"], button["payload"]))
                    lines.append(f"{len(choices)}. {button['title']}")
                else:
                    lines.append(f"{button['title']}: {button['url']}")
            blocks.append("\n".join(line for line in lines if line))
        return self._list(contact, choices, blocks)

    def _list(self, contact: str, choices: list, blocks: list[str]) -> Result:
        text = "\n\n".join(block for block in blocks if block)
        hint = self._hint
        if hint is None:
            russian, one = _CYRILLIC.search(text), len(choices) == 1
            hint = (("Ответьте цифрой 1" if one else "Ответьте номером варианта") if russian
                    else ("Reply with 1" if one else "Reply with a number"))
        if choices and hint:
            text += "\n\n" + hint
        return self._send(contact, choices, "TEXT", text={"body": text})

    def _send(self, contact: str, choices: list, message_type: str, **content) -> Result:
        conversation = refs.address(self.store, contact)
        if conversation == contact or len(content.get("text", {}).get("body", "")) > TEXT_MAX:
            return Result("permanent")          # nobody wrote to us under this id, or TikTok would refuse the length
        note, started = self._note(contact), self.store.clock()
        if note.get("menu"):                    # before the call: after a crash nobody knows which list was the last
            self._keep(contact, {**note, "menu": None})
        result = self.request("POST", API + "business/message/send/", headers={"Access-Token": self._token}, body={
            "business_id": self.ig, "recipient_type": "CONVERSATION", "recipient": conversation,
            "message_type": message_type, **content})
        if result.ok and choices:
            data = (result.data or {}).get("data")
            message = data.get("message") if isinstance(data, dict) else None
            self._keep(contact, {**note, "menu": choices, "menu_from": started, "menu_at": self.store.clock(),
                                 "menu_numbered": message_type == "TEXT",
                                 "menu_mid": message.get("message_id") if isinstance(message, dict) else None})
        elif not result.ok and result.outcome != "unconfirmed" and note.get("menu"):
            self._keep(contact, note)           # refused, so the list before it is still the last message
        return result

    # ---- reads ----
    def token_health(self) -> Result:
        """Whose token it is and whether it may send."""
        result = self.request("POST", API + "tt_user/token_info/get/", sends=False,
                              body={"app_id": self.app_id, "access_token": self._token})
        data = (result.data or {}).get("data") if result.ok else None
        if result.ok and (not isinstance(data, dict) or data.get("creator_id") != self.ig
                          or "message.list.send" not in str(data.get("scope")).split(",")):
            return Result("permanent", result.status, result.code)
        return result

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        """TikTok has no call for this but says it with every message, a pressed button included."""
        return self._note(contact).get("follower"), None, Result("ok", 200)

    # ---- upkeep, in the worker thread ----
    def start(self) -> bool:
        """Keep the token alive and register the webhook. False asks to be called again in a minute, which the token
        needs for as long as the program runs."""
        if self._dry:
            return True
        if self._unsaved:
            self._save()
        if (self._grant.refresh_token and not self._dead
                and (self._rejected or self._now() >= self._grant.expires_at - REFRESH_BELOW)):
            self._refresh()
        if not self._registered and self._now() >= self._register_at:
            self._register()
        return self._registered and not self._grant.refresh_token

    def close(self) -> None:
        if self._unsaved:
            self._save()

    def _register(self) -> None:
        """One address per TikTok app, not per account: the last instance that registers gets all events of the app."""
        result = self._app_call("business/webhook/update/", {
            "app_id": self.app_id, "secret": self._secrets.app_secret, "event_type": "DIRECT_MESSAGE",
            "callback_url": self.public_url + WEBHOOK_PATH})
        self._registered = result.ok
        if not result.ok:
            log.warning("TikTok did not register the webhook (%s, code %s)", result.outcome, result.code)
            if result.outcome != "retry":
                self._register_at = self._now() + REGISTER_AGAIN

    def _adopt(self, grant: Grant) -> None:
        self._grant = grant
        self.use(grant.access_token, self.ig)
        # Both tokens: a new refresh token alone must also count as new credentials when the worker starts.
        self.token_fp = fingerprint(f"{grant.access_token} {grant.refresh_token}")

    def _load(self) -> Grant | None:
        """The renewed tokens, if they descend from the refresh token in the credentials directory."""
        if not self._secrets.refresh_token:
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if raw["seed"] != self._seed or raw["account_id"] != self.ig:
                return None                     # the account was authorized again
            grant = Grant(check_token(raw["access_token"]), check_token(raw["refresh_token"]),
                          float(raw["issued_at"]), float(raw["expires_at"]))
            if grant.access_token and grant.refresh_token:
                return grant
        except FileNotFoundError:
            return None
        except (OSError, KeyError, TypeError, AttributeError, ValueError):
            pass
        # Fail closed: the refresh token in the credentials directory has been replaced since.
        log.error("the stored TikTok tokens cannot be read; authorize the account again and remove tiktok.json")
        self._dead = True
        return None

    def _save(self) -> None:
        body = {"seed": self._seed, "account_id": self.ig, **asdict(self._grant)}
        try:
            write_private(self._path, json.dumps(body).encode("utf-8"))
            self._unsaved = False
        except OSError as exc:                  # the old pair may be dead by now: go on with the new one, save it later
            self._unsaved = True
            log.error("the renewed TikTok tokens could not be saved: %s", type(exc).__name__)

    def _refresh(self) -> None:
        now = self._now()
        if now < self._refresh_at:
            return
        result = self._app_call("tt_user/oauth2/refresh_token/", {
            "client_id": self.app_id, "client_secret": self._secrets.app_secret, "grant_type": "refresh_token",
            "refresh_token": self._grant.refresh_token})
        if result.outcome in ("permanent", "token"):
            self._dead = True
            log.error("TikTok refused to refresh the access token (code %s): authorize the account again", result.code)
            return
        self._refresh_at = now + result.retry_after
        data = (result.data or {}).get("data") if result.ok else None
        if not isinstance(data, dict):
            log.warning("the TikTok access token was not refreshed (code %s), next attempt in a minute", result.code)
            return
        if data.get("open_id", self.ig) != self.ig:
            self._dead = True
            log.error("the TikTok refresh token belongs to another account")
            return
        seconds = data.get("expires_in")
        access, renewed = _token(data.get("access_token")), _token(data.get("refresh_token"))
        if not access:
            log.error("TikTok sent no usable access token, next attempt in a minute")
            if renewed:                         # the one it replaces may be dead already
                self._grant = replace(self._grant, refresh_token=renewed)
                self._save()
            return
        grant = Grant(access, renewed or self._grant.refresh_token,
                      now, now + (seconds if type(seconds) is int and seconds > 0 else DAY))
        self._grant = grant
        self._save()                            # before the first use: from here on the old pair must not come back
        self._adopt(grant)
        self._rejected = False
        log.info("TikTok access token refreshed")


def _token(value: object) -> str:
    """The token, or "" when it cannot be used."""
    try:
        return check_token(value) if isinstance(value, str) else ""
    except ValueError:
        return ""


def _id(content: dict, side: str) -> object:
    user = content.get(side)
    return user.get("id") if isinstance(user, dict) else None


def _mark(mid: str, kind: str) -> str:
    return f"tiktok:{hashlib.sha256(mid.encode('utf-8', 'surrogatepass')).hexdigest()}:{kind}"


def _known(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 512


def _seconds(value: object, per_second: int) -> float:
    return value / per_second if type(value) is int and 0 < value < 10 ** 15 else 0.0


def _referral(raw: object) -> Referral | None:
    if not isinstance(raw, dict):
        return None
    source = raw.get("source")
    data = raw.get(source) if source in ("ad", "short_link") else None
    if not isinstance(data, dict):
        return None
    if source == "ad":
        ad_id = str(data.get("ad_id") or "")
        return Referral("ad_click", None, ad_id if AD_ID.fullmatch(ad_id) else None)
    ref = data.get("ref")
    return Referral("ref_link", ref) if isinstance(ref, str) and REF.fullmatch(ref) else None
