"""Focused tests for pure FlowSpec trigger matching."""
import pytest

from dmtrigger.events import parse_product
from dmtrigger.triggers import matches_trigger

ACCOUNT = "90000000000000001"
CONTACT = "70000000000000001"
MEDIA = "media_201"


def _trigger(ttype, match=None):
    trigger = {"id": "tr_1", "type": ttype}
    if match is not None:
        trigger["match"] = match
    return trigger


def _event(etype, **extra):
    event = {"id": f"{etype}:1", "type": etype, "contact_id": CONTACT, "at": 100.0}
    event.update(extra)
    return event


def _all_fields_event(etype):
    return _event(
        etype,
        text="гайд",
        username="synthetic_user",
        media_id=MEDIA,
        comment_id="comment_1",
        payload="go",
        name="order_paid",
        tag="vip",
        field="status",
    )


def _dm(text="привет", **extra):
    return _event("dm", text=text, **extra)


def _comment(text="Хочу гайд", media_id=MEDIA, **extra):
    return _event("comment", text=text, media_id=media_id, comment_id="comment_1", **extra)


# ------------------------------------------------------------------ event/source matrix


@pytest.mark.parametrize(
    ("trigger", "expected_types"),
    [
        (_trigger("comment_keyword", {"whole_word": ["гайд"]}), {"comment"}),
        (_trigger("dm_keyword", {"whole_word": ["гайд"]}), {"dm"}),
        (_trigger("story_reply", {"whole_word": ["гайд"]}), {"story_reply"}),
        (_trigger("story_mention", {}), {"story_mention"}),
        (_trigger("default_reply", {}), {"dm"}),
        (_trigger("postback", {"payload": "go"}), {"postback"}),
        (_trigger("external_event", {"name": "order_paid"}), {"external_event"}),
        (_trigger("tag_added", {"tag": "vip"}), {"tag_added"}),
        (_trigger("field_changed", {"field": "status"}), {"field_changed"}),
    ],
)
def test_trigger_event_type_matrix(trigger, expected_types):
    event_types = [
        "comment", "dm", "postback", "story_reply", "story_mention",
        "external_event", "tag_added", "field_changed",
    ]
    for etype in event_types:
        assert matches_trigger(trigger, _all_fields_event(etype)) is (etype in expected_types)


def test_welcome_only_matches_first_dm():
    trigger = _trigger("welcome", {})
    for etype in ("comment", "postback", "story_reply", "story_mention", "external_event"):
        assert matches_trigger(trigger, _all_fields_event(etype), first_dm=True) is False
    assert matches_trigger(trigger, _all_fields_event("dm"), first_dm=True) is True
    assert matches_trigger(trigger, _all_fields_event("dm"), first_dm=False) is False
    assert matches_trigger(trigger, _all_fields_event("dm")) is False


def test_welcome_applies_text_match_and_exclusions():
    welcome = _trigger("welcome", {"equals": ["привет"]})
    assert matches_trigger(welcome, _dm("ПРИВЕТ"), first_dm=True) is True
    assert matches_trigger(welcome, _dm("пока"), first_dm=True) is False
    assert matches_trigger(welcome, _dm("привет"), first_dm=False) is False

    blocked = _trigger("welcome", {"exclude": ["стоп"]})
    assert matches_trigger(blocked, _dm("стоп"), first_dm=True) is False
    assert matches_trigger(blocked, _dm("привет"), first_dm=True) is True


def test_default_reply_matches_dm_regardless_of_first_dm_flag():
    trigger = _trigger("default_reply", {"contains": ["привет"]})
    assert matches_trigger(trigger, _dm("Привет!")) is True
    assert matches_trigger(trigger, _dm("привет!"), first_dm=True) is True
    assert matches_trigger(trigger, _dm("пока")) is False
    assert matches_trigger(trigger, _event("story_reply", text="привет")) is False
    assert matches_trigger(trigger, _comment("привет")) is False


def test_story_triggers_do_not_alias_each_other_or_dm():
    reply = _trigger("story_reply", {"contains": ["ответ"]})
    mention = _trigger("story_mention", {})
    dm_keyword = _trigger("dm_keyword", {})

    reply_event = _event("story_reply", text="ответ на историю", media_id="story_1")
    mention_event = _event("story_mention", text="")
    dm_event = _dm("ответ")

    assert matches_trigger(reply, reply_event) is True
    assert matches_trigger(reply, mention_event) is False
    assert matches_trigger(reply, dm_event) is False

    assert matches_trigger(mention, mention_event) is True
    assert matches_trigger(mention, reply_event) is False
    assert matches_trigger(mention, dm_event) is False

    assert matches_trigger(dm_keyword, dm_event) is True
    assert matches_trigger(dm_keyword, reply_event) is False
    assert matches_trigger(dm_keyword, mention_event) is False


def test_textless_story_mention_is_valid_and_story_reply_empty_match_passes():
    assert matches_trigger(_trigger("story_mention", {}), _event("story_mention")) is True
    assert matches_trigger(_trigger("story_mention", {"whole_word": ["гайд"]}),
                           _event("story_mention")) is False
    assert matches_trigger(_trigger("story_mention", {"exclude": ["спам"]}),
                           _event("story_mention")) is True
    assert matches_trigger(_trigger("story_reply", {}), _event("story_reply")) is True
    assert matches_trigger(_trigger("story_reply", {"equals": ["ответ"]}),
                           _event("story_reply")) is False


# ------------------------------------------------------------------ normalization


@pytest.mark.parametrize(
    ("match", "text"),
    [
        ({"equals": ["ёлка"]}, "ЕЛКА"),
        ({"equals": ["елка"]}, "ЁЛКА"),
        ({"equals": ["ёлка"]}, "е\u0308лка"),
        ({"equals": ["елка"]}, "е\u0308лка"),
        ({"contains": ["ё"]}, "елка"),
        ({"whole_word": ["Й"]}, "и\u0306"),
        ({"equals": ["Straße"]}, "STRASSE"),
        ({"equals": ["гайд"]}, "ГАЙД"),
        ({"contains": ["ёлка"]}, "моя ЕЛКА"),
    ],
)
def test_text_normalization_nfc_casefold_and_yo_to_ye(match, text):
    assert matches_trigger(_trigger("dm_keyword", match), _dm(text)) is True


def test_normalization_does_not_strip_spaces_or_punctuation():
    trigger = _trigger("dm_keyword", {"equals": ["гайд"]})
    assert matches_trigger(trigger, _dm("гайд")) is True
    assert matches_trigger(trigger, _dm("гайд!")) is False
    assert matches_trigger(trigger, _dm(" гайд ")) is False


# ------------------------------------------------------------------ matching modes and literals


def test_matching_modes_whole_word_contains_equals_starts_with():
    whole = _trigger("dm_keyword", {"whole_word": ["гайд"]})
    assert matches_trigger(whole, _dm("Хочу гайд!")) is True
    assert matches_trigger(whole, _dm("гайд-бот")) is True
    assert matches_trigger(whole, _dm("ГАЙД")) is True
    assert matches_trigger(whole, _dm("супергайд")) is False
    assert matches_trigger(whole, _dm("гайдбот")) is False

    contains = _trigger("dm_keyword", {"contains": ["гайд"]})
    assert matches_trigger(contains, _dm("супергайд")) is True
    assert matches_trigger(contains, _dm("гайдбот")) is True
    assert matches_trigger(contains, _dm("нет тут")) is False

    equals = _trigger("dm_keyword", {"equals": ["гайд"]})
    assert matches_trigger(equals, _dm("ГАЙД")) is True
    assert matches_trigger(equals, _dm("гайд!")) is False
    assert matches_trigger(equals, _dm("хочу гайд")) is False

    starts = _trigger("dm_keyword", {"starts_with": ["прив"]})
    assert matches_trigger(starts, _dm("Привет мир")) is True
    assert matches_trigger(starts, _dm("мир привет")) is False


def test_any_positive_item_across_all_four_modes():
    trigger = _trigger("dm_keyword", {
        "whole_word": ["гайд"],
        "contains": ["промокод"],
        "equals": ["старт"],
        "starts_with": ["прив"],
    })
    for text in ("хочу гайд", "твой промокод тут", "старт", "привет"):
        assert matches_trigger(trigger, _dm(text)) is True
    assert matches_trigger(trigger, _dm("хочу промо")) is False
    assert matches_trigger(trigger, _dm("")) is False


def test_absent_or_empty_positive_lists_pass_text():
    for match in (
        {},
        {"whole_word": []},
        {"contains": []},
        {"equals": []},
        {"starts_with": []},
        {"whole_word": [], "contains": [], "equals": [], "starts_with": []},
    ):
        trigger = _trigger("dm_keyword", match)
        assert matches_trigger(trigger, _dm("любой текст")) is True
        assert matches_trigger(trigger, _dm("")) is True
        assert matches_trigger(trigger, _event("dm")) is True


@pytest.mark.parametrize("key", ["whole_word", "contains", "equals", "starts_with"])
def test_blank_positive_items_never_match(key):
    trigger = _trigger("dm_keyword", {key: [""]})
    assert matches_trigger(trigger, _dm("любой текст")) is False
    assert matches_trigger(trigger, _dm("")) is False
    blank = _trigger("dm_keyword", {key: ["   ", "\t"]})
    assert matches_trigger(blank, _dm("любой текст")) is False


def test_blank_positive_items_are_ignored_when_a_real_item_matches():
    trigger = _trigger("dm_keyword", {"equals": ["", "ок"], "whole_word": ["  "]})
    assert matches_trigger(trigger, _dm("ок")) is True
    assert matches_trigger(trigger, _dm("нет")) is False
    assert matches_trigger(trigger, _dm("")) is False
    only_blanks = _trigger("dm_keyword", {"equals": [""], "contains": ["  "]})
    assert matches_trigger(only_blanks, _dm("что угодно")) is False


@pytest.mark.parametrize(
    ("match", "text", "expected"),
    [
        ({"whole_word": ["c++"]}, "I love c++ today", True),
        ({"whole_word": ["c++"]}, "I love c+ today", False),
        ({"whole_word": ["c++"]}, "xc++", False),
        ({"whole_word": ["c++"]}, "c++x", False),
        ({"whole_word": ["a.b"]}, "a.b", True),
        ({"whole_word": ["a.b"]}, "axb", False),
        ({"whole_word": ["a.b"]}, "xa.b", False),
        ({"whole_word": ["[гайд]"]}, "foo [гайд] bar", True),
        ({"whole_word": ["[гайд]"]}, "foo гайд bar", False),
        ({"whole_word": ["a|b"]}, "a|b", True),
        ({"whole_word": ["a|b"]}, "a", False),
        ({"whole_word": [".*"]}, "123 .* 456", True),
        ({"whole_word": [".*"]}, "123 456", False),
        ({"contains": ["a.b"]}, "xxa.byy", True),
        ({"contains": ["a.b"]}, "xxaxbyy", False),
        ({"contains": [".*"]}, "abc", False),
        ({"contains": [".*"]}, "x.*y", True),
        ({"equals": ["[x]"]}, "[x]", True),
        ({"equals": ["[x]"]}, "x", False),
        ({"starts_with": ["a+"]}, "a+b", True),
        ({"starts_with": ["a+"]}, "aa", False),
        ({"whole_word": ["(?:x)"]}, "foo (?:x) bar", True),
        ({"whole_word": ["(?:x)"]}, "foo x bar", False),
    ],
)
def test_literal_regex_characters_in_positive_modes(match, text, expected):
    assert matches_trigger(_trigger("dm_keyword", match), _dm(text)) is expected


# ------------------------------------------------------------------ exclusions


def test_whole_word_exclude_is_not_substring():
    trigger = _trigger("dm_keyword", {"contains": ["гайд"], "exclude": ["спам"]})
    assert matches_trigger(trigger, _dm("гайд без спама")) is True
    assert matches_trigger(trigger, _dm("гайд спам")) is False
    assert matches_trigger(trigger, _dm("гайд СПАМ!")) is False
    assert matches_trigger(trigger, _dm("гайд спамер")) is True


def test_not_contains_uses_literal_normalized_substring():
    trigger = _trigger("dm_keyword", {"contains": ["гайд"], "not_contains": ["спам"]})
    assert matches_trigger(trigger, _dm("гайд спамер")) is False
    assert matches_trigger(trigger, _dm("гайд ок")) is True

    literal = _trigger("dm_keyword", {"contains": ["гайд"], "not_contains": ["a.b"]})
    assert matches_trigger(literal, _dm("гайд xxa.byy")) is False
    assert matches_trigger(literal, _dm("гайд xxaxbyy")) is True


def test_blank_exclusions_do_not_suppress():
    for match in (
        {"contains": ["гайд"], "exclude": [""]},
        {"contains": ["гайд"], "exclude": ["", "   ", "\t"]},
        {"contains": ["гайд"], "not_contains": [""]},
        {"contains": ["гайд"], "not_contains": ["  ", "\t"]},
        {"exclude": [""], "not_contains": ["   "]},
    ):
        assert matches_trigger(_trigger("dm_keyword", match), _dm("гайд тут")) is True


def test_exclusions_apply_without_positive_lists_and_after_normalization():
    excluded = _trigger("dm_keyword", {"exclude": ["спам"]})
    assert matches_trigger(excluded, _dm("спам")) is False
    assert matches_trigger(excluded, _dm("гайд")) is True

    not_contains = _trigger("dm_keyword", {"not_contains": ["реклама"]})
    assert matches_trigger(not_contains, _dm("тут реклама")) is False
    assert matches_trigger(not_contains, _dm("гайд")) is True

    yo_exclude = _trigger("dm_keyword", {"exclude": ["ЁЛКА"]})
    assert matches_trigger(yo_exclude, _dm("елка")) is False
    yo_not_contains = _trigger("dm_keyword", {"not_contains": ["ЁЛКА"]})
    assert matches_trigger(yo_not_contains, _dm("елка")) is False


def test_literal_regex_characters_in_exclusions():
    exclude = _trigger("dm_keyword", {"exclude": ["c++"]})
    assert matches_trigger(exclude, _dm("love c++ spam")) is False
    assert matches_trigger(exclude, _dm("love c+ spam")) is True
    assert matches_trigger(exclude, _dm("xc++")) is True

    not_contains = _trigger("dm_keyword", {"not_contains": ["a.b"]})
    assert matches_trigger(not_contains, _dm("xx a.b yy")) is False
    assert matches_trigger(not_contains, _dm("xx axb yy")) is True


def test_positive_and_both_exclusion_kinds_work_together():
    trigger = _trigger("dm_keyword", {
        "whole_word": ["гайд"],
        "exclude": ["спам"],
        "not_contains": ["реклама"],
    })
    assert matches_trigger(trigger, _dm("дай гайд")) is True
    assert matches_trigger(trigger, _dm("гайд спам")) is False
    assert matches_trigger(trigger, _dm("гайд и реклама")) is False


# ------------------------------------------------------------------ comment media filters


def test_comment_media_ids_filter():
    trigger = _trigger("comment_keyword", {"media_ids": ["media_1", "media_2"], "whole_word": ["гайд"]})
    assert matches_trigger(trigger, _comment("гайд", media_id="media_1")) is True
    assert matches_trigger(trigger, _comment("гайд", media_id="media_2")) is True
    assert matches_trigger(trigger, _comment("гайд", media_id="media_3")) is False
    assert matches_trigger(trigger, _event("comment", text="гайд")) is False
    assert matches_trigger(trigger, _comment("гайд", media_id=123)) is False


def test_comment_media_ids_absent_or_empty_means_no_media_filter():
    for match in (
        {"whole_word": ["гайд"]},
        {"whole_word": ["гайд"], "media_ids": []},
    ):
        trigger = _trigger("comment_keyword", match)
        assert matches_trigger(trigger, _comment("гайд", media_id="anything")) is True
        assert matches_trigger(trigger, _comment("гайд", media_id=None)) is True
        assert matches_trigger(trigger, _event("comment", text="гайд")) is True


def test_comment_media_ids_are_exact_and_blank_items_never_match():
    exact = _trigger("comment_keyword", {"media_ids": ["Media_1"]})
    assert matches_trigger(exact, _comment("x", media_id="Media_1")) is True
    assert matches_trigger(exact, _comment("x", media_id="media_1")) is False

    blanks = _trigger("comment_keyword", {"media_ids": ["", "   "]})
    assert matches_trigger(blanks, _comment("x", media_id="media_1")) is False
    assert matches_trigger(blanks, _comment("x", media_id="")) is False

    mixed = _trigger("comment_keyword", {"media_ids": ["", "media_1"]})
    assert matches_trigger(mixed, _comment("x", media_id="media_1")) is True
    assert matches_trigger(mixed, _comment("x", media_id="media_3")) is False


def test_comment_media_filter_interacts_with_text_and_exclusions():
    trigger = _trigger("comment_keyword", {
        "whole_word": ["гайд"],
        "media_ids": ["media_1"],
        "exclude": ["спам"],
    })
    assert matches_trigger(trigger, _comment("дай гайд", media_id="media_1")) is True
    assert matches_trigger(trigger, _comment("дай гайд", media_id="media_2")) is False
    assert matches_trigger(trigger, _comment("просто текст", media_id="media_1")) is False
    assert matches_trigger(trigger, _comment("гайд спам", media_id="media_1")) is False


# ------------------------------------------------------------------ missing / malformed text


@pytest.mark.parametrize("bad_text", [None, 123, 1.5, True, ["x"], {"x": "y"}])
def test_missing_or_non_string_text_behaves_as_empty_for_valid_event_types(bad_text):
    event = _dm("")
    event["text"] = bad_text
    assert matches_trigger(_trigger("dm_keyword", {}), event) is True
    assert matches_trigger(_trigger("dm_keyword", {"equals": [""]}), event) is False
    assert matches_trigger(_trigger("dm_keyword", {"equals": ["x"]}), event) is False
    assert matches_trigger(_trigger("dm_keyword", {"contains": ["x"]}), event) is False
    assert matches_trigger(_trigger("dm_keyword", {"exclude": ["x"]}), event) is True
    assert matches_trigger(_trigger("dm_keyword", {"not_contains": ["x"]}), event) is True

    comment = _comment("")
    comment["text"] = bad_text
    assert matches_trigger(_trigger("comment_keyword", {}), comment) is True
    assert matches_trigger(_trigger("comment_keyword", {"contains": ["x"]}), comment) is False

    mention = _event("story_mention", text=bad_text)
    assert matches_trigger(_trigger("story_mention", {}), mention) is True
    assert matches_trigger(_trigger("story_mention", {"contains": ["x"]}), mention) is False


def test_missing_text_is_empty_only_for_matching_event_types():
    no_text_dm = _event("dm")
    no_text_comment = _event("comment")
    assert matches_trigger(_trigger("dm_keyword", {}), no_text_dm) is True
    assert matches_trigger(_trigger("dm_keyword", {}), no_text_comment) is False
    assert matches_trigger(_trigger("comment_keyword", {}), no_text_comment) is True
    assert matches_trigger(_trigger("comment_keyword", {}), no_text_dm) is False
    assert matches_trigger(_trigger("story_mention", {}), _event("story_mention")) is True


# ------------------------------------------------------------------ postback behavior


def test_postback_requires_exact_noninternal_payload():
    trigger = _trigger("postback", {"payload": "Get_Guide"})
    assert matches_trigger(trigger, _event("postback", payload="Get_Guide")) is True
    assert matches_trigger(trigger, _event("postback", payload="get_guide")) is False
    assert matches_trigger(trigger, _event("postback", payload="Get_Guide2")) is False
    assert matches_trigger(trigger, _event("postback", payload=" Get_Guide")) is False
    assert matches_trigger(trigger, _event("postback", payload="Get_Guide ")) is False
    assert matches_trigger(trigger, _event("postback")) is False
    assert matches_trigger(trigger, _event("postback", payload=123)) is False
    assert matches_trigger(trigger, _event("dm", payload="Get_Guide", text="Get_Guide")) is False

    for payload in ("", "   ", None, 123):
        assert matches_trigger(_trigger("postback", {"payload": payload}),
                               _event("postback", payload=payload)) is False
    assert matches_trigger(_trigger("postback", {}), _event("postback", payload="go")) is False
    assert matches_trigger(_trigger("postback"), _event("postback", payload="go")) is False


@pytest.mark.parametrize(
    ("configured", "actual", "expected"),
    [
        ("dmtrigger:legacy", "dmtrigger:legacy", False),
        ("dmtrigger2:1:node:nonce", "dmtrigger2:1:node:nonce", False),
        ("legacy", "dmtrigger:legacy", False),
        ("1:node:nonce", "dmtrigger2:1:node:nonce", False),
        ("dmtrigger:legacy", "legacy", False),
        ("dmtrigger2:1:node", "1:node", False),
        ("dmtrigger2", "dmtrigger2", True),
        ("dmtrigger_alt", "dmtrigger_alt", True),
        ("open_menu", "open_menu", True),
    ],
)
def test_postback_reserved_internal_namespaces_never_match(configured, actual, expected):
    trigger = _trigger("postback", {"payload": configured})
    assert matches_trigger(trigger, _event("postback", payload=actual)) is expected


# ------------------------------------------------------------------ application events


@pytest.mark.parametrize(
    ("ttype", "key", "configured", "actual", "expected"),
    [
        ("external_event", "name", "Order_Paid", "Order_Paid", True),
        ("external_event", "name", "Order_Paid", "order_paid", False),
        ("external_event", "name", "Order_Paid", "Order_Paid!", False),
        ("external_event", "name", "Ёлка", "елка", False),
        ("external_event", "name", "café", "cafe\u0301", False),
        ("tag_added", "tag", "VIP", "VIP", True),
        ("tag_added", "tag", "VIP", "vip", False),
        ("tag_added", "tag", "VIP", "VIP ", False),
        ("field_changed", "field", "Статус", "Статус", True),
        ("field_changed", "field", "Статус", "статус", False),
        ("field_changed", "field", "status", "status", True),
        ("field_changed", "field", "status", "Status", False),
    ],
)
def test_application_events_match_exactly_case_sensitively(ttype, key, configured, actual, expected):
    trigger = _trigger(ttype, {key: configured})
    event = _event(ttype, **{key: actual})
    assert matches_trigger(trigger, event) is expected


def test_application_events_reject_missing_blank_or_wrong_typed_fields():
    for ttype, key in (
        ("external_event", "name"),
        ("tag_added", "tag"),
        ("field_changed", "field"),
    ):
        assert matches_trigger(_trigger(ttype, {}), _event(ttype, **{key: "x"})) is False
        assert matches_trigger(_trigger(ttype, {key: ""}), _event(ttype, **{key: ""})) is False
        assert matches_trigger(_trigger(ttype, {key: "   "}), _event(ttype, **{key: "   "})) is False
        assert matches_trigger(_trigger(ttype, {key: "x"}), _event(ttype)) is False
        assert matches_trigger(_trigger(ttype, {key: "x"}), _event(ttype, **{key: 123})) is False
        assert matches_trigger(_trigger(ttype, {key: 123}), _event(ttype, **{key: "123"})) is False
        assert matches_trigger(_trigger(ttype, None), _event(ttype, **{key: "x"})) is False


def test_external_event_cannot_impersonate_meta_event_types():
    external = _event(
        "external_event",
        text="гайд",
        media_id=MEDIA,
        payload="go",
        name="order_paid",
        tag="vip",
        field="status",
    )
    meta_triggers = [
        _trigger("comment_keyword", {}),
        _trigger("dm_keyword", {}),
        _trigger("story_reply", {}),
        _trigger("story_mention", {}),
        _trigger("welcome", {}),
        _trigger("default_reply", {}),
        _trigger("postback", {"payload": "go"}),
    ]
    for trigger in meta_triggers:
        assert matches_trigger(trigger, external, first_dm=True) is False
    assert matches_trigger(_trigger("external_event", {"name": "order_paid"}), external) is True

    comment = _comment("гайд", payload="go", name="order_paid", tag="vip", field="status")
    assert matches_trigger(_trigger("external_event", {"name": "order_paid"}), comment) is False
    assert matches_trigger(_trigger("tag_added", {"tag": "vip"}), comment) is False
    assert matches_trigger(_trigger("field_changed", {"field": "status"}), comment) is False


# ------------------------------------------------------------------ history fields, malformed inputs


def test_history_dependent_fields_do_not_affect_pure_matching():
    comment = _trigger("comment_keyword", {
        "whole_word": ["гайд"],
        "first_comment_per_user_per_post": True,
        "cooldown_s": 600,
    })
    assert matches_trigger(comment, _comment("гайд")) is True
    assert matches_trigger(comment, _comment("нет")) is False

    dm = _trigger("dm_keyword", {"whole_word": ["гайд"], "cooldown_s": 600})
    assert matches_trigger(dm, _dm("гайд")) is True

    history_only = _trigger("dm_keyword", {"first_comment_per_user_per_post": True})
    assert matches_trigger(history_only, _dm("любой текст")) is True


def test_malformed_trigger_or_event_returns_false():
    event = _dm("привет")
    for trigger in (
        None, [], "x", {}, {"id": "tr"},
        {"type": 123},
        {"type": "unknown_trigger"},
        {"type": "comment_keyword_extra"},
    ):
        assert matches_trigger(trigger, event) is False

    trigger = _trigger("dm_keyword", {})
    for bad_event in (
        None, [], "x", {}, {"type": 123}, {"type": "unknown_event"},
        {"id": "e1", "type": "dm_typo", "text": "привет"},
    ):
        assert matches_trigger(trigger, bad_event) is False


def test_text_triggers_may_omit_match_object():
    assert matches_trigger(_trigger("dm_keyword"), _dm("любой текст")) is True
    assert matches_trigger(_trigger("comment_keyword"), _comment("любой текст")) is True
    assert matches_trigger(_trigger("story_mention"), _event("story_mention", text="")) is True
    assert matches_trigger(_trigger("postback"), _event("postback", payload="go")) is False
    assert matches_trigger(_trigger("external_event"), _event("external_event", name="x")) is False


# ------------------------------------------------------------------ parse_product integration


def test_matches_triggers_on_normalized_product_events():
    envelope = {
        "object": "instagram",
        "entry": [{
            "id": ACCOUNT,
            "time": 100.0,
            "changes": [{
                "field": "comments",
                "value": {
                    "id": "comment_1",
                    "from": {"id": CONTACT, "username": "synthetic_user"},
                    "media": {"id": MEDIA},
                    "text": "Хочу ГАЙД!",
                },
            }],
            "messaging": [
                {
                    "sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": 100500,
                    "message": {"mid": "mid_dm", "text": "Привет"},
                },
                {
                    "sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": 100600,
                    "message": {"mid": "mid_reply", "text": "ответ на историю",
                                "reply_to": {"story": {"id": "story_1"}}},
                },
                {
                    "sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": 100700,
                    "message": {"mid": "mid_mention", "attachments": [
                        {"type": "story_mention", "payload": {"url": "https://cdn.example/story"}},
                    ]},
                },
                {
                    "sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": 100800,
                    "postback": {"mid": "mid_internal", "payload": "dmtrigger2:1:node:nonce"},
                },
                {
                    "sender": {"id": CONTACT}, "recipient": {"id": ACCOUNT}, "timestamp": 100900,
                    "postback": {"payload": "open_menu"},
                },
            ],
        }],
    }
    events = parse_product(envelope, ACCOUNT)
    assert [e["type"] for e in events] == [
        "comment", "dm", "story_reply", "story_mention", "postback", "postback",
    ]
    comment, dm, reply, mention, internal_postback, menu_postback = events

    assert matches_trigger(
        _trigger("comment_keyword", {"whole_word": ["гайд"], "media_ids": [MEDIA]}),
        comment,
    ) is True
    assert matches_trigger(_trigger("dm_keyword", {"equals": ["привет"]}), dm) is True
    assert matches_trigger(_trigger("welcome", {}), dm, first_dm=True) is True
    assert matches_trigger(_trigger("story_reply", {"contains": ["историю"]}), reply) is True
    assert matches_trigger(_trigger("story_mention", {}), mention) is True
    assert matches_trigger(_trigger("postback", {"payload": "dmtrigger2:1:node:nonce"}),
                           internal_postback) is False
    assert matches_trigger(_trigger("postback", {"payload": "open_menu"}), menu_postback) is True
