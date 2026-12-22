"""Focused tests for product event normalization and legacy parsing preservation."""
import hashlib
import hmac
import re

import pytest

from dmtrigger.events import Comment, DirectText, Postback, parse, parse_product, verify_signature

ACCOUNT = "90000000000000001"
CONTACT = "70000000000000001"
OTHER_CONTACT = "80000000000000001"
FOREIGN_ACCOUNT = "90000000000000002"
AT_S = 1_800_000_000.0
AT_MS = 1_800_000_000_500
AT_FROM_MS = 1_800_000_000.5
STORY_ID = "story_50000000001"
STORY_URL = "https://cdn.example/stories/99999999999999999"
_ABSENT = object()


def _envelope(*entries):
    return {"object": "instagram", "entry": list(entries)}


def _entry(*, eid=ACCOUNT, time=AT_S, changes=None, messaging=None):
    entry = {"id": eid}
    if time is not _ABSENT:
        entry["time"] = time
    if changes is not None:
        entry["changes"] = changes
    if messaging is not None:
        entry["messaging"] = messaging
    return entry


def _comment_change(*, cid="comment_101", comment_id=None, sender=CONTACT, username="synthetic_user",
                    media_id="media_201", original_media_id=None, text="Хочу гайд"):
    value = {"from": {"id": sender}, "media": {"id": media_id}, "text": text}
    if cid is not _ABSENT:
        value["id"] = cid
    if comment_id is not None:
        value["comment_id"] = comment_id
    if original_media_id is not None:
        value["media"]["original_media_id"] = original_media_id
    if username is not _ABSENT:
        value["from"]["username"] = username
    return {"field": "comments", "value": value}


def _wrap_message(msg, *, sender=CONTACT, recipient=ACCOUNT, timestamp=AT_MS, postback=None):
    message = {"sender": {"id": sender}, "recipient": {"id": recipient}, "timestamp": timestamp}
    if postback is not None:
        message["postback"] = postback
    if msg is not _ABSENT:
        message["message"] = msg
    return message


def _message(*, mid="mid_dm_1", text="привет", sender=CONTACT, recipient=ACCOUNT, timestamp=AT_MS,
             postback=None):
    msg = {"mid": mid, "text": text}
    return _wrap_message(msg, sender=sender, recipient=recipient, timestamp=timestamp, postback=postback)


def _story_reply_message(*, mid="mid_story_reply", text="ответ на историю", story_id=STORY_ID,
                         story_url=STORY_URL, include_id=True):
    story = {"url": story_url}
    if include_id:
        story["id"] = story_id
    msg = {"mid": mid, "text": text, "reply_to": {"story": story}}
    return msg


def _story_mention_message(*, mid="mid_story_mention", text=_ABSENT, url=STORY_URL,
                           attachments=_ABSENT, singular=False):
    msg = {"mid": mid}
    if text is not _ABSENT:
        msg["text"] = text
    if attachments is _ABSENT:
        attachments = [{"type": "story_mention", "payload": {"url": url}}]
    if singular:
        msg["attachment"] = attachments[0] if isinstance(attachments, list) and attachments else attachments
    else:
        msg["attachments"] = attachments
    return msg


@pytest.fixture
def story_shapes():
    """Fixtures for every story shape exercised by product normalization."""
    reply = _story_reply_message()
    return {
        "reply": reply,
        "reply_bad_id": _story_reply_message(story_id=""),
        "reply_missing_id": _story_reply_message(include_id=False),
        "reply_non_string_id": _story_reply_message(story_id=12345),
        "reply_missing_text": {"mid": "mid_story_reply", "reply_to": {"story": {"id": STORY_ID}}},
        "reply_blank_text": _story_reply_message(text="   "),
        "reply_non_string_text": _story_reply_message(text=123),
        "reply_bad_reply_to": {"mid": "mid_story_reply", "text": "обычный текст", "reply_to": []},
        "reply_bad_story": {"mid": "mid_story_reply", "text": "обычный текст",
                            "reply_to": {"story": "not-a-story"}},
        "reply_url_only_story": _story_reply_message(include_id=False),
        "mention_no_text": _story_mention_message(),
        "mention_with_text": _story_mention_message(text="спасибо за отметку"),
        "mention_empty_text": _story_mention_message(text=""),
        "mention_none_text": _story_mention_message(text=None),
        "mention_non_string_text": _story_mention_message(text=123),
        "mention_singular": _story_mention_message(singular=True),
        "mention_after_other": _story_mention_message(attachments=[
            {"type": "image", "payload": {"url": "https://cdn.example/other/123456"}},
            {"type": "story_mention", "payload": {"url": STORY_URL}},
        ]),
        "mention_two_story_attachments": _story_mention_message(attachments=[
            {"type": "story_mention", "payload": {"url": STORY_URL}},
            {"type": "story_mention", "payload": {"url": STORY_URL + "/2"}},
        ]),
        "mention_trusted_story": {
            **_story_mention_message(),
            "reply_to": {"story": {"id": STORY_ID, "url": STORY_URL}},
        },
        "mention_url_only_story": {
            **_story_mention_message(),
            "reply_to": {"story": {"url": "https://cdn.example/stories/77777777777777777"}},
        },
        "mention_non_story_attachment": _story_mention_message(
            text="обычный текст",
            attachments=[{"type": "image", "payload": {"url": STORY_URL}}],
        ),
    }


# ------------------------------------------------------------------ legacy preservation


def test_legacy_parse_and_dataclasses_unchanged():
    env = _envelope(_entry(
        changes=[_comment_change()],
        messaging=[
            _message(mid="mid_legacy_dm", text="привет"),
            _wrap_message(_ABSENT, postback={"mid": "mid_legacy_pb", "payload": "p" * 350}),
        ],
    ))
    assert parse(env, ACCOUNT) == [
        Comment("comment_101", CONTACT, "synthetic_user", "media_201", "Хочу гайд", AT_S),
        DirectText("mid_legacy_dm", CONTACT, "привет", AT_FROM_MS),
        Postback("mid_legacy_pb", CONTACT, "p" * 200, AT_FROM_MS),
    ]


def test_legacy_verify_signature_preserved():
    body = b'{"object":"instagram"}'
    good = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("synthetic-secret", body, good)
    assert not verify_signature("other", body, good)
    assert not verify_signature("synthetic-secret", body + b" ", good)
    assert not verify_signature("synthetic-secret", body, None)
    assert not verify_signature("synthetic-secret", body, good.replace("sha256=", "sha1="))


def test_legacy_comment_filtering_and_short_postback():
    env = _envelope(
        _entry(eid=FOREIGN_ACCOUNT, changes=[_comment_change(cid="foreign")]),
        _entry(
            changes=[
                _comment_change(cid="own", sender=ACCOUNT),
                _comment_change(cid="ok", username=_ABSENT),
            ],
            messaging=[_wrap_message(_ABSENT, postback={"payload": "no-mid-payload"})],
        ),
    )
    events = parse(env, ACCOUNT)
    assert events == [
        Comment("ok", CONTACT, None, "media_201", "Хочу гайд", AT_S),
        Postback(None, CONTACT, "no-mid-payload", AT_FROM_MS),
    ]


# ------------------------------------------------------------------ comments


def test_product_comment_normalization_and_source_ids():
    env = _envelope(_entry(
        time=AT_S,
        changes=[_comment_change(
            cid="comment_77", comment_id="comment_fallback",
            media_id="media_main", original_media_id="media_original",
        )],
    ))
    [event] = parse_product(env, ACCOUNT)
    assert event == {
        "id": "comment:comment_77",
        "type": "comment",
        "contact_id": CONTACT,
        "at": AT_S,
        "text": "Хочу гайд",
        "username": "synthetic_user",
        "media_id": "media_original",
        "comment_id": "comment_77",
    }
    assert event["comment_id"] != event["media_id"]
    assert set(event) == {"id", "type", "contact_id", "at", "text", "username", "media_id", "comment_id"}


def test_product_comment_fallbacks_and_optional_username():
    env = _envelope(_entry(changes=[_comment_change(
        cid=_ABSENT, comment_id="comment_88", media_id="media_222", username=_ABSENT, text="",
    )]))
    [event] = parse_product(env, ACCOUNT)
    assert event == {
        "id": "comment:comment_88",
        "type": "comment",
        "contact_id": CONTACT,
        "at": AT_S,
        "text": "",
        "media_id": "media_222",
        "comment_id": "comment_88",
    }
    assert "username" not in event


def test_product_comment_account_and_own_filters_match_legacy():
    good = _comment_change()
    envs = [
        _envelope(_entry(eid=FOREIGN_ACCOUNT, changes=[good])),
        _envelope(_entry(changes=[_comment_change(sender=ACCOUNT)])),
        _envelope(_entry(changes=[good])),
    ]
    for env, account in (
        (envs[0], ACCOUNT),
        (envs[1], ACCOUNT),
        (envs[2], FOREIGN_ACCOUNT),
    ):
        assert parse(env, account) == []
        assert parse_product(env, account) == []


@pytest.mark.parametrize("bad", [
    "", "abc", "12a", "1" * 26, "١٢٣", "１２３", " 123", "123 ", "123\n", "123\r", "\n123",
    True, False, 123, 1.5, None, [], {},
])
def test_product_comment_rejects_invalid_identifiers(bad):
    good = _comment_change()
    assert parse_product(_envelope(_entry(eid=bad, changes=[good])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(changes=[_comment_change(sender=bad)])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(changes=[good])), bad) == []


@pytest.mark.parametrize("good_id", ["1", "9" * 25])
def test_product_comment_accepts_inclusive_ascii_digit_bounds(good_id):
    env = _envelope(_entry(eid=good_id, changes=[_comment_change(sender=CONTACT)]))
    [event] = parse_product(env, good_id)
    assert event["contact_id"] == CONTACT
    assert event["id"] == "comment:comment_101"

    # Sender validation uses the same bounds, but a comment authored by the account itself is excluded.
    own = _envelope(_entry(eid=good_id, changes=[_comment_change(sender=good_id)]))
    assert parse_product(own, good_id) == []


def test_product_comment_rejects_malformed_changes():
    malformed = _envelope(_entry(changes=[
        "not-a-change",
        {"field": "mentions", "value": {"id": "c2"}},
        {"field": "comments", "value": "bad"},
        {"field": "comments", "value": None},
        {"field": "comments", "value": {"from": {"id": CONTACT}, "media": {"id": "m1"}, "text": "x"}},
        {"field": "comments", "value": {"id": "c1", "from": {"id": CONTACT}, "text": "x"}},
        {"field": "comments", "value": {"id": "c1", "media": {"id": "m1"}, "text": "x"}},
        {"field": "comments", "value": {"id": "c1", "from": {"id": CONTACT}, "media": {"id": "m1"}}},
        {"field": "comments", "value": {"id": "c1", "from": {"id": CONTACT}, "media": {"id": "m1"},
                                        "text": 123}},
        {"field": "comments", "value": {"id": 123, "from": {"id": CONTACT}, "media": {"id": "m1"},
                                        "text": "x"}},
        {"field": "comments", "value": {"id": "c1", "from": "not-a-dict", "media": {"id": "m1"},
                                        "text": "x"}},
        {"field": "comments", "value": {"id": "c1", "from": {"id": CONTACT}, "media": "not-a-dict",
                                        "text": "x"}},
    ]))
    assert parse_product(malformed, ACCOUNT) == []
    assert parse_product(_envelope(_entry(changes="bad")), ACCOUNT) == []
    assert parse_product(_envelope(_entry(changes={"field": "comments"})), ACCOUNT) == []


# ------------------------------------------------------------------ timestamps


@pytest.mark.parametrize("bad_time", [
    _ABSENT, None, "123", True, False, -1, -0.5, float("nan"), float("inf"), float("-inf"),
    [], {}, 10 ** 400,
])
def test_product_bad_timestamps_become_zero(bad_time):
    comment_env = _envelope(_entry(time=bad_time, changes=[_comment_change()]))
    [comment] = parse_product(comment_env, ACCOUNT)
    assert comment["at"] == 0.0

    messaging = _message()
    if bad_time is _ABSENT:
        messaging.pop("timestamp")
    else:
        messaging["timestamp"] = bad_time
    [dm] = parse_product(_envelope(_entry(messaging=[messaging])), ACCOUNT)
    assert dm["at"] == 0.0

    mention = _wrap_message(_story_mention_message(), timestamp=bad_time)
    if bad_time is _ABSENT:
        mention.pop("timestamp")
    [story_event] = parse_product(_envelope(_entry(messaging=[mention])), ACCOUNT)
    assert story_event["at"] == 0.0


def test_product_timestamps_use_comment_seconds_and_message_millis():
    comment_env = _envelope(_entry(time=12, changes=[_comment_change()]))
    comment_env["entry"][0]["changes"][0]["value"]["timestamp"] = "2026-12-21T00:00:00+0000"
    [comment] = parse_product(comment_env, ACCOUNT)
    assert comment["at"] == 12.0

    [dm] = parse_product(_envelope(_entry(messaging=[_message(timestamp=1500)])), ACCOUNT)
    assert dm["at"] == 1.5
    [postback] = parse_product(_envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"mid": "mid_pb", "payload": "p"}, timestamp=AT_MS),
    ])), ACCOUNT)
    assert postback["at"] == AT_FROM_MS
    [zero] = parse_product(_envelope(_entry(time=0, messaging=[_message(timestamp=0)])), ACCOUNT)
    assert zero["at"] == 0.0
    [comment_zero] = parse_product(_envelope(_entry(time=0, changes=[_comment_change()])), ACCOUNT)
    assert comment_zero["at"] == 0.0


# ------------------------------------------------------------------ direct messages


def test_product_dm_normalization_and_exclusions():
    [event] = parse_product(_envelope(_entry(messaging=[_message(
        mid="mid_dm_7", text="  привет  ", timestamp=AT_MS,
    )])), ACCOUNT)
    assert event == {
        "id": "dm:mid_dm_7",
        "type": "dm",
        "contact_id": CONTACT,
        "at": AT_FROM_MS,
        "text": "  привет  ",
    }
    assert set(event) == {"id", "type", "contact_id", "at", "text"}

    for flag in ("is_echo", "is_deleted", "is_unsupported"):
        msg = {"mid": "mid_dm_7", "text": "привет", flag: True}
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT) == []

    for bad_text in (_ABSENT, "", "   ", None, 123):
        msg = {"mid": "mid_dm_7"}
        if bad_text is not _ABSENT:
            msg["text"] = bad_text
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT) == []

    for bad_mid in (_ABSENT, "", "   ", None, 123):
        msg = {"text": "привет"}
        if bad_mid is not _ABSENT:
            msg["mid"] = bad_mid
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT) == []

    assert parse_product(_envelope(_entry(messaging=[_message(sender=ACCOUNT)])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[_message(recipient=FOREIGN_ACCOUNT)])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[_message(recipient=OTHER_CONTACT)])), ACCOUNT) == []


@pytest.mark.parametrize("bad", [
    "", "abc", "12a", "1" * 26, "١٢٣", "１２３", " 123", "123 ", "123\n", True, False, 123, 1.5,
    None, [], {},
])
def test_product_dm_rejects_invalid_identifiers(bad):
    assert parse_product(_envelope(_entry(messaging=[_message(sender=bad)])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[_message(recipient=bad)])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(eid=bad, messaging=[_message()])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[_message()])), bad) == []


def test_product_dm_rejects_malformed_messaging_entries():
    env = _envelope(_entry(messaging=[
        "not-a-message",
        {"sender": "not-a-dict", "recipient": {"id": ACCOUNT}, "timestamp": AT_MS},
        {"sender": {"id": CONTACT}, "recipient": "not-a-dict", "timestamp": AT_MS},
        {"sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": AT_MS},
    ]))
    assert parse_product(env, ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging="bad")), ACCOUNT) == []


# ------------------------------------------------------------------ postbacks


def test_product_postback_mid_payload_cap_and_legacy_truncation():
    long_payload = "p" * 1200
    env = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"mid": "mid_pb_1", "payload": long_payload}, timestamp=AT_MS),
    ]))
    [product] = parse_product(env, ACCOUNT)
    assert product == {
        "id": "postback:mid_pb_1",
        "type": "postback",
        "contact_id": CONTACT,
        "at": AT_FROM_MS,
        "payload": "p" * 1000,
    }
    assert set(product) == {"id", "type", "contact_id", "at", "payload"}
    legacy = parse(env, ACCOUNT)
    assert legacy == [Postback("mid_pb_1", CONTACT, "p" * 200, AT_FROM_MS)]


def test_product_postback_missing_mid_uses_deterministic_sha256_dedupe_key():
    no_mid = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"payload": "click_me"}, timestamp=AT_MS),
    ]))
    [first] = parse_product(no_mid, ACCOUNT)
    [repeat] = parse_product(no_mid, ACCOUNT)
    digest = re.fullmatch(r"postback:([0-9a-f]{64})", first["id"])
    assert digest is not None
    assert first["id"] == repeat["id"]
    assert first["type"] == "postback"
    assert first["payload"] == "click_me"
    assert first["at"] == AT_FROM_MS

    changed_payload = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"payload": "click_other"}, timestamp=AT_MS),
    ]))
    changed_time = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"payload": "click_me"}, timestamp=AT_MS + 1),
    ]))
    changed_contact = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, sender=OTHER_CONTACT, postback={"payload": "click_me"}, timestamp=AT_MS),
    ]))
    ids = {first["id"]}
    for env_variant in (changed_payload, changed_time, changed_contact):
        [variant] = parse_product(env_variant, ACCOUNT)
        assert re.fullmatch(r"postback:[0-9a-f]{64}", variant["id"])
        assert variant["id"] not in ids
        ids.add(variant["id"])

    # The retained payload is the canonical payload used for the dedupe key.
    long_ids = []
    for suffix in ("A" * 1000 + "one", "A" * 1000 + "two"):
        [event] = parse_product(_envelope(_entry(messaging=[
            _wrap_message(_ABSENT, postback={"payload": suffix}, timestamp=AT_MS),
        ])), ACCOUNT)
        assert len(event["payload"]) == 1000
        long_ids.append(event["id"])
    assert long_ids[0] == long_ids[1]

    # A mid takes precedence over the fallback digest.
    with_mid = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"mid": "mid_direct", "payload": "click_me"}, timestamp=AT_MS),
    ]))
    [with_mid_event] = parse_product(with_mid, ACCOUNT)
    assert with_mid_event["id"] == "postback:mid_direct"


def test_product_postback_payload_is_not_trusted_event_shape():
    spoof_payload = '{"id": "comment:spoof", "contact_id": "90000000000000002"}'
    env = _envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"payload": spoof_payload}, timestamp=AT_MS),
    ]))
    [event] = parse_product(env, ACCOUNT)
    assert event["type"] == "postback"
    assert event["contact_id"] == CONTACT
    assert event["payload"] == spoof_payload
    assert event["id"].startswith("postback:")
    assert re.fullmatch(r"postback:[0-9a-f]{64}", event["id"])


def test_product_postback_rejects_bad_payloads_and_accounts():
    assert parse_product(_envelope(_entry(messaging=[
        _wrap_message(_ABSENT, postback={"payload": ""}),
        _wrap_message(_ABSENT, postback={"payload": 123}),
        _wrap_message(_ABSENT, postback={"payload": None}),
        _wrap_message(_ABSENT, postback={}),
        _wrap_message(_ABSENT, postback={"mid": "mid_ok", "payload": "ok"}, sender=ACCOUNT),
        _wrap_message(_ABSENT, postback={"mid": "mid_ok", "payload": "ok"}, recipient=FOREIGN_ACCOUNT),
    ])), ACCOUNT) == []
    for bad in ("", "abc", "1" * 26, " 123", True, 123, None):
        assert parse_product(_envelope(_entry(messaging=[
            _wrap_message(_ABSENT, postback={"payload": "ok"}, sender=bad),
        ])), ACCOUNT) == []
        assert parse_product(_envelope(_entry(messaging=[
            _wrap_message(_ABSENT, postback={"payload": "ok"}, recipient=bad),
        ])), ACCOUNT) == []
        assert parse_product(_envelope(_entry(eid=bad, messaging=[
            _wrap_message(_ABSENT, postback={"payload": "ok"}),
        ])), ACCOUNT) == []
        assert parse_product(_envelope(_entry(messaging=[
            _wrap_message(_ABSENT, postback={"payload": "ok"}),
        ])), bad) == []


# ------------------------------------------------------------------ story events


def test_product_story_reply_classification_and_media_id(story_shapes):
    env = _envelope(_entry(messaging=[_wrap_message(story_shapes["reply"])]))
    [event] = parse_product(env, ACCOUNT)
    assert event == {
        "id": "story_reply:mid_story_reply",
        "type": "story_reply",
        "contact_id": CONTACT,
        "at": AT_FROM_MS,
        "text": "ответ на историю",
        "media_id": STORY_ID,
    }
    assert set(event) == {"id", "type", "contact_id", "at", "text", "media_id"}
    assert parse(env, ACCOUNT) == [DirectText("mid_story_reply", CONTACT, "ответ на историю", AT_FROM_MS)]

    # Invalid, missing, or non-string story IDs are not story replies; ordinary text stays a DM.
    for shape in ("reply_bad_id", "reply_missing_id", "reply_non_string_id",
                  "reply_bad_reply_to", "reply_bad_story"):
        [fallback] = parse_product(_envelope(_entry(messaging=[_wrap_message(story_shapes[shape])])), ACCOUNT)
        assert fallback["type"] == "dm"
        assert fallback["id"] == "dm:mid_story_reply"
        assert "media_id" not in fallback

    # Never infer a story ID from a URL.
    [url_only] = parse_product(_envelope(_entry(messaging=[_wrap_message(story_shapes["reply_url_only_story"])])), ACCOUNT)
    assert url_only["type"] == "dm" and "media_id" not in url_only

    # Story replies require a mid and nonblank string text.
    for shape in ("reply_missing_text", "reply_blank_text", "reply_non_string_text"):
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(story_shapes[shape])])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[
        _wrap_message(_story_reply_message(mid="")),
    ])), ACCOUNT) == []

    for flag in ("is_echo", "is_deleted", "is_unsupported"):
        msg = {**story_shapes["reply"], flag: True}
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT) == []


def test_product_story_mention_shapes_and_url_isolation(story_shapes):
    env = _envelope(_entry(messaging=[_wrap_message(story_shapes["mention_no_text"])]))
    [event] = parse_product(env, ACCOUNT)
    assert event == {
        "id": "story_mention:mid_story_mention",
        "type": "story_mention",
        "contact_id": CONTACT,
        "at": AT_FROM_MS,
        "text": "",
    }
    assert set(event) == {"id", "type", "contact_id", "at", "text"}
    assert "comment_id" not in event
    assert parse(env, ACCOUNT) == []  # legacy still ignores textless messages

    with_text = _envelope(_entry(messaging=[_wrap_message(story_shapes["mention_with_text"])]))
    [event] = parse_product(with_text, ACCOUNT)
    assert event["type"] == "story_mention" and event["text"] == "спасибо за отметку" and "media_id" not in event

    for shape in ("mention_empty_text", "mention_none_text"):
        [event] = parse_product(_envelope(_entry(messaging=[_wrap_message(story_shapes[shape])])), ACCOUNT)
        assert event["type"] == "story_mention" and event["text"] == ""

    assert parse_product(_envelope(_entry(messaging=[
        _wrap_message(story_shapes["mention_non_string_text"]),
    ])), ACCOUNT) == []

    # Every recognized attachment is considered; only one product event is emitted.
    for shape in ("mention_after_other", "mention_two_story_attachments", "mention_singular"):
        events = parse_product(_envelope(_entry(messaging=[_wrap_message(story_shapes[shape])])), ACCOUNT)
        assert len(events) == 1
        assert events[0] == {
            "id": "story_mention:mid_story_mention",
            "type": "story_mention",
            "contact_id": CONTACT,
            "at": AT_FROM_MS,
            "text": "",
        }

    # Only an explicitly present trusted story object contributes a media ID.
    trusted = _envelope(_entry(messaging=[_wrap_message(story_shapes["mention_trusted_story"])]))
    [event] = parse_product(trusted, ACCOUNT)
    assert event["type"] == "story_mention"
    assert event["media_id"] == STORY_ID

    url_only = _envelope(_entry(messaging=[_wrap_message(story_shapes["mention_url_only_story"])]))
    [event] = parse_product(url_only, ACCOUNT)
    assert event["type"] == "story_mention" and "media_id" not in event


def test_product_story_mention_filters_and_non_story_attachment(story_shapes):
    # A non-story attachment is not a story mention; its text remains a DM.
    other = _envelope(_entry(messaging=[_wrap_message(story_shapes["mention_non_story_attachment"])]))
    [event] = parse_product(other, ACCOUNT)
    assert event["type"] == "dm"
    assert event["id"] == "dm:mid_story_mention"
    assert event["text"] == "обычный текст"

    no_mid = _envelope(_entry(messaging=[_wrap_message(_story_mention_message(mid=""))]))
    assert parse_product(no_mid, ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[
        _wrap_message(story_shapes["mention_no_text"], sender=ACCOUNT),
    ])), ACCOUNT) == []
    assert parse_product(_envelope(_entry(messaging=[
        _wrap_message(story_shapes["mention_no_text"], recipient=FOREIGN_ACCOUNT),
    ])), ACCOUNT) == []
    for flag in ("is_echo", "is_deleted", "is_unsupported"):
        msg = {**story_shapes["mention_no_text"], flag: True}
        assert parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT) == []

    for bad in ("", "abc", "1" * 26, "١٢٣", True, 123, None):
        assert parse_product(_envelope(_entry(messaging=[
            _wrap_message(story_shapes["mention_no_text"], sender=bad),
        ])), ACCOUNT) == []
        assert parse_product(_envelope(_entry(messaging=[
            _wrap_message(story_shapes["mention_no_text"], recipient=bad),
        ])), ACCOUNT) == []
        assert parse_product(_envelope(_entry(eid=bad, messaging=[
            _wrap_message(story_shapes["mention_no_text"]),
        ])), ACCOUNT) == []

    malformed_attachments = [
        "not-a-list",
        [{"type": "image", "payload": {"url": STORY_URL}}],
        [{"type": "story_mention", "payload": "not-a-dict"}],
    ]
    for attachments in malformed_attachments:
        msg = {"mid": "mid_shape", "text": "обычный текст", "attachments": attachments}
        events = parse_product(_envelope(_entry(messaging=[_wrap_message(msg)])), ACCOUNT)
        if attachments == [{"type": "story_mention", "payload": "not-a-dict"}]:
            assert [e["type"] for e in events] == ["story_mention"]
            assert events[0]["id"] == "story_mention:mid_shape"
        else:
            assert [e["type"] for e in events] == ["dm"]


def test_product_message_produces_at_most_one_event(story_shapes):
    reply = {**story_shapes["reply"], "mid": "mid_one"}
    mention = {**story_shapes["mention_no_text"], "mid": "mid_two"}
    both = {
        "mid": "mid_three",
        "text": "reply plus mention",
        "reply_to": {"story": {"id": STORY_ID}},
        "attachments": [{"type": "story_mention", "payload": {"url": STORY_URL}}],
    }
    dm = {**story_shapes["mention_non_story_attachment"], "mid": "mid_four"}
    events = parse_product(_envelope(_entry(messaging=[
        _wrap_message(reply),
        _wrap_message(mention),
        _wrap_message(both),
        _wrap_message(dm),
    ])), ACCOUNT)
    assert [e["id"] for e in events] == [
        "story_reply:mid_one",
        "story_mention:mid_two",
        "story_mention:mid_three",
        "dm:mid_four",
    ]
    assert len(events) == 4
    assert events[2]["media_id"] == STORY_ID
    assert events[2]["text"] == "reply plus mention"


# ------------------------------------------------------------------ envelope filtering


@pytest.mark.parametrize("malformed", [
    None, [], "x", {}, {"object": "page", "entry": []},
    {"object": "instagram"},
    {"object": "instagram", "entry": "not-a-list"},
    {"object": "instagram", "entry": [None, "x", 123]},
])
def test_product_and_legacy_ignore_malformed_envelopes(malformed):
    assert parse(malformed, ACCOUNT) == []
    assert parse_product(malformed, ACCOUNT) == []


def test_shared_account_filter_and_mixed_envelope_order():
    env = _envelope(
        _entry(eid=FOREIGN_ACCOUNT, changes=[_comment_change(cid="foreign")],
               messaging=[_message(mid="foreign_dm")]),
        "not-an-entry",
        _entry(
            changes=[_comment_change(cid="c_a"), {"field": "other", "value": {"id": "x"}}],
            messaging=[
                _message(mid="dm_a", text="a"),
                _wrap_message(_ABSENT, postback={"mid": "pb_a", "payload": "p"}),
                _wrap_message(_story_reply_message(mid="story_a")),
                _wrap_message(_story_mention_message(mid="mention_a")),
                _wrap_message({"mid": "own", "text": "own"}, sender=ACCOUNT),
                _wrap_message({"mid": "foreign_recipient", "text": "x"}, recipient=FOREIGN_ACCOUNT),
                _wrap_message({"mid": "echo", "text": "echo", "is_echo": True}),
            ],
        ),
    )
    legacy = parse(env, ACCOUNT)
    assert [type(e).__name__ for e in legacy] == ["Comment", "DirectText", "Postback", "DirectText"]
    assert [e.text if hasattr(e, "text") else e.payload for e in legacy] == ["Хочу гайд", "a", "p", "ответ на историю"]
    product = parse_product(env, ACCOUNT)
    assert [e["id"] for e in product] == [
        "comment:c_a",
        "dm:dm_a",
        "postback:pb_a",
        "story_reply:story_a",
        "story_mention:mention_a",
    ]
    assert [e["type"] for e in product] == ["comment", "dm", "postback", "story_reply", "story_mention"]
    assert [e["contact_id"] for e in product] == [CONTACT] * 5


def test_product_account_bounds_and_foreign_entry_are_excluded():
    for account_id in ("1", "9" * 25):
        env = _envelope(
            _entry(eid=FOREIGN_ACCOUNT, changes=[_comment_change(cid="foreign")]),
            _entry(eid=account_id, changes=[_comment_change(cid="own_entry", sender=CONTACT)]),
        )
        [event] = parse_product(env, account_id)
        assert event["id"] == "comment:own_entry"
        assert event["contact_id"] == CONTACT
    env = _envelope(_entry(eid=ACCOUNT, changes=[_comment_change()]))
    assert parse_product(env, "1") == []
    assert parse_product(env, "9" * 25) == []
    assert parse_product(env, "1" * 26) == []
