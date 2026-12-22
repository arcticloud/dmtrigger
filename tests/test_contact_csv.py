from __future__ import annotations

import csv
import io
import json
import sqlite3

import pytest

from dmtrigger.contact_attributes import (
    delete_tag,
    list_fields,
    list_tags,
    save_field,
    save_tag,
    set_field,
    set_tag,
    unset_field,
)
from dmtrigger.contact_csv import export_contacts, import_contacts
from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    ensure_contact,
    get_contact,
    set_consent,
)
from dmtrigger.segments import save_segment
from dmtrigger.store import Store

HEADER = ["id", "username", "first_name", "email", "optin", "tags", "fields"]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "csv.db")
    yield s
    s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def setup_registry(store: Store) -> None:
    save_tag(store, "vip", "VIP", create=True)
    save_tag(store, "beta", "Beta", create=True)
    save_tag(store, "gamma", "Gamma", create=True)
    save_field(store, "note", "Note", "text", None, create=True)
    save_field(store, "score", "Score", "number", None, create=True)
    save_field(store, "active", "Active", "bool", None, create=True)
    save_field(store, "born", "Born", "date", None, create=True)
    save_field(store, "tier", "Tier", "enum", ["gold", "silver"], create=True)


def seed_audience(store: Store) -> None:
    setup_registry(store)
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


def csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


def csv_text(rows: list[list[object]], *, header: list[str] | None = None,
             bom: bool = False) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(HEADER if header is None else header)
    for cells in rows:
        writer.writerow(cells)
    text = buf.getvalue()
    return ("\ufeff" + text) if bom else text


def row(igsid: object = "1", username: object = "", first_name: object = "",
        email: object = "", optin: object = "", tags: object = "[]",
        fields: object = "{}") -> list[object]:
    if not isinstance(tags, str):
        tags = json.dumps(tags, ensure_ascii=False)
    if not isinstance(fields, str):
        fields = json.dumps(fields, ensure_ascii=False)
    return [igsid, username, first_name, email, optin, tags, fields]


def export_ids(store: Store, **kwargs) -> list[str]:
    return [cells[0] for cells in csv_rows(export_contacts(store, **kwargs))[1:]]


# --------------------------------------------------------------------------- export

def test_export_header_lexical_order_blank_cells_and_shapes(store):
    setup_registry(store)
    create_contact(
        store, "100",
        {"username": "zoe", "first_name": "Zoe", "email": "zoe@example.com", "optin": "out"},
        now=1.0,
    )
    create_contact(store, "2", {}, now=1.0)
    create_contact(store, "10", {"username": "Ann", "optin": "in"}, now=1.0)
    create_contact(store, "3", {"username": "gone", "optin": "in"}, now=1.0)
    delete_contact(store, "3", now=4.0)
    with store.tx() as c:
        ensure_contact(c, "100", action_at=555.0)
        set_tag(c, "100", "beta", present=True, now=2.0)
        set_tag(c, "100", "vip", present=True, now=3.0)
        set_field(c, "100", "note", "Привет", now=2.0)
        set_field(c, "100", "score", 1.5, now=2.0)
        set_field(c, "100", "active", True, now=2.0)

    text = export_contacts(store)
    rows = csv_rows(text)
    assert rows[0] == HEADER
    assert [cells[0] for cells in rows[1:]] == ["10", "100", "2"]
    by_id = {cells[0]: cells for cells in rows[1:]}
    assert by_id["10"] == ["10", "Ann", "", "", "in", "[]", "{}"]
    assert by_id["2"] == ["2", "", "", "", "unknown", "[]", "{}"]
    assert by_id["100"][:6] == [
        "100", "zoe", "Zoe", "zoe@example.com", "out", '["beta","vip"]',
    ]
    assert by_id["100"][6] == '{"active":true,"note":"Привет","score":1.5}'
    assert "555" not in text
    assert "last_user_action_at" not in rows[0]
    # Export is read-only and leaves existing rows intact.
    assert get_contact(store, "100")["last_user_action_at"] == 555.0


def test_export_filters_segment_and_inline_and(audience):
    save_segment(audience, "vip-in", "VIP In", {"tags": ["vip"], "optin": "in"}, create=True)
    assert export_ids(audience) == ["10", "100", "2", "20"]
    assert export_ids(audience, filters={}) == ["10", "100", "2", "20"]
    assert export_ids(audience, filters={"q": "strasse"}) == ["10"]
    assert export_ids(audience, filters={"q": "ЁЛКА"}) == ["10"]
    assert export_ids(audience, filters={"q": "%"}) == ["100"]
    assert export_ids(audience, filters={"q": "_"}) == ["10", "100"]
    assert export_ids(audience, filters={"q": "tomb"}) == []
    assert export_ids(audience, filters={"tags": ["vip"]}) == ["10", "100"]
    assert export_ids(audience, filters={"tags": ["vip", "beta"]}) == ["10"]
    assert export_ids(audience, filters={"optin": "in"}) == ["10", "20"]
    assert export_ids(audience, filters={"optin": "out"}) == ["100"]
    assert export_ids(audience, filters={"optin": "unknown"}) == ["2"]
    assert export_ids(audience, filters={"fields": {"score": 1}}) == ["10", "100"]
    assert export_ids(audience, filters={"fields": {"score": 1.0}}) == ["10", "100"]
    assert export_ids(audience, filters={"fields": {"active": True}}) == ["10", "2"]
    assert export_ids(audience, filters={"fields": {"active": 1}}) == []
    assert export_ids(audience, filters={"fields": {"note": "Hello"}}) == ["10"]
    assert export_ids(audience, filters={"fields": {"missing": "x"}}) == []

    assert export_ids(audience, segment="vip-in") == ["10"]
    # Inline filters AND with the saved segment instead of replacing it.
    assert export_ids(audience, segment="vip-in", filters={"tags": ["beta"]}) == ["10"]
    assert export_ids(audience, segment="vip-in", filters={"optin": "out"}) == []
    assert export_ids(audience, segment="vip-in", filters={"q": "strasse"}) == ["10"]
    assert export_ids(audience, segment="vip-in", filters={"q": "bob"}) == []
    assert export_ids(audience, segment="vip-in", filters={"fields": {"active": False}}) == []

    before = export_contacts(audience)
    assert err_code(export_contacts, audience, segment="missing") == "not_found"
    assert err_code(export_contacts, audience, segment="bad key") == "invalid_contact"
    assert err_code(export_contacts, audience, filters={"bad": 1}) == "invalid_contact"
    assert err_code(export_contacts, audience, filters={"fields": {"score": None}}) == "invalid_contact"
    assert export_ids(audience, filters={"fields": {"score": True}}) == []
    assert export_contacts(audience) == before


def test_export_pages_past_internal_batch_with_and_without_q(store):
    ids = [f"{number:03d}" for number in range(100, 306)]
    with store.tx() as c:
        for igsid in ids:
            c.execute(
                "INSERT INTO contacts (igsid, username) VALUES (?, ?)",
                (igsid, f"user{igsid}"),
            )
        c.execute(
            "INSERT INTO contacts (igsid, username, deleted_at) VALUES (?, ?, ?)",
            ("150x", "user-gone", 5.0),
        )
    expected = sorted(ids)
    rows = csv_rows(export_contacts(store))
    assert [cells[0] for cells in rows[1:]] == expected
    assert len(expected) == 206
    assert export_ids(store, filters={"q": "user"}) == expected
    assert export_ids(store, filters={"q": "user", "optin": "unknown"}) == expected
    assert export_ids(store, filters={"q": "user-gone"}) == []
    assert export_ids(store, filters={"q": "USER2"}) == [i for i in expected if ("user" + i).find("user2") != -1]


def test_export_guards_formula_prefixes_only_on_profile_columns(store):
    setup_registry(store)
    create_contact(
        store, "1",
        {"username": "=1+1", "first_name": "  +cmd", "email": "-evil@example.com", "optin": "in"},
        now=1.0,
    )
    create_contact(
        store, "2",
        {"username": "@handle", "first_name": " - 1", "email": "  =SUM(A1)"},
        now=1.0,
    )
    with store.tx() as c:
        set_tag(c, "1", "vip", present=True, now=2.0)
        set_field(c, "1", "note", "=1+1", now=2.0)
        # Raw values exercise leading whitespace/control prefixes on export.
        c.execute(
            "INSERT INTO contacts (igsid, username, first_name, email) VALUES (?, ?, ?, ?)",
            ("3", "\t=1+1", "\u200b+2", "\ufeff-3"),
        )
        c.execute(
            "INSERT INTO contacts (igsid, username, first_name, email) VALUES (?, ?, ?, ?)",
            ("4", "\tabc", " normal ", "@safe@example.com"),
        )

    rows = csv_rows(export_contacts(store))
    by_id = {cells[0]: cells for cells in rows[1:]}
    assert by_id["1"][1:4] == ["'=1+1", "'  +cmd", "'-evil@example.com"]
    assert by_id["2"][1:4] == ["'@handle", "' - 1", "'  =SUM(A1)"]
    assert by_id["3"][1:4] == ["'\t=1+1", "'\u200b+2", "'\ufeff-3"]
    assert by_id["4"][1:4] == ["\tabc", " normal ", "'@safe@example.com"]
    # JSON cells never receive the apostrophe convention.
    assert by_id["1"][5] == '["vip"]'
    assert by_id["1"][6] == '{"note":"=1+1"}'
    assert by_id["2"][6] == "{}"


def test_formula_escape_roundtrips_through_import(tmp_path):
    src = Store(tmp_path / "src.db")
    dst = Store(tmp_path / "dst.db")
    try:
        for s in (src, dst):
            setup_registry(s)
        profiles = {
            "1": {"username": "=1+1", "first_name": "+cmd", "email": "-evil@example.com", "optin": "in"},
            "2": {"username": "  =SUM(A1)", "first_name": " - 1", "email": "@handle", "optin": "out"},
            "3": {"username": "'alice", "first_name": "'=1+1", "email": "'+mail"},
            "4": {"username": "'", "first_name": "''double", "email": "  normal"},
            "5": {"username": "a,b\"c", "first_name": "Ева", "email": "eva@example.com", "optin": "in"},
        }
        for igsid, profile in profiles.items():
            create_contact(src, igsid, profile, now=1.0)
        with src.tx() as c:
            set_tag(c, "1", "beta", present=True, now=2.0)
            set_tag(c, "1", "vip", present=True, now=2.0)
            set_field(c, "1", "note", "=1+1", now=2.0)
            set_field(c, "1", "score", 1.5, now=2.0)

        text = export_contacts(src)
        rows = csv_rows(text)
        by_id = {cells[0]: cells for cells in rows[1:]}
        assert by_id["1"][1:4] == ["'=1+1", "'+cmd", "'-evil@example.com"]
        assert by_id["2"][1:4] == ["'  =SUM(A1)", "' - 1", "'@handle"]
        assert by_id["3"][1:4] == ["''alice", "''=1+1", "''+mail"]
        assert by_id["4"][1:4] == ["''", "'''double", "  normal"]
        assert by_id["5"][1:4] == ["a,b\"c", "Ева", "eva@example.com"]
        assert by_id["1"][6] == '{"note":"=1+1","score":1.5}'

        assert import_contacts(dst, text, now=5.0) == {"created": 5, "updated": 0, "skipped_consent": []}
        for igsid, profile in profiles.items():
            got = get_contact(dst, igsid)
            for key in ("username", "first_name", "email"):
                assert got[key] == profile[key]
            assert got["optin"] == profile.get("optin", "unknown")
            assert got["last_user_action_at"] is None
        assert get_contact(dst, "1")["tags"] == ["beta", "vip"]
        assert get_contact(dst, "1")["fields"] == {"note": "=1+1", "score": 1.5}
    finally:
        src.close()
        dst.close()


# --------------------------------------------------------------------------- import create / merge

def test_import_creates_and_merges_profiles_tags_fields_and_counts(store):
    setup_registry(store)
    create_contact(
        store, "1",
        {"username": "old", "first_name": "Old", "email": "old@example.com", "optin": "in"},
        now=1.0,
    )
    with store.tx() as c:
        ensure_contact(c, "1", action_at=999.0)
        set_tag(c, "1", "vip", present=True, now=2.0)
        set_field(c, "1", "score", 7, now=2.0)
        set_field(c, "1", "note", "old note", now=2.0)

    text = csv_text([
        row("1", username="", first_name="New", email="", optin="unknown",
            tags=["beta"], fields={"note": "new note", "active": True}),
        row("2", username="Ева", first_name="Ева", email="eva@example.com", optin="in",
            tags=["vip", "beta"],
            fields={"note": "Привет", "score": 1.5, "active": True,
                    "born": "2024-02-29", "tier": "gold"}),
        row("3", optin="", tags=[], fields={}),
        row("4", username="olga", first_name="Olga", optin="out"),
    ])
    assert import_contacts(store, text, now=10.0) == {"created": 3, "updated": 1, "skipped_consent": []}

    merged = get_contact(store, "1")
    assert merged == {
        "id": "1",
        "username": "old",
        "first_name": "New",
        "email": "old@example.com",
        "last_user_action_at": 999.0,
        "optin": "in",
        "tags": ["beta", "vip"],
        "fields": {"active": True, "note": "new note", "score": 7},
    }
    assert store.q1(
        "SELECT optin, updated_at FROM contact_optins WHERE contact_id='1'"
    )[:] == ("in", 1.0)
    assert store.q1(
        "SELECT added_at FROM contact_tags WHERE contact_id='1' AND tag_key='vip'"
    )[0] == 2.0
    assert store.q1(
        "SELECT added_at FROM contact_tags WHERE contact_id='1' AND tag_key='beta'"
    )[0] == 10.0
    assert store.q1(
        "SELECT updated_at FROM contact_fields WHERE contact_id='1' AND field_key='score'"
    )[0] == 2.0
    assert store.q1(
        "SELECT updated_at FROM contact_fields WHERE contact_id='1' AND field_key='note'"
    )[0] == 10.0

    created = get_contact(store, "2")
    assert created == {
        "id": "2",
        "username": "Ева",
        "first_name": "Ева",
        "email": "eva@example.com",
        "last_user_action_at": None,
        "optin": "in",
        "tags": ["beta", "vip"],
        "fields": {
            "active": True,
            "born": "2024-02-29",
            "note": "Привет",
            "score": 1.5,
            "tier": "gold",
        },
    }
    assert store.q1(
        "SELECT optin, updated_at FROM contact_optins WHERE contact_id='2'"
    )[:] == ("in", 10.0)

    minimal = get_contact(store, "3")
    assert minimal == {
        "id": "3",
        "username": None,
        "first_name": None,
        "email": None,
        "last_user_action_at": None,
        "optin": "unknown",
        "tags": [],
        "fields": {},
    }
    assert store.q1("SELECT 1 FROM contact_optins WHERE contact_id='3'") is None

    out = get_contact(store, "4")
    assert out["username"] == "olga" and out["first_name"] == "Olga"
    assert out["email"] is None and out["optin"] == "out"
    assert out["last_user_action_at"] is None
    assert store.q1(
        "SELECT optin, updated_at FROM contact_optins WHERE contact_id='4'"
    )[:] == ("out", 10.0)

    # Re-importing the same ID counts as updated even when nothing changes.
    assert import_contacts(store, csv_text([row("3")]), now=20.0) == {
        "created": 0, "updated": 1, "skipped_consent": []
    }


def test_import_empty_tags_and_fields_do_not_remove_existing(store):
    setup_registry(store)
    create_contact(store, "1", {"username": "ann", "optin": "in"}, now=1.0)
    with store.tx() as c:
        set_tag(c, "1", "vip", present=True, now=2.0)
        set_tag(c, "1", "beta", present=True, now=2.0)
        set_field(c, "1", "note", "keep", now=2.0)
        set_field(c, "1", "score", 3, now=2.0)

    text = csv_text([
        row("1", username="", optin="", tags=[], fields={}),
    ])
    assert import_contacts(store, text, now=5.0) == {"created": 0, "updated": 1, "skipped_consent": []}
    got = get_contact(store, "1")
    assert got["username"] == "ann"
    assert got["optin"] == "in"
    assert got["tags"] == ["beta", "vip"]
    assert got["fields"] == {"note": "keep", "score": 3}

    text = csv_text([
        row("1", tags=["beta"], fields={"note": "changed"}),
    ])
    assert import_contacts(store, text, now=6.0) == {"created": 0, "updated": 1, "skipped_consent": []}
    got = get_contact(store, "1")
    assert got["tags"] == ["beta", "vip"]
    assert got["fields"] == {"note": "changed", "score": 3}


def test_import_consent_blank_and_unknown_preserve_explicit_uses_set_consent(store):
    create_contact(store, "1", {"optin": "in"}, now=1.0)
    create_contact(store, "2", {"optin": "out"}, now=2.0)
    create_contact(store, "3", {}, now=3.0)

    assert import_contacts(store, csv_text([
        row("1", optin=""), row("2", optin="unknown"), row("3", optin="in"),
    ]), now=5.0) == {"created": 0, "updated": 3, "skipped_consent": []}
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1'")[:] == ("in", 1.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='2'")[:] == ("out", 2.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='3'")[:] == ("in", 5.0)

    # Explicit same values keep the existing timestamp; blank leaves it untouched.
    assert import_contacts(store, csv_text([
        row("1", optin="in"), row("2", optin="out"), row("3", optin=""),
    ]), now=9.0) == {"created": 0, "updated": 3, "skipped_consent": []}
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1'")[:] == ("in", 1.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='2'")[:] == ("out", 2.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='3'")[:] == ("in", 5.0)

    assert import_contacts(store, csv_text([
        row("1", optin="out"), row("2", optin="in"),
    ]), now=20.0) == {"created": 0, "updated": 2, "skipped_consent": ["2"]}
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1'")[:] == ("out", 20.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='2'")[:] == ("out", 2.0)


def test_import_bom_and_header_only(store):
    assert import_contacts(store, csv_text([]), now=1.0) == {"created": 0, "updated": 0, "skipped_consent": []}
    assert import_contacts(store, csv_text([], bom=True), now=1.0) == {"created": 0, "updated": 0, "skipped_consent": []}
    text = csv_text([row("7", username="Иван", optin="in")], bom=True)
    assert import_contacts(store, text, now=2.0) == {"created": 1, "updated": 0, "skipped_consent": []}
    assert get_contact(store, "7")["username"] == "Иван"
    assert err_code(import_contacts, store, "\ufeff" + text, now=3.0) == "invalid_contact"
    assert get_contact(store, "7")["first_name"] is None


# --------------------------------------------------------------------------- import validation / atomicity

@pytest.mark.parametrize("text", [
    None, b"id,username,first_name,email,optin,tags,fields\r\n",
    123, ["id"],
])
def test_import_rejects_non_string_input(store, text):
    assert err_code(import_contacts, store, text, now=1.0) == "invalid_contact"


@pytest.mark.parametrize("text", [
    "", "\ufeff", "\r\n",
    ",".join(HEADER[:-1]) + "\r\n",
    ",".join(HEADER + ["extra"]) + "\r\n",
    ",".join(reversed(HEADER)) + "\r\n",
    "ID,username,first_name,email,optin,tags,fields\r\n",
    "id, username,first_name,email,optin,tags,fields\r\n",
    "id,username,first_name,email,optin,tags,fields,\r\n",
    "id,username,first_name,email,optin,tags,fields\rid,username,first_name,email,optin,tags,fields\r\n",
]
)
def test_import_rejects_bad_header(store, text):
    assert err_code(import_contacts, store, text, now=1.0) == "invalid_contact"


@pytest.mark.parametrize("bad_row", [
    ["1", "u", "f", "e", "", "[]"],
    ["1", "u", "f", "e", "", "[]", "{}", "extra"],
    [],
    ["1"],
])
def test_import_rejects_wrong_row_width(store, bad_row):
    text = csv_text([bad_row])
    assert err_code(import_contacts, store, text, now=1.0) == "invalid_contact"
    assert list(csv_rows(csv_text([])))[0] == HEADER
    assert get_contact(store, "1") is None


def test_import_rejects_blank_lines_and_malformed_csv(store):
    base = csv_text([row("1")])
    assert err_code(import_contacts, store, base + "\r\n", now=1.0) == "invalid_contact"
    assert err_code(import_contacts, store, base + "   \r\n", now=1.0) == "invalid_contact"
    malformed = ",".join(HEADER) + '\r\n1,"unterminated\r\n'
    assert err_code(import_contacts, store, malformed, now=1.0) == "invalid_contact"
    malformed2 = ",".join(HEADER) + '\r\n1,"abc"def,,,,"[]","{}"\r\n'
    assert err_code(import_contacts, store, malformed2, now=1.0) == "invalid_contact"
    assert get_contact(store, "1") is None


@pytest.mark.parametrize("igsid", [
    "", "abc", " 1", "1 ", "+1", "-1", "1.0", "١٢٣", "1" * 26,
])
def test_import_rejects_invalid_ids(store, igsid):
    text = csv_text([row(igsid)])
    assert err_code(import_contacts, store, text, now=1.0) == "invalid_contact"
    assert store.q("SELECT 1 FROM contacts") == []


@pytest.mark.parametrize("bad_row", [
    row("1", username="u" * 101),
    row("1", first_name="f" * 121),
    row("1", email="e" * 255),
    row("1", username="bad\nname"),
    row("1", first_name="bad\tname"),
    row("1", email="bad\x00mail"),
    row("1", username="bad\u200ename"),
    row("1", first_name="bad\u2028name"),
    row("1", optin="IN"),
    row("1", optin="in "),
    row("1", optin="out "),
    row("1", optin="yes"),
    row("1", optin="unknown "),
    row("1", optin="1"),
    row("1", username="ok", first_name="bad\rname"),
])
def test_import_rejects_invalid_profiles(store, bad_row):
    assert err_code(import_contacts, store, csv_text([bad_row]), now=1.0) == "invalid_contact"
    assert store.q("SELECT 1 FROM contacts") == []


@pytest.mark.parametrize("tags", [
    "", "{}", '"vip"', "1", "null", "true",
    '["vip",1]', "[true]", "[null]", '[["vip"]]', '["vip","vip"]',
    '["bad key"]', '["-bad"]', '["a' + "b" * 40 + '"]', '["vip",]',
    '["vip"] extra', '["vip\\ud800"]',
])
def test_import_rejects_malformed_tags_cell(store, tags):
    setup_registry(store)
    assert err_code(
        import_contacts, store, csv_text([row("1", tags=tags)]), now=1.0
    ) == "invalid_contact"
    assert store.q("SELECT 1 FROM contacts") == []


@pytest.mark.parametrize("fields", [
    "", "[]", '"x"', "1", "null", "true",
    '{"note":null}', '{"note":[]}', '{"note":{}}', '{"note":{"a":1}}',
    '{"note":"x","note":"y"}', '{"bad key":"x"}', '{"-bad":"x"}',
    '{"note":NaN}', '{"note":Infinity}', '{"note":-Infinity}',
    '{"score":1e400}', '{"note":"x",}', '{"note":"x"} extra',
])
def test_import_rejects_malformed_fields_cell(store, fields):
    setup_registry(store)
    code = err_code(
        import_contacts, store, csv_text([row("1", fields=fields)]), now=1.0
    )
    assert code == "invalid_contact"
    assert store.q("SELECT 1 FROM contacts") == []


@pytest.mark.parametrize("fields,code", [
    ({"missing_tag_field": "x"}, "not_found"),
    ({"note": 1}, "invalid_contact"),
    ({"note": True}, "invalid_contact"),
    ({"score": "1"}, "invalid_contact"),
    ({"score": True}, "invalid_contact"),
    ({"active": 1}, "invalid_contact"),
    ({"active": "true"}, "invalid_contact"),
    ({"born": "2024-02-30"}, "invalid_contact"),
    ({"born": "2024-2-1"}, "invalid_contact"),
    ({"born": 20240229}, "invalid_contact"),
    ({"tier": "bronze"}, "invalid_contact"),
    ({"tier": "GOLD"}, "invalid_contact"),
])
def test_import_rejects_registry_type_and_value_errors(store, fields, code):
    setup_registry(store)
    assert err_code(
        import_contacts, store, csv_text([row("1", fields=fields)]), now=1.0
    ) == code
    assert store.q("SELECT 1 FROM contacts") == []


def test_import_does_not_create_missing_registry_entries(store):
    assert err_code(
        import_contacts, store, csv_text([row("1", tags=["vip"])]), now=1.0
    ) == "not_found"
    assert err_code(
        import_contacts, store, csv_text([row("1", fields={"note": "x"})]), now=1.0
    ) == "not_found"
    assert list_tags(store) == []
    assert list_fields(store) == []
    assert store.q("SELECT 1 FROM contacts") == []


def test_import_rejects_tombstones_and_rolls_back_whole_batch(store):
    setup_registry(store)
    create_contact(store, "9", {"username": "gone"}, now=1.0)
    delete_contact(store, "9", now=2.0)
    text = csv_text([
        row("1", username="new1", optin="in", tags=["vip"], fields={"note": "x"}),
        row("9", username="resurrect", optin="out"),
    ])
    assert err_code(import_contacts, store, text, now=3.0) == "not_found"
    assert get_contact(store, "1") is None
    assert get_contact(store, "9") is None
    assert store.q1("SELECT username, deleted_at FROM contacts WHERE igsid='9'")[:] == (None, 2.0)
    assert store.q("SELECT 1 FROM contact_tags") == []
    assert store.q("SELECT 1 FROM contact_fields") == []
    assert store.q("SELECT 1 FROM contact_optins") == []


def test_import_rejects_duplicate_ids_and_writes_nothing(store):
    setup_registry(store)
    text = csv_text([
        row("1", username="first", tags=["vip"]),
        row("2", username="second"),
        row("1", username="again", fields={"note": "x"}),
    ])
    assert err_code(import_contacts, store, text, now=1.0) == "conflict"
    assert store.q("SELECT 1 FROM contacts") == []
    assert store.q("SELECT 1 FROM contact_tags") == []
    assert store.q("SELECT 1 FROM contact_fields") == []


@pytest.mark.parametrize("bad_row,code", [
    (row("2", username="bad\nname"), "invalid_contact"),
    (row("2", tags='{"vip":true}'), "invalid_contact"),
    (row("2", tags=["missing"]), "not_found"),
    (row("2", tags=["vip", "vip"]), "invalid_contact"),
    (row("2", fields={"missing": 1}), "not_found"),
    (row("2", fields={"note": 123}), "invalid_contact"),
    (row("2", fields={"score": "many"}), "invalid_contact"),
    (row("2", fields={"active": "yes"}), "invalid_contact"),
    (row("2", optin="bad"), "invalid_contact"),
])
def test_import_validates_every_row_before_writing(store, bad_row, code):
    setup_registry(store)
    create_contact(store, "5", {"username": "existing", "optin": "in"}, now=1.0)
    with store.tx() as c:
        set_tag(c, "5", "vip", present=True, now=2.0)
        set_field(c, "5", "note", "keep", now=2.0)
    text = csv_text([
        row("1", username="new", optin="out", tags=["beta"], fields={"note": "hello"}),
        row("5", username="changed", optin="out", tags=["beta"], fields={"note": "changed"}),
        bad_row,
    ])
    assert err_code(import_contacts, store, text, now=3.0) == code
    assert get_contact(store, "1") is None
    assert get_contact(store, "5") == {
        "id": "5",
        "username": "existing",
        "first_name": None,
        "email": None,
        "last_user_action_at": None,
        "optin": "in",
        "tags": ["vip"],
        "fields": {"note": "keep"},
    }
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='5'")[:] == ("in", 1.0)
    assert store.q1("SELECT updated_at FROM contact_fields WHERE contact_id='5' AND field_key='note'")[0] == 2.0


def test_import_write_failure_rolls_back_entire_batch(store):
    setup_registry(store)
    with store.tx() as c:
        c.execute(
            "CREATE TRIGGER block_beta BEFORE INSERT ON contact_tags "
            "WHEN NEW.tag_key = 'beta' BEGIN SELECT RAISE(ABORT, 'blocked'); END"
        )
    text = csv_text([
        row("1", username="one", optin="in", tags=["vip"], fields={"note": "n1"}),
        row("2", username="two", optin="out", tags=["beta"], fields={"note": "n2"}),
    ])
    with pytest.raises(sqlite3.IntegrityError):
        import_contacts(store, text, now=5.0)
    assert store.q("SELECT 1 FROM contacts") == []
    assert store.q("SELECT 1 FROM contact_tags") == []
    assert store.q("SELECT 1 FROM contact_fields") == []
    assert store.q("SELECT 1 FROM contact_optins") == []


def test_import_does_not_touch_last_user_action_at(store):
    setup_registry(store)
    create_contact(store, "1", {"username": "old", "optin": "in"}, now=1.0)
    with store.tx() as c:
        ensure_contact(c, "1", action_at=777.0)
        set_consent(c, "1", "out", now=50.0)
    text = csv_text([
        row("1", username="new", optin="in", tags=["vip"], fields={"note": "x"}),
        row("2", username="fresh"),
    ])
    assert import_contacts(store, text, now=10.0) == {"created": 1, "updated": 1, "skipped_consent": ["1"]}
    assert get_contact(store, "1")["last_user_action_at"] == 777.0
    assert get_contact(store, "2")["last_user_action_at"] is None
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1'")[:] == ("out", 50.0)


def test_import_accepts_unicode_and_strict_canonical_values(store):
    setup_registry(store)
    text = csv_text([
        row("001", username="Üser", first_name="Ёлка", email="юзер@example.com",
            optin="in", tags=["vip"],
            fields={"note": "Привет, мир", "score": 2, "active": False,
                    "born": "2024-02-29", "tier": "silver"}),
        row("2", username="emoji😀", optin="out",
            fields={"note": "line\nbreak", "score": 2.5}),
    ])
    assert import_contacts(store, text, now=7.0) == {"created": 2, "updated": 0, "skipped_consent": []}
    first = get_contact(store, "001")
    assert first["username"] == "Üser" and first["first_name"] == "Ёлка"
    assert first["email"] == "юзер@example.com"
    assert first["tags"] == ["vip"]
    assert first["fields"] == {
        "active": False,
        "born": "2024-02-29",
        "note": "Привет, мир",
        "score": 2,
        "tier": "silver",
    }
    second = get_contact(store, "2")
    assert second["username"] == "emoji😀"
    assert second["fields"]["note"] == "line\nbreak"
    assert second["fields"]["score"] == 2.5


# --------------------------------------------------------------------------- bounds

def test_import_row_count_limit_boundaries(store):
    rows = [row(f"{i:05d}") for i in range(5001)]
    assert err_code(import_contacts, store, csv_text(rows), now=1.0) == "invalid_contact"
    assert store.q("SELECT 1 FROM contacts") == []

    rows = rows[:5000]
    assert import_contacts(store, csv_text(rows), now=2.0) == {
        "created": 5000, "updated": 0, "skipped_consent": []
    }
    assert store.q1("SELECT COUNT(*) FROM contacts")[0] == 5000
    assert get_contact(store, "00000") is not None
    assert get_contact(store, "04999") is not None
    assert get_contact(store, "05000") is None
