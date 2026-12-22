"""Broadcast draft REST routes over real loopback HTTP."""
from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

from dmtrigger import contacts
from dmtrigger.api import Route, make_server
from dmtrigger.api_broadcasts import (
    BROADCAST_PATH,
    BROADCASTS_PATH,
    CANCEL_PATH,
    DRY_RUN_PATH,
    PAUSE_PATH,
    RESUME_PATH,
    SCHEDULE_PATH,
    broadcast_routes,
)
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.flow import DM_WINDOW
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1
_MISSING = object()
_EMPTY = object()
_BROADCAST_KEYS = {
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
NO_STATS = {"recipients": 0, "delivered": 0, "failed": 0, "unconfirmed": 0, "pending": 0}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_broadcasts.db")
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
        routes=broadcast_routes(),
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


def api_ok(status, headers, data, expected_status=200):
    assert status == expected_status
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json.loads(data.decode("utf-8"))
    assert list(payload) == ["ok", "data"]
    assert payload["ok"] is True
    return payload["data"]


def assert_error(
    status, headers, data, expected_status, expected_code, *, details=_EMPTY
):
    assert status == expected_status
    assert headers["content-type"] == "application/json; charset=utf-8"
    payload = json.loads(data.decode("utf-8"))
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


def base_spec(**extra):
    spec = {"name": "Spring", "message": {"text": "Hello {name}"}}
    spec.update(extra)
    return spec


def test_route_table_exposes_exact_broadcast_routes_and_scopes():
    routes = broadcast_routes()
    assert isinstance(routes, tuple)
    assert all(isinstance(route, Route) and callable(route.handler) for route in routes)
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", BROADCASTS_PATH, "read"),
        ("POST", BROADCASTS_PATH, "write"),
        ("GET", BROADCAST_PATH, "read"),
        ("PUT", BROADCAST_PATH, "write"),
        ("DELETE", BROADCAST_PATH, "write"),
        ("POST", DRY_RUN_PATH, "read"),
        ("POST", SCHEDULE_PATH, "write"),
        ("POST", PAUSE_PATH, "write"),
        ("POST", RESUME_PATH, "write"),
        ("POST", CANCEL_PATH, "write"),
    ]
    assert (
        BROADCASTS_PATH,
        BROADCAST_PATH,
        DRY_RUN_PATH,
        SCHEDULE_PATH,
        PAUSE_PATH,
        RESUME_PATH,
        CANCEL_PATH,
    ) == (
        "/api/v1/broadcasts",
        "/api/v1/broadcasts/{broadcast_id}",
        "/api/v1/broadcasts/{broadcast_id}/dry-run",
        "/api/v1/broadcasts/{broadcast_id}/schedule",
        "/api/v1/broadcasts/{broadcast_id}/pause",
        "/api/v1/broadcasts/{broadcast_id}/resume",
        "/api/v1/broadcasts/{broadcast_id}/cancel",
    )


def test_loopback_create_get_list_and_update_draft(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, clock):
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH, headers=auth(writer)
        )
        assert api_ok(status, headers, data) == []

        clock.now = 1000.25
        raw = base_spec(
            segment="vip",
            filters={"tags": ["beta", "beta"], "optin": "in"},
        )
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=raw
        )
        created = api_ok(status, headers, data, 201)
        assert set(created) == _BROADCAST_KEYS
        assert created == {
            "id": 1,
            "name": "Spring",
            "status": "draft",
            "spec": {
                "name": "Spring",
                "message": {"text": "Hello {name}"},
                "segment": "vip",
                "filters": {"tags": ["beta"], "optin": "in"},
            },
            "scheduled_at": None,
            "started_at": None,
            "finished_at": None,
            "stats": NO_STATS,
            "reason": None,
        }
        row = db.q1(
            "SELECT name, spec, status, created_at FROM broadcasts WHERE id = 1"
        )
        assert tuple(row)[0:1] + tuple(row)[2:4] == (
            "Spring",
            "draft",
            1000.25,
        )
        assert json.loads(row[1]) == created["spec"]

        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/1", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == created
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH, headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [created]

        for name in ("Beta", "Gamma"):
            status, headers, data = json_request(
                port, "POST", BROADCASTS_PATH, tok=writer,
                payload=base_spec(name=name),
            )
            assert api_ok(status, headers, data, 201)["id"] in (2, 3)

        status, headers, data = request(
            port, "GET", BROADCASTS_PATH, headers=auth(writer)
        )
        assert [b["id"] for b in api_ok(status, headers, data)] == [3, 2, 1]
        for query, expected in (
            ("limit=2&offset=1", [2, 1]),
            ("limit=001&offset=000", [3]),
            (f"offset={MAX_OFFSET}", []),
        ):
            status, headers, data = request(
                port, "GET", BROADCASTS_PATH + "?" + query, headers=auth(writer)
            )
            assert [b["id"] for b in api_ok(status, headers, data)] == expected

        replacement = {
            "name": "Summer",
            "message": {
                "text": "New text",
                "buttons": [{"title": "Open", "url": "https://example.com/a"}],
            },
        }
        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/1", tok=writer, payload=replacement
        )
        updated = api_ok(status, headers, data)
        assert updated["id"] == 1
        assert updated["name"] == "Summer"
        assert updated["status"] == "draft"
        assert updated["spec"] == replacement
        assert "segment" not in updated["spec"] and "filters" not in updated["spec"]
        assert tuple(db.q1("SELECT created_at FROM broadcasts WHERE id = 1")) == (
            1000.25,
        )
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/01", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == updated


def test_invalid_bodies_are_400_and_leave_drafts_unchanged(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        bad = base_spec(
            name=" ",
            message={"text": " ", "extra": 1},
            segment="bad key",
            filters={"optin": "maybe"},
        )
        bad["extra"] = True
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=bad
        )
        err = assert_error(
            status, headers, data, 400, "invalid_broadcast", details=None
        )
        assert {
            "/name",
            "/message/text",
            "/message/extra",
            "/segment",
            "/filters",
            "/extra",
        } <= {item["path"] for item in err["details"]}
        assert all(set(item) == {"path", "message"} for item in err["details"])

        for payload in ([], "text", 1, None, True):
            status, headers, data = json_request(
                port, "POST", BROADCASTS_PATH, tok=writer, payload=payload
            )
            assert_error(
                status,
                headers,
                data,
                400,
                "invalid_broadcast",
                details=[{"path": "", "message": "a broadcast must be a JSON object"}],
            )

        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec()
        )
        original = api_ok(status, headers, data, 201)

        partial = {"name": "Partial"}
        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/1", tok=writer, payload=partial
        )
        err = assert_error(
            status, headers, data, 400, "invalid_broadcast", details=None
        )
        assert any(
            item["path"] == "" and "message" in item["message"]
            for item in err["details"]
        )
        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/1", tok=writer,
            payload=base_spec(name=""),
        )
        err = assert_error(
            status, headers, data, 400, "invalid_broadcast", details=None
        )
        assert "/name" in {item["path"] for item in err["details"]}
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/1", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == original

        for method, target in (
            ("POST", BROADCASTS_PATH),
            ("PUT", BROADCAST_PATH.format(broadcast_id="1")),
        ):
            status, headers, data = json_request(
                port, method, target, tok=writer, raw=b"{not-json"
            )
            assert_error(status, headers, data, 400, "invalid_json")
            status, headers, data = json_request(
                port, method, target, tok=writer,
                raw=b'{"name":"A","name":"B"}',
            )
            assert_error(status, headers, data, 400, "invalid_json")
            status, headers, data = json_request(port, method, target, tok=writer)
            assert_error(status, headers, data, 400, "invalid_json")

        status, headers, data = request(
            port, "GET", BROADCASTS_PATH, headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [original]


def test_invalid_ids_queries_missing_and_frozen_conflict(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec()
        )
        original = api_ok(status, headers, data, 201)

        bad_ids = (
            "0",
            "-1",
            "abc",
            "1.5",
            "+1",
            "1%20",
            "%D9%A1",
            str(MAX_OFFSET + 1),
            "9" * 5000,
        )
        for bad_id in bad_ids:
            target = BROADCASTS_PATH + "/" + bad_id
            status, headers, data = request(
                port, "GET", target, headers=auth(writer)
            )
            assert_error(status, headers, data, 400, "invalid_broadcast")
            if bad_id != "9" * 5000:
                status, headers, data = json_request(
                    port, "PUT", target, tok=writer, payload=base_spec(name="New")
                )
                assert_error(status, headers, data, 400, "invalid_broadcast")
            assert b"5000" not in data

        invalid_queries = (
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=+1",
            "limit=1.0",
            "limit=abc",
            "limit=",
            "limit=" + "9" * 5000,
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "foo=1",
            "unknown=SECRET-VALUE",
        )
        for query in invalid_queries:
            status, headers, data = request(
                port,
                "GET",
                BROADCASTS_PATH + "?" + query,
                headers=auth(writer),
            )
            assert_error(status, headers, data, 400, "invalid_broadcast")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data

        for method, target, payload in (
            ("GET", BROADCASTS_PATH + "/1?foo=1", _MISSING),
            ("POST", BROADCASTS_PATH + "?foo=1", base_spec(name="Query")),
            ("PUT", BROADCASTS_PATH + "/1?foo=1", base_spec(name="Query")),
        ):
            extra = {} if payload is _MISSING else {"payload": payload}
            status, headers, data = json_request(
                port, method, target, tok=writer, **extra
            )
            assert_error(status, headers, data, 400, "invalid_broadcast")
            assert b"foo" not in data

        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/999", headers=auth(writer)
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/999", tok=writer,
            payload=base_spec(name="Missing"),
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH, headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [original]

        with db.tx() as c:
            c.execute("UPDATE broadcasts SET status = 'running', started_at = 1 WHERE id = 1")
        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/1", tok=writer,
            payload=base_spec(name="Frozen edit"),
        )
        assert_error(status, headers, data, 409, "conflict")
        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/1", headers=auth(writer)
        )
        stored = api_ok(status, headers, data)
        assert stored["name"] == "Spring" and stored["status"] == "running"
        assert stored["spec"] == original["spec"]

        status, headers, data = request(port, "DELETE", BROADCASTS_PATH + "/1", headers=auth(writer))
        assert_error(status, headers, data, 409, "conflict")
        with db.tx() as c:
            c.execute("UPDATE broadcasts SET status = 'done' WHERE id = 1")
        status, headers, data = request(port, "DELETE", BROADCASTS_PATH + "/1", headers=auth(writer))
        assert api_ok(status, headers, data) == {"deleted": True}
        for method in ("DELETE", "GET"):
            status, headers, data = request(port, method, BROADCASTS_PATH + "/1", headers=auth(writer))
            assert_error(status, headers, data, 404, "not_found")


def test_auth_scopes_and_method_sets(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("write",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True

    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec()
        )
        created = api_ok(status, headers, data, 201)

        operations = (
            ("GET", BROADCASTS_PATH),
            ("POST", BROADCASTS_PATH),
            ("GET", BROADCASTS_PATH + "/1"),
            ("PUT", BROADCASTS_PATH + "/1"),
        )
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

        for target in (BROADCASTS_PATH, BROADCASTS_PATH + "/1"):
            for tok in (reader, writer, admin):
                status, headers, data = request(
                    port, "GET", target, headers=auth(tok)
                )
                assert api_ok(status, headers, data) is not None

        for method, target in (
            ("POST", BROADCASTS_PATH),
            ("PUT", BROADCASTS_PATH + "/1"),
        ):
            status, headers, data = json_request(
                port, method, target, tok=reader, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        status, headers, data = json_request(
            port, "PUT", BROADCASTS_PATH + "/1", tok=admin,
            payload=base_spec(name="Admin edited"),
        )
        assert api_ok(status, headers, data)["name"] == "Admin edited"
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=admin,
            payload=base_spec(name="Admin created"),
        )
        assert api_ok(status, headers, data, 201)["id"] == 2

        for method, target, allow in (
            ("PUT", BROADCASTS_PATH, "GET, POST"),
            ("DELETE", BROADCASTS_PATH, "GET, POST"),
            ("POST", BROADCASTS_PATH + "/1", "DELETE, GET, PUT"),
            ("PATCH", BROADCASTS_PATH + "/1", "DELETE, GET, PUT"),
        ):
            status, headers, data = request(
                port, method, target, headers=auth(writer)
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == allow

        status, headers, data = request(
            port, "GET", BROADCASTS_PATH + "/1", headers=auth(reader)
        )
        assert api_ok(status, headers, data)["name"] == "Admin edited"
        assert created["id"] == 1


def _seed_dry_run_contacts(db, now=1000.0):
    with db.tx() as c:
        for igsid, action_at in (
            ("1", now - 100),
            ("2", now - 100),
            ("3", now - 100),
            ("4", now - DM_WINDOW),
            ("5", None),
            ("6", now - 100),
            ("7", now - 100),
            ("8", now - 100),
            ("9", now - 100),
        ):
            contacts.ensure_contact(c, igsid, action_at=action_at)
        for igsid, optin in (
            ("1", "in"),
            ("3", "out"),
            ("4", "in"),
            ("6", "in"),
            ("7", "in"),
            ("8", "in"),
            ("9", "in"),
        ):
            contacts.set_consent(c, igsid, optin, now=now - 500)
        c.execute("UPDATE contacts SET deleted_at = ? WHERE igsid = '9'", (now - 50,))
        c.execute("INSERT INTO tags (key, name) VALUES ('vip', 'VIP')")
        c.execute("INSERT INTO tags (key, name) VALUES ('gold', 'Gold')")
        for igsid, tag in (
            ("1", "vip"),
            ("1", "gold"),
            ("2", "vip"),
            ("2", "gold"),
            ("3", "vip"),
            ("6", "vip"),
            ("8", "gold"),
        ):
            c.execute(
                "INSERT INTO contact_tags (contact_id, tag_key, added_at) "
                "VALUES (?, ?, ?)",
                (igsid, tag, now - 100),
            )
        c.execute(
            "INSERT INTO threads (contact_id, status, automation_paused_forever, "
            "created_at, updated_at) VALUES ('6', 'open', 1, ?, ?)",
            (now - 50, now - 50),
        )
        c.execute(
            "INSERT INTO threads (contact_id, status, automation_paused_until, "
            "created_at, updated_at) VALUES ('7', 'open', ?, ?, ?)",
            (now + 200, now - 50, now - 50),
        )
        c.execute(
            "INSERT INTO threads (contact_id, status, automation_paused_until, "
            "created_at, updated_at) VALUES ('8', 'open', ?, ?, ?)",
            (now, now - 50, now - 50),
        )
        c.execute(
            "INSERT INTO segments (key, name, filters) VALUES (?, ?, ?)",
            ("vip", "VIP segment", json.dumps({"tags": ["vip"]})),
        )


def test_loopback_dry_run_counts_eligibility_without_mutating(db):
    writer = token(db, "writer", ("write",))
    reader = token(db, "reader", ("read",))
    _seed_dry_run_contacts(db)
    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec()
        )
        plain = api_ok(status, headers, data, 201)
        status, headers, data = json_request(
            port,
            "POST",
            BROADCASTS_PATH,
            tok=writer,
            payload=base_spec(segment="vip", filters={"tags": ["gold"]}),
        )
        filtered = api_ok(status, headers, data, 201)
        status, headers, data = json_request(
            port,
            "POST",
            BROADCASTS_PATH,
            tok=writer,
            payload=base_spec(segment="missing"),
        )
        missing_segment = api_ok(status, headers, data, 201)

        def snapshot():
            return (
                [tuple(r) for r in db.q("SELECT * FROM broadcasts ORDER BY id")],
                [tuple(r) for r in db.q("SELECT * FROM contacts ORDER BY igsid")],
                [tuple(r) for r in db.q("SELECT * FROM contact_optins ORDER BY contact_id")],
                db.q1("SELECT COUNT(*) FROM jobs")[0],
                db.q1("SELECT COUNT(*) FROM messages")[0],
                db.q1("SELECT COUNT(*) FROM sends")[0],
            )

        before = snapshot()
        target = DRY_RUN_PATH.format(broadcast_id=str(plain["id"]))
        status, headers, data = json_request(
            port, "POST", target, tok=reader
        )
        assert api_ok(status, headers, data) == {
            "matched": 8,
            "eligible": 2,
            "excluded": 6,
        }
        status, headers, data = json_request(
            port, "POST", target, tok=reader
        )
        assert api_ok(status, headers, data) == {
            "matched": 8,
            "eligible": 2,
            "excluded": 6,
        }

        status, headers, data = json_request(
            port,
            "POST",
            DRY_RUN_PATH.format(broadcast_id=str(filtered["id"])),
            tok=reader,
        )
        assert api_ok(status, headers, data) == {
            "matched": 2,
            "eligible": 1,
            "excluded": 1,
        }

        assert snapshot() == before

        status, headers, data = json_request(
            port,
            "POST",
            DRY_RUN_PATH.format(broadcast_id=str(missing_segment["id"])),
            tok=reader,
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "POST", DRY_RUN_PATH.format(broadcast_id="999"), tok=reader
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "POST", DRY_RUN_PATH.format(broadcast_id="0"), tok=reader
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")
        status, headers, data = json_request(
            port, "POST", target, tok=reader, payload={}
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")
        status, headers, data = json_request(
            port, "POST", target + "?foo=1", tok=reader
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")
        status, headers, data = request(port, "POST", target)
        assert_error(status, headers, data, 401, "unauthorized")
        assert snapshot() == before


def test_loopback_schedule_freezes_snapshot_and_enqueues_one_fanout(db):
    writer = token(db, "writer", ("write",))
    with db.tx() as c:
        c.execute("INSERT INTO segments (key, name, filters) VALUES (?, ?, ?)",
                  ("vip", "VIP", '{"tags":["vip"]}'))
    wakes = []
    with running(db, wake=lambda: wakes.append(1)) as (port, clock):
        clock.now = 1000.0
        raw = base_spec(
            segment="vip", filters={"tags": ["gold"], "optin": "in"}
        )
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=raw
        )
        draft = api_ok(status, headers, data, 201)
        target = SCHEDULE_PATH.format(broadcast_id=str(draft["id"]))

        status, headers, data = json_request(
            port, "POST", target, tok=writer, payload={"at": 1234.5}
        )
        scheduled = api_ok(status, headers, data, 202)
        assert set(scheduled) == _BROADCAST_KEYS
        assert scheduled == {
            "id": 1,
            "name": "Spring",
            "status": "scheduled",
            "spec": draft["spec"],
            "scheduled_at": 1234.5,
            "started_at": None,
            "finished_at": None,
            "stats": NO_STATS,
            "reason": None,
        }
        jobs = db.q(
            "SELECT flow_id, run_id, contact_id, kind, due_at, deadline_at, "
            "status, attempts, dedupe_key, priority, params, result FROM jobs"
        )
        assert len(jobs) == 1
        job = jobs[0]
        assert tuple(job[:11]) == (
            None,
            None,
            None,
            "broadcast_fanout",
            1234.5,
            None,
            "pending",
            0,
            "broadcast:1:fanout:start",
            5,
            '{"broadcast_id":1,"cursor":null}',
        )
        assert job[11] is None
        assert json.loads(job[10]) == {"broadcast_id": 1, "cursor": None}
        stored = db.q1("SELECT name, spec, status, created_at FROM broadcasts WHERE id = 1")
        assert stored[0] == "Spring"
        assert json.loads(stored[1]) == {
            **scheduled["spec"], "_audience": [{"tags": ["vip"]}, raw["filters"]],
        }
        assert stored[2] == "scheduled" and stored[3] == 1000.0
        assert len(wakes) == 1

        # Identical schedule replay is idempotent: same broadcast, one job.
        clock.now = 1100.0
        status, headers, data = json_request(
            port, "POST", target, tok=writer, payload={"at": 1234.5}
        )
        assert api_ok(status, headers, data, 202) == scheduled
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 1
        assert tuple(
            db.q1("SELECT due_at, updated_at FROM jobs WHERE dedupe_key = ?",
                  ("broadcast:1:fanout:start",))
        ) == (1234.5, 1000.0)

        # A different time moves the same job.
        for at in (1300, 1234.5):
            status, headers, data = json_request(
                port, "POST", target, tok=writer, payload={"at": at}
            )
            assert api_ok(status, headers, data, 202)["scheduled_at"] == at
            assert [tuple(row) for row in db.q("SELECT id, due_at FROM jobs")] == [(1, at)]

        # Invalid schedule bodies never enqueue work.
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec(name="Bad")
        )
        bad_id = api_ok(status, headers, data, 201)["id"]
        bad_target = SCHEDULE_PATH.format(broadcast_id=str(bad_id))
        for payload in (
            [],
            "text",
            1,
            None,
            True,
            {},
            {"at": True},
            {"at": "SECRET-VALUE"},
            {"at": None},
            {"at": [1]},
            {"at": 1, "extra": "SECRET-VALUE"},
            {"at": 1, "other": 2},
        ):
            status, headers, data = json_request(
                port, "POST", bad_target, tok=writer, payload=payload
            )
            err = assert_error(status, headers, data, 400, "invalid_broadcast", details=None)
            assert b"SECRET-VALUE" not in data
            assert all(set(item) == {"path", "message"} for item in err["details"])

        for raw_body in (b"{not-json", b'{"at":1,"at":2}'):
            status, headers, data = json_request(
                port, "POST", bad_target, tok=writer, raw=raw_body
            )
            assert_error(status, headers, data, 400, "invalid_json")
        status, headers, data = json_request(port, "POST", bad_target, tok=writer)
        assert_error(status, headers, data, 400, "invalid_json")
        assert db.q1("SELECT status FROM broadcasts WHERE id = ?", (bad_id,))[0] == "draft"
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 1

        status, headers, data = json_request(
            port,
            "POST",
            SCHEDULE_PATH.format(broadcast_id="999"),
            tok=writer,
            payload={"at": 1},
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port,
            "POST",
            SCHEDULE_PATH.format(broadcast_id="0"),
            tok=writer,
            payload={"at": 1},
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")
        status, headers, data = json_request(
            port, "POST", target + "?foo=1", tok=writer, payload={"at": 1234.5}
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")

        reader = token(db, "reader", ("read",))
        status, headers, data = json_request(
            port, "POST", target, tok=reader, payload={"at": 1234.5}
        )
        assert_error(status, headers, data, 403, "forbidden")


def _insert_job(
    db,
    *,
    kind,
    dedupe_key,
    params,
    status="pending",
    contact_id=None,
    due_at=1000.0,
):
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO jobs (flow_id, run_id, contact_id, kind, due_at, "
            "deadline_at, status, attempts, dedupe_key, priority, params, "
            "result, created_at, updated_at) "
            "VALUES (NULL, NULL, ?, ?, ?, NULL, ?, 0, ?, 5, ?, NULL, ?, ?)",
            (
                contact_id,
                kind,
                due_at,
                status,
                dedupe_key,
                json.dumps(params),
                due_at,
                due_at,
            ),
        )
        return int(cur.lastrowid)


def test_loopback_pause_resume_cancel_transitions_and_job_updates(db):
    writer = token(db, "writer", ("write",))
    reader = token(db, "reader", ("read",))
    wakes = []
    with running(db, wake=lambda: wakes.append(1)) as (port, clock):
        clock.now = 1000.0
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec()
        )
        draft = api_ok(status, headers, data, 201)
        schedule_target = SCHEDULE_PATH.format(broadcast_id="1")
        pause_target = PAUSE_PATH.format(broadcast_id="1")
        resume_target = RESUME_PATH.format(broadcast_id="1")
        cancel_target = CANCEL_PATH.format(broadcast_id="1")

        status, headers, data = json_request(
            port, "POST", schedule_target, tok=writer, payload={"at": 2000}
        )
        scheduled = api_ok(status, headers, data, 202)
        assert len(wakes) == 1

        # Draft cannot pause/resume; invalid transitions are conflicts.
        status, headers, data = json_request(port, "POST", pause_target, tok=writer)
        assert api_ok(status, headers, data)["status"] == "paused"
        status, headers, data = json_request(port, "POST", pause_target, tok=writer)
        assert api_ok(status, headers, data)["status"] == "paused"
        assert db.q1("SELECT status FROM jobs WHERE id = 1")[0] == "pending"

        status, headers, data = json_request(port, "POST", resume_target, tok=writer)
        resumed = api_ok(status, headers, data)
        assert resumed["status"] == "scheduled"
        assert resumed["scheduled_at"] == 2000
        assert resumed["started_at"] is None
        assert len(wakes) == 2
        status, headers, data = json_request(port, "POST", resume_target, tok=writer)
        assert api_ok(status, headers, data)["status"] == "scheduled"
        assert db.q1("SELECT status FROM jobs WHERE id = 1")[0] == "pending"

        # A started broadcast resumes to running, preserving started_at.
        with db.tx() as c:
            c.execute(
                "UPDATE broadcasts SET status = 'running', started_at = 1500.0 WHERE id = 1"
            )
        status, headers, data = json_request(port, "POST", pause_target, tok=writer)
        assert api_ok(status, headers, data)["status"] == "paused"
        status, headers, data = json_request(port, "POST", resume_target, tok=writer)
        running_row = api_ok(status, headers, data)
        assert running_row["status"] == "running"
        assert running_row["started_at"] == 1500.0

        # Prepare pending and in-flight broadcast work plus unrelated work.
        with db.tx() as c:
            contacts.ensure_contact(c, "50", action_at=900.0)
            contacts.set_consent(c, "50", "in", now=900.0)
            cur = c.execute(
                "INSERT INTO threads (contact_id, status, created_at, updated_at) "
                "VALUES ('50', 'open', 1000.0, 1000.0)"
            )
            thread_id = int(cur.lastrowid)
        send_job = _insert_job(
            db,
            kind="send_dm",
            dedupe_key="broadcast:1:send:50",
            params={
                "text": "Hello",
                "buttons": [],
                "author_type": "automation",
                "broadcast_id": 1,
            },
            contact_id="50",
        )
        unrelated_job = _insert_job(
            db,
            kind="broadcast_fanout",
            dedupe_key="broadcast:2:fanout:start",
            params={"broadcast_id": 2, "cursor": None},
        )
        sending_job = _insert_job(
            db,
            kind="send_dm",
            dedupe_key="broadcast:1:send:51",
            params={"broadcast_id": 1, "text": "In flight"},
            status="sending",
            contact_id="50",
        )
        with db.tx() as c:
            c.execute(
                "INSERT INTO messages (thread_id, direction, author_type, payload, "
                "external_id, job_id, text, status, created_at) "
                "VALUES (?, 'out', 'automation', '{}', NULL, ?, 'Hello', 'queued', 1000.0)",
                (thread_id, send_job),
            )
            c.execute(
                "INSERT INTO messages (thread_id, direction, author_type, payload, "
                "external_id, job_id, text, status, created_at) "
                "VALUES (?, 'out', 'automation', '{}', NULL, ?, 'Other', 'queued', 1000.0)",
                (thread_id, unrelated_job),
            )

        status, headers, data = json_request(port, "POST", pause_target, tok=writer)
        assert api_ok(status, headers, data)["status"] == "paused"
        assert tuple(db.q1("SELECT status FROM jobs WHERE id = ?", (send_job,))) == (
            "pending",
        )
        assert tuple(db.q1("SELECT status FROM jobs WHERE id = 1")) == ("pending",)

        clock.now = 1500.0
        status, headers, data = json_request(port, "POST", cancel_target, tok=writer)
        cancelled = api_ok(status, headers, data)
        assert cancelled["status"] == "cancelled"
        assert cancelled["finished_at"] == 1500.0
        assert cancelled["scheduled_at"] == 2000
        assert cancelled["started_at"] == 1500.0
        assert [r[0] for r in db.q("SELECT status FROM jobs ORDER BY id")] == [
            "cancelled",
            "cancelled",
            "pending",
            "sending",
        ]
        assert tuple(db.q1("SELECT status FROM jobs WHERE id = 1")) == ("cancelled",)
        assert tuple(db.q1("SELECT status FROM jobs WHERE id = ?", (send_job,))) == (
            "cancelled",
        )
        assert tuple(
            db.q1("SELECT status FROM jobs WHERE id = ?", (unrelated_job,))
        ) == ("pending",)
        assert tuple(
            db.q1("SELECT status FROM jobs WHERE id = ?", (sending_job,))
        ) == ("sending",)
        assert [r[0] for r in db.q("SELECT status FROM messages ORDER BY id")] == [
            "cancelled",
            "queued",
        ]

        clock.now = 1600.0
        status, headers, data = json_request(port, "POST", cancel_target, tok=writer)
        again = api_ok(status, headers, data)
        assert again == cancelled
        assert again["finished_at"] == 1500.0

        for target, payload in (
            (pause_target, None),
            (resume_target, None),
            (schedule_target, {"at": 2000}),
        ):
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, "POST", target, tok=writer, **extra
            )
            assert_error(status, headers, data, 409, "conflict")

        # Drafts can be cancelled; done/failed are terminal conflicts.
        status, headers, data = json_request(
            port, "POST", BROADCASTS_PATH, tok=writer, payload=base_spec(name="Other")
        )
        other_id = api_ok(status, headers, data, 201)["id"]
        other_pause = PAUSE_PATH.format(broadcast_id=str(other_id))
        other_resume = RESUME_PATH.format(broadcast_id=str(other_id))
        other_cancel = CANCEL_PATH.format(broadcast_id=str(other_id))
        for target, extra in (
            (other_pause, {}),
            (other_resume, {}),
        ):
            status, headers, data = json_request(
                port, "POST", target, tok=writer, **extra
            )
            assert_error(status, headers, data, 409, "conflict")
        clock.now = 1600.0
        status, headers, data = json_request(
            port, "POST", other_cancel, tok=writer
        )
        other = api_ok(status, headers, data)
        assert other["status"] == "cancelled"
        assert other["finished_at"] == 1600.0
        status, headers, data = json_request(
            port, "POST", other_cancel, tok=writer
        )
        assert api_ok(status, headers, data) == other

        for status_value in ("done", "failed"):
            with db.tx() as c:
                c.execute(
                    "UPDATE broadcasts SET status = ? WHERE id = ?",
                    (status_value, other_id),
                )
            for target in (other_pause, other_resume, other_cancel):
                status, headers, data = json_request(
                    port, "POST", target, tok=writer
                )
                assert_error(status, headers, data, 409, "conflict")

        # Validation, auth, missing rows and unexpected bodies/queries.
        status, headers, data = json_request(
            port, "POST", PAUSE_PATH.format(broadcast_id="999"), tok=writer
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "POST", RESUME_PATH.format(broadcast_id="999"), tok=writer
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "POST", CANCEL_PATH.format(broadcast_id="999"), tok=writer
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "POST", PAUSE_PATH.format(broadcast_id="abc"), tok=writer
        )
        assert_error(status, headers, data, 400, "invalid_broadcast")
        for target in (pause_target, resume_target, cancel_target):
            status, headers, data = json_request(
                port, "POST", target, tok=writer, payload={}
            )
            assert_error(status, headers, data, 400, "invalid_broadcast")
            status, headers, data = json_request(
                port, "POST", target + "?foo=1", tok=writer
            )
            assert_error(status, headers, data, 400, "invalid_broadcast")
            status, headers, data = json_request(port, "POST", target, tok=reader)
            assert_error(status, headers, data, 403, "forbidden")

        # Control routes only accept POST.
        for target in (pause_target, resume_target, cancel_target, schedule_target):
            for method in ("GET", "PUT", "PATCH", "DELETE"):
                status, headers, data = request(port, method, target, headers=auth(writer))
                assert_error(status, headers, data, 405, "method_not_allowed")
                assert headers.get("allow") == "POST"
        assert draft["status"] == "draft"
