from __future__ import annotations

import json
import sqlite3

import pytest

from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    ensure_contact,
    get_contact,
    is_stop,
    opted_out,
    set_consent,
    update_contact,
)
from dmtrigger.migrations import casefold
from dmtrigger.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "contacts.db")
    yield s
    s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


# --------------------------------------------------------------------------- STOP

@pytest.mark.parametrize("text", [
    "stop", "STOP", "Stop", " stop ", "\tstop\n", "\u00a0stop\u00a0",
    "стоп", "СТОП", "СтОп", " стоп ", "\tСТОП\n",
    "Stop.", "stop!", "stop,", "стоп,", "стоп.", "(stop)", "stop-", "stop \U0001f6d1", "\u26d4\ufe0fСТОП!!!", "\uff33\uff34\uff2f\uff30",
    "STOP please", "stop, please", "stop stop", "stop now", "STOP\nnow", "стоп пожалуйста", "stop all",
    "unsubscribe", "Unsubscribe me", "Отписаться", "отпишись", "отписка", "Стоп рассылка",
    "parar", "PARAR", "Pare", "basta", "cancelar", "parar por favor",
    "Cancelar!", "cancelar por favor", "cancelar suscripción", "cancelar inscrição",
    "abmelden", "Abmelden!", "beenden", "abmelden bitte",
])
def test_is_stop_accepts_stop_words_with_punctuation_and_up_to_two_more_words(text):
    assert is_stop(text) is True


@pytest.mark.parametrize("text", [
    "", " ", "!", "please stop", "пожалуйста стоп",
    "don't stop sending", "don't stop", "stop sending me this right now please", "stop it right now",
    "non-stop", "stop-motion",
    "stopp", "stops", "sto", "стопп", "сстоп", "s t o p", "стoп",
    "quiero parar esto", "ich will abmelden", "não quero parar agora",
    "cancelar cita", "cancelar mi reserva", "cancelar pedido", "quero cancelar o pedido",
    None, 123, ["stop"],
])
def test_is_stop_rejects_phrases_punctuation_and_fuzzy(text):
    assert is_stop(text) is False


# --------------------------------------------------------------- errors & helpers

def test_contact_error_is_value_error_with_string_codes(store):
    with pytest.raises(ContactError) as ei:
        ensure_contact(store._con, "not-an-id")
    assert isinstance(ei.value, ValueError)
    assert ei.value.code == "invalid_contact"

    with pytest.raises(ContactError) as ei:
        update_contact(store, "999", {"username": "x"}, now=1)
    assert ei.value.code == "not_found" and isinstance(ei.value, ValueError)

    with store.tx() as c:
        ensure_contact(c, "123")
    with pytest.raises(ContactError) as ei:
        create_contact(store, "123", {}, now=1)
    assert ei.value.code == "conflict" and isinstance(ei.value, ValueError)


def test_connection_helpers_do_not_open_or_commit_transactions(store):
    # Normal use: caller's transaction commits the helper work.
    with store.tx() as c:
        ensure_contact(c, "201", username="alice", action_at=10.0)
        set_consent(c, "201", "out", now=11.0)
    assert store.q1("SELECT username, last_user_action_at FROM contacts WHERE igsid='201'")[:] == ("alice", 10.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='201'")[:] == ("out", 11.0)
    assert opted_out(store._con, "201") is True

    # Caller rollback also rolls back helper writes: they never committed themselves.
    with pytest.raises(RuntimeError):
        with store.tx() as c:
            ensure_contact(c, "202", username="bob", action_at=20.0)
            set_consent(c, "202", "in", now=21.0)
            raise RuntimeError("outer rollback")
    assert store.q1("SELECT 1 FROM contacts WHERE igsid='202'") is None
    assert store.q1("SELECT 1 FROM contact_optins WHERE contact_id='202'") is None

    # Helpers also work on a plain sqlite3 connection with tuple rows.
    raw = sqlite3.connect(store.path, isolation_level=None)
    raw.create_function("casefold", 1, casefold, deterministic=True)
    try:
        raw.execute("BEGIN IMMEDIATE")
        ensure_contact(raw, "203", username="carol", action_at=30.0)
        set_consent(raw, "203", "in", now=31.0)
        raw.execute("COMMIT")
        assert opted_out(raw, "203") is False
    finally:
        raw.close()
    assert get_contact(store, "203")["username"] == "carol"


# --------------------------------------------------------------- ensure_contact

@pytest.mark.parametrize("bad_id", [
    "", " ", "abc", "12a", "a12", " 123", "123 ", "+123", "-123", "12.3", "1" * 26,
    "١٢٣", "１２３", "123\n", 123, None, b"123",
])
def test_ensure_contact_validates_id(store, bad_id):
    assert err_code(ensure_contact, store._con, bad_id) == "invalid_contact"
    assert store.q("SELECT * FROM contacts") == []


@pytest.mark.parametrize("good_id", ["1", "1234567890123456789012345"])
def test_ensure_contact_accepts_1_to_25_ascii_digits(store, good_id):
    with store.tx() as c:
        ensure_contact(c, good_id)
    assert store.q1("SELECT igsid FROM contacts WHERE igsid=?", (good_id,))[0] == good_id


def test_ensure_contact_validates_username_when_provided(store):
    assert err_code(ensure_contact, store._con, "1", username="x" * 101) == "invalid_contact"
    for bad in ("bad\nname", "bad\x00", "bad\t", "bad\x7f", "bad\x85"):
        assert err_code(ensure_contact, store._con, "1", username=bad) == "invalid_contact"
    with store.tx() as c:
        ensure_contact(c, "1", username="x" * 100)
    assert store.q1("SELECT length(username) FROM contacts WHERE igsid='1'")[0] == 100


def test_ensure_contact_upsert_username_only_and_max_timestamp(store):
    with store.tx() as c:
        ensure_contact(c, "301", username="alice", action_at=100.0)
    row = store.q1("SELECT username, first_name, email, last_user_action_at, deleted_at FROM contacts WHERE igsid='301'")
    assert row[:] == ("alice", None, None, 100.0, None)

    # None username does not erase the stored username; older timestamp does not win.
    with store.tx() as c:
        ensure_contact(c, "301", username=None, action_at=90.0)
    assert store.q1("SELECT username, last_user_action_at FROM contacts WHERE igsid='301'")[:] == ("alice", 100.0)

    # Provided username replaces it; newer timestamp wins.
    with store.tx() as c:
        ensure_contact(c, "301", username="bob", action_at=150.0)
    assert store.q1("SELECT username, last_user_action_at FROM contacts WHERE igsid='301'")[:] == ("bob", 150.0)

    # Null action_at preserves the old timestamp (does not turn it into zero or clear it).
    with store.tx() as c:
        ensure_contact(c, "301", username="carol", action_at=None)
    assert store.q1("SELECT username, last_user_action_at FROM contacts WHERE igsid='301'")[:] == ("carol", 150.0)

    # New nullable values stay NULL; 0.0 is a real timestamp, not NULL.
    with store.tx() as c:
        ensure_contact(c, "302")
    assert store.q1("SELECT username, last_user_action_at FROM contacts WHERE igsid='302'")[:] == (None, None)
    with store.tx() as c:
        ensure_contact(c, "303", action_at=0.0)
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='303'")[0] == 0.0
    with store.tx() as c:
        ensure_contact(c, "303", action_at=None)
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='303'")[0] == 0.0
    with store.tx() as c:
        ensure_contact(c, "302", action_at=50.0)
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='302'")[0] == 50.0

    # Only username/timestamp columns are touched; profile columns untouched.
    assert store.q1("SELECT first_name, email FROM contacts WHERE igsid='301'")[:] == (None, None)


def test_ensure_contact_never_resurrects_tombstone(store):
    created = create_contact(store, "401", {
        "username": "old", "first_name": "Old", "email": "old@example.com", "optin": "in",
    }, now=50.0)
    assert created["id"] == "401"
    assert delete_contact(store, "401", now=100.0) is True
    before = store.q1("SELECT * FROM contacts WHERE igsid='401'")[:]
    assert before[1:6] == (None, None, None, None, 100.0)  # username, names, last_user_action_at, deleted_at

    with store.tx() as c:
        ensure_contact(c, "401", username="new", action_at=200.0)
    after = store.q1("SELECT * FROM contacts WHERE igsid='401'")[:]
    assert after == before
    assert get_contact(store, "401") is None
    assert opted_out(store._con, "401") is True

    # A different missing ID is still created normally.
    with store.tx() as c:
        ensure_contact(c, "402", username="fresh", action_at=300.0)
    assert store.q1("SELECT username, last_user_action_at, deleted_at FROM contacts WHERE igsid='402'")[:] == (
        "fresh", 300.0, None)


# --------------------------------------------------------------- consent / opt-out

def test_opted_out_missing_tombstone_explicit_and_unknown(store):
    # Missing row is opted out (fail closed).
    assert opted_out(store._con, "500") is True
    assert opted_out(store._con, "invalid-id") is True

    # Live row with unknown consent is not explicitly opted out.
    with store.tx() as c:
        ensure_contact(c, "501", username="u")
    assert store.q1("SELECT 1 FROM contact_optins WHERE contact_id='501'") is None
    assert opted_out(store._con, "501") is False

    with store.tx() as c:
        set_consent(c, "501", "in", now=10.0)
    assert opted_out(store._con, "501") is False

    with store.tx() as c:
        set_consent(c, "501", "out", now=20.0)
    assert opted_out(store._con, "501") is True

    # Tombstone is opted out regardless of prior consent.
    create_contact(store, "502", {"optin": "in"}, now=1.0)
    assert opted_out(store._con, "502") is False
    delete_contact(store, "502", now=2.0)
    assert opted_out(store._con, "502") is True


def test_set_consent_validation_timestamp_and_repeat(store):
    assert err_code(set_consent, store._con, "bad", "in", now=1) == "invalid_contact"
    with store.tx() as c:
        ensure_contact(c, "601")
    for bad in ("IN", "Out", "yes", "", None, 1, True):
        assert err_code(set_consent, store._con, "601", bad, now=1) == "invalid_contact"
    assert err_code(set_consent, store._con, "999", "in", now=1) == "not_found"

    with store.tx() as c:
        set_consent(c, "601", "in", now=100.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='601'")[:] == ("in", 100.0)

    # Repeating the same choice keeps the original timestamp, even with a later now.
    with store.tx() as c:
        set_consent(c, "601", "in", now=200.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='601'")[:] == ("in", 100.0)

    with store.tx() as c:
        set_consent(c, "601", "out", now=300.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='601'")[:] == ("out", 300.0)
    with store.tx() as c:
        set_consent(c, "601", "out", now=400.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='601'")[:] == ("out", 300.0)

    # Changing back updates the timestamp again.
    with store.tx() as c:
        set_consent(c, "601", "in", now=500.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='601'")[:] == ("in", 500.0)

    # Tombstoned contacts reject consent changes and keep prior consent rows.
    create_contact(store, "602", {"optin": "out"}, now=10.0)
    delete_contact(store, "602", now=20.0)
    assert err_code(set_consent, store._con, "602", "in", now=30.0) == "not_found"
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='602'")[:] == ("out", 10.0)


# --------------------------------------------------------------- create / update / get / delete

def test_create_contact_shape_and_defaults(store):
    res = create_contact(store, "701", {
        "username": "alice", "first_name": "Alice", "email": "alice@example.com", "optin": "in",
    }, now=123.5)
    assert res == {
        "id": "701",
        "username": "alice",
        "first_name": "Alice",
        "email": "alice@example.com",
        "last_user_action_at": None,
        "optin": "in",
        "tags": [],
        "fields": {},
    }
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='701'")[0] is None
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='701'")[:] == ("in", 123.5)

    minimal = create_contact(store, "702", {}, now=1.0)
    assert minimal == {
        "id": "702", "username": None, "first_name": None, "email": None,
        "last_user_action_at": None, "optin": "unknown", "tags": [], "fields": {},
    }
    assert store.q1("SELECT 1 FROM contact_optins WHERE contact_id='702'") is None

    explicit_null = create_contact(store, "703", {
        "username": None, "first_name": None, "email": None,
    }, now=2.0)
    assert explicit_null["optin"] == "unknown"
    assert explicit_null["username"] is None and explicit_null["first_name"] is None
    assert explicit_null["email"] is None

    out = create_contact(store, "704", {"optin": "out"}, now=3.0)
    assert out["optin"] == "out"
    assert opted_out(store._con, "704") is True


@pytest.mark.parametrize("profile", [
    None, [], "x", 1,
    {"last_user_action_at": 999.0}, {"last_user_action_at": None},
    {"id": "999"}, {"tags": []}, {"fields": {}}, {"deleted_at": 1.0}, {"unknown": "x"},
    {"username": 123}, {"first_name": True}, {"email": ["a"]}, {"username": b"alice"},
    {"username": "a" * 101}, {"first_name": "a" * 121}, {"email": "a" * 255},
    {"username": "bad\nname"}, {"first_name": "bad\x00"}, {"email": "a\x1fb@example.com"},
    {"email": "a\x7fb@example.com"}, {"username": "bad\tname"}, {"first_name": "bad\r"},
    {"username": "bad\u202ename"}, {"email": "a\u200bb@example.com"}, {"first_name": "a\u2028b"},
    {"optin": "IN"}, {"optin": "out "}, {"optin": None}, {"optin": 1}, {"optin": "yes"},
])
def test_create_and_update_reject_invalid_profiles(store, profile):
    assert err_code(create_contact, store, "801", profile, now=1.0) == "invalid_contact"
    assert store.q1("SELECT 1 FROM contacts WHERE igsid='801'") is None

    create_contact(store, "802", {"username": "keep", "optin": "in"}, now=1.0)
    before = get_contact(store, "802")
    assert err_code(update_contact, store, "802", profile, now=2.0) == "invalid_contact"
    assert get_contact(store, "802") == before
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='802'")[:] == ("in", 1.0)


def test_profile_length_boundaries_accepted(store):
    res = create_contact(store, "811", {
        "username": "u" * 100,
        "first_name": "f" * 120,
        "email": "e" * 254,
    }, now=1.0)
    assert len(res["username"]) == 100 and len(res["first_name"]) == 120 and len(res["email"]) == 254


def test_create_rejects_duplicates_including_tombstones(store):
    first = create_contact(store, "821", {"username": "alice"}, now=1.0)
    assert err_code(create_contact, store, "821", {"username": "bob"}, now=2.0) == "conflict"
    assert get_contact(store, "821") == first
    assert delete_contact(store, "821", now=3.0) is True
    assert err_code(create_contact, store, "821", {"username": "bob"}, now=4.0) == "conflict"
    row = store.q1("SELECT username, deleted_at FROM contacts WHERE igsid='821'")
    assert row[:] == (None, 3.0)
    assert get_contact(store, "821") is None


def test_update_contact_patch_preserves_absent_and_clears_explicit_null(store):
    created = create_contact(store, "831", {
        "username": "alice", "first_name": "Alice", "email": "alice@example.com", "optin": "in",
    }, now=100.0)
    with store.tx() as c:
        ensure_contact(c, "831", action_at=555.0)

    # Empty PATCH changes nothing.
    same = update_contact(store, "831", {}, now=150.0)
    assert same["username"] == "alice" and same["first_name"] == "Alice"
    assert same["email"] == "alice@example.com" and same["last_user_action_at"] == 555.0
    assert same["optin"] == "in"
    assert store.q1("SELECT updated_at FROM contact_optins WHERE contact_id='831'")[0] == 100.0

    # Explicit null clears only that field; omitted fields stay.
    cleared = update_contact(store, "831", {"username": None}, now=160.0)
    assert cleared["username"] is None
    assert cleared["first_name"] == "Alice"
    assert cleared["email"] == "alice@example.com"
    assert cleared["last_user_action_at"] == 555.0
    assert cleared["optin"] == "in"

    # Changing one field preserves the others and the trusted window.
    changed = update_contact(store, "831", {"first_name": "Bob"}, now=170.0)
    assert changed["username"] is None and changed["first_name"] == "Bob"
    assert changed["email"] == "alice@example.com"
    assert changed["last_user_action_at"] == 555.0

    # Optin PATCH follows set_consent timestamp rules.
    out = update_contact(store, "831", {"optin": "out"}, now=200.0)
    assert out["optin"] == "out"
    assert store.q1("SELECT updated_at FROM contact_optins WHERE contact_id='831'")[0] == 200.0
    update_contact(store, "831", {"optin": "out"}, now=250.0)
    assert store.q1("SELECT updated_at FROM contact_optins WHERE contact_id='831'")[0] == 200.0
    # Nobody but the person takes an opt-out back, and the refused PATCH changes nothing else.
    before = get_contact(store, "831")
    assert err_code(update_contact, store, "831", {"email": None, "optin": "in"}, now=300.0) == "conflict"
    assert get_contact(store, "831") == before
    assert store.q1("SELECT updated_at FROM contact_optins WHERE contact_id='831'")[0] == 200.0


def test_create_update_get_reject_invalid_ids_and_missing_deleted(store):
    assert err_code(create_contact, store, "bad", {}, now=1.0) == "invalid_contact"
    assert err_code(update_contact, store, "bad", {}, now=1.0) == "invalid_contact"
    assert err_code(get_contact, store, "bad") == "invalid_contact"
    assert err_code(delete_contact, store, "bad", now=1.0) == "invalid_contact"
    for bad in ("", "1" * 26, "12 3", "١٢٣", 123):
        assert err_code(update_contact, store, bad, {}, now=1.0) == "invalid_contact"
        assert err_code(get_contact, store, bad) == "invalid_contact"
        assert err_code(delete_contact, store, bad, now=1.0) == "invalid_contact"

    assert get_contact(store, "999") is None
    assert err_code(update_contact, store, "999", {"username": "x"}, now=1.0) == "not_found"
    assert delete_contact(store, "999", now=1.0) is False

    create_contact(store, "841", {"username": "gone"}, now=1.0)
    delete_contact(store, "841", now=2.0)
    assert get_contact(store, "841") is None
    assert err_code(update_contact, store, "841", {"username": "x"}, now=3.0) == "not_found"
    assert delete_contact(store, "841", now=4.0) is False


def test_get_contact_shape_tags_sorted_and_fields_decoded(store):
    create_contact(store, "851", {
        "username": "alice", "first_name": "Alice", "email": "alice@example.com", "optin": "out",
    }, now=10.0)
    with store.tx() as c:
        ensure_contact(c, "851", action_at=777.0)
        for key, name in (("beta", "Beta"), ("alpha", "Alpha"), ("gamma", "Gamma")):
            c.execute("INSERT INTO tags (key, name) VALUES (?, ?)", (key, name))
        c.execute("INSERT INTO contact_tags (contact_id, tag_key, added_at) VALUES (?, ?, ?)",
                  ("851", "beta", 2.0))
        c.execute("INSERT INTO contact_tags (contact_id, tag_key, added_at) VALUES (?, ?, ?)",
                  ("851", "alpha", 1.0))
        for key, name, kind in (("tier", "Tier", "text"), ("score", "Score", "number"),
                                ("flag", "Flag", "bool"), ("empty", "Empty", "text"),
                                ("obj", "Obj", "text"), ("raw", "Raw", "text")):
            c.execute("INSERT INTO custom_fields (key, name, type, options) VALUES (?, ?, ?, '[]')",
                      (key, name, kind))
        rows = [
            ("tier", json.dumps("VIP")),
            ("score", json.dumps(42)),
            ("flag", json.dumps(True)),
            ("empty", json.dumps(None)),
            ("obj", json.dumps({"a": [1, 2]})),
            ("raw", "not json"),
        ]
        for i, (key, value) in enumerate(rows):
            c.execute("INSERT INTO contact_fields (contact_id, field_key, value, updated_at) VALUES (?, ?, ?, ?)",
                      ("851", key, value, 100.0 + i))

    contact = get_contact(store, "851")
    assert contact == {
        "id": "851",
        "username": "alice",
        "first_name": "Alice",
        "email": "alice@example.com",
        "last_user_action_at": 777.0,
        "optin": "out",
        "tags": ["alpha", "beta"],
        "fields": {
            "tier": "VIP", "score": 42, "flag": True, "empty": None,
            "obj": {"a": [1, 2]}, "raw": "not json",
        },
    }
    # tags are sorted keys even if inserted in another order
    assert contact["tags"] == sorted(contact["tags"])
    # result is JSON-serializable shape
    json.dumps(contact)


def test_delete_tombstone_clears_pii_keeps_window_and_history(store):
    create_contact(store, "861", {
        "username": "alice", "first_name": "Alice", "email": "alice@example.com", "optin": "in",
    }, now=50.0)
    with store.tx() as c:
        ensure_contact(c, "861", action_at=900.0)
        c.execute("INSERT INTO tags (key, name) VALUES ('vip', 'VIP')")
        c.execute("INSERT INTO contact_tags (contact_id, tag_key, added_at) VALUES ('861', 'vip', 60.0)")
        c.execute("INSERT INTO custom_fields (key, name, type, options) VALUES ('tier', 'Tier', 'text', '[]')")
        c.execute("INSERT INTO contact_fields (contact_id, field_key, value, updated_at)"
                  " VALUES ('861', 'tier', '\"gold\"', 61.0)")

    assert delete_contact(store, "861", now=1000.0) is True
    row = store.q1("SELECT igsid, username, first_name, email, last_user_action_at, deleted_at"
                   " FROM contacts WHERE igsid='861'")
    assert row[:] == ("861", None, None, None, 900.0, 1000.0)
    # consent and linked history remain
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='861'")[:] == ("in", 50.0)
    assert store.q1("SELECT tag_key FROM contact_tags WHERE contact_id='861'")[0] == "vip"
    assert store.q1("SELECT value FROM contact_fields WHERE contact_id='861'")[0] == '"gold"'

    # Idempotent: second delete is false and does not move deleted_at.
    assert delete_contact(store, "861", now=2000.0) is False
    assert store.q1("SELECT deleted_at FROM contacts WHERE igsid='861'")[0] == 1000.0
    assert store.q1("SELECT username, first_name, email FROM contacts WHERE igsid='861'")[:] == (None, None, None)
    assert get_contact(store, "861") is None
    assert opted_out(store._con, "861") is True


def test_contacts_persist_across_store_reopen(tmp_path):
    path = tmp_path / "persist.db"
    s = Store(path)
    try:
        create_contact(s, "871", {
            "username": "alice", "first_name": "Alice", "email": "alice@example.com", "optin": "in",
        }, now=10.0)
        update_contact(s, "871", {"first_name": "Alicia", "optin": "out"}, now=20.0)
    finally:
        s.close()
    s = Store(path)
    try:
        c = get_contact(s, "871")
        assert c["username"] == "alice" and c["first_name"] == "Alicia"
        assert c["optin"] == "out"
        assert opted_out(s._con, "871") is True
    finally:
        s.close()


def test_new_contacts_register_one_arrival(tmp_path):
    db = Store(tmp_path / "arrivals.db")
    try:
        with db.tx() as c:
            ensure_contact(c, "501", action_at=90.0, now=100.0)
            ensure_contact(c, "501", action_at=190.0, now=200.0)
            ensure_contact(c, "502", action_at=300.0)
        create_contact(db, "503", {}, now=400.0)
        delete_contact(db, "501", now=500.0)
        with db.tx() as c:
            ensure_contact(c, "501", now=600.0)
        rows = db.q("SELECT contact_id, at FROM contact_arrivals ORDER BY contact_id")
        assert [tuple(row) for row in rows] == [("501", 100.0), ("502", 300.0), ("503", 400.0)]
    finally:
        db.close()
