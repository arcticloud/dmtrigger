from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from dmtrigger.delivery import (
    ACCOUNT_LEVEL_KINDS,
    KIND_PRIORITY,
    EnqueueConflict,
    EnqueueError,
    enqueue,
)
from dmtrigger.migrations import TARGET_VERSION, read_version
from dmtrigger.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "schema_v1.sql"

EXPECTED_PRIORITIES = {
    "send_dm": 0,
    "send_private": 2,
    "send_comment": 3,
    "run_step": 5,
    "action_http": 5,
    "sequence_step": 5,
    "broadcast_fanout": 5,
    "owner_alert": 5,
    "meta_request": 5,
    "hide_comment": 6,
}


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def seed_runtime(c: sqlite3.Connection) -> None:
    """Contacts and flow runs needed by enqueue FK/association checks."""
    c.execute(
        "INSERT INTO contacts (igsid, username) VALUES (?, ?), (?, ?)",
        ("1001", "alice", "1002", "bob"),
    )
    c.execute(
        "INSERT INTO flow_defs (id, name, draft, created_at, updated_at)"
        " VALUES ('flow1', 'Flow', '{}', 1.0, 1.0)"
    )
    c.execute(
        "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
        " VALUES ('flow1', 1, '{}', 1.0)"
    )
    c.execute("UPDATE flow_defs SET active_version = 1 WHERE id = 'flow1'")
    c.execute(
        "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, source_event_id,"
        " source, state, data, seed, created_at, updated_at)"
        " VALUES (1, 'flow1', 1, '1001', 'evt1', 'test', 'running', '{}', 1, 1.0, 1.0)"
    )
    c.execute(
        "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, source_event_id,"
        " source, state, data, seed, created_at, updated_at)"
        " VALUES (2, 'flow1', 1, '1002', 'evt2', 'test', 'running', '{}', 2, 1.0, 1.0)"
    )


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "account.db")
    with db.tx() as c:
        seed_runtime(c)
    try:
        yield db
    finally:
        db.close()


def job_row(store: Store, dedupe_key: str):
    return store.q1("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe_key,))


# --------------------------------------------------------------------------- exports


def test_exports_kind_priorities_and_account_level_set():
    assert KIND_PRIORITY == EXPECTED_PRIORITIES
    assert ACCOUNT_LEVEL_KINDS == {"broadcast_fanout", "owner_alert", "meta_request"}


def test_every_kind_enqueues_with_flow_id_null_and_explicit_priority(store):
    for index, kind in enumerate(KIND_PRIORITY):
        key = f"kind:{kind}"
        contact = None if kind in ACCOUNT_LEVEL_KINDS else "1001"
        with store.tx() as c:
            job_id = enqueue(
                c,
                kind,
                contact_id=contact,
                dedupe_key=key,
                due_at=10.0 + index,
                now=5.0,
                params={},
            )
        row = job_row(store, key)
        assert row["id"] == job_id
        assert row["flow_id"] is None
        assert row["kind"] == kind
        assert row["contact_id"] == contact
        assert row["priority"] == EXPECTED_PRIORITIES[kind]
        assert row["due_at"] == 10.0 + index
        assert row["status"] == "pending"
        assert row["attempts"] == 0
        assert row["deadline_at"] is None
        assert row["params"] == "{}"
        assert row["result"] is None
        assert row["run_id"] is None
        assert row["created_at"] == 5.0 and row["updated_at"] == 5.0


# --------------------------------------------------------------------------- validation / association


@pytest.mark.parametrize("kind", [None, "", "unknown", "greet_dm", 1, ["send_dm"]])
def test_unknown_or_bad_kind_rejected(store, kind):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                kind,  # type: ignore[arg-type]
                contact_id="1001",
                dedupe_key="bad-kind",
                due_at=1.0,
                now=1.0,
                params={},
            )
    assert job_row(store, "bad-kind") is None


@pytest.mark.parametrize("dedupe_key", ["", "   ", "\t\n", None, 1, b"key"])
def test_dedupe_key_must_be_nonempty_string(store, dedupe_key):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key=dedupe_key,  # type: ignore[arg-type]
                due_at=1.0,
                now=1.0,
                params={},
            )
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


@pytest.mark.parametrize("field", ["due_at", "now"])
@pytest.mark.parametrize(
    "value",
    [None, True, False, "1", [1], float("nan"), float("inf"), float("-inf"), 10**400],
)
def test_required_timestamps_must_be_finite_numbers(store, field, value):
    kwargs = {
        "contact_id": "1001",
        "dedupe_key": f"bad-{field}",
        "due_at": 1.0,
        "now": 1.0,
        "params": {},
    }
    kwargs[field] = value
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(c, "send_dm", **kwargs)
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


@pytest.mark.parametrize(
    "value",
    [True, False, "1", [1], float("nan"), float("inf"), float("-inf"), 10**400],
)
def test_optional_deadline_must_be_finite_number_or_none(store, value):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="bad-deadline",
                due_at=1.0,
                now=1.0,
                deadline_at=value,
                params={},
            )
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


@pytest.mark.parametrize("contact_id", [None, "", "   ", 1001, "missing-contact"])
@pytest.mark.parametrize(
    "kind",
    ["send_dm", "send_private", "send_comment", "run_step", "action_http", "sequence_step"],
)
def test_contact_required_for_contact_level_kinds(store, kind, contact_id):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                kind,
                contact_id=contact_id,  # type: ignore[arg-type]
                dedupe_key="bad-contact",
                due_at=1.0,
                now=1.0,
                params={},
            )
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


@pytest.mark.parametrize("kind", ["broadcast_fanout", "owner_alert"])
def test_account_level_kinds_allow_null_or_existing_contact(store, kind):
    with store.tx() as c:
        none_id = enqueue(
            c,
            kind,
            contact_id=None,
            dedupe_key=f"{kind}:account",
            due_at=2.0,
            now=1.0,
            params={"scope": "account"},
        )
        contact_id = enqueue(
            c,
            kind,
            contact_id="1001",
            dedupe_key=f"{kind}:contact",
            due_at=2.0,
            now=1.0,
            params={"scope": "contact"},
        )
    assert job_row(store, f"{kind}:account")["id"] == none_id
    assert job_row(store, f"{kind}:account")["contact_id"] is None
    assert job_row(store, f"{kind}:contact")["id"] == contact_id
    assert job_row(store, f"{kind}:contact")["contact_id"] == "1001"


@pytest.mark.parametrize("run_id", [0, -1, True, False, 1.0, "1", []])
def test_run_must_exist_belong_to_contact_and_be_positive_integer(store, run_id):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "run_step",
                contact_id="1001",
                dedupe_key="bad-run",
                due_at=1.0,
                now=1.0,
                params={},
                run_id=run_id,  # type: ignore[arg-type]
            )
    assert job_row(store, "bad-run") is None


def test_run_association(store):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "run_step",
                contact_id="1001",
                dedupe_key="missing-run",
                due_at=1.0,
                now=1.0,
                params={},
                run_id=999,
            )
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "run_step",
                contact_id="1001",
                dedupe_key="other-contact-run",
                due_at=1.0,
                now=1.0,
                params={},
                run_id=2,
            )
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "owner_alert",
                contact_id=None,
                dedupe_key="account-with-run",
                due_at=1.0,
                now=1.0,
                params={},
                run_id=1,
            )
        job_id = enqueue(
            c,
            "run_step",
            contact_id="1001",
            dedupe_key="good-run",
            due_at=1.0,
            now=1.0,
            params={"node": "start"},
            run_id=1,
        )
    row = job_row(store, "good-run")
    assert row["id"] == job_id
    assert row["contact_id"] == "1001"
    assert row["run_id"] == 1
    assert row["flow_id"] is None


@pytest.mark.parametrize("params", [None, [], "text", 1, True])
def test_params_must_be_an_object(store, params):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="bad-params",
                due_at=1.0,
                now=1.0,
                params=params,  # type: ignore[arg-type]
            )
    assert job_row(store, "bad-params") is None


@pytest.mark.parametrize(
    "params",
    [
        {1: "a"},
        {"nested": {2: "b"}},
        {"items": [{"x": 1}, {None: "bad"}]},
        {"tuple": ({3: "bad"},)},
        {"nan": float("nan")},
        {"nested": [float("inf")]},
        {"nested": {"minus_inf": float("-inf")}},
        {"bad": object()},
        {"bad": {1, 2}},
        {"bad": b"bytes"},
    ],
)
def test_params_reject_noncanonical_json(store, params):
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="bad-json",
                due_at=1.0,
                now=1.0,
                params=params,
            )
    assert job_row(store, "bad-json") is None


def test_params_reject_cycles_and_lone_surrogates(store):
    cyclic: dict = {}
    cyclic["self"] = cyclic
    with store.tx() as c:
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="cyclic",
                due_at=1.0,
                now=1.0,
                params=cyclic,
            )
        with pytest.raises(EnqueueError):
            enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="surrogate",
                due_at=1.0,
                now=1.0,
                params={"text": "\ud800"},
            )
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


def test_sql_is_bound_and_literal_keys_are_safe(store):
    tricky = "x' OR dedupe_key IS NOT NULL --"
    with store.tx() as c:
        first = enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key="plain",
            due_at=1.0,
            now=1.0,
            params={"text": "'; DROP TABLE jobs; --"},
        )
        second = enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key=tricky,
            due_at=2.0,
            now=1.0,
            params={},
        )
    assert first != second
    assert job_row(store, "plain")["params"] == '{"text":"\'; DROP TABLE jobs; --"}'
    assert job_row(store, tricky)["id"] == second
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 2


# --------------------------------------------------------------------------- canonical JSON / replay / conflicts


def test_params_are_stored_as_canonical_utf8_json(store):
    params = {"z": "Привет, мир", "a": {"y": 2, "x": [3, 1, 2]}, "flag": True}
    with store.tx() as c:
        enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key="canonical",
            due_at=1.0,
            now=2.0,
            params=params,
        )
    row = job_row(store, "canonical")
    assert row["params"] == '{"a":{"x":[3,1,2],"y":2},"flag":true,"z":"Привет, мир"}'
    assert json.loads(row["params"]) == params


def test_replay_with_reordered_unicode_params_returns_original_without_retiming(store):
    params = {"b": [2, 1], "a": "Привет"}
    with store.tx() as c:
        original = enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key="replay",
            due_at=100.0,
            now=50.0,
            deadline_at=105.0,
            params=params,
            run_id=1,
        )
    before = tuple(job_row(store, "replay"))

    with store.tx() as c:
        replay = enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key="replay",
            due_at=9999.0,
            now=500.0,
            deadline_at=10000.0,
            params={"a": "Привет", "b": [2, 1]},
            run_id=1,
        )
    assert replay == original
    assert tuple(job_row(store, "replay")) == before
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 1


@pytest.mark.parametrize("terminal_status", ["done", "unconfirmed", "failed", "cancelled", "expired", "sending"])
def test_replay_never_requeues_or_retimes_existing_job(store, terminal_status):
    with store.tx() as c:
        c.execute(
            "INSERT INTO jobs (flow_id, run_id, contact_id, kind, due_at, deadline_at, status,"
            " attempts, dedupe_key, priority, params, result, created_at, updated_at)"
            " VALUES (NULL, 1, '1001', 'send_dm', 10.0, 20.0, ?, 3, 'finished', 0,"
            " '{\"text\":\"hi\"}', '{\"ok\":true}', 1.0, 2.0)",
            (terminal_status,),
        )
    before = tuple(job_row(store, "finished"))
    with store.tx() as c:
        replay = enqueue(
            c,
            "send_dm",
            contact_id="1001",
            dedupe_key="finished",
            due_at=500.0,
            now=600.0,
            deadline_at=700.0,
            params={"text": "hi"},
            run_id=1,
        )
    assert replay == before[0]
    assert tuple(job_row(store, "finished")) == before
    row = job_row(store, "finished")
    assert row["status"] == terminal_status
    assert row["attempts"] == 3
    assert row["due_at"] == 10.0 and row["deadline_at"] == 20.0
    assert row["created_at"] == 1.0 and row["updated_at"] == 2.0
    assert row["result"] == '{"ok":true}'


def test_replay_conflicts_on_kind_contact_run_or_params(store):
    base = dict(
        kind="send_dm",
        contact_id="1001",
        dedupe_key="conflict-key",
        due_at=10.0,
        now=5.0,
        params={"n": 1, "text": "hi"},
        run_id=None,
        deadline_at=20.0,
    )
    with store.tx() as c:
        original = enqueue(c, **base)
    before = tuple(job_row(store, "conflict-key"))

    conflicts = [
        {**base, "kind": "send_private"},
        {**base, "contact_id": "1002"},
        {**base, "run_id": 1},
        {**base, "params": {"n": 2, "text": "hi"}},
        {**base, "params": {"n": 1, "text": "hi", "extra": True}},
    ]
    for changed in conflicts:
        with store.tx() as c:
            with pytest.raises(EnqueueConflict):
                enqueue(c, **changed)
        assert tuple(job_row(store, "conflict-key")) == before

    # An intentionally conflicting retry does not poison the caller transaction.
    with store.tx() as c:
        with pytest.raises(EnqueueConflict):
            enqueue(c, **{**base, "kind": "send_comment"})
        other = enqueue(c, **{**base, "dedupe_key": "other-key"})
    assert other != original
    assert job_row(store, "other-key") is not None
    assert tuple(job_row(store, "conflict-key")) == before


def test_identical_intent_under_different_keys_creates_distinct_jobs(store):
    base = dict(
        kind="send_dm",
        contact_id="1001",
        due_at=10.0,
        now=5.0,
        params={"text": "same"},
    )
    with store.tx() as c:
        first = enqueue(c, dedupe_key="one", **base)
        second = enqueue(c, dedupe_key="two", **base)
    assert first != second
    assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 2


# --------------------------------------------------------------------------- scheduling


def test_due_order_uses_priority_then_due_at_through_real_sqlite(store):
    specs = [
        ("owner_alert", None, 1.0, "p5-owner-due1"),
        ("run_step", "1001", 3.0, "p5-run-due3"),
        ("action_http", "1001", 1.0, "p5-http-due1"),
        ("send_comment", "1001", 1.0, "p3-comment"),
        ("sequence_step", "1001", 2.0, "p5-seq-due2"),
        ("send_private", "1001", 1.0, "p2-private"),
        ("broadcast_fanout", None, 1.0, "p5-broadcast-due1"),
        ("send_dm", "1001", 10.0, "p0-dm-due10"),
        ("send_dm", "1001", 2.0, "p0-dm-due2"),
    ]
    with store.tx() as c:
        for index, (kind, contact, due, key) in enumerate(specs):
            enqueue(
                c,
                kind,
                contact_id=contact,
                dedupe_key=key,
                due_at=due,
                now=0.5 + index,
                deadline_at=due + 100.0 if kind.startswith("send_") else None,
                params={"index": index},
                run_id=1 if kind in {"run_step", "action_http", "sequence_step"} else None,
            )

    ordered = store.q(
        "SELECT dedupe_key, kind, priority, due_at FROM jobs"
        " WHERE status = 'pending' ORDER BY priority, due_at, id"
    )
    assert [row["dedupe_key"] for row in ordered] == [
        "p0-dm-due2",
        "p0-dm-due10",
        "p2-private",
        "p3-comment",
        "p5-owner-due1",
        "p5-http-due1",
        "p5-broadcast-due1",
        "p5-seq-due2",
        "p5-run-due3",
    ]
    assert [row["priority"] for row in ordered] == [KIND_PRIORITY[row["kind"]] for row in ordered]


# --------------------------------------------------------------------------- transactions


def test_enqueue_participates_in_caller_transaction_without_commit(store):
    with pytest.raises(RuntimeError):
        with store.tx() as c:
            job_id = enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="rolled-back",
                due_at=1.0,
                now=1.0,
                params={"text": "hi"},
            )
            assert job_id > 0
            assert job_row(store, "rolled-back") is not None
            raise RuntimeError("rollback")
    assert job_row(store, "rolled-back") is None


def test_enqueue_does_not_start_or_finish_raw_sqlite_transaction(tmp_path):
    path = tmp_path / "raw.db"
    db = Store(path)
    with db.tx() as c:
        seed_runtime(c)
    db.close()

    conn = connect(path)
    try:
        assert not conn.in_transaction
        conn.execute("BEGIN IMMEDIATE")
        assert conn.in_transaction
        job_id = enqueue(
            conn,
            "send_dm",
            contact_id="1001",
            dedupe_key="raw-tx",
            due_at=1.0,
            now=1.0,
            params={},
        )
        assert conn.in_transaction
        assert conn.execute("SELECT id FROM jobs WHERE dedupe_key='raw-tx'").fetchone()[0] == job_id
        # Still uncommitted from another connection's point of view.
        other = connect(path)
        try:
            assert other.execute("SELECT COUNT(*) FROM jobs WHERE dedupe_key='raw-tx'").fetchone()[0] == 0
        finally:
            other.close()
        conn.execute("ROLLBACK")
        assert not conn.in_transaction
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    finally:
        conn.close()


# --------------------------------------------------------------------------- migration compatibility


def test_migrated_v1_database_supports_enqueue_and_rejects_legacy_collision(tmp_path):
    path = tmp_path / "historical.db"
    raw = connect(path)
    try:
        raw.executescript(FIXTURE.read_text(encoding="utf-8"))
        raw.execute("INSERT INTO meta (key, value) VALUES ('schema', '1')")
        raw.execute(
            "INSERT INTO words (id, key, spec, active, created_at, updated_at)"
            " VALUES (1, 'guide', '{}', 1, 1.0, 1.0)"
        )
        raw.execute(
            "INSERT INTO flows (id, word_id, igsid, username, source, greeting_idx,"
            " nonce, state, created_at, updated_at)"
            " VALUES (10, 1, 'legacy-user', 'legacy', 'dm', 0, 'n', 'new', 1.0, 1.0)"
        )
        # Same kind/contact/run/params as the later product call would have,
        # apart from the legacy flow_id that must make it a conflict.
        raw.execute(
            "INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts,"
            " dedupe_key, priority, params, result, created_at, updated_at)"
            " VALUES (7, 10, 'owner_alert', 5.0, NULL, 'pending', 0, 'legacy:collision',"
            " 5, '{\"kind\":\"legacy\"}', NULL, 1.0, 1.0)"
        )
        raw.execute(
            "INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts,"
            " dedupe_key, priority, params, result, created_at, updated_at)"
            " VALUES (8, 10, 'greet_dm', 6.0, NULL, 'pending', 0, 'legacy:other',"
            " 1, '{}', NULL, 1.0, 1.0)"
        )
    finally:
        raw.close()

    db = Store(path)
    try:
        assert read_version(db._con) == TARGET_VERSION
        with db.tx() as c:
            seed_runtime(c)
            with pytest.raises(EnqueueConflict):
                enqueue(
                    c,
                    "owner_alert",
                    contact_id=None,
                    dedupe_key="legacy:collision",
                    due_at=500.0,
                    now=600.0,
                    params={"kind": "legacy"},
                )
            job_id = enqueue(
                c,
                "send_dm",
                contact_id="1001",
                dedupe_key="product:new",
                due_at=25.0,
                now=20.0,
                params={"text": "hello"},
                run_id=1,
            )

        legacy = job_row(db, "legacy:collision")
        assert legacy["id"] == 7
        assert legacy["flow_id"] == 10
        assert legacy["contact_id"] is None and legacy["run_id"] is None
        assert legacy["due_at"] == 5.0 and legacy["created_at"] == 1.0
        assert legacy["params"] == '{"kind":"legacy"}'
        other = job_row(db, "legacy:other")
        assert other["id"] == 8 and other["flow_id"] == 10

        row = job_row(db, "product:new")
        assert row["id"] == job_id != 7
        assert row["flow_id"] is None
        assert row["run_id"] == 1
        assert row["contact_id"] == "1001"
        assert row["priority"] == 0
        assert row["due_at"] == 25.0 and row["deadline_at"] is None
        assert row["params"] == '{"text":"hello"}'
        assert db.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 3
        assert db.q("PRAGMA foreign_key_check") == []
    finally:
        db.close()
