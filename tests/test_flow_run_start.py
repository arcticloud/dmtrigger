from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from dmtrigger.contacts import ContactError, create_contact, delete_contact, set_consent
from dmtrigger.delivery import EnqueueConflict, enqueue
from dmtrigger.flow_runs import start
from dmtrigger.inbox import set_pause
from dmtrigger.store import Store

FLOW_ID = "flow1"
CONTACT = "1001"


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "flow_runs_start.db")
    try:
        yield db
    finally:
        db.close()


def make_spec(flow_id: str = FLOW_ID, *, entry: str = "entry", name: str = "Flow") -> dict:
    return {
        "schema": 1,
        "id": flow_id,
        "name": name,
        "entry": entry,
        "variables": {},
        "triggers": [],
        "nodes": {
            entry: {"type": "start", "next": "end"},
            "end": {"type": "end"},
        },
    }


def insert_flow(
    c,
    flow_id: str = FLOW_ID,
    *,
    versions=((1, make_spec()),),
    active_version: int | None = 1,
    deleted_at: float | None = None,
) -> None:
    versions = tuple(versions)
    c.execute(
        "INSERT INTO flow_defs (id, name, draft, active_version, created_at, updated_at, deleted_at)"
        " VALUES (?, ?, ?, NULL, 1.0, 1.0, ?)",
        (flow_id, "Flow", json.dumps(versions[-1][1]), deleted_at),
    )
    for version, spec in versions:
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at) VALUES (?, ?, ?, 1.0)",
            (flow_id, version, json.dumps(spec, ensure_ascii=False)),
        )
    if active_version is not None:
        c.execute(
            "UPDATE flow_defs SET active_version = ? WHERE id = ?",
            (active_version, flow_id),
        )


def seed_flow(store: Store, flow_id: str = FLOW_ID, **kwargs) -> None:
    with store.tx() as c:
        insert_flow(c, flow_id, **kwargs)


def add_contact(store: Store, igsid: str = CONTACT, *, optin: str | None = None) -> None:
    profile = {"username": "alice"}
    if optin is not None:
        profile["optin"] = optin
    create_contact(store, igsid, profile, now=1.0)


def make_event(
    event_id: str = "comment:c1",
    event_type: str = "comment",
    contact_id: str | None = CONTACT,
    **extra,
) -> dict:
    event = {
        "id": event_id,
        "type": event_type,
        "at": 50.0,
        "text": "guide",
    }
    if contact_id is not None:
        event["contact_id"] = contact_id
    if event_type == "comment":
        event["username"] = "alice"
        event["media_id"] = "media-1"
        event["comment_id"] = "comment-1"
    event.update(extra)
    return event


def call_start(
    store: Store,
    event,
    *,
    flow_id: str = FLOW_ID,
    contact_id: str = CONTACT,
    now: float = 100.0,
    depth: int = 0,
) -> int | None:
    with store.tx() as c:
        return start(
            c,
            flow_id=flow_id,
            contact_id=contact_id,
            event=event,
            now=now,
            depth=depth,
        )


def counts(store: Store) -> dict[str, int]:
    return {
        "runs": store.q1("SELECT COUNT(*) AS n FROM flow_runs")["n"],
        "jobs": store.q1("SELECT COUNT(*) AS n FROM jobs")["n"],
    }


def expected_seed(flow_id: str, source_event_id: str) -> int:
    material = json.dumps(
        {"flow_id": flow_id, "source_event_id": source_event_id},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big") & ((1 << 63) - 1)


# --------------------------------------------------------------------------- run + initial job


def test_start_creates_running_run_at_entry_with_one_linked_pending_job(store):
    add_contact(store)
    seed_flow(store)
    with store.tx() as c:
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid = ?",
            (55.0, CONTACT),
        )

    event = make_event(
        "comment:AbC_42-xyz",
        trigger_id="trigger-1",
        data={
            "nested": {"b": 2, "a": 1},
            "unicode": "\u043f\u0440\u0438\u0432\u0435\u0442",
            "flag": True,
        },
    )
    original = copy.deepcopy(event)
    now = 123.5
    with store.tx() as c:
        run_id = start(
            c,
            flow_id=FLOW_ID,
            contact_id=CONTACT,
            event=event,
            now=now,
        )
        assert c.in_transaction

    assert isinstance(run_id, int) and not isinstance(run_id, bool)
    assert run_id > 0

    # The stored snapshot must not follow later mutations of the caller's dict.
    event["text"] = "mutated after start"
    event["data"]["nested"]["a"] = 99

    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run is not None
    assert run["flow_id"] == FLOW_ID
    assert run["flow_version"] == 1
    assert run["contact_id"] == CONTACT
    assert run["trigger_id"] == "trigger-1"
    assert run["source_event_id"] == "comment:AbC_42-xyz"
    assert run["source"] == "comment"
    assert run["current_node"] == "entry"
    assert run["state"] == "running"
    assert run["steps"] == 0
    assert run["depth"] == 0
    assert run["next_due_at"] is None
    assert run["error"] is None
    assert run["created_at"] == now
    assert run["updated_at"] == now
    assert run["seed"] == expected_seed(FLOW_ID, "comment:AbC_42-xyz")
    assert type(run["seed"]) is int
    assert 0 <= run["seed"] <= (1 << 63) - 1

    expected_data = json.dumps(
        {"source": "comment", "event": original},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert run["data"] == expected_data
    assert json.loads(run["data"]) == {"source": "comment", "event": original}

    jobs = store.q("SELECT * FROM jobs ORDER BY id")
    assert len(jobs) == 1
    job = jobs[0]
    assert job["flow_id"] is None
    assert job["run_id"] == run_id
    assert job["contact_id"] == CONTACT
    assert job["kind"] == "run_step"
    assert job["due_at"] == now
    assert job["deadline_at"] is None
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["dedupe_key"] == f"run:{run_id}:step:0"
    assert job["priority"] == 5
    assert job["params"] == json.dumps({"run_id": run_id}, separators=(",", ":"))
    assert json.loads(job["params"]) == {"run_id": run_id}
    assert job["result"] is None
    assert job["created_at"] == now
    assert job["updated_at"] == now

    # start must not synthesize a Meta window, thread, claim, event or analytics row.
    assert store.q1("SELECT last_user_action_at FROM contacts WHERE igsid = ?", (CONTACT,))[0] == 55.0
    for table in ("threads", "comment_claims", "account_state"):
        assert store.q1(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0
    assert store.q("SELECT 1 FROM events WHERE type<>'contact_created'") == []

    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_start_without_trigger_id_leaves_null_and_snapshots_event(store):
    add_contact(store)
    seed_flow(store)
    event = {
        "id": "external:Case-Sensitive_01",
        "type": "external_event",
        "contact_id": CONTACT,
        "at": 2.0,
        "name": "lead",
        "data": {"x": 1},
    }
    run_id = call_start(store, event, now=25.0)
    assert run_id is not None
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["trigger_id"] is None
    assert run["source_event_id"] == "external:Case-Sensitive_01"
    assert run["source"] == "external_event"
    assert json.loads(run["data"]) == {"source": "external_event", "event": event}
    job = store.q1("SELECT * FROM jobs WHERE run_id = ?", (run_id,))
    assert job["dedupe_key"] == f"run:{run_id}:step:0"
    assert json.loads(job["params"]) == {"run_id": run_id}


def test_event_contact_id_is_optional_when_argument_matches(store):
    add_contact(store)
    seed_flow(store)
    event = {
        "id": "external:no-contact-field",
        "type": "external_event",
        "at": 2.0,
        "data": {"k": "v"},
    }
    run_id = call_start(store, event, now=25.0)
    assert run_id is not None
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["contact_id"] == CONTACT
    assert json.loads(run["data"]) == {"source": "external_event", "event": event}


# --------------------------------------------------------------------------- version pinning


def test_start_pins_active_version_across_draft_edits_and_republish(store):
    add_contact(store)
    seed_flow(
        store,
        versions=((1, make_spec(name="V1", entry="start_v1")),),
        active_version=1,
    )

    run1 = call_start(store, make_event("comment:e1"), now=10.0)
    assert run1 is not None

    v2 = make_spec(name="V2", entry="start_v2")
    with store.tx() as c:
        c.execute(
            "UPDATE flow_defs SET draft = ?, updated_at = 15.0 WHERE id = ?",
            (json.dumps(v2), FLOW_ID),
        )
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at) VALUES (?, 2, ?, 15.0)",
            (FLOW_ID, json.dumps(v2)),
        )

    run2 = call_start(store, make_event("comment:e2"), now=20.0)
    assert run2 is not None

    row1 = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run1,))
    row2 = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run2,))
    row1_before = tuple(row1)
    assert row1["flow_version"] == 1 and row1["current_node"] == "start_v1"
    assert row2["flow_version"] == 1 and row2["current_node"] == "start_v1"

    with store.tx() as c:
        c.execute(
            "UPDATE flow_defs SET active_version = 2, updated_at = 25.0 WHERE id = ?",
            (FLOW_ID,),
        )

    run3 = call_start(store, make_event("comment:e3"), now=30.0)
    assert run3 is not None
    row3 = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run3,))
    assert row3["flow_version"] == 2 and row3["current_node"] == "start_v2"
    assert tuple(store.q1("SELECT * FROM flow_runs WHERE id = ?", (run1,))) == row1_before

    jobs = store.q("SELECT run_id, due_at FROM jobs ORDER BY id")
    assert [(job["run_id"], job["due_at"]) for job in jobs] == [
        (run1, 10.0),
        (run2, 20.0),
        (run3, 30.0),
    ]


# --------------------------------------------------------------------------- dedupe + errors


def test_duplicate_flow_and_event_creates_no_run_or_job(store):
    add_contact(store)
    seed_flow(store)
    event = make_event("comment:same")
    run_id = call_start(store, event, now=10.0)
    assert run_id is not None

    run_before = tuple(store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,)))
    job_before = tuple(store.q1("SELECT * FROM jobs WHERE run_id = ?", (run_id,)))

    duplicate = make_event("comment:same", text="changed", at=999.0)
    assert call_start(store, duplicate, now=99.0) is None
    assert counts(store) == {"runs": 1, "jobs": 1}
    assert tuple(store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))) == run_before
    assert tuple(store.q1("SELECT * FROM jobs WHERE run_id = ?", (run_id,))) == job_before

    # The unique key is (flow_id, source_event_id), so another flow may claim the same event.
    seed_flow(
        store,
        flow_id="flow2",
        versions=((1, make_spec("flow2")),),
        active_version=1,
    )
    run2 = call_start(store, event, flow_id="flow2", now=20.0)
    assert run2 is not None and run2 != run_id
    assert counts(store) == {"runs": 2, "jobs": 2}
    row2 = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run2,))
    assert row2["flow_id"] == "flow2"
    assert row2["source_event_id"] == "comment:same"


def test_start_does_not_swallow_unrelated_database_errors(store):
    add_contact(store)
    seed_flow(store)
    with store.tx() as c:
        c.execute(
            "CREATE TRIGGER reject_boom BEFORE INSERT ON flow_runs "
            "WHEN NEW.source_event_id = 'comment:boom' "
            "BEGIN SELECT RAISE(ABORT, 'boom failure'); END"
        )

    with pytest.raises(sqlite3.DatabaseError, match="boom failure"):
        call_start(store, make_event("comment:boom"))
    assert counts(store) == {"runs": 0, "jobs": 0}


def test_enqueue_failure_rolls_back_new_run_and_preserves_existing_job(store):
    add_contact(store)
    seed_flow(store)
    with store.tx() as c:
        existing_job = enqueue(
            c,
            "send_dm",
            contact_id=CONTACT,
            dedupe_key="run:1:step:0",
            due_at=5.0,
            now=1.0,
            params={"text": "keep"},
        )

    with pytest.raises(EnqueueConflict):
        call_start(store, make_event("comment:collision"), now=10.0)

    assert counts(store) == {"runs": 0, "jobs": 1}
    job = store.q1("SELECT * FROM jobs WHERE id = ?", (existing_job,))
    assert job["kind"] == "send_dm"
    assert job["run_id"] is None
    assert job["dedupe_key"] == "run:1:step:0"
    assert json.loads(job["params"]) == {"text": "keep"}
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_enqueue_failure_compensates_run_even_if_caller_swallows_error(store):
    add_contact(store)
    seed_flow(store)
    with store.tx() as c:
        existing_job = enqueue(
            c,
            "send_dm",
            contact_id=CONTACT,
            dedupe_key="run:1:step:0",
            due_at=5.0,
            now=1.0,
            params={"text": "keep"},
        )

    with store.tx() as c:
        with pytest.raises(EnqueueConflict):
            start(
                c,
                flow_id=FLOW_ID,
                contact_id=CONTACT,
                event=make_event("comment:compensate"),
                now=10.0,
            )

    assert counts(store) == {"runs": 0, "jobs": 1}
    job = store.q1("SELECT * FROM jobs WHERE id = ?", (existing_job,))
    assert job["kind"] == "send_dm"
    assert job["run_id"] is None
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_start_does_not_commit_the_caller_transaction(store):
    add_contact(store)
    seed_flow(store)

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with store.tx() as c:
            run_id = start(
                c,
                flow_id=FLOW_ID,
                contact_id=CONTACT,
                event=make_event("comment:rollback"),
                now=10.0,
            )
            assert run_id is not None
            raise Boom()

    assert counts(store) == {"runs": 0, "jobs": 0}


# --------------------------------------------------------------------------- flow/contact gates


def test_missing_contact_returns_none_without_work(store):
    seed_flow(store)
    assert call_start(store, make_event("comment:no-contact")) is None
    assert counts(store) == {"runs": 0, "jobs": 0}


def test_deleted_contact_returns_none_without_work(store):
    add_contact(store)
    seed_flow(store)
    assert delete_contact(store, CONTACT, now=2.0) is True
    assert call_start(store, make_event("comment:deleted-contact")) is None
    assert counts(store) == {"runs": 0, "jobs": 0}


def test_opted_out_contact_is_skipped_and_explicit_opt_in_reopens_future_starts(store):
    add_contact(store, optin="out")
    seed_flow(store)
    assert call_start(store, make_event("comment:out-1"), now=10.0) is None
    assert counts(store) == {"runs": 0, "jobs": 0}

    with store.tx() as c:
        set_consent(c, CONTACT, "in", now=20.0)
    run_id = call_start(store, make_event("comment:in-1"), now=30.0)
    assert run_id is not None
    assert counts(store) == {"runs": 1, "jobs": 1}

    with store.tx() as c:
        set_consent(c, CONTACT, "out", now=40.0)
    assert call_start(store, make_event("comment:out-2"), now=50.0) is None
    assert counts(store) == {"runs": 1, "jobs": 1}


def test_paused_contact_skips_until_active_pause_expires_and_forever_pause_never_starts(store):
    add_contact(store)
    seed_flow(store)
    with store.tx() as c:
        set_pause(c, CONTACT, paused=True, until=200.0, now=10.0)

    assert call_start(store, make_event("comment:paused"), now=100.0) is None
    assert counts(store) == {"runs": 0, "jobs": 0}

    run_id = call_start(store, make_event("comment:resumed"), now=200.0)
    assert run_id is not None
    assert counts(store) == {"runs": 1, "jobs": 1}

    add_contact(store, "1002")
    with store.tx() as c:
        set_pause(c, "1002", paused=True, until=None, now=10.0)
    assert (
        call_start(
            store,
            make_event("comment:forever", contact_id="1002"),
            contact_id="1002",
            now=10**9,
        )
        is None
    )
    assert counts(store) == {"runs": 1, "jobs": 1}


def test_missing_unpublished_and_soft_deleted_flows_return_none(store):
    add_contact(store)
    assert (
        call_start(
            store,
            make_event("comment:missing"),
            flow_id="missing",
            now=10.0,
        )
        is None
    )

    seed_flow(
        store,
        flow_id="draft_only",
        versions=((1, make_spec("draft_only")),),
        active_version=None,
    )
    assert (
        call_start(
            store,
            make_event("comment:draft"),
            flow_id="draft_only",
            now=10.0,
        )
        is None
    )

    seed_flow(
        store,
        flow_id="deleted",
        versions=((1, make_spec("deleted")),),
        active_version=1,
        deleted_at=5.0,
    )
    assert (
        call_start(
            store,
            make_event("comment:deleted-flow"),
            flow_id="deleted",
            now=10.0,
        )
        is None
    )

    assert counts(store) == {"runs": 0, "jobs": 0}


def test_depth_cap_allows_eight_and_skips_nine(store):
    add_contact(store)
    seed_flow(store)

    run_id = call_start(store, make_event("comment:depth-8"), depth=8)
    assert run_id is not None
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["depth"] == 8

    assert call_start(store, make_event("comment:depth-9"), depth=9) is None
    assert counts(store) == {"runs": 1, "jobs": 1}


# --------------------------------------------------------------------------- seed


def seed_in_fresh_store(path: Path, flow_id: str, source_event_id: str) -> int:
    db = Store(path)
    try:
        add_contact(db)
        seed_flow(
            db,
            flow_id=flow_id,
            versions=((1, make_spec(flow_id)),),
            active_version=1,
        )
        run_id = call_start(db, make_event(source_event_id), flow_id=flow_id, now=10.0)
        assert run_id is not None
        return db.q1("SELECT seed FROM flow_runs WHERE id = ?", (run_id,))["seed"]
    finally:
        db.close()


def test_seed_is_stable_nonnegative_63_bit_sha256_of_flow_and_event(tmp_path):
    seed1 = seed_in_fresh_store(tmp_path / "one.db", "ab", "c")
    seed2 = seed_in_fresh_store(tmp_path / "two.db", "ab", "c")
    assert seed1 == seed2 == expected_seed("ab", "c")
    assert type(seed1) is int
    assert 0 <= seed1 <= (1 << 63) - 1

    # Canonical JSON makes concatenation-ambiguous pairs distinct.
    seed3 = seed_in_fresh_store(tmp_path / "three.db", "a", "bc")
    assert seed3 == expected_seed("a", "bc")
    assert seed3 != seed1

    seed4 = seed_in_fresh_store(tmp_path / "four.db", "ab", "c2")
    assert seed4 == expected_seed("ab", "c2")
    assert seed4 != seed1


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "event",
    [
        None,
        "comment:c1",
        [],
        {},
        {"type": "comment", "contact_id": CONTACT},
        {"id": "", "type": "comment", "contact_id": CONTACT},
        {"id": "   ", "type": "comment", "contact_id": CONTACT},
        {"id": None, "type": "comment", "contact_id": CONTACT},
        {"id": 1, "type": "comment", "contact_id": CONTACT},
        {"id": "comment:c\n", "type": "comment", "contact_id": CONTACT},
        {"id": "comment:c", "contact_id": CONTACT},
        {"id": "comment:c", "type": "", "contact_id": CONTACT},
        {"id": "comment:c", "type": "   ", "contact_id": CONTACT},
        {"id": "comment:c", "type": None, "contact_id": CONTACT},
        {"id": "comment:c", "type": 1, "contact_id": CONTACT},
        {"id": "comment:c", "type": "comment", "contact_id": "1002"},
        {"id": "comment:c", "type": "comment", "contact_id": None},
        {"id": "comment:c", "type": "comment", "contact_id": 1001},
        {"id": "comment:c", "type": "comment", "contact_id": CONTACT, "trigger_id": ""},
        {"id": "comment:c", "type": "comment", "contact_id": CONTACT, "trigger_id": 5},
        {"id": "comment:c", "type": "comment", "contact_id": CONTACT, "at": float("nan")},
        {
            "id": "comment:c",
            "type": "comment",
            "contact_id": CONTACT,
            "data": {"x": float("inf")},
        },
        {
            "id": "comment:c",
            "type": "comment",
            "contact_id": CONTACT,
            "data": {"x": object()},
        },
        {
            "id": "comment:c",
            "type": "comment",
            "contact_id": CONTACT,
            "data": ("tuple",),
        },
        {
            "id": "comment:c",
            "type": "comment",
            "contact_id": CONTACT,
            "text": "\ud800",
        },
    ],
)
def test_invalid_events_raise_before_writing(store, event):
    add_contact(store)
    seed_flow(store)
    with pytest.raises(ContactError) as exc:
        call_start(store, event)
    assert isinstance(exc.value, ValueError)
    assert exc.value.code == "invalid_contact"
    assert counts(store) == {"runs": 0, "jobs": 0}


def test_circular_event_is_rejected_before_writing(store):
    add_contact(store)
    seed_flow(store)
    event = make_event("comment:circular")
    event["data"] = {}
    event["data"]["self"] = event
    with pytest.raises(ContactError) as exc:
        call_start(store, event)
    assert exc.value.code == "invalid_contact"
    assert counts(store) == {"runs": 0, "jobs": 0}


@pytest.mark.parametrize(
    "overrides",
    [
        {"contact_id": ""},
        {"contact_id": "abc"},
        {"contact_id": None},
        {"contact_id": 1001},
        {"now": float("nan")},
        {"now": float("inf")},
        {"now": float("-inf")},
        {"now": True},
        {"now": "1"},
        {"now": None},
        {"now": 10**400},
        {"depth": -1},
        {"depth": True},
        {"depth": 1.0},
        {"depth": "0"},
        {"flow_id": None},
        {"flow_id": ""},
        {"flow_id": " bad"},
        {"flow_id": 123},
    ],
)
def test_invalid_start_arguments_raise_before_writing(store, overrides):
    add_contact(store)
    seed_flow(store)
    args = {
        "flow_id": FLOW_ID,
        "contact_id": CONTACT,
        "event": make_event("comment:args"),
        "now": 10.0,
        "depth": 0,
    }
    args.update(overrides)
    with pytest.raises(ContactError) as exc:
        call_start(
            store,
            args["event"],
            flow_id=args["flow_id"],
            contact_id=args["contact_id"],
            now=args["now"],
            depth=args["depth"],
        )
    assert isinstance(exc.value, ValueError)
    assert exc.value.code == "invalid_contact"
    assert counts(store) == {"runs": 0, "jobs": 0}
