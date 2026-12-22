from __future__ import annotations

import json
import math
import sqlite3
import threading

import pytest

from dmtrigger.analytics import (
    BUTTON_CLICKED,
    MESSAGE_DELIVERED,
    MESSAGE_EXPIRED,
    MESSAGE_FAILED,
    MESSAGE_UNCONFIRMED,
    NODE_VISITED,
    RUN_FAILED,
    RUN_STARTED,
    overview,
    record,
)
from dmtrigger.contacts import ContactError
from dmtrigger.migrations import TARGET_VERSION
from dmtrigger.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "analytics.db")
    yield s
    s.close()


def bad_record(store: Store, *args, **kwargs) -> str:
    with store.tx() as c:
        with pytest.raises(ContactError) as ei:
            record(c, *args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.code, str)
    return ei.value.code


def add(store: Store, event_type: str, at: float, **kwargs) -> int | None:
    with store.tx() as c:
        return record(c, event_type, at=at, **kwargs)


def bad_overview(store: Store, since, until) -> str:
    with pytest.raises(ContactError) as ei:
        overview(store, since=since, until=until)
    assert isinstance(ei.value, ValueError)
    return ei.value.code


# --------------------------------------------------------------------------- schema and constants


def test_event_constants_and_current_migrated_events_table(store):
    assert RUN_STARTED == "run_started"
    assert NODE_VISITED == "node_visited"
    assert MESSAGE_DELIVERED == "message_delivered"
    assert MESSAGE_FAILED == "message_failed"
    assert MESSAGE_EXPIRED == "message_expired"
    assert MESSAGE_UNCONFIRMED == "message_unconfirmed"
    assert BUTTON_CLICKED == "button_clicked"
    assert RUN_FAILED == "run_failed"

    assert store.q1("SELECT value FROM meta WHERE key='schema'")[0] == TARGET_VERSION
    assert [r[1] for r in store.q("PRAGMA table_info(events)")] == [
        "id", "event_key", "at", "type", "contact_id", "flow_id",
        "node_id", "button_id", "meta", "run_group",
    ]
    row = store.q1(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND name='events_type_at'"
    )
    assert row is not None
    assert "events" in row[1]

    event_id = add(store, "custom_sse_event", 12.5, meta={"k": "v"})
    assert type(event_id) is int and event_id > 0
    row = store.q1("SELECT * FROM events WHERE id=?", (event_id,))
    assert row["event_key"] is None
    assert row["at"] == 12.5
    assert row["type"] == "custom_sse_event"
    assert row["contact_id"] is None
    assert row["flow_id"] is None
    assert row["node_id"] is None
    assert row["button_id"] is None
    assert json.loads(row["meta"]) == {"k": "v"}
    assert store.q("PRAGMA foreign_key_check") == []


# --------------------------------------------------------------------------- record transaction


def test_record_participates_in_caller_transaction_and_binds_values(store):
    tricky = "f' OR 1=1 --"
    with store.tx() as c:
        first = record(
            c,
            MESSAGE_DELIVERED,
            at=100.0,
            contact_id=tricky,
            flow_id='flow-"quoted"',
            node_id="node; DROP TABLE events;",
            button_id="btn'",
            meta={"nested": {"text": "Привет", "n": 1.5, "ok": True, "missing": None}},
            event_key="key'1",
        )
        second = record(c, NODE_VISITED, at=101.0, flow_id="f", node_id="n")
    assert type(first) is int and first > 0
    assert type(second) is int and second > first
    row = store.q1("SELECT * FROM events WHERE id=?", (first,))
    assert row["event_key"] == "key'1"
    assert row["at"] == 100.0
    assert row["type"] == MESSAGE_DELIVERED
    assert row["contact_id"] == tricky
    assert row["flow_id"] == 'flow-"quoted"'
    assert row["node_id"] == "node; DROP TABLE events;"
    assert row["button_id"] == "btn'"
    assert json.loads(row["meta"]) == {
        "nested": {"text": "Привет", "n": 1.5, "ok": True, "missing": None}
    }
    assert store.q1("SELECT COUNT(*) FROM events")[0] == 2

    # Outer rollback removes the event and frees its event_key for a later insert.
    with pytest.raises(RuntimeError):
        with store.tx() as c:
            assert record(c, RUN_STARTED, at=102.0, event_key="rolled-back") is not None
            raise RuntimeError("outer rollback")
    assert store.q1("SELECT 1 FROM events WHERE event_key='rolled-back'") is None
    assert add(store, RUN_STARTED, 102.0, event_key="rolled-back") is not None
    assert store.q1("SELECT COUNT(*) FROM events")[0] == 3


def test_record_works_on_plain_sqlite_connection_with_tuple_rows(store):
    raw = sqlite3.connect(store.path, isolation_level=None)
    try:
        raw.execute("BEGIN IMMEDIATE")
        event_id = record(raw, RUN_FAILED, at=50.0, flow_id="f", meta={"a": 1}, event_key="raw1")
        assert type(event_id) is int
        raw.execute("ROLLBACK")
        assert raw.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0

        raw.execute("BEGIN IMMEDIATE")
        event_id = record(raw, RUN_FAILED, at=50.0, flow_id="f", meta={"a": 1}, event_key="raw1")
        assert type(event_id) is int
        raw.execute("COMMIT")
    finally:
        raw.close()
    assert store.q1("SELECT COUNT(*) FROM events WHERE event_key='raw1'")[0] == 1


# --------------------------------------------------------------------------- record validation


@pytest.mark.parametrize("at", [
    float("nan"), float("inf"), float("-inf"), True, False, "10", None,
    [1], 10 ** 400,
])
def test_record_rejects_nonfinite_or_wrong_timestamp(store, at):
    assert bad_record(store, RUN_STARTED, at=at) == "invalid_contact"
    assert store.q("SELECT * FROM events") == []


@pytest.mark.parametrize("event_type", [
    "", "   ", "\t", "x" * 65, "x" * 5000, "bad\x00type", "bad\ntype",
    "bad\u202etype", "\ud800", 123, None, True, b"run_started",
])
def test_record_rejects_invalid_event_type(store, event_type):
    assert bad_record(store, event_type, at=1.0) == "invalid_contact"
    assert store.q("SELECT * FROM events") == []


def test_record_accepts_bounded_nonempty_types_including_unknown_ones(store):
    max_type = "t" * 64
    assert add(store, max_type, 1.0) is not None
    assert add(store, "произвольное_событие", 2.0) is not None
    assert store.q1("SELECT COUNT(*) FROM events")[0] == 2


@pytest.mark.parametrize("field", ["contact_id", "flow_id", "node_id", "button_id", "event_key"])
@pytest.mark.parametrize("bad", [
    123, False, ["x"], "x" * 256, "bad\x00value", "bad\nvalue", "bad\u202evalue", "\ud800",
])
def test_record_rejects_invalid_optional_strings(store, field, bad):
    assert bad_record(store, RUN_STARTED, at=1.0, **{field: bad}) == "invalid_contact"
    assert store.q("SELECT * FROM events") == []


def test_record_accepts_optional_strings_at_the_bound_and_empty_strings(store):
    event_id = add(
        store,
        NODE_VISITED,
        at=1.0,
        contact_id="",
        flow_id="f" * 255,
        node_id="n" * 255,
        button_id="b" * 255,
        event_key="k" * 255,
    )
    assert event_id is not None
    row = store.q1("SELECT * FROM events WHERE id=?", (event_id,))
    assert row["contact_id"] == ""
    assert row["flow_id"] == "f" * 255
    assert row["node_id"] == "n" * 255
    assert row["button_id"] == "b" * 255
    assert row["event_key"] == "k" * 255


def test_record_meta_defaults_and_canonical_json(store):
    first = add(store, RUN_STARTED, 1.0)
    assert first is not None
    assert store.q1("SELECT meta FROM events WHERE id=?", (first,))[0] == "{}"

    second = add(
        store,
        BUTTON_CLICKED,
        2.0,
        meta={"z": [1, 2.5, None, True, "Ё"], "a": {"b": -1, "c": (3, 4)}},
    )
    assert second is not None
    raw = store.q1("SELECT meta FROM events WHERE id=?", (second,))[0]
    assert raw == '{"a":{"b":-1,"c":[3,4]},"z":[1,2.5,null,true,"Ё"]}'
    assert json.loads(raw) == {"a": {"b": -1, "c": [3, 4]}, "z": [1, 2.5, None, True, "Ё"]}


def test_record_rejects_invalid_meta_without_storing_anything(store):
    circular: dict = {}
    circular["self"] = circular
    bad_metas = [
        [],
        ["x"],
        "string",
        1,
        True,
        (("a", 1),),
        {"a": float("nan")},
        {"a": [float("inf")]},
        {"a": {"b": float("-inf")}},
        {"a": "\ud800"},
        {"\ud800": "x"},
        {1: "x"},
        {"a": object()},
        {"a": {1, 2}},
        {"a": b"bytes"},
        circular,
    ]
    for meta in bad_metas:
        assert bad_record(store, RUN_STARTED, at=1.0, meta=meta) == "invalid_contact"
    assert store.q("SELECT * FROM events") == []


# --------------------------------------------------------------------------- dedupe and concurrency


def test_non_null_event_key_inserts_once_and_never_rewrites_original(store):
    original = add(
        store,
        MESSAGE_DELIVERED,
        10.0,
        contact_id="c1",
        flow_id="f1",
        node_id="n1",
        button_id="b1",
        meta={"version": 1},
        event_key="dedupe-key",
    )
    assert original is not None
    before = store.q1("SELECT * FROM events WHERE id=?", (original,))[:]

    duplicate = add(
        store,
        RUN_FAILED,
        99.0,
        contact_id="c2",
        flow_id="f2",
        node_id="n2",
        button_id="b2",
        meta={"version": 2},
        event_key="dedupe-key",
    )
    assert duplicate is None
    assert store.q1("SELECT * FROM events WHERE id=?", (original,))[:] == before
    assert store.q1("SELECT COUNT(*) FROM events")[0] == 1


def test_null_event_key_allows_repeated_events_and_empty_key_is_still_unique(store):
    first = add(store, RUN_STARTED, 1.0, event_key=None)
    second = add(store, RUN_STARTED, 2.0, event_key=None)
    assert first is not None and second is not None and first != second
    assert store.q1("SELECT COUNT(*) FROM events")[0] == 2

    empty_key = add(store, RUN_STARTED, 3.0, event_key="")
    assert empty_key is not None
    assert add(store, RUN_STARTED, 4.0, event_key="") is None
    assert store.q1("SELECT COUNT(*) FROM events WHERE event_key=''")[0] == 1


def test_event_key_dedupe_is_concurrency_safe_across_connections(tmp_path):
    path = tmp_path / "concurrent.db"
    stores = [Store(path), Store(path)]
    barrier = threading.Barrier(2)
    results: list[tuple[int, int | None]] = []
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            with stores[index].tx() as c:
                event_id = record(
                    c,
                    MESSAGE_DELIVERED,
                    at=100.0 + index,
                    flow_id=f"f{index}",
                    meta={"writer": index},
                    event_key="shared-key",
                )
            results.append((index, event_id))
        except BaseException as exc:  # pragma: no cover - assertion reports details
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        assert not any(thread.is_alive() for thread in threads)
        assert errors == []
        assert len(results) == 2
        winners = [(index, event_id) for index, event_id in results if event_id is not None]
        assert len(winners) == 1
        winner_index, winner_id = winners[0]
        assert type(winner_id) is int
        rows = stores[0].q("SELECT * FROM events")
        assert len(rows) == 1
        assert rows[0]["id"] == winner_id
        assert rows[0]["event_key"] == "shared-key"
        assert rows[0]["at"] == 100.0 + winner_index
        assert rows[0]["flow_id"] == f"f{winner_index}"
        assert json.loads(rows[0]["meta"]) == {"writer": winner_index}
    finally:
        for store in stores:
            store.close()


# --------------------------------------------------------------------------- overview totals and range


def test_overview_empty_shape_and_exact_keys(store):
    out = overview(store, since=0.0, until=10.0)
    assert out == {"runs": 0, "delivered": 0, "errors": 0, "clicks": 0,
                   "ctr": 0.0, "funnel": [], "opened": {}}
    assert list(out) == ["runs", "delivered", "errors", "clicks", "ctr", "funnel", "opened"]
    assert type(out["runs"]) is int
    assert type(out["delivered"]) is int
    assert type(out["errors"]) is int
    assert type(out["clicks"]) is int
    assert type(out["ctr"]) is float
    assert type(out["funnel"]) is list


@pytest.mark.parametrize(("since", "until"), [
    (10.0, 9.999),
    (1, 0),
    (float("nan"), 10.0),
    (10.0, float("nan")),
    (float("inf"), 10.0),
    (10.0, float("inf")),
    (float("-inf"), 10.0),
    (10.0, float("-inf")),
    (True, 10.0),
    (0.0, False),
    ("0", 10.0),
    (0.0, "10"),
    (None, 10.0),
    (0.0, None),
    (0.0, 10 ** 400),
])
def test_overview_rejects_reversed_or_nonfinite_bounds(store, since, until):
    assert bad_overview(store, since, until) == "invalid_contact"


def test_overview_equal_bounds_are_allowed_and_empty(store):
    assert add(store, RUN_STARTED, 5.0) is not None
    assert add(store, NODE_VISITED, 5.0, flow_id="f", node_id="n") is not None
    assert overview(store, since=5.0, until=5.0) == {
        "runs": 0, "delivered": 0, "errors": 0, "clicks": 0, "ctr": 0.0, "funnel": [], "opened": {}
    }
    assert overview(store, since=5.0, until=6.0)["runs"] == 1


def test_overview_half_open_range_boundaries_for_totals_and_funnel(store):
    before = 99.999
    start = 100.0
    end = 200.0
    after = 200.001
    add(store, RUN_STARTED, before, flow_id="f", node_id="n")
    add(store, MESSAGE_DELIVERED, before, flow_id="f", node_id="n")
    add(store, RUN_STARTED, start, flow_id="f", node_id="n")
    add(store, NODE_VISITED, start, flow_id="f", node_id="n")
    add(store, MESSAGE_DELIVERED, 150.0, flow_id="f", node_id="n")
    add(store, BUTTON_CLICKED, 199.999, flow_id="f", node_id="n")
    add(store, MESSAGE_FAILED, end, flow_id="f", node_id="n")
    add(store, RUN_FAILED, end, flow_id="f", node_id="n")
    add(store, BUTTON_CLICKED, after, flow_id="f", node_id="n")

    out = overview(store, since=start, until=end)
    assert out == {
        "runs": 1,
        "delivered": 1,
        "errors": 0,
        "clicks": 1,
        "ctr": 1.0,
        "funnel": [{
            "flow_id": "f", "node_id": "n", "visits": 1,
            "delivered": 1, "clicks": 1, "errors": 0,
        }],
        "opened": {},
    }

    # Including the exact former `until` timestamp adds its two errors.
    shifted = overview(store, since=start, until=end + 0.001)
    assert shifted["errors"] == 2
    assert shifted["funnel"][0]["errors"] == 2


def test_overview_totals_errors_ctr_and_unknown_types(store):
    for at in (1.0, 2.0, 3.0):
        add(store, RUN_STARTED, at)
    for at in (4.0, 5.0):
        add(store, MESSAGE_DELIVERED, at)
    for at in (6.0, 7.0, 8.0):
        add(store, BUTTON_CLICKED, at)
    add(store, MESSAGE_FAILED, 9.0)
    add(store, MESSAGE_EXPIRED, 10.0)
    add(store, MESSAGE_EXPIRED, 11.0)
    add(store, MESSAGE_UNCONFIRMED, 12.0)
    add(store, RUN_FAILED, 13.0)
    add(store, NODE_VISITED, 14.0)
    add(store, "custom_event", 15.0, flow_id="ignored", node_id="ignored")
    add(store, "external_sse", 16.0)
    # Outside [0, 20): none of these affect the result.
    add(store, RUN_STARTED, -1.0)
    add(store, MESSAGE_DELIVERED, 20.0)
    add(store, BUTTON_CLICKED, 20.0)

    out = overview(store, since=0.0, until=20.0)
    assert out == {
        "runs": 3,
        "delivered": 2,
        "errors": 5,
        "clicks": 3,
        "ctr": 1.5,
        "funnel": [],
        "opened": {},
    }


def test_overview_ctr_is_zero_without_delivery_and_unclamped_above_one(store):
    add(store, BUTTON_CLICKED, 1.0)
    add(store, BUTTON_CLICKED, 2.0)
    out = overview(store, since=0.0, until=5.0)
    assert out["delivered"] == 0
    assert out["clicks"] == 2
    assert out["ctr"] == 0.0
    assert type(out["ctr"]) is float

    add(store, MESSAGE_DELIVERED, 3.0)
    out = overview(store, since=0.0, until=5.0)
    assert out["clicks"] == 2
    assert out["delivered"] == 1
    assert out["ctr"] == 2.0
    assert not math.isclose(out["ctr"], 200.0)
    assert out["ctr"] > 1.0


# --------------------------------------------------------------------------- overview funnel


def test_overview_funnel_groups_by_flow_and_nullable_node_with_stable_order(store):
    # flow "b", node None: all four error types plus visits, delivery, clicks.
    for _ in range(2):
        add(store, NODE_VISITED, 10.0, flow_id="b", node_id=None)
    add(store, MESSAGE_DELIVERED, 11.0, flow_id="b", node_id=None)
    for _ in range(2):
        add(store, BUTTON_CLICKED, 12.0, flow_id="b", node_id=None)
    for event_type in (MESSAGE_FAILED, MESSAGE_EXPIRED, MESSAGE_UNCONFIRMED, RUN_FAILED):
        add(store, event_type, 13.0, flow_id="b", node_id=None)

    # flow "a", node "n2": only a counted click, no visit, still included.
    add(store, BUTTON_CLICKED, 20.0, flow_id="a", node_id="n2")

    # flow "a", node "n1": visit, delivery, error.
    add(store, NODE_VISITED, 21.0, flow_id="a", node_id="n1")
    add(store, MESSAGE_DELIVERED, 22.0, flow_id="a", node_id="n1")
    add(store, RUN_FAILED, 23.0, flow_id="a", node_id="n1")

    # flow "a", node None: all metric classes.
    add(store, NODE_VISITED, 24.0, flow_id="a", node_id=None)
    add(store, MESSAGE_DELIVERED, 25.0, flow_id="a", node_id=None)
    add(store, MESSAGE_FAILED, 26.0, flow_id="a", node_id=None)
    add(store, BUTTON_CLICKED, 27.0, flow_id="a", node_id=None)

    # Unknown type and run_started only: neither may create a funnel row.
    add(store, "custom_event", 30.0, flow_id="b", node_id="z")
    add(store, RUN_STARTED, 31.0, flow_id="b", node_id="run")

    # Null flow_id: counted in totals, but excluded from the funnel.
    add(store, NODE_VISITED, 40.0, flow_id=None, node_id="x")
    add(store, MESSAGE_DELIVERED, 41.0, flow_id=None, node_id="x")
    add(store, BUTTON_CLICKED, 42.0, flow_id=None, node_id="x")
    add(store, RUN_FAILED, 43.0, flow_id=None, node_id="x")

    # Out-of-range groups must not appear.
    add(store, NODE_VISITED, -1.0, flow_id="c", node_id="n")
    add(store, NODE_VISITED, 100.0, flow_id="c", node_id="n")

    out = overview(store, since=0.0, until=100.0)
    assert out["runs"] == 1
    assert out["delivered"] == 4
    assert out["clicks"] == 5
    assert out["errors"] == 7
    assert out["ctr"] == 1.25
    assert out["funnel"] == [
        {"flow_id": "a", "node_id": None, "visits": 1, "delivered": 1,
         "clicks": 1, "errors": 1},
        {"flow_id": "a", "node_id": "n1", "visits": 1, "delivered": 1,
         "clicks": 0, "errors": 1},
        {"flow_id": "a", "node_id": "n2", "visits": 0, "delivered": 0,
         "clicks": 1, "errors": 0},
        {"flow_id": "b", "node_id": None, "visits": 2, "delivered": 1,
         "clicks": 2, "errors": 4},
    ]
    for row in out["funnel"]:
        assert list(row) == ["flow_id", "node_id", "visits", "delivered", "clicks", "errors"]


def test_overview_never_returns_metadata_or_other_event_payloads(store):
    canary = "SECRET_CANARY_META_VALUE_7f31"
    add(
        store,
        MESSAGE_DELIVERED,
        10.0,
        contact_id="contact-sensitive",
        flow_id="flow-visible",
        node_id="node-visible",
        button_id="button-sensitive",
        meta={"token": canary, "nested": {"text": canary, "list": [canary]}},
    )
    add(
        store,
        BUTTON_CLICKED,
        11.0,
        flow_id="flow-visible",
        node_id="node-visible",
        meta={"error": canary, "raw": {"body": canary}},
    )
    add(store, RUN_FAILED, 12.0, meta={"secret": canary})

    out = overview(store, since=0.0, until=20.0)
    assert set(out) == {"runs", "delivered", "errors", "clicks", "ctr", "funnel", "opened"}
    for row in out["funnel"]:
        assert set(row) == {"flow_id", "node_id", "visits", "delivered", "clicks", "errors"}
    encoded = json.dumps(out, ensure_ascii=False)
    assert canary not in encoded
    assert "contact-sensitive" not in encoded
    assert "button-sensitive" not in encoded
    assert "meta" not in out
    assert all("meta" not in row for row in out["funnel"])
    assert out == {
        "runs": 0,
        "delivered": 1,
        "errors": 1,
        "clicks": 1,
        "ctr": 1.0,
        "funnel": [{
            "flow_id": "flow-visible", "node_id": "node-visible",
            "visits": 0, "delivered": 1, "clicks": 1, "errors": 0,
        }],
        "opened": {},
    }


def test_overview_uses_store_connection_not_public_raw_row_helpers(store, monkeypatch):
    add(store, NODE_VISITED, 1.0, flow_id="f", node_id="n")
    add(store, MESSAGE_DELIVERED, 2.0, flow_id="f", node_id="n")

    def forbidden(*args, **kwargs):
        raise AssertionError("overview must not fetch through Store.q/q1")

    monkeypatch.setattr(store, "q", forbidden)
    monkeypatch.setattr(store, "q1", forbidden)
    out = overview(store, since=0.0, until=3.0)
    assert out["delivered"] == 1
    assert out["funnel"][0]["visits"] == 1
