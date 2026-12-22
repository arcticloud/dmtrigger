from __future__ import annotations

import json

import pytest

from dmtrigger.broadcasts import (
    BroadcastError,
    get_broadcast,
    list_broadcasts,
    save_broadcast,
    validate_broadcast,
)
from dmtrigger.store import Store

MAX_ID = (1 << 63) - 1
NO_STATS = {"recipients": 0, "delivered": 0, "failed": 0, "unconfirmed": 0, "pending": 0}
PUBLIC_KEYS = {
    "id",
    "name",
    "status",
    "spec",
    "scheduled_at",
    "started_at",
    "finished_at",
    "stats",
    "reason",
}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "broadcasts.db")
    yield s
    s.close()


def err_code(fn, *args, **kwargs) -> str:
    with pytest.raises(BroadcastError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert isinstance(ei.value.message, str)
    assert isinstance(ei.value.details, list)
    return ei.value.code


def base_spec(**extra):
    spec = {"name": "Весна", "message": {"text": "Привет"}}
    spec.update(extra)
    return spec


# ---------------------------------------------------------------- validation


def test_validate_normalizes_and_preserves_optional_fields():
    raw = {
        "name": " Весна ",
        "message": {
            "text": "Привет, {name}",
            "buttons": [{"title": "Сайт", "url": "https://example.com/a?b=1"}],
        },
        "segment": "vip_clients",
        "filters": {
            "tags": ["beta", "beta", "vip"],
            "optin": "in",
            "fields": {"tier": "gold", "score": 2},
            "q": "аня",
        },
    }
    out = validate_broadcast(raw)
    assert out == {
        "name": " Весна ",
        "message": {
            "text": "Привет, {name}",
            "buttons": [{"title": "Сайт", "url": "https://example.com/a?b=1"}],
        },
        "segment": "vip_clients",
        "filters": {
            "tags": ["beta", "vip"],
            "optin": "in",
            "fields": {"tier": "gold", "score": 2},
            "q": "аня",
        },
    }
    assert out is not raw and out["message"] is not raw["message"]
    assert set(out) == {"name", "message", "segment", "filters"}


def test_validate_optional_defaults_and_null_segment():
    assert validate_broadcast(base_spec()) == {
        "name": "Весна",
        "message": {"text": "Привет"},
    }
    assert validate_broadcast(base_spec(segment=None)) == {
        "name": "Весна",
        "message": {"text": "Привет"},
        "segment": None,
    }
    assert validate_broadcast(base_spec(filters={}))["filters"] == {}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "x",
        {},
        {"name": "А"},
        {"message": {"text": "x"}},
        {"name": "А", "message": {"text": "x"}, "extra": 1},
        {"name": "", "message": {"text": "x"}},
        {"name": "   ", "message": {"text": "x"}},
        {"name": "я" * 121, "message": {"text": "x"}},
        {"name": 5, "message": {"text": "x"}},
        {"name": "А", "message": {"text": "x", "extra": 1}},
        {"name": "А", "message": {"text": " "}},
        {"name": "А", "message": {"text": "я" * 1001}},
        {"name": "А", "message": {"text": "x"}, "segment": 5},
        {"name": "А", "message": {"text": "x"}, "segment": ""},
        {"name": "А", "message": {"text": "x"}, "segment": "bad key"},
        {"name": "А", "message": {"text": "x"}, "filters": {"unknown": 1}},
        {"name": "А", "message": {"text": "x"}, "filters": {"optin": "maybe"}},
        {"name": "А", "message": {"text": "x"}, "filters": []},
    ],
)
def test_validate_rejects_invalid_inputs(raw):
    with pytest.raises(BroadcastError) as ei:
        validate_broadcast(raw)
    assert ei.value.code == "invalid_broadcast"
    assert ei.value.details and all({"path", "message"} == set(d) for d in ei.value.details)


def test_validate_collects_multiple_field_errors_with_paths():
    with pytest.raises(BroadcastError) as ei:
        validate_broadcast(
            {
                "name": " ",
                "message": {"text": "x"},
                "segment": "bad key",
                "filters": {"tags": [1]},
                "extra": True,
            }
        )
    paths = {d["path"] for d in ei.value.details}
    assert {"/name", "/segment", "/filters", "/extra"} <= paths


# ---------------------------------------------------------------- persistence


def test_save_creates_draft_with_canonical_storage_and_public_shape(store):
    raw = base_spec(
        segment=None,
        filters={"tags": ["beta", "beta"], "fields": {"tier": "gold"}},
        message={"text": "Привет, {name}"},
    )
    created = save_broadcast(store, raw, now=123.5)
    assert set(created) == PUBLIC_KEYS
    assert created == {
        "id": 1,
        "name": "Весна",
        "status": "draft",
        "spec": {
            "name": "Весна",
            "message": {"text": "Привет, {name}"},
            "segment": None,
            "filters": {"tags": ["beta"], "fields": {"tier": "gold"}},
        },
        "scheduled_at": None,
        "started_at": None,
        "finished_at": None,
        "stats": NO_STATS,
        "reason": None,
    }
    assert validate_broadcast(raw) == created["spec"]

    row = store.q1(
        "SELECT id, name, spec, status, scheduled_at, started_at, finished_at, created_at "
        "FROM broadcasts WHERE id = 1"
    )
    assert row[0:2] == (1, "Весна")
    assert row[3:7] == ("draft", None, None, None)
    assert row[7] == 123.5
    assert row[2] == (
        '{"filters":{"fields":{"tier":"gold"},"tags":["beta"]},'
        '"message":{"text":"Привет, {name}"},"name":"Весна","segment":null}'
    )
    assert json.loads(row[2]) == created["spec"]
    assert get_broadcast(store, 1) == created


def test_get_returns_fresh_copy_and_omits_private_columns(store):
    created = save_broadcast(store, base_spec(), now=1.0)
    created["spec"]["name"] = "changed by caller"
    fetched = get_broadcast(store, 1)
    assert fetched["spec"]["name"] == "Весна"
    assert set(fetched) == PUBLIC_KEYS
    fetched["spec"]["message"]["text"] = "local mutation"
    assert get_broadcast(store, 1)["spec"]["message"]["text"] == "Привет"


def test_replace_draft_updates_full_body_and_keeps_identity(store):
    created = save_broadcast(
        store, base_spec(segment="old", filters={"tags": ["a"]}), now=10.0
    )
    updated = save_broadcast(
        store,
        {
            "name": "Лето",
            "message": {"text": "Новое", "buttons": [{"title": "Ок", "url": "https://e.co"}]},
        },
        broadcast_id=1,
        now=20.0,
    )
    assert updated["id"] == 1
    assert updated["name"] == "Лето"
    assert updated["status"] == "draft"
    assert updated["spec"] == {
        "name": "Лето",
        "message": {"text": "Новое", "buttons": [{"title": "Ок", "url": "https://e.co"}]},
    }
    # Full-body replacement drops omitted optional fields; created_at is not rewritten.
    assert "segment" not in updated["spec"] and "filters" not in updated["spec"]
    row = store.q1("SELECT name, created_at FROM broadcasts WHERE id = 1")
    assert tuple(row) == ("Лето", 10.0)
    assert get_broadcast(store, 1) == updated


@pytest.mark.parametrize("status", ["running", "done", "cancelled", "failed"])
def test_broadcast_that_started_or_ended_cannot_be_replaced(store, status):
    save_broadcast(store, base_spec(), now=1.0)
    with store.tx() as c:
        c.execute("UPDATE broadcasts SET status = ? WHERE id = 1", (status,))
    with pytest.raises(BroadcastError) as ei:
        save_broadcast(
            store, base_spec(name="Новое"), broadcast_id=1, now=2.0
        )
    assert ei.value.code == "conflict"
    row = store.q1("SELECT name, spec, status FROM broadcasts WHERE id = 1")
    assert row[0] == "Весна" and row[2] == status
    assert json.loads(row[1]) == base_spec()


def test_missing_update_does_not_create_row(store):
    with pytest.raises(BroadcastError) as ei:
        save_broadcast(store, base_spec(), broadcast_id=99, now=1.0)
    assert ei.value.code == "not_found"
    assert list_broadcasts(store) == []


def test_failed_writes_leave_existing_draft_unchanged(store):
    created = save_broadcast(store, base_spec(), now=1.0)
    for bad in (
        {"name": " ", "message": {"text": "x"}},
        {"name": "А", "message": {"text": " "}},
        base_spec(segment="bad key"),
    ):
        with pytest.raises(BroadcastError) as ei:
            save_broadcast(store, bad, broadcast_id=1, now=2.0)
        assert ei.value.code == "invalid_broadcast"
    assert get_broadcast(store, 1) == created
    before = store.q1("SELECT COUNT(*) FROM broadcasts")[0]
    with pytest.raises(BroadcastError):
        save_broadcast(store, {"name": "", "message": {"text": "x"}}, now=2.0)
    assert store.q1("SELECT COUNT(*) FROM broadcasts")[0] == before == 1


def test_now_must_be_finite_number(store):
    for bad in (True, "1", None, float("nan"), float("inf"), -float("inf")):
        with pytest.raises(BroadcastError) as ei:
            save_broadcast(store, base_spec(), now=bad)
        assert ei.value.code == "invalid_broadcast"
    assert save_broadcast(store, base_spec(), now=5)["id"] == 1


def test_list_orders_descending_and_paginates(store):
    ids = [save_broadcast(store, base_spec(name=f"B{i}"), now=float(i))["id"] for i in range(1, 5)]
    assert ids == [1, 2, 3, 4]
    assert [b["id"] for b in list_broadcasts(store)] == [4, 3, 2, 1]
    assert [b["id"] for b in list_broadcasts(store, limit=2)] == [4, 3]
    assert [b["id"] for b in list_broadcasts(store, limit=2, offset=2)] == [2, 1]
    assert list_broadcasts(store, limit=2, offset=4) == []
    assert all(set(b) == PUBLIC_KEYS and b["stats"] == NO_STATS for b in list_broadcasts(store))


def test_list_pagination_bounds(store):
    assert list_broadcasts(store, limit=1, offset=MAX_ID) == []
    for kwargs in (
        {"limit": 0},
        {"limit": 201},
        {"limit": True},
        {"limit": "10"},
        {"offset": -1},
        {"offset": MAX_ID + 1},
        {"offset": False},
        {"offset": 1.0},
    ):
        with pytest.raises(BroadcastError) as ei:
            list_broadcasts(store, **kwargs)
        assert ei.value.code == "invalid_broadcast"


def test_id_validation_bounds_and_get_missing(store):
    created = save_broadcast(store, base_spec(), now=1.0)
    assert get_broadcast(store, created["id"]) == created
    for bad in (0, -1, True, False, 1.0, "1", MAX_ID + 1, 1 << 64):
        with pytest.raises(BroadcastError) as ei:
            get_broadcast(store, bad)
        assert ei.value.code == "invalid_broadcast"
        with pytest.raises(BroadcastError) as ei2:
            save_broadcast(store, base_spec(), broadcast_id=bad, now=2.0)
        assert ei2.value.code == "invalid_broadcast"
    with pytest.raises(BroadcastError) as ei:
        get_broadcast(store, None)
    assert ei.value.code == "invalid_broadcast"
    with pytest.raises(BroadcastError) as ei:
        get_broadcast(store, 2)
    assert ei.value.code == "not_found"
    with pytest.raises(BroadcastError) as ei:
        get_broadcast(store, MAX_ID)
    assert ei.value.code == "not_found"


def test_corrupt_stored_spec_is_reported_as_conflict(store):
    save_broadcast(store, base_spec(), now=1.0)
    with store.tx() as c:
        c.execute("UPDATE broadcasts SET spec = ? WHERE id = 1", ("not json",))
    with pytest.raises(BroadcastError) as ei:
        get_broadcast(store, 1)
    assert ei.value.code == "conflict"


def test_stats_group_recipient_jobs_by_outcome(store):
    first = save_broadcast(store, base_spec(), now=1.0)["id"]
    other = save_broadcast(store, base_spec(), now=1.0)["id"]
    statuses = ("done", "done", "failed", "expired", "unconfirmed", "pending", "sending", "cancelled")
    with store.tx() as c:
        for number, status in enumerate(statuses):
            c.execute(
                "INSERT INTO jobs (kind, due_at, status, dedupe_key, created_at, updated_at) "
                "VALUES ('send_dm', 1, ?, ?, 1, 1)", (status, f"broadcast:{first}:send:{number}"))
        c.execute("INSERT INTO jobs (kind, due_at, dedupe_key, created_at, updated_at) "
                  "VALUES ('broadcast_fanout', 1, ?, 1, 1)", (f"broadcast:{first}:fanout:start",))
    expected = {"recipients": 8, "delivered": 2, "failed": 2, "unconfirmed": 1, "pending": 2}
    assert get_broadcast(store, first)["stats"] == expected
    assert {b["id"]: b["stats"] for b in list_broadcasts(store)} == {first: expected, other: NO_STATS}
