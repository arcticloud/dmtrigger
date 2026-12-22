from __future__ import annotations

import copy
import json
import random
import sys
import types
from datetime import datetime

import pytest

from dmtrigger import analytics
from dmtrigger.contact_attributes import save_field, set_field
from dmtrigger.contacts import (
    ContactError,
    create_contact,
    delete_contact,
    set_consent,
    update_contact,
)
from dmtrigger.delivery import EnqueueConflict, enqueue
from dmtrigger.flow_runs import MAX_STEPS, advance, start
from dmtrigger.inbox import ensure_thread
from dmtrigger.store import Store

FLOW_ID = "flow1"
CONTACT = "1001"


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "flow_runs_advance.db")
    try:
        yield db
    finally:
        db.close()


def default_spec() -> dict:
    return {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Flow",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "end"},
            "end": {"type": "end"},
        },
    }


def seed_flow(store: Store, spec: dict | None = None, *, flow_id: str = FLOW_ID,
              version: int = 1, active: bool = True, draft: str = "{}",
              deleted_at: float | None = None) -> None:
    spec = default_spec() if spec is None else spec
    with store.tx() as c:
        c.execute(
            "INSERT INTO flow_defs (id, name, draft, active_version, created_at,"
            " updated_at, deleted_at) VALUES (?, 'Flow', ?, NULL, 1.0, 1.0, ?)",
            (flow_id, draft, deleted_at),
        )
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
            " VALUES (?, ?, ?, 1.0)",
            (flow_id, version, json.dumps(spec, ensure_ascii=False)),
        )
        if active:
            c.execute(
                "UPDATE flow_defs SET active_version = ? WHERE id = ?",
                (version, flow_id),
            )


def add_contact(store: Store, *, optin: str | None = None, username: str = "alice") -> None:
    profile = {"username": username}
    if optin is not None:
        profile["optin"] = optin
    create_contact(store, CONTACT, profile, now=1.0)


def make_event(event_id: str = "comment:c1", event_type: str = "comment", **extra) -> dict:
    event = {
        "id": event_id,
        "type": event_type,
        "contact_id": CONTACT,
        "at": 5.0,
        "text": "guide",
    }
    if event_type == "comment":
        event["username"] = "alice"
        event["media_id"] = "media-1"
        event["comment_id"] = "comment-1"
    event.update(extra)
    return event


def start_run(store: Store, *, event: dict | None = None, now: float = 10.0,
              flow_id: str = FLOW_ID) -> int:
    with store.tx() as c:
        run_id = start(
            c,
            flow_id=flow_id,
            contact_id=CONTACT,
            event=make_event() if event is None else event,
            now=now,
        )
    assert run_id is not None
    return run_id


def insert_run(store: Store, *, flow_id: str = FLOW_ID, flow_version: int = 1,
               state: str = "running", current_node: str | None = "entry",
               steps: int = 0, seed: int = 1, next_due_at: float | None = None,
               data: str | None = None, source: str = "comment",
               event_id: str = "manual:1", now: float = 10.0) -> int:
    if data is None:
        data = json.dumps(
            {
                "source": source,
                "event": {
                    "id": event_id,
                    "type": source,
                    "contact_id": CONTACT,
                    "at": 1.0,
                    "text": "guide",
                },
            }
        )
    with store.tx() as c:
        cur = c.execute(
            "INSERT INTO flow_runs (flow_id, flow_version, contact_id, trigger_id,"
            " source_event_id, source, current_node, state, data, seed, steps, depth,"
            " next_due_at, error, created_at, updated_at)"
            " VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, 1.0, 1.0)",
            (
                flow_id,
                flow_version,
                CONTACT,
                event_id,
                source,
                current_node,
                state,
                data,
                seed,
                steps,
                next_due_at,
            ),
        )
        return int(cur.lastrowid)


def advance_at(store: Store, run_id: int, now: float) -> None:
    with store.tx() as c:
        advance(c, run_id, now=now)


def run_snapshot(store: Store, run_id: int) -> tuple:
    return tuple(store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,)))


def jobs_for(store: Store, run_id: int) -> list:
    return store.q("SELECT * FROM jobs WHERE run_id = ? ORDER BY id", (run_id,))


def event_rows(store: Store) -> list:
    return store.q("SELECT * FROM events WHERE type<>'contact_created' ORDER BY id")


# Fake local-node evaluator: enough of runtime.evaluate to exercise advance
# without depending on the runtime branch that is merged later.
def _lookup(context: dict, path: str):
    current = context
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _matches(predicate: dict, context: dict) -> bool:
    found, value = _lookup(context, predicate.get("field", ""))
    if not found:
        return False
    op = predicate.get("op")
    operand = predicate.get("value")
    if op == "eq":
        return type(value) is type(operand) and value == operand
    if op == "gte":
        return (
            type(value) in (int, float)
            and type(operand) in (int, float)
            and value >= operand
        )
    if op == "contains":
        return isinstance(value, str) and isinstance(operand, str) and operand in value
    return False


def fake_evaluate(spec: dict, node_id: str, context: dict, *, seed: int,
                  step: int, now: float) -> dict:
    node = spec["nodes"].get(node_id)
    if not isinstance(node, dict):
        raise ValueError("unknown_node")
    node_type = node.get("type")
    if node_type == "end":
        return {"next": None, "effects": []}
    if node_type == "start":
        return {"next": node["next"], "effects": []}
    if node_type == "goto":
        return {"next": node["target"], "effects": []}
    if node_type == "condition":
        for branch in node["branches"]:
            if _matches(branch["when"], context):
                return {"next": branch["next"], "effects": []}
        return {"next": node["else"], "effects": []}
    if node_type == "randomizer":
        rng = random.Random(f"{seed}:{step}")
        variants = node["variants"]
        draw = rng.randrange(sum(v["weight"] for v in variants))
        acc = 0
        for variant in variants:
            acc += variant["weight"]
            if draw < acc:
                return {"next": variant["next"], "effects": []}
        return {"next": variants[-1]["next"], "effects": []}
    if node_type == "delay":
        if "seconds" in node:
            due = now + node["seconds"]
        else:
            due = datetime.fromisoformat(node["until"].replace("Z", "+00:00")).timestamp()
            if due < now:
                due = now
        return {"next": node["next"], "effects": [{"type": "delay", "due_at": due}]}
    if node_type in ("message", "action"):
        raise AssertionError("advance must reject unsupported nodes before evaluate")
    raise ValueError("unknown_node_type")


@pytest.fixture
def runtime_calls(monkeypatch):
    calls = []

    def evaluate(spec, node_id, context, *, seed, step, now):
        calls.append(
            {
                "spec": copy.deepcopy(spec),
                "node_id": node_id,
                "context": copy.deepcopy(context),
                "seed": seed,
                "step": step,
                "now": now,
            }
        )
        return fake_evaluate(spec, node_id, context, seed=seed, step=step, now=now)

    module = types.ModuleType("dmtrigger.runtime")
    module.evaluate = evaluate
    monkeypatch.setitem(sys.modules, "dmtrigger.runtime", module)
    return calls


# --------------------------------------------------------------------------- local walks


def test_advance_walks_start_goto_end_with_one_successor_job_per_visit(store, runtime_calls):
    add_contact(store)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Walk",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "hop"},
            "hop": {"type": "goto", "target": "end"},
            "end": {"type": "end"},
        },
    }
    seed_flow(store, spec)
    run_id = start_run(store, now=10.0)
    run0 = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    runtime_calls_seed = run0["seed"]
    assert isinstance(runtime_calls_seed, int)

    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "hop"
    assert run["state"] == "running"
    assert run["steps"] == 1
    assert run["next_due_at"] is None
    assert run["error"] is None
    assert run["updated_at"] == 20.0
    jobs = jobs_for(store, run_id)
    assert [job["dedupe_key"] for job in jobs] == [f"run:{run_id}:step:0", f"run:{run_id}:step:1"]
    job = jobs[1]
    assert job["kind"] == "run_step"
    assert job["flow_id"] is None
    assert job["run_id"] == run_id
    assert job["contact_id"] == CONTACT
    assert job["due_at"] == 20.0
    assert job["deadline_at"] is None
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["priority"] == 5
    assert job["params"] == json.dumps({"run_id": run_id}, separators=(",", ":"))
    assert job["created_at"] == 20.0 and job["updated_at"] == 20.0
    events = event_rows(store)
    assert len(events) == 1
    assert events[0]["type"] == analytics.NODE_VISITED
    assert events[0]["at"] == 20.0
    assert events[0]["contact_id"] == CONTACT
    assert events[0]["flow_id"] == FLOW_ID
    assert events[0]["node_id"] == "entry"
    assert events[0]["event_key"] == f"run:{run_id}:step:0:node_visited"
    assert json.loads(events[0]["meta"]) == {"run_id": run_id, "step": 0}

    advance_at(store, run_id, 25.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "end"
    assert run["state"] == "running"
    assert run["steps"] == 2
    assert run["updated_at"] == 25.0
    jobs = jobs_for(store, run_id)
    assert [job["dedupe_key"] for job in jobs] == [
        f"run:{run_id}:step:0",
        f"run:{run_id}:step:1",
        f"run:{run_id}:step:2",
    ]
    assert jobs[2]["due_at"] == 25.0
    assert json.loads(jobs[2]["params"]) == {"run_id": run_id}

    advance_at(store, run_id, 30.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] is None
    assert run["state"] == "done"
    assert run["steps"] == 3
    assert run["next_due_at"] is None
    assert run["error"] is None
    assert run["updated_at"] == 30.0
    assert len(jobs_for(store, run_id)) == 3
    events = event_rows(store)
    assert [event["type"] for event in events] == [analytics.NODE_VISITED] * 3 + [analytics.FLOW_COMPLETED]
    assert [event["node_id"] for event in events] == ["entry", "hop", "end", "end"]
    assert [event["event_key"] for event in events] == [
        f"run:{run_id}:step:0:node_visited",
        f"run:{run_id}:step:1:node_visited",
        f"run:{run_id}:step:2:node_visited",
        f"run:{run_id}:completed",
    ]
    assert [call["node_id"] for call in runtime_calls] == ["entry", "hop", "end"]
    assert [call["step"] for call in runtime_calls] == [0, 1, 2]
    assert [call["now"] for call in runtime_calls] == [20.0, 25.0, 30.0]
    assert all(call["seed"] == runtime_calls_seed for call in runtime_calls)
    assert runtime_calls[0]["spec"]["entry"] == "entry"


def test_advance_uses_pinned_version_after_republish_draft_edit_and_delete(store, runtime_calls):
    add_contact(store)
    v1 = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "V1",
        "entry": "s1",
        "variables": {"v": 1},
        "triggers": [],
        "nodes": {"s1": {"type": "start", "next": "e1"}, "e1": {"type": "end"}},
    }
    v2 = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "V2",
        "entry": "s2",
        "variables": {"v": 2},
        "triggers": [],
        "nodes": {"s2": {"type": "start", "next": "e2"}, "e2": {"type": "end"}},
    }
    with store.tx() as c:
        c.execute(
            "INSERT INTO flow_defs (id, name, draft, active_version, created_at,"
            " updated_at, deleted_at) VALUES (?, 'Flow', '{}', NULL, 1.0, 1.0, NULL)",
            (FLOW_ID,),
        )
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
            " VALUES (?, 1, ?, 1.0)",
            (FLOW_ID, json.dumps(v1)),
        )
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
            " VALUES (?, 2, ?, 2.0)",
            (FLOW_ID, json.dumps(v2)),
        )
        c.execute("UPDATE flow_defs SET active_version = 1 WHERE id = ?", (FLOW_ID,))

    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        c.execute(
            "UPDATE flow_defs SET active_version = 2, draft = ?, deleted_at = 50.0"
            " WHERE id = ?",
            (json.dumps(v2), FLOW_ID),
        )

    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["flow_version"] == 1
    assert run["current_node"] == "e1"
    assert runtime_calls[-1]["spec"] == v1
    assert runtime_calls[-1]["context"]["flow"] == {"v": 1}

    advance_at(store, run_id, 21.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "done"
    assert runtime_calls[-1]["spec"] == v1


def test_context_uses_pinned_variables_stored_event_live_contact_and_typed_fields(
    store, runtime_calls
):
    create_contact(
        store,
        CONTACT,
        {"username": "old", "first_name": "Alice", "email": "old@example.com"},
        now=1.0,
    )
    save_field(store, "score", "Score", "number", create=True)
    with store.tx() as c:
        set_field(c, CONTACT, "score", 7, now=2.0)
    spec = default_spec()
    spec["variables"] = {"campaign": "spring", "attempt": 2}
    seed_flow(store, spec)

    run_id = start_run(store, event=make_event("comment:ctx", text="guide"), now=10.0)
    update_contact(
        store,
        CONTACT,
        {"username": "newbie", "first_name": "Alicia", "email": "new@example.com"},
        now=15.0,
    )
    with store.tx() as c:
        set_field(c, CONTACT, "score", 9, now=16.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    original_seed = run["seed"]

    advance_at(store, run_id, 20.0)
    assert len(runtime_calls) == 1
    call = runtime_calls[0]
    assert call["spec"] == spec
    assert call["node_id"] == "entry"
    assert call["seed"] == original_seed
    assert call["step"] == 0
    assert call["now"] == 20.0
    context = call["context"]
    assert context["contact"]["id"] == CONTACT
    assert context["contact"]["ig_id"] == CONTACT
    assert context["contact"]["username"] == "newbie"
    assert context["contact"]["first_name"] == "Alicia"
    assert context["contact"]["email"] == "new@example.com"
    assert context["contact"]["optin"] == "unknown"
    assert context["contact"]["tags"] == []
    assert context["field"] == {"score": 9}
    assert context["flow"] == {"campaign": "spring", "attempt": 2}
    assert context["message"] == {"text": "guide"}
    assert context["trigger"] == {"media_id": "media-1"}
    assert context["source"] == "comment"
    assert context["private_reply_pending"] is True


def test_condition_and_randomizer_receive_seed_and_step(store, runtime_calls):
    add_contact(store)
    save_field(store, "score", "Score", "number", create=True)
    with store.tx() as c:
        set_field(c, CONTACT, "score", 5, now=2.0)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Branch",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "cond"},
            "cond": {
                "type": "condition",
                "branches": [
                    {"when": {"field": "field.score", "op": "gte", "value": 5}, "next": "rnd"}
                ],
                "else": "fallback",
            },
            "rnd": {
                "type": "randomizer",
                "variants": [
                    {"weight": 1, "next": "a"},
                    {"weight": 1, "next": "b"},
                ],
            },
            "fallback": {"type": "goto", "target": "end"},
            "a": {"type": "goto", "target": "end"},
            "b": {"type": "goto", "target": "end"},
            "end": {"type": "end"},
        },
    }
    seed_flow(store, spec)
    run_id = start_run(store, event=make_event("comment:cond1"), now=10.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    seed = run["seed"]

    advance_at(store, run_id, 20.0)
    assert store.q1("SELECT current_node FROM flow_runs WHERE id = ?", (run_id,))[0] == "cond"
    advance_at(store, run_id, 21.0)
    assert store.q1("SELECT current_node FROM flow_runs WHERE id = ?", (run_id,))[0] == "rnd"
    advance_at(store, run_id, 22.0)
    rng = random.Random(f"{seed}:2")
    draw = rng.randrange(2)
    expected = "a" if draw < 1 else "b"
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == expected
    assert run["steps"] == 3
    assert runtime_calls[-1]["context"]["field"] == {"score": 5}
    assert runtime_calls[-1]["step"] == 2
    assert runtime_calls[-1]["seed"] == seed

    with store.tx() as c:
        set_field(c, CONTACT, "score", 4, now=30.0)
    run2 = start_run(store, event=make_event("comment:cond2"), now=30.0)
    advance_at(store, run2, 31.0)
    advance_at(store, run2, 32.0)
    assert store.q1("SELECT current_node FROM flow_runs WHERE id = ?", (run2,))[0] == "fallback"


# --------------------------------------------------------------------------- delay + gates


@pytest.mark.parametrize(
    "delay_node",
    [
        {"type": "delay", "seconds": 30, "next": "end"},
        {"type": "delay", "until": "1970-01-01T00:00:50Z", "next": "end"},
    ],
)
def test_future_delay_marks_delayed_until_due_boundary(store, runtime_calls, delay_node):
    add_contact(store)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Delay",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "wait"},
            "wait": delay_node,
            "end": {"type": "end"},
        },
    }
    seed_flow(store, spec)
    run_id = start_run(store, now=10.0)
    advance_at(store, run_id, 20.0)

    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "delayed"
    assert run["current_node"] == "end"
    assert run["steps"] == 2
    assert run["next_due_at"] == 50.0
    assert run["updated_at"] == 20.0
    assert run["error"] is None
    jobs = jobs_for(store, run_id)
    assert [job["dedupe_key"] for job in jobs] == [
        f"run:{run_id}:step:0",
        f"run:{run_id}:step:1",
        f"run:{run_id}:step:2",
    ]
    assert jobs[-1]["due_at"] == 50.0
    assert jobs[-1]["created_at"] == 20.0
    assert jobs[-1]["status"] == "pending"
    visited = [e for e in event_rows(store) if e["type"] == analytics.NODE_VISITED]
    assert [e["node_id"] for e in visited] == ["entry", "wait"]
    assert not [e for e in event_rows(store) if e["type"] == analytics.RUN_FAILED]

    before = (run_snapshot(store, run_id), [tuple(j) for j in jobs_for(store, run_id)],
              [tuple(e) for e in event_rows(store)])
    advance_at(store, run_id, 49.999)
    assert (run_snapshot(store, run_id), [tuple(j) for j in jobs_for(store, run_id)],
            [tuple(e) for e in event_rows(store)]) == before

    advance_at(store, run_id, 50.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "done"
    assert run["current_node"] is None
    assert run["steps"] == 3
    assert run["next_due_at"] is None
    assert run["updated_at"] == 50.0
    assert len(jobs_for(store, run_id)) == 3


@pytest.mark.parametrize(
    "delay_node",
    [
        {"type": "delay", "seconds": 0, "next": "end"},
        {"type": "delay", "until": "1970-01-01T00:00:10Z", "next": "end"},
    ],
)
def test_zero_or_past_delay_is_due_now_and_keeps_running(store, runtime_calls, delay_node):
    add_contact(store)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Immediate delay",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "wait"},
            "wait": delay_node,
            "end": {"type": "end"},
        },
    }
    seed_flow(store, spec)
    run_id = start_run(store, now=10.0)
    advance_at(store, run_id, 20.0)
    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "end"
    assert run["steps"] == 2
    assert run["next_due_at"] is None
    job = jobs_for(store, run_id)[-1]
    assert job["dedupe_key"] == f"run:{run_id}:step:2"
    assert job["due_at"] == 20.0


@pytest.mark.parametrize("state", ["waiting", "paused", "done", "failed", "cancelled"])
def test_non_runnable_states_are_skipped_without_writes(store, runtime_calls, state):
    add_contact(store)
    seed_flow(store)
    run_id = insert_run(store, state=state, current_node="entry", event_id=f"manual:{state}")
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 100.0)
    assert run_snapshot(store, run_id) == before
    assert jobs_for(store, run_id) == []
    assert event_rows(store) == []
    assert runtime_calls == []


def test_delayed_without_next_due_at_is_skipped_without_writes(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = insert_run(store, state="delayed", next_due_at=None, event_id="manual:no-due")
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 100.0)
    assert run_snapshot(store, run_id) == before
    assert event_rows(store) == []
    assert runtime_calls == []


def test_running_run_ignores_stale_next_due_at_and_clears_it(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        c.execute("UPDATE flow_runs SET next_due_at = 9999.0 WHERE id = ?", (run_id,))
    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "end"
    assert run["state"] == "running"
    assert run["steps"] == 1
    assert run["next_due_at"] is None


def test_opted_out_and_deleted_contact_skip_without_writes(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        set_consent(c, CONTACT, "out", now=15.0)
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 20.0)
    assert run_snapshot(store, run_id) == before
    assert len(jobs_for(store, run_id)) == 1
    assert event_rows(store) == []
    assert runtime_calls == []

    assert delete_contact(store, CONTACT, now=25.0) is True
    advance_at(store, run_id, 30.0)
    assert run_snapshot(store, run_id) == before
    assert event_rows(store) == []
    assert runtime_calls == []


def test_contact_pause_skips_until_elapsed_and_forever_pauses(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        thread_id = ensure_thread(c, CONTACT, now=10.0)
        c.execute(
            "UPDATE threads SET automation_paused_until = 200.0,"
            " automation_paused_forever = 0 WHERE id = ?",
            (thread_id,),
        )
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 100.0)
    advance_at(store, run_id, 199.999)
    assert run_snapshot(store, run_id) == before
    assert event_rows(store) == []
    assert runtime_calls == []

    advance_at(store, run_id, 200.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "end"
    assert run["steps"] == 1

    with store.tx() as c:
        c.execute(
            "UPDATE threads SET automation_paused_until = NULL,"
            " automation_paused_forever = 1 WHERE id = ?",
            (thread_id,),
        )
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 10**9)
    assert run_snapshot(store, run_id) == before
    assert len(runtime_calls) == 1


def test_running_run_with_takeover_marker_is_skipped_without_writes(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    data = json.loads(run["data"])
    data["_takeover"] = {"state": "running", "next_due_at": None}
    with store.tx() as c:
        c.execute(
            "UPDATE flow_runs SET data = ? WHERE id = ?",
            (json.dumps(data, sort_keys=True, separators=(",", ":")), run_id),
        )
    before = run_snapshot(store, run_id)
    advance_at(store, run_id, 20.0)
    assert run_snapshot(store, run_id) == before
    assert len(jobs_for(store, run_id)) == 1
    assert event_rows(store) == []
    assert runtime_calls == []


# --------------------------------------------------------------------------- cap + unsupported


def test_step_cap_fails_after_100_visits_when_successor_remains(store, runtime_calls):
    add_contact(store)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Loop",
        "entry": "loop",
        "variables": {},
        "triggers": [],
        "nodes": {"loop": {"type": "goto", "target": "loop"}},
    }
    seed_flow(store, spec)
    run_id = start_run(store, now=10.0)

    for index in range(MAX_STEPS):
        advance_at(store, run_id, 100.0 + index)
        run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
        if index < MAX_STEPS - 1:
            assert run["state"] == "running"
            assert run["steps"] == index + 1
            assert run["error"] is None

    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "failed"
    assert run["steps"] == MAX_STEPS
    assert run["current_node"] == "loop"
    assert run["next_due_at"] is None
    assert run["error"] == "step_limit_exceeded: lifetime cap of 100 steps exceeded"
    assert run["updated_at"] == 100.0 + MAX_STEPS - 1
    jobs = jobs_for(store, run_id)
    assert len(jobs) == MAX_STEPS
    assert jobs[-1]["dedupe_key"] == f"run:{run_id}:step:{MAX_STEPS - 1}"
    events = event_rows(store)
    visited = [e for e in events if e["type"] == analytics.NODE_VISITED]
    failed = [e for e in events if e["type"] == analytics.RUN_FAILED]
    assert len(visited) == MAX_STEPS
    assert [json.loads(e["meta"])["step"] for e in visited] == list(range(MAX_STEPS))
    assert len(failed) == 1
    assert json.loads(failed[0]["meta"])["step"] == MAX_STEPS
    assert len(runtime_calls) == MAX_STEPS
    assert [call["step"] for call in runtime_calls] == list(range(MAX_STEPS))


def test_step_cap_allows_end_on_100th_visit(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = insert_run(
        store,
        current_node="end",
        state="running",
        steps=MAX_STEPS - 1,
        event_id="manual:last-end",
    )
    advance_at(store, run_id, 100.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "done"
    assert run["current_node"] is None
    assert run["steps"] == MAX_STEPS
    assert run["error"] is None
    assert jobs_for(store, run_id) == []
    events = event_rows(store)
    assert [e["type"] for e in events] == [analytics.NODE_VISITED, analytics.FLOW_COMPLETED]
    assert json.loads(events[0]["meta"]) == {"run_id": run_id, "step": MAX_STEPS - 1}


def test_already_exhausted_run_fails_without_visiting_again(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = insert_run(
        store,
        current_node="entry",
        state="running",
        steps=MAX_STEPS,
        event_id="manual:exhausted",
    )
    advance_at(store, run_id, 100.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "failed"
    assert run["steps"] == MAX_STEPS
    assert run["error"] == "step_limit_exceeded: lifetime cap of 100 steps exceeded"
    assert runtime_calls == []
    assert jobs_for(store, run_id) == []
    events = event_rows(store)
    assert [e["type"] for e in events] == [analytics.RUN_FAILED]


@pytest.mark.parametrize(
    "node_type,node",
    [
        ("message", {"type": "message", "blocks": [{"type": "text", "text": "hi"}]}),
        ("action", {"type": "action", "actions": [{"type": "set_optout"}], "next": "end"}),
    ],
)
def test_message_and_action_advance_durable_state(store, node_type, node):
    add_contact(store)
    spec = {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Effects",
        "entry": "current",
        "variables": {},
        "triggers": [],
        "nodes": {"current": node, "end": {"type": "end"}},
    }
    seed_flow(store, spec)
    run_id = start_run(store, now=10.0, event={**make_event(), "type": "dm"})
    with store.tx() as c:
        advance(c, run_id, now=20.0)
    run = store.q1("SELECT state, steps FROM flow_runs WHERE id=?", (run_id,))
    if node_type == "message":
        assert tuple(run) == ("waiting", 1)
        assert [job["kind"] for job in jobs_for(store, run_id)] == ["run_step", "send_dm"]
    else:
        assert run["state"] == "cancelled"
        assert store.q1("SELECT optin FROM contact_optins")["optin"] == "out"


# --------------------------------------------------------------------------- transaction + enqueue


def test_enqueue_conflict_rolls_back_run_events_and_preserves_existing_job(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        existing_id = enqueue(
            c,
            "send_dm",
            contact_id=CONTACT,
            dedupe_key=f"run:{run_id}:step:1",
            due_at=5.0,
            now=1.0,
            params={"text": "keep"},
        )
    before_run = run_snapshot(store, run_id)
    before_jobs = [(job["id"], job["dedupe_key"], job["kind"], job["params"], job["due_at"])
                   for job in jobs_for(store, run_id)]
    with store.tx() as c:
        with pytest.raises(EnqueueConflict):
            advance(c, run_id, now=20.0)

    assert run_snapshot(store, run_id) == before_run
    assert event_rows(store) == []
    jobs = jobs_for(store, run_id)
    assert [(job["id"], job["dedupe_key"], job["kind"], job["params"], job["due_at"])
            for job in jobs] == before_jobs
    existing = store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,))
    assert existing["kind"] == "send_dm"
    assert json.loads(existing["params"]) == {"text": "keep"}
    assert existing["flow_id"] is None
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_error_after_enqueue_insert_compensates_run_job_and_events(store, runtime_calls,
                                                                   monkeypatch):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    before_run = run_snapshot(store, run_id)
    import dmtrigger.flow_runs as flow_runs_module

    real_enqueue = flow_runs_module.enqueue

    def enqueue_then_fail(c, kind, **kwargs):
        real_enqueue(c, kind, **kwargs)
        raise RuntimeError("simulated failure after insert")

    monkeypatch.setattr(flow_runs_module, "enqueue", enqueue_then_fail)
    with store.tx() as c:
        with pytest.raises(RuntimeError, match="simulated failure after insert"):
            advance(c, run_id, now=20.0)

    assert run_snapshot(store, run_id) == before_run
    assert [job["dedupe_key"] for job in jobs_for(store, run_id)] == [f"run:{run_id}:step:0"]
    assert event_rows(store) == []
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_error_after_analytics_insert_compensates_run_and_events(store, runtime_calls,
                                                                 monkeypatch):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    before_run = run_snapshot(store, run_id)
    import dmtrigger.flow_runs as flow_runs_module

    real_record = flow_runs_module.analytics.record

    def record_then_fail(c, event_type, **kwargs):
        event_id = real_record(c, event_type, **kwargs)
        if event_type == analytics.NODE_VISITED:
            raise RuntimeError("simulated failure after analytics insert")
        return event_id

    monkeypatch.setattr(flow_runs_module.analytics, "record", record_then_fail)
    with store.tx() as c:
        with pytest.raises(RuntimeError, match="simulated failure after analytics insert"):
            advance(c, run_id, now=20.0)

    assert run_snapshot(store, run_id) == before_run
    assert [job["dedupe_key"] for job in jobs_for(store, run_id)] == [f"run:{run_id}:step:0"]
    assert event_rows(store) == []


def test_identical_existing_successor_job_is_reused_without_duplicate_or_retime(
    store, runtime_calls
):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    with store.tx() as c:
        existing_id = enqueue(
            c,
            "run_step",
            contact_id=CONTACT,
            dedupe_key=f"run:{run_id}:step:1",
            due_at=5.0,
            now=1.0,
            params={"run_id": run_id},
            run_id=run_id,
        )
    before_existing = tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,)))
    advance_at(store, run_id, 20.0)
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "end"
    assert run["steps"] == 1
    assert len(jobs_for(store, run_id)) == 2
    assert tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,))) == before_existing


def test_advance_does_not_commit_or_roll_back_for_caller(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    before_run = run_snapshot(store, run_id)

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with store.tx() as c:
            advance(c, run_id, now=20.0)
            assert c.in_transaction
            raise Boom()
    assert run_snapshot(store, run_id) == before_run
    assert len(jobs_for(store, run_id)) == 1
    assert event_rows(store) == []


# --------------------------------------------------------------------------- validation + missing


def test_invalid_run_id_and_now_raise_invalid_contact_without_writes(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    before = run_snapshot(store, run_id)

    for bad_run_id in (0, -1, True, False, 1.5, "1", 1 << 63):
        with pytest.raises(ContactError) as exc_info:
            with store.tx() as c:
                advance(c, bad_run_id, now=20.0)
        assert exc_info.value.code == "invalid_contact"
    for bad_now in (True, None, "20", float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ContactError) as exc_info:
            with store.tx() as c:
                advance(c, run_id, now=bad_now)
        assert exc_info.value.code == "invalid_contact"

    assert run_snapshot(store, run_id) == before
    assert len(jobs_for(store, run_id)) == 1
    assert event_rows(store) == []
    assert runtime_calls == []


def test_missing_run_returns_silently_without_writes(store, runtime_calls):
    add_contact(store)
    seed_flow(store)
    run_id = start_run(store, now=10.0)
    before = run_snapshot(store, run_id)
    with store.tx() as c:
        assert advance(c, run_id + 999, now=20.0) is None
    assert run_snapshot(store, run_id) == before
    assert len(jobs_for(store, run_id)) == 1
    assert event_rows(store) == []
    assert runtime_calls == []
