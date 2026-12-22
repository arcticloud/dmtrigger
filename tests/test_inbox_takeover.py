from __future__ import annotations

import json
import math
import sqlite3

import pytest

from dmtrigger.contacts import ContactError, create_contact, delete_contact, set_consent
from dmtrigger.inbox import (
    create_thread,
    ensure_thread,
    get_thread,
    is_paused,
    resume_elapsed,
    set_pause,
)
from dmtrigger.store import Store

MAX_SQLITE_INT = (1 << 63) - 1
FLOW_ID = "flow1"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "takeover.db")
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


def add_contact(store: Store, igsid: str, *, optin: str | None = None) -> None:
    create_contact(store, igsid, {"optin": optin} if optin is not None else {}, now=1.0)


def seed_flow(c) -> None:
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
        seed_flow(c) if c.execute(
            "SELECT 1 FROM flow_defs WHERE id = ?", (FLOW_ID,)
        ).fetchone() is None else None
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
    job_id: int | None,
    run_id: int | None,
    igsid: str | None,
    kind: str,
    status: str,
    *,
    dedupe_key: str | None = None,
    due_at: float = 50.0,
    params: str = "{}",
    updated_at: float = 1.0,
) -> int:
    with store.tx() as c:
        if job_id is None:
            cur = c.execute(
                "INSERT INTO jobs (flow_id, run_id, contact_id, kind, due_at, deadline_at,"
                " status, attempts, dedupe_key, priority, params, result, created_at, updated_at)"
                " VALUES (NULL, ?, ?, ?, ?, NULL, ?, 0, ?, 5, ?, NULL, 1.0, ?)",
                (
                    run_id,
                    igsid,
                    kind,
                    due_at,
                    status,
                    dedupe_key or f"job:{run_id}:{kind}:{status}:{due_at}",
                    params,
                    updated_at,
                ),
            )
            return int(cur.lastrowid)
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
                dedupe_key or f"job:{job_id}",
                params,
                updated_at,
            ),
        )
        return job_id


def run_row(store: Store, run_id: int):
    return store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))


def thread_row(store: Store, igsid: str):
    return store.q1("SELECT * FROM threads WHERE contact_id = ?", (igsid,))


def run_data(store: Store, run_id: int) -> dict:
    return json.loads(run_row(store, run_id)["data"])


def jobs_for(store: Store, run_id: int) -> list:
    return store.q(
        "SELECT * FROM jobs WHERE run_id = ? ORDER BY id ASC", (run_id,)
    )


# --------------------------------------------------------------------------- is_paused / validation


def test_is_paused_finite_infinite_exact_expiry_and_missing_thread(store):
    add_contact(store, "1001")
    with store.tx() as c:
        assert is_paused(c, "1001", now=50.0) is False
        assert is_paused(c, "999", now=50.0) is False
    assert store.q("SELECT * FROM threads") == []

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=100.0, now=50.0)
    row = thread_row(store, "1001")
    assert row["automation_paused_until"] == 100.0
    assert row["automation_paused_forever"] == 0
    with store.tx() as c:
        assert is_paused(c, "1001", now=50.0) is True
        assert is_paused(c, "1001", now=99.999) is True
        assert is_paused(c, "1001", now=100.0) is False
        assert is_paused(c, "1001", now=100.001) is False

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=50.0)
    row = thread_row(store, "1001")
    assert row["automation_paused_until"] is None
    assert row["automation_paused_forever"] == 1
    with store.tx() as c:
        assert is_paused(c, "1001", now=10.0) is True
        assert is_paused(c, "1001", now=10**12) is True

    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)
    row = thread_row(store, "1001")
    assert row["automation_paused_until"] is None
    assert row["automation_paused_forever"] == 0
    with store.tx() as c:
        assert is_paused(c, "1001", now=200.0) is False


@pytest.mark.parametrize("bad_now", [
    float("nan"), float("inf"), float("-inf"), True, False, "1", None,
    [1], 10**400,
])
def test_is_paused_validates_now_and_contact_id(store, bad_now):
    add_contact(store, "1001")
    assert err_code(is_paused, store._con, "1001", now=bad_now) == "invalid_contact"
    assert err_code(is_paused, store._con, "bad", now=1.0) == "invalid_contact"
    assert err_code(is_paused, store._con, 1001, now=1.0) == "invalid_contact"
    assert err_code(is_paused, store._con, None, now=1.0) == "invalid_contact"


def test_set_pause_validates_arguments_without_writing(store):
    add_contact(store, "1001")
    for bad in (1, 0, "yes", None, []):
        assert err_code(
            set_pause, store._con, "1001", paused=bad, until=None, now=10.0
        ) == "invalid_contact"
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "10", None, 10**400):
        assert err_code(
            set_pause, store._con, "1001", paused=True, until=20.0, now=bad_now
        ) == "invalid_contact"
    for bad_until in (
        float("nan"), float("inf"), float("-inf"), True, False, "20", [], 10**400,
    ):
        assert err_code(
            set_pause, store._con, "1001", paused=True, until=bad_until, now=10.0
        ) == "invalid_contact"
    for bad_until in (10.0, 9.999, 0.0, -1.0):
        assert err_code(
            set_pause, store._con, "1001", paused=True, until=bad_until, now=10.0
        ) == "invalid_contact"
    for bad_until in (10.0, 20.0, float("nan"), False, "x"):
        assert err_code(
            set_pause, store._con, "1001", paused=False, until=bad_until, now=10.0
        ) == "invalid_contact"
    for bad_id in ("", "bad", "1001 ", 1001, None, True):
        assert err_code(
            set_pause, store._con, bad_id, paused=True, until=None, now=10.0
        ) == "invalid_contact"
    assert store.q("SELECT * FROM threads") == []


def test_set_pause_never_creates_thread_for_missing_or_deleted_contact(store):
    add_contact(store, "1002")
    assert err_code(
        set_pause, store._con, "999", paused=True, until=None, now=10.0
    ) == "not_found"
    assert err_code(
        set_pause, store._con, "999", paused=False, until=None, now=10.0
    ) == "not_found"
    assert store.q("SELECT * FROM threads") == []

    add_contact(store, "1003")
    delete_contact(store, "1003", now=2.0)
    assert err_code(
        set_pause, store._con, "1003", paused=True, until=50.0, now=10.0
    ) == "not_found"
    assert err_code(
        set_pause, store._con, "1003", paused=False, until=None, now=10.0
    ) == "not_found"
    assert thread_row(store, "1003") is None

    # A tombstoned contact with historical thread still cannot be paused or resumed.
    with store.tx() as c:
        set_pause(c, "1002", paused=True, until=50.0, now=10.0)
    delete_contact(store, "1002", now=20.0)
    before_thread = tuple(thread_row(store, "1002"))
    before_run = store.q("SELECT * FROM flow_runs")
    assert err_code(
        set_pause, store._con, "1002", paused=True, until=None, now=30.0
    ) == "not_found"
    assert err_code(
        set_pause, store._con, "1002", paused=False, until=None, now=30.0
    ) == "not_found"
    assert tuple(thread_row(store, "1002")) == before_thread
    assert store.q("SELECT * FROM flow_runs") == before_run


# --------------------------------------------------------------------------- pause snapshots


def test_pause_snapshots_live_runs_preserves_data_due_and_terminal_rows(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"foo":"bar","nested":{"x":[1,2]},"n":3}', next_due_at=150.0, updated_at=10.0)
    add_run(store, 2, "1001", "waiting", data='{"await":"button"}', next_due_at=None, updated_at=10.0)
    add_run(store, 3, "1001", "delayed", data='{"delay":true}', next_due_at=250.0, updated_at=10.0)
    add_run(store, 4, "1001", "done", data='{"terminal":"done"}', next_due_at=5.0, updated_at=10.0)
    add_run(store, 5, "1001", "failed", data='{"terminal":"failed"}', next_due_at=6.0, updated_at=10.0)
    add_run(store, 6, "1001", "cancelled", data='{"terminal":"cancelled"}', next_due_at=7.0, updated_at=10.0)
    add_run(store, 7, "1001", "paused", data='{"kept":1,"_takeover":{"state":"delayed","next_due_at":99.0}}', next_due_at=99.0, updated_at=11.0)
    add_contact(store, "1002")
    add_run(store, 8, "1002", "running", data='{"other":true}', next_due_at=333.0, updated_at=12.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=100.0)

    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 1
    assert thread["updated_at"] == 100.0
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 0

    expected = {
        1: ("running", 150.0, {"foo": "bar", "nested": {"x": [1, 2]}, "n": 3}),
        2: ("waiting", None, {"await": "button"}),
        3: ("delayed", 250.0, {"delay": True}),
    }
    for run_id, (state, due, original) in expected.items():
        row = run_row(store, run_id)
        assert row["state"] == "paused"
        assert row["next_due_at"] == due
        assert row["updated_at"] == 100.0
        data = json.loads(row["data"])
        assert data == {**original, "_takeover": {"state": state, "next_due_at": due}}
        assert data["_takeover"]["state"] == state

    for run_id, terminal_state in ((4, "done"), (5, "failed"), (6, "cancelled")):
        row = run_row(store, run_id)
        assert row["state"] == terminal_state
        assert json.loads(row["data"]) == {"terminal": terminal_state}
        assert row["next_due_at"] == {4: 5.0, 5: 6.0, 6: 7.0}[run_id]
        assert row["updated_at"] == 10.0
        assert "_takeover" not in json.loads(row["data"])

    # An already paused run is not re-snapshotted.
    row7 = run_row(store, 7)
    assert row7["state"] == "paused"
    assert json.loads(row7["data"]) == {
        "kept": 1, "_takeover": {"state": "delayed", "next_due_at": 99.0},
    }
    assert row7["next_due_at"] == 99.0
    assert row7["updated_at"] == 11.0

    # Other contacts are untouched.
    row8 = run_row(store, 8)
    assert row8["state"] == "running"
    assert json.loads(row8["data"]) == {"other": True}
    assert row8["next_due_at"] == 333.0
    assert store.q("PRAGMA foreign_key_check") == []


def test_repeated_pause_changes_timeout_without_overwriting_saved_state(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"keep":"yes"}', next_due_at=300.0, updated_at=5.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=200.0, now=100.0)
    saved_data = run_row(store, 1)["data"]
    saved_updated = run_row(store, 1)["updated_at"]
    saved_takeover = json.loads(saved_data)["_takeover"]

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=500.0, now=120.0)
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] == 500.0
    assert thread["automation_paused_forever"] == 0
    assert thread["updated_at"] == 120.0
    assert run_row(store, 1)["data"] == saved_data
    assert run_row(store, 1)["updated_at"] == saved_updated
    assert json.loads(run_row(store, 1)["data"])["_takeover"] == saved_takeover

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=130.0)
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 1
    assert run_row(store, 1)["data"] == saved_data
    assert run_row(store, 1)["next_due_at"] == 300.0

    # Switching back from infinite to a finite timeout also just updates the thread.
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=400.0, now=140.0)
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] == 400.0
    assert thread["automation_paused_forever"] == 0
    assert run_row(store, 1)["data"] == saved_data
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 0


def test_pause_preserves_thread_status_assignee_and_created_fields(store):
    add_contact(store, "1001")
    created = create_thread(store, "1001", now=50.0)
    tid = created["id"]
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET status='snoozed', assignee='ops' WHERE id=?", (tid,)
        )
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=250.0, now=100.0)
    thread = get_thread(store, tid)
    assert thread["status"] == "snoozed"
    assert thread["assignee"] == "ops"
    assert thread["created_at"] == 50.0
    assert thread["updated_at"] == 100.0
    assert thread["automation_paused_until"] == 250.0
    assert thread["automation_paused_forever"] is False

    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=150.0)
    thread = get_thread(store, tid)
    assert thread["status"] == "snoozed"
    assert thread["assignee"] == "ops"
    assert thread["created_at"] == 50.0
    assert thread["updated_at"] == 150.0
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] is False


def test_pause_rejects_invalid_live_run_data_without_writing(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data="{bad", next_due_at=100.0)
    before = tuple(run_row(store, 1))
    with store.tx() as c:
        with pytest.raises(ContactError) as ei:
            set_pause(c, "1001", paused=True, until=None, now=10.0)
    assert ei.value.code == "invalid_contact"
    assert tuple(run_row(store, 1)) == before
    assert thread_row(store, "1001") is None

    add_contact(store, "1002")
    add_run(store, 2, "1002", "running", data='{"x":1,"_takeover":{"state":"running"}}', next_due_at=100.0)
    before = tuple(run_row(store, 2))
    with store.tx() as c:
        with pytest.raises(ContactError):
            set_pause(c, "1002", paused=True, until=None, now=10.0)
    assert tuple(run_row(store, 2)) == before
    assert thread_row(store, "1002") is None


# --------------------------------------------------------------------------- resume


def test_resume_restores_states_and_waiting_never_gets_jobs(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"a":1}', next_due_at=150.0)
    add_run(store, 2, "1001", "waiting", data='{"await":1}', next_due_at=None)
    add_run(store, 3, "1001", "delayed", data='{"b":2}', next_due_at=80.0)
    add_run(store, 4, "1001", "delayed", data='{"c":3}', next_due_at=None)
    add_run(store, 5, "1001", "delayed", data='{"d":4}', next_due_at=300.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=200.0, now=100.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=250.0)

    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0
    assert thread["updated_at"] == 250.0

    assert run_row(store, 1)["state"] == "running"
    assert run_row(store, 1)["next_due_at"] == 150.0
    assert run_row(store, 1)["updated_at"] == 250.0
    assert run_data(store, 1) == {"a": 1}
    assert run_row(store, 2)["state"] == "waiting"
    assert run_data(store, 2) == {"await": 1}
    assert run_row(store, 3)["state"] == "delayed"
    assert run_data(store, 3) == {"b": 2}
    assert run_row(store, 4)["state"] == "delayed"
    assert run_data(store, 4) == {"c": 3}
    assert run_row(store, 5)["state"] == "delayed"
    assert run_data(store, 5) == {"d": 4}
    for run_id in range(1, 6):
        assert "_takeover" not in run_data(store, run_id)

    # Waiting runs create no jobs; running/delayed runs get exactly one each.
    assert jobs_for(store, 2) == []
    expected_due = {1: 250.0, 3: 250.0, 4: 250.0, 5: 300.0}
    for run_id, due in expected_due.items():
        jobs = jobs_for(store, run_id)
        assert len(jobs) == 1
        job = jobs[0]
        assert job["flow_id"] is None
        assert job["run_id"] == run_id
        assert job["contact_id"] == "1001"
        assert job["kind"] == "run_step"
        assert job["status"] == "pending"
        assert job["due_at"] == due
        assert job["deadline_at"] is None
        assert job["attempts"] == 0
        assert job["priority"] == 5
        assert job["params"] == "{}"
        assert job["result"] is None
        assert job["dedupe_key"] == f"resume:{run_id}:0"
        assert job["created_at"] == 250.0
        assert job["updated_at"] == 250.0
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 4
    assert store.q("PRAGMA foreign_key_check") == []


def test_resume_key_uses_max_prior_job_id_across_statuses(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", next_due_at=10.0)
    add_job(store, 5, 1, "1001", "send_dm", "done")
    add_job(store, 9, 1, "1001", "action_http", "failed")
    add_run(store, 2, "1001", "delayed", next_due_at=None)
    add_job(store, 7, 2, "1001", "send_dm", "cancelled")
    add_job(store, 12, 2, "1001", "run_step", "expired")
    add_job(store, 15, 2, "1001", "action_http", "unconfirmed")

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=100.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)

    jobs1 = jobs_for(store, 1)
    new1 = [j for j in jobs1 if j["kind"] == "run_step"]
    assert len(new1) == 1
    assert new1[0]["dedupe_key"] == "resume:1:9"
    assert new1[0]["due_at"] == 200.0
    assert new1[0]["params"] == "{}"

    jobs2 = jobs_for(store, 2)
    new2 = [j for j in jobs2 if j["status"] == "pending" and j["kind"] == "run_step"]
    assert len(new2) == 1
    assert new2[0]["dedupe_key"] == "resume:2:15"
    assert new2[0]["due_at"] == 200.0
    assert new2[0]["params"] == "{}"

    # Terminal prior jobs remain untouched.
    assert store.q1("SELECT status FROM jobs WHERE id=5")[0] == "done"
    assert store.q1("SELECT status FROM jobs WHERE id=9")[0] == "failed"
    assert store.q1("SELECT status FROM jobs WHERE id=12")[0] == "expired"
    assert store.q1("SELECT status FROM jobs WHERE id=15")[0] == "unconfirmed"


def test_resume_reuses_existing_pending_or_sending_effect_for_run(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", next_due_at=80.0)
    add_job(store, 10, 1, "1001", "run_step", "pending", due_at=70.0, updated_at=20.0)
    add_run(store, 2, "1001", "delayed", next_due_at=90.0)
    add_job(store, 11, 2, "1001", "send_dm", "sending", due_at=60.0, updated_at=21.0)
    add_run(store, 3, "1001", "running", next_due_at=80.0)
    add_job(store, 12, 3, "1001", "action_http", "pending", due_at=75.0, updated_at=22.0)
    add_run(store, 4, "1001", "delayed", next_due_at=80.0)
    add_job(store, 13, 4, "1001", "run_step", "done", due_at=50.0, updated_at=23.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=100.0)
    before = {
        row["id"]: tuple(row)
        for row in store.q("SELECT * FROM jobs WHERE id IN (10, 11, 12, 13)")
    }
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)

    for run_id in (1, 2, 3):
        assert [j["id"] for j in jobs_for(store, run_id)] == [
            {1: 10, 2: 11, 3: 12}[run_id]
        ]
    for job_id, row_before in before.items():
        assert tuple(store.q1("SELECT * FROM jobs WHERE id=?", (job_id,))) == row_before

    # Completed effect is not queued/in-flight, so a fresh continuation is made.
    jobs4 = jobs_for(store, 4)
    assert [j["id"] for j in jobs4][0] == 13
    assert len(jobs4) == 2
    new4 = jobs4[1]
    assert new4["kind"] == "run_step"
    assert new4["status"] == "pending"
    assert new4["dedupe_key"] == "resume:4:13"
    assert new4["due_at"] == 200.0
    assert new4["params"] == "{}"


def test_resume_preserves_cancelled_failed_done_and_stale_cancelled_paused_rows(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"a":1}', next_due_at=150.0)
    add_run(store, 2, "1001", "waiting", data='{"b":2}', next_due_at=None)
    add_run(store, 3, "1001", "done", data='{"keep":"done","_takeover":{"state":"running"}}', next_due_at=1.0)
    add_run(store, 4, "1001", "failed", data='{"keep":"failed"}', next_due_at=2.0)
    add_run(store, 5, "1001", "cancelled", data='{"keep":"cancelled"}', next_due_at=3.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=100.0)
    # Simulate a cancellation racing with takeover: row becomes terminally
    # cancelled while retaining the old pause metadata.
    with store.tx() as c:
        c.execute(
            "UPDATE flow_runs SET state='cancelled', updated_at=110.0 WHERE id=2"
        )
    terminal_before = {
        run_id: tuple(run_row(store, run_id)) for run_id in (2, 3, 4, 5)
    }

    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)

    assert run_row(store, 1)["state"] == "running"
    assert run_data(store, 1) == {"a": 1}
    assert len(jobs_for(store, 1)) == 1
    for run_id, before in terminal_before.items():
        assert tuple(run_row(store, run_id)) == before
    assert jobs_for(store, 2) == []
    assert json.loads(run_row(store, 2)["data"]) == {
        "b": 2, "_takeover": {"state": "waiting", "next_due_at": None},
    }
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 1


def test_resume_never_resumes_opted_out_contact(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"a":1}', next_due_at=150.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=200.0, now=100.0)
    set_consent(store._con, "1001", "out", now=110.0)
    assert thread_row(store, "1001") is not None
    assert is_paused(store._con, "1001", now=120.0) is True

    # A paused row on an opted-out contact must not advance or queue new work.
    with store.tx() as c:
        c.execute(
            "UPDATE flow_runs SET state='paused', data=?, next_due_at=150.0 WHERE id=1",
            ('{"a":1,"_takeover":{"state":"running","next_due_at":150.0}}',),
        )
    before = tuple(run_row(store, 1))
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)
    assert tuple(run_row(store, 1)) == before
    assert jobs_for(store, 1) == []
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0
    assert store.q1("SELECT optin FROM contact_optins WHERE contact_id='1001'")[0] == "out"

    # An expired finite pause for an opted-out contact is cleaned up without resuming.
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET automation_paused_until=50.0, automation_paused_forever=0 "
            "WHERE contact_id='1001'"
        )
    with store.tx() as c:
        assert resume_elapsed(c, now=50.0) == 1
    assert tuple(run_row(store, 1)) == before
    assert jobs_for(store, 1) == []
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0


def test_resume_elapsed_never_resumes_tombstoned_contact(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"a":1}', next_due_at=150.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=50.0, now=10.0)
    delete_contact(store, "1001", now=20.0)
    # Force a paused row with takeover metadata for the tombstoned contact.
    with store.tx() as c:
        c.execute(
            "UPDATE flow_runs SET state='paused', data=?, next_due_at=150.0 WHERE id=1",
            ('{"a":1,"_takeover":{"state":"running","next_due_at":150.0}}',),
        )
    before = tuple(run_row(store, 1))
    with store.tx() as c:
        assert resume_elapsed(c, now=50.0) == 1
    assert tuple(run_row(store, 1)) == before
    assert jobs_for(store, 1) == []
    thread = thread_row(store, "1001")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0

    # Explicit resume rejects a tombstoned contact (and does not create a thread).
    assert err_code(
        set_pause, store._con, "1001", paused=False, until=None, now=60.0
    ) == "not_found"


# --------------------------------------------------------------------------- invalid paused data


@pytest.mark.parametrize(("bad_data", "bad_due"), [
    ("{bad", 100.0),
    ("[]", 100.0),
    ("null", 100.0),
    ('{"x":1}', 100.0),
    ('{"_takeover":null}', 100.0),
    ('{"_takeover":[]}', 100.0),
    ('{"_takeover":"running"}', 100.0),
    ('{"_takeover":{}}', 100.0),
    ('{"_takeover":{"state":"paused"}}', 100.0),
    ('{"_takeover":{"state":"done"}}', 100.0),
    ('{"_takeover":{"state":"bogus"}}', 100.0),
    ('{"_takeover":{"state":1}}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":"100"}}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":true}}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":101.0}}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":100.0}}', None),
    ('{"_takeover":{"state":"running","next_due_at":100.0},"x":NaN}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":100.0},"x":Infinity}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":100.0},"x":1e999}', 100.0),
    ('{"_takeover":{"state":"running","next_due_at":100.0},"x":"\\ud800"}', 100.0),
])
def test_reject_invalid_paused_run_data_atomically(store, bad_data, bad_due):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "paused", data=bad_data, next_due_at=bad_due, updated_at=20.0)
    created = create_thread(store, "1001", now=10.0)
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET automation_paused_until=50.0, automation_paused_forever=0, "
            "updated_at=15.0 WHERE id=?",
            (created["id"],),
        )
    before_thread = tuple(thread_row(store, "1001"))
    before_run = tuple(run_row(store, 1))

    with store.tx() as c:
        with pytest.raises(ContactError) as ei:
            set_pause(c, "1001", paused=False, until=None, now=50.0)
    assert isinstance(ei.value, ValueError)
    assert ei.value.code == "invalid_contact"
    assert tuple(thread_row(store, "1001")) == before_thread
    assert tuple(run_row(store, 1)) == before_run
    assert store.q("SELECT * FROM jobs") == []

    # resume_elapsed uses the same validation and also leaves state untouched.
    with store.tx() as c:
        with pytest.raises(ContactError):
            resume_elapsed(c, now=50.0)
    assert tuple(thread_row(store, "1001")) == before_thread
    assert tuple(run_row(store, 1)) == before_run
    assert store.q("SELECT * FROM jobs") == []


def test_resume_accepts_snapshot_without_due_key_using_run_column(store):
    add_contact(store, "1001")
    add_run(
        store, 1, "1001", "paused",
        data='{"keep":true,"_takeover":{"state":"running"}}',
        next_due_at=150.0,
    )
    created = create_thread(store, "1001", now=10.0)
    with store.tx() as c:
        c.execute(
            "UPDATE threads SET automation_paused_until=50.0, automation_paused_forever=0 "
            "WHERE id=?",
            (created["id"],),
        )
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)
    assert run_row(store, 1)["state"] == "running"
    assert run_data(store, 1) == {"keep": True}
    jobs = jobs_for(store, 1)
    assert len(jobs) == 1
    assert jobs[0]["due_at"] == 200.0
    assert jobs[0]["dedupe_key"] == "resume:1:0"


def test_resume_elapsed_prevalidates_whole_batch_before_writing(store):
    add_contact(store, "1001")
    add_contact(store, "1002")
    add_run(store, 1, "1001", "running", next_due_at=100.0)
    add_run(store, 2, "1002", "paused", data='{"_takeover":{"state":"bogus"}}', next_due_at=100.0)
    for igsid, until in (("1001", 50.0), ("1002", 60.0)):
        tid = create_thread(store, igsid, now=10.0)["id"]
        with store.tx() as c:
            c.execute(
                "UPDATE threads SET automation_paused_until=?, automation_paused_forever=0 "
                "WHERE id=?",
                (until, tid),
            )
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=50.0, now=20.0)
    # 1001 is valid and expires earlier, 1002 is invalid and expires later.
    before_threads = [tuple(r) for r in store.q("SELECT * FROM threads ORDER BY id")]
    before_runs = [tuple(r) for r in store.q("SELECT * FROM flow_runs ORDER BY id")]

    with store.tx() as c:
        with pytest.raises(ContactError):
            resume_elapsed(c, now=100.0)
    assert [tuple(r) for r in store.q("SELECT * FROM threads ORDER BY id")] == before_threads
    assert [tuple(r) for r in store.q("SELECT * FROM flow_runs ORDER BY id")] == before_runs
    assert store.q("SELECT * FROM jobs") == []


# --------------------------------------------------------------------------- resume_elapsed


def test_resume_elapsed_finite_expired_batches_deterministic(store):
    contacts = ["1001", "1002", "1003", "1004", "1005", "1006"]
    for igsid in contacts:
        add_contact(store, igsid)
    # Thread ids follow contact creation order: 1001 -> 1, 1002 -> 2, ...
    expiries = {
        "1001": (100.0, 0),   # finite, expires at now, thread id 1
        "1002": (90.0, 0),    # finite, earliest expiry, thread id 2
        "1003": (100.0, 0),   # finite, same expiry, thread id 3
        "1004": (None, 1),    # infinite forever flag
        "1005": (200.0, 0),   # finite, not yet expired
        "1006": (50.0, 1),    # forever flag wins even with stale finite until
    }
    for i, igsid in enumerate(contacts, start=1):
        add_run(store, i, igsid, "running", data=json.dumps({"c": igsid}), next_due_at=150.0)
        tid = create_thread(store, igsid, now=10.0)["id"]
        assert tid == i
        until, forever = expiries[igsid]
        with store.tx() as c:
            c.execute(
                "UPDATE threads SET automation_paused_until=?, automation_paused_forever=? "
                "WHERE id=?",
                (until, forever, tid),
            )
        with store.tx() as c:
            set_pause(c, igsid, paused=True, until=until if until else None, now=20.0)
            # Reapply the deliberately stale finite until for the forever row.
            c.execute(
                "UPDATE threads SET automation_paused_until=?, automation_paused_forever=? "
                "WHERE id=?",
                (until, forever, tid),
            )

    with store.tx() as c:
        assert is_paused(c, "1001", now=100.0) is False
    # Merely observing expiry does not mutate paused runs.
    assert run_row(store, 1)["state"] == "paused"

    with store.tx() as c:
        assert resume_elapsed(c, now=100.0, limit=2) == 2
    # Earliest expiry (1002) then same-expiry lower thread id (1001).
    assert run_row(store, 2)["state"] == "running"
    assert len(jobs_for(store, 2)) == 1
    assert run_row(store, 1)["state"] == "running"
    assert len(jobs_for(store, 1)) == 1
    assert run_row(store, 3)["state"] == "paused"
    assert jobs_for(store, 3) == []
    for igsid, run_id in (("1004", 4), ("1005", 5), ("1006", 6)):
        assert run_row(store, run_id)["state"] == "paused"
        assert jobs_for(store, run_id) == []
        assert thread_row(store, igsid)["automation_paused_until"] == expiries[igsid][0]

    with store.tx() as c:
        assert resume_elapsed(c, now=100.0, limit=2) == 1
    assert run_row(store, 3)["state"] == "running"
    assert len(jobs_for(store, 3)) == 1
    assert thread_row(store, "1003")["automation_paused_until"] is None
    assert thread_row(store, "1003")["automation_paused_forever"] == 0

    with store.tx() as c:
        assert resume_elapsed(c, now=100.0, limit=2) == 0
    # The forever-flagged row is still paused even though its until is 50.
    assert thread_row(store, "1006")["automation_paused_forever"] == 1
    assert thread_row(store, "1006")["automation_paused_until"] == 50.0
    assert run_row(store, 6)["state"] == "paused"

    # At the future expiry only 1005 remains finite.
    with store.tx() as c:
        assert resume_elapsed(c, now=200.0) == 1
    assert run_row(store, 5)["state"] == "running"
    assert len(jobs_for(store, 5)) == 1


@pytest.mark.parametrize("bad_limit", [
    0, -1, True, False, 1.0, "1", None, [1], MAX_SQLITE_INT + 1, 10**400,
])
def test_resume_elapsed_validates_limit_and_now_without_writing(store, bad_limit):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", next_due_at=100.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=50.0, now=10.0)
    before_thread = tuple(thread_row(store, "1001"))
    before_run = tuple(run_row(store, 1))
    assert err_code(
        resume_elapsed, store._con, now=100.0, limit=bad_limit
    ) == "invalid_contact"
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "100", None, 10**400):
        assert err_code(
            resume_elapsed, store._con, now=bad_now, limit=1
        ) == "invalid_contact"
    assert tuple(thread_row(store, "1001")) == before_thread
    assert tuple(run_row(store, 1)) == before_run
    assert store.q("SELECT * FROM jobs") == []


# --------------------------------------------------------------------------- transactions / reuse


def test_pause_and_resume_rollback_with_caller_transaction(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"x":1}', next_due_at=150.0, updated_at=5.0)
    before_run = tuple(run_row(store, 1))

    with pytest.raises(RuntimeError):
        with store.tx() as c:
            set_pause(c, "1001", paused=True, until=None, now=100.0)
            assert run_row(store, 1)["state"] == "paused"
            raise RuntimeError("rollback pause")
    assert thread_row(store, "1001") is None
    assert tuple(run_row(store, 1)) == before_run

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=200.0, now=100.0)
    paused_run = tuple(run_row(store, 1))
    paused_thread = tuple(thread_row(store, "1001"))

    with pytest.raises(RuntimeError):
        with store.tx() as c:
            set_pause(c, "1001", paused=False, until=None, now=250.0)
            assert run_row(store, 1)["state"] == "running"
            assert len(jobs_for(store, 1)) == 1
            raise RuntimeError("rollback resume")
    assert tuple(run_row(store, 1)) == paused_run
    assert tuple(thread_row(store, "1001")) == paused_thread
    assert store.q("SELECT * FROM jobs") == []

    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=250.0)
    assert run_row(store, 1)["state"] == "running"
    assert len(jobs_for(store, 1)) == 1


def test_helpers_participate_in_plain_sqlite_transaction_and_never_commit(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "delayed", data='{"x":1}', next_due_at=150.0)
    raw = sqlite3.connect(store.path, isolation_level=None)
    try:
        raw.execute("BEGIN IMMEDIATE")
        assert raw.in_transaction is True
        tid = ensure_thread(raw, "1001", now=10.0)
        set_pause(raw, "1001", paused=True, until=50.0, now=10.0)
        assert raw.in_transaction is True
        assert is_paused(raw, "1001", now=20.0) is True
        assert raw.execute("SELECT state FROM flow_runs WHERE id=1").fetchone()[0] == "paused"
        raw.execute("ROLLBACK")
        assert raw.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0
        assert raw.execute("SELECT state FROM flow_runs WHERE id=1").fetchone()[0] == "delayed"

        raw.execute("BEGIN IMMEDIATE")
        tid2 = ensure_thread(raw, "1001", now=10.0)
        assert tid2 == tid
        set_pause(raw, "1001", paused=True, until=50.0, now=10.0)
        raw.execute("COMMIT")
        assert raw.execute("SELECT state FROM flow_runs WHERE id=1").fetchone()[0] == "paused"

        raw.execute("BEGIN IMMEDIATE")
        assert resume_elapsed(raw, now=50.0) == 1
        assert raw.in_transaction is True
        assert raw.execute("SELECT state FROM flow_runs WHERE id=1").fetchone()[0] == "delayed"
        assert raw.execute("SELECT COUNT(*) FROM jobs WHERE run_id=1").fetchone()[0] == 1
        raw.execute("ROLLBACK")
        assert raw.execute("SELECT state FROM flow_runs WHERE id=1").fetchone()[0] == "paused"
        assert raw.execute("SELECT COUNT(*) FROM jobs WHERE run_id=1").fetchone()[0] == 0

        raw.execute("BEGIN IMMEDIATE")
        assert resume_elapsed(raw, now=50.0) == 1
        raw.execute("COMMIT")
    finally:
        raw.close()
    assert run_row(store, 1)["state"] == "delayed"
    assert len(jobs_for(store, 1)) == 1


def test_repeated_pause_resume_cycles_advance_stable_resume_keys(store):
    add_contact(store, "1001")
    add_run(store, 1, "1001", "running", data='{"k":"v"}', next_due_at=150.0)

    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=200.0, now=100.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=220.0)
    jobs = jobs_for(store, 1)
    assert len(jobs) == 1
    assert jobs[0]["dedupe_key"] == "resume:1:0"
    assert jobs[0]["due_at"] == 220.0
    first_job_id = jobs[0]["id"]

    # Resume again without a new pause is a no-op.
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=230.0)
    assert len(jobs_for(store, 1)) == 1

    # Second pause snapshots the restored running state again.
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=300.0, now=240.0)
    assert run_data(store, 1) == {
        "k": "v", "_takeover": {"state": "running", "next_due_at": 150.0},
    }
    # The still-pending continuation from the first resume is reused.
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=350.0)
    jobs = jobs_for(store, 1)
    assert len(jobs) == 1
    assert jobs[0]["id"] == first_job_id
    assert run_data(store, 1) == {"k": "v"}

    # Once that continuation is terminal, a later resume uses the next stable key.
    with store.tx() as c:
        c.execute("UPDATE jobs SET status='done' WHERE id=?", (first_job_id,))
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=380.0, now=360.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=400.0)
    jobs = jobs_for(store, 1)
    assert [j["id"] for j in jobs][0] == first_job_id
    assert len(jobs) == 2
    assert jobs[1]["dedupe_key"] == f"resume:1:{first_job_id}"
    assert jobs[1]["due_at"] == 400.0
    assert run_data(store, 1) == {"k": "v"}


def test_json_payload_preserves_unicode_and_nested_data_without_sql_interpolation(store):
    add_contact(store, "1001")
    payload = {
        "text": "Привет, ' OR 1=1 --",
        "nested": {"emoji": "\U0001F680", "list": [1, 2.5, None, True]},
    }
    add_run(store, 1, "1001", "running", data=json.dumps(payload, ensure_ascii=False), next_due_at=120.0)
    with store.tx() as c:
        set_pause(c, "1001", paused=True, until=None, now=10.0)
    paused = run_data(store, 1)
    assert paused["text"] == payload["text"]
    assert paused["nested"] == payload["nested"]
    assert paused["_takeover"] == {"state": "running", "next_due_at": 120.0}
    with store.tx() as c:
        set_pause(c, "1001", paused=False, until=None, now=200.0)
    assert run_data(store, 1) == payload
    assert store.q1("SELECT COUNT(*) FROM flow_runs")[0] == 1
    assert store.q1("SELECT COUNT(*) FROM jobs")[0] == 1
