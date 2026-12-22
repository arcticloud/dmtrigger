"""Pure FlowSpec trigger matching against normalized product events.

History-dependent rules (``first_comment_per_user_per_post`` and ``cooldown_s``)
are intentionally left to the transactional dispatch layer.
"""
from __future__ import annotations

import re
import unicodedata

from .entrypoints import ITEM_PREFIX, REFERRAL_TRIGGERS, matches_referral

_POSITIVE_GROUPS = ("whole_word", "contains", "equals", "starts_with")
_RESERVED_POSTBACK_PREFIXES = ("dmtrigger:", "dmtrigger2:", ITEM_PREFIX)
_COMMENT_TRIGGER_EVENTS = {"comment_keyword": "comment", "live_comment": "live_comment"}
_TEXT_TRIGGER_EVENTS = {
    "dm_keyword": "dm",
    "story_reply": "story_reply",
    "story_mention": "story_mention",
    "default_reply": "dm",
}
_APPLICATION_EVENT_FIELDS = {
    "external_event": "name",
    "tag_added": "tag",
    "field_changed": "field",
}


def _normalize(value: str) -> str:
    """NFC, casefold and Cyrillic yo-to-ye, without folding spaces or punctuation."""
    return unicodedata.normalize("NFC", value).casefold().replace("ё", "е")


def _is_blank(value: str) -> bool:
    return not value.strip()


def _raw_list(match: dict, key: str) -> list:
    value = match.get(key)
    return value if isinstance(value, list) else []


def _normalized_nonblank(match: dict, key: str) -> list[str]:
    out: list[str] = []
    for item in _raw_list(match, key):
        if not isinstance(item, str):
            continue
        normalized = _normalize(item)
        if not _is_blank(normalized):
            out.append(normalized)
    return out


def _whole_word(pattern: str, text: str) -> bool:
    # Literal configured text with Unicode word boundaries on both sides.
    regex = r"(?<!\w)" + re.escape(pattern) + r"(?!\w)"
    return re.search(regex, text) is not None


def _media_matches(match: dict, event: dict, next_media: str | None) -> bool:
    if match.get("next_media"):
        return next_media is not None and event.get("media_id") == next_media
    raw_media = _raw_list(match, "media_ids")
    if not raw_media:
        return True
    allowed = [mid for mid in raw_media if isinstance(mid, str) and not _is_blank(mid)]
    media_id = event.get("media_id")
    return isinstance(media_id, str) and not _is_blank(media_id) and media_id in allowed


def _text_matches(match: dict, event: dict) -> bool:
    raw_text = event.get("text")
    text = _normalize(raw_text) if isinstance(raw_text, str) else ""

    has_positive_lists = any(_raw_list(match, key) for key in _POSITIVE_GROUPS)
    if has_positive_lists:
        matched = False
        for key in _POSITIVE_GROUPS:
            for item in _normalized_nonblank(match, key):
                if key == "whole_word":
                    hit = _whole_word(item, text)
                elif key == "contains":
                    hit = item in text
                elif key == "equals":
                    hit = item == text
                else:
                    hit = text.startswith(item)
                if hit:
                    matched = True
                    break
            if matched:
                break
        if not matched:
            return False

    for item in _normalized_nonblank(match, "exclude"):
        if _whole_word(item, text):
            return False
    for item in _normalized_nonblank(match, "not_contains"):
        if item in text:
            return False
    return True


def _postback_matches(match: dict, event: dict) -> bool:
    configured = match.get("payload")
    actual = event.get("payload")
    if not isinstance(configured, str) or not isinstance(actual, str):
        return False
    if _is_blank(configured) or _is_blank(actual):
        return False
    if configured.startswith(_RESERVED_POSTBACK_PREFIXES):
        return False
    if actual.startswith(_RESERVED_POSTBACK_PREFIXES):
        return False
    return configured == actual


def _application_matches(match: dict, event: dict, key: str) -> bool:
    configured = match.get(key)
    actual = event.get(key)
    if not isinstance(configured, str) or not isinstance(actual, str):
        return False
    if _is_blank(configured) or _is_blank(actual):
        return False
    return configured == actual


def matches_trigger(trigger: dict, event: dict, *, first_dm: bool = False, next_media: str | None = None) -> bool:
    """Return whether a validated FlowSpec trigger matches one normalized event.

    ``next_media`` is the post a trigger with ``match.next_media`` is bound to; until there is one it matches nothing.
    """
    if not isinstance(trigger, dict) or not isinstance(event, dict):
        return False
    trigger_type = trigger.get("type")
    event_type = event.get("type")
    if not isinstance(trigger_type, str) or not isinstance(event_type, str):
        return False
    match = trigger.get("match")
    if not isinstance(match, dict):
        match = {}

    if trigger_type in _COMMENT_TRIGGER_EVENTS:
        if event_type != _COMMENT_TRIGGER_EVENTS[trigger_type]:
            return False
        return _media_matches(match, event, next_media) and _text_matches(match, event)

    if trigger_type == "welcome":
        if event_type != "dm" or not first_dm:
            return False
        return _text_matches(match, event)

    expected_event = _TEXT_TRIGGER_EVENTS.get(trigger_type)
    if expected_event is not None:
        if event_type != expected_event:
            return False
        return _text_matches(match, event)

    if trigger_type in REFERRAL_TRIGGERS:
        return event_type == trigger_type and matches_referral(match, event)

    if trigger_type == "postback":
        if event_type != "postback":
            return False
        return _postback_matches(match, event)

    field = _APPLICATION_EVENT_FIELDS.get(trigger_type)
    if field is not None:
        if event_type != trigger_type:
            return False
        return _application_matches(match, event, field)

    return False
