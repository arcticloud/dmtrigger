from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest
from conftest import silent

from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    ensure_contact,
)
from dmtrigger.inbox import (
    add_note,
    create_thread,
    ensure_thread,
    get_thread,
    list_messages,
    list_notes,
    list_threads,
    record_inbound,
    update_thread,
)
from dmtrigger.migrations import TARGET_VERSION
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1
MAX_THREAD_ID = (1 << 63) - 1


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "inbox.db")
    yield s
    s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def add_contact(store: Store, igsid: str, *, action_at: float | None = None,
                optin: str | None = None) -> None:
    create_contact(store, igsid, {"optin": optin} if optin is not None else {}, now=1.0)
    if action_at is not None:
        with store.tx() as c:
            ensure_contact(c, igsid, action_at=action_at)


# --------------------------------------------------------------------------- schema


def test_inbox_uses_real_v2_schema_tables_and_columns(store):
    assert store.q1("SELECT value FROM meta WHERE key='schema'")[0] == TARGET_VERSION
    assert [r[1] for r in store.q("PRAGMA table_info(threads)")] == [
        "id", "contact_id", "status", "assignee", "automation_paused_until",
        "automation_paused_forever", "created_at", "updated_at",
    ]
    assert [r[1] for r in store.q("PRAGMA table_info(messages)")] == [
        "id", "thread_id", "direction", "author_type", "text", "payload",
        "external_id", "job_id", "status", "created_at", "media",
    ]
    assert [r[1] for r in store.q("PRAGMA table_info(thread_notes)")] == [
        "id", "thread_id", "body", "created_at",
    ]
    assert store.q("PRAGMA foreign_key_check") == []

    add_contact(store, "1001")
    with store.tx() as c:
        tid = ensure_thread(c, "1001", now=10.0)
        assert record_inbound(
            c, "1001", external_id="dm:real", text="hello", now=11.0
        ) is True
    note = add_note(store, tid, "body", now=12.0)
    assert store.q1("SELECT COUNT(*) FROM threads")[0] == 1
    assert store.q1("SELECT COUNT(*) FROM messages WHERE thread_id=?", (tid,))[0] == 1
    assert store.q1("SELECT COUNT(*) FROM thread_notes WHERE thread_id=?", (tid,))[0] == 1
    assert note["thread_id"] == tid
    assert store.q("PRAGMA foreign_key_check") == []


# --------------------------------------------------------------------------- errors


def test_inbox_errors_reuse_contact_error_codes(store):
    add_contact(store, "1")
    assert err_code(create_thread, store, "999", now=1.0) == "not_found"
    assert err_code(create_thread, store, "missing", now=1.0) == "invalid_contact"
    with pytest.raises(ContactError) as ei:
        get_thread(store, 999)
    assert isinstance(ei.value, ValueError)
    assert ei.value.code == "not_found"


# --------------------------------------------------------------------------- ensure_thread


def test_ensure_thread_creates_open_thread_idempotent_and_never_modifies_existing(store):
    add_contact(store, "101")
    with store.tx() as c:
        tid = ensure_thread(c, "101", now=100.0)
    assert type(tid) is int and tid > 0
    assert store.q1(
        "SELECT contact_id, status, assignee, automation_paused_until, "
        "automation_paused_forever, created_at, updated_at FROM threads WHERE id=?",
        (tid,),
    )[:] == ("101", "open", None, None, 0, 100.0, 100.0)

    with store.tx() as c:
        c.execute(
            "UPDATE threads SET status='snoozed', assignee='ops', "
            "automation_paused_until=250.0, automation_paused_forever=1, "
            "updated_at=123.0 WHERE id=?",
            (tid,),
        )
        assert ensure_thread(c, "101", now=999.0) == tid
    assert store.q1(
        "SELECT contact_id, status, assignee, automation_paused_until, "
        "automation_paused_forever, created_at, updated_at FROM threads WHERE id=?",
        (tid,),
    )[:] == ("101", "snoozed", "ops", 250.0, 1, 100.0, 123.0)
    assert store.q1("SELECT COUNT(*) FROM threads")[0] == 1


@pytest.mark.parametrize("bad_id", [
    "", " ", "abc", "12a", " 101", "101 ", "+1", "-1", "1.0", "1" * 26,
    "١٢٣", "１２３", "1\n", 1, None, True, b"1",
])
def test_ensure_thread_validates_contact_id(store, bad_id):
    assert err_code(ensure_thread, store._con, bad_id, now=1.0) == "invalid_contact"
    assert store.q("SELECT * FROM threads") == []


def test_ensure_thread_requires_live_contact_and_skips_tombstones(store):
    assert err_code(ensure_thread, store._con, "999", now=1.0) == "not_found"
    assert store.q("SELECT * FROM threads") == []

    add_contact(store, "103")
    with store.tx() as c:
        tid = ensure_thread(c, "103", now=10.0)
    delete_contact(store, "103", now=20.0)
    before = store.q1("SELECT * FROM threads WHERE id=?", (tid,))[:]
    assert err_code(ensure_thread, store._con, "103", now=30.0) == "not_found"
    assert store.q1("SELECT * FROM threads WHERE id=?", (tid,))[:] == before

    add_contact(store, "104")
    delete_contact(store, "104", now=20.0)
    assert err_code(ensure_thread, store._con, "104", now=30.0) == "not_found"
    assert store.q1("SELECT 1 FROM threads WHERE contact_id='104'") is None


def test_ensure_thread_and_record_inbound_participate_in_caller_transaction(store):
    add_contact(store, "105")
    with pytest.raises(RuntimeError):
        with store.tx() as c:
            tid = ensure_thread(c, "105", now=10.0)
            assert record_inbound(c, "105", external_id="dm:r1", text="x", now=11.0) is True
            assert tid > 0
            raise RuntimeError("outer rollback")
    assert store.q("SELECT * FROM threads") == []
    assert store.q("SELECT * FROM messages") == []

    # Helpers also work on a plain sqlite3 connection with tuple rows.
    raw = sqlite3.connect(store.path, isolation_level=None)
    try:
        raw.execute("BEGIN IMMEDIATE")
        tid = ensure_thread(raw, "105", now=20.0)
        assert record_inbound(raw, "105", external_id="dm:r2", text="raw", now=21.0) is True
        raw.execute("ROLLBACK")
        assert raw.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0
        assert raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0

        raw.execute("BEGIN IMMEDIATE")
        assert ensure_thread(raw, "105", now=30.0) == tid
        assert record_inbound(raw, "105", external_id="dm:r3", text="raw2", now=31.0) is True
        raw.execute("COMMIT")
    finally:
        raw.close()
    assert store.q1("SELECT updated_at FROM threads WHERE id=?", (tid,))[0] == 31.0
    assert store.q1("SELECT text FROM messages WHERE external_id='dm:r3'")[0] == "raw2"


# --------------------------------------------------------------------------- create_thread


def test_create_thread_shape_conflict_missing_and_tombstone_history(store):
    add_contact(store, "201")
    created = create_thread(store, "201", now=50.0)
    assert created == {
        **silent("201"),
        "id": 1,
        "contact_id": "201",
        "status": "open",
        "assignee": None,
        "automation_paused_until": None,
        "automation_paused_forever": False,
        "created_at": 50.0,
        "updated_at": 50.0,
    }
    assert err_code(create_thread, store, "201", now=60.0) == "conflict"
    assert store.q1("SELECT COUNT(*) FROM threads")[0] == 1
    assert store.q1("SELECT updated_at FROM threads WHERE id=1")[0] == 50.0

    assert err_code(create_thread, store, 201, now=70.0) == "invalid_contact"
    assert err_code(create_thread, store, "bad", now=70.0) == "invalid_contact"
    assert err_code(create_thread, store, "999", now=70.0) == "not_found"

    add_contact(store, "202")
    other = create_thread(store, "202", now=80.0)
    delete_contact(store, "202", now=90.0)
    assert err_code(create_thread, store, "202", now=100.0) == "not_found"
    assert get_thread(store, other["id"])["contact_id"] == "202"


# --------------------------------------------------------------------------- record_inbound


def test_record_inbound_inserts_received_message_and_updates_activity_monotonically(store):
    add_contact(store, "301", action_at=10.0, optin="out")
    threads_before = store.q1("SELECT COUNT(*) FROM threads")[0]
    jobs_before = store.q1("SELECT COUNT(*) FROM jobs")[0]

    with store.tx() as c:
        assert record_inbound(
            c, "301", external_id="dm:001", text="hello", now=100.0
        ) is True

    thread = get_thread(store, 1)
    assert thread == {
        **silent("301"),
        "last_message": {"type": "text", "direction": "in", "author_type": "contact", "text": "hello",
                         "created_at": 100.0, "status": "received"},
        "window_closes_at": 86410.0,
        "id": 1,
        "contact_id": "301",
        "status": "open",
        "assignee": None,
        "automation_paused_until": None,
        "automation_paused_forever": False,
        "created_at": 100.0,
        "updated_at": 100.0,
    }
    message = list_messages(store, 1)
    assert message == [{
        "id": 1,
        "thread_id": 1,
        "direction": "in",
        "author_type": "contact",
        "status": "received",
        "text": "hello",
        "created_at": 100.0,
        "type": "text",
    }]
    assert store.q1(
        "SELECT thread_id, direction, author_type, payload, external_id, job_id, "
        "status, text, created_at FROM messages WHERE id=1"
    )[:] == (1, "in", "contact", "{}", "dm:001", None, "received", "hello", 100.0)

    # No contact window update, consent write, new contact or queued job.
    assert store.q1("SELECT COUNT(*) FROM contacts")[0] == 1
    assert store.q1("SELECT COUNT(*) FROM threads")[0] == threads_before + 1
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == jobs_before
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='301'")[0] == 10.0
    assert store.q1("SELECT optin FROM contact_optins WHERE contact_id='301'")[0] == "out"

    # A second message reuses the thread and moves activity forward.
    with store.tx() as c:
        assert record_inbound(
            c, "301", external_id="dm:002", text="second", now=150.0
        ) is True
    thread = get_thread(store, 1)
    assert thread["created_at"] == 100.0 and thread["updated_at"] == 150.0
    assert [m["id"] for m in list_messages(store, 1)] == [1, 2]

    # An out-of-order inbound message is stored at its own time without pulling activity back.
    with store.tx() as c:
        assert record_inbound(
            c, "301", external_id="dm:000", text="earlier", now=120.0
        ) is True
    thread = get_thread(store, 1)
    assert thread["updated_at"] == 150.0
    assert [(m["id"], m["text"]) for m in list_messages(store, 1)] == [
        (1, "hello"), (2, "second"), (3, "earlier"),
    ]
    assert [m["created_at"] for m in list_messages(store, 1)] == [100.0, 150.0, 120.0]

    # Existing manual takeover state is not touched by inbound ingress.
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET status='closed', assignee='ops', "
            "automation_paused_until=400.0, automation_paused_forever=1 WHERE id=1"
        )
        assert record_inbound(
            c, "301", external_id="dm:004", text="after takeover", now=160.0
        ) is True
    thread = get_thread(store, 1)
    assert thread["status"] == "closed"
    assert thread["assignee"] == "ops"
    assert thread["automation_paused_until"] == 400.0
    assert thread["automation_paused_forever"] is True
    assert thread["updated_at"] == 160.0
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='301'")[0] == 10.0

    # Duplicate external id is ignored: no message, text change or activity update.
    with store.tx() as c:
        assert record_inbound(
            c, "301", external_id="dm:002", text="changed", now=999.0
        ) is False
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 4
    assert store.q1("SELECT text, created_at FROM messages WHERE external_id='dm:002'")[:] == (
        "second", 150.0,
    )
    assert get_thread(store, 1)["updated_at"] == 160.0

    # The same external id supplied for another contact is still a duplicate and
    # creates nothing for the second contact.
    add_contact(store, "302")
    with store.tx() as c:
        assert record_inbound(
            c, "302", external_id="dm:001", text="other contact", now=500.0
        ) is False
    assert store.q1("SELECT 1 FROM threads WHERE contact_id='302'") is None
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 4
    assert get_thread(store, 1)["updated_at"] == 160.0


def test_record_inbound_validates_inputs_before_writing(store):
    add_contact(store, "310")

    bad_external_ids = [
        "", " ", "\t\n", "x" * 256, "bad\ud800", "bad\x00", "bad\nid",
        "bad\u202e", None, 1, True, b"x", ["x"], {"x": 1},
    ]
    for bad in bad_external_ids:
        assert err_code(
            record_inbound, store._con, "310", external_id=bad, text="ok", now=1.0
        ) == "invalid_contact"

    bad_texts = [
        "y" * 4097, "bad\ud800", "bad\x00", "bad\x01", "bad\u202e",
        None, 1, True, b"x", ["x"], {"x": 1},
    ]
    for bad in bad_texts:
        assert err_code(
            record_inbound, store._con, "310", external_id="dm:bad", text=bad, now=1.0
        ) == "invalid_contact"

    for bad_id in ("", "bad", "310 ", 310, None, True):
        assert err_code(
            record_inbound, store._con, bad_id,
            external_id="dm:bad", text="ok", now=1.0,
        ) == "invalid_contact"

    assert store.q("SELECT * FROM threads") == []
    assert store.q("SELECT * FROM messages") == []


def test_record_inbound_accepts_text_boundaries_and_requires_live_contact(store):
    add_contact(store, "311")
    with store.tx() as c:
        assert record_inbound(
            c, "311", external_id="e" * 255, text="x" * 4096, now=1.0
        ) is True
        assert record_inbound(
            c, "311", external_id="dm:2", text="", now=2.0
        ) is True
        multiline = "line1\r\nline2\t\U0001F680"
        assert record_inbound(
            c, "311", external_id="comment:3", text=multiline, now=3.0
        ) is True
    messages = list_messages(store, 1)
    assert messages[0]["text"] == "x" * 4096
    assert messages[1]["text"] == ""
    assert messages[2]["text"] == multiline

    assert err_code(
        record_inbound, store._con, "999", external_id="dm:missing", text="x", now=4.0
    ) == "not_found"
    assert store.q1("SELECT COUNT(*) FROM threads")[0] == 1

    add_contact(store, "312")
    delete_contact(store, "312", now=5.0)
    assert err_code(
        record_inbound, store._con, "312", external_id="dm:tomb", text="x", now=6.0
    ) == "not_found"
    assert store.q1("SELECT 1 FROM threads WHERE contact_id='312'") is None
    assert store.q1("SELECT 1 FROM messages WHERE external_id='dm:tomb'") is None

    # A duplicate id still returns False for a missing contact without creating anything.
    assert record_inbound(
        store._con, "999", external_id="dm:2", text="dup", now=7.0
    ) is False
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 3


# --------------------------------------------------------------------------- list_threads


def test_list_threads_order_filters_pagination_and_deleted_contact_history(store):
    for igsid in ("401", "402", "403", "404", "405"):
        add_contact(store, igsid)
    t1 = create_thread(store, "401", now=10.0)["id"]
    t2 = create_thread(store, "402", now=20.0)["id"]
    t3 = create_thread(store, "403", now=30.0)["id"]
    t4 = create_thread(store, "404", now=40.0)["id"]
    t5 = create_thread(store, "405", now=50.0)["id"]

    update_thread(store, t1, {"status": "closed", "assignee": "alice"}, now=200.0)
    update_thread(store, t2, {"status": "open", "assignee": "alice"}, now=150.0)
    update_thread(store, t3, {"status": "closed", "assignee": "bob"}, now=150.0)
    update_thread(store, t4, {"status": "snoozed", "assignee": None}, now=300.0)
    delete_contact(store, "401", now=400.0)

    all_threads = list_threads(store)
    assert [t["id"] for t in all_threads] == [t4, t1, t3, t2, t5]
    assert all_threads[1]["contact_id"] == "401"
    assert all_threads[1]["status"] == "closed"
    assert all_threads[1]["assignee"] == "alice"
    assert all_threads[0]["automation_paused_forever"] is False
    assert all_threads[0]["automation_paused_until"] is None

    assert [t["id"] for t in list_threads(store, status="closed")] == [t1, t3]
    assert [t["id"] for t in list_threads(store, status="open")] == [t2, t5]
    assert [t["id"] for t in list_threads(store, status="snoozed")] == [t4]
    assert [t["id"] for t in list_threads(store, assignee="alice")] == [t1, t2]
    assert [t["id"] for t in list_threads(store, assignee="bob")] == [t3]
    assert [t["id"] for t in list_threads(store, status="closed", assignee="alice")] == [t1]
    assert list_threads(store, assignee="nobody") == []

    assert [t["id"] for t in list_threads(store, limit=2, offset=0)] == [t4, t1]
    assert [t["id"] for t in list_threads(store, limit=2, offset=2)] == [t3, t2]
    assert [t["id"] for t in list_threads(store, limit=2, offset=4)] == [t5]
    assert list_threads(store, limit=2, offset=10) == []
    assert list_threads(store, limit=1, offset=MAX_OFFSET) == []
    assert list_threads(store, limit=200, offset=0) == all_threads


def test_list_threads_validates_status_assignee_and_page(store):
    add_contact(store, "411")
    create_thread(store, "411", now=1.0)
    for bad_status in ("", "OPEN", "pending", " open", 1, True, [], b"open"):
        assert err_code(list_threads, store, status=bad_status) == "invalid_contact"
    for bad_assignee in ("a" * 121, 1, True, b"ops", "bad\nname", "bad\x00", "bad\ud800"):
        assert err_code(list_threads, store, assignee=bad_assignee) == "invalid_contact"
    assert [t["id"] for t in list_threads(store, status=None, assignee=None)] == [1]
    assert len(list_threads(store, status="open", assignee="a" * 120)) == 0


# --------------------------------------------------------------------------- get_thread / update_thread


@pytest.mark.parametrize("bad_id", [
    0, -1, True, False, 1.0, "1", None, b"1", [1], 1 << 63, (1 << 63) + 1, -(1 << 63),
])
def test_thread_operations_reject_invalid_thread_ids(store, bad_id):
    add_contact(store, "500")
    create_thread(store, "500", now=1.0)
    assert err_code(get_thread, store, bad_id) == "invalid_contact"
    assert err_code(update_thread, store, bad_id, {}, now=1.0) == "invalid_contact"
    assert err_code(list_messages, store, bad_id) == "invalid_contact"
    assert err_code(list_notes, store, bad_id) == "invalid_contact"
    assert err_code(add_note, store, bad_id, "note", now=1.0) == "invalid_contact"


def test_thread_operations_treat_max_sqlite_id_as_valid_but_missing(store):
    assert err_code(get_thread, store, MAX_THREAD_ID) == "not_found"
    assert err_code(update_thread, store, MAX_THREAD_ID, {}, now=1.0) == "not_found"
    assert err_code(list_messages, store, MAX_THREAD_ID) == "not_found"
    assert err_code(list_notes, store, MAX_THREAD_ID) == "not_found"
    assert err_code(add_note, store, MAX_THREAD_ID, "note", now=1.0) == "not_found"
    assert store.q("SELECT * FROM thread_notes") == []


def test_get_update_thread_preserves_history_noop_and_activity(store):
    add_contact(store, "501")
    created = create_thread(store, "501", now=100.0)
    tid = created["id"]
    assert get_thread(store, tid) == created
    assert err_code(get_thread, store, 999) == "not_found"

    delete_contact(store, "501", now=110.0)
    assert get_thread(store, tid) == created

    updated = update_thread(store, tid, {"status": "closed"}, now=120.0)
    assert updated["status"] == "closed"
    assert updated["assignee"] is None
    assert updated["created_at"] == 100.0 and updated["updated_at"] == 120.0
    assert updated["contact_id"] == "501"

    # Earlier timestamp changes the patch fields but never pulls activity back.
    changed = update_thread(store, tid, {"assignee": "ops"}, now=90.0)
    assert changed["assignee"] == "ops"
    assert changed["status"] == "closed"
    assert changed["updated_at"] == 120.0

    # Same-value and empty patches do not execute a write.
    before_changes = store._con.total_changes
    assert update_thread(store, tid, {"status": "closed", "assignee": "ops"}, now=500.0) == changed
    assert update_thread(store, tid, {}, now=600.0) == changed
    assert store._con.total_changes == before_changes

    cleared = update_thread(store, tid, {"assignee": None, "status": "snoozed"}, now=200.0)
    assert cleared["assignee"] is None
    assert cleared["status"] == "snoozed"
    assert cleared["updated_at"] == 200.0

    assert err_code(update_thread, store, 999, {"status": "open"}, now=300.0) == "not_found"


@pytest.mark.parametrize("patch", [
    None, [], "status", 1, True, b"x",
    {"contact_id": "501"}, {"id": 1}, {"updated_at": 1}, {"created_at": 1},
    {"status": "open", "extra": 1}, {1: "open"},
])
def test_update_thread_rejects_bad_patch_shapes_and_keys(store, patch):
    add_contact(store, "502")
    tid = create_thread(store, "502", now=10.0)["id"]
    assert err_code(update_thread, store, tid, patch, now=20.0) == "invalid_contact"
    assert get_thread(store, tid) == create_shape("502", tid, 10.0)


@pytest.mark.parametrize("patch", [
    {"status": ""}, {"status": "OPEN"}, {"status": "pending"}, {"status": " open"},
    {"status": None}, {"status": 1}, {"status": True}, {"status": ["open"]},
    {"assignee": "a" * 121}, {"assignee": 1}, {"assignee": True}, {"assignee": b"ops"},
    {"assignee": ["ops"]}, {"assignee": "bad\nname"}, {"assignee": "bad\x00"},
    {"assignee": "bad\ud800"}, {"status": "open", "assignee": "bad\nname"},
])
def test_update_thread_rejects_bad_status_and_assignee_without_writing(store, patch):
    add_contact(store, "503")
    tid = create_thread(store, "503", now=10.0)["id"]
    before = get_thread(store, tid)
    assert err_code(update_thread, store, tid, patch, now=20.0) == "invalid_contact"
    assert get_thread(store, tid) == before


def test_update_thread_accepts_status_assignee_boundaries(store):
    add_contact(store, "504")
    tid = create_thread(store, "504", now=10.0)["id"]
    for i, status in enumerate(("closed", "snoozed", "open"), start=1):
        out = update_thread(store, tid, {"status": status}, now=10.0 + i)
        assert out["status"] == status
    long_assignee = "a" * 120
    out = update_thread(store, tid, {"assignee": long_assignee}, now=20.0)
    assert out["assignee"] == long_assignee
    out = update_thread(store, tid, {"assignee": ""}, now=21.0)
    assert out["assignee"] == ""
    out = update_thread(store, tid, {"assignee": None}, now=22.0)
    assert out["assignee"] is None


def create_shape(contact_id: str, tid: int, now: float) -> dict:
    return {
        **silent(contact_id),
        "id": tid,
        "contact_id": contact_id,
        "status": "open",
        "assignee": None,
        "automation_paused_until": None,
        "automation_paused_forever": False,
        "created_at": now,
        "updated_at": now,
    }


# --------------------------------------------------------------------------- messages


def test_list_messages_order_pagination_history_and_errors(store):
    add_contact(store, "601")
    tid = create_thread(store, "601", now=100.0)["id"]
    assert list_messages(store, tid) == []

    for i in range(5):
        with store.tx() as c:
            assert record_inbound(
                c, "601", external_id=f"dm:{i}", text=f"m{i}", now=101.0 + i
            ) is True
    all_messages = list_messages(store, tid)
    assert [m["text"] for m in all_messages] == ["m0", "m1", "m2", "m3", "m4"]
    assert [m["id"] for m in all_messages] == sorted(m["id"] for m in all_messages)
    assert len(list_messages(store, tid, limit=2, offset=1)) == 2
    assert [m["text"] for m in list_messages(store, tid, limit=2, offset=1)] == ["m1", "m2"]
    assert [m["text"] for m in list_messages(store, tid, limit=2, offset=4)] == ["m4"]
    assert list_messages(store, tid, limit=2, offset=10) == []
    assert list_messages(store, tid, limit=200, offset=0) == all_messages

    # The after cursor is exclusive, filters before pagination and keeps order.
    ids = [m["id"] for m in all_messages]
    assert [m["id"] for m in list_messages(store, tid, after=ids[2])] == ids[3:]
    assert [m["id"] for m in list_messages(store, tid, after=ids[2], limit=1)] == ids[3:4]
    assert [
        m["id"] for m in list_messages(store, tid, after=ids[2], limit=1, offset=1)
    ] == ids[4:5]
    assert list_messages(store, tid, after=ids[-1]) == []
    assert list_messages(store, tid, after=MAX_OFFSET) == []
    assert [m["id"] for m in list_messages(store, tid, after=0)] == ids
    assert [m["id"] for m in list_messages(store, tid, after=ids[0] - 1)] == ids

    delete_contact(store, "601", now=200.0)
    assert list_messages(store, tid) == all_messages
    assert [m["id"] for m in list_messages(store, tid, after=ids[1])] == ids[2:]
    assert list_messages(store, tid, after=ids[-1]) == []

    add_contact(store, "602")
    empty_tid = create_thread(store, "602", now=201.0)["id"]
    assert list_messages(store, empty_tid) == []
    assert list_messages(store, empty_tid, after=0) == []
    assert err_code(list_messages, store, 999) == "not_found"


@pytest.mark.parametrize("after", [
    True, False, -1, 1 << 63, MAX_OFFSET + 1, 1.5, "1", b"1", [1], {"id": 1},
])
def test_list_messages_rejects_invalid_after_cursor(store, after):
    add_contact(store, "603")
    tid = create_thread(store, "603", now=1.0)["id"]
    assert err_code(list_messages, store, tid, after=after) == "invalid_contact"


# --------------------------------------------------------------------------- notes


def test_notes_order_pagination_activity_validation_and_deleted_contact_history(store):
    add_contact(store, "701")
    tid = create_thread(store, "701", now=100.0)["id"]
    assert list_notes(store, tid) == []

    n1 = add_note(store, tid, "first\nline \U0001F680", now=110.0)
    assert n1 == {
        "id": 1,
        "thread_id": tid,
        "body": "first\nline \U0001F680",
        "created_at": 110.0,
    }
    n2 = add_note(store, tid, "second", now=90.0)
    assert n2["created_at"] == 90.0
    assert get_thread(store, tid)["updated_at"] == 110.0
    n3 = add_note(store, tid, "first\nline \U0001F680", now=120.0)
    assert get_thread(store, tid)["updated_at"] == 120.0
    notes = list_notes(store, tid)
    assert [n["id"] for n in notes] == [n1["id"], n2["id"], n3["id"]]
    assert [n["body"] for n in notes] == [n1["body"], "second", n1["body"]]

    assert list_notes(store, tid, limit=2, offset=0) == [n1, n2]
    assert list_notes(store, tid, limit=2, offset=2) == [n3]
    assert list_notes(store, tid, limit=2, offset=10) == []
    assert list_notes(store, tid, limit=200, offset=0) == notes
    assert list_notes(store, tid, limit=1, offset=MAX_OFFSET) == []

    # A later note moves activity; an out-of-order note does not pull it back.
    add_note(store, tid, "later", now=130.0)
    assert get_thread(store, tid)["updated_at"] == 130.0
    add_note(store, tid, "old", now=115.0)
    assert get_thread(store, tid)["updated_at"] == 130.0

    # Historical thread and notes survive contact deletion; notes can still be added.
    delete_contact(store, "701", now=140.0)
    assert len(list_notes(store, tid)) == 5
    after = add_note(store, tid, "", now=150.0)
    assert after["body"] == "" and after["created_at"] == 150.0
    assert get_thread(store, tid)["updated_at"] == 150.0

    assert err_code(list_notes, store, 999) == "not_found"
    assert err_code(add_note, store, 999, "x", now=160.0) == "not_found"
    assert store.q1("SELECT COUNT(*) FROM thread_notes")[0] == 6


@pytest.mark.parametrize("body", [
    "x" * 4097, "bad\ud800", "bad\x00", "bad\x01", "bad\u202e",
    None, 1, True, b"x", ["x"], {"x": 1}, 1.5,
])
def test_add_note_rejects_invalid_bodies_before_writing(store, body):
    add_contact(store, "702")
    tid = create_thread(store, "702", now=100.0)["id"]
    assert err_code(add_note, store, tid, body, now=110.0) == "invalid_contact"
    assert list_notes(store, tid) == []
    assert get_thread(store, tid)["updated_at"] == 100.0


def test_add_note_accepts_boundaries_and_tabs_newlines(store):
    add_contact(store, "703")
    tid = create_thread(store, "703", now=1.0)["id"]
    assert add_note(store, tid, "z" * 4096, now=2.0)["body"] == "z" * 4096
    body = "\tline\r\nline"
    assert add_note(store, tid, body, now=3.0)["body"] == body


# --------------------------------------------------------------------------- pages & transactions


BAD_PAGES = [
    (0, 0), (-1, 0), (201, 0), (True, 0), (False, 0), ("5", 0), (5.0, 0),
    (None, 0), (5, -1), (5, True), (5, False), (5, "0"), (5, 1.0), (5, None),
    (5, 1 << 63),
]


@pytest.mark.parametrize("limit,offset", BAD_PAGES)
def test_inbox_lists_reject_invalid_page_bounds(store, limit, offset):
    add_contact(store, "801")
    tid = create_thread(store, "801", now=1.0)["id"]
    assert err_code(list_threads, store, limit=limit, offset=offset) == "invalid_contact"
    assert err_code(list_messages, store, tid, limit=limit, offset=offset) == "invalid_contact"
    assert err_code(list_notes, store, tid, limit=limit, offset=offset) == "invalid_contact"


def test_inbox_lists_accept_page_boundaries(store):
    add_contact(store, "802")
    tid = create_thread(store, "802", now=1.0)["id"]
    assert [t["id"] for t in list_threads(store, limit=1, offset=0)] == [tid]
    assert [t["id"] for t in list_threads(store, limit=200, offset=0)] == [tid]
    assert list_messages(store, tid, limit=1, offset=0) == []
    assert list_messages(store, tid, limit=200, offset=0) == []
    assert list_notes(store, tid, limit=1, offset=0) == []
    assert list_notes(store, tid, limit=200, offset=0) == []
    assert list_threads(store, limit=1, offset=MAX_OFFSET) == []


def test_transcript_reads_share_one_transaction_and_roll_back_cleanly(store, monkeypatch):
    add_contact(store, "901")
    tid = create_thread(store, "901", now=1.0)["id"]
    add_note(store, tid, "note", now=2.0)
    with store.tx() as c:
        assert record_inbound(c, "901", external_id="dm:tx", text="hi", now=3.0) is True

    calls = 0
    real_tx = store.tx

    @contextmanager
    def tracking_tx():
        nonlocal calls
        calls += 1
        with real_tx() as c:
            yield c

    monkeypatch.setattr(store, "tx", tracking_tx)
    assert len(list_messages(store, tid)) == 1
    assert calls == 1
    assert len(list_notes(store, tid)) == 1
    assert calls == 2
    assert err_code(list_messages, store, 999) == "not_found"
    assert calls == 3
    assert store._con.in_transaction is False

    import dmtrigger.inbox as inbox

    def boom(row):
        raise RuntimeError("shape failure")

    monkeypatch.setattr(inbox, "_message_shape", boom)
    with pytest.raises(RuntimeError):
        list_messages(store, tid)
    assert store._con.in_transaction is False
