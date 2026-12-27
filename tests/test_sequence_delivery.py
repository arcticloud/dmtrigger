"""Sequence step delivery: eligibility, linked inbox message, completion and replay."""
from __future__ import annotations

import json

import pytest

from dmtrigger.contacts import delete_contact, ensure_contact, set_consent
from dmtrigger.flow import DM_WINDOW
from dmtrigger.inbox import set_pause
from dmtrigger.sequence_delivery import complete_step, process_step
from dmtrigger.sequences import SequenceError, save_sequence, subscribe, unsubscribe
from dmtrigger.store import Store


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "sequence_delivery.db")
    try:
        yield store
    finally:
        store.close()


def create_sequence(db, key="welcome", *, active=True, steps=None):
    spec = {
        "key": key,
        "name": f"Sequence {key}",
        "active": active,
        "steps": steps
        if steps is not None
        else [
            {
                "delay_s": 60,
                "message": {
                    "text": "first",
                    "buttons": [{"title": "Open", "url": "https://example.test/one"}],
                },
            },
            {"delay_s": 120, "message": {"text": "second"}},
        ],
    }
    return save_sequence(db, spec, create=True)


def add_contact(db, igsid="123", *, action_at=900.0):
    with db.tx() as c:
        ensure_contact(c, igsid, action_at=action_at)


def add_thread(db, contact_id="123", *, until=None, forever=0, status="open", now=1.0):
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO threads (contact_id, status, automation_paused_until, "
            "automation_paused_forever, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (contact_id, status, until, forever, now, now),
        )
        return int(cur.lastrowid)


def subscribe_one(db, *, key="welcome", contact_id="123", now=1000.0):
    with db.tx() as c:
        return subscribe(c, key=key, contact_id=contact_id, now=now)


def expect_error(fn, *args, code, **kwargs) -> SequenceError:
    with pytest.raises(SequenceError) as ei:
        fn(*args, **kwargs)
    assert ei.value.code == code
    assert isinstance(ei.value.message, str) and ei.value.message
    return ei.value


def job_by_key(db, dedupe_key):
    return db.q1("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe_key,))


def subscription_row(db, subscription_id):
    return db.q1(
        "SELECT id, sequence_key, contact_id, state, next_step, next_due_at, created_at "
        "FROM sequence_subscriptions WHERE id = ?",
        (subscription_id,),
    )


def count(db, table):
    return db.q1(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def test_worker_delivers_the_sequence_and_waits_for_each_delay(env):
    db = env.store
    create_sequence(db)
    add_contact(db, action_at=env.clock())
    sub = subscribe_one(db, now=env.clock())
    env.drain()
    assert not env.meta.posts()

    env.clock.advance(60)
    env.drain()
    [(_, first)] = env.meta.posts()
    assert first["message"]["attachment"]["payload"]["text"] == "first"
    assert subscription_row(db, sub["id"])["next_due_at"] == env.clock() + 120

    env.clock.advance(120)
    env.drain()
    assert env.meta.posts()[-1][1]["message"] == {"text": "second"}
    assert subscription_row(db, sub["id"])["state"] == "done"
    assert [r["status"] for r in db.q("SELECT status FROM messages ORDER BY id")] == [
        "delivered", "delivered",
    ]


def test_worker_waits_on_takeover_then_expires_a_queued_sequence_dm(env):
    db = env.store
    create_sequence(db)
    add_contact(db, action_at=env.clock() - DM_WINDOW + 62)
    sub = subscribe_one(db, now=env.clock())
    env.clock.advance(60)
    assert env.worker.tick()
    with db.tx() as c:
        set_pause(c, "123", paused=True, until=None, now=env.clock())
    env.drain()
    assert job_by_key(db, f"sequence:{sub['id']}:send:0")["status"] == "pending"
    env.clock.advance(2)
    env.drain()
    assert job_by_key(db, f"sequence:{sub['id']}:send:0")["status"] == "expired"
    assert not env.meta.posts()
    assert subscription_row(db, sub["id"])["next_step"] == 0


def test_process_step_queues_send_dm_and_linked_message_idempotently(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    before_sub = subscription_row(db, sub["id"])

    with db.tx() as c:
        outcome = process_step(
            c, subscription_id=sub["id"], position=0, now=1000.0
        )

    assert outcome["outcome"] == "queued"
    assert outcome["subscription_id"] == sub["id"]
    assert outcome["position"] == 0
    assert outcome["deadline_at"] == 900.0 + DM_WINDOW

    job = job_by_key(db, f"sequence:{sub['id']}:send:0")
    assert outcome["job_id"] == job["id"]
    assert job["kind"] == "send_dm"
    assert job["contact_id"] == "123"
    assert job["flow_id"] is None
    assert job["run_id"] is None
    assert job["status"] == "pending"
    assert job["due_at"] == 1000.0
    assert job["deadline_at"] == 900.0 + DM_WINDOW
    assert job["priority"] == 6
    assert job["created_at"] == 1000.0
    assert job["updated_at"] == 1000.0
    assert json.loads(job["params"]) == {
        "text": "first",
        "buttons": [
            {"type": "web_url", "url": "https://example.test/one", "title": "Open"}
        ],
        "author_type": "automation",
        "subscription_id": sub["id"],
        "position": 0,
    }

    thread = db.q1("SELECT * FROM threads WHERE contact_id = '123'")
    assert thread["status"] == "open"
    assert thread["created_at"] == 1000.0
    assert thread["updated_at"] == 1000.0
    assert thread["automation_paused_forever"] == 0
    assert thread["automation_paused_until"] is None
    message = db.q1("SELECT * FROM messages WHERE job_id = ?", (job["id"],))
    assert outcome["message_id"] == message["id"]
    assert tuple(message) == (
        message["id"],
        thread["id"],
        "out",
        "automation",
        "first",
        "{}",
        None,
        job["id"],
        "queued",
        1000.0,
        None,
    )
    assert tuple(subscription_row(db, sub["id"])) == tuple(before_sub)

    jobs_before = count(db, "jobs")
    messages_before = count(db, "messages")
    threads_before = count(db, "threads")
    with db.tx() as c:
        replay = process_step(
            c, subscription_id=sub["id"], position=0, now=1000.0
        )
    assert replay == outcome
    assert count(db, "jobs") == jobs_before
    assert count(db, "messages") == messages_before
    assert count(db, "threads") == threads_before
    assert tuple(subscription_row(db, sub["id"])) == tuple(before_sub)


def test_second_step_reuses_existing_thread_and_cannot_duplicate_message(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    thread_id = add_thread(db, until=1200.0, now=950.0)

    with db.tx() as c:
        deferred = process_step(c, subscription_id=sub["id"], position=0, now=1100.0)
    assert deferred["outcome"] == "deferred"
    assert deferred["job_id"] is None
    assert count(db, "jobs") == 1
    assert count(db, "messages") == 0

    with db.tx() as c:
        first = process_step(c, subscription_id=sub["id"], position=0, now=1200.0)
        second = process_step(c, subscription_id=sub["id"], position=0, now=1200.0)
    assert first["outcome"] == "queued"
    assert second == first
    assert count(db, "threads") == 1
    assert count(db, "messages") == 1
    message = db.q1("SELECT * FROM messages WHERE job_id = ?", (first["job_id"],))
    assert message["thread_id"] == thread_id
    thread = db.q1("SELECT * FROM threads WHERE id = ?", (thread_id,))
    assert thread["automation_paused_until"] == 1200.0
    assert thread["updated_at"] == 1200.0


def test_process_step_paused_returns_deferred_without_writes(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    thread_id = add_thread(db, forever=1, until=None, now=990.0)
    before_sub = subscription_row(db, sub["id"])
    jobs = [tuple(row) for row in db.q("SELECT * FROM jobs ORDER BY id")]
    thread_before = tuple(db.q1("SELECT * FROM threads WHERE id = ?", (thread_id,)))

    with db.tx() as c:
        outcome = process_step(c, subscription_id=sub["id"], position=0, now=1000.0)

    assert outcome == {
        "outcome": "deferred",
        "reason": "paused",
        "subscription_id": sub["id"],
        "position": 0,
        "job_id": None,
        "message_id": None,
        "deadline_at": None,
    }
    assert tuple(subscription_row(db, sub["id"])) == tuple(before_sub)
    assert [tuple(row) for row in db.q("SELECT * FROM jobs ORDER BY id")] == jobs
    assert count(db, "messages") == 0
    assert tuple(db.q1("SELECT * FROM threads WHERE id = ?", (thread_id,))) == thread_before
    assert count(db, "threads") == 1


def test_process_step_rejects_stale_wrong_position_inactive_and_cancelled(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)

    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=1, now=1000.0,
        code="conflict",
    )
    with db.tx() as c:
        c.execute(
            "UPDATE sequence_subscriptions SET next_step = 1 WHERE id = ?",
            (sub["id"],),
        )
    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=0, now=1000.0,
        code="conflict",
    )
    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=2, now=1000.0,
        code="conflict",
    )
    for state in ("done", "failed", "cancelled"):
        with db.tx() as c:
            c.execute(
                "UPDATE sequence_subscriptions SET state = ? WHERE id = ?",
                (state, sub["id"]),
            )
        expect_error(
            process_step, db._con, subscription_id=sub["id"], position=1, now=1000.0,
            code="conflict",
        )

    assert count(db, "jobs") == 1
    assert count(db, "messages") == 0
    assert count(db, "threads") == 0


def test_process_step_rejects_inactive_sequence_consent_tombstone_and_closed_window(db):
    create_sequence(db)
    create_sequence(db, key="other")
    add_contact(db, "123", action_at=900.0)
    add_contact(db, "456", action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    other = subscribe_one(db, key="other", contact_id="456", now=1000.0)
    with db.tx() as c:
        c.execute("UPDATE sequences SET active = 0 WHERE key = 'welcome'")
    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=0, now=1000.0,
        code="conflict",
    )
    with db.tx() as c:
        c.execute("UPDATE sequences SET active = 1 WHERE key = 'welcome'")
        set_consent(c, "123", "out", now=1000.0)
    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=0, now=1000.0,
        code="conflict",
    )
    delete_contact(db, "456", now=1000.0)
    expect_error(
        process_step, db._con, subscription_id=other["id"], position=0, now=1000.0,
        code="conflict",
    )
    assert subscription_row(db, other["id"])["state"] == "cancelled"

    with db.tx() as c:
        set_consent(c, "123", "in", now=1000.0)
    sub = subscribe_one(db, now=1000.0)
    jobs_before = count(db, "jobs")
    for last_action in (None, 0.0, 1000.0 - DM_WINDOW):
        with db.tx() as c:
            c.execute(
                "UPDATE contacts SET last_user_action_at = ? WHERE igsid = '123'",
                (last_action,),
            )
        expect_error(
            process_step, db._con, subscription_id=sub["id"], position=0, now=1000.0,
            code="conflict",
        )

    # Exactly one second inside the window is still eligible.
    with db.tx() as c:
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid = '123'",
            (1000.0 - DM_WINDOW + 1.0,),
        )
    with db.tx() as c:
        outcome = process_step(c, subscription_id=sub["id"], position=0, now=1000.0)
    assert outcome["outcome"] == "queued"
    assert job_by_key(db, f"sequence:{sub['id']}:send:0")["deadline_at"] == 1001.0
    assert count(db, "jobs") == jobs_before + 1
    assert count(db, "threads") == 1


def test_process_step_rejects_malformed_step_without_writing(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    with db.tx() as c:
        c.execute(
            "UPDATE sequence_steps SET spec = '{\"text\":\"ok\",\"buttons\":[{}]}' "
            "WHERE sequence_key = 'welcome' AND position = 0"
        )
    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=0, now=1000.0,
        code="conflict",
    )
    assert count(db, "jobs") == 1
    assert count(db, "messages") == 0
    assert count(db, "threads") == 0


def test_complete_step_advances_then_marks_subscription_done(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    with db.tx() as c:
        first = process_step(c, subscription_id=sub["id"], position=0, now=1060.0)

    with db.tx() as c:
        done = complete_step(
            c, subscription_id=sub["id"], position=0, status="done", now=1100.0
        )
    assert done["outcome"] == "advanced"
    assert done["subscription_id"] == sub["id"]
    assert done["position"] == 0
    assert done["state"] == "active"
    assert done["next_step"] == 1
    assert done["next_due_at"] == 1220.0
    next_job = job_by_key(db, f"sequence:{sub['id']}:step:1")
    assert done["job_id"] == next_job["id"]
    assert next_job["kind"] == "sequence_step"
    assert next_job["status"] == "pending"
    assert next_job["due_at"] == 1220.0
    assert next_job["deadline_at"] is None
    assert next_job["priority"] == 5
    assert next_job["created_at"] == 1100.0
    assert json.loads(next_job["params"]) == {
        "subscription_id": sub["id"],
        "position": 1,
    }
    row = subscription_row(db, sub["id"])
    assert (row["state"], row["next_step"], row["next_due_at"]) == ("active", 1, 1220.0)

    with db.tx() as c:
        second = process_step(c, subscription_id=sub["id"], position=1, now=1220.0)
        finished = complete_step(
            c, subscription_id=sub["id"], position=1, status="done", now=1300.0
        )
    assert second["outcome"] == "queued"
    assert job_by_key(db, f"sequence:{sub['id']}:send:1")["params"] == json.dumps(
        {
            "text": "second",
            "buttons": [],
            "author_type": "automation",
            "subscription_id": sub["id"],
            "position": 1,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    assert finished == {
        "outcome": "done",
        "subscription_id": sub["id"],
        "position": 1,
        "state": "done",
        "next_step": 2,
        "next_due_at": None,
        "job_id": None,
    }
    row = subscription_row(db, sub["id"])
    assert (row["state"], row["next_step"], row["next_due_at"]) == ("done", 2, None)
    assert count(db, "jobs") == 4
    assert count(db, "messages") == 2
    assert first["job_id"] != second["job_id"]

    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=1,
        status="done", now=1400.0, code="conflict",
    )
    assert count(db, "jobs") == 4


@pytest.mark.parametrize("status", ["failed", "expired", "unconfirmed", "cancelled"])
def test_complete_step_non_definitive_statuses_end_the_subscription(db, status):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    with db.tx() as c:
        sent = process_step(c, subscription_id=sub["id"], position=0, now=1060.0)
    jobs_before = count(db, "jobs")
    messages_before = count(db, "messages")

    with db.tx() as c:
        result = complete_step(
            c, subscription_id=sub["id"], position=0, status=status, now=1100.0, reason="rejected"
        )

    assert result == {
        "outcome": "stopped",
        "subscription_id": sub["id"],
        "position": 0,
        "state": "failed",
        "reason": "rejected",
        "next_step": 0,
        "next_due_at": None,
        "job_id": None,
    }
    row = subscription_row(db, sub["id"])
    assert (row["state"], row["next_step"], row["next_due_at"]) == ("failed", 0, None)
    assert count(db, "jobs") == jobs_before
    assert count(db, "messages") == messages_before
    assert job_by_key(db, f"sequence:{sub['id']}:step:1") is None
    assert db.q1("SELECT status FROM jobs WHERE id = ?", (sent["job_id"],))["status"] == "pending"


def test_complete_step_done_respects_inactive_sequence_and_consent(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    with db.tx() as c:
        process_step(c, subscription_id=sub["id"], position=0, now=1060.0)
    before_sub = tuple(subscription_row(db, sub["id"]))
    jobs_before = count(db, "jobs")

    with db.tx() as c:
        c.execute("UPDATE sequences SET active = 0 WHERE key = 'welcome'")
    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=0,
        status="done", now=1100.0, code="conflict",
    )
    assert tuple(subscription_row(db, sub["id"])) == before_sub

    with db.tx() as c:
        c.execute("UPDATE sequences SET active = 1 WHERE key = 'welcome'")
        set_consent(c, "123", "out", now=1101.0)
    cancelled = tuple(subscription_row(db, sub["id"]))
    assert cancelled[3] == "cancelled" and cancelled[5] is None
    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=0,
        status="done", now=1102.0, code="conflict",
    )
    assert tuple(subscription_row(db, sub["id"])) == cancelled

    delete_contact(db, "123", now=1103.0)
    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=0,
        status="done", now=1104.0, code="conflict",
    )
    assert tuple(subscription_row(db, sub["id"])) == cancelled
    assert count(db, "jobs") == jobs_before


def test_cancellation_is_preserved_on_replayed_process_and_complete(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    with db.tx() as c:
        sent = process_step(c, subscription_id=sub["id"], position=0, now=1060.0)
        assert unsubscribe(c, key="welcome", contact_id="123", now=1070.0) is True

    cancelled_sub = tuple(subscription_row(db, sub["id"]))
    assert cancelled_sub[3] == "cancelled"
    assert cancelled_sub[5] is None
    all_jobs = [tuple(row) for row in db.q("SELECT * FROM jobs ORDER BY id")]
    message_before = tuple(
        db.q1("SELECT * FROM messages WHERE job_id = ?", (sent["job_id"],))
    )
    assert message_before[8] == "cancelled"

    expect_error(
        process_step, db._con, subscription_id=sub["id"], position=0, now=1080.0,
        code="conflict",
    )
    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=0,
        status="done", now=1080.0, code="conflict",
    )
    expect_error(
        complete_step, db._con, subscription_id=sub["id"], position=0,
        status="failed", now=1080.0, code="conflict",
    )
    assert tuple(subscription_row(db, sub["id"])) == cancelled_sub
    assert [tuple(row) for row in db.q("SELECT * FROM jobs ORDER BY id")] == all_jobs
    assert tuple(
        db.q1("SELECT * FROM messages WHERE job_id = ?", (sent["job_id"],))
    ) == message_before
    assert job_by_key(db, f"sequence:{sub['id']}:step:1") is None


def test_caller_transaction_rolls_back_process_and_completion(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)

    with pytest.raises(RuntimeError, match="abort process"):
        with db.tx() as c:
            result = process_step(
                c, subscription_id=sub["id"], position=0, now=1060.0
            )
            assert result["outcome"] == "queued"
            raise RuntimeError("abort process")
    assert count(db, "jobs") == 1
    assert count(db, "messages") == 0
    assert count(db, "threads") == 0

    with db.tx() as c:
        process_step(c, subscription_id=sub["id"], position=0, now=1060.0)
    before_sub = tuple(subscription_row(db, sub["id"]))
    jobs_before = count(db, "jobs")
    with pytest.raises(RuntimeError, match="abort complete"):
        with db.tx() as c:
            result = complete_step(
                c, subscription_id=sub["id"], position=0, status="done", now=1100.0
            )
            assert result["outcome"] == "advanced"
            raise RuntimeError("abort complete")
    assert tuple(subscription_row(db, sub["id"])) == before_sub
    assert count(db, "jobs") == jobs_before
    assert job_by_key(db, f"sequence:{sub['id']}:step:1") is None


def test_validation_rejects_bad_ids_positions_status_and_now(db):
    create_sequence(db)
    add_contact(db, action_at=900.0)
    sub = subscribe_one(db, now=1000.0)
    for bad_id in (0, -1, True, "1", None):
        expect_error(
            process_step, db._con, subscription_id=bad_id, position=0, now=1000.0,
            code="invalid_sequence",
        )
        expect_error(
            complete_step, db._con, subscription_id=bad_id, position=0,
            status="done", now=1000.0, code="invalid_sequence",
        )
    for bad_pos in (-1, True, "0", None):
        expect_error(
            process_step, db._con, subscription_id=sub["id"], position=bad_pos, now=1000.0,
            code="invalid_sequence",
        )
    for bad_now in (True, float("nan"), float("inf"), "1"):
        expect_error(
            process_step, db._con, subscription_id=sub["id"], position=0, now=bad_now,
            code="invalid_sequence",
        )
    for bad_status in ("pending", "sending", "queued", None, 1):
        expect_error(
            complete_step, db._con, subscription_id=sub["id"], position=0,
            status=bad_status, now=1000.0, code="invalid_sequence",
        )
    expect_error(
        process_step, db._con, subscription_id=999, position=0, now=1000.0,
        code="not_found",
    )
    expect_error(
        complete_step, db._con, subscription_id=999, position=0,
        status="done", now=1000.0, code="not_found",
    )
    assert count(db, "jobs") == 1
    assert count(db, "messages") == 0
