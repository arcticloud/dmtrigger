"""What the list of flow runs and a single run return."""
from __future__ import annotations

import json

import pytest

from dmtrigger.api import APIError, Request
from dmtrigger.api_runs import run_routes
from dmtrigger.store import Store
from test_flow_run_start import CONTACT, add_contact, call_start, make_event, make_spec, seed_flow

OTHER = "2002"


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "runs.db")
    yield db
    db.close()


def call(store, path="/api/v1/runs", params=None, **query):
    handler = next(route.handler for route in run_routes() if route.path == path)
    return json.loads(handler(Request(store, lambda: None, 500.0, params or {}, query, {}, b"")).body)["data"]


def test_runs_carry_times_and_the_current_flow_name(store):
    for contact_id in (CONTACT, OTHER):
        add_contact(store, contact_id)
    for flow_id in ("one", "two"):
        seed_flow(store, flow_id, versions=((1, make_spec(flow_id)),))
    for index, (flow_id, contact_id) in enumerate((("one", CONTACT), ("two", CONTACT), ("one", OTHER))):
        assert call_start(store, make_event(f"comment:{index}", contact_id=contact_id),
                          flow_id=flow_id, contact_id=contact_id, now=100.0 + index)
    store.q("UPDATE flow_defs SET name = 'Renamed', deleted_at = 200 WHERE id = 'one'")
    store.q("UPDATE flow_runs SET updated_at = 150 WHERE id = 1")

    runs = call(store)
    assert [(run["id"], run["flow_name"], run["created_at"]) for run in runs] == [
        (3, "Renamed", 102.0), (2, "Flow", 101.0), (1, "Renamed", 100.0)]
    assert [run["id"] for run in call(store, contact_id=CONTACT)] == [2, 1]
    assert [run["id"] for run in call(store, contact_id=CONTACT, flow_id="one")] == [1]
    one = call(store, "/api/v1/runs/{run_id}", {"run_id": "1"})
    assert one == runs[-1]
    assert (one["created_at"], one["updated_at"]) == (100.0, 150.0)


def test_a_wrong_contact_filter_is_refused(store):
    with pytest.raises(APIError) as caught:
        call(store, contact_id="not an id")
    assert caught.value.status == 400
