from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    ensure_contact,
    get_contact,
    opted_out,
    set_consent,
)
from dmtrigger.migrations import TARGET_VERSION, read_version
from dmtrigger.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "schema_v1.sql"

NONTERMINAL_FLOW_STATES = (
    "new", "greeted", "greet_unconfirmed", "refused",
    "pressed", "checking", "not_subscribed", "stale",
)
TERMINAL_FLOW_STATES = ("failed", "expired", "delivered", "unconfirmed", "cancelled")
LIVE_RUN_STATES = ("running", "waiting", "delayed", "paused")
ENDED_RUN_STATES = ("done", "failed", "cancelled")
JOB_TERMINAL_STATUSES = ("sending", "done", "failed", "unconfirmed", "cancelled", "expired")


def insert_flow(c, flow_id: int, igsid: str, state: str, *, updated_at: float = 1.0) -> None:
    c.execute(
        "INSERT INTO flows (id, word_id, igsid, username, source, greeting_idx, nonce,"
        " state, created_at, updated_at) VALUES (?, 1, ?, ?, 'dm', 0, ?, ?, 1.0, ?)",
        (flow_id, igsid, f"user-{igsid}", f"n{flow_id}", state, updated_at),
    )


def insert_job(
    c,
    job_id: int,
    *,
    flow_id: int | None = None,
    run_id: int | None = None,
    contact_id: str | None = None,
    kind: str = "send_dm",
    status: str = "pending",
    dedupe_key: str | None = None,
    due_at: float = 10.0,
    result: str | None = None,
    updated_at: float = 1.0,
) -> None:
    c.execute(
        "INSERT INTO jobs (id, flow_id, run_id, contact_id, kind, due_at, deadline_at, status,"
        " attempts, dedupe_key, priority, params, result, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, ?, 5, '{}', ?, 1.0, ?)",
        (job_id, flow_id, run_id, contact_id, kind, due_at, status,
         dedupe_key or f"job:{job_id}", result, updated_at),
    )


def insert_run(c, run_id: int, flow_id: str, version: int, contact_id: str, state: str,
               *, source_event_id: str | None = None, next_due_at: float | None = 99.0,
               updated_at: float = 1.0) -> None:
    c.execute(
        "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, source_event_id,"
        " source, state, data, seed, next_due_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'test', ?, '{}', ?, ?, 1.0, ?)",
        (run_id, flow_id, version, contact_id, source_event_id or f"evt-{run_id}",
         state, run_id, next_due_at, updated_at),
    )


def seed_product_graph(c) -> None:
    c.execute(
        "INSERT INTO flow_defs (id, name, draft, created_at, updated_at)"
        " VALUES ('flow1', 'Flow 1', '{}', 1.0, 1.0)"
    )
    c.execute(
        "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
        " VALUES ('flow1', 1, '{}', 1.0)"
    )
    c.execute("UPDATE flow_defs SET active_version = 1 WHERE id = 'flow1'")
    c.execute("INSERT INTO sequences (key, name, active) VALUES ('seq1', 'Seq 1', 1)")
    c.execute("INSERT INTO sequences (key, name, active) VALUES ('seq2', 'Seq 2', 1)")


def seed_subscription(c, sub_id: int, sequence_key: str, contact_id: str, state: str,
                      next_due_at: float | None) -> None:
    c.execute(
        "INSERT INTO sequence_subscriptions (id, sequence_key, contact_id, state,"
        " next_step, next_due_at, created_at) VALUES (?, ?, ?, ?, 1, ?, 1.0)",
        (sub_id, sequence_key, contact_id, state, next_due_at),
    )


def insert_thread(c, thread_id: int, contact_id: str) -> None:
    c.execute(
        "INSERT INTO threads (id, contact_id, status, created_at, updated_at)"
        " VALUES (?, ?, 'open', 1.0, 1.0)",
        (thread_id, contact_id),
    )


def insert_message(c, message_id: int, thread_id: int, job_id: int | None, status: str) -> None:
    c.execute(
        "INSERT INTO messages (id, thread_id, direction, author_type, text, payload,"
        " job_id, status, created_at) VALUES (?, ?, 'out', 'automation', 'hi', '{}', ?, ?, 1.0)",
        (message_id, thread_id, job_id, status),
    )


def snapshot(store: Store, table: str, where: str = "", args: tuple = ()) -> list[tuple]:
    sql = f"SELECT * FROM {table}"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY 1"
    return [tuple(row) for row in store.q(sql, args)]


def job_status(store: Store, job_id: int) -> str:
    return store.q1("SELECT status FROM jobs WHERE id = ?", (job_id,))["status"]


def message_status(store: Store, message_id: int) -> str:
    return store.q1("SELECT status FROM messages WHERE id = ?", (message_id,))["status"]


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(ContactError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    return ei.value.code


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "cancellation.db")
    yield s
    s.close()


def seed_world(store: Store) -> dict[str, list[int]]:
    """Two contacts with legacy/product work, live/ended runs, sequences, jobs and messages."""
    with store.tx() as c:
        c.execute(
            "INSERT INTO contacts (igsid, username) VALUES ('1001', 'alice'), ('1002', 'bob')"
        )
        c.execute(
            "INSERT INTO contact_optins (contact_id, optin, updated_at)"
            " VALUES ('1001', 'in', 1.0), ('1002', 'in', 1.0)"
        )
        c.execute(
            "INSERT INTO words (id, key, spec, active, created_at, updated_at)"
            " VALUES (1, 'guide', '{}', 1, 1.0, 1.0)"
        )
        seed_product_graph(c)
        insert_thread(c, 1, "1001")
        insert_thread(c, 2, "1002")

        # Legacy flows for the opting-out contact in every known state, plus history
        # and another contact's flow.
        flow_id = 10
        target_flow_id = None
        for state in NONTERMINAL_FLOW_STATES + TERMINAL_FLOW_STATES:
            insert_flow(c, flow_id, "1001", state)
            if state in NONTERMINAL_FLOW_STATES and target_flow_id is None:
                target_flow_id = flow_id
            flow_id += 1
        other_flow = flow_id
        insert_flow(c, other_flow, "1002", "greeted")

        # Product runs for the target and another contact.
        run_id = 1
        target_live_runs = []
        for state in LIVE_RUN_STATES:
            insert_run(c, run_id, "flow1", 1, "1001", state, next_due_at=50.0 + run_id)
            target_live_runs.append(run_id)
            run_id += 1
        target_ended_runs = []
        for state in ENDED_RUN_STATES:
            insert_run(c, run_id, "flow1", 1, "1001", state, next_due_at=70.0 + run_id)
            target_ended_runs.append(run_id)
            run_id += 1
        other_run = run_id
        insert_run(c, other_run, "flow1", 1, "1002", "running", next_due_at=80.0)

        # Sequence subscriptions: active target, ended target, active other.
        seed_subscription(c, 1, "seq1", "1001", "active", 100.0)
        seed_subscription(c, 2, "seq2", "1001", "completed", 200.0)
        seed_subscription(c, 3, "seq1", "1002", "active", 300.0)

        # Pending jobs: product by contact_id, migrated legacy via flow join,
        # and account-wide jobs that must never be touched.
        product_pending = [101, 102, 109, 110, 111]
        insert_job(c, 101, contact_id="1001", run_id=target_live_runs[0], dedupe_key="p:101")
        insert_job(c, 102, contact_id="1001", kind="run_step", run_id=target_live_runs[1],
                   dedupe_key="p:102")
        legacy_pending = [103, 104]
        insert_job(c, 103, flow_id=target_flow_id, kind="greet_dm", dedupe_key="l:103")
        insert_job(c, 104, flow_id=target_flow_id, kind="check", dedupe_key="l:104")
        for jid, status in [(109, "sent"), (110, "failed"), (111, "delivered")]:
            insert_job(c, jid, contact_id="1001", status="pending", dedupe_key=f"p:{jid}")
        other_pending = [105, 106]
        insert_job(c, 105, contact_id="1002", dedupe_key="o:105")
        insert_job(c, 106, flow_id=other_flow, kind="greet_dm", dedupe_key="o:106")
        account_pending = [107, 108]
        insert_job(c, 107, kind="owner_alert", dedupe_key="a:107")
        insert_job(c, 108, kind="broadcast_fanout", dedupe_key="a:108")

        # Non-pending target jobs keep their state and timestamp. In-flight product
        # sends get a suppression marker to prevent requeue after opt-in.
        target_nonpending = []
        for offset, status in enumerate(JOB_TERMINAL_STATUSES, start=20):
            jid = 200 + offset
            insert_job(c, jid, contact_id="1001", status=status,
                       dedupe_key=f"t:{jid}", result=f"r-{status}", updated_at=5.0)
            target_nonpending.append(jid)
        legacy_nonpending = []
        for offset, status in enumerate(JOB_TERMINAL_STATUSES, start=30):
            jid = 300 + offset
            insert_job(c, jid, flow_id=target_flow_id, kind="greet_dm", status=status,
                       dedupe_key=f"lt:{jid}", result=f"lr-{status}", updated_at=6.0)
            legacy_nonpending.append(jid)

        # Messages: queued linked to changed jobs become cancelled; queued linked
        # to untouched jobs stay; non-queued linked to changed jobs stay.
        # jobs.job_id / messages.job_id is unique, so each message uses its own job.
        changed_queued = []
        for jid in product_pending + legacy_pending:
            msg_id = jid - 100  # 1..11
            if jid not in (109, 110, 111):
                status = "queued"
                changed_queued.append(msg_id)
            else:
                status = {109: "sent", 110: "failed", 111: "delivered"}[jid]
            insert_message(c, msg_id, 1, jid, status)
        unchanged_messages = {}
        msg = 20
        for jid in (105, 106, 107, 108, 220, 221, 224, 330, None):
            insert_message(c, msg, 1, jid, "queued")
            unchanged_messages[msg] = "queued"
            msg += 1

    return {
        "target_live_runs": target_live_runs,
        "target_ended_runs": target_ended_runs,
        "other_run": other_run,
        "product_pending": product_pending,
        "legacy_pending": legacy_pending,
        "other_pending": other_pending,
        "account_pending": account_pending,
        "target_nonpending": target_nonpending,
        "legacy_nonpending": legacy_nonpending,
        "changed_queued": changed_queued,
        "unchanged_messages": unchanged_messages,
        "terminal_flow_start": 10 + len(NONTERMINAL_FLOW_STATES),
        "terminal_flow_end": 10 + len(NONTERMINAL_FLOW_STATES) + len(TERMINAL_FLOW_STATES) - 1,
    }


def test_opt_out_cancels_only_contacts_pending_work_runs_sequences_and_live_flows(store):
    ids = seed_world(store)
    before_other_jobs = snapshot(store, "jobs", "id IN (105, 106, 107, 108)")
    before_nonpending = snapshot(store, "jobs", "id BETWEEN 200 AND 399")
    ended_ids = ",".join(str(i) for i in ids["target_ended_runs"])
    before_ended_runs = snapshot(store, "flow_runs", f"id IN ({ended_ids})")
    before_other_runs = snapshot(store, "flow_runs", "id = ?", (ids["other_run"],))
    terminal_range = f"id BETWEEN {ids['terminal_flow_start']} AND {ids['terminal_flow_end']}"
    before_terminal_flows = snapshot(store, "flows", terminal_range)
    before_other_flows = snapshot(store, "flows", "igsid = '1002'")
    before_ended_subs = snapshot(store, "sequence_subscriptions", "id IN (2, 3)")

    with store.tx() as c:
        set_consent(c, "1001", "out", now=500.0)

    assert opted_out(store._con, "1001") is True
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1001'")[:] == ("out", 500.0)

    for jid in ids["product_pending"] + ids["legacy_pending"]:
        assert job_status(store, jid) == "cancelled"
        assert store.q1("SELECT updated_at FROM jobs WHERE id=?", (jid,))[0] == 500.0
    for jid in ids["other_pending"] + ids["account_pending"]:
        assert job_status(store, jid) == "pending"
    assert snapshot(store, "jobs", "id IN (105, 106, 107, 108)") == before_other_jobs
    after_nonpending = snapshot(store, "jobs", "id BETWEEN 200 AND 399")
    result_column = [row[1] for row in store.q("PRAGMA table_info(jobs)")].index("result")
    sending_before = next(row for row in before_nonpending if row[0] == 220)
    assert next(row for row in after_nonpending if row[0] == 220) == (
        *sending_before[:result_column], "contact opted out", *sending_before[result_column + 1:]
    )
    assert [row for row in after_nonpending if row[0] != 220] == [
        row for row in before_nonpending if row[0] != 220
    ]

    for run_id in ids["target_live_runs"]:
        row = store.q1("SELECT state, next_due_at, updated_at FROM flow_runs WHERE id=?", (run_id,))
        assert row[:] == ("cancelled", None, 500.0)
    for run_id in ids["target_ended_runs"]:
        row = store.q1("SELECT state, next_due_at, updated_at FROM flow_runs WHERE id=?", (run_id,))
        assert row[0] in ENDED_RUN_STATES
        assert row[1] == 70.0 + run_id
        assert row[2] == 1.0
    assert snapshot(store, "flow_runs", f"id IN ({ended_ids})") == before_ended_runs
    assert snapshot(store, "flow_runs", "id = ?", (ids["other_run"],)) == before_other_runs

    active = store.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=1")
    assert active[:] == ("cancelled", None)
    completed = store.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=2")
    assert completed[:] == ("completed", 200.0)
    other = store.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=3")
    assert other[:] == ("active", 300.0)
    assert snapshot(store, "sequence_subscriptions", "id IN (2, 3)") == before_ended_subs

    target_flows = store.q(
        "SELECT id, state, updated_at FROM flows WHERE igsid='1001' ORDER BY id"
    )
    cancelled_states = {row["state"] for row in target_flows if row["id"] < ids["terminal_flow_start"]}
    assert cancelled_states == {"cancelled"}
    assert all(row["updated_at"] == 500.0 for row in target_flows if row["id"] < ids["terminal_flow_start"])
    # Terminal history keeps its original state and updated_at.
    preserved = [row for row in target_flows if row["id"] >= ids["terminal_flow_start"]]
    assert [row["state"] for row in preserved] == list(TERMINAL_FLOW_STATES)
    assert all(row["updated_at"] == 1.0 for row in preserved)
    assert snapshot(store, "flows", terminal_range) == before_terminal_flows
    assert snapshot(store, "flows", "igsid = '1002'") == before_other_flows

    for msg_id in ids["changed_queued"]:
        assert message_status(store, msg_id) == "cancelled"
    for msg_id, status in ids["unchanged_messages"].items():
        assert message_status(store, msg_id) == status
    assert store.q("PRAGMA foreign_key_check") == []


def test_delete_contact_cancels_work_and_preserves_tombstone_history(store):
    ids = seed_world(store)
    assert delete_contact(store, "1001", now=700.0) is True
    assert get_contact(store, "1001") is None
    assert store.q1("SELECT username, first_name, email, deleted_at FROM contacts WHERE igsid='1001'")[:] == (
        None, None, None, 700.0,
    )
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1001'")[:] == ("in", 1.0)
    for jid in ids["product_pending"] + ids["legacy_pending"]:
        assert job_status(store, jid) == "cancelled"
    for run_id in ids["target_live_runs"]:
        assert store.q1("SELECT state, next_due_at FROM flow_runs WHERE id=?", (run_id,))[:] == ("cancelled", None)
    assert store.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=1")[:] == ("cancelled", None)
    assert all(row["state"] == "cancelled" for row in
               store.q("SELECT state FROM flows WHERE igsid='1001' AND id BETWEEN 10 AND 17"))
    for msg_id in ids["changed_queued"]:
        assert message_status(store, msg_id) == "cancelled"

    # Repeated tombstone delete is false and leaves the timestamp unchanged.
    dead_at = store.q1("SELECT deleted_at FROM contacts WHERE igsid='1001'")[0]
    assert delete_contact(store, "1001", now=800.0) is False
    assert store.q1("SELECT deleted_at FROM contacts WHERE igsid='1001'")[0] == dead_at == 700.0
    assert err_code(delete_contact, store, "bad", now=900.0) == "invalid_contact"
    assert err_code(set_consent, store._con, "1001", "in", now=900.0) == "not_found"
    assert delete_contact(store, "999", now=900.0) is False


def test_repeated_opt_out_keeps_consent_timestamp_and_cancels_new_pending_work(store):
    ids = seed_world(store)
    with store.tx() as c:
        set_consent(c, "1001", "out", now=500.0)
    first_cancelled = snapshot(store, "jobs", "id IN (101, 102, 103, 104)")
    with store.tx() as c:
        insert_job(c, 900, contact_id="1001", kind="send_dm", status="pending", updated_at=2.0)
    with store.tx() as c:
        set_consent(c, "1001", "out", now=900.0)

    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1001'")[:] == ("out", 500.0)
    assert job_status(store, 900) == "cancelled"
    assert store.q1("SELECT updated_at FROM jobs WHERE id=900")[0] == 900.0
    assert snapshot(store, "jobs", "id IN (101, 102, 103, 104)") == first_cancelled
    assert opted_out(store._con, "1001") is True


def test_explicit_opt_in_never_changes_cancelled_rows(store):
    ids = seed_world(store)
    with store.tx() as c:
        set_consent(c, "1001", "out", now=500.0)
    cancelled_jobs = snapshot(store, "jobs", "status = 'cancelled'")
    cancelled_runs = snapshot(store, "flow_runs", "state = 'cancelled'")
    cancelled_subs = snapshot(store, "sequence_subscriptions", "state = 'cancelled'")
    cancelled_flows = snapshot(store, "flows", "state = 'cancelled'")
    cancelled_messages = snapshot(store, "messages", "status = 'cancelled'")

    with store.tx() as c:
        set_consent(c, "1001", "in", now=1000.0)

    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='1001'")[:] == ("in", 1000.0)
    assert opted_out(store._con, "1001") is False
    assert snapshot(store, "jobs", "status = 'cancelled'") == cancelled_jobs
    assert snapshot(store, "flow_runs", "state = 'cancelled'") == cancelled_runs
    assert snapshot(store, "sequence_subscriptions", "state = 'cancelled'") == cancelled_subs
    assert snapshot(store, "flows", "state = 'cancelled'") == cancelled_flows
    assert snapshot(store, "messages", "status = 'cancelled'") == cancelled_messages
    assert ids["product_pending"][0] == 101


def test_opt_out_and_delete_roll_back_atomically_with_caller_transaction(store):
    seed_world(store)
    before = {
        table: snapshot(store, table)
        for table in ("contacts", "contact_optins", "jobs", "messages", "flow_runs",
                      "sequence_subscriptions", "flows")
    }

    with pytest.raises(RuntimeError):
        with store.tx() as c:
            set_consent(c, "1001", "out", now=500.0)
            assert job_status(store, 101) == "cancelled"
            raise RuntimeError("rollback opt-out")
    for table, rows in before.items():
        assert snapshot(store, table) == rows

    # If any cancellation statement fails, the tombstone and earlier updates roll back.
    with store.tx() as c:
        c.execute(
            "CREATE TRIGGER fail_cancel_flow BEFORE UPDATE OF state ON flows "
            "WHEN OLD.igsid = '1001' BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        delete_contact(store, "1001", now=600.0)
    with store.tx() as c:
        c.execute("DROP TRIGGER fail_cancel_flow")
    for table, rows in before.items():
        assert snapshot(store, table) == rows


def test_update_contact_opt_out_uses_same_cancellation_path(store):
    seed_world(store)
    from dmtrigger.contacts import update_contact

    updated = update_contact(store, "1001", {"username": "renamed", "optin": "out"}, now=600.0)
    assert updated["username"] == "renamed" and updated["optin"] == "out"
    for jid in (101, 102, 103, 104):
        assert job_status(store, jid) == "cancelled"
    assert store.q1("SELECT state, next_due_at FROM flow_runs WHERE id=1")[:] == ("cancelled", None)
    assert store.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=1")[:] == ("cancelled", None)


def test_opt_out_with_no_work_and_create_out_is_safe(store):
    created = create_contact(store, "555", {"username": "new", "optin": "out"}, now=10.0)
    assert created["optin"] == "out"
    with store.tx() as c:
        ensure_contact(c, "556")
    with store.tx() as c:
        set_consent(c, "556", "out", now=20.0)
    assert store.q1("SELECT optin, updated_at FROM contact_optins WHERE contact_id='556'")[:] == ("out", 20.0)
    assert err_code(set_consent, store._con, "bad", "out", now=1.0) == "invalid_contact"


def test_migrated_v1_legacy_jobs_and_flows_cancel_by_flow_association(tmp_path):
    path = tmp_path / "historical.db"
    raw = sqlite3.connect(path, isolation_level=None)
    try:
        raw.executescript(FIXTURE.read_text(encoding="utf-8"))
        raw.execute("INSERT INTO meta (key, value) VALUES ('schema', '1')")
        raw.execute(
            "INSERT INTO words (id, key, spec, active, created_at, updated_at)"
            " VALUES (1, 'guide', '{}', 1, 1.0, 1.0)"
        )
        raw.execute("INSERT INTO contacts (igsid, username) VALUES ('1001', 'alice'), ('1002', 'bob')")
        raw.execute(
            "INSERT INTO flows (id, word_id, igsid, username, source, greeting_idx, nonce,"
            " state, created_at, updated_at) VALUES"
            " (10, 1, '1001', 'alice', 'dm', 0, 'a', 'greeted', 1.0, 1.0),"
            " (11, 1, '1001', 'alice', 'dm', 0, 'b', 'refused', 1.0, 1.0),"
            " (12, 1, '1001', 'alice', 'dm', 0, 'c', 'delivered', 1.0, 1.0),"
            " (13, 1, '1002', 'bob', 'dm', 0, 'd', 'greeted', 1.0, 1.0)"
        )
        raw.execute(
            "INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts,"
            " dedupe_key, priority, params, result, created_at, updated_at) VALUES"
            " (20, 10, 'greet_dm', 2.0, NULL, 'pending', 0, 'legacy-pending', 1, '{}', NULL, 1.0, 1.0),"
            " (21, 11, 'greet_catchup', 3.0, NULL, 'pending', 0, 'legacy-catchup', 4, '{}', NULL, 1.0, 1.0),"
            " (22, 10, 'greet_dm', 4.0, NULL, 'unconfirmed', 1, 'legacy-sent', 1, '{}', 'r', 1.0, 1.0),"
            " (23, 12, 'check', 5.0, NULL, 'pending', 0, 'legacy-terminal-flow', 0, '{}', NULL, 1.0, 1.0),"
            " (24, 13, 'greet_dm', 6.0, NULL, 'pending', 0, 'other-legacy', 1, '{}', NULL, 1.0, 1.0)"
        )
    finally:
        raw.close()

    db = Store(path)
    try:
        assert read_version(db._con) == TARGET_VERSION
        with db.tx() as c:
            seed_product_graph(c)
            insert_thread(c, 1, "1001")
            insert_job(c, 30, contact_id="1001", kind="send_dm", dedupe_key="product-pending")
            insert_job(c, 31, contact_id="1001", kind="send_dm", status="sending", dedupe_key="product-sending")
            insert_job(c, 32, kind="owner_alert", dedupe_key="account-wide")
            insert_run(c, 1, "flow1", 1, "1001", "running", next_due_at=10.0)
            seed_subscription(c, 1, "seq1", "1001", "active", 11.0)
            insert_message(c, 1, 1, 20, "queued")
            insert_message(c, 2, 1, 32, "queued")
        with db.tx() as c:
            set_consent(c, "1001", "out", now=900.0)

        # Migrated legacy jobs (contact_id NULL) are reached via flows.igsid.
        assert job_status(db, 20) == "cancelled"
        assert job_status(db, 21) == "cancelled"
        assert job_status(db, 30) == "cancelled"
        assert job_status(db, 22) == "unconfirmed"
        assert job_status(db, 23) == "cancelled"
        assert job_status(db, 24) == "pending"
        assert job_status(db, 31) == "sending"
        assert job_status(db, 32) == "pending"
        assert db.q1("SELECT flow_id, contact_id, run_id FROM jobs WHERE id=20")[:] == (10, None, None)
        assert db.q1("SELECT state FROM flows WHERE id=10")[0] == "cancelled"
        assert db.q1("SELECT state FROM flows WHERE id=11")[0] == "cancelled"
        assert db.q1("SELECT state FROM flows WHERE id=12")[0] == "delivered"
        assert db.q1("SELECT state FROM flows WHERE id=13")[0] == "greeted"
        assert db.q1("SELECT state, next_due_at FROM flow_runs WHERE id=1")[:] == ("cancelled", None)
        assert db.q1("SELECT state, next_due_at FROM sequence_subscriptions WHERE id=1")[:] == ("cancelled", None)
        assert message_status(db, 1) == "cancelled"
        assert message_status(db, 2) == "queued"
        assert db.q("PRAGMA foreign_key_check") == []
    finally:
        db.close()
