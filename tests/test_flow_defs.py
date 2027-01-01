"""Flow definitions: drafts, pagination, publication and soft-delete lifecycle."""
from __future__ import annotations

import json
import math
import threading

import pytest

from conftest import feed, graph_spec, postback_env, publish as publish_spec, run_row, say, sent
from dmtrigger import cli, flow_review
from dmtrigger.contact_attributes import delete_field, list_tags, save_field, save_tag
from dmtrigger.flow_defs import (
    RESERVED_IDS,
    FlowError,
    delete_flow,
    get_flow,
    list_flows,
    publish,
    save_flow,
    stop,
    versions,
)
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate
from dmtrigger.sequences import delete_sequence, save_sequence
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1


def make_doc(*, flow_id="gaid", name="Guide", text="Hello {{contact.username}}"):
    return {
        "schema": 1,
        "id": flow_id,
        "name": name,
        "entry": "start",
        "variables": {"src": "reel"},
        "triggers": [
            {
                "id": "comment",
                "type": "comment_keyword",
                "match": {"whole_word": ["guide"]},
            }
        ],
        "nodes": {
            "start": {"type": "start", "next": "greet", "ui": {"x": 0, "y": 0}},
            "greet": {
                "type": "message",
                "next": "end",
                "blocks": [{"type": "text", "text": text}, {"type": "buttons", "buttons": [
                    {"id": "ok", "type": "postback", "title": "OK", "next": "end"}]}],
                "ui": {"x": 260.5, "y": -10},
            },
            "end": {"type": "end"},
        },
    }


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "flow_defs.db")
    try:
        yield store
    finally:
        store.close()


def expect_error(fn, *args, code, **kwargs) -> FlowError:
    with pytest.raises(FlowError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert ei.value.code == code
    assert isinstance(ei.value.message, str) and ei.value.message
    assert isinstance(ei.value.details, list)
    return ei.value


def create(db, doc=None, *, now=100.0):
    return save_flow(db, doc if doc is not None else make_doc(), create=True, now=now)


# --------------------------------------------------------------------------- round trips


def test_create_get_round_trip_shape_and_detached_draft(db):
    doc = make_doc(name="Гайд", text="Привет, {{contact.username}}!")
    expected = parse_spec(doc)
    created = create(db, doc, now=100.0)

    assert list(created) == [
        "id",
        "name",
        "draft",
        "revision",
        "issues",
        "status",
        "active_version",
        "created_at",
        "updated_at",
        "next_media",
        "agent",
    ]
    assert created == {
        "id": "gaid",
        "name": "Гайд",
        "draft": expected,
        "revision": created["revision"],
        "issues": [],
        "status": "draft",
        "active_version": None,
        "created_at": 100.0,
        "updated_at": 100.0,
        "next_media": [],
        "agent": None,
    }
    assert get_flow(db, "gaid") == created
    assert list_flows(db, limit=50, offset=0) == [{**created, "live_triggers": []}]

    # Mutating the caller's input after saving does not touch stored state.
    doc["name"] = "Changed"
    doc["nodes"]["start"]["next"] = "end"
    doc["nodes"]["greet"]["blocks"][0]["text"] = "changed"
    assert get_flow(db, "gaid") == created

    # Mutating returned documents does not touch stored or later returned state.
    created["draft"]["nodes"]["start"]["next"] = "end"
    created["draft"]["nodes"]["greet"]["blocks"][0]["text"] = "mutated"
    got = get_flow(db, "gaid")
    assert got["draft"] == expected
    got["draft"]["nodes"]["start"]["next"] = "end"
    assert get_flow(db, "gaid")["draft"] == expected
    assert list_flows(db, limit=10, offset=0)[0]["draft"] == expected


def test_defaults_are_normalized_and_unicode_round_trips(db):
    doc = make_doc(name="Правила", text="Привет 👋")
    doc.pop("triggers")
    doc.pop("variables")
    created = create(db, doc, now=1)
    assert created["draft"]["triggers"] == []
    assert created["draft"]["variables"] == {}
    assert created["name"] == "Правила"
    assert created["draft"]["nodes"]["greet"]["blocks"][0]["text"] == "Привет 👋"
    assert get_flow(db, "gaid")["draft"] == created["draft"]


# --------------------------------------------------------------------------- pagination


def test_list_sorted_and_paginated(db):
    for flow_id in ("zeta", "alpha", "mid", "beta"):
        create(db, make_doc(flow_id=flow_id, name=flow_id), now=10)
    delete_flow(db, "mid", now=20)

    assert [f["id"] for f in list_flows(db, limit=50, offset=0)] == [
        "alpha",
        "beta",
        "zeta",
    ]
    assert [f["id"] for f in list_flows(db, limit=2, offset=0)] == ["alpha", "beta"]
    assert [f["id"] for f in list_flows(db, limit=2, offset=1)] == ["beta", "zeta"]
    assert [f["id"] for f in list_flows(db, limit=2, offset=2)] == ["zeta"]
    assert list_flows(db, limit=2, offset=3) == []
    assert list_flows(db, limit=1, offset=MAX_OFFSET) == []
    assert len(list_flows(db, limit=200, offset=0)) == 3


@pytest.mark.parametrize(
    "limit",
    [0, -1, 201, True, False, "10", 10.0, None],
)
def test_list_limit_bounds(db, limit):
    expect_error(list_flows, db, limit=limit, offset=0, code="invalid_flow")


@pytest.mark.parametrize(
    "offset",
    [-1, MAX_OFFSET + 1, 1 << 64, True, False, "0", 0.0, None],
)
def test_list_offset_bounds(db, offset):
    expect_error(list_flows, db, limit=50, offset=offset, code="invalid_flow")


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "bad_id",
    ["", " ", "bad id", "-bad", "_bad", "a/b", "a.b", "x" * 41, None, 123],
)
def test_invalid_ids_rejected_everywhere(db, bad_id):
    expect_error(get_flow, db, bad_id, code="invalid_flow")
    expect_error(delete_flow, db, bad_id, now=1.0, code="invalid_flow")
    expect_error(versions, db, bad_id, code="invalid_flow")
    expect_error(publish, db, bad_id, now=1.0, code="invalid_flow")


@pytest.mark.parametrize(
    "bad_now",
    [math.nan, math.inf, -math.inf, True, False, "1", None, 10**400],
)
def test_invalid_time_rejected_everywhere(db, bad_now):
    create(db, now=10.0)
    before = get_flow(db, "gaid")
    expect_error(
        save_flow, db, make_doc(name="Other"), create=False, now=bad_now,
        code="invalid_flow",
    )
    expect_error(delete_flow, db, "gaid", now=bad_now, code="invalid_flow")
    expect_error(publish, db, "gaid", now=bad_now, code="invalid_flow")
    assert get_flow(db, "gaid") == before
    assert versions(db, "gaid") == []
    expect_error(
        save_flow, db, make_doc(flow_id="new"), create=True, now=bad_now,
        code="invalid_flow",
    )
    expect_error(get_flow, db, "new", code="not_found")


@pytest.mark.parametrize("bad_create", [1, 0, "true", None])
def test_create_must_be_bool(db, bad_create):
    expect_error(
        save_flow, db, make_doc(), create=bad_create, now=1.0,
        code="invalid_flow",
    )


def test_parser_validation_details_are_retained(db):
    bad = {
        "schema": 2,
        "id": "bad id",
        "name": "",
        "entry": "missing",
        "triggers": [{"id": "c", "type": "comment_keyword", "match": {"cooldown_s": -1}}],
        "nodes": {},
    }
    with pytest.raises(ValidationError) as parser_error:
        parse_spec(bad)
    err = expect_error(save_flow, db, bad, create=True, now=1.0, code="invalid_flow")
    assert err.details == parser_error.value.errors
    assert err.errors == parser_error.value.errors
    assert {item["path"] for item in err.details} >= {"/schema", "/id", "/name", "/entry"}
    assert all(isinstance(item["path"], str) and isinstance(item["message"], str)
               for item in err.details)

    # A non-object document and a non-JSON Python value are parser failures too.
    err = expect_error(save_flow, db, [], create=True, now=1.0, code="invalid_flow")
    assert err.details == [{"path": "", "message": "a flow document must be a JSON object"}]
    bad_value = make_doc()
    bad_value["variables"] = {"x": {1, 2}}
    err = expect_error(
        save_flow, db, bad_value, create=True, now=1.0, code="invalid_flow"
    )
    assert any(item["path"] == "/variables/x" for item in err.details)
    assert db.q("SELECT * FROM flow_defs") == []


# --------------------------------------------------------------------------- save and collisions


def test_create_collision_does_not_overwrite(db):
    original = create(db, make_doc(name="First", text="one"), now=10.0)
    expect_error(
        save_flow, db, make_doc(name="Second", text="two"), create=True, now=20.0,
        code="already_exists",
    )
    assert get_flow(db, "gaid") == original
    assert list_flows(db, limit=10, offset=0) == [{**original, "live_triggers": []}]


def test_update_requires_live_flow_and_keeps_created_and_active(db):
    expect_error(
        save_flow, db, make_doc(), create=False, now=10.0, code="not_found"
    )

    created = create(db, make_doc(name="First", text="one"), now=10.0)
    publish(db, "gaid", now=20.0)
    updated = save_flow(
        db, make_doc(name="Second", text="two"), create=False, now=30.0
    )
    assert updated["id"] == "gaid"
    assert updated["name"] == "Second"
    assert updated["draft"] == parse_spec(make_doc(name="Second", text="two"))
    assert updated["active_version"] == 1
    assert updated["created_at"] == created["created_at"] == 10.0
    assert updated["updated_at"] == 30.0
    assert get_flow(db, "gaid") == updated
    # Draft edits never create published versions.
    assert [v["version"] for v in versions(db, "gaid")] == [1]

    expect_error(
        save_flow, db, make_doc(flow_id="absent"), create=False, now=40.0,
        code="not_found",
    )
    assert [f["id"] for f in list_flows(db, limit=10, offset=0)] == ["gaid"]


def test_update_rejects_invalid_spec_without_touching_draft(db):
    original = create(db, now=10.0)
    err = expect_error(
        save_flow, db, make_doc(name="x" * 121), create=False, now=20.0,
        code="invalid_flow",
    )
    assert err.details and err.details[0]["path"] == "/name"
    assert get_flow(db, "gaid") == original


# --------------------------------------------------------------------------- revisions


def test_revision_guards_an_update_and_names_only_the_draft(db):
    first = create(db, make_doc(text="one"), now=10.0)
    publish(db, "gaid", now=11.0)
    stop(db, "gaid", now=12.0)
    assert get_flow(db, "gaid")["revision"] == first["revision"]

    second = save_flow(db, make_doc(text="two"), create=False, now=20.0, revision=first["revision"])
    assert second["revision"] != first["revision"]
    # The clock may stand still: the revision still notices the change.
    third = save_flow(db, make_doc(text="three"), create=False, now=20.0, revision=second["revision"])
    err = expect_error(save_flow, db, make_doc(text="four"), create=False, now=20.0, revision=second["revision"],
                       code="conflict")
    assert err.details == []
    assert get_flow(db, "gaid") == third

    # The answer got lost and the same request comes again: nothing is lost, so nothing is refused.
    assert save_flow(db, make_doc(text="three"), create=False, now=21.0,
                     revision=second["revision"])["revision"] == third["revision"]
    assert save_flow(db, make_doc(text="five"), create=False, now=22.0)["draft"] == make_doc(text="five")


def test_only_one_of_two_writers_with_the_same_revision_wins(db):
    revision = create(db, now=1.0)["revision"]
    barrier, results = threading.Barrier(8), []

    def write(n):
        barrier.wait(timeout=10)
        try:
            results.append(save_flow(db, make_doc(text=f"writer {n}"), create=False, now=2.0, revision=revision))
        except FlowError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert results.count("conflict") == 7
    assert [r for r in results if r != "conflict"] == [get_flow(db, "gaid")]


# --------------------------------------------------------------------------- unfinished drafts


def test_unfinished_draft_is_stored_with_issues_and_refused_by_publish(db):
    doc = make_doc(name="", text="")
    doc["nodes"]["start"]["next"] = ""
    created = create(db, doc, now=10.0)
    assert created["draft"] == doc
    assert created["issues"] == [
        {"path": "/name", "message": "name: nonblank, at most 120 characters", "blocking": True},
        {"path": "/nodes/greet/blocks/0/text", "message": "message text must be a nonblank string", "blocking": True},
        {"path": "/nodes/start/next", "message": "required reference is missing", "blocking": True},
    ]
    assert get_flow(db, "gaid") == created
    assert list_flows(db, limit=10, offset=0) == [{**created, "live_triggers": []}]

    err = expect_error(publish, db, "gaid", now=20.0, code="invalid_flow")
    assert err.details == [{"path": i["path"], "message": i["message"]} for i in created["issues"]]
    assert versions(db, "gaid") == []
    assert get_flow(db, "gaid") == created

    assert save_flow(db, make_doc(), create=False, now=30.0)["issues"] == []
    assert publish(db, "gaid", now=40.0)["version"] == 1


def test_unfinished_draft_leaves_the_published_version_alone(db):
    create(db, now=10.0)
    v1 = publish(db, "gaid", now=20.0)
    unfinished = make_doc(text=" ")
    save_flow(db, unfinished, create=False, now=30.0)
    expect_error(publish, db, "gaid", now=40.0, code="invalid_flow")
    assert get_flow(db, "gaid")["active_version"] == 1
    assert versions(db, "gaid") == [v1]


def test_the_engine_answers_with_the_published_version_while_the_draft_is_unfinished(env):
    def message(text):
        return graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": text}]}})

    publish_spec(env, message("published"))
    save_flow(env.store, message(""), create=False, now=env.clock())
    say(env, "go", "m1")
    assert sent(env) == [{"text": "published"}]

    # Never published at all: nothing to run.
    delete_flow(env.store, "flow", now=env.clock())
    save_flow(env.store, {**message(""), "id": "new"}, create=True, now=env.clock())
    say(env, "go", "m2")
    assert len(sent(env)) == 1


def test_a_flow_nothing_starts_is_reported_but_may_be_published(db):
    doc = make_doc()
    doc["triggers"] = []
    assert create(db, doc)["issues"] == [
        {"path": "/triggers", "message": "nothing starts this flow", "blocking": False}]
    assert publish(db, "gaid", now=20.0)["version"] == 1


def test_a_stored_draft_that_is_broken_is_readable_and_cannot_be_published(db):
    created = create(db, now=10.0)
    broken = {**created["draft"], "schema": 7}
    with db.tx() as c:
        c.execute("UPDATE flow_defs SET draft=?", (json.dumps(broken),))
    flow = get_flow(db, "gaid")
    assert flow["draft"] == broken
    assert flow["issues"] == [{"path": "/schema", "message": "schema must be the integer 1", "blocking": True}]
    expect_error(publish, db, "gaid", now=20.0, code="invalid_flow")


# --------------------------------------------------------------------------- publication


def test_publish_creates_immutable_version_and_handles_edits(db):
    created = create(db, make_doc(name="V1", text="one"), now=10.0)
    assert versions(db, "gaid") == []

    v1 = publish(db, "gaid", now=20.0)
    assert list(v1) == ["flow_id", "version", "spec", "created_at"]
    assert v1 == {
        "flow_id": "gaid",
        "version": 1,
        "spec": created["draft"],
        "created_at": 20.0,
    }
    flow = get_flow(db, "gaid")
    assert flow["active_version"] == 1
    assert flow["updated_at"] == 20.0
    assert flow["draft"] == created["draft"]
    assert flow["draft"]["nodes"]["greet"]["blocks"][0]["text"] == "one"
    assert versions(db, "gaid") == [v1]

    # Edit after publication: live draft changes, active published version stays intact.
    save_flow(db, make_doc(name="V2", text="two"), create=False, now=30.0)
    edited = get_flow(db, "gaid")
    assert edited["name"] == "V2"
    assert edited["draft"]["nodes"]["greet"]["blocks"][0]["text"] == "two"
    assert edited["active_version"] == 1
    assert versions(db, "gaid") == [v1]
    assert versions(db, "gaid")[0]["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "one"

    v2 = publish(db, "gaid", now=40.0)
    assert v2["version"] == 2
    assert v2["created_at"] == 40.0
    assert v2["spec"]["name"] == "V2"
    assert v2["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "two"
    flow = get_flow(db, "gaid")
    assert flow["active_version"] == 2
    assert flow["updated_at"] == 40.0
    assert flow["draft"] == v2["spec"]
    assert versions(db, "gaid") == [v1, v2]

    # Published versions are immutable and detached from both caller and draft.
    v2["spec"]["nodes"]["greet"]["blocks"][0]["text"] = "mutated"
    v2["spec"]["name"] = "Hacked"
    assert get_flow(db, "gaid")["draft"]["nodes"]["greet"]["blocks"][0]["text"] == "two"
    assert versions(db, "gaid")[1]["spec"]["name"] == "V2"
    old = versions(db, "gaid")[0]
    old["spec"]["nodes"]["greet"]["blocks"][0]["text"] = "mutated old"
    assert versions(db, "gaid")[0]["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "one"


def test_repeated_publish_strictly_increases_versions(db):
    create(db, make_doc(name="Same", text="same"), now=10.0)
    first = publish(db, "gaid", now=20.0)
    second = publish(db, "gaid", now=20.0)
    third = publish(db, "gaid", now=30.0)
    assert [first["version"], second["version"], third["version"]] == [1, 2, 3]
    assert first["spec"] == second["spec"] == third["spec"]
    listed = versions(db, "gaid")
    assert [item["version"] for item in listed] == [1, 2, 3]
    assert [item["created_at"] for item in listed] == [20.0, 20.0, 30.0]
    assert get_flow(db, "gaid")["active_version"] == 3
    assert get_flow(db, "gaid")["updated_at"] == 30.0


def test_publish_and_versions_require_live_flow(db):
    expect_error(publish, db, "absent", now=1.0, code="not_found")
    expect_error(versions, db, "absent", code="not_found")

    create(db, now=10.0)
    publish(db, "gaid", now=20.0)
    delete_flow(db, "gaid", now=30.0)
    expect_error(publish, db, "gaid", now=40.0, code="not_found")
    expect_error(versions, db, "gaid", code="not_found")
    assert len(db.q("SELECT * FROM flow_versions WHERE flow_id = ?", ("gaid",))) == 1


def test_concurrent_publish_allocates_unique_increasing_versions(db, tmp_path):
    create(db, make_doc(name="Concurrent", text="same"), now=10.0)
    workers = 8
    barrier = threading.Barrier(workers)
    results: list[dict] = []
    failures: list[BaseException] = []
    lock = threading.Lock()

    def run(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            version = publish(db, "gaid", now=100.0 + index)
            with lock:
                results.append(version)
        except BaseException as exc:  # pragma: no cover - asserted below
            with lock:
                failures.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not failures
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(item["version"] for item in results) == list(range(1, workers + 1))
    listed = versions(db, "gaid")
    assert [item["version"] for item in listed] == list(range(1, workers + 1))
    assert all(item["spec"] == listed[0]["spec"] for item in listed)
    assert get_flow(db, "gaid")["active_version"] == workers


def test_concurrent_publish_from_separate_connections(tmp_path):
    path = tmp_path / "shared.db"
    owner = Store(path)
    stores: list[Store] = []
    try:
        create(owner, now=1.0)
        # Open every connection before the race, then publish concurrently.
        stores = [Store(path) for _ in range(6)]
        barrier = threading.Barrier(len(stores))
        results: list[dict] = []
        failures: list[BaseException] = []
        lock = threading.Lock()

        def run(store: Store, index: int) -> None:
            try:
                barrier.wait(timeout=10)
                version = publish(store, "gaid", now=10.0 + index)
                with lock:
                    results.append(version)
            except BaseException as exc:  # pragma: no cover - asserted below
                with lock:
                    failures.append(exc)

        threads = [
            threading.Thread(target=run, args=(store, i))
            for i, store in enumerate(stores)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not failures
        assert sorted(item["version"] for item in results) == list(range(1, len(stores) + 1))
        listed = versions(owner, "gaid")
        assert [item["version"] for item in listed] == list(range(1, len(stores) + 1))
        assert get_flow(owner, "gaid")["active_version"] == len(stores)
    finally:
        for store in stores:
            store.close()
        owner.close()


# --------------------------------------------------------------------------- soft delete


def test_soft_delete_hides_flow_but_preserves_versions_runs_and_ids(db):
    created = create(db, make_doc(name="V1", text="one"), now=10.0)
    publish(db, "gaid", now=20.0)
    save_flow(db, make_doc(name="V2", text="two"), create=False, now=30.0)
    publish(db, "gaid", now=40.0)

    with db.tx() as c:
        c.execute(
            "INSERT INTO contacts (igsid, username) VALUES (?, ?)", ("123", "user")
        )
        c.execute(
            "INSERT INTO flow_runs "
            "(flow_id, flow_version, contact_id, trigger_id, source_event_id, source, "
            "current_node, state, data, seed, steps, depth, next_due_at, error, "
            "created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
            (
                "gaid", 1, "123", "comment", "comment:c1", "comment",
                "greet", "running", "{}", 7, 1, 0, 25.0, 25.0,
            ),
        )
    versions_before = [
        tuple(row)
        for row in db.q(
            "SELECT flow_id, version, spec, created_at FROM flow_versions "
            "WHERE flow_id = ? ORDER BY version",
            ("gaid",),
        )
    ]
    runs_before = [
        tuple(row)
        for row in db.q("SELECT * FROM flow_runs WHERE flow_id = ? ORDER BY id", ("gaid",))
    ]
    assert len(versions_before) == 2 and len(runs_before) == 1

    assert delete_flow(db, "gaid", now=50.0) is None

    assert list_flows(db, limit=50, offset=0) == []
    expect_error(get_flow, db, "gaid", code="not_found")
    expect_error(versions, db, "gaid", code="not_found")
    expect_error(publish, db, "gaid", now=60.0, code="not_found")
    expect_error(
        save_flow, db, make_doc(name="Again"), create=False, now=60.0,
        code="not_found",
    )
    expect_error(delete_flow, db, "gaid", now=60.0, code="not_found")
    expect_error(delete_flow, db, "never", now=1.0, code="not_found")

    # The definition row is still present (soft delete), with its active pointer and draft.
    row = db.q1(
        "SELECT id, name, draft, active_version, created_at, updated_at, deleted_at "
        "FROM flow_defs WHERE id = ?",
        ("gaid",),
    )
    assert row is not None
    assert row["id"] == "gaid"
    assert row["name"] == "V2"
    assert row["active_version"] == 2
    assert row["created_at"] == 10.0
    assert row["updated_at"] == 50.0
    assert row["deleted_at"] == 50.0
    assert parse_spec(json.loads(row["draft"]))["name"] == "V2"

    # No cascade: published versions, historical runs and foreign keys stay intact.
    after_versions = [
        tuple(r)
        for r in db.q(
            "SELECT flow_id, version, spec, created_at FROM flow_versions "
            "WHERE flow_id = ? ORDER BY version",
            ("gaid",),
        )
    ]
    after_runs = [
        tuple(r)
        for r in db.q("SELECT * FROM flow_runs WHERE flow_id = ? ORDER BY id", ("gaid",))
    ]
    assert after_versions == versions_before
    assert after_runs == runs_before
    assert db.q("PRAGMA foreign_key_check") == []
    joined = db.q1(
        "SELECT r.id, v.version FROM flow_runs r "
        "JOIN flow_versions v ON v.flow_id = r.flow_id AND v.version = r.flow_version "
        "WHERE r.flow_id = ?",
        ("gaid",),
    )
    assert joined is not None and joined["version"] == 1

    # Deleted IDs are never recycled and create collision cannot overwrite or revive.
    expect_error(
        save_flow, db, make_doc(name="Reborn", text="new"), create=True, now=70.0,
        code="already_exists",
    )
    row_after = db.q1(
        "SELECT draft, deleted_at FROM flow_defs WHERE id = ?", ("gaid",)
    )
    assert row_after is not None
    assert row_after["deleted_at"] == 50.0
    assert row_after["draft"] == row["draft"]
    assert len(db.q("SELECT * FROM flow_versions WHERE flow_id = ?", ("gaid",))) == 2
    assert len(db.q("SELECT * FROM flow_runs WHERE flow_id = ?", ("gaid",))) == 1

    # A new, different flow ID is still accepted.
    other = create(db, make_doc(flow_id="other", name="Other"), now=80.0)
    assert other["id"] == "other"
    assert [f["id"] for f in list_flows(db, limit=10, offset=0)] == ["other"]


# --------------------------------------------------------------------------- stopping


def test_stop_is_idempotent_and_publish_turns_the_flow_back_on(db):
    created = create(db, now=10.0)
    assert stop(db, "gaid", now=11.0) == created                # never published: nothing to stop
    v1 = publish(db, "gaid", now=20.0)
    assert get_flow(db, "gaid")["status"] == "live"

    stopped = stop(db, "gaid", now=30.0)
    assert (stopped["status"], stopped["active_version"], stopped["updated_at"]) == ("stopped", None, 30.0)
    assert stopped["draft"] == created["draft"]
    assert stop(db, "gaid", now=40.0) == stopped == get_flow(db, "gaid")
    assert versions(db, "gaid") == [v1]

    assert publish(db, "gaid", now=50.0)["version"] == 2
    assert (get_flow(db, "gaid")["status"], get_flow(db, "gaid")["active_version"]) == ("live", 2)

    expect_error(stop, db, "absent", now=1.0, code="not_found")
    expect_error(stop, db, "bad id", now=1.0, code="invalid_flow")
    delete_flow(db, "gaid", now=60.0)
    expect_error(stop, db, "gaid", now=70.0, code="not_found")


def test_a_flow_stopped_by_an_older_panel_is_still_stopped(db):
    doc, silent = make_doc(), {**make_doc(), "triggers": []}
    create(db, doc)
    publish(db, "gaid", now=20.0)
    save_flow(db, silent, create=False, now=30.0)
    publish(db, "gaid", now=30.0)
    assert get_flow(db, "gaid")["status"] == "live"             # the triggers were removed on purpose
    save_flow(db, doc, create=False, now=30.0)
    assert get_flow(db, "gaid")["status"] == list_flows(db, limit=5, offset=0)[0]["status"] == "stopped"
    assert stop(db, "gaid", now=40.0)["active_version"] is None
    publish(db, "gaid", now=50.0)
    assert get_flow(db, "gaid")["status"] == "live"

    # A flow that only other flows start never had triggers: adding one to its draft does not stop it.
    create(db, {**silent, "id": "child"})
    publish(db, "child", now=20.0)
    save_flow(db, {**doc, "id": "child"}, create=False, now=30.0)
    assert get_flow(db, "child")["status"] == "live"


def test_stop_starts_nobody_new_and_lets_people_inside_finish(env):
    publish_spec(env, graph_spec({
        "first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, {"type": "buttons", "buttons": [
            {"id": "b", "type": "postback", "title": "Get", "next": "wait"}]}]},
        "wait": {"type": "delay", "seconds": 60, "next": "last"},
        "last": {"type": "message", "blocks": [{"type": "text", "text": "Here"}]}}))
    caller = graph_spec({"first": {"type": "action", "next": "end", "actions": [{"type": "start_flow", "flow_id": "flow"}]}},
                        flow_id="caller", word="call")
    publish_spec(env, caller)
    say(env, "go", "m1")
    stop(env.store, "flow", now=env.clock())

    say(env, "go", "m2", user="7002")
    say(env, "call", "m3", user="7003")                         # another flow cannot start it either
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs WHERE flow_id='flow'")["n"] == 1
    assert run_row(env, "caller")["state"] == "done"

    payload = sent(env)[0]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock() * 1000)))
    env.run_for(90)
    assert sent(env)[-1] == {"text": "Here"} and run_row(env)["state"] == "done"

    publish(env.store, "flow", now=env.clock())
    say(env, "go", "m4", user="7002")
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs WHERE flow_id='flow'")["n"] == 2


def test_publish_refuses_actions_that_lead_nowhere(db):
    """A deleted sequence or flow is reported on its step; the draft itself is still stored."""
    def add_sequence():
        save_sequence(db, {"key": "news", "name": "News", "active": False, "steps": [
            {"delay_s": 60, "message": {"text": "Hello"}}]}, create=True)

    doc = make_doc()
    doc["nodes"]["greet"]["next"] = "do_it"
    doc["nodes"]["do_it"] = {"type": "action", "next": "end", "actions": [
        {"type": "add_tag", "tag": "lead"}, {"type": "subscribe_sequence", "sequence": "news"},
        {"type": "unsubscribe_sequence", "sequence": "news"}, {"type": "start_flow", "flow_id": "other"},
        {"type": "start_flow", "flow_id": "gaid"}]}
    gone = [{"path": f"/nodes/do_it/actions/{index}/{key}", "message": f"this {what} does not exist"}
            for index, key, what in ((1, "sequence", "sequence"), (2, "sequence", "sequence"), (3, "flow_id", "flow"))]
    assert create(db, doc)["issues"] == [{**issue, "blocking": True} for issue in gone]
    assert list_flows(db, limit=10, offset=0)[0]["issues"] == get_flow(db, "gaid")["issues"]
    assert expect_error(publish, db, "gaid", now=110.0, code="invalid_flow").details == gone
    assert versions(db, "gaid") == []

    add_sequence()                                          # a sequence on pause and an unpublished flow are fine
    create(db, make_doc(flow_id="other"))
    assert get_flow(db, "gaid")["issues"] == []
    publish(db, "gaid", now=120.0)

    stop(db, "gaid", now=130.0)
    assert delete_sequence(db, "news", stop=False, now=131.0)
    delete_flow(db, "other", now=132.0)
    assert expect_error(publish, db, "gaid", now=140.0, code="invalid_flow").details == gone

    doc["nodes"]["greet"]["blocks"][0]["text"] = ""         # together with everything else that is wrong
    save_flow(db, doc, create=False, now=150.0)
    details = expect_error(publish, db, "gaid", now=160.0, code="invalid_flow").details
    assert details[1:] == gone and details[0]["path"].startswith("/nodes/greet")


def test_publish_creates_the_tags_the_flow_puts_on_people(db):
    save_tag(db, "known", "Known people", create=True)
    doc = make_doc()
    doc["nodes"]["mark"] = {"type": "action", "actions": [{"type": "add_tag", "tag": "known"},
                                                          {"type": "add_tag", "tag": "new-one"}], "next": "end"}
    doc["nodes"]["start"]["next"] = "mark"
    create(db, doc, now=1.0)
    assert [tag["key"] for tag in list_tags(db)] == ["known"]       # a draft creates nothing
    publish(db, doc["id"], now=2.0)
    publish(db, doc["id"], now=3.0)
    assert list_tags(db) == [{"key": "known", "name": "Known people"}, {"key": "new-one", "name": "new-one"}]


def test_the_save_of_an_agent_is_checked_and_marked_in_one_transaction(db):
    created = save_flow(db, {**make_doc(), "variables": {}}, create=True, now=1, agent="bot")
    assert created["agent"] == {"name": "bot", "at": 1.0}
    changed = {**make_doc(text="new"), "variables": {}}
    for revision in (None, "0" * 32):
        expect_error(save_flow, db, changed, create=False, now=2, revision=revision, agent="bot", code="conflict")
    expect_error(save_flow, db, {**make_doc(flow_id="other"), "variables": {}}, create=False, now=2, agent="bot",
                 code="not_found")
    save_flow(db, make_doc(), create=False, now=2)          # a variable that nothing reads is hidden from agents
    revision = get_flow(db, "gaid")["revision"]
    expect_error(save_flow, db, changed, create=False, now=3, revision=revision, agent="bot", code="person_only")
    assert get_flow(db, "gaid")["revision"] == revision
    expect_error(publish, db, "gaid", now=3, unseen_ok=False, code="review_required")
    expect_error(publish, db, "gaid", now=3, revision=created["revision"], code="conflict")
    assert versions(db, "gaid") == []
    publish(db, "gaid", now=3)                              # the admin socket publishes without looking
    assert get_flow(db, "gaid")["agent"] is None


# --------------------------------------------------------------------------- what publishing refuses and accepts


def checked(db):
    return flow_review.check(db, "gaid", lambda doc: doc, lang="en", ready=None)


@pytest.mark.parametrize("chosen", [{"flow_id": ""}, {}])
def test_a_flow_to_start_that_is_not_chosen_is_a_gap(db, chosen):
    doc = make_doc()
    doc["nodes"]["start"]["next"] = "do_it"
    doc["nodes"]["do_it"] = {"type": "action", "next": "greet", "actions": [{"type": "start_flow", **chosen}]}
    gap = {"path": "/nodes/do_it/actions/0/flow_id", "message": "flow id required"}
    created = create(db, doc)
    assert created["issues"] == [{**gap, "blocking": True}]
    assert created["draft"]["nodes"]["do_it"]["actions"] == [{"type": "start_flow", "flow_id": ""}]
    assert checked(db) == [{"level": "error", "rule": "unfinished", "text": f"{gap['path']}: {gap['message']}"}]
    assert expect_error(publish, db, "gaid", now=110.0, code="invalid_flow").details == [gap]


@pytest.mark.parametrize("more", [{}, {"match": None}])
def test_a_ref_link_without_a_match_is_saved_checked_and_published(db, more):
    doc = make_doc()
    doc["triggers"] = [{"id": "link", "type": "ref_link", **more}]
    assert create(db, doc)["issues"] == []
    assert [item for item in checked(db) if item["rule"] == "unfinished"] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1


def test_a_stored_draft_without_triggers_is_published(db):
    create(db)
    with db.tx() as c:
        c.execute("UPDATE flow_defs SET draft=json_remove(draft, '$.triggers')")
    assert publish(db, "gaid", now=110.0)["spec"]["triggers"] == []


def test_the_refusal_names_every_blocking_issue_of_the_draft_once(db):
    """The parser alone stops at the blank text: it names neither the first reply nor the flow which is not there."""
    doc = make_doc(text="")
    del doc["nodes"]["greet"]["blocks"][1]
    doc["nodes"]["greet"]["next"] = "do_it"
    doc["nodes"]["do_it"] = {"type": "action", "next": "end", "actions": [{"type": "start_flow", "flow_id": "other"}]}
    issues = [{"path": i["path"], "message": i["message"]} for i in create(db, doc)["issues"]]
    assert [issue["path"] for issue in issues] == [
        "/nodes/greet/blocks/0/text", "/nodes/greet/blocks", "/nodes/do_it/actions/0/flow_id"]
    assert expect_error(publish, db, "gaid", now=110.0, code="invalid_flow").details == issues
    assert versions(db, "gaid") == []


def test_reserved_ids_are_the_static_routes_under_flows():
    rest = [route.path.removeprefix("/api/v1/flows/") for route in cli._control_routes(object())
            if route.path.startswith("/api/v1/flows/")]
    assert RESERVED_IDS == {part for part in rest if "/" not in part and "{" not in part}


@pytest.mark.parametrize("flow_id", sorted(RESERVED_IDS))
def test_a_reserved_id_is_refused_only_when_a_flow_is_created(db, flow_id):
    err = expect_error(save_flow, db, make_doc(flow_id=flow_id), create=True, now=1.0, code="invalid_flow")
    assert "choose another id" in err.message
    create(db)
    db.q("UPDATE flow_defs SET id = ?, draft = json_set(draft, '$.id', ?)", (flow_id, flow_id))     # made earlier
    assert save_flow(db, make_doc(flow_id=flow_id, name="Kept"), create=False, now=2.0)["name"] == "Kept"


# --------------------------------------------------------------------------- tags and fields the registry refuses


def with_step(node, *, flow_id="gaid"):
    doc = make_doc(flow_id=flow_id)
    doc["nodes"]["start"]["next"] = "step"
    doc["nodes"]["step"] = {**node, "next": "greet"}
    return doc


def acting(*actions):
    return with_step({"type": "action", "actions": list(actions)})


def asking(save_to, fmt="text"):
    doc = make_doc()
    doc["nodes"]["greet"]["blocks"][1]["buttons"][0]["next"] = "step"       # a question is not a first reply
    doc["nodes"]["step"] = {"type": "question", "text": "?", "save_to": save_to, "format": fmt, "next": "end"}
    return doc


def writing(field, value):
    return acting({"type": "set_field", "field": field, "value": value})


def define_fields(db):
    for key, kind, options in (("age", "number", None), ("note", "text", None), ("vip", "bool", None),
                               ("born", "date", None), ("plan", "enum", ["basic", "pro"])):
        save_field(db, key, key, kind, options, create=True)


BAD_KEY = "a tag key is at most 40 latin letters, digits, '_' and '-', the first one a letter or digit"
NO_FIELD = "this field does not exist"


@pytest.mark.parametrize("doc, path, message", [
    (acting({"type": "add_tag", "tag": "VIP client"}), "/nodes/step/actions/0/tag", BAD_KEY),
    (acting({"type": "remove_tag", "tag": "{{field.note}}"}), "/nodes/step/actions/0/tag", BAD_KEY),
    (writing("age", "22"), "/nodes/step/actions/0/value", "number value must be a finite int or float"),
    (writing("age", True), "/nodes/step/actions/0/value", "number value must be a finite int or float"),
    (writing("note", None), "/nodes/step/actions/0/value", "value cannot be null; unset the field instead"),
    (writing("vip", "yes"), "/nodes/step/actions/0/value", "bool value must be a boolean"),
    (writing("born", "2026-02-30"), "/nodes/step/actions/0/value", "date value is not a valid calendar date"),
    (writing("plan", "gold"), "/nodes/step/actions/0/value", "enum value must match a configured option"),
    (writing("missing", "x"), "/nodes/step/actions/0/field", NO_FIELD),
    (writing("missing", "{{message.text}}"), "/nodes/step/actions/0/field", NO_FIELD),
    (writing("", "x"), "/nodes/step/actions/0/field", NO_FIELD),
    (asking("field.missing"), "/nodes/step/save_to", NO_FIELD),
])
def test_publish_refuses_what_the_registry_would_refuse_at_run_time(db, doc, path, message):
    define_fields(db)
    issue = {"path": path, "message": message}
    assert create(db, doc)["issues"] == [{**issue, "blocking": True}]
    assert checked(db) == [{"level": "error", "rule": "unfinished", "text": f"{path}: {message}"}]
    assert expect_error(publish, db, "gaid", now=110.0, code="invalid_flow").details == [issue]
    assert versions(db, "gaid") == []
    assert list_tags(db) == []


@pytest.mark.parametrize("doc", [
    acting({"type": "add_tag", "tag": "VIP_client-2"}, {"type": "remove_tag", "tag": "old"}),
    writing("age", 22), writing("age", 2.5), writing("note", "22"), writing("vip", False),
    writing("born", "2026-02-28"), writing("plan", "pro"),
    writing("note", "{{field.note}}"),                    # a text field keeps the braces as they are
    acting({"type": "unset_field", "field": "age"}),
    asking("field.age", "number"), asking("field.note"), asking("contact.email", "email"),
])
def test_publish_accepts_what_fits_the_registry(db, doc):
    define_fields(db)
    assert create(db, doc)["issues"] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1


def test_a_field_defined_or_deleted_later_changes_what_publishing_says(db):
    create(db, writing("age", 22))
    assert [i["message"] for i in get_flow(db, "gaid")["issues"]] == [NO_FIELD]
    save_field(db, "age", "Age", "number", create=True)
    assert list_flows(db, limit=10, offset=0)[0]["issues"] == []
    publish(db, "gaid", now=110.0)
    delete_field(db, "age")
    expect_error(publish, db, "gaid", now=120.0, code="invalid_flow")
    assert len(versions(db, "gaid")) == 1


def requesting(response_map):
    return acting({"type": "http_request", "method": "GET", "url": "https://api.example/x",
                   "response_map": response_map})


NO_FIT = "the answers of this question do not fit the type of this field"


def blocked(db, doc, path, message):
    define_fields(db)
    save_field(db, "size", "size", "enum", ["1", "2"], create=True)
    issue = {"path": path, "message": message}
    assert create(db, doc)["issues"] == [{**issue, "blocking": True}]
    assert expect_error(publish, db, "gaid", now=110.0, code="invalid_flow").details == [issue]
    assert versions(db, "gaid") == []


def accepted(db, doc):
    define_fields(db)
    save_field(db, "size", "size", "enum", ["1", "2"], create=True)
    assert create(db, doc)["issues"] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1


@pytest.mark.parametrize("field, value, message", [
    ("age", "{{field.note}}", "number value must be a finite int or float"),
    ("plan", "{{ field.note }}", "enum value must match a configured option"),
    ("born", "since {{now}}", "date value must be YYYY-MM-DD"),
])
def test_a_template_as_a_value_is_checked_as_the_literal_which_the_run_writes(db, field, value, message):
    blocked(db, writing(field, value), "/nodes/step/actions/0/value", message)


@pytest.mark.parametrize("key", ["missing", ""])
def test_clearing_a_field_which_does_not_exist_is_refused_once(db, key):
    blocked(db, acting({"type": "unset_field", "field": key}), "/nodes/step/actions/0/field", NO_FIELD)


@pytest.mark.parametrize("key, escaped", [("missing", "missing"), ("", ""), ("a/b~c", "a~1b~0c")])
def test_a_response_mapped_to_a_field_which_does_not_exist_is_refused(db, key, escaped):
    blocked(db, requesting({"note": ["name"], key: ["name"]}),
            f"/nodes/step/actions/0/response_map/{escaped}", NO_FIELD)


@pytest.mark.parametrize("response_map", [{}, {"note": ["name"], "age": ["years"]}])
def test_a_response_mapped_to_existing_fields_publishes(db, response_map):
    accepted(db, requesting(response_map))


@pytest.mark.parametrize("key, fmt", [
    ("age", "text"), ("age", "email"), ("age", "phone"),
    ("vip", "text"), ("vip", "email"), ("vip", "phone"), ("vip", "number"),
    ("born", "email"), ("born", "phone"), ("born", "number"),
    ("plan", "email"), ("plan", "phone"), ("plan", "number"),
    ("size", "email"), ("size", "phone"),
])
def test_a_question_whose_answers_its_field_never_takes_is_refused(db, key, fmt):
    blocked(db, asking(f"field.{key}", fmt), "/nodes/step/save_to", NO_FIT)


@pytest.mark.parametrize("key, fmt", [
    ("age", "number"), ("note", "text"), ("note", "email"), ("note", "phone"), ("note", "number"),
    ("born", "text"), ("plan", "text"), ("size", "text"), ("size", "number"),
])
def test_a_question_whose_answers_can_fit_its_field_publishes(db, key, fmt):
    accepted(db, asking(f"field.{key}", fmt))


@pytest.mark.parametrize("more", [{}, {"match": None}])
def test_a_link_trigger_stored_by_an_earlier_build_does_not_look_changed(db, more):
    doc = make_doc()
    doc["triggers"] = [{"id": "link", "type": "ref_link", **more}]
    created = create(db, doc)
    assert created["draft"]["triggers"] == [{"id": "link", "type": "ref_link", "match": {}}]
    publish(db, "gaid", now=110.0)
    old = json.dumps(parse_spec(doc) | {"triggers": doc["triggers"]}, ensure_ascii=False, indent=2) + "\n"
    db.q("UPDATE flow_defs SET draft = ?, agent_name = 'bot', agent_at = 1", (old,))
    db.q("UPDATE flow_versions SET spec = ?", (old,))
    assert flow_review.review(db, "gaid", lambda found: found)["same"] is True
    # A repeated request with a revision of long ago is harmless, and the live content needs nobody's look.
    saved = save_flow(db, doc, create=False, now=120.0, revision="0" * 32)
    assert saved["agent"] is None


def with_reply(reply, *, greeting="Hi", triggers=("comment_keyword",), **greet):
    """A greeting with one button, and a reply under the comment which goes out at once."""
    doc = make_doc(text=greeting)
    doc["triggers"] = [{"id": f"t{n}", "type": kind, "match": {"whole_word": ["guide"]}}
                       for n, kind in enumerate(triggers)]
    doc["nodes"]["greet"].update(next="reply", **greet)
    doc["nodes"]["reply"] = {"type": "message", "delivery": "comment_reply", "next": "end",
                             "blocks": [{"type": "text", "text": reply}]}
    return doc


def public_only(*, triggers, **reply):
    doc = make_doc()
    doc["triggers"] = [{"id": f"t{n}", "type": kind, "match": {"whole_word": ["guide"]}}
                       for n, kind in enumerate(triggers)]
    doc["nodes"]["greet"] = {"type": "message", "delivery": "comment_reply", "next": "end",
                             "blocks": [{"type": "text", "text": "Sent"}], **reply}
    return doc


def variants(doc, node, *texts):
    doc["nodes"][node]["blocks"][0]["variants"] = list(texts)
    return doc


LINK = "See https://shop.example"


def some_run_fails(doc):
    """The variant of a text depends on the seed of the run."""
    inputs = {"event": {"type": "comment", "text": "guide"}, "contact": {"username": "maya.bakes"}}
    return any(simulate(doc, {**inputs, "seed": seed})["state"] == "failed" for seed in range(20))


def refused(db, doc, node):
    """Draft issues, /check and publication name the same one problem; the draft itself is saved."""
    issues = [issue for issue in create(db, doc)["issues"] if issue["blocking"]]
    assert [issue["path"] for issue in issues] == [f"/nodes/{node}/blocks"]
    assert checked(db) == [{"level": "error", "rule": "unfinished",
                            "text": f"{issues[0]['path']}: {issues[0]['message']}"}]
    err = expect_error(publish, db, "gaid", now=110.0, code="invalid_flow")
    assert err.details == [{"path": issues[0]["path"], "message": issues[0]["message"]}]
    assert versions(db, "gaid") == []
    return issues[0]["message"]


@pytest.mark.parametrize("doc, node", [
    (make_doc(text=LINK), "greet"),
    (variants(make_doc(), "greet", "Hi", "Go to shop.example"), "greet"),
    (with_reply(LINK), "reply"),
    (variants(with_reply("Sent"), "reply", "Look: www.shop.example"), "reply"),
    (public_only(triggers=["comment_keyword"], blocks=[{"type": "text", "text": LINK}]), "greet"),
    (make_doc(text="{{contact.username}} https://shop.example/{{trigger.media_id}}"), "greet"),
])
def test_a_link_where_instagram_takes_none_is_a_blocking_issue(db, doc, node):
    assert "link" in refused(db, doc, node)
    assert some_run_fails(doc)


def link_after_the_tap():
    doc = make_doc()
    doc["nodes"]["greet"]["blocks"][1]["buttons"][0]["next"] = "material"
    doc["nodes"]["material"] = {"type": "message", "next": "end", "blocks": [{"type": "text", "text": LINK}]}
    return doc


@pytest.mark.parametrize("doc", [
    make_doc(text="Hi @studio.ai and {{contact.username}}"),
    with_reply("Sent to @maya.bakes, {{ contact.username }}"),
    link_after_the_tap(),
    make_doc(text=LINK) | {"triggers": [{"id": "dm", "type": "dm_keyword", "match": {"whole_word": ["guide"]}}]},
    with_reply(LINK, triggers=["live_comment"]),          # a live video has no replies under it
])
def test_a_link_which_can_be_sent_is_no_issue(db, doc):
    assert create(db, doc)["issues"] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1


@pytest.mark.parametrize("doc", [
    public_only(triggers=["dm_keyword"]),
    public_only(triggers=["comment_keyword", "dm_keyword"]),
    public_only(triggers=["comment_keyword", "story_reply"]),
    public_only(triggers=["welcome"], when={"source": "dm"}),
])
def test_a_reply_under_a_comment_in_a_run_without_a_comment_is_a_blocking_issue(db, doc):
    assert "needs a comment" in refused(db, doc, "greet")


def test_the_run_of_a_direct_message_has_nothing_to_reply_under(env):
    """What the issue above prevents, with a version published before it."""
    publish_spec(env, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Sent"}]}}))
    env.store.q("UPDATE flow_versions SET spec = json_set(spec, '$.nodes.first.delivery', 'comment_reply')")
    say(env, "go", "m1")
    assert sent(env) == [] and run_row(env)["state"] == "failed"


def guarded_by_the_post():
    doc = public_only(triggers=["comment_keyword", "dm_keyword"])
    doc["nodes"]["start"]["next"] = "from"
    doc["nodes"]["from"] = {"type": "condition", "else": "end",
                            "branches": [{"when": {"field": "trigger.media_id", "op": "is_true"}, "next": "greet"}]}
    return doc


def asks_the_post(op, value=None, *, then="greet", otherwise="end", triggers=("comment_keyword", "dm_keyword")):
    doc = public_only(triggers=list(triggers))
    doc["nodes"]["start"]["next"] = "from"
    when = {"field": "trigger.media_id", "op": op, **({} if value is None else {"value": value})}
    doc["nodes"]["from"] = {"type": "condition", "else": otherwise, "branches": [{"when": when, "next": then}]}
    return doc


def second_branch(doc, field, op, value, then):
    doc["nodes"]["from"]["branches"].append({"when": {"field": field, "op": op, "value": value}, "next": then})
    return doc


def dm_run_replies_in_public(doc):
    """The send which has nothing to reply under: the simulator shows it, the engine fails on it."""
    sent = simulate(doc, {"event": {"type": "dm", "text": "guide"}})["messages"]
    return [message["delivery"] for message in sent] == ["comment_reply"]


@pytest.mark.parametrize("doc", [
    asks_the_post("eq", "123", then="end", otherwise="greet"),
    asks_the_post("eq", "123", then="end", otherwise="greet", triggers=["dm_keyword"]),
    asks_the_post("neq", "123"),
    asks_the_post("not_in", ["123"]),
    asks_the_post("exists"),                              # a run without a post has an empty one, which exists
    asks_the_post("eq", ""),
    second_branch(asks_the_post("eq", "123", then="end"), "trigger.media_id", "neq", "5", "greet"),
    second_branch(asks_the_post("eq", "123", then="end"), "message.text", "eq", "guide", "greet"),
])
def test_a_condition_on_the_post_is_decided_for_a_run_which_has_none(db, doc):
    assert "needs a comment" in refused(db, doc, "greet")
    assert dm_run_replies_in_public(doc)


@pytest.mark.parametrize("doc", [
    asks_the_post("eq", "123"),
    asks_the_post("in", ["123"]),
    asks_the_post("neq", "123", then="end", otherwise="greet"),       # "else" is not reached past a true branch
    asks_the_post("exists", then="end", otherwise="greet"),
    second_branch(asks_the_post("neq", "123", then="end"), "message.text", "eq", "guide", "greet"),
    asks_the_post("eq", "123", then="end", otherwise="greet", triggers=["story_reply"]),      # a story has an id,
    asks_the_post("eq", "123", then="end", otherwise="greet", triggers=["story_mention"]),    # or may have one
])
def test_a_condition_on_the_post_which_keeps_such_a_run_away_is_no_issue(db, doc):
    assert create(db, doc)["issues"] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1


@pytest.mark.parametrize("doc", [
    public_only(triggers=["comment_keyword", "dm_keyword"], when={"source": "comment"}),
    public_only(triggers=["comment_keyword"]),
    public_only(triggers=[]),                             # nobody knows who will start it
    public_only(triggers=["dm_keyword"], when={"source": "comment"}),
    with_reply("Sent"),
    with_reply("Sent", triggers=["comment_keyword", "dm_keyword"]),   # a DM waits for the tap and never goes there
    with_reply("Sent", triggers=["dm_keyword"]),
    guarded_by_the_post(),
])
def test_a_reply_under_a_comment_which_has_its_comment_is_published(db, doc):
    assert [issue for issue in create(db, doc)["issues"] if issue["blocking"]] == []
    assert publish(db, "gaid", now=110.0)["version"] == 1
