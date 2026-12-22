from __future__ import annotations

import math
import sqlite3

import pytest

from dmtrigger.contact_attributes import (
    delete_field,
    delete_tag,
    save_field,
    save_tag,
    set_field,
    set_tag,
)
from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    get_contact,
    set_consent,
)
from dmtrigger.segments import (
    delete_segment,
    get_segment,
    list_contacts,
    list_segments,
    matching_contact_ids,
    save_segment,
    validate_filters,
)
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "segments.db")
    yield s
    s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def seed_audience(store: Store) -> None:
    for key in ("vip", "beta", "gamma"):
        save_tag(store, key, key.title(), create=True)
    save_field(store, "tier", "Tier", "enum", ["gold", "silver"], create=True)
    save_field(store, "score", "Score", "number", None, create=True)
    save_field(store, "note", "Note", "text", None, create=True)
    save_field(store, "active", "Active", "bool", None, create=True)
    save_field(store, "born", "Born", "date", None, create=True)

    create_contact(
        store,
        "10",
        {"username": "Straße_User", "first_name": "Ёлка", "email": "Foo@Example.com", "optin": "in"},
        now=1.0,
    )
    create_contact(
        store,
        "100",
        {"username": "bob%_x", "first_name": "Bob", "email": "bob@example.com", "optin": "out"},
        now=1.0,
    )
    create_contact(
        store,
        "2",
        {"username": "carol", "first_name": "Carol", "email": "carol@example.com"},
        now=1.0,
    )
    create_contact(
        store,
        "20",
        {"username": "dave", "email": "DAVE@Test.cn", "optin": "in"},
        now=1.0,
    )
    create_contact(
        store,
        "3",
        {"username": "tomb", "first_name": "Tomb", "email": "tomb@example.com", "optin": "in"},
        now=1.0,
    )

    with store.tx() as c:
        set_tag(c, "10", "vip", present=True, now=2.0)
        set_tag(c, "10", "beta", present=True, now=2.0)
        set_tag(c, "100", "vip", present=True, now=2.0)
        set_tag(c, "2", "beta", present=True, now=2.0)
        set_tag(c, "20", "beta", present=True, now=2.0)
        set_tag(c, "20", "gamma", present=True, now=2.0)
        set_tag(c, "3", "vip", present=True, now=2.0)
        set_tag(c, "3", "beta", present=True, now=2.0)

        set_field(c, "10", "tier", "gold", now=2.0)
        set_field(c, "10", "score", 1, now=2.0)
        set_field(c, "10", "note", "Hello", now=2.0)
        set_field(c, "10", "active", True, now=2.0)
        set_field(c, "10", "born", "2024-02-29", now=2.0)

        set_field(c, "100", "tier", "silver", now=2.0)
        set_field(c, "100", "score", 1.0, now=2.0)
        set_field(c, "100", "note", "hello", now=2.0)
        set_field(c, "100", "active", False, now=2.0)

        set_field(c, "2", "tier", "gold", now=2.0)
        set_field(c, "2", "score", 2.5, now=2.0)
        set_field(c, "2", "note", "world", now=2.0)
        set_field(c, "2", "active", True, now=2.0)
        set_field(c, "2", "born", "2024-03-01", now=2.0)

        set_field(c, "20", "tier", "silver", now=2.0)
        set_field(c, "20", "score", 2, now=2.0)
        set_field(c, "20", "note", "Hello world", now=2.0)
        set_field(c, "20", "active", False, now=2.0)

        set_field(c, "3", "tier", "gold", now=2.0)
        set_field(c, "3", "score", 1, now=2.0)
        set_field(c, "3", "note", "Hello", now=2.0)
        set_field(c, "3", "active", True, now=2.0)

    delete_contact(store, "3", now=3.0)


@pytest.fixture
def audience(store):
    seed_audience(store)
    return store


# --------------------------------------------------------------------------- validation

def test_validate_filters_empty_and_all_clauses():
    assert validate_filters({}) == {}
    raw = {
        "q": "  Ä%_  ",
        "tags": ["beta", "vip", "beta"],
        "optin": "unknown",
        "fields": {"note": "Hello", "active": True, "score": 1.5, "n": 7},
    }
    clean = validate_filters(raw)
    assert clean == {
        "q": "  Ä%_  ",
        "tags": ["beta", "vip"],
        "optin": "unknown",
        "fields": {"note": "Hello", "active": True, "score": 1.5, "n": 7},
    }
    assert raw["tags"] == ["beta", "vip", "beta"]
    # Empty q, tags and fields remain valid no-op clauses.
    assert validate_filters({"q": "", "tags": [], "fields": {}}) == {
        "q": "", "tags": [], "fields": {},
    }


@pytest.mark.parametrize("raw", [None, [], "x", 1, True, 1.5, b"{}", ("q",)])
def test_validate_filters_rejects_non_objects(raw):
    assert err_code(validate_filters, raw) == "invalid_contact"


@pytest.mark.parametrize("raw", [
    {"unknown": 1}, {"q": "a", "tag": ["vip"]}, {"q": "a", "optin": "in", "extra": None},
    {1: "a"},
])
def test_validate_filters_rejects_unknown_or_nonstring_keys(raw):
    assert err_code(validate_filters, raw) == "invalid_contact"


@pytest.mark.parametrize("q", [None, 1, True, 1.5, b"a", ["a"], {}])
def test_validate_filters_rejects_nonstring_q(q):
    assert err_code(validate_filters, {"q": q}) == "invalid_contact"


def test_validate_filters_q_length_and_unicode():
    assert validate_filters({"q": "x" * 120})["q"] == "x" * 120
    assert validate_filters({"q": "я" * 120})["q"] == "я" * 120
    assert err_code(validate_filters, {"q": "x" * 121}) == "invalid_contact"
    assert err_code(validate_filters, {"q": "bad\ud800"}) == "invalid_contact"


@pytest.mark.parametrize("tags", [
    None, "vip", {}, ("vip",), [None], [1], [True], [b"vip"], [["vip"]],
    ["vip", "bad key"], ["vip", "-bad"], ["vip", "a" * 41], ["a\nb"],
])
def test_validate_filters_rejects_invalid_tags_shape(tags):
    assert err_code(validate_filters, {"tags": tags}) == "invalid_contact"


def test_validate_filters_tags_unique_cap_and_dedupe():
    twenty = [f"tag{i}" for i in range(20)]
    assert validate_filters({"tags": twenty})["tags"] == twenty
    assert validate_filters({"tags": twenty + twenty[:5]})["tags"] == twenty
    assert err_code(validate_filters, {"tags": twenty + ["tag20"]}) == "invalid_contact"


@pytest.mark.parametrize("optin", [None, "", "IN", "In", "yes", "all", 1, True, ["in"]])
def test_validate_filters_rejects_invalid_optin(optin):
    assert err_code(validate_filters, {"optin": optin}) == "invalid_contact"


@pytest.mark.parametrize("optin", ["in", "out", "unknown"])
def test_validate_filters_accepts_optin_values(optin):
    assert validate_filters({"optin": optin}) == {"optin": optin}


@pytest.mark.parametrize("fields", [
    None, [], "x", 1, True, [("note", "x")],
])
def test_validate_filters_rejects_nonobject_fields(fields):
    assert err_code(validate_filters, {"fields": fields}) == "invalid_contact"


@pytest.mark.parametrize("fields", [
    {"bad key": "x"}, {"-bad": "x"}, {"a" * 41: "x"}, {"note": None},
    {"note": []}, {"note": {}}, {"note": {"nested": 1}}, {"note": [1, 2]},
    {"score": math.inf}, {"score": -math.inf}, {"score": math.nan},
    {"note": "x" * 4097}, {"note": "bad\ud800"},
])
def test_validate_filters_rejects_invalid_field_keys_and_values(fields):
    assert err_code(validate_filters, {"fields": fields}) == "invalid_contact"


def test_validate_filters_fields_cap_and_scalar_types():
    twenty = {f"f{i}": i for i in range(20)}
    assert validate_filters({"fields": twenty})["fields"] == twenty
    twenty_one = {f"f{i}": i for i in range(21)}
    assert err_code(validate_filters, {"fields": twenty_one}) == "invalid_contact"
    clean = validate_filters({
        "fields": {
            "text": "", "max": "x" * 4096, "yes": True, "no": False,
            "int": 1, "float": 1.0, "negzero": -0.0, "huge": 10 ** 40,
        }
    })
    assert clean["fields"]["yes"] is True
    assert clean["fields"]["no"] is False
    assert clean["fields"]["int"] == 1 and type(clean["fields"]["int"]) is int
    assert clean["fields"]["float"] == 1.0 and type(clean["fields"]["float"]) is float
    assert clean["fields"]["huge"] == 10 ** 40
    assert err_code(validate_filters, {"fields": {"n": 10 ** 5000}}) == "invalid_contact"


# --------------------------------------------------------------------------- segment registry

@pytest.mark.parametrize("key", [
    "", " ", " a", "-a", "_a", "a b", "a.b", "a/b", "ключ", "é", "a" * 41,
    None, 1, True, b"a", ["a"],
])
def test_save_segment_key_follows_flowspec_identifier(store, key):
    assert err_code(save_segment, store, key, "Name", {}, create=True) == "invalid_contact"
    assert list_segments(store, limit=50, offset=0) == []


@pytest.mark.parametrize("key", ["a", "Z", "0", "9", "a_b", "a-b", "a" * 40, "9" * 40])
def test_save_segment_accepts_valid_keys(store, key):
    assert save_segment(store, key, "Name", {}, create=True) == {
        "key": key, "name": "Name", "filters": {},
    }


@pytest.mark.parametrize("name", [
    "", " ", "\t\n", "   \u00a0", "a" * 121, "bad\nname", "bad\x00", "bad\tname",
    "bad\u202e", None, 1, True, b"x", ["x"],
])
def test_save_segment_rejects_invalid_name(store, name):
    assert err_code(save_segment, store, "seg", name, {}, create=True) == "invalid_contact"
    assert list_segments(store, limit=50, offset=0) == []


def test_save_segment_rejects_invalid_filters_before_writing(store):
    assert err_code(save_segment, store, "seg", "Name", {"bad": 1}, create=True) == "invalid_contact"
    assert err_code(
        save_segment, store, "seg", "Name", {"fields": {"x": None}}, create=True
    ) == "invalid_contact"
    assert list_segments(store, limit=50, offset=0) == []
    save_segment(store, "seg", "Name", {"optin": "in"}, create=True)
    assert err_code(save_segment, store, "seg", "Other", "not a dict", create=False) == "invalid_contact"
    assert get_segment(store, "seg") == {"key": "seg", "name": "Name", "filters": {"optin": "in"}}


def test_segment_lifecycle_roundtrip_order_and_update(store):
    assert list_segments(store, limit=50, offset=0) == []
    assert get_segment(store, "absent") is None
    assert delete_segment(store, "absent") is False

    filters = {
        "q": "Hello",
        "tags": ["vip", "vip", "beta"],
        "optin": "in",
        "fields": {"score": 1, "flag": True, "note": "Привет"},
    }
    created = save_segment(store, "zeta", "Zeta", filters, create=True)
    assert created == {
        "key": "zeta",
        "name": "Zeta",
        "filters": {
            "q": "Hello", "tags": ["vip", "beta"], "optin": "in",
            "fields": {"score": 1, "flag": True, "note": "Привет"},
        },
    }
    assert get_segment(store, "zeta") == created
    # Returned filters are decoded copies, not shared mutable state.
    created["filters"]["tags"].append("gamma")
    assert get_segment(store, "zeta")["filters"]["tags"] == ["vip", "beta"]

    save_segment(store, "alpha", "Alpha", {"optin": "unknown"}, create=True)
    save_segment(store, "middle", "Middle", {}, create=True)
    assert list_segments(store, limit=50, offset=0) == [
        {"key": "alpha", "name": "Alpha", "filters": {"optin": "unknown"}},
        {"key": "middle", "name": "Middle", "filters": {}},
        get_segment(store, "zeta"),
    ]
    assert [s["key"] for s in list_segments(store, limit=2, offset=0)] == ["alpha", "middle"]
    assert [s["key"] for s in list_segments(store, limit=2, offset=2)] == ["zeta"]
    assert list_segments(store, limit=2, offset=99) == []

    assert err_code(save_segment, store, "zeta", "Other", {}, create=True) == "conflict"
    assert get_segment(store, "zeta")["name"] == "Zeta"
    assert err_code(save_segment, store, "missing", "Name", {}, create=False) == "not_found"

    updated = save_segment(store, "zeta", "Zeta 2", {"tags": ["gamma"], "optin": "out"}, create=False)
    assert updated == {"key": "zeta", "name": "Zeta 2", "filters": {"tags": ["gamma"], "optin": "out"}}
    assert get_segment(store, "zeta") == updated
    assert save_segment(store, "zeta", "Zeta 2", {"tags": ["gamma"], "optin": "out"}, create=False) == updated

    assert delete_segment(store, "zeta") is True
    assert delete_segment(store, "zeta") is False
    assert get_segment(store, "zeta") is None


def test_get_segment_validates_key_and_persistence(tmp_path):
    path = tmp_path / "persist.db"
    s = Store(path)
    try:
        assert err_code(get_segment, s, "bad key") == "invalid_contact"
        assert err_code(delete_segment, s, "bad key") == "invalid_contact"
        assert err_code(list_contacts, s, segment="bad key") == "invalid_contact"
        save_segment(s, "saved", "Saved", {"fields": {"n": 1.0}}, create=True)
    finally:
        s.close()
    reopened = Store(path)
    try:
        assert get_segment(reopened, "saved") == {
            "key": "saved", "name": "Saved", "filters": {"fields": {"n": 1.0}},
        }
    finally:
        reopened.close()


@pytest.mark.parametrize("limit,offset", [
    (0, 0), (-1, 0), (201, 0), (True, 0), (False, 0), ("5", 0), (5.0, 0), (None, 0),
    (5, -1), (5, True), (5, False), (5, "0"), (5, 1.0), (5, None), (5, MAX_OFFSET + 1),
])
def test_registry_and_contacts_page_bounds(store, limit, offset):
    assert err_code(list_segments, store, limit=limit, offset=offset) == "invalid_contact"
    assert err_code(list_contacts, store, limit=limit, offset=offset) == "invalid_contact"


def test_page_boundaries_accept_max(store):
    save_segment(store, "one", "One", {}, create=True)
    assert len(list_segments(store, limit=1, offset=0)) == 1
    assert list_segments(store, limit=200, offset=MAX_OFFSET) == []
    assert list_contacts(store, limit=1, offset=0) == []
    assert list_contacts(store, limit=200, offset=MAX_OFFSET) == []


# --------------------------------------------------------------------------- q filter

def test_q_searches_all_profile_fields_casefolded(audience):
    assert [c["id"] for c in list_contacts(audience, filters={"q": "STRASSE"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "straße"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "ёлка"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "ЁЛКА"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "foo@example"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "FOO@EXAMPLE"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "EXAMPLE.COM"})] == [
        "10", "100", "2",
    ]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "DAVE@test"})] == ["20"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "100"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "00"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "tomb"})] == []
    assert [c["id"] for c in list_contacts(audience, filters={"q": "%"})] == ["100"]


def test_q_is_literal_not_like_pattern(audience):
    assert [c["id"] for c in list_contacts(audience, filters={"q": "_"})] == ["10", "100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "b%"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "%_"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "bob%x"})] == []
    assert [c["id"] for c in list_contacts(audience, filters={"q": "\\"})] == []
    assert [c["id"] for c in list_contacts(audience, filters={"q": "' OR 1=1 --"})] == []


def test_empty_q_does_not_filter(audience):
    assert [c["id"] for c in list_contacts(audience, filters={"q": ""})] == [
        "10", "100", "2", "20",
    ]
    assert matching_contact_ids(audience._con, {"q": ""}) == ["10", "100", "2", "20"]


# --------------------------------------------------------------------------- tags / optin

def test_tags_require_all_unique_supplied_and_exclude_tombstones(audience):
    assert [c["id"] for c in list_contacts(audience, filters={"tags": ["vip"]})] == ["10", "100"]
    assert [c["id"] for c in list_contacts(audience, filters={"tags": ["vip", "beta"]})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"tags": ["vip", "vip"]})] == ["10", "100"]
    assert [c["id"] for c in list_contacts(audience, filters={"tags": ["beta", "gamma"]})] == ["20"]
    assert list_contacts(audience, filters={"tags": ["missing"]}) == []
    assert list_contacts(audience, filters={"tags": ["vip", "missing"]}) == []
    assert [c["id"] for c in list_contacts(audience, filters={"tags": []})] == [
        "10", "100", "2", "20",
    ]


def test_deleted_tag_and_recreated_tag_match_zero(audience):
    assert delete_tag(audience, "beta") is True
    assert list_contacts(audience, filters={"tags": ["vip", "beta"]}) == []
    assert [c["id"] for c in list_contacts(audience, filters={"tags": ["vip"]})] == ["10", "100"]
    save_tag(audience, "beta", "Beta Again", create=True)
    assert list_contacts(audience, filters={"tags": ["beta"]}) == []


def test_optin_in_out_unknown_and_tombstones(audience):
    assert [c["id"] for c in list_contacts(audience, filters={"optin": "in"})] == ["10", "20"]
    assert [c["id"] for c in list_contacts(audience, filters={"optin": "out"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, filters={"optin": "unknown"})] == ["2"]


# --------------------------------------------------------------------------- fields

def test_fields_exact_typed_equality_with_int_float_coercion_only(audience):
    ids = lambda filters: [c["id"] for c in list_contacts(audience, filters=filters)]  # noqa: E731
    assert ids({"fields": {"note": "Hello"}}) == ["10"]
    assert ids({"fields": {"note": "hello"}}) == ["100"]
    assert ids({"fields": {"note": "Hello world"}}) == ["20"]
    assert ids({"fields": {"note": "Hello "}}) == []
    assert ids({"fields": {"tier": "gold"}}) == ["10", "2"]
    assert ids({"fields": {"born": "2024-02-29"}}) == ["10"]

    # Stored int 1 matches both int 1 and float 1.0; stored float 1.0 matches both too.
    assert ids({"fields": {"score": 1}}) == ["10", "100"]
    assert ids({"fields": {"score": 1.0}}) == ["10", "100"]
    assert ids({"fields": {"score": 2}}) == ["20"]
    assert ids({"fields": {"score": 2.0}}) == ["20"]
    assert ids({"fields": {"score": 2.5}}) == ["2"]
    assert ids({"fields": {"score": 1.5}}) == []

    # Bool is never coerced to/from number or text.
    assert ids({"fields": {"active": True}}) == ["10", "2"]
    assert ids({"fields": {"active": False}}) == ["100", "20"]
    assert ids({"fields": {"active": 1}}) == []
    assert ids({"fields": {"active": 0}}) == []
    assert ids({"fields": {"active": "true"}}) == []
    assert ids({"fields": {"score": True}}) == []
    assert ids({"fields": {"score": False}}) == []
    assert ids({"fields": {"note": 1}}) == []

    assert ids({"fields": {"active": True, "tier": "gold"}}) == ["10", "2"]
    assert ids({"fields": {"active": True, "score": 2.5}}) == ["2"]
    assert ids({"fields": {"active": True, "tier": "silver"}}) == []


def test_fields_include_negzero_and_large_integers(audience):
    create_contact(audience, "50", {}, now=1.0)
    with audience.tx() as c:
        set_field(c, "50", "score", -0.0, now=2.0)
    assert [c["id"] for c in list_contacts(audience, filters={"fields": {"score": 0}})] == ["50"]
    assert [c["id"] for c in list_contacts(audience, filters={"fields": {"score": -0.0}})] == ["50"]

    huge = 10 ** 40
    create_contact(audience, "60", {}, now=1.0)
    with audience.tx() as c:
        set_field(c, "60", "score", huge, now=2.0)
    assert [c["id"] for c in list_contacts(audience, filters={"fields": {"score": huge}})] == ["60"]
    assert list_contacts(audience, filters={"fields": {"score": huge + 1}}) == []


def test_unknown_and_deleted_field_matches_zero(audience):
    assert list_contacts(audience, filters={"fields": {"missing": 1}}) == []
    assert [c["id"] for c in list_contacts(audience, filters={"fields": {"note": "Hello"}})] == ["10"]
    assert delete_field(audience, "note") is True
    assert list_contacts(audience, filters={"fields": {"note": "Hello"}}) == []
    assert get_contact(audience, "10")["fields"].get("note") is None


def test_list_contacts_rejects_malformed_field_filters_without_querying(store):
    assert err_code(list_contacts, store, filters={"fields": {"note": None}}) == "invalid_contact"
    assert err_code(list_contacts, store, filters={"fields": {"note": []}}) == "invalid_contact"
    assert err_code(list_contacts, store, filters={"fields": {"note": {}}}) == "invalid_contact"
    assert err_code(list_contacts, store, filters={"fields": {"score": math.nan}}) == "invalid_contact"
    assert err_code(list_contacts, store, filters={"fields": {"score": math.inf}}) == "invalid_contact"
    assert err_code(list_contacts, store, filters={"bogus": 1}) == "invalid_contact"


# --------------------------------------------------------------------------- combinations, working with segments

def test_filter_clauses_are_anded(audience):
    ids = lambda filters: [c["id"] for c in list_contacts(audience, filters=filters)]  # noqa: E731
    assert ids({"q": "bob"}) == ["100"]
    assert ids({"q": "bob", "optin": "in"}) == []
    assert ids({"q": "bob", "optin": "out", "tags": ["vip"], "fields": {"active": False}}) == ["100"]
    assert ids({"q": "bob", "fields": {"active": True}}) == []
    assert ids({
        "q": "carol", "tags": ["beta"], "optin": "unknown",
        "fields": {"active": True, "score": 2.5, "tier": "gold", "note": "world"},
    }) == ["2"]
    assert ids({
        "q": "carol", "tags": ["beta"], "optin": "unknown",
        "fields": {"active": True, "score": 2.50 + 0.1},
    }) == []


def test_inline_filters_and_saved_segment_clauses_combine(audience):
    save_segment(
        audience, "vip-in", "VIP In", {"tags": ["vip", "beta"], "optin": "in"}, create=True
    )
    save_segment(audience, "gold", "Gold", {"fields": {"tier": "gold"}}, create=True)

    assert [c["id"] for c in list_contacts(audience, segment="vip-in")] == ["10"]
    assert [c["id"] for c in list_contacts(audience, segment="gold")] == ["10", "2"]

    # Inline clauses AND with saved ones and never replace them.
    assert [c["id"] for c in list_contacts(
        audience, segment="gold", filters={"optin": "unknown"}
    )] == ["2"]
    assert [c["id"] for c in list_contacts(
        audience, segment="gold", filters={"tags": ["vip", "beta"]}
    )] == ["10"]
    assert list_contacts(
        audience, segment="gold", filters={"optin": "out"}
    ) == []
    assert [c["id"] for c in list_contacts(
        audience, segment="vip-in", filters={"q": "strasse"}
    )] == ["10"]
    assert list_contacts(
        audience, segment="vip-in", filters={"q": "bob"}
    ) == []
    assert [c["id"] for c in list_contacts(
        audience, segment="gold", filters={"fields": {"active": True}, "q": "o"}
    )] == ["10", "2"]
    assert err_code(list_contacts, audience, segment="missing") == "not_found"
    assert err_code(list_contacts, audience, segment="vip-in", filters={"bad": 1}) == "invalid_contact"


def test_segment_clauses_q_and_tags_accumulate(audience):
    save_segment(audience, "s", "S", {"q": "example", "tags": ["vip"]}, create=True)
    assert [c["id"] for c in list_contacts(audience, segment="s", filters={"q": "strasse"})] == ["10"]
    assert [c["id"] for c in list_contacts(audience, segment="s", filters={"q": "bob"})] == ["100"]
    assert [c["id"] for c in list_contacts(audience, segment="s", filters={"tags": ["beta"]})] == ["10"]


# --------------------------------------------------------------------------- paging and rows

def test_list_contacts_lexical_order_pages_and_reshape(audience):
    all_rows = list_contacts(audience)
    assert [c["id"] for c in all_rows] == ["10", "100", "2", "20"]
    assert all_rows == [get_contact(audience, igsid) for igsid in ("10", "100", "2", "20")]
    assert all_rows[0]["tags"] == ["beta", "vip"]
    assert all_rows[0]["fields"] == {
        "active": True,
        "born": "2024-02-29",
        "note": "Hello",
        "score": 1,
        "tier": "gold",
    }
    assert all_rows[0]["optin"] == "in"
    assert all_rows[2]["optin"] == "unknown"

    assert [c["id"] for c in list_contacts(audience, limit=2, offset=0)] == ["10", "100"]
    assert [c["id"] for c in list_contacts(audience, limit=2, offset=1)] == ["100", "2"]
    assert [c["id"] for c in list_contacts(audience, limit=2, offset=2)] == ["2", "20"]
    assert [c["id"] for c in list_contacts(audience, limit=2, offset=4)] == []
    # SQL clauses apply before LIMIT/OFFSET.
    assert [c["id"] for c in list_contacts(audience, filters={"optin": "in"}, limit=1)] == ["10"]
    assert [c["id"] for c in list_contacts(audience, filters={"optin": "in"}, limit=1, offset=1)] == ["20"]

    # q pagination skips non-matches before offset and stops at limit.
    assert [c["id"] for c in list_contacts(audience, filters={"q": "o"})] == ["10", "100", "2"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "o"}, limit=2)] == ["10", "100"]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "o"}, limit=2, offset=1)] == [
        "100", "2",
    ]
    assert [c["id"] for c in list_contacts(audience, filters={"q": "o"}, limit=2, offset=3)] == []
    assert [c["id"] for c in list_contacts(audience, filters={"q": "o", "optin": "in"})] == ["10"]
    assert [c["id"] for c in list_contacts(
        audience, filters={"q": "o", "optin": "in"}, limit=1, offset=1
    )] == []


# --------------------------------------------------------------------------- matching_contact_ids cursor

def test_matching_contact_ids_cursor_is_lexical_and_exclusive(audience):
    assert matching_contact_ids(audience._con, {}) == ["10", "100", "2", "20"]
    assert matching_contact_ids(audience._con, {}, limit=2) == ["10", "100"]
    assert matching_contact_ids(audience._con, {}, after="100", limit=2) == ["2", "20"]
    assert matching_contact_ids(audience._con, {}, after="100") == ["2", "20"]
    assert matching_contact_ids(audience._con, {}, after="10") == ["100", "2", "20"]
    assert matching_contact_ids(audience._con, {}, after="1") == ["10", "100", "2", "20"]
    assert matching_contact_ids(audience._con, {}, after="20") == []
    assert matching_contact_ids(audience._con, {}, after="999") == []
    assert matching_contact_ids(audience._con, {}, after="9") == []


def test_matching_contact_ids_filters_and_cursor_paging(audience):
    assert matching_contact_ids(audience._con, {"tags": ["vip"]}) == ["10", "100"]
    assert matching_contact_ids(audience._con, {"tags": ["vip"]}, after="100") == []
    assert matching_contact_ids(audience._con, {"optin": "in"}) == ["10", "20"]
    assert matching_contact_ids(audience._con, {"fields": {"score": 1}}) == ["10", "100"]
    assert matching_contact_ids(audience._con, {"fields": {"active": True}, "q": "o"}) == ["10", "2"]
    assert matching_contact_ids(audience._con, {"q": "o"}) == ["10", "100", "2"]
    assert matching_contact_ids(audience._con, {"q": "o"}, limit=2) == ["10", "100"]
    assert matching_contact_ids(audience._con, {"q": "o"}, after="100", limit=2) == ["2"]
    assert matching_contact_ids(audience._con, {"q": "o"}, after="2") == []
    # The returned cursor is exclusive with no duplicates across pages.
    seen = []
    cursor = None
    while True:
        page = matching_contact_ids(audience._con, {"q": "e"}, after=cursor, limit=3)
        if not page:
            break
        seen.extend(page)
        cursor = page[-1]
    assert seen == ["10", "100", "2", "20"]


def test_matching_contact_ids_tombstones_and_missing_refs(audience):
    assert "3" not in matching_contact_ids(audience._con, {})
    assert matching_contact_ids(audience._con, {"q": "tomb"}) == []
    assert matching_contact_ids(audience._con, {"tags": ["vip", "beta"]}) == ["10"]
    assert matching_contact_ids(audience._con, {"fields": {"missing": "x"}}) == []
    assert matching_contact_ids(audience._con, {"fields": {"note": "Hello"}}, limit=1) == ["10"]


@pytest.mark.parametrize("limit", [0, -1, 201, True, False, "5", 5.0, None, MAX_OFFSET + 1])
def test_matching_contact_ids_rejects_invalid_limit(store, limit):
    assert err_code(matching_contact_ids, store._con, {}, limit=limit) == "invalid_contact"


@pytest.mark.parametrize("after", [
    "", " ", "abc", "-1", "+1", "1.0", " 1", "1 ", "١٢٣", "1" * 26,
    1, True, b"1", ["1"],
])
def test_matching_contact_ids_rejects_invalid_after(store, after):
    assert err_code(matching_contact_ids, store._con, {}, after=after) == "invalid_contact"


def test_matching_contact_ids_accepts_limit_bounds(store):
    assert matching_contact_ids(store._con, {}, limit=1) == []
    assert matching_contact_ids(store._con, {}, limit=200) == []


def test_matching_contact_ids_does_not_open_transactions_or_leave_functions(audience):
    raw = sqlite3.connect(audience.path, isolation_level=None)
    try:
        functions_before = {
            (row[0], row[1], row[2])
            for row in raw.execute(
                "SELECT name, narg, flags FROM pragma_function_list"
            ).fetchall()
        }
        assert raw.in_transaction is False
        assert matching_contact_ids(raw, {"q": "o"}, limit=2) == ["10", "100"]
        assert raw.in_transaction is False
        assert matching_contact_ids(raw, {"tags": ["vip"]}) == ["10", "100"]
        assert raw.in_transaction is False
        functions_after = {
            (row[0], row[1], row[2])
            for row in raw.execute(
                "SELECT name, narg, flags FROM pragma_function_list"
            ).fetchall()
        }
        assert functions_after == functions_before
    finally:
        raw.close()

    # Runs inside the caller's transaction and leaves transaction control to it.
    with audience.tx() as c:
        assert c.in_transaction
        assert matching_contact_ids(c, {"fields": {"note": "Hello"}}) == ["10"]
        assert c.in_transaction
        set_tag(c, "2", "gamma", present=True, now=5.0)
        assert c.in_transaction
    assert get_contact(audience, "2")["tags"] == ["beta", "gamma"]
