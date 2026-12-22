"""Time series, flow list totals and per-node flow statistics."""
from __future__ import annotations

import pytest
from test_api_flows import FLOWS_PATH, api_ok, assert_error, auth, make_doc, request, running, token

from dmtrigger import analytics
from dmtrigger.analytics import flow_stats, flow_totals, timeseries
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_observability import TIMESERIES_PATH, observability_routes
from dmtrigger.contacts import ContactError, create_contact
from dmtrigger.flow_defs import delete_flow, save_flow
from dmtrigger.store import Store

DAY = 86400
ZERO = {"runs": 0, "delivered": 0, "clicks": 0, "errors": 0}


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "stats.db")
    yield store
    store.close()


def add(db, event_type, at, **kwargs):
    with db.tx() as c:
        analytics.record(c, event_type, at=at, **kwargs)


def test_timeseries_fills_empty_buckets_and_counts_new_contacts(db):
    add(db, analytics.RUN_STARTED, 10 * DAY + 5)
    add(db, analytics.MESSAGE_DELIVERED, 10 * DAY + 6)
    add(db, analytics.NODE_VISITED, 10 * DAY + 6)
    add(db, "message_received", 10 * DAY + 6)
    add(db, analytics.BUTTON_CLICKED, 12 * DAY)
    for event_type in ("message_failed", "message_expired", "message_unconfirmed", "run_failed"):
        add(db, event_type, 12 * DAY + 1)
    add(db, analytics.RUN_STARTED, 13 * DAY)                    # the end is exclusive
    create_contact(db, "1", {}, now=10 * DAY)
    create_contact(db, "2", {}, now=12 * DAY - 1)
    create_contact(db, "3", {}, now=13 * DAY)
    assert timeseries(db, since=10 * DAY, until=13 * DAY) == [
        {"at": 10 * DAY, "runs": 1, "delivered": 1, "clicks": 0, "errors": 0, "new_contacts": 1},
        {"at": 11 * DAY, "runs": 0, "delivered": 0, "clicks": 0, "errors": 0, "new_contacts": 1},
        {"at": 12 * DAY, "runs": 0, "delivered": 0, "clicks": 1, "errors": 4, "new_contacts": 0},
    ]


def test_timeseries_buckets_follow_the_local_day_and_the_period(db):
    # 21:30 UTC is already the next day in UTC+3 and still the same day in UTC-5
    add(db, analytics.RUN_STARTED, 10 * DAY + 21.5 * 3600)
    east = timeseries(db, since=10 * DAY, until=11 * DAY, tz_offset_min=180)
    assert [(b["at"], b["runs"]) for b in east] == [(10 * DAY - 10800, 0), (11 * DAY - 10800, 1)]
    west = timeseries(db, since=10 * DAY, until=11 * DAY, tz_offset_min=-300)
    assert [(b["at"], b["runs"]) for b in west] == [(9 * DAY + 18000, 0), (10 * DAY + 18000, 1)]
    # partial first bucket: starts before the period but counts only the period
    add(db, analytics.RUN_STARTED, 10 * DAY + 100)
    hours = timeseries(db, since=10 * DAY + 200, until=10 * DAY + 3601, bucket="hour")
    assert [(b["at"], b["runs"]) for b in hours] == [(10 * DAY, 0), (10 * DAY + 3600, 0)]
    assert timeseries(db, since=5, until=5) == []


def test_timeseries_limits(db):
    assert len(timeseries(db, since=0, until=400 * 3600, bucket="hour")) == 400
    bad = (
        {"since": 0, "until": 400 * 3600 + 1, "bucket": "hour"},
        {"since": 0, "until": 401 * DAY},
        {"since": -1e308, "until": 1e308},
        {"since": 2, "until": 1},
        {"since": 0, "until": 1, "bucket": "week"},
        {"since": 0, "until": 1, "bucket": None},
        {"since": 0, "until": 1, "tz_offset_min": 841},
        {"since": 0, "until": 1, "tz_offset_min": -721},
        {"since": 0, "until": 1, "tz_offset_min": True},
    )
    for kwargs in bad:
        with pytest.raises(ContactError):
            timeseries(db, **kwargs)
    assert len(timeseries(db, since=1e20, until=1e20 + 20000)) == 1      # beyond 64-bit integers


def test_aggregates_use_indexes(db):
    def plan(call):
        seen = []
        db._con.set_trace_callback(seen.append)
        try:
            call()
        finally:
            db._con.set_trace_callback(None)
        selects = [sql for sql in seen if sql.startswith("SELECT")]
        return [" | ".join(r["detail"] for r in db.q("EXPLAIN QUERY PLAN " + sql)) for sql in selects]

    events, arrivals = plan(lambda: timeseries(db, since=0, until=DAY))
    assert "COVERING INDEX events_type_at (type=? AND at>? AND at<?)" in events
    assert "INDEX contact_arrivals_at (at>? AND at<?)" in arrivals
    (totals,) = plan(lambda: flow_totals(db, ["a", "b"], since=0, until=DAY))
    assert "INDEX events_flow_at (flow_id=? AND at>? AND at<?)" in totals
    (stats,) = plan(lambda: flow_stats(db, "a", since=0, until=DAY))
    assert "INDEX events_flow_at (flow_id=? AND at>? AND at<?)" in stats


def seed_flow(db, now):
    for flow_id in ("gaid", "other"):
        save_flow(db, make_doc(flow_id=flow_id), create=True, now=1.0)
    for at in (now - 8 * DAY, now - DAY):
        add(db, analytics.RUN_STARTED, at, flow_id="gaid")
        add(db, analytics.NODE_VISITED, at, flow_id="gaid", node_id="greet")
        add(db, analytics.MESSAGE_DELIVERED, at, flow_id="gaid", node_id="greet")
        add(db, analytics.BUTTON_CLICKED, at, flow_id="gaid", node_id="greet", button_id="yes")
    add(db, analytics.BUTTON_CLICKED, now - 5, flow_id="gaid", node_id="greet", button_id="no")
    add(db, analytics.RUN_FAILED, now - 5, flow_id="gaid")
    add(db, analytics.RUN_FAILED, now - 5, flow_id="gaid", node_id="end")


def test_flow_list_has_seven_day_totals_with_one_query(db):
    now = 100 * DAY
    seed_flow(db, now)
    read = token(db, "reader", ("read",))
    with running(db) as (port, clock):
        clock.now = float(now)
        flows = api_ok(*request(port, "GET", FLOWS_PATH, headers=auth(read)))
        assert {flow["id"]: flow["stats"] for flow in flows} == {
            "gaid": {"runs": 1, "delivered": 1, "clicks": 2, "errors": 2},
            "other": ZERO,
        }
        assert "stats" not in api_ok(*request(port, "GET", FLOWS_PATH + "/gaid", headers=auth(read)))
    assert flow_totals(db, [], since=0, until=1) == {}


def test_flow_stats_route(db):
    now = 100 * DAY
    seed_flow(db, now)
    read = token(db, "reader", ("read",))
    with running(db) as (port, clock):
        clock.now = float(now)

        def get(path):
            return request(port, "GET", FLOWS_PATH + path, headers=auth(read))

        week = api_ok(*get("/gaid/stats"))
        assert week == {
            "runs": 1, "delivered": 1, "clicks": 2, "opened": 0, "errors": 2,
            "nodes": {
                "end": {"visits": 0, "delivered": 0, "clicks": 0, "opened": 0, "errors": 1, "buttons": {}, "links": {}},
                "greet": {"visits": 1, "delivered": 1, "clicks": 2, "opened": 0, "errors": 0, "links": {},
                          "buttons": {"no": 1, "yes": 1}},
            },
        }
        everything = api_ok(*get(f"/gaid/stats?from=0&to={now}"))
        assert everything["runs"] == 2
        assert everything["nodes"]["greet"]["buttons"] == {"no": 1, "yes": 2}
        assert api_ok(*get("/other/stats")) == {**ZERO, "opened": 0, "nodes": {}}

        for query in ("?from=x", "?to=", "?from=2&to=1", "?since=1", "?limit=1"):
            assert_error(*get("/gaid/stats" + query), 422, "invalid_flow")
        assert_error(*get("/missing/stats"), 404, "not_found")
        delete_flow(db, "gaid", now=now)
        assert_error(*get("/gaid/stats"), 404, "not_found")
    assert "/api/v1/flows/{flow_id}/stats" in [route.path for route in flow_routes()]


def test_timeseries_route(db):
    add(db, analytics.RUN_STARTED, 99 * DAY)
    read = token(db, "reader", ("read",))
    with running(db, routes=observability_routes()) as (port, clock):
        clock.now = 100.0 * DAY

        def get(query):
            return request(port, "GET", TIMESERIES_PATH + query, headers=auth(read))

        default = api_ok(*get(""))
        assert [b["at"] for b in default] == [day * DAY for day in range(93, 100)]
        assert default[-1]["runs"] == 1
        hours = api_ok(*get(f"?from={99 * DAY}&to={99 * DAY + 7200}&bucket=hour&tz_offset_min=-60"))
        assert [b["runs"] for b in hours] == [1, 0]
        for query in ("?bucket=", "?bucket=Day", "?tz_offset_min=", "?tz_offset_min=+60", "?tz_offset_min=1.5",
                      "?tz_offset_min=99999999999", "?tz_offset_min=900", "?from=x", "?from=0&bucket=hour", "?limit=1",
                      "?from=2&to=1"):
            assert_error(*get(query), 422, "invalid_contact")
        status, headers, data = request(port, "GET", TIMESERIES_PATH)
        assert_error(status, headers, data, 401, "unauthorized")
