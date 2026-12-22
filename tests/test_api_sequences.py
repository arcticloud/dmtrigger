"""Sequence definition REST routes over real loopback HTTP."""
from __future__ import annotations

import contextlib
import http.client
import json
import sqlite3
import threading

import pytest

from dmtrigger import cli
from dmtrigger.api import Route, make_server
from dmtrigger.api_sequences import (
    CONTACT_SEQUENCE_PATH,
    DRY_RUN_PATH,
    SEQUENCE_PATH,
    SEQUENCES_PATH,
    sequence_routes,
)
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contacts import create_contact, delete_contact, set_consent
from dmtrigger.flow import DM_WINDOW
from dmtrigger.sequences import save_sequence, subscribe
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1
_MISSING = object()
_EMPTY = object()


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_sequences.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",), *, now=10.0):
    return create_token(db, name, list(scopes), now=now)


def auth(tok):
    return {"Authorization": "Bearer " + tok["token"]}


@contextlib.contextmanager
def running(db, *, wake=None):
    clock = Clock()
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=wake if wake is not None else (lambda: None),
        origins=(),
        clock=clock,
        routes=sequence_routes(),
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


def json_request(port, method, target, *, tok=None, payload=_MISSING, raw=None):
    headers = {}
    if tok is not None:
        headers.update(auth(tok))
    if raw is not None:
        body = raw
    elif payload is _MISSING:
        body = None
    else:
        body = json.dumps(payload).encode("utf-8")
    if body is not None or method in ("POST", "PUT", "PATCH"):
        headers["Content-Type"] = "application/json"
    return request(port, method, target, headers=headers, body=body)


def json_body(data):
    return json.loads(data.decode("utf-8"))


def api_ok(status, headers, data, expected_status=200):
    assert status == expected_status
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json_body(data)
    assert list(payload) == ["ok", "data"]
    assert payload["ok"] is True
    return payload["data"]


def assert_error(
    status, headers, data, expected_status, expected_code, *, details=_EMPTY
):
    assert status == expected_status
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json_body(data)
    assert list(payload) == ["ok", "error"]
    assert payload["ok"] is False
    err = payload["error"]
    assert list(err) == ["code", "message", "details"]
    assert err["code"] == expected_code
    assert isinstance(err["message"], str) and err["message"]
    if details is _EMPTY:
        assert err["details"] == []
    elif details is not None:
        assert err["details"] == details
    return err


def make_spec(
    key="welcome",
    *,
    name="Welcome series",
    active=_MISSING,
    steps=_MISSING,
):
    spec = {
        "key": key,
        "name": name,
        "steps": steps
        if steps is not _MISSING
        else [
            {"delay_s": 0, "message": {"text": "Hello"}},
            {
                "delay_s": 60,
                "message": {
                    "text": "Guide",
                    "buttons": [{"title": "Open", "url": "https://example.com/guide"}],
                },
            },
        ],
    }
    if active is not _MISSING:
        spec["active"] = active
    return spec


def add_active_subscription(db, key, contact_id="123"):
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO contacts (igsid) VALUES (?)", (contact_id,))
        c.execute(
            "INSERT INTO sequence_subscriptions "
            "(sequence_key, contact_id, state, next_step, next_due_at, created_at) "
            "VALUES (?, ?, 'active', 1, NULL, 10.0)",
            (key, contact_id),
        )


def test_route_table_exposes_exact_sequence_routes_and_cli_mounts_them():
    routes = sequence_routes()
    assert isinstance(routes, tuple)
    assert all(isinstance(route, Route) and callable(route.handler) for route in routes)
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", SEQUENCES_PATH, "read"),
        ("POST", SEQUENCES_PATH, "write"),
        ("GET", SEQUENCE_PATH, "read"),
        ("PUT", SEQUENCE_PATH, "write"),
        ("DELETE", SEQUENCE_PATH, "write"),
        ("POST", DRY_RUN_PATH, "read"),
        ("GET", "/api/v1/contacts/{contact_id}/sequences", "read"),
        ("POST", CONTACT_SEQUENCE_PATH, "operator"),
        ("DELETE", CONTACT_SEQUENCE_PATH, "operator"),
    ]
    assert (SEQUENCES_PATH, SEQUENCE_PATH, DRY_RUN_PATH, CONTACT_SEQUENCE_PATH) == (
        "/api/v1/sequences",
        "/api/v1/sequences/{sequence_key}",
        "/api/v1/sequences/{sequence_key}/dry-run",
        "/api/v1/contacts/{contact_id}/sequences/{sequence_key}",
    )
    mounted = [(r.method, r.path, r.scope) for r in cli._control_routes()]
    for route in routes:
        assert (route.method, route.path, route.scope) in mounted
    assert sum(1 for method, path, _ in mounted if "sequences" in path) == 9


def test_loopback_create_get_list_update_and_conflicts(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        status, headers, data = request(port, "GET", SEQUENCES_PATH, headers=auth(writer))
        assert api_ok(status, headers, data) == []

        spec = make_spec(active=False)
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=spec
        )
        created = api_ok(status, headers, data, 201)
        assert list(created) == ["key", "name", "active", "steps", "active_subscribers"]
        assert created["key"] == "welcome"
        assert created["active"] is False
        assert created["steps"] == spec["steps"]

        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == created
        status, headers, data = request(port, "GET", SEQUENCES_PATH, headers=auth(writer))
        assert api_ok(status, headers, data) == [created]

        for key in ("zeta", "alpha"):
            status, headers, data = json_request(
                port,
                "POST",
                SEQUENCES_PATH,
                tok=writer,
                payload=make_spec(key=key, name=key.upper(), steps=[
                    {"delay_s": 1, "message": {"text": key}}
                ]),
            )
            assert api_ok(status, headers, data, 201)["key"] == key

        def list_keys(query=""):
            target = SEQUENCES_PATH + (("?" + query) if query else "")
            status, headers, data = request(port, "GET", target, headers=auth(writer))
            return [item["key"] for item in api_ok(status, headers, data)]

        assert list_keys() == ["alpha", "welcome", "zeta"]
        assert list_keys("limit=2&offset=1") == ["welcome", "zeta"]
        assert list_keys("limit=001&offset=000") == ["alpha"]
        assert list_keys(f"offset={MAX_OFFSET}") == []

        replacement = make_spec(name="Updated series", steps=[
            {"delay_s": 5, "message": {"text": "Replaced"}}
        ])
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer, payload=replacement
        )
        updated = api_ok(status, headers, data)
        assert updated == {
            "key": "welcome",
            "name": "Updated series",
            "active": True,
            "steps": replacement["steps"],
            "active_subscribers": 0,
        }
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == updated

        # Duplicate create is 409 and does not overwrite.
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer,
            payload=make_spec(name="Duplicate"),
        )
        assert_error(status, headers, data, 409, "already_exists")
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == updated

        # Missing sequences are 404 on GET and PUT.
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/missing", headers=auth(writer)
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/missing", tok=writer,
            payload=make_spec(key="missing"),
        )
        assert_error(status, headers, data, 404, "not_found")

        # PUT requires exact path/body key equality.
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer,
            payload=make_spec(key="other", name="Wrong key"),
        )
        assert_error(
            status,
            headers,
            data,
            422,
            "invalid_sequence",
            details=[{"path": "/key", "message": "must match URL sequence key"}],
        )
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == updated


def test_active_subscription_blocks_layout_change_but_allows_metadata(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec()
        )
        original = api_ok(status, headers, data, 201)
        add_active_subscription(db, "welcome")

        changed = make_spec(steps=[{"delay_s": 0, "message": {"text": "Changed"}}])
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer, payload=changed
        )
        assert_error(status, headers, data, 409, "conflict")
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {**original, "active_subscribers": 1}

        renamed = make_spec(name="Renamed", active=False)
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer, payload=renamed
        )
        result = api_ok(status, headers, data)
        assert result["name"] == "Renamed"
        assert result["active"] is False
        assert result["steps"] == original["steps"]
        subs = db.q(
            "SELECT sequence_key, contact_id, state, next_step, created_at "
            "FROM sequence_subscriptions WHERE sequence_key = ?",
            ("welcome",),
        )
        assert [tuple(row) for row in subs] == [
            ("welcome", "123", "active", 1, 10.0)
        ]


def test_validation_errors_map_statuses_and_preserve_pointer_details(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        bad = make_spec(name="", active="yes", steps=[
            {"delay_s": -1, "message": {"text": "   ", "extra": 1}, "bad": 2}
        ])
        bad["a/b~c"] = 1
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=bad
        )
        err = assert_error(status, headers, data, 422, "invalid_sequence", details=None)
        paths = {item["path"] for item in err["details"]}
        assert {
            "/name",
            "/active",
            "/steps/0/bad",
            "/steps/0/delay_s",
            "/steps/0/message/extra",
            "/steps/0/message/text",
            "/a~1b~0c",
        } <= paths
        assert all(set(item) == {"path", "message"} for item in err["details"])
        for item in err["details"]:
            item["path"].encode("utf-8")
            item["message"].encode("utf-8")

        # Non-object JSON bodies keep the root pointer detail.
        for payload in ([], "text", 1, None, True):
            status, headers, data = json_request(
                port, "POST", SEQUENCES_PATH, tok=writer, payload=payload
            )
            assert_error(
                status,
                headers,
                data,
                422,
                "invalid_sequence",
                details=[{"path": "", "message": "a sequence must be a JSON object"}],
            )
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH, headers=auth(reader)
        )
        assert api_ok(status, headers, data) == []

        # Seed a valid sequence for URL/body validation checks.
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec()
        )
        original = api_ok(status, headers, data, 201)

        # Invalid URL keys and invalid update bodies are 422 with pointer details.
        for method, target, payload in (
            ("GET", SEQUENCES_PATH + "/bad%20key", None),
            ("GET", SEQUENCES_PATH + "/" + "x" * 41, None),
            ("PUT", SEQUENCES_PATH + "/bad%20key", make_spec(key="bad id")),
        ):
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, method, target, tok=writer, **extra
            )
            err = assert_error(status, headers, data, 422, "invalid_sequence", details=None)
            assert "/key" in {item["path"] for item in err["details"]}

        partial = {"key": "welcome", "name": "Partial"}
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer, payload=partial
        )
        err = assert_error(status, headers, data, 422, "invalid_sequence", details=None)
        assert any(
            item["path"] == "" and "steps" in item["message"]
            for item in err["details"]
        )
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(reader)
        )
        assert api_ok(status, headers, data) == original

        # Shared transport JSON errors stay 400.
        for method, target in (
            ("POST", SEQUENCES_PATH),
            ("PUT", SEQUENCE_PATH.format(sequence_key="welcome")),
        ):
            status, headers, data = json_request(
                port, method, target, tok=writer, raw=b"{not-json"
            )
            assert_error(status, headers, data, 400, "invalid_json")
            status, headers, data = json_request(
                port, method, target, tok=writer,
                raw=b'{"key":"welcome","key":"other"}',
            )
            assert_error(status, headers, data, 400, "invalid_json")
        status, headers, data = json_request(port, "POST", SEQUENCES_PATH, tok=writer)
        assert_error(status, headers, data, 400, "invalid_json")


def test_auth_scopes_methods_and_query_body_validation(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("write",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True

    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec()
        )
        created = api_ok(status, headers, data, 201)

        operations = (
            ("GET", SEQUENCES_PATH),
            ("POST", SEQUENCES_PATH),
            ("GET", SEQUENCES_PATH + "/welcome"),
            ("PUT", SEQUENCES_PATH + "/welcome"),
        )
        # Missing, malformed and revoked credentials are 401 JSON envelopes.
        for method, target in operations:
            status, headers, data = request(port, method, target)
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = request(
                port, method, target,
                headers={"Authorization": "Bearer invalid token"},
            )
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = json_request(
                port, method, target, tok=revoked, raw=b"{not-json"
            )
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")

        # Read scope can use every GET route.
        for target in (SEQUENCES_PATH, SEQUENCES_PATH + "/welcome"):
            for tok in (reader, writer, admin):
                status, headers, data = request(
                    port, "GET", target, headers=auth(tok)
                )
                assert api_ok(status, headers, data) is not None

        # Read scope cannot mutate, even with malformed JSON: auth rejects first.
        for method, target in (
            ("POST", SEQUENCES_PATH),
            ("PUT", SEQUENCES_PATH + "/welcome"),
        ):
            status, headers, data = json_request(
                port, method, target, tok=reader, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Write and admin can mutate.
        status, headers, data = json_request(
            port, "PUT", SEQUENCES_PATH + "/welcome", tok=admin,
            payload=make_spec(name="Admin edited"),
        )
        assert api_ok(status, headers, data)["name"] == "Admin edited"
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=admin,
            payload=make_spec(key="admin-seq"),
        )
        assert api_ok(status, headers, data, 201)["key"] == "admin-seq"

        # List accepts only bounded ASCII decimal limit/offset.
        invalid_queries = [
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=+1",
            "limit=1.0",
            "limit=abc",
            "limit=",
            "limit=" + ("9" * 5000),
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "foo=1",
            "unknown=SECRET-VALUE",
        ]
        for query in invalid_queries:
            status, headers, data = request(
                port, "GET", SEQUENCES_PATH + "?" + query, headers=auth(reader)
            )
            assert_error(status, headers, data, 422, "invalid_sequence")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "?limit=1&offset=1", headers=auth(reader)
        )
        assert [item["key"] for item in api_ok(status, headers, data)] == ["welcome"]

        # Unknown query parameters are rejected on every non-list route.
        for method, target, payload in (
            ("GET", SEQUENCES_PATH + "/welcome", None),
            ("POST", SEQUENCES_PATH, make_spec(key="new")),
            ("PUT", SEQUENCES_PATH + "/welcome", make_spec(key="welcome")),
        ):
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, method, target + "?foo=1", tok=writer, **extra
            )
            assert_error(status, headers, data, 422, "invalid_sequence")

        # Method sets follow OpenAPI exactly.
        for method, target, allow in (
            ("PUT", SEQUENCES_PATH, "GET, POST"),
            ("DELETE", SEQUENCES_PATH, "GET, POST"),
            ("POST", SEQUENCES_PATH + "/welcome", "DELETE, GET, PUT"),
            ("PATCH", SEQUENCES_PATH + "/welcome", "DELETE, GET, PUT"),
        ):
            status, headers, data = request(
                port, method, target, headers=auth(writer)
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == allow

        # A final GET confirms no rejected mutation changed the stored sequence.
        status, headers, data = request(
            port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(reader)
        )
        assert api_ok(status, headers, data)["steps"] == created["steps"]

        create_contact(db, "123", {"username": "alice", "optin": "in"}, now=1.0)
        with db.tx() as c:
            subscribe(c, key="welcome", contact_id="123", now=1.0)
        for tok, query, status_code, code in (
            (reader, "", 403, "forbidden"),
            (writer, "?stop=yes", 422, "invalid_sequence"),
            (writer, "?stop=true&foo=1", 422, "invalid_sequence"),
            (writer, "", 409, "has_people"),
            (writer, "?stop=false", 409, "has_people"),
        ):
            status, headers, data = request(
                port, "DELETE", SEQUENCES_PATH + "/welcome" + query, headers=auth(tok)
            )
            assert_error(status, headers, data, status_code, code)
        for expected in (200, 404):
            status, headers, data = request(
                port, "DELETE", SEQUENCES_PATH + "/welcome?stop=true", headers=auth(writer)
            )
            assert status == expected


def test_loopback_subscribe_replay_and_unsubscribe_lifecycle(db):
    writer = token(db, "writer", ("write",))
    create_contact(db, "123", {"username": "alice", "optin": "in"}, now=1.0)
    wakes = []
    snapshots = []

    def wake():
        wakes.append(1)
        other = sqlite3.connect(db.path)
        try:
            snapshots.append([
                tuple(row)
                for row in other.execute(
                    "SELECT id, state FROM sequence_subscriptions ORDER BY id"
                )
            ])
        finally:
            other.close()

    target = CONTACT_SEQUENCE_PATH.format(
        contact_id="123", sequence_key="welcome"
    )
    with running(db, wake=wake) as (port, clock):
        status, headers, data = json_request(
            port,
            "POST",
            SEQUENCES_PATH,
            tok=writer,
            payload=make_spec(steps=[
                {"delay_s": 45, "message": {"text": "Hello"}},
                {"delay_s": 90, "message": {"text": "Later"}},
            ]),
        )
        assert api_ok(status, headers, data, 201)["key"] == "welcome"

        # POST uses req.now, commits before waking, and returns the exact schema.
        clock.now = 1000.5
        status, headers, data = json_request(port, "POST", target, tok=writer)
        subscription = api_ok(status, headers, data)
        assert list(subscription) == [
            "id",
            "sequence_key",
            "contact_id",
            "state",
            "next_step",
            "next_due_at",
            "reason",
        ]
        assert subscription == {
            "id": 1,
            "sequence_key": "welcome",
            "contact_id": "123",
            "state": "active",
            "next_step": 0,
            "next_due_at": 1045.5,
            "reason": None,
        }
        assert wakes == [1]
        assert snapshots == [[(1, "active")]]
        assert tuple(db.q1(
            "SELECT id, sequence_key, contact_id, state, next_step, next_due_at, created_at "
            "FROM sequence_subscriptions"
        )) == (1, "welcome", "123", "active", 0, 1045.5, 1000.5)
        assert tuple(db.q1(
            "SELECT flow_id, run_id, contact_id, kind, due_at, status, dedupe_key, "
            "priority, params, created_at, updated_at FROM jobs"
        )) == (
            None,
            None,
            "123",
            "sequence_step",
            1045.5,
            "pending",
            "sequence:1:step:0",
            5,
            '{"position":0,"subscription_id":1}',
            1000.5,
            1000.5,
        )

        # Repeat POST replays the original shape without retiming, requeueing or waking.
        clock.now = 2000.0
        status, headers, data = json_request(port, "POST", target, tok=writer)
        assert api_ok(status, headers, data) == subscription
        assert wakes == [1]
        assert db.q1("SELECT COUNT(*) FROM sequence_subscriptions")[0] == 1
        assert [tuple(row) for row in db.q(
            "SELECT id, due_at, status, created_at FROM jobs"
        )] == [(1, 1045.5, "pending", 1000.5)]

        with db.tx() as c:
            c.execute(
                "INSERT INTO threads (contact_id, status, created_at, updated_at) "
                "VALUES ('123', 'open', 1.0, 1.0)"
            )
            thread_id = c.execute(
                "SELECT id FROM threads WHERE contact_id = '123'"
            ).fetchone()[0]
            c.execute(
                "INSERT INTO messages "
                "(thread_id, direction, author_type, text, payload, job_id, status, created_at) "
                "VALUES (?, 'out', 'automation', 'Hello', '{}', 1, 'queued', 1.0)",
                (thread_id,),
            )

        # DELETE cancels the active row and pending linked work; repeat returns false.
        clock.now = 2000.5
        status, headers, data = json_request(port, "DELETE", target, tok=writer)
        assert api_ok(status, headers, data) == {"deleted": True}
        assert wakes == [1]
        assert tuple(db.q1(
            "SELECT id, state, next_step, next_due_at FROM sequence_subscriptions"
        )) == (1, "cancelled", 0, None)
        assert tuple(db.q1(
            "SELECT status, updated_at FROM jobs WHERE id = 1"
        )) == ("cancelled", 2000.5)
        assert db.q1("SELECT status FROM messages WHERE job_id = 1")[0] == "cancelled"

        clock.now = 3000.0
        status, headers, data = json_request(port, "DELETE", target, tok=writer)
        assert api_ok(status, headers, data) == {"deleted": False}
        assert wakes == [1]
        assert tuple(db.q1(
            "SELECT status, updated_at FROM jobs WHERE id = 1"
        )) == ("cancelled", 2000.5)

        # A cancelled subscription can be enrolled again as a fresh row and job.
        clock.now = 4000.0
        status, headers, data = json_request(port, "POST", target, tok=writer)
        assert api_ok(status, headers, data) == {
            "id": 2,
            "sequence_key": "welcome",
            "contact_id": "123",
            "state": "active",
            "next_step": 0,
            "next_due_at": 4045.0,
            "reason": None,
        }
        assert wakes == [1, 1]
        assert snapshots[-1] == [(1, "cancelled"), (2, "active")]
        assert tuple(db.q1(
            "SELECT kind, status, due_at, dedupe_key, params FROM jobs "
            "WHERE dedupe_key = 'sequence:2:step:0'"
        )) == (
            "sequence_step",
            "pending",
            4045.0,
            "sequence:2:step:0",
            '{"position":0,"subscription_id":2}',
        )


def test_loopback_subscription_consent_and_eligibility_gating(db):
    writer = token(db, "writer", ("write",))
    create_contact(db, "200", {"username": "consent"}, now=1.0)
    with db.tx() as c:
        set_consent(c, "200", "out", now=2.0)
    create_contact(db, "300", {"username": "other", "optin": "in"}, now=1.0)
    create_contact(db, "400", {"username": "gone"}, now=1.0)
    delete_contact(db, "400", now=2.0)
    wakes = []
    with running(db, wake=lambda: wakes.append(1)) as (port, clock):
        for key, active in (("welcome", True), ("dormant", False), ("empty", True)):
            status, headers, data = json_request(
                port,
                "POST",
                SEQUENCES_PATH,
                tok=writer,
                payload=make_spec(key=key, name=key, active=active,
                                  steps=[{"delay_s": 10, "message": {"text": key}}]),
            )
            assert api_ok(status, headers, data, 201)["key"] == key
        with db.tx() as c:
            c.execute("DELETE FROM sequence_steps WHERE sequence_key = 'empty'")

        def post(contact_id, key="welcome"):
            path = CONTACT_SEQUENCE_PATH.format(
                contact_id=contact_id, sequence_key=key
            )
            return json_request(port, "POST", path, tok=writer)

        # Opted-out consent, missing targets and inactive/empty definitions fail cleanly.
        status, headers, data = post("200")
        assert_error(status, headers, data, 409, "conflict")
        status, headers, data = post("999")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = post("400")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = post("300", "absent")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = post("300", "dormant")
        assert_error(status, headers, data, 409, "conflict")
        status, headers, data = post("300", "empty")
        assert_error(status, headers, data, 409, "conflict")

        # Malformed IDs and sequence keys are 422; invalid keys keep pointer details.
        status, headers, data = post("bad%20id")
        assert_error(status, headers, data, 422, "invalid_sequence")
        status, headers, data = post("300", "bad%20key")
        assert_error(
            status, headers, data, 422, "invalid_sequence", details=None
        )
        assert any(
            item["path"] == "/key" and item["message"]
            for item in json_body(data)["error"]["details"]
        )
        status, headers, data = post("300", "x" * 41)
        assert_error(
            status, headers, data, 422, "invalid_sequence", details=None
        )

        assert wakes == []
        assert db.q1("SELECT COUNT(*) FROM sequence_subscriptions")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0

        # Explicit opt-in reopens future enrollment, and the route uses req.now.
        with db.tx() as c:
            set_consent(c, "200", "in", now=3.0)
        clock.now = 1234.5
        status, headers, data = post("200")
        assert api_ok(status, headers, data) == {
            "id": 1,
            "sequence_key": "welcome",
            "contact_id": "200",
            "state": "active",
            "next_step": 0,
            "next_due_at": 1244.5,
            "reason": None,
        }
        assert wakes == [1]


def test_loopback_subscription_auth_query_body_and_methods(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("write",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True
    create_contact(db, "123", {"username": "alice", "optin": "in"}, now=1.0)
    create_contact(db, "456", {"username": "bob", "optin": "in"}, now=1.0)
    wakes = []
    target = CONTACT_SEQUENCE_PATH.format(
        contact_id="123", sequence_key="welcome"
    )
    with running(db, wake=lambda: wakes.append(1)) as (port, clock):
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec()
        )
        assert api_ok(status, headers, data, 201)["key"] == "welcome"

        # Exact method set with Allow on wrong verbs.
        for method in ("GET", "PUT", "PATCH"):
            status, headers, data = json_request(port, method, target, tok=writer)
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "DELETE, POST"

        # Missing, invalid and revoked credentials are 401; read scope is 403.
        for method in ("POST", "DELETE"):
            status, headers, data = request(port, method, target)
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = request(
                port,
                method,
                target,
                headers={"Authorization": "Bearer invalid token"},
            )
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = json_request(
                port, method, target, tok=revoked, raw=b"{not-json"
            )
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = json_request(
                port, method, target, tok=reader, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # No query parameters and no request body on either mutation.
        for method in ("POST", "DELETE"):
            status, headers, data = request(
                port, method, target + "?foo=1", headers=auth(writer)
            )
            assert_error(status, headers, data, 422, "invalid_sequence")
            for raw in (b"{}", b'{"x":1}', b"null", b"[]", b" ", b"{not-json"):
                status, headers, data = json_request(
                    port, method, target, tok=writer, raw=raw
                )
                assert_error(status, headers, data, 422, "invalid_sequence")

        # Malformed URL parameters are 422 for both verbs and mutate nothing.
        for method in ("POST", "DELETE"):
            bad_contact = CONTACT_SEQUENCE_PATH.format(
                contact_id="bad%20id", sequence_key="welcome"
            )
            status, headers, data = request(
                port, method, bad_contact, headers=auth(writer)
            )
            assert_error(status, headers, data, 422, "invalid_sequence")
            bad_key = CONTACT_SEQUENCE_PATH.format(
                contact_id="123", sequence_key="bad%20key"
            )
            status, headers, data = request(
                port, method, bad_key, headers=auth(writer)
            )
            assert_error(
                status, headers, data, 422, "invalid_sequence", details=None
            )
            assert any(
                item["path"] == "/key"
                for item in json_body(data)["error"]["details"]
            )

        assert wakes == []
        assert db.q1("SELECT COUNT(*) FROM sequence_subscriptions")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0

        # Writer and admin both mutate through the real transactional route.
        status, headers, data = json_request(port, "POST", target, tok=writer)
        first = api_ok(status, headers, data)
        assert first["state"] == "active"
        assert wakes == [1]
        status, headers, data = json_request(port, "DELETE", target, tok=admin)
        assert api_ok(status, headers, data) == {"deleted": True}
        assert wakes == [1]

        other_target = CONTACT_SEQUENCE_PATH.format(
            contact_id="456", sequence_key="welcome"
        )
        status, headers, data = json_request(port, "POST", other_target, tok=admin)
        second = api_ok(status, headers, data)
        assert second["id"] == 2
        assert second["state"] == "active"
        assert wakes == [1, 1]
        status, headers, data = json_request(port, "DELETE", other_target, tok=writer)
        assert api_ok(status, headers, data) == {"deleted": True}
        assert wakes == [1, 1]
        assert [tuple(row) for row in db.q(
            "SELECT id, contact_id, state, next_due_at FROM sequence_subscriptions "
            "ORDER BY id"
        )] == [(1, "123", "cancelled", None), (2, "456", "cancelled", None)]


def test_loopback_dry_run_eligibility_steps_and_read_only(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    steps = make_spec()["steps"]
    dormant_steps = [{"delay_s": 5, "message": {"text": "Dormant"}}]

    for igsid in ("123", "200", "201", "202", "203"):
        create_contact(db, igsid, {"username": igsid}, now=1.0)
    delete_contact(db, "203", now=2.0)
    with db.tx() as c:
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? "
            "WHERE igsid IN ('123', '201', '202')",
            (999.0,),
        )
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid = '200'",
            (1000.0 - DM_WINDOW,),
        )
        c.execute(
            "INSERT INTO threads (contact_id, status, automation_paused_until, "
            "automation_paused_forever, created_at, updated_at) "
            "VALUES ('201', 'open', 1001.0, 0, 1.0, 1.0)"
        )
        set_consent(c, "202", "out", now=3.0)

    wakes = []
    watched = (
        "contacts", "contact_optins", "threads", "messages", "jobs",
        "sequence_subscriptions", "sequences", "sequence_steps",
    )

    def state():
        return {
            table: [tuple(row) for row in db.q(f"SELECT * FROM {table} ORDER BY 1")]
            for table in watched
        }

    with running(db, wake=lambda: wakes.append(1)) as (port, _):
        for key, active, seq_steps in (
            ("welcome", True, steps),
            ("dormant", False, dormant_steps),
        ):
            status, headers, data = json_request(
                port,
                "POST",
                SEQUENCES_PATH,
                tok=writer,
                payload=make_spec(key=key, name=key, active=active, steps=seq_steps),
            )
            assert api_ok(status, headers, data, 201)["steps"] == seq_steps

        before = state()

        def dry(contact_id, key="welcome"):
            return json_request(
                port,
                "POST",
                DRY_RUN_PATH.format(sequence_key=key),
                tok=reader,
                payload={"contact_id": contact_id},
            )

        status, headers, data = dry("123")
        result = api_ok(status, headers, data)
        assert list(result) == ["eligible", "steps"]
        assert result == {"eligible": True, "steps": steps}

        for contact_id in ("200", "201", "202"):
            status, headers, data = dry(contact_id)
            assert api_ok(status, headers, data) == {
                "eligible": False,
                "steps": steps,
            }

        status, headers, data = dry("123", "dormant")
        assert api_ok(status, headers, data) == {
            "eligible": False,
            "steps": dormant_steps,
        }

        status, headers, data = dry("123", "absent")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = dry("999")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = dry("203")
        assert_error(status, headers, data, 404, "not_found")

        status, headers, data = json_request(
            port,
            "POST",
            DRY_RUN_PATH.format(sequence_key="bad%20key"),
            tok=reader,
            payload={"contact_id": "123"},
        )
        err = assert_error(status, headers, data, 422, "invalid_sequence", details=None)
        assert "/key" in {item["path"] for item in err["details"]}

        assert wakes == []
        assert state() == before

        # One second inside the window opens eligibility again.
        with db.tx() as c:
            c.execute(
                "UPDATE contacts SET last_user_action_at = ? WHERE igsid = '200'",
                (1000.0 - DM_WINDOW + 1.0,),
            )
        baseline = state()
        assert api_ok(*dry("200")) == {"eligible": True, "steps": steps}
        assert state() == baseline

        # A finite pause ending at now no longer blocks; bad values fail closed.
        with db.tx() as c:
            c.execute(
                "UPDATE threads SET automation_paused_until = 1000.0 "
                "WHERE contact_id = '201'"
            )
        baseline = state()
        assert api_ok(*dry("201"))["eligible"] is True
        assert state() == baseline

        for until, forever, expected in (
            ("bad", 0, False),
            (None, 1, False),
        ):
            with db.tx() as c:
                c.execute(
                    "UPDATE threads SET automation_paused_until = ?, "
                    "automation_paused_forever = ? WHERE contact_id = '201'",
                    (until, forever),
                )
            baseline = state()
            assert api_ok(*dry("201"))["eligible"] is expected
            assert state() == baseline

        assert wakes == []


def test_loopback_dry_run_auth_query_body_and_method_validation(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("read",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True
    create_contact(db, "123", {"username": "alice"}, now=1.0)
    with db.tx() as c:
        c.execute(
            "UPDATE contacts SET last_user_action_at = 1000.0 WHERE igsid = '123'"
        )
        set_consent(c, "123", "in", now=2.0)
    steps = make_spec()["steps"]
    wakes = []
    with running(db, wake=lambda: wakes.append(1)) as (port, _):
        status, headers, data = json_request(
            port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec()
        )
        assert api_ok(status, headers, data, 201)["steps"] == steps
        target = DRY_RUN_PATH.format(sequence_key="welcome")

        for method in ("GET", "PUT", "DELETE", "PATCH"):
            status, headers, data = request(port, method, target, headers=auth(reader))
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "POST"

        status, headers, data = json_request(
            port, "POST", target, payload={"contact_id": "123"}
        )
        assert headers["www-authenticate"] == "Bearer"
        assert_error(status, headers, data, 401, "unauthorized")
        status, headers, data = request(
            port,
            "POST",
            target,
            headers={
                "Authorization": "Bearer invalid token",
                "Content-Type": "application/json",
            },
            body=b'{"contact_id":"123"}',
        )
        assert_error(status, headers, data, 401, "unauthorized")
        status, headers, data = json_request(
            port, "POST", target, tok=revoked, raw=b"{not-json"
        )
        assert headers["www-authenticate"] == "Bearer"
        assert_error(status, headers, data, 401, "unauthorized")

        # Every live token tier satisfies the read requirement.
        for tok in (reader, writer, admin):
            status, headers, data = json_request(
                port, "POST", target, tok=tok, payload={"contact_id": "123"}
            )
            assert api_ok(status, headers, data) == {
                "eligible": True,
                "steps": steps,
            }

        for query in ("foo=1", "contact_id=123"):
            status, headers, data = json_request(
                port,
                "POST",
                target + "?" + query,
                tok=reader,
                payload={"contact_id": "123"},
            )
            assert_error(status, headers, data, 422, "invalid_sequence")

        status, headers, data = json_request(port, "POST", target, tok=reader)
        assert_error(status, headers, data, 400, "invalid_json")
        for raw in (
            b"{not-json",
            b'{"contact_id":"123","contact_id":"456"}',
        ):
            status, headers, data = json_request(
                port, "POST", target, tok=reader, raw=raw
            )
            assert_error(status, headers, data, 400, "invalid_json")

        for payload in ([], "text", 1, None, True):
            status, headers, data = json_request(
                port, "POST", target, tok=reader, payload=payload
            )
            assert_error(
                status,
                headers,
                data,
                422,
                "invalid_sequence",
                details=[{"path": "", "message": "request body must be a JSON object"}],
            )

        for payload, path in (
            ({}, ""),
            ({"contact_id": 123}, "/contact_id"),
            ({"contact_id": None}, "/contact_id"),
            ({"contact_id": ["123"]}, "/contact_id"),
            ({"contact_id": "123", "extra": 1}, "/extra"),
            ({"contact_id": "bad"}, "/contact_id"),
            ({"contact_id": "1" * 26}, "/contact_id"),
        ):
            status, headers, data = json_request(
                port, "POST", target, tok=reader, payload=payload
            )
            err = assert_error(
                status, headers, data, 422, "invalid_sequence", details=None
            )
            assert path in {item["path"] for item in err["details"]}

        status, headers, data = json_request(
            port, "POST", target, tok=reader, payload={"contact_id": "999"}
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port,
            "POST",
            DRY_RUN_PATH.format(sequence_key="absent"),
            tok=reader,
            payload={"contact_id": "123"},
        )
        assert_error(status, headers, data, 404, "not_found")

        assert wakes == []
        assert db.q1("SELECT COUNT(*) FROM sequence_subscriptions")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 0


def test_sequences_say_how_many_people_are_in_them_and_can_be_sent_back(db):
    writer = token(db, "writer", ("read", "write"))
    with running(db) as (port, _):
        for key in ("alpha", "welcome"):
            api_ok(*json_request(port, "POST", SEQUENCES_PATH, tok=writer, payload=make_spec(key=key)), 201)
        for contact_id in ("123", "124", "125"):
            add_active_subscription(db, "welcome", contact_id)
        db.q("UPDATE sequence_subscriptions SET state = 'done' WHERE contact_id = '125'")

        listed = api_ok(*request(port, "GET", SEQUENCES_PATH, headers=auth(writer)))
        assert [(item["key"], item["active_subscribers"]) for item in listed] == [("alpha", 0), ("welcome", 2)]
        one = api_ok(*request(port, "GET", SEQUENCES_PATH + "/welcome", headers=auth(writer)))
        assert one == listed[1]

        saved = api_ok(*json_request(port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer,
                                     payload={**one, "name": "Renamed", "active_subscribers": 99}))
        assert saved == {**one, "name": "Renamed"}
        status, _, _ = json_request(port, "PUT", SEQUENCES_PATH + "/welcome", tok=writer,
                                    payload={**one, "subscribers": 1})
        assert status == 422


def test_sequences_of_one_person_active_first_then_newest(db):
    reader = token(db, "reader", ("read",))
    target = "/api/v1/contacts/{}/sequences"
    with running(db) as (port, _):
        for key in ("a", "b", "c"):
            save_sequence(db, make_spec(key=key, name=key.upper()), create=True)
        for key in ("a", "b", "c"):
            add_active_subscription(db, key, "123")
        add_active_subscription(db, "a", "124")
        db.q("UPDATE sequence_subscriptions SET state = 'done', next_due_at = NULL "
             "WHERE contact_id = '123' AND sequence_key <> 'a'")

        items = api_ok(*request(port, "GET", target.format("123"), headers=auth(reader)))
        assert [(item["sequence_key"], item["state"]) for item in items] == [
            ("a", "active"), ("c", "done"), ("b", "done")]
        assert items[0].items() >= {"contact_id": "123", "sequence_name": "A", "next_step": 1,
                                    "created_at": 10.0}.items()
        page = api_ok(*request(port, "GET", target.format("123") + "?limit=1&offset=1", headers=auth(reader)))
        assert page == items[1:2]

        for path, expected in ((target.format("999"), 404), (target.format("bad%20id"), 422),
                               (target.format("123") + "?limit=0", 422), (target.format("123") + "?x=1", 422)):
            assert request(port, "GET", path, headers=auth(reader))[0] == expected, path
        delete_contact(db, "124", now=20.0)
        assert request(port, "GET", target.format("124"), headers=auth(reader))[0] == 404
