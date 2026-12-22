from __future__ import annotations

import contextlib
import http.client
import json
import math
import re
import threading

import pytest

import dmtrigger.api as api_module
import dmtrigger.api_observability as observability
from dmtrigger import analytics
from dmtrigger.api import Route, make_server
from dmtrigger.api_observability import (
    ANALYTICS_PATH,
    HEALTH_PATH,
    JOB_STATUSES,
    METRICS_PATH,
    PROMETHEUS_CONTENT_TYPE,
    observability_routes,
)
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contacts import create_contact
from dmtrigger.store import Store

_SAMPLE_RE = re.compile(
    r'^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)'
    r'(?P<labels>\{[^{}]*\})? '
    r'(?P<value>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)$'
)
_SECRET_MARKERS = (
    "SECRET_USERNAME",
    "SECRET_EMAIL",
    "SECRET_JOB_CONTACT",
    "SECRET_JOB_PAYLOAD",
    "SECRET_JOB_RESULT",
    "SECRET_WEBHOOK_BODY",
    "SECRET_INBOX_ERROR",
    "SECRET_EVENT_META",
    "SECRET_EVENT_CONTACT",
    "SECRET_STATE_KEY",
    "SECRET_STATE_VALUE",
    "SECRET_TOKEN_FP",
)


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_observability.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",)):
    return create_token(db, name, list(scopes), now=10.0)


def auth(tok):
    return {"Authorization": "Bearer " + tok["token"]}


@contextlib.contextmanager
def running(db, *, clock=None):
    clock = clock or Clock()
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: None,
        origins=(),
        clock=clock,
        routes=observability_routes(),
    )
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield srv.server_address[1], clock
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def request(port, method, target, *, headers=None, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


def get(port, target, tok=None):
    headers = auth(tok) if tok is not None else {}
    return request(port, "GET", target, headers=headers)


def json_body(data):
    return json.loads(data.decode("utf-8"))


def api_ok(status, headers, data):
    assert status == 200
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json_body(data)
    assert list(payload) == ["ok", "data"]
    assert payload["ok"] is True
    return payload["data"]


def assert_error(status, headers, data, expected_status, expected_code):
    assert status == expected_status
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json_body(data)
    assert list(payload) == ["ok", "error"]
    assert payload["ok"] is False
    err = payload["error"]
    assert list(err) == ["code", "message", "details"]
    assert err["code"] == expected_code
    assert isinstance(err["message"], str) and err["message"]
    assert err["details"] == []
    return payload


def parse_metrics(data):
    text = data.decode("utf-8")
    assert text.endswith("\n")
    lines = text.split("\n")[:-1]
    assert all(line for line in lines)
    helps = {}
    types = {}
    samples = []
    for line in lines:
        if line.startswith("# HELP "):
            name, sep, help_text = line[len("# HELP "):].partition(" ")
            assert sep == " " and help_text
            assert name not in helps
            helps[name] = help_text
        elif line.startswith("# TYPE "):
            name, sep, kind = line[len("# TYPE "):].partition(" ")
            assert sep == " " and kind == "gauge"
            assert name not in types
            types[name] = kind
        elif line.startswith("#"):
            raise AssertionError(f"unexpected comment line: {line}")
        else:
            match = _SAMPLE_RE.fullmatch(line)
            assert match is not None, f"not a numeric gauge sample: {line}"
            value = float(match.group("value"))
            assert math.isfinite(value)
            samples.append(
                (match.group("name"), match.group("labels") or "", match.group("value"))
            )
    families = {name for name, _, _ in samples}
    assert families == set(helps) == set(types)
    assert all(kind == "gauge" for kind in types.values())
    return text, helps, types, samples


def metric_values(samples):
    scalars = {}
    jobs = {}
    for name, labels, value in samples:
        if name == "dmtrigger_jobs_by_status":
            status_match = re.fullmatch(r'\{status="([a-z_]+)"\}', labels)
            assert status_match is not None
            status = status_match.group(1)
            assert status in JOB_STATUSES
            assert status not in jobs
            jobs[status] = value
        else:
            assert labels == ""
            assert name not in scalars
            scalars[name] = value
    return scalars, jobs


def add_job(db, *, status, dedupe_key, params="{}", result=None):
    with db.tx() as c:
        c.execute(
            "INSERT INTO jobs "
            "(kind, due_at, status, dedupe_key, params, result, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("send_message", 10.0, status, dedupe_key, params, result, 1.0, 1.0),
        )


def add_inbox(db, *, received_at, digest, body=b"{}", error=None):
    with db.tx() as c:
        c.execute(
            "INSERT INTO inbox (received_at, digest, body, processed_at, error) "
            "VALUES (?, ?, ?, NULL, ?)",
            (received_at, digest, body, error),
        )


def add_event(db, event_type, at, **kwargs):
    with db.tx() as c:
        return analytics.record(c, event_type, at=at, **kwargs)


def empty_overview():
    return {
        "runs": 0,
        "delivered": 0,
        "errors": 0,
        "clicks": 0,
        "ctr": 0.0,
        "funnel": [],
        "opened": {},
    }


def test_route_table_exposes_exact_observability_routes():
    routes = observability_routes()
    assert isinstance(routes, tuple)
    assert all(isinstance(route, Route) and callable(route.handler) for route in routes)
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", "/api/v1/analytics/overview", "read"),
        ("GET", "/api/v1/analytics/timeseries", "read"),
        ("GET", "/api/v1/health", "read"),
        ("GET", "/metrics", "read"),
    ]
    assert (ANALYTICS_PATH, HEALTH_PATH, METRICS_PATH) == (
        "/api/v1/analytics/overview",
        "/api/v1/health",
        "/metrics",
    )
    assert routes == observability_routes()


def test_auth_scopes_methods_and_public_liveness_stay_separate(db):
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("read",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True

    paths = (ANALYTICS_PATH, HEALTH_PATH, METRICS_PATH)
    with running(db) as (port, _):
        # The pre-existing public liveness route is still unauthenticated and unchanged.
        status, headers, data = request(port, "GET", "/health")
        assert status == 200
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert json_body(data) == {"ok": True}
        status, headers, data = request(port, "HEAD", "/health")
        assert status == 200 and data == b""
        status, headers, data = request(port, "POST", "/health")
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers["allow"] == "GET, HEAD"

        for path in paths:
            # Missing, malformed and revoked credentials fail in the JSON envelope.
            status, headers, data = request(port, "GET", path)
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = request(
                port, "GET", path, headers={"Authorization": "Bearer invalid token"}
            )
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = get(port, path, revoked)
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

            # All valid scopes imply read.
            for tok in (read, write, admin):
                status, headers, data = get(port, path, tok)
                assert status == 200
                if path == METRICS_PATH:
                    assert headers["content-type"] == PROMETHEUS_CONTENT_TYPE
                else:
                    assert headers["content-type"] == "application/json; charset=utf-8"
                    assert json_body(data)["ok"] is True

            # GET is the only method on each observability path.
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                status, headers, data = request(
                    port, method, path, headers=auth(read), body=b""
                )
                assert_error(status, headers, data, 405, "method_not_allowed")
                assert headers["allow"] == "GET"
            status, headers, data = request(port, "HEAD", path)
            assert status == 405
            assert headers["allow"] == "GET"
            assert data == b""


def test_empty_snapshot_health_and_metrics_exact_shapes(db):
    read = token(db, "reader", ("read",))
    with running(db) as (port, _):
        status, headers, data = get(port, HEALTH_PATH, read)
        health = api_ok(status, headers, data)
        assert health == {
            "token_blocked": False,
            "pause_all_until": 0,
            "pause_private_until": 0,
            "jobs": {},
            "last_webhook_at": None,
        }
        assert list(health) == [
            "token_blocked",
            "pause_all_until",
            "pause_private_until",
            "jobs",
            "last_webhook_at",
        ]

        status, headers, data = get(port, METRICS_PATH, read)
        assert status == 200
        assert headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
        text, helps, types, samples = parse_metrics(data)
        assert set(helps) == {
            "dmtrigger_jobs_by_status",
            "dmtrigger_token_blocked",
            "dmtrigger_pause_all_until",
            "dmtrigger_pause_private_until",
            "dmtrigger_last_webhook_at",
        }
        scalars, jobs = metric_values(samples)
        assert scalars == {
            "dmtrigger_token_blocked": "0",
            "dmtrigger_pause_all_until": "0",
            "dmtrigger_pause_private_until": "0",
            "dmtrigger_last_webhook_at": "0",
        }
        assert jobs == {status: "0" for status in JOB_STATUSES}
        assert [name for name, _, _ in samples if name == "dmtrigger_jobs_by_status"] == [
            "dmtrigger_jobs_by_status"
        ] * len(JOB_STATUSES)
        status_labels = [
            re.fullmatch(r'\{status="([a-z_]+)"\}', labels).group(1)
            for name, labels, _ in samples
            if name == "dmtrigger_jobs_by_status"
        ]
        assert status_labels == list(JOB_STATUSES)
        assert "NaN" not in text and "Inf" not in text


def test_live_health_snapshot_and_metrics_reuse_it_without_private_state(db):
    with db.tx() as c:
        Store.set_state(c, "token_blocked", True)
        Store.set_state(c, "pause_all_until", 1700000500.25)
        Store.set_state(c, "pause_private_until", 1700000600)
        Store.set_state(c, "token_fp", "SECRET_TOKEN_FP")
        Store.set_state(c, "SECRET_STATE_KEY", "SECRET_STATE_VALUE")

    add_job(
        db,
        status="pending",
        dedupe_key="job-1",
        params='{"contact_id":"SECRET_JOB_CONTACT","text":"SECRET_JOB_PAYLOAD"}',
        result="SECRET_JOB_RESULT",
    )
    add_job(db, status="pending", dedupe_key="job-2")
    add_job(db, status="sending", dedupe_key="job-3")
    for index in range(3):
        add_job(db, status="done", dedupe_key=f"done-{index}")
    add_job(db, status="failed", dedupe_key="failed-1", result="SECRET_JOB_RESULT")
    add_job(db, status="unconfirmed", dedupe_key="unconfirmed-1")
    add_job(db, status="expired", dedupe_key="expired-1")
    add_job(db, status="expired", dedupe_key="expired-2")

    add_inbox(
        db,
        received_at=100.0,
        digest="digest-a",
        body=b'{"secret":"SECRET_WEBHOOK_BODY"}',
        error="SECRET_INBOX_ERROR",
    )
    add_inbox(
        db,
        received_at=250.5,
        digest="digest-b",
        body=b'{"secret":"SECRET_WEBHOOK_BODY"}',
        error="SECRET_INBOX_ERROR",
    )
    add_inbox(db, received_at=150.0, digest="digest-c")

    create_contact(
        db,
        "424242",
        {
            "username": "SECRET_USERNAME",
            "first_name": "Alice",
            "email": "SECRET_EMAIL",
            "optin": "in",
        },
        now=1.0,
    )
    add_event(
        db,
        analytics.RUN_STARTED,
        500.0,
        contact_id="SECRET_EVENT_CONTACT",
        flow_id="flow-1",
        meta={"secret": "SECRET_EVENT_META"},
    )

    read = token(db, "reader", ("read",))
    expected_jobs = {
        "done": 3,
        "expired": 2,
        "failed": 1,
        "pending": 2,
        "sending": 1,
        "unconfirmed": 1,
    }
    with running(db) as (port, _):
        status, headers, data = get(port, HEALTH_PATH, read)
        health = api_ok(status, headers, data)
        assert health == {
            "token_blocked": True,
            "pause_all_until": 1700000500.25,
            "pause_private_until": 1700000600,
            "jobs": expected_jobs,
            "last_webhook_at": 250.5,
        }
        assert isinstance(health["token_blocked"], bool)
        assert isinstance(health["jobs"], dict)
        assert all(type(v) is int for v in health["jobs"].values())
        assert isinstance(health["last_webhook_at"], (int, float))

        status, headers, data = get(port, METRICS_PATH, read)
        assert status == 200
        assert headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
        text, helps, types, samples = parse_metrics(data)
        scalars, jobs = metric_values(samples)
        assert scalars == {
            "dmtrigger_token_blocked": "1",
            "dmtrigger_pause_all_until": "1700000500.25",
            "dmtrigger_pause_private_until": "1700000600",
            "dmtrigger_last_webhook_at": "250.5",
        }
        assert jobs == {
            "pending": "2",
            "sending": "1",
            "done": "3",
            "failed": "1",
            "unconfirmed": "1",
            "cancelled": "0",
            "expired": "2",
        }
        assert set(jobs) == set(JOB_STATUSES)
        for family in set(helps):
            assert f"# HELP {family} " in text
            assert f"# TYPE {family} gauge" in text

        # Neither endpoint leaks tokens, identifiers, errors, payloads or extra state.
        raw_health = data.decode("utf-8")
        status, headers, health_data = get(port, HEALTH_PATH, read)
        assert status == 200
        combined = raw_health + health_data.decode("utf-8") + text
        for marker in _SECRET_MARKERS:
            assert marker not in combined
        assert read["token"] not in combined
        assert '"contact_id"' not in raw_health + health_data.decode("utf-8")
        assert "dmtrigger_jobs_by_status{bogus=" not in text


def test_health_and_metrics_read_one_snapshot_transaction(db, monkeypatch):
    monkeypatch.setattr(api_module, "identify", lambda *args, **kwargs: {"name": "x", "role": "viewer"})
    original_tx = db.tx
    tx_calls = []

    @contextlib.contextmanager
    def counting_tx():
        tx_calls.append("tx")
        with original_tx() as c:
            yield c

    def forbidden(*args, **kwargs):
        raise AssertionError("Store read outside the snapshot transaction")

    monkeypatch.setattr(db, "tx", counting_tx)
    monkeypatch.setattr(db, "q", forbidden)
    monkeypatch.setattr(db, "q1", forbidden)
    with running(db) as (port, _):
        status, headers, data = request(
            port, "GET", HEALTH_PATH, headers={"Authorization": "Bearer synthetic"}
        )
        assert status == 200
        assert json_body(data)["data"]["last_webhook_at"] is None
        assert len(tx_calls) == 1

        status, headers, data = request(
            port, "GET", METRICS_PATH, headers={"Authorization": "Bearer synthetic"}
        )
        assert status == 200
        parse_metrics(data)
        assert len(tx_calls) == 2


def test_metrics_uses_shared_snapshot_and_only_fixed_status_labels(db, monkeypatch):
    read = token(db, "reader", ("read",))
    calls = []

    def fake_snapshot(store):
        calls.append(store)
        return {
            "token_blocked": True,
            "pause_all_until": 12,
            "pause_private_until": 34,
            "jobs": {"pending": 5, "expired": 4, "bogus": 99},
            "last_webhook_at": None,
        }

    monkeypatch.setattr(observability, "_health_snapshot", fake_snapshot)
    with running(db) as (port, _):
        status, headers, data = get(port, HEALTH_PATH, read)
        health = api_ok(status, headers, data)
        assert health["token_blocked"] is True
        assert health["pause_all_until"] == 12
        assert health["pause_private_until"] == 34
        assert health["jobs"] == {"pending": 5, "expired": 4, "bogus": 99}
        assert health["last_webhook_at"] is None
        assert len(calls) == 1 and calls[0] is db

        status, headers, data = get(port, METRICS_PATH, read)
        text, _, _, samples = parse_metrics(data)
        scalars, jobs = metric_values(samples)
        assert scalars == {
            "dmtrigger_token_blocked": "1",
            "dmtrigger_pause_all_until": "12",
            "dmtrigger_pause_private_until": "34",
            "dmtrigger_last_webhook_at": "0",
        }
        assert jobs == {
            **{status: "0" for status in JOB_STATUSES},
            "pending": "5",
            "expired": "4",
        }
        assert set(jobs) == set(JOB_STATUSES)
        assert "bogus" not in text
        assert len(calls) == 2 and calls[1] is db


def test_analytics_overview_empty_and_explicit_range(db):
    add_event(
        db, analytics.RUN_STARTED, 1000.0,
        flow_id="f1", node_id="n1", contact_id="SECRET_EVENT_CONTACT",
        meta={"secret": "SECRET_EVENT_META"},
    )
    add_event(db, analytics.NODE_VISITED, 1000.5, flow_id="f1", node_id="n1")
    add_event(db, analytics.MESSAGE_DELIVERED, 1001.0, flow_id="f1", node_id="n1")
    add_event(db, analytics.BUTTON_CLICKED, 1002.0, flow_id="f1", node_id="n1")
    add_event(db, analytics.MESSAGE_FAILED, 1003.0, flow_id="f1", node_id="n1")
    add_event(db, analytics.RUN_STARTED, 1999.9, flow_id="f2", node_id="n2")
    add_event(db, analytics.RUN_STARTED, 2000.0, flow_id="f1", node_id="n1")

    read = token(db, "reader", ("read",))
    with running(db) as (port, clock):
        clock.now = 1000000.0
        # Default window is [now - 7 days, now), so none of the old events are counted.
        status, headers, data = get(port, ANALYTICS_PATH, read)
        assert api_ok(status, headers, data) == empty_overview()

        # Explicit half-open range includes the lower edge and excludes the upper edge.
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=1000&to=2000", read
        )
        data = api_ok(status, headers, data)
        assert data == {
            "runs": 2,
            "delivered": 1,
            "errors": 1,
            "clicks": 1,
            "ctr": 1.0,
            "funnel": [
                {
                    "flow_id": "f1",
                    "node_id": "n1",
                    "visits": 1,
                    "delivered": 1,
                    "clicks": 1,
                    "errors": 1,
                }
            ],
            "opened": {},
        }
        assert list(data) == ["runs", "delivered", "errors", "clicks", "ctr", "funnel", "opened"]
        assert b"SECRET_" not in json.dumps(data).encode("utf-8")
        assert read["token"] not in headers.get("authorization", "")

        # Fractional timestamps work for both ends.
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=1000.25&to=1001.5", read
        )
        assert api_ok(status, headers, data)["runs"] == 0
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=1000.5&to=1001.0", read
        )
        assert api_ok(status, headers, data)["runs"] == 0
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=999.5&to=1000.5", read
        )
        assert api_ok(status, headers, data)["runs"] == 1


def test_analytics_overview_defaults_and_equal_or_reversed_ranges(db):
    add_event(db, analytics.RUN_STARTED, 395199.999, flow_id="old")
    add_event(db, analytics.RUN_STARTED, 395200.0, flow_id="edge")
    add_event(db, analytics.RUN_STARTED, 999999.5, flow_id="recent")
    add_event(db, analytics.RUN_STARTED, 1000000.0, flow_id="future")
    read = token(db, "reader", ("read",))

    with running(db) as (port, clock):
        clock.now = 1000000.0
        # Default to=req.now and from=to-7*86400; half-open on both sides.
        status, headers, data = get(port, ANALYTICS_PATH, read)
        assert api_ok(status, headers, data)["runs"] == 2
        status, headers, data = get(port, ANALYTICS_PATH + "?to=1000000", read)
        assert api_ok(status, headers, data)["runs"] == 2
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=395200&to=1000000", read
        )
        assert api_ok(status, headers, data)["runs"] == 2
        # from-only uses default to=req.now.
        status, headers, data = get(port, ANALYTICS_PATH + "?from=999999.5", read)
        assert api_ok(status, headers, data)["runs"] == 1
        # to-only uses default from=to-7*86400.
        status, headers, data = get(port, ANALYTICS_PATH + "?to=395201", read)
        assert api_ok(status, headers, data)["runs"] == 2

        # Equal endpoints are valid and describe an empty half-open range.
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=1000000&to=1000000", read
        )
        assert api_ok(status, headers, data) == empty_overview()
        status, headers, data = get(port, ANALYTICS_PATH + "?from=0&to=0", read)
        assert api_ok(status, headers, data) == empty_overview()

        # Reversed ranges are rejected by the domain mapping with no input echo.
        for query in (
            "?from=2000&to=1000",
            "?from=1000.5&to=1000.4",
            "?from=SECRET_RANGE&to=1000",
        ):
            status, headers, data = get(port, ANALYTICS_PATH + query, read)
            payload = assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET_RANGE" not in data
            assert query.strip("?") not in payload["error"]["message"]
        # Normal domain validation from analytics.overview is used for the range.
        status, headers, data = get(
            port, ANALYTICS_PATH + "?from=2000&to=1000", read
        )
        payload = assert_error(status, headers, data, 422, "invalid_contact")
        assert payload["error"]["message"] == "since must not be greater than until"


def test_analytics_overview_rejects_invalid_and_unknown_query(db):
    read = token(db, "reader", ("read",))
    with running(db) as (port, _):
        invalid_queries = (
            "?from=abc",
            "?from=",
            "?to=",
            "?from=nan",
            "?to=NaN",
            "?to=inf",
            "?to=-inf",
            "?from=1e309",
            "?from=1e400",
            "?from=1_000",
            "?from=%201000",
            "?to=1000%20",
            "?from=1%2C000",
            "?from=true",
            "?from=0x10",
            "?from=1e",
            "?from=+100",
            "?from=1.2.3",
            "?to=--1",
            "?from=SECRET_INPUT&to=1000",
            "?start=1",
            "?from=1&to=2&limit=1",
            "?from=1&to=2&SECRET_PARAM=SECRET_VALUE",
        )
        for query in invalid_queries:
            status, headers, data = get(port, ANALYTICS_PATH + query, read)
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET_" not in data
            assert "must not be greater than" not in json_body(data)["error"]["message"]

        # Unknown query parameters and malformed bodies do not affect health/metrics.
        for path in (HEALTH_PATH, METRICS_PATH):
            for query in ("?x=1", "?SECRET_PARAM=SECRET_VALUE", "?from=1&to=2"):
                status, headers, data = get(port, path + query, read)
                assert_error(status, headers, data, 422, "invalid_contact")
                assert b"SECRET_" not in data

        # Unknown API path is still a JSON 404; documented paths return exact JSON envelopes.
        status, headers, data = get(port, "/api/v1/observability/missing", read)
        assert_error(status, headers, data, 404, "not_found")
