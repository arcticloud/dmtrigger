from __future__ import annotations

import json

import pytest

from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    ensure_contact,
    set_consent,
)
from dmtrigger.flow import DM_WINDOW
from dmtrigger.inbox import create_thread, manual_reply
from dmtrigger.store import Store

FLOW_ID = "flow1"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "manual-reply.db")
    try:
        yield s
    finally:
        s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def add_contact(
    store: Store,
    igsid: str,
    *,
    action_at: float | None = None,
    optin: str | None = None,
) -> None:
    create_contact(
        store, igsid, {"optin": optin} if optin is not None else {}, now=1.0
    )
    if action_at is not None:
        with store.tx() as c:
            ensure_contact(c, igsid, action_at=action_at)


def add_thread(store: Store, igsid: str, *, now: float = 900.0) -> int:
    return create_thread(store, igsid, now=now)["id"]


def seed_flow(c) -> None:
    if c.execute("SELECT 1 FROM flow_defs WHERE id = ?", (FLOW_ID,)).fetchone():
        return
    c.execute(
        "INSERT INTO flow_defs (id, name, draft, active_version, created_at, updated_at)"
        " VALUES (?, 'Flow', '{}', NULL, 1.0, 1.0)",
        (FLOW_ID,),
    )
    c.execute(
        "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
        " VALUES (?, 1, '{}', 1.0)",
        (FLOW_ID,),
    )
    c.execute("UPDATE flow_defs SET active_version = 1 WHERE id = ?", (FLOW_ID,))


def add_run(
    store: Store,
    run_id: int,
    igsid: str,
    state: str,
    *,
    data: str = "{}",
    next_due_at: float | None = None,
    updated_at: float = 1.0,
) -> None:
    with store.tx() as c:
        seed_flow(c)
        c.execute(
            "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, trigger_id,"
            " source_event_id, source, current_node, state, data, seed, steps, depth,"
            " next_due_at, error, created_at, updated_at)"
            " VALUES (?, ?, 1, ?, NULL, ?, 'test', NULL, ?, ?, ?, 0, 0, ?, NULL, 1.0, ?)",
            (
                run_id,
                FLOW_ID,
                igsid,
                f"evt:{run_id}",
                state,
                data,
                run_id,
                next_due_at,
                updated_at,
            ),
        )


def add_job(
    store: Store,
    job_id: int,
    run_id: int | None,
    igsid: str | None,
    kind: str,
    status: str,
    *,
    dedupe_key: str,
    due_at: float = 50.0,
    params: str = "{}",
    updated_at: float = 1.0,
) -> None:
    with store.tx() as c:
        c.execute(
            "INSERT INTO jobs (id, flow_id, run_id, contact_id, kind, due_at, deadline_at,"
            " status, attempts, dedupe_key, priority, params, result, created_at, updated_at)"
            " VALUES (?, NULL, ?, ?, ?, ?, NULL, ?, 0, ?, 5, ?, NULL, 1.0, ?)",
            (
                job_id,
                run_id,
                igsid,
                kind,
                due_at,
                status,
                dedupe_key,
                params,
                updated_at,
            ),
        )


def thread_row(store: Store, thread_id: int):
    return store.q1("SELECT * FROM threads WHERE id = ?", (thread_id,))


def message_rows(store: Store):
    return store.q("SELECT * FROM messages ORDER BY id ASC")


def job_rows(store: Store):
    return store.q("SELECT * FROM jobs ORDER BY id ASC")


def run_row(store: Store, run_id: int):
    return store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))


# --------------------------------------------------------------------------- happy path


def test_manual_reply_queues_send_dm_agent_message_pauses_and_preserves_automation_work(
    store,
):
    add_contact(store, "1001", action_at=1000.0, optin="in")
    tid = add_thread(store, "1001", now=900.0)
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET status='snoozed', assignee='ops' WHERE id=?", (tid,)
        )
    add_run(
        store,
        1,
        "1001",
        "running",
        data='{"step":1}',
        next_due_at=1200.0,
        updated_at=10.0,
    )
    add_job(
        store,
        10,
        1,
        "1001",
        "run_step",
        "pending",
        dedupe_key="auto:1",
        due_at=1100.0,
        updated_at=11.0,
    )
    before_automation_job = tuple(
        store.q1("SELECT * FROM jobs WHERE id = 10")
    )

    text = " Hello\nworld \U0001F680 "
    message = manual_reply(
        store, tid, text, request_id="req-1", now=1500.0
    )

    assert message == {
        "id": 1,
        "thread_id": tid,
        "direction": "out",
        "author_type": "agent",
        "status": "queued",
        "text": text,
        "created_at": 1500.0,
        "type": "text",
    }

    job = store.q1("SELECT * FROM jobs WHERE dedupe_key = ?", (f"manual_reply:{tid}:req-1",))
    assert job is not None
    assert job["id"] == 11
    assert job["flow_id"] is None
    assert job["run_id"] is None
    assert job["contact_id"] == "1001"
    assert job["kind"] == "send_dm"
    assert job["due_at"] == 1500.0
    assert job["deadline_at"] == 1000.0 + DM_WINDOW
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["priority"] == 0
    assert job["params"] == json.dumps(
        {"text": text, "buttons": [], "author_type": "agent"},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert job["result"] is None
    assert job["created_at"] == 1500.0
    assert job["updated_at"] == 1500.0

    stored_message = store.q1("SELECT * FROM messages WHERE id = ?", (message["id"],))
    assert stored_message["thread_id"] == tid
    assert stored_message["direction"] == "out"
    assert stored_message["author_type"] == "agent"
    assert stored_message["text"] == text
    assert stored_message["payload"] == "{}"
    assert stored_message["external_id"] is None
    assert stored_message["job_id"] == job["id"]
    assert stored_message["status"] == "queued"
    assert stored_message["created_at"] == 1500.0

    linked = store.q1(
        "SELECT m.id, t.contact_id, j.id, j.contact_id, j.kind "
        "FROM messages m JOIN jobs j ON j.id = m.job_id "
        "JOIN threads t ON t.id = m.thread_id WHERE m.id = ?",
        (message["id"],),
    )
    assert tuple(linked) == (message["id"], "1001", job["id"], "1001", "send_dm")
    assert store.q("PRAGMA foreign_key_check") == []

    thread = thread_row(store, tid)
    assert thread["status"] == "snoozed"
    assert thread["assignee"] == "ops"
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 1
    assert thread["created_at"] == 900.0
    assert thread["updated_at"] == 1500.0

    run = run_row(store, 1)
    assert run["state"] == "paused"
    assert run["next_due_at"] == 1200.0
    assert run["updated_at"] == 1500.0
    assert json.loads(run["data"]) == {
        "step": 1,
        "_takeover": {"state": "running", "next_due_at": 1200.0},
    }

    assert tuple(store.q1("SELECT * FROM jobs WHERE id = 10")) == before_automation_job
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 2
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid='1001'")[0] == 1000.0
    assert store.q1("SELECT optin FROM contact_optins WHERE contact_id='1001'")[0] == "in"


# --------------------------------------------------------------------------- validation


def test_manual_reply_validates_thread_text_request_id_and_now_without_writing(store):
    add_contact(store, "2001", action_at=1000.0, optin="in")
    tid = add_thread(store, "2001", now=900.0)
    before_thread = tuple(thread_row(store, tid))

    def assert_clean() -> None:
        assert job_rows(store) == []
        assert message_rows(store) == []
        assert tuple(thread_row(store, tid)) == before_thread

    for bad_thread in (
        0,
        -1,
        True,
        False,
        None,
        "1",
        1.0,
        [1],
        (1 << 63),
        (1 << 63) + 1,
    ):
        assert err_code(
            manual_reply, store, bad_thread, "hello", request_id="ok", now=1100.0
        ) == "invalid_contact"
        assert_clean()

    bad_texts = [
        None,
        1,
        True,
        b"x",
        ["x"],
        {"x": 1},
        "",
        " ",
        "\n\t\r",
        "x" * 1001,
        "a" * 1000 + "b",
        "\u00e9" * 501,  # 1002 UTF-8 bytes
        "\U0001F680" * 251,  # 1004 UTF-8 bytes
        "bad\ud800",
        "bad\x00",
        "bad\x01",
        "bad\x1f",
        "bad\u202e",
    ]
    for bad_text in bad_texts:
        assert err_code(
            manual_reply, store, tid, bad_text, request_id="ok", now=1100.0
        ) == "invalid_contact"
        assert_clean()

    bad_request_ids = [
        None,
        1,
        True,
        b"x",
        ["x"],
        "",
        " ",
        "\t\n",
        "r" * 101,
        "bad\ud800",
        "bad\x00id",
        "bad\nid",
        "bad\x7fid",
        "bad\u202eid",
        "bad\u2028id",
        "bad\u200eid",
    ]
    for bad_request in bad_request_ids:
        assert err_code(
            manual_reply, store, tid, "hello", request_id=bad_request, now=1100.0
        ) == "invalid_contact"
        assert_clean()

    for bad_now in (
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        "1100",
        None,
        [1],
        10**400,
    ):
        assert err_code(
            manual_reply, store, tid, "hello", request_id="ok", now=bad_now
        ) == "invalid_contact"
        assert_clean()

    assert err_code(
        manual_reply, store, 999, "hello", request_id="ok", now=1100.0
    ) == "not_found"
    assert_clean()


def test_manual_reply_accepts_exact_utf8_byte_cap_and_one_tick_before_deadline(store):
    add_contact(store, "2101", action_at=1000.0, optin="in")
    tid = add_thread(store, "2101", now=900.0)
    text = "a" * 990 + "\n\t" + "\U0001F680" * 2
    assert len(text.encode("utf-8")) == 1000
    request_id = "r" * 100
    now = 1000.0 + DM_WINDOW - 0.001

    message = manual_reply(store, tid, text, request_id=request_id, now=now)

    assert message["text"] == text
    assert message["status"] == "queued"
    job = store.q1("SELECT * FROM jobs WHERE dedupe_key = ?", (f"manual_reply:{tid}:{request_id}",))
    assert job["deadline_at"] == 1000.0 + DM_WINDOW
    assert job["due_at"] == now
    assert json.loads(job["params"])["text"] == text


# --------------------------------------------------------------------------- opt-out / windows


def test_manual_reply_blocks_opt_out_tombstone_and_missing_or_closed_windows(store):
    add_contact(store, "3001", action_at=1000.0, optin="out")
    t_optout = add_thread(store, "3001", now=900.0)
    before_optout = tuple(thread_row(store, t_optout))
    assert err_code(
        manual_reply, store, t_optout, "hello", request_id="optout", now=1100.0
    ) == "conflict"
    assert tuple(thread_row(store, t_optout)) == before_optout

    add_contact(store, "3002", action_at=1000.0, optin="in")
    t_tomb = add_thread(store, "3002", now=900.0)
    delete_contact(store, "3002", now=1050.0)
    before_tomb = tuple(thread_row(store, t_tomb))
    assert err_code(
        manual_reply, store, t_tomb, "hello", request_id="tomb", now=1100.0
    ) == "not_found"
    assert tuple(thread_row(store, t_tomb)) == before_tomb

    add_contact(store, "3003", action_at=None, optin="in")
    t_missing = add_thread(store, "3003", now=900.0)
    before_missing = tuple(thread_row(store, t_missing))
    assert err_code(
        manual_reply, store, t_missing, "hello", request_id="missing", now=1100.0
    ) == "conflict"
    assert tuple(thread_row(store, t_missing)) == before_missing

    add_contact(store, "3004", action_at=1000.0, optin="in")
    t_zero = add_thread(store, "3004", now=900.0)
    with store.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=0 WHERE igsid='3004'")
    before_zero = tuple(thread_row(store, t_zero))
    assert err_code(
        manual_reply, store, t_zero, "hello", request_id="zero", now=1100.0
    ) == "conflict"
    assert tuple(thread_row(store, t_zero)) == before_zero

    add_contact(store, "3005", action_at=1000.0, optin="in")
    t_deadline = add_thread(store, "3005", now=900.0)
    before_deadline = tuple(thread_row(store, t_deadline))
    assert err_code(
        manual_reply,
        store,
        t_deadline,
        "hello",
        request_id="deadline",
        now=1000.0 + DM_WINDOW,
    ) == "conflict"
    assert err_code(
        manual_reply,
        store,
        t_deadline,
        "hello",
        request_id="past",
        now=1000.0 + DM_WINDOW + 0.001,
    ) == "conflict"
    assert tuple(thread_row(store, t_deadline)) == before_deadline

    assert job_rows(store) == []
    assert message_rows(store) == []
    assert store.q("PRAGMA foreign_key_check") == []


def test_manual_reply_unknown_consent_on_live_open_contact_is_not_opted_out(store):
    add_contact(store, "3101", action_at=1000.0, optin=None)
    tid = add_thread(store, "3101", now=900.0)

    message = manual_reply(store, tid, "hello", request_id="unknown", now=1100.0)

    assert message["status"] == "queued"
    assert store.q1("SELECT COUNT(*) FROM contact_optins WHERE contact_id='3101'")[0] == 0
    assert store.q1("SELECT COUNT(*) FROM jobs WHERE kind='send_dm'")[0] == 1
    assert thread_row(store, tid)["automation_paused_forever"] == 1


# --------------------------------------------------------------------------- idempotency / conflicts


def test_manual_reply_idempotency_is_scoped_per_thread(store):
    add_contact(store, "4001", action_at=1000.0, optin="in")
    add_contact(store, "4002", action_at=1000.0, optin="in")
    t1 = add_thread(store, "4001", now=900.0)
    t2 = add_thread(store, "4002", now=900.0)

    m1 = manual_reply(store, t1, "hello", request_id="same", now=1100.0)
    m2 = manual_reply(store, t2, "other text", request_id="same", now=1200.0)
    m3 = manual_reply(store, t1, "follow up", request_id="different", now=1300.0)

    assert [m1["thread_id"], m2["thread_id"], m3["thread_id"]] == [t1, t2, t1]
    assert len({m1["id"], m2["id"], m3["id"]}) == 3
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 3
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 3
    job1 = store.q1("SELECT * FROM jobs WHERE dedupe_key=?", (f"manual_reply:{t1}:same",))
    job2 = store.q1("SELECT * FROM jobs WHERE dedupe_key=?", (f"manual_reply:{t2}:same",))
    job3 = store.q1("SELECT * FROM jobs WHERE dedupe_key=?", (f"manual_reply:{t1}:different",))
    assert job1["contact_id"] == "4001" and job1["params"].find("hello") != -1
    assert job2["contact_id"] == "4002" and job2["params"].find("other text") != -1
    assert job3["contact_id"] == "4001"
    assert store.q("PRAGMA foreign_key_check") == []


def test_manual_reply_replay_returns_current_message_without_window_consent_or_pause(
    store,
):
    add_contact(store, "4101", action_at=1000.0, optin="in")
    add_contact(store, "4102", action_at=1000.0, optin="in")
    t1 = add_thread(store, "4101", now=900.0)
    t2 = add_thread(store, "4102", now=900.0)
    add_run(store, 1, "4101", "running", data='{"a":1}', next_due_at=1500.0)
    add_run(store, 2, "4102", "running", data='{"b":2}', next_due_at=1500.0)

    m1 = manual_reply(store, t1, "hello", request_id="same", now=1100.0)
    m2 = manual_reply(store, t2, "bye", request_id="same", now=1200.0)

    # Advance the stored message states and deliberately change pause/run state.
    with store.tx() as c:
        c.execute("UPDATE messages SET status='delivered' WHERE id=?", (m1["id"],))
        c.execute("UPDATE messages SET status='failed' WHERE id=?", (m2["id"],))
        c.execute(
            "UPDATE threads SET automation_paused_until=123.0, "
            "automation_paused_forever=0, updated_at=50.0 WHERE id=?",
            (t1,),
        )
        c.execute(
            "UPDATE flow_runs SET state='running', data='{}', next_due_at=1500.0, "
            "updated_at=60.0 WHERE id=1"
        )
    set_consent(store._con, "4101", "out", now=1150.0)
    delete_contact(store, "4102", now=1250.0)
    with store.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=0 WHERE igsid='4101'")

    jobs_before = [tuple(r) for r in job_rows(store)]
    messages_before = [tuple(r) for r in message_rows(store)]
    thread1_before = tuple(thread_row(store, t1))
    thread2_before = tuple(thread_row(store, t2))
    run1_before = tuple(run_row(store, 1))
    run2_before = tuple(run_row(store, 2))

    replay1 = manual_reply(
        store, t1, "hello", request_id="same", now=10**9
    )
    replay2 = manual_reply(
        store, t2, "bye", request_id="same", now=10**9
    )

    assert replay1 == {
        "id": m1["id"],
        "thread_id": t1,
        "direction": "out",
        "author_type": "agent",
        "status": "delivered",
        "text": "hello",
        "created_at": 1100.0,
        "type": "text",
    }
    assert replay2 == {
        "id": m2["id"],
        "thread_id": t2,
        "direction": "out",
        "author_type": "agent",
        "status": "failed",
        "text": "bye",
        "created_at": 1200.0,
        "type": "text",
    }
    assert [tuple(r) for r in job_rows(store)] == jobs_before
    assert [tuple(r) for r in message_rows(store)] == messages_before
    assert tuple(thread_row(store, t1)) == thread1_before
    assert tuple(thread_row(store, t2)) == thread2_before
    assert tuple(run_row(store, 1)) == run1_before
    assert tuple(run_row(store, 2)) == run2_before
    assert store.q1("SELECT optin FROM contact_optins WHERE contact_id='4101'")[0] == "out"
    assert store.q1("SELECT deleted_at FROM contacts WHERE igsid='4102'")[0] is not None


def test_manual_reply_replay_after_deadline_returns_expired_message_without_requeue(
    store,
):
    add_contact(store, "4201", action_at=1000.0, optin="in")
    tid = add_thread(store, "4201", now=900.0)
    message = manual_reply(store, tid, "hello", request_id="exp-1", now=1100.0)
    with store.tx() as c:
        c.execute("UPDATE messages SET status='expired' WHERE id=?", (message["id"],))
        c.execute(
            "UPDATE jobs SET status='expired', result='deadline' WHERE dedupe_key=?",
            (f"manual_reply:{tid}:exp-1",),
        )

    jobs_before = [tuple(r) for r in job_rows(store)]
    messages_before = [tuple(r) for r in message_rows(store)]
    thread_before = tuple(thread_row(store, tid))

    for replay_now in (1000.0 + DM_WINDOW, 1000.0 + DM_WINDOW + 5000.0):
        replay = manual_reply(
            store, tid, "hello", request_id="exp-1", now=replay_now
        )
        assert replay["id"] == message["id"]
        assert replay["status"] == "expired"
        assert replay["text"] == "hello"
        assert replay["created_at"] == 1100.0

    assert [tuple(r) for r in job_rows(store)] == jobs_before
    assert [tuple(r) for r in message_rows(store)] == messages_before
    assert tuple(thread_row(store, tid)) == thread_before


def test_manual_reply_conflicting_request_id_and_preexisting_job_raise_conflict(store):
    add_contact(store, "5001", action_at=1000.0, optin="in")
    add_contact(store, "5002", action_at=1000.0, optin="in")
    t1 = add_thread(store, "5001", now=900.0)
    t2 = add_thread(store, "5002", now=900.0)

    original = manual_reply(store, t1, "first", request_id="req", now=1100.0)
    jobs_before = [tuple(r) for r in job_rows(store)]
    messages_before = [tuple(r) for r in message_rows(store)]
    thread_before = tuple(thread_row(store, t1))

    assert err_code(
        manual_reply, store, t1, "second", request_id="req", now=1200.0
    ) == "conflict"
    assert err_code(
        manual_reply, store, t1, "second", request_id="req",
        now=1000.0 + DM_WINDOW,
    ) == "conflict"
    assert [tuple(r) for r in job_rows(store)] == jobs_before
    assert [tuple(r) for r in message_rows(store)] == messages_before
    assert tuple(thread_row(store, t1)) == thread_before
    assert store.q1("SELECT text FROM messages WHERE id=?", (original["id"],))[0] == "first"

    add_job(
        store,
        99,
        None,
        "5002",
        "send_private",
        "pending",
        dedupe_key=f"manual_reply:{t2}:pre",
        due_at=1.0,
        params="{}",
        updated_at=2.0,
    )
    existing_job = tuple(store.q1("SELECT * FROM jobs WHERE id=99"))
    thread2_before = tuple(thread_row(store, t2))
    assert err_code(
        manual_reply, store, t2, "hi", request_id="pre", now=1100.0
    ) == "conflict"
    assert tuple(store.q1("SELECT * FROM jobs WHERE id=99")) == existing_job
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 2
    assert store.q1("SELECT COUNT(*) FROM messages WHERE thread_id=?", (t2,))[0] == 0
    assert tuple(thread_row(store, t2)) == thread2_before


# --------------------------------------------------------------------------- rollback


def test_manual_reply_failure_during_pause_rolls_back_job_message_and_thread(store):
    add_contact(store, "6001", action_at=1000.0, optin="in")
    tid = add_thread(store, "6001", now=900.0)
    add_run(
        store,
        1,
        "6001",
        "running",
        data="{bad",
        next_due_at=1200.0,
        updated_at=10.0,
    )
    add_job(
        store,
        10,
        1,
        "6001",
        "run_step",
        "pending",
        dedupe_key="auto:keep",
        due_at=1100.0,
        updated_at=11.0,
    )
    jobs_before = [tuple(r) for r in job_rows(store)]
    messages_before = [tuple(r) for r in message_rows(store)]
    thread_before = tuple(thread_row(store, tid))
    run_before = tuple(run_row(store, 1))
    contact_before = tuple(store.q1("SELECT * FROM contacts WHERE igsid='6001'"))

    assert err_code(
        manual_reply, store, tid, "hello", request_id="fail", now=1300.0
    ) == "invalid_contact"

    assert [tuple(r) for r in job_rows(store)] == jobs_before
    assert [tuple(r) for r in message_rows(store)] == messages_before
    assert tuple(thread_row(store, tid)) == thread_before
    assert tuple(run_row(store, 1)) == run_before
    assert tuple(store.q1("SELECT * FROM contacts WHERE igsid='6001'")) == contact_before
    assert store.q1(
        "SELECT 1 FROM jobs WHERE dedupe_key=?", (f"manual_reply:{tid}:fail",)
    ) is None
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 0
    assert store.q("PRAGMA foreign_key_check") == []

    # A failed transaction leaves no partial row that blocks a later valid retry.
    with store.tx() as c:
        c.execute(
            "UPDATE flow_runs SET data='{\"ok\":true}' WHERE id=1"
        )
    message = manual_reply(store, tid, "hello", request_id="fail", now=1400.0)
    assert message["status"] == "queued"
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 2
    assert store.q1("SELECT COUNT(*) FROM messages")[0] == 1
    assert store.q1("SELECT state FROM flow_runs WHERE id=1")[0] == "paused"
    assert store.q("PRAGMA foreign_key_check") == []
