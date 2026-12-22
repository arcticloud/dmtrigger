from __future__ import annotations

import json
import math
import sqlite3

import pytest

from dmtrigger.contact_attributes import (
    ContactError,
    delete_field,
    delete_tag,
    list_fields,
    list_tags,
    save_field,
    save_tag,
    set_field,
    set_tag,
    unset_field,
)
from dmtrigger.contacts import create_contact, delete_contact, ensure_contact, get_contact
from dmtrigger.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "attributes.db")
    yield s
    s.close()


@pytest.fixture
def contact(store):
    with store.tx() as c:
        ensure_contact(c, "1001", username="alice")
    return "1001"


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def add_contact(store, igsid: str) -> None:
    with store.tx() as c:
        ensure_contact(c, igsid)


def add_field(store, key: str, name: str, field_type: str, options=None) -> None:
    save_field(store, key, name, field_type, options, create=True)


# --------------------------------------------------------------------------- errors

def test_domain_error_reuses_contact_error_with_string_codes(store, contact):
    assert err_code(save_tag, store, "bad key", "Name", create=True) == "invalid_contact"
    assert err_code(save_tag, store, "missing", "Name", create=False) == "not_found"
    save_tag(store, "vip", "VIP", create=True)
    assert err_code(save_tag, store, "vip", "Again", create=True) == "conflict"

    assert err_code(save_field, store, "missing", "Missing", "text", [], create=False) == "not_found"
    save_field(store, "tier", "Tier", "text", [], create=True)
    assert err_code(save_field, store, "tier", "Again", "text", [], create=True) == "conflict"
    with pytest.raises(ContactError) as ei:
        save_tag(store, "bad key", "Name", create=True)
    assert isinstance(ei.value, ContactError)
    assert issubclass(ContactError, ValueError)


# --------------------------------------------------------------------------- lists

def test_list_tags_empty_order_and_pagination(store):
    assert list_tags(store, limit=50, offset=0) == []
    for key, name in (("zeta", "Zeta"), ("alpha", "Alpha"), ("middle", "Middle"), ("beta", "Beta")):
        save_tag(store, key, name, create=True)
    assert list_tags(store, limit=50, offset=0) == [
        {"key": "alpha", "name": "Alpha"},
        {"key": "beta", "name": "Beta"},
        {"key": "middle", "name": "Middle"},
        {"key": "zeta", "name": "Zeta"},
    ]
    assert list_tags(store, limit=2, offset=0) == [
        {"key": "alpha", "name": "Alpha"}, {"key": "beta", "name": "Beta"},
    ]
    assert list_tags(store, limit=2, offset=2) == [
        {"key": "middle", "name": "Middle"}, {"key": "zeta", "name": "Zeta"},
    ]
    assert list_tags(store, limit=5, offset=10) == []
    assert list_tags(store, limit=1, offset=0)[0]["key"] == "alpha"
    # defaults match OpenAPI (limit 50, offset 0)
    assert [t["key"] for t in list_tags(store)] == ["alpha", "beta", "middle", "zeta"]


def test_list_fields_empty_order_shapes_and_pagination(store):
    assert list_fields(store, limit=50, offset=0) == []
    save_field(store, "note", "Note", "text", None, create=True)
    save_field(store, "tier", "Tier", "enum", ["gold", "vip"], create=True)
    save_field(store, "active", "Active", "bool", None, create=True)
    save_field(store, "score", "Score", "number", [], create=True)
    save_field(store, "born", "Born", "date", None, create=True)
    all_fields = list_fields(store, limit=50, offset=0)
    assert all_fields == [
        {"key": "active", "name": "Active", "type": "bool", "options": []},
        {"key": "born", "name": "Born", "type": "date", "options": []},
        {"key": "note", "name": "Note", "type": "text", "options": []},
        {"key": "score", "name": "Score", "type": "number", "options": []},
        {"key": "tier", "name": "Tier", "type": "enum", "options": ["gold", "vip"]},
    ]
    assert [f["key"] for f in list_fields(store, limit=2, offset=1)] == ["born", "note"]
    assert list_fields(store, limit=2, offset=4) == [
        {"key": "tier", "name": "Tier", "type": "enum", "options": ["gold", "vip"]}
    ]
    assert list_fields(store, limit=3, offset=99) == []
    assert [f["key"] for f in list_fields(store)] == ["active", "born", "note", "score", "tier"]
    json.dumps(all_fields)


@pytest.mark.parametrize("limit,offset", [
    (0, 0), (-1, 0), (201, 0), (True, 0), (False, 0), ("5", 0), (5.0, 0), (None, 0),
    (5, -1), (5, True), (5, False), (5, "0"), (5, 1.0), (5, None),
])
def test_list_rejects_invalid_page_bounds(store, limit, offset):
    assert err_code(list_tags, store, limit=limit, offset=offset) == "invalid_contact"
    assert err_code(list_fields, store, limit=limit, offset=offset) == "invalid_contact"


def test_list_accepts_page_boundaries(store):
    for i in range(3):
        save_tag(store, f"k{i}", f"Name {i}", create=True)
    assert len(list_tags(store, limit=1, offset=0)) == 1
    assert len(list_tags(store, limit=200, offset=0)) == 3
    assert len(list_fields(store, limit=1, offset=0)) == 0
    assert len(list_fields(store, limit=200, offset=0)) == 0


# --------------------------------------------------------------------------- save_tag

@pytest.mark.parametrize("key", [
    "", " ", " a", "a ", "-a", "_a", "a b", "a.b", "a/b", "a:b", "a\nb",
    "ключ", "é", "ａ", "a" * 41, None, 1, True, b"a", ["a"],
])
def test_tag_key_follows_flowspec_identifier(store, key):
    assert err_code(save_tag, store, key, "Name", create=True) == "invalid_contact"
    assert list_tags(store, limit=50, offset=0) == []


@pytest.mark.parametrize("key", [
    "a", "Z", "0", "9", "a_b", "a-b", "tag_1-OK", "A" * 40, "9" * 40,
])
def test_tag_key_valid_boundaries(store, key):
    assert save_tag(store, key, "Name", create=True) == {"key": key, "name": "Name"}


@pytest.mark.parametrize("name", [
    "", " ", "\t\n", "   \u00a0", "a" * 121, "bad\nname", "bad\x00", "bad\tname",
    "bad\r", "bad\u202e", "bad\u2028", None, 1, True, b"x", ["x"], {"name": "x"},
])
def test_name_validation_rejects_blank_long_and_control(store, name):
    assert err_code(save_tag, store, "tag", name, create=True) == "invalid_contact"
    assert err_code(save_field, store, "field", name, "text", [], create=True) == "invalid_contact"
    assert list_tags(store, limit=50, offset=0) == []
    assert list_fields(store, limit=50, offset=0) == []


def test_name_validation_accepts_boundaries_and_preserves_text(store):
    assert save_tag(store, "long", "я" * 120, create=True)["name"] == "я" * 120
    assert save_tag(store, "spaced", "  Name  ", create=True)["name"] == "  Name  "
    assert save_field(store, "f", "x" * 120, "text", None, create=True)["name"] == "x" * 120


def test_save_tag_create_update_conflict_and_not_found(store):
    created = save_tag(store, "vip", "VIP", create=True)
    assert created == {"key": "vip", "name": "VIP"}
    assert err_code(save_tag, store, "vip", "Other", create=True) == "conflict"
    assert list_tags(store, limit=50, offset=0) == [{"key": "vip", "name": "VIP"}]

    updated = save_tag(store, "vip", "Very Important", create=False)
    assert updated == {"key": "vip", "name": "Very Important"}
    assert list_tags(store, limit=50, offset=0) == [{"key": "vip", "name": "Very Important"}]

    # Same-value update is stable.
    assert save_tag(store, "vip", "Very Important", create=False) == updated
    assert err_code(save_tag, store, "absent", "Name", create=False) == "not_found"
    assert [t["key"] for t in list_tags(store, limit=50, offset=0)] == ["vip"]


# --------------------------------------------------------------------------- save_field

@pytest.mark.parametrize("field_type", [
    "", "TEXT", "Text", "string", "int", "float", "b ool", "date ", "ENUM", "json",
    None, 1, True, ["text"], b"text",
])
def test_save_field_rejects_invalid_type(store, field_type):
    assert err_code(save_field, store, "f", "Field", field_type, None, create=True) == "invalid_contact"
    assert list_fields(store, limit=50, offset=0) == []


def test_save_field_create_each_type_and_returns_shape(store):
    assert save_field(store, "t", "Text", "text", create=True) == {
        "key": "t", "name": "Text", "type": "text", "options": [],
    }
    assert save_field(store, "n", "Number", "number", [], create=True) == {
        "key": "n", "name": "Number", "type": "number", "options": [],
    }
    assert save_field(store, "b", "Bool", "bool", None, create=True) == {
        "key": "b", "name": "Bool", "type": "bool", "options": [],
    }
    assert save_field(store, "d", "Date", "date", None, create=True) == {
        "key": "d", "name": "Date", "type": "date", "options": [],
    }
    assert save_field(store, "e", "Enum", "enum", ["one", "two"], create=True) == {
        "key": "e", "name": "Enum", "type": "enum", "options": ["one", "two"],
    }
    assert [f["type"] for f in list_fields(store, limit=50, offset=0)] == [
        "bool", "date", "enum", "number", "text",
    ]
    row = store.q1("SELECT type, options FROM custom_fields WHERE key='e'")
    assert row[0] == "enum" and json.loads(row[1]) == ["one", "two"]
    # Options tuple is accepted and stored as a JSON array.
    assert save_field(store, "e2", "Enum", "enum", ("a", "b"), create=True)["options"] == ["a", "b"]


@pytest.mark.parametrize("field_type,options", [
    ("text", ["a"]), ("text", ("a",)), ("number", ["1"]), ("bool", ["true"]),
    ("date", ["2024-01-01"]), ("enum", None), ("enum", []), ("enum", ()),
    ("enum", [""]), ("enum", [" "]), ("enum", ["\t"]), ("enum", ["a\nb"]),
    ("enum", ["a\x00"]), ("enum", ["a\u202eb"]), ("enum", ["a", "a"]),
    ("enum", ["x"] * 2),
    ("enum", ["a" * 121]), ("enum", ["a"] * 101), ("enum", [f"o{i}" for i in range(101)]),
    ("enum", [1]), ("enum", [None]), ("enum", [True]), ("enum", ["ok", 2]),
    ("enum", "abc"), ("enum", 123), ("enum", {"a": 1}), ("enum", {"a"}),
    ("text", "abc"), ("text", 123),
])
def test_save_field_option_validation(store, field_type, options):
    assert err_code(save_field, store, "f", "Field", field_type, options, create=True) == "invalid_contact"
    assert list_fields(store, limit=50, offset=0) == []


def test_save_field_options_boundaries_accepted(store):
    hundred = [f"opt{i}" for i in range(100)]
    assert save_field(store, "e", "Enum", "enum", hundred, create=True)["options"] == hundred
    assert save_field(store, "e2", "Enum", "enum", ["x" * 120, "y"], create=True)["options"] == ["x" * 120, "y"]
    # Order is preserved as configured.
    assert save_field(store, "e3", "Enum", "enum", ["z", "a", "m"], create=True)["options"] == ["z", "a", "m"]


@pytest.mark.parametrize("key", ["", "-a", "_a", "a b", "key.1", "ключ", "a" * 41, None, 1])
def test_save_field_key_follows_flowspec_identifier(store, key):
    assert err_code(save_field, store, key, "Field", "text", None, create=True) == "invalid_contact"
    assert list_fields(store, limit=50, offset=0) == []


def test_save_field_create_conflict_and_update_not_found(store):
    save_field(store, "tier", "Tier", "text", None, create=True)
    assert err_code(save_field, store, "tier", "Other", "text", None, create=True) == "conflict"
    assert list_fields(store, limit=50, offset=0) == [
        {"key": "tier", "name": "Tier", "type": "text", "options": []}
    ]
    assert err_code(save_field, store, "absent", "Name", "text", None, create=False) == "not_found"
    assert save_field(store, "tier", "Tier Level", "text", None, create=False) == {
        "key": "tier", "name": "Tier Level", "type": "text", "options": [],
    }


def test_save_field_update_name_and_enum_options_with_assignments(store, contact):
    save_field(store, "tier", "Tier", "enum", ["gold", "silver"], create=True)
    with store.tx() as c:
        assert set_field(c, contact, "tier", "gold", now=1.0) is True

    # Name change alone is allowed.
    updated = save_field(store, "tier", "Tier Name", "enum", ["gold", "silver"], create=False)
    assert updated == {"key": "tier", "name": "Tier Name", "type": "enum", "options": ["gold", "silver"]}

    # Adding options or removing unused options is allowed; reordering is allowed.
    assert save_field(store, "tier", "Tier Name", "enum",
                      ["silver", "gold", "platinum"], create=False)["options"] == [
        "silver", "gold", "platinum"]
    assert save_field(store, "tier", "Tier Name", "enum",
                      ["platinum", "gold"], create=False)["options"] == ["platinum", "gold"]

    # Removing the option used by a live value is rejected and rolls back name/options.
    assert err_code(save_field, store, "tier", "Changed Name", "enum",
                    ["platinum"], create=False) == "conflict"
    assert list_fields(store, limit=50, offset=0) == [
        {"key": "tier", "name": "Tier Name", "type": "enum", "options": ["platinum", "gold"]}
    ]
    assert store.q1("SELECT field_key, value FROM contact_fields WHERE contact_id=? AND field_key='tier'",
                    (contact,))[0] == "tier"
    assert json.loads(store.q1("SELECT value FROM contact_fields WHERE contact_id=? AND field_key='tier'",
                               (contact,))[0]) == "gold"

    # Assign a second option, verify both constrain edits.
    with store.tx() as c:
        assert set_field(c, contact, "tier", "platinum", now=2.0) is True
    assert err_code(save_field, store, "tier", "X", "enum", ["gold"], create=False) == "conflict"
    assert json.loads(store.q1("SELECT value FROM contact_fields WHERE contact_id=? AND field_key='tier'",
                               (contact,))[0]) == "platinum"

    # Unsetting the last value frees the option for removal.
    with store.tx() as c:
        assert unset_field(c, contact, "tier") is True
    assert save_field(store, "tier", "Tier Final", "enum", ["silver"], create=False) == {
        "key": "tier", "name": "Tier Final", "type": "enum", "options": ["silver"],
    }


def test_save_field_update_checks_enum_values_across_contacts_and_tombstones(store):
    save_field(store, "status", "Status", "enum", ["new", "done", "unused"], create=True)
    add_contact(store, "2001")
    add_contact(store, "2002")
    with store.tx() as c:
        assert set_field(c, "2001", "status", "new", now=1.0) is True
        assert set_field(c, "2002", "status", "done", now=2.0) is True
    assert delete_contact(store, "2001", now=3.0) is True
    # Tombstoned contact assignment still counts as an existing value.
    assert err_code(save_field, store, "status", "Status", "enum", ["done", "unused"], create=False) == "conflict"
    assert err_code(save_field, store, "status", "Status", "enum", ["new", "unused"], create=False) == "conflict"
    # Removing an unused option is allowed.
    assert save_field(store, "status", "Status", "enum", ["new", "done"], create=False)["options"] == [
        "new", "done"]
    # Corrupt stored values also block enum edits instead of silently dropping data.
    with store.tx() as c:
        c.execute("UPDATE contact_fields SET value='not json' WHERE contact_id='2002' AND field_key='status'")
    assert err_code(save_field, store, "status", "Status Renamed", "enum", ["new", "done"], create=False) == "conflict"
    assert list_fields(store, limit=50, offset=0) == [
        {"key": "status", "name": "Status", "type": "enum", "options": ["new", "done"]}
    ]


def test_save_field_type_change_rules(store, contact):
    save_field(store, "note", "Note", "text", None, create=True)
    save_field(store, "tier", "Tier", "enum", ["gold", "silver"], create=True)
    with store.tx() as c:
        assert set_field(c, contact, "note", "hello", now=1.0) is True

    # Type change rejected while any value exists, and registry state is unchanged.
    assert err_code(save_field, store, "note", "Note", "number", None, create=False) == "conflict"
    assert list_fields(store, limit=50, offset=0)[0] == {
        "key": "note", "name": "Note", "type": "text", "options": [],
    }
    assert json.loads(store.q1(
        "SELECT value FROM contact_fields WHERE contact_id=? AND field_key='note'", (contact,)
    )[0]) == "hello"

    # Enum without assignments can change type; options must be empty for non-enum.
    assert save_field(store, "tier", "Tier", "text", None, create=False) == {
        "key": "tier", "name": "Tier", "type": "text", "options": [],
    }
    # Non-enum to enum without assignments is allowed when options are supplied.
    save_field(store, "flag", "Flag", "bool", None, create=True)
    assert save_field(store, "flag", "Flag", "enum", ["yes", "no"], create=False) == {
        "key": "flag", "name": "Flag", "type": "enum", "options": ["yes", "no"],
    }
    # After clearing the assignment, type change is allowed.
    with store.tx() as c:
        assert unset_field(c, contact, "note") is True
    assert save_field(store, "note", "Note", "number", None, create=False) == {
        "key": "note", "name": "Note", "type": "number", "options": [],
    }


# --------------------------------------------------------------------------- set_tag / set_field helpers

@pytest.mark.parametrize("igsid,key", [
    ("", "vip"), ("bad", "vip"), (" 1001", "vip"), ("1001 ", "vip"), ("1" * 26, "vip"),
    ("١٢٣", "vip"), (123, "vip"), (None, "vip"),
    ("1001", ""), ("1001", "bad key"), ("1001", "-vip"), ("1001", "vip!"),
    ("1001", "v" * 41), ("1001", "ключ"), ("1001", None), ("1001", 1),
])
def test_set_tag_validates_ids_and_keys(store, contact, igsid, key):
    save_tag(store, "vip", "VIP", create=True)
    assert err_code(set_tag, store._con, igsid, key, present=True, now=1.0) == "invalid_contact"


def test_set_tag_requires_live_contact_and_known_tag_even_for_removal(store, contact):
    save_tag(store, "vip", "VIP", create=True)
    assert err_code(set_tag, store._con, "9999", "vip", present=True, now=1.0) == "not_found"
    assert err_code(set_tag, store._con, "9999", "vip", present=False, now=1.0) == "not_found"
    assert err_code(set_tag, store._con, contact, "missing", present=True, now=1.0) == "not_found"
    assert err_code(set_tag, store._con, contact, "missing", present=False, now=1.0) == "not_found"
    for bad_present in (1, 0, None, "yes", "no", [], {}):
        assert err_code(set_tag, store._con, contact, "vip", present=bad_present, now=1.0) == "invalid_contact"

    create_contact(store, "3001", {"username": "gone"}, now=1.0)
    with store.tx() as c:
        assert set_tag(c, "3001", "vip", present=True, now=2.0) is True
    delete_contact(store, "3001", now=3.0)
    assert err_code(set_tag, store._con, "3001", "vip", present=True, now=4.0) == "not_found"
    assert err_code(set_tag, store._con, "3001", "vip", present=False, now=4.0) == "not_found"
    # Tombstone keeps the historical assignment row.
    assert store.q1("SELECT added_at FROM contact_tags WHERE contact_id='3001' AND tag_key='vip'")[0] == 2.0


def test_set_tag_true_false_idempotency_and_timestamps(store, contact):
    save_tag(store, "vip", "VIP", create=True)
    save_tag(store, "beta", "Beta", create=True)
    save_tag(store, "alpha", "Alpha", create=True)

    with store.tx() as c:
        assert set_tag(c, contact, "vip", present=True, now=100.0) is True
        assert set_tag(c, contact, "vip", present=True, now=200.0) is False
        assert set_tag(c, contact, "alpha", present=True, now=150.0) is True
        assert set_tag(c, contact, "beta", present=True, now=175.0) is True

    rows = store.q("SELECT tag_key, added_at FROM contact_tags WHERE contact_id=? ORDER BY tag_key", (contact,))
    assert [r[:] for r in rows] == [("alpha", 150.0), ("beta", 175.0), ("vip", 100.0)]
    assert get_contact(store, contact)["tags"] == ["alpha", "beta", "vip"]

    with store.tx() as c:
        assert set_tag(c, contact, "vip", present=False, now=300.0) is True
        assert set_tag(c, contact, "vip", present=False, now=400.0) is False
        assert set_tag(c, contact, "alpha", present=True, now=500.0) is False
    assert store.q1("SELECT 1 FROM contact_tags WHERE contact_id=? AND tag_key='vip'", (contact,)) is None
    assert store.q1("SELECT added_at FROM contact_tags WHERE contact_id=? AND tag_key='alpha'", (contact,))[0] == 150.0
    assert get_contact(store, contact)["tags"] == ["alpha", "beta"]


def test_helpers_are_transaction_participating(store, contact):
    save_tag(store, "vip", "VIP", create=True)
    save_field(store, "score", "Score", "number", None, create=True)

    with pytest.raises(RuntimeError):
        with store.tx() as c:
            assert set_tag(c, contact, "vip", present=True, now=10.0) is True
            assert set_field(c, contact, "score", 10, now=10.0) is True
            raise RuntimeError("rollback")
    assert store.q1("SELECT 1 FROM contact_tags WHERE contact_id=? AND tag_key='vip'", (contact,)) is None
    assert store.q1("SELECT 1 FROM contact_fields WHERE contact_id=? AND field_key='score'", (contact,)) is None

    # A plain sqlite3 connection can roll back helper writes as well.
    raw = sqlite3.connect(store.path, isolation_level=None)
    try:
        raw.execute("BEGIN IMMEDIATE")
        assert set_tag(raw, contact, "vip", present=True, now=20.0) is True
        assert set_field(raw, contact, "score", 20, now=20.0) is True
        raw.execute("ROLLBACK")
        assert raw.execute("SELECT COUNT(*) FROM contact_tags").fetchone()[0] == 0
        assert raw.execute("SELECT COUNT(*) FROM contact_fields").fetchone()[0] == 0
    finally:
        raw.close()


# --------------------------------------------------------------------------- set_field values

def setup_typed_fields(store):
    save_field(store, "f_text", "Text", "text", None, create=True)
    save_field(store, "f_number", "Number", "number", None, create=True)
    save_field(store, "f_bool", "Bool", "bool", None, create=True)
    save_field(store, "f_date", "Date", "date", None, create=True)
    save_field(store, "f_enum", "Enum", "enum", ["VIP", "gold ✨"], create=True)


def row_value(store, contact, key):
    row = store.q1("SELECT value, updated_at FROM contact_fields WHERE contact_id=? AND field_key=?",
                   (contact, key))
    assert row is not None
    return row[0], row[1]


def test_set_field_text_rules_and_idempotency(store, contact):
    setup_typed_fields(store)
    with store.tx() as c:
        assert set_field(c, contact, "f_text", "x" * 4096, now=1.0) is True
        assert row_value(store, contact, "f_text") == (json.dumps("x" * 4096, ensure_ascii=False), 1.0)
        assert set_field(c, contact, "f_text", "x" * 4096, now=2.0) is False
        assert row_value(store, contact, "f_text")[1] == 1.0
        assert set_field(c, contact, "f_text", "new\nline\ttext 🚀", now=3.0) is True
        assert set_field(c, contact, "f_text", "new\nline\ttext 🚀", now=4.0) is False
        assert row_value(store, contact, "f_text") == (
            json.dumps("new\nline\ttext 🚀", ensure_ascii=False), 3.0)
        assert set_field(c, contact, "f_text", "", now=5.0) is True
    for bad in ("y" * 4097, "bad\ud800", 1, 1.0, True, False, None, b"text", ["text"], {"text": "no"}):
        assert err_code(set_field, store._con, contact, "f_text", bad, now=6.0) == "invalid_contact"
    assert row_value(store, contact, "f_text")[0] == json.dumps("")


def test_set_field_number_rules_and_int_float_noop(store, contact):
    setup_typed_fields(store)
    with store.tx() as c:
        assert set_field(c, contact, "f_number", 1, now=10.0) is True
        assert row_value(store, contact, "f_number") == ("1", 10.0)
        # Equal numeric int/float is a no-op and keeps the stored value and timestamp.
        assert set_field(c, contact, "f_number", 1.0, now=20.0) is False
        assert row_value(store, contact, "f_number") == ("1", 10.0)
        assert set_field(c, contact, "f_number", 2.0, now=30.0) is True
        assert set_field(c, contact, "f_number", 2, now=40.0) is False
        assert row_value(store, contact, "f_number") == ("2.0", 30.0)
        assert set_field(c, contact, "f_number", -3.5, now=50.0) is True
        assert row_value(store, contact, "f_number") == ("-3.5", 50.0)
        assert set_field(c, contact, "f_number", 2, now=60.0) is True
        assert row_value(store, contact, "f_number") == ("2", 60.0)
        huge = 10 ** 400
        assert set_field(c, contact, "f_number", huge, now=70.0) is True
        assert json.loads(row_value(store, contact, "f_number")[0]) == huge
        assert set_field(c, contact, "f_number", 0, now=80.0) is True
        assert set_field(c, contact, "f_number", -0.0, now=90.0) is False
    for bad in (True, False, math.inf, -math.inf, math.nan, "1", b"1", None, [], {}):
        assert err_code(set_field, store._con, contact, "f_number", bad, now=100.0) == "invalid_contact"
    assert row_value(store, contact, "f_number")[1] == 80.0


def test_set_field_bool_date_enum_rules(store, contact):
    setup_typed_fields(store)
    with store.tx() as c:
        assert set_field(c, contact, "f_bool", True, now=1.0) is True
        assert row_value(store, contact, "f_bool") == ("true", 1.0)
        assert set_field(c, contact, "f_bool", True, now=2.0) is False
        assert row_value(store, contact, "f_bool")[1] == 1.0
        assert set_field(c, contact, "f_bool", False, now=3.0) is True
        assert row_value(store, contact, "f_bool") == ("false", 3.0)
        assert set_field(c, contact, "f_bool", False, now=4.0) is False

        assert set_field(c, contact, "f_date", "2024-02-29", now=10.0) is True
        assert row_value(store, contact, "f_date") == ('"2024-02-29"', 10.0)
        assert set_field(c, contact, "f_date", "2024-02-29", now=11.0) is False
        assert set_field(c, contact, "f_date", "9999-12-31", now=12.0) is True
        assert set_field(c, contact, "f_date", "0001-01-01", now=13.0) is True

        assert set_field(c, contact, "f_enum", "VIP", now=20.0) is True
        assert row_value(store, contact, "f_enum") == ('"VIP"', 20.0)
        assert set_field(c, contact, "f_enum", "VIP", now=21.0) is False
        assert set_field(c, contact, "f_enum", "gold ✨", now=22.0) is True
        assert row_value(store, contact, "f_enum") == (json.dumps("gold ✨", ensure_ascii=False), 22.0)

    for bad in (1, 0, 1.0, "true", "True", None, "yes", [], {}):
        assert err_code(set_field, store._con, contact, "f_bool", bad, now=30.0) == "invalid_contact"
    for bad in ("2023-02-29", "2024-13-01", "2024-00-10", "2024-01-32", "0000-01-01",
                "2024-1-01", "2024-01-1", "24-01-01", "2024/01/01", "2024-01-01T00:00:00",
                " 2024-01-01", "2024-01-01 ", "٢٠٢٤-٠١-٠١", 20240101, True, None):
        assert err_code(set_field, store._con, contact, "f_date", bad, now=31.0) == "invalid_contact"
    for bad in ("vip", "GOLD ✨", "other", "", 1, True, None, ["VIP"]):
        assert err_code(set_field, store._con, contact, "f_enum", bad, now=32.0) == "invalid_contact"
    # Failed writes left the last good values untouched.
    assert row_value(store, contact, "f_bool") == ("false", 3.0)
    assert row_value(store, contact, "f_date") == ('"0001-01-01"', 13.0)
    assert row_value(store, contact, "f_enum")[0] == json.dumps("gold ✨", ensure_ascii=False)


def test_set_field_null_rejected_without_touching_existing(store, contact):
    setup_typed_fields(store)
    cases = {
        "f_text": "keep", "f_number": 5, "f_bool": True,
        "f_date": "2024-01-01", "f_enum": "VIP",
    }
    with store.tx() as c:
        for key, value in cases.items():
            assert set_field(c, contact, key, value, now=1.0) is True
    for key in cases:
        assert err_code(set_field, store._con, contact, key, None, now=2.0) == "invalid_contact"
        assert row_value(store, contact, key)[1] == 1.0


def test_set_field_existence_and_validation_errors(store, contact):
    setup_typed_fields(store)
    assert err_code(set_field, store._con, "bad", "f_text", "x", now=1.0) == "invalid_contact"
    assert err_code(set_field, store._con, "", "f_text", "x", now=1.0) == "invalid_contact"
    assert err_code(set_field, store._con, contact, "bad key", "x", now=1.0) == "invalid_contact"
    assert err_code(set_field, store._con, contact, "unknown_field", "x", now=1.0) == "not_found"
    assert err_code(set_field, store._con, "9999", "f_text", "x", now=1.0) == "not_found"
    assert err_code(unset_field, store._con, "9999", "f_text") == "not_found"
    assert err_code(unset_field, store._con, contact, "unknown_field") == "not_found"
    assert err_code(unset_field, store._con, "bad", "f_text") == "invalid_contact"
    assert err_code(unset_field, store._con, contact, "bad key") == "invalid_contact"

    create_contact(store, "4001", {"username": "gone"}, now=1.0)
    with store.tx() as c:
        assert set_field(c, "4001", "f_text", "old", now=2.0) is True
    delete_contact(store, "4001", now=3.0)
    assert err_code(set_field, store._con, "4001", "f_text", "new", now=4.0) == "not_found"
    assert err_code(unset_field, store._con, "4001", "f_text") == "not_found"
    # Tombstone retains existing field history.
    assert row_value(store, "4001", "f_text") == ('"old"', 2.0)


def test_unset_field_idempotency_and_independence(store, contact):
    setup_typed_fields(store)
    with store.tx() as c:
        assert unset_field(c, contact, "f_text") is False
        assert set_field(c, contact, "f_text", "hello", now=1.0) is True
        assert set_field(c, contact, "f_number", 42, now=2.0) is True
        assert set_field(c, contact, "f_bool", True, now=3.0) is True
        assert unset_field(c, contact, "f_text") is True
        assert unset_field(c, contact, "f_text") is False
        assert set_field(c, contact, "f_text", "again", now=4.0) is True
        assert unset_field(c, contact, "f_text") is True
    assert store.q1("SELECT 1 FROM contact_fields WHERE contact_id=? AND field_key='f_text'", (contact,)) is None
    assert row_value(store, contact, "f_number") == ("42", 2.0)
    assert row_value(store, contact, "f_bool") == ("true", 3.0)


def test_get_contact_decodes_typed_fields_and_tags(store, contact):
    setup_typed_fields(store)
    save_tag(store, "vip", "VIP", create=True)
    save_tag(store, "alpha", "Alpha", create=True)
    with store.tx() as c:
        assert set_tag(c, contact, "vip", present=True, now=1.0) is True
        assert set_tag(c, contact, "alpha", present=True, now=2.0) is True
        assert set_field(c, contact, "f_text", "привет", now=3.0) is True
        assert set_field(c, contact, "f_number", 3.5, now=4.0) is True
        assert set_field(c, contact, "f_bool", False, now=5.0) is True
        assert set_field(c, contact, "f_date", "2024-05-06", now=6.0) is True
        assert set_field(c, contact, "f_enum", "gold ✨", now=7.0) is True
    got = get_contact(store, contact)
    assert got["tags"] == ["alpha", "vip"]
    assert got["fields"] == {
        "f_text": "привет",
        "f_number": 3.5,
        "f_bool": False,
        "f_date": "2024-05-06",
        "f_enum": "gold ✨",
    }


def test_set_field_same_value_after_manual_noncanonical_storage(store, contact):
    save_field(store, "f", "F", "text", None, create=True)
    with store.tx() as c:
        c.execute("INSERT INTO contact_fields (contact_id, field_key, value, updated_at) VALUES (?, 'f', ?, ?)",
                  (contact, json.dumps("abc"), 5.0))
        assert set_field(c, contact, "f", "abc", now=9.0) is False
        assert row_value(store, contact, "f") == ('"abc"', 5.0)


# --------------------------------------------------------------------------- deletes

def test_delete_tag_unlinks_assignments_and_is_idempotent(store):
    save_tag(store, "vip", "VIP", create=True)
    save_tag(store, "other", "Other", create=True)
    add_contact(store, "5001")
    add_contact(store, "5002")
    with store.tx() as c:
        assert set_tag(c, "5001", "vip", present=True, now=1.0) is True
        assert set_tag(c, "5002", "vip", present=True, now=2.0) is True
        assert set_tag(c, "5001", "other", present=True, now=3.0) is True
    assert delete_tag(store, "vip") is True
    assert store.q("SELECT 1 FROM tags WHERE key='vip'") == []
    assert store.q("SELECT 1 FROM contact_tags WHERE tag_key='vip'") == []
    assert store.q1("SELECT added_at FROM contact_tags WHERE contact_id='5001' AND tag_key='other'")[0] == 3.0
    assert get_contact(store, "5001")["tags"] == ["other"]
    assert delete_tag(store, "vip") is False
    assert delete_tag(store, "never-existed") is False
    # Registry entry is gone for future writes and attribute lookup errors.
    assert err_code(set_tag, store._con, "5001", "vip", present=True, now=4.0) == "not_found"
    assert err_code(set_tag, store._con, "5001", "vip", present=False, now=4.0) == "not_found"
    assert err_code(delete_tag, store, "bad key") == "invalid_contact"


def test_delete_field_unlinks_assignments_and_is_idempotent(store):
    save_field(store, "tier", "Tier", "text", None, create=True)
    save_field(store, "other", "Other", "number", None, create=True)
    add_contact(store, "6001")
    create_contact(store, "6002", {"username": "bob", "optin": "in"}, now=1.0)
    with store.tx() as c:
        assert set_field(c, "6001", "tier", "gold", now=1.0) is True
        assert set_field(c, "6002", "tier", "silver", now=2.0) is True
        assert set_field(c, "6001", "other", 7, now=3.0) is True
    assert delete_field(store, "tier") is True
    assert store.q("SELECT 1 FROM custom_fields WHERE key='tier'") == []
    assert store.q("SELECT 1 FROM contact_fields WHERE field_key='tier'") == []
    assert row_value(store, "6001", "other") == ("7", 3.0)
    assert get_contact(store, "6001")["fields"] == {"other": 7}
    assert delete_field(store, "tier") is False
    assert delete_field(store, "missing-field") is False
    # History outside these tables is preserved.
    assert store.q1("SELECT optin FROM contact_optins WHERE contact_id='6002'")[0] == "in"
    assert err_code(set_field, store._con, "6001", "tier", "gold", now=4.0) == "not_found"
    assert err_code(unset_field, store._con, "6001", "tier") == "not_found"
    assert err_code(delete_field, store, "bad key") == "invalid_contact"


def test_delete_registry_is_atomic_on_failure(store):
    save_tag(store, "vip", "VIP", create=True)
    save_field(store, "tier", "Tier", "text", None, create=True)
    add_contact(store, "7001")
    with store.tx() as c:
        assert set_tag(c, "7001", "vip", present=True, now=1.0) is True
        assert set_field(c, "7001", "tier", "gold", now=2.0) is True
    with store.tx() as c:
        c.execute("CREATE TRIGGER block_tag_delete BEFORE DELETE ON tags "
                  "BEGIN SELECT RAISE(ABORT, 'blocked'); END")
        c.execute("CREATE TRIGGER block_field_delete BEFORE DELETE ON custom_fields "
                  "BEGIN SELECT RAISE(ABORT, 'blocked'); END")
    with pytest.raises(sqlite3.IntegrityError):
        delete_tag(store, "vip")
    with pytest.raises(sqlite3.IntegrityError):
        delete_field(store, "tier")
    # Failed delete rolled back the unlink part too.
    assert store.q1("SELECT added_at FROM contact_tags WHERE contact_id='7001' AND tag_key='vip'")[0] == 1.0
    assert row_value(store, "7001", "tier") == ('"gold"', 2.0)
    with store.tx() as c:
        c.execute("DROP TRIGGER block_tag_delete")
        c.execute("DROP TRIGGER block_field_delete")
    assert delete_tag(store, "vip") is True
    assert delete_field(store, "tier") is True


# --------------------------------------------------------------------------- persistence / migration

def test_attributes_persist_across_store_reopen(tmp_path):
    path = tmp_path / "persist_attrs.db"
    s = Store(path)
    try:
        save_tag(s, "vip", "VIP", create=True)
        save_field(s, "tier", "Tier", "enum", ["gold", "silver"], create=True)
        save_field(s, "score", "Score", "number", None, create=True)
        create_contact(s, "8001", {"username": "alice"}, now=1.0)
        with s.tx() as c:
            assert set_tag(c, "8001", "vip", present=True, now=2.0) is True
            assert set_field(c, "8001", "tier", "gold", now=3.0) is True
            assert set_field(c, "8001", "score", 12.5, now=4.0) is True
    finally:
        s.close()
    s = Store(path)
    try:
        assert list_tags(s, limit=50, offset=0) == [{"key": "vip", "name": "VIP"}]
        assert list_fields(s, limit=50, offset=0) == [
            {"key": "score", "name": "Score", "type": "number", "options": []},
            {"key": "tier", "name": "Tier", "type": "enum", "options": ["gold", "silver"]},
        ]
        got = get_contact(s, "8001")
        assert got["tags"] == ["vip"]
        assert got["fields"] == {"tier": "gold", "score": 12.5}
        with s.tx() as c:
            assert set_tag(c, "8001", "vip", present=True, now=5.0) is False
            assert set_field(c, "8001", "score", 12.5, now=5.0) is False
            assert set_field(c, "8001", "score", 13, now=6.0) is True
        assert get_contact(s, "8001")["fields"]["score"] == 13
    finally:
        s.close()


def test_enum_update_without_assignments_allows_any_valid_options(store):
    save_field(store, "color", "Color", "enum", ["red", "blue"], create=True)
    save_field(store, "color", "Color Renamed", "enum", ["green", "yellow"], create=False)
    assert list_fields(store, limit=50, offset=0) == [
        {"key": "color", "name": "Color Renamed", "type": "enum", "options": ["green", "yellow"]}
    ]
