"""Sequence subscriptions: eligibility, replay, queued step jobs and unsubscribe."""
from __future__ import annotations

import json
import sqlite3

import pytest

from dmtrigger.contacts import delete_contact, ensure_contact, set_consent
from dmtrigger.sequences import SequenceError, save_sequence, subscribe, unsubscribe
from dmtrigger.store import Store

# The shared queue module lands with the storage lane; skip cleanly on partial branches.


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "sequence_subscriptions.db")
    try:
        yield store
    finally:
        store.close()


def create_sequence(
    db,
    key="welcome",
    *,
    delay=60,
    steps=None,
    active=True,
):
    spec = {
        "key": key,
        "name": f"Sequence {key}",
        "active": active,
        "steps": steps
        if steps is not None
        else [
            {"delay_s": delay, "message": {"text": "first"}},
            {"delay_s": delay + 30, "message": {"text": "second"}},
        ],
    }
    return save_sequence(db, spec, create=True)


def add_contact(db, igsid="123"):
    with db.tx() as c:
        ensure_contact(c, igsid)


def add_job(
    c,
    *,
    kind,
    dedupe_key,
    contact_id="123",
    status="pending",
    params=None,
    due_at=10.0,
    created_at=10.0,
    updated_at=10.0,
):
    raw = params if isinstance(params, str) else json.dumps(
        params or {}, sort_keys=True, separators=(",", ":")
    )
    cur = c.execute(
        "INSERT INTO jobs "
        "(flow_id, run_id, contact_id, kind, due_at, deadline_at, status, attempts, "
        "dedupe_key, priority, params, result, created_at, updated_at) "
        "VALUES (NULL, NULL, ?, ?, ?, NULL, ?, 0, ?, 5, ?, NULL, ?, ?)",
        (contact_id, kind, due_at, status, dedupe_key, raw, created_at, updated_at),
    )
    return int(cur.lastrowid)


def add_thread(c, contact_id="123", created_at=1.0):
    cur = c.execute(
        "INSERT INTO threads (contact_id, status, created_at, updated_at) "
        "VALUES (?, 'open', ?, ?)",
        (contact_id, created_at, created_at),
    )
    return int(cur.lastrowid)


def add_message(c, thread_id, *, job_id, status="queued", created_at=1.0):
    cur = c.execute(
        "INSERT INTO messages "
        "(thread_id, direction, author_type, text, payload, job_id, status, created_at) "
        "VALUES (?, 'out', 'automation', 'hello', '{}', ?, ?, ?)",
        (thread_id, job_id, status, created_at),
    )
    return int(cur.lastrowid)


def expect_error(fn, *args, code, **kwargs) -> SequenceError:
    with pytest.raises(SequenceError) as ei:
        fn(*args, **kwargs)
    assert ei.value.code == code
    assert isinstance(ei.value.message, str) and ei.value.message
    assert isinstance(ei.value.details, list)
    return ei.value


def job_by_key(db, dedupe_key):
    return db.q1("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe_key,))


def count(db, table):
    return db.q1(f"SELECT COUNT(*) AS n FROM {table}")["n"]


# --------------------------------------------------------------------------- subscribe


def test_subscribe_persists_active_row_and_queues_only_step_zero_job(db):
    create_sequence(db, delay=45)
    add_contact(db)

    with db.tx() as c:
        sub = subscribe(c, key="welcome", contact_id="123", now=1000.5)

    assert list(sub) == [
        "id",
        "sequence_key",
        "contact_id",
        "state",
        "next_step",
        "next_due_at",
        "reason",
    ]
    assert sub == {
        "id": 1,
        "sequence_key": "welcome",
        "contact_id": "123",
        "state": "active",
        "next_step": 0,
        "next_due_at": 1045.5,
        "reason": None,
    }

    rows = db.q(
        "SELECT id, sequence_key, contact_id, state, next_step, next_due_at, created_at "
        "FROM sequence_subscriptions"
    )
    assert len(rows) == 1
    assert tuple(rows[0]) == (
        1,
        "welcome",
        "123",
        "active",
        0,
        1045.5,
        1000.5,
    )

    jobs = db.q("SELECT * FROM jobs")
    assert len(jobs) == 1
    job = jobs[0]
    assert job["kind"] == "sequence_step"
    assert job["contact_id"] == "123"
    assert job["due_at"] == 1045.5
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["dedupe_key"] == "sequence:1:step:0"
    assert job["priority"] == 5
    assert job["params"] == '{"position":0,"subscription_id":1}'
    assert json.loads(job["params"]) == {"subscription_id": 1, "position": 0}
    assert job["flow_id"] is None
    assert job["run_id"] is None
    assert job["deadline_at"] is None
    assert job["result"] is None
    assert job["created_at"] == 1000.5
    assert job["updated_at"] == 1000.5


def test_subscribe_uses_current_step_zero_delay(db):
    create_sequence(
        db,
        delay=5,
        steps=[
            {"delay_s": 5, "message": {"text": "old first"}},
            {"delay_s": 9, "message": {"text": "old second"}},
        ],
    )
    # Updating a definition without subscriptions changes the delay used next.
    save_sequence(
        db,
        {
            "key": "welcome",
            "name": "Updated",
            "steps": [
                {"delay_s": 77, "message": {"text": "new first"}},
                {"delay_s": 123, "message": {"text": "new second"}},
            ],
        },
        create=False,
    )
    create_sequence(db, key="instant", delay=0)
    add_contact(db)

    with db.tx() as c:
        delayed = subscribe(c, key="welcome", contact_id="123", now=500.0)
        instant = subscribe(c, key="instant", contact_id="123", now=500.0)

    assert delayed["next_due_at"] == 577.0
    assert instant["next_due_at"] == 500.0
    assert job_by_key(db, "sequence:1:step:0")["due_at"] == 577.0
    assert job_by_key(db, "sequence:2:step:0")["due_at"] == 500.0


def test_subscribe_replay_returns_original_without_retiming_or_requeueing(db):
    create_sequence(db, delay=60)
    add_contact(db)
    with db.tx() as c:
        first = subscribe(c, key="welcome", contact_id="123", now=100.0)
    original_job = job_by_key(db, "sequence:1:step:0")
    assert original_job["due_at"] == 160.0

    with db.tx() as c:
        replay = subscribe(c, key="welcome", contact_id="123", now=999.0)

    assert replay == first
    assert count(db, "sequence_subscriptions") == 1
    assert count(db, "jobs") == 1
    same_job = job_by_key(db, "sequence:1:step:0")
    assert same_job["due_at"] == 160.0
    assert same_job["created_at"] == 100.0
    assert same_job["updated_at"] == 100.0
    assert same_job["status"] == "pending"

    # Even if the queued job disappeared from pending work, replay does not enqueue.
    with db.tx() as c:
        c.execute("UPDATE jobs SET status = 'cancelled' WHERE id = ?", (original_job["id"],))
    with db.tx() as c:
        replay_again = subscribe(c, key="welcome", contact_id="123", now=2000.0)

    assert replay_again == first
    assert count(db, "sequence_subscriptions") == 1
    assert count(db, "jobs") == 1
    assert job_by_key(db, "sequence:1:step:0")["status"] == "cancelled"


def test_subscribe_cutoffs_reject_ineligible_targets_without_writing(db):
    add_contact(db, "123")
    add_contact(db, "456")

    expect_error(subscribe, db._con, key="absent", contact_id="123", now=1.0, code="not_found")

    create_sequence(db, key="dormant", active=False)
    expect_error(
        subscribe, db._con, key="dormant", contact_id="123", now=1.0, code="conflict"
    )

    create_sequence(db, key="welcome", delay=10)
    expect_error(
        subscribe, db._con, key="welcome", contact_id="999", now=1.0, code="not_found"
    )

    with db.tx() as c:
        set_consent(c, "456", "out", now=2.0)
    expect_error(
        subscribe, db._con, key="welcome", contact_id="456", now=1.0, code="conflict"
    )

    add_contact(db, "789")
    delete_contact(db, "789", now=3.0)
    expect_error(
        subscribe, db._con, key="welcome", contact_id="789", now=1.0, code="not_found"
    )

    create_sequence(db, key="empty", delay=10)
    with db.tx() as c:
        c.execute("DELETE FROM sequence_steps WHERE sequence_key = 'empty'")
    expect_error(
        subscribe, db._con, key="empty", contact_id="123", now=1.0, code="conflict"
    )

    expect_error(
        subscribe, db._con, key="bad key!", contact_id="123", now=1.0,
        code="invalid_sequence",
    )
    expect_error(
        subscribe, db._con, key="welcome", contact_id="not-an-id", now=1.0,
        code="invalid_sequence",
    )
    expect_error(
        subscribe, db._con, key="welcome", contact_id="123", now=float("nan"),
        code="invalid_sequence",
    )
    expect_error(
        subscribe, db._con, key="welcome", contact_id="123", now=True,
        code="invalid_sequence",
    )

    assert count(db, "sequence_subscriptions") == 0
    assert count(db, "jobs") == 0


def test_subscribe_rolls_back_when_enqueue_fails_or_caller_aborts(db):
    create_sequence(db, delay=30)
    add_contact(db)

    with db.tx() as c:
        c.execute(
            "CREATE TRIGGER fail_sequence_job BEFORE INSERT ON jobs "
            "BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
    with pytest.raises(sqlite3.DatabaseError):
        with db.tx() as c:
            subscribe(c, key="welcome", contact_id="123", now=100.0)
    assert count(db, "sequence_subscriptions") == 0
    assert count(db, "jobs") == 0

    with db.tx() as c:
        c.execute("DROP TRIGGER fail_sequence_job")

    with pytest.raises(RuntimeError):
        with db.tx() as c:
            sub = subscribe(c, key="welcome", contact_id="123", now=100.0)
            assert sub["state"] == "active"
            raise RuntimeError("caller abort")
    assert count(db, "sequence_subscriptions") == 0
    assert count(db, "jobs") == 0


# --------------------------------------------------------------------------- unsubscribe


def test_unsubscribe_cancels_only_matching_pending_jobs_and_queued_messages(db):
    create_sequence(db, key="welcome", delay=10)
    create_sequence(db, key="other", delay=20)
    add_contact(db, "123")
    add_contact(db, "456")

    with db.tx() as c:
        sub1 = subscribe(c, key="welcome", contact_id="123", now=100.0)
        sub2 = subscribe(c, key="other", contact_id="123", now=100.0)
        sub3 = subscribe(c, key="welcome", contact_id="456", now=100.0)
        job1 = job_by_key(db, f"sequence:{sub1['id']}:step:0")["id"]
        job2 = job_by_key(db, f"sequence:{sub2['id']}:step:0")["id"]
        job3 = job_by_key(db, f"sequence:{sub3['id']}:step:0")["id"]
        thread1 = add_thread(c, "123")
        thread2 = add_thread(c, "456")

        cancel_dm = add_job(
            c, kind="send_dm", dedupe_key="dm:cancel",
            params={"subscription_id": sub1["id"], "text": "x"},
        )
        cancel_dm_extra = add_job(
            c, kind="send_dm", dedupe_key="dm:cancel-extra",
            params={"subscription_id": sub1["id"], "position": 0, "node_id": "n"},
        )
        in_flight = add_job(
            c, kind="sequence_step", dedupe_key="step:sending", status="sending",
            params={"subscription_id": sub1["id"], "position": 1},
        )
        done = add_job(
            c, kind="send_dm", dedupe_key="dm:done", status="done",
            params={"subscription_id": sub1["id"]},
        )
        other_kind = add_job(
            c, kind="send_private", dedupe_key="private:sub1", status="pending",
            params={"subscription_id": sub1["id"]},
        )
        no_sub = add_job(
            c, kind="send_dm", dedupe_key="dm:no-sub", status="pending",
            params={"text": "plain"},
        )
        malformed = add_job(
            c, kind="sequence_step", dedupe_key="step:malformed", status="pending",
            params="{not-json",
        )
        other_contact = add_job(
            c, kind="send_dm", dedupe_key="dm:other-contact", contact_id="456",
            status="pending", params={"subscription_id": sub1["id"]},
        )
        already_cancelled = add_job(
            c, kind="send_dm", dedupe_key="dm:already", status="cancelled",
            params={"subscription_id": sub1["id"]}, updated_at=50.0,
        )
        extra = add_job(
            c, kind="send_dm", dedupe_key="dm:cancel-unconfirmed",
            params={"subscription_id": sub1["id"]},
        )

        msgs = {
            "queued_dm": add_message(c, thread1, job_id=cancel_dm, status="queued"),
            "queued_step": add_message(c, thread1, job_id=job1, status="queued"),
            "delivered": add_message(c, thread1, job_id=done, status="delivered"),
            "queued_sending": add_message(c, thread1, job_id=in_flight, status="queued"),
            "queued_other_sub": add_message(c, thread1, job_id=job2, status="queued"),
            "queued_other_kind": add_message(c, thread1, job_id=other_kind, status="queued"),
            "queued_no_sub": add_message(c, thread1, job_id=no_sub, status="queued"),
            "failed": add_message(c, thread1, job_id=cancel_dm_extra, status="failed"),
            "unconfirmed": add_message(c, thread2, job_id=extra, status="unconfirmed"),
        }

    with db.tx() as c:
        assert unsubscribe(c, key="welcome", contact_id="123", now=2000.0) is True

    subs = {
        row["id"]: row
        for row in db.q("SELECT * FROM sequence_subscriptions ORDER BY id")
    }
    assert subs[sub1["id"]]["state"] == "cancelled"
    assert subs[sub1["id"]]["next_due_at"] is None
    assert subs[sub1["id"]]["next_step"] == 0
    assert subs[sub1["id"]]["created_at"] == 100.0
    assert subs[sub2["id"]]["state"] == "active"
    assert subs[sub2["id"]]["next_due_at"] == 120.0
    assert subs[sub3["id"]]["state"] == "active"
    assert subs[sub3["id"]]["next_due_at"] == 110.0

    statuses = {row["id"]: row["status"] for row in db.q("SELECT id, status FROM jobs")}
    assert statuses[job1] == "cancelled"
    assert statuses[cancel_dm] == "cancelled"
    assert statuses[cancel_dm_extra] == "cancelled"
    assert statuses[extra] == "cancelled"
    assert statuses[job2] == "pending"
    assert statuses[job3] == "pending"
    assert statuses[in_flight] == "sending"
    assert statuses[done] == "done"
    assert statuses[other_kind] == "pending"
    assert statuses[no_sub] == "pending"
    assert statuses[malformed] == "pending"
    assert statuses[other_contact] == "pending"
    assert statuses[already_cancelled] == "cancelled"

    cancelled_rows = db.q(
        "SELECT id, updated_at FROM jobs WHERE status = 'cancelled' ORDER BY id"
    )
    cancelled_at = {row["id"]: row["updated_at"] for row in cancelled_rows}
    assert cancelled_at[job1] == 2000.0
    assert cancelled_at[cancel_dm] == 2000.0
    assert cancelled_at[cancel_dm_extra] == 2000.0
    assert cancelled_at[extra] == 2000.0
    assert cancelled_at[already_cancelled] == 50.0

    message_statuses = {
        row["id"]: row["status"] for row in db.q("SELECT id, status FROM messages")
    }
    assert message_statuses[msgs["queued_dm"]] == "cancelled"
    assert message_statuses[msgs["queued_step"]] == "cancelled"
    assert message_statuses[msgs["delivered"]] == "delivered"
    assert message_statuses[msgs["queued_sending"]] == "queued"
    assert message_statuses[msgs["queued_other_sub"]] == "queued"
    assert message_statuses[msgs["queued_other_kind"]] == "queued"
    assert message_statuses[msgs["queued_no_sub"]] == "queued"
    assert message_statuses[msgs["failed"]] == "failed"
    assert message_statuses[msgs["unconfirmed"]] == "unconfirmed"

    # Repeating is safe and does not touch jobs again; non-active targets return False.
    with db.tx() as c:
        assert unsubscribe(c, key="welcome", contact_id="123", now=3000.0) is False
        assert unsubscribe(c, key="welcome", contact_id="999", now=3000.0) is False
        assert unsubscribe(c, key="absent", contact_id="123", now=3000.0) is False

    assert job_by_key(db, f"sequence:{sub1['id']}:step:0")["updated_at"] == 2000.0
    assert subs[sub2["id"]]["state"] == "active"


def test_unsubscribe_ignores_non_active_subscription_and_its_jobs(db):
    create_sequence(db, key="welcome", delay=10)
    add_contact(db)
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO sequence_subscriptions "
            "(sequence_key, contact_id, state, next_step, next_due_at, created_at) "
            "VALUES ('welcome', '123', 'done', 2, 555.0, 10.0)"
        )
        sub_id = int(cur.lastrowid)
        job_id = add_job(
            c, kind="send_dm", dedupe_key="dm:done-sub",
            params={"subscription_id": sub_id},
        )

    with db.tx() as c:
        assert unsubscribe(c, key="welcome", contact_id="123", now=200.0) is False

    row = db.q1(
        "SELECT state, next_step, next_due_at FROM sequence_subscriptions WHERE id = ?",
        (sub_id,),
    )
    assert tuple(row) == ("done", 2, 555.0)
    assert job_by_key(db, "dm:done-sub")["id"] == job_id
    assert job_by_key(db, "dm:done-sub")["status"] == "pending"
    assert job_by_key(db, "dm:done-sub")["updated_at"] == 10.0


def test_unsubscribe_rolls_back_on_midway_failure(db):
    create_sequence(db, key="welcome", delay=10)
    add_contact(db)
    with db.tx() as c:
        sub = subscribe(c, key="welcome", contact_id="123", now=100.0)
    with db.tx() as c:
        c.execute(
            "CREATE TRIGGER fail_cancel BEFORE UPDATE ON jobs "
            "BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )

    with pytest.raises(sqlite3.DatabaseError):
        with db.tx() as c:
            unsubscribe(c, key="welcome", contact_id="123", now=200.0)

    row = db.q1(
        "SELECT state, next_due_at FROM sequence_subscriptions WHERE id = ?",
        (sub["id"],),
    )
    assert tuple(row) == ("active", 110.0)
    job = job_by_key(db, f"sequence:{sub['id']}:step:0")
    assert job["status"] == "pending"
    assert job["updated_at"] == 100.0


def test_new_enrollment_after_cancellation_uses_new_row_and_job(db):
    create_sequence(db, key="welcome", delay=15)
    add_contact(db)

    with db.tx() as c:
        first = subscribe(c, key="welcome", contact_id="123", now=100.0)
    first_job = job_by_key(db, f"sequence:{first['id']}:step:0")
    assert first["next_due_at"] == 115.0

    with db.tx() as c:
        assert unsubscribe(c, key="welcome", contact_id="123", now=110.0) is True

    with db.tx() as c:
        second = subscribe(c, key="welcome", contact_id="123", now=200.0)

    assert second["id"] != first["id"]
    assert second["state"] == "active"
    assert second["next_step"] == 0
    assert second["next_due_at"] == 215.0

    rows = db.q("SELECT id, state, next_due_at FROM sequence_subscriptions ORDER BY id")
    assert [tuple(row) for row in rows] == [
        (first["id"], "cancelled", None),
        (second["id"], "active", 215.0),
    ]
    old_job = job_by_key(db, f"sequence:{first['id']}:step:0")
    assert old_job["status"] == "cancelled"
    assert old_job["due_at"] == 115.0
    assert old_job["updated_at"] == 110.0
    new_job = job_by_key(db, f"sequence:{second['id']}:step:0")
    assert new_job["status"] == "pending"
    assert new_job["due_at"] == 215.0
    assert json.loads(new_job["params"]) == {
        "subscription_id": second["id"],
        "position": 0,
    }
    assert new_job["id"] != first_job["id"]

    with db.tx() as c:
        assert unsubscribe(c, key="welcome", contact_id="123", now=205.0) is True
    assert job_by_key(db, f"sequence:{first['id']}:step:0")["updated_at"] == 110.0
    assert job_by_key(db, f"sequence:{second['id']}:step:0")["status"] == "cancelled"


def test_unsubscribe_validates_key_contact_and_now(db):
    create_sequence(db, key="welcome", delay=10)
    add_contact(db)
    expect_error(
        unsubscribe, db._con, key="bad key!", contact_id="123", now=1.0,
        code="invalid_sequence",
    )
    expect_error(
        unsubscribe, db._con, key="welcome", contact_id="x", now=1.0,
        code="invalid_sequence",
    )
    expect_error(
        unsubscribe, db._con, key="welcome", contact_id="123", now=float("inf"),
        code="invalid_sequence",
    )
    assert count(db, "jobs") == 0
