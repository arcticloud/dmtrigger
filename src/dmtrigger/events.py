"""Webhook envelope -> normalized events. Unknown shapes are ignored, never guessed."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from dataclasses import dataclass

from .entrypoints import Referral, parse_referral


def verify_signature(app_secret: str, raw: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    got = header[len("sha256="):].strip().lower().encode("utf-8", "replace")
    calc = hmac.new(app_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(calc, got)


@dataclass(frozen=True)
class Comment:
    comment_id: str
    igsid: str
    username: str | None
    media_id: str
    text: str
    at: float
    live: bool = False              # written under a live broadcast (webhook field live_comments)
    first_name: str | None = None


@dataclass(frozen=True)
class DirectText:
    mid: str
    igsid: str
    text: str                       # empty when only a referral or media came
    at: float
    referral: Referral | None = None
    username: str | None = None     # only from channels that send names with every message
    first_name: str | None = None
    opened: str = ""                # "start" (the Start button) or "link": the text is ours, the person typed nothing
    media: tuple[str, ...] = ()     # kinds of the files sent, out of MEDIA_KINDS; never their addresses


@dataclass(frozen=True)
class Postback:
    mid: str | None
    igsid: str
    payload: str
    at: float
    title: str = ""                 # what the person saw on the button
    referral: Referral | None = None
    username: str | None = None
    first_name: str | None = None
    private: bool = True            # False: the chat is unknown, so only a button we sent to this person counts


@dataclass(frozen=True)
class ReferralOpen:
    """An existing conversation was opened through a link or an ad; nothing was written or pressed."""
    igsid: str
    referral: Referral
    at: float


@dataclass(frozen=True)
class Permission:
    """The person forbade messages in the messenger itself or allowed them again. Neither is a STOP nor undoes one."""
    igsid: str
    allowed: bool
    at: float
    event_id: str = ""              # what makes a repeated delivery recognisable, when the messenger sends it


@dataclass(frozen=True)
class BotStopped:
    """The person switched the bot off in the messenger. That is not the word STOP: starting it again is enough."""
    igsid: str
    at: float


@dataclass(frozen=True)
class Unsent:
    """The person took a message back. Meta wants its content gone from everything we keep."""
    mid: str
    igsid: str
    at: float


Event = Comment | DirectText | Postback | ReferralOpen | Permission | BotStopped | Unsent

_COMMENT_FIELDS = ("comments", "live_comments")
MEDIA_KINDS = ("image", "audio", "video", "file")
MEDIA_MAX = 10
_PRODUCT_ID = re.compile(r"^[0-9]{1,25}$")


def _s(v: object) -> str | None:
    if isinstance(v, (str, int)) and not isinstance(v, bool):
        s = str(v)
        return s if s else None
    return None


def _product_id(v: object) -> str | None:
    """Trusted account/contact identifier for product events: 1-25 ASCII digits."""
    if isinstance(v, str) and _PRODUCT_ID.fullmatch(v):
        return v
    return None


def _source_id(v: object) -> str | None:
    if isinstance(v, str) and v.strip():
        return v
    return None


def _entries(envelope: object, ig_user_id: str) -> list[dict]:
    """The entry/account filter shared by legacy and product parsing."""
    if not isinstance(envelope, dict) or envelope.get("object") != "instagram":
        return []
    entries = envelope.get("entry")
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries
            if isinstance(entry, dict) and _s(entry.get("id")) == ig_user_id]


def _message_parties(m: dict, ig_user_id: str) -> tuple[str, str, object, object] | None:
    """Shared sender/recipient account filter for messaging events."""
    sender_obj = m.get("sender")
    recipient_obj = m.get("recipient")
    sender_raw = sender_obj.get("id") if isinstance(sender_obj, dict) else None
    recipient_raw = recipient_obj.get("id") if isinstance(recipient_obj, dict) else None
    sender = _s(sender_raw)
    recipient = _s(recipient_raw)
    if not sender or sender == ig_user_id or recipient != ig_user_id:
        return None
    return sender, recipient, sender_raw, recipient_raw


def _product_time(value: object, *, millis: bool = False) -> float:
    """Finite non-negative seconds (converted from ms for messaging); bad values become 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    if millis:
        number /= 1000.0
    return number if number > 0 else 0.0


def _attachments(msg: dict):
    for key in ("attachments", "attachment"):
        raw = msg.get(key)
        if isinstance(raw, list):
            for item in raw:
                yield item
        elif isinstance(raw, dict):
            yield raw


def _has_story_mention(msg: dict) -> bool:
    return any(isinstance(a, dict) and a.get("type") == "story_mention" for a in _attachments(msg))


def _media(msg: dict) -> tuple[str, ...]:
    """Kinds of the files in a message. A sticker (Messenger sends them as images) and a story mention are none."""
    if _has_story_mention(msg):
        return ()
    return tuple(a["type"] for a in _attachments(msg)
                 if isinstance(a, dict) and a.get("type") in MEDIA_KINDS
                 and not (isinstance(a.get("payload"), dict) and a["payload"].get("sticker_id")))[:MEDIA_MAX]


def _story_id(msg: dict) -> str | None:
    reply_to = msg.get("reply_to")
    if not isinstance(reply_to, dict):
        return None
    story = reply_to.get("story")
    if not isinstance(story, dict):
        return None
    return _source_id(story.get("id"))


def _quick_reply(msg: dict) -> str | None:
    """The payload of a quick reply press. It arrives as a message, but it is a press and never a typed DM."""
    quick = msg.get("quick_reply")
    payload = quick.get("payload") if isinstance(quick, dict) else None
    return payload if isinstance(payload, str) and payload else None


def _postback_digest(contact_id: str, at: float, payload: str) -> str:
    canonical = json.dumps(
        {"at": at, "contact_id": contact_id, "payload": payload},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8", "surrogatepass")
    return hashlib.sha256(canonical).hexdigest()


def parse(envelope: object, ig_user_id: str, *, payload_max: int = 200) -> list[Event]:
    """Only events for our own account; own comments and echoes are dropped."""
    out: list[Event] = []
    for entry in _entries(envelope, ig_user_id):
        etime = entry.get("time")
        changes = entry.get("changes")
        for ch in changes if isinstance(changes, list) else []:
            if not isinstance(ch, dict) or ch.get("field") not in _COMMENT_FIELDS:
                continue
            v = ch.get("value") or {}
            if not isinstance(v, dict):
                continue
            frm = v.get("from") or {}
            media = v.get("media") or {}
            cid = _s(v.get("id")) or _s(v.get("comment_id"))
            sender = _s(frm.get("id")) if isinstance(frm, dict) else None
            media_id = (_s(media.get("original_media_id")) or _s(media.get("id"))) if isinstance(media, dict) else None
            text = v.get("text")
            if not cid or not sender or not media_id or not isinstance(text, str):
                continue
            if sender == ig_user_id:
                continue                      # our own public replies come back as comments
            uname = frm.get("username") if isinstance(frm, dict) and isinstance(frm.get("username"), str) else None
            at = float(etime) if isinstance(etime, (int, float)) else 0.0
            out.append(Comment(cid, sender, uname, media_id, text, at, live=ch["field"] == "live_comments"))
        messaging = entry.get("messaging")
        for m in messaging if isinstance(messaging, list) else []:
            if not isinstance(m, dict):
                continue
            parties = _message_parties(m, ig_user_id)
            if parties is None:
                continue                      # foreign recipient, missing sender, or an echo of our own sends
            sender = parties[0]
            ts = m.get("timestamp")
            at = float(ts) / 1000.0 if isinstance(ts, (int, float)) else 0.0
            pb = m.get("postback")
            if isinstance(pb, dict):
                payload = pb.get("payload")
                if isinstance(payload, str) and payload:
                    out.append(Postback(_s(pb.get("mid")), sender, payload[:payload_max], at, _s(pb.get("title")) or "",
                                        parse_referral(pb.get("referral"))))
                continue
            msg = m.get("message")
            if msg is None:
                referral = parse_referral(m.get("referral"))
                if referral is not None:
                    out.append(ReferralOpen(sender, referral, at))
            elif isinstance(msg, dict):
                mid = _s(msg.get("mid"))
                if msg.get("is_deleted") and not msg.get("is_echo") and mid:
                    out.append(Unsent(mid, sender, at))
                    continue
                if msg.get("is_echo") or msg.get("is_deleted") or msg.get("is_unsupported"):
                    continue
                payload = _quick_reply(msg)
                if payload is not None:
                    out.append(Postback(mid, sender, payload[:payload_max], at, _s(msg.get("text")) or ""))
                    continue
                text, referral = msg.get("text"), parse_referral(msg.get("referral"))
                text = text if isinstance(text, str) and text.strip() else ""
                media = _media(msg)
                if mid and (text or referral or media):
                    out.append(DirectText(mid, sender, text, at, referral, media=media))
    return out


def parse_product(envelope: object, ig_user_id: str) -> list[dict]:
    """Normalize an already signature-verified Meta envelope for product graph dispatch.

    Only trusted envelope fields are used; malformed identifiers are rejected and no
    content or network lookup is performed.
    """
    out: list[dict] = []
    account_id = _product_id(ig_user_id)
    if account_id is None:
        return out
    for entry in _entries(envelope, account_id):
        if _product_id(entry.get("id")) != account_id:
            continue
        comment_at = _product_time(entry.get("time"))
        changes = entry.get("changes")
        for ch in changes if isinstance(changes, list) else []:
            if not isinstance(ch, dict) or ch.get("field") not in _COMMENT_FIELDS:
                continue
            v = ch.get("value") or {}
            if not isinstance(v, dict):
                continue
            frm = v.get("from") or {}
            media = v.get("media") or {}
            cid = _source_id(v.get("id")) or _source_id(v.get("comment_id"))
            sender = _product_id(frm.get("id")) if isinstance(frm, dict) else None
            media_id = (_source_id(media.get("original_media_id")) or _source_id(media.get("id"))
                        ) if isinstance(media, dict) else None
            text = v.get("text")
            if not cid or not sender or not media_id or not isinstance(text, str):
                continue
            if sender == account_id:
                continue                      # our own public replies come back as comments
            event = {
                "id": f"comment:{cid}",
                "type": "live_comment" if ch["field"] == "live_comments" else "comment",
                "contact_id": sender,
                "at": comment_at,
                "text": text,
            }
            uname = frm.get("username") if isinstance(frm, dict) and isinstance(frm.get("username"), str) else None
            if uname is not None:
                event["username"] = uname
            event["media_id"] = media_id
            event["comment_id"] = cid
            out.append(event)
        messaging = entry.get("messaging")
        for m in messaging if isinstance(messaging, list) else []:
            if not isinstance(m, dict):
                continue
            parties = _message_parties(m, account_id)
            if parties is None:
                continue
            sender, _, sender_raw, recipient_raw = parties
            if _product_id(sender_raw) is None or _product_id(recipient_raw) is None:
                continue
            at = _product_time(m.get("timestamp"), millis=True)
            pb = m.get("postback")
            if isinstance(pb, dict):
                payload = pb.get("payload")
                if isinstance(payload, str) and payload:
                    payload = payload[:1000]
                    mid = _source_id(pb.get("mid"))
                    event_id = (f"postback:{mid}" if mid
                                else f"postback:{_postback_digest(sender, at, payload)}")
                    out.append({
                        "id": event_id,
                        "type": "postback",
                        "contact_id": sender,
                        "at": at,
                        "payload": payload,
                    })
                continue
            msg = m.get("message")
            if not isinstance(msg, dict):
                continue
            if msg.get("is_echo") or msg.get("is_deleted") or msg.get("is_unsupported"):
                continue
            mid = _source_id(msg.get("mid"))
            if not mid:
                continue
            payload = _quick_reply(msg)
            if payload is not None:
                out.append({"id": f"postback:{mid}", "type": "postback", "contact_id": sender,
                            "at": at, "payload": payload[:1000]})
                continue
            text = msg.get("text")
            story_id = _story_id(msg)
            if _has_story_mention(msg):
                if text is None:
                    mention_text = ""
                elif isinstance(text, str):
                    mention_text = text
                else:
                    continue
                event = {
                    "id": f"story_mention:{mid}",
                    "type": "story_mention",
                    "contact_id": sender,
                    "at": at,
                    "text": mention_text,
                }
                if story_id is not None:
                    event["media_id"] = story_id
                out.append(event)
                continue
            if story_id is not None:
                if isinstance(text, str) and text.strip():
                    out.append({
                        "id": f"story_reply:{mid}",
                        "type": "story_reply",
                        "contact_id": sender,
                        "at": at,
                        "text": text,
                        "media_id": story_id,
                    })
                continue
            if isinstance(text, str) and text.strip():
                out.append({
                    "id": f"dm:{mid}",
                    "type": "dm",
                    "contact_id": sender,
                    "at": at,
                    "text": text,
                })
    return out
