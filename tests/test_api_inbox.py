from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading

import pytest
from conftest import silent

from dmtrigger import api_inbox
from dmtrigger.api import APIError, Headers, Request, make_server
from dmtrigger.api_inbox import inbox_routes
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contacts import (
    create_contact,
    delete_contact,
    ensure_contact,
    set_consent,
)
from dmtrigger.flow import DM_WINDOW
from dmtrigger.inbox import create_thread, record_inbound, update_thread
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1
LONG_DIGITS = "9" * 5000


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_inbox.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",)):
    return create_token(db, name, list(scopes), now=10.0)


def auth(tok):
    return {"Authorization": "Bearer " + tok["token"]}


@contextlib.contextmanager
def running(db, *, origins=()):
    clock = Clock()
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: None,
        origins=origins,
        clock=clock,
        routes=inbox_routes(),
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


def json_body(data):
    return json.loads(data.decode("utf-8"))


def json_request(
    port, method, target, *, tok=None, payload=None, raw=None, extra_headers=None
):
    headers = {}
    if tok is not None:
        headers.update(auth(tok))
    if extra_headers:
        headers.update(extra_headers)
    if raw is not None:
        body = raw
    else:
        body = json.dumps(payload).encode("utf-8")
    headers["Content-Type"] = "application/json"
    return request(port, method, target, headers=headers, body=body)


def raw_http_request(port, method, target, *, header_lines=(), body=b"", timeout=5):
    """Send a request with explicit header lines (duplicates and raw bytes)."""
    head = [
        f"{method} {target} HTTP/1.1",
        f"Host: 127.0.0.1:{port}",
        "Connection: close",
        f"Content-Length: {len(body)}",
    ]
    head.extend(header_lines)
    encoded = ("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body
    chunks = []
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(encoded)
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    raw_head, _, data = raw.partition(b"\r\n\r\n")
    lines = raw_head.split(b"\r\n")
    status = int(lines[0].split(b" ", 2)[1])
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(b":")
        headers[name.decode("latin-1").lower()] = value.decode("latin-1").strip()
    return status, headers, data


def assert_error(status, headers, data, expected_status, expected_code):
    assert status == expected_status
    assert headers["content-type"].startswith("application/json")
    payload = json_body(data)
    assert payload["ok"] is False
    err = payload["error"]
    assert err["code"] == expected_code
    assert isinstance(err["message"], str) and err["message"]
    assert err["details"] == []
    return payload


def add_contact(
    db, igsid, *, at=1.0, action_at=None, optin=None
):
    create_contact(
        db, igsid, {"optin": optin} if optin is not None else {}, now=at
    )
    if action_at is not None:
        with db.tx() as c:
            ensure_contact(c, igsid, action_at=action_at)


def add_run(
    db,
    run_id,
    igsid,
    state,
    *,
    data="{}",
    next_due_at=None,
    updated_at=1.0,
):
    with db.tx() as c:
        if c.execute("SELECT 1 FROM flow_defs WHERE id='flow1'").fetchone() is None:
            c.execute(
                "INSERT INTO flow_defs (id, name, draft, active_version, "
                "created_at, updated_at) VALUES ('flow1', 'Flow', '{}', NULL, 1.0, 1.0)"
            )
            c.execute(
                "INSERT INTO flow_versions (flow_id, version, spec, created_at) "
                "VALUES ('flow1', 1, '{}', 1.0)"
            )
            c.execute(
                "UPDATE flow_defs SET active_version = 1 WHERE id = 'flow1'"
            )
        c.execute(
            "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, trigger_id,"
            " source_event_id, source, current_node, state, data, seed, steps, depth,"
            " next_due_at, error, created_at, updated_at)"
            " VALUES (?, 'flow1', 1, ?, NULL, ?, 'test', NULL, ?, ?, ?, 0, 0, ?, NULL, 1.0, ?)",
            (
                run_id,
                igsid,
                f"evt:{run_id}",
                state,
                data,
                run_id,
                next_due_at,
                updated_at,
            ),
        )


def thread_row(db, thread_id):
    row = db.q1("SELECT * FROM threads WHERE id=?", (thread_id,))
    return None if row is None else tuple(row)


def run_row(db, run_id):
    row = db.q1("SELECT * FROM flow_runs WHERE id=?", (run_id,))
    return None if row is None else tuple(row)


def add_job(
    db,
    job_id,
    run_id,
    igsid,
    kind,
    status,
    *,
    dedupe_key,
    due_at=50.0,
    params="{}",
    updated_at=1.0,
):
    with db.tx() as c:
        c.execute(
            "INSERT INTO jobs (id, flow_id, run_id, contact_id, kind, due_at, deadline_at,"
            " status, attempts, dedupe_key, priority, params, result, created_at, updated_at)"
            " VALUES (?, NULL, ?, ?, ?, ?, NULL, ?, 0, ?, 5, ?, NULL, 1.0, ?)",
            (
                job_id,
                run_id,
                igsid,
                kind,
                due_at,
                status,
                dedupe_key,
                params,
                updated_at,
            ),
        )


def test_inbox_routes_export_only_the_documented_routes():
    routes = inbox_routes()
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", "/api/v1/inbox/threads", "read"),
        ("POST", "/api/v1/inbox/threads", "operator"),
        ("GET", "/api/v1/inbox/threads/{thread_id}", "read"),
        ("PATCH", "/api/v1/inbox/threads/{thread_id}", "operator"),
        ("GET", "/api/v1/inbox/threads/{thread_id}/messages", "read"),
        ("POST", "/api/v1/inbox/threads/{thread_id}/messages", "operator"),
        ("POST", "/api/v1/inbox/threads/{thread_id}/pause", "operator"),
        ("POST", "/api/v1/inbox/threads/{thread_id}/resume", "operator"),
        ("GET", "/api/v1/inbox/threads/{thread_id}/notes", "read"),
        ("POST", "/api/v1/inbox/threads/{thread_id}/notes", "operator"),
    ]


def test_scope_auth_and_revocation(db):
    add_contact(db, "1", action_at=900.0)
    add_contact(db, "2")
    tid = create_thread(db, "1", now=100.0)["id"]
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("read",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True

    with running(db) as (port, _):
        for method, target in (
            ("GET", "/api/v1/inbox/threads"),
            ("POST", "/api/v1/inbox/threads"),
            ("GET", f"/api/v1/inbox/threads/{tid}"),
            ("PATCH", f"/api/v1/inbox/threads/{tid}"),
            ("GET", f"/api/v1/inbox/threads/{tid}/messages"),
            ("POST", f"/api/v1/inbox/threads/{tid}/messages"),
            ("POST", f"/api/v1/inbox/threads/{tid}/pause"),
            ("POST", f"/api/v1/inbox/threads/{tid}/resume"),
            ("GET", f"/api/v1/inbox/threads/{tid}/notes"),
            ("POST", f"/api/v1/inbox/threads/{tid}/notes"),
        ):
            status, headers, data = request(port, method, target)
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

        # A live read token cannot use write routes, even with malformed JSON.
        for method, target in (
            ("POST", "/api/v1/inbox/threads"),
            ("PATCH", f"/api/v1/inbox/threads/{tid}"),
            ("POST", f"/api/v1/inbox/threads/{tid}/messages"),
            ("POST", f"/api/v1/inbox/threads/{tid}/pause"),
            ("POST", f"/api/v1/inbox/threads/{tid}/resume"),
            ("POST", f"/api/v1/inbox/threads/{tid}/notes"),
        ):
            status, headers, data = json_request(
                port, method, target, tok=read, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Read scope works for all GET routes; write implies read.
        for tok in (read, write, admin):
            status, _, data = request(
                port, "GET", "/api/v1/inbox/threads", headers=auth(tok)
            )
            assert status == 200 and json_body(data)["ok"] is True
            status, _, data = request(
                port, "GET", f"/api/v1/inbox/threads/{tid}", headers=auth(tok)
            )
            assert status == 200 and json_body(data)["data"]["id"] == tid
            status, _, data = request(
                port, "GET",
                f"/api/v1/inbox/threads/{tid}/messages",
                headers=auth(tok),
            )
            assert status == 200 and json_body(data) == {"ok": True, "data": []}
            status, _, data = request(
                port, "GET",
                f"/api/v1/inbox/threads/{tid}/notes",
                headers=auth(tok),
            )
            assert status == 200 and json_body(data) == {"ok": True, "data": []}

        status, _, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads",
            tok=write,
            payload={"contact_id": "2"},
        )
        assert status == 201 and json_body(data)["data"]["contact_id"] == "2"
        status, _, data = json_request(
            port,
            "PATCH",
            f"/api/v1/inbox/threads/{tid}",
            tok=admin,
            payload={"status": "closed"},
        )
        assert status == 200 and json_body(data)["data"]["status"] == "closed"

        # Every write-capable scope can use the reply, takeover and note routes.
        for tok, suffix in ((write, "w"), (admin, "a")):
            status, _, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{tid}/messages",
                tok=tok,
                payload={"text": "hello"},
                extra_headers={"Idempotency-Key": "auth-" + suffix},
            )
            assert status == 202
            assert json_body(data)["data"]["direction"] == "out"
            status, _, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{tid}/pause",
                tok=tok,
                payload={"until": 2000.0},
            )
            assert status == 200
            assert json_body(data)["data"]["automation_paused_until"] == 2000.0
            status, _, data = request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{tid}/resume",
                headers=auth(tok),
            )
            assert status == 200
            assert json_body(data)["data"]["automation_paused_forever"] is False
            status, _, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{tid}/notes",
                tok=tok,
                payload={"body": "scope " + suffix},
            )
            assert status == 201
            assert json_body(data)["data"]["body"] == "scope " + suffix

        status, _, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{tid}/notes",
            headers=auth(read),
        )
        assert status == 200 and [
            note["body"] for note in json_body(data)["data"]
        ] == ["scope w", "scope a"]

        # Revocation is still 401, not 403.
        status, headers, data = request(
            port, "GET", "/api/v1/inbox/threads", headers=auth(revoked)
        )
        assert "www-authenticate" in headers
        assert_error(status, headers, data, 401, "unauthorized")


def test_create_thread_exact_shape_repeat_and_invalid_bodies(db):
    add_contact(db, "201")
    add_contact(db, "202")
    add_contact(db, "203")
    delete_contact(db, "203", now=2.0)
    write = token(db, "writer", ("write",))

    with running(db) as (port, clock):
        clock.now = 500.0
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads",
            tok=write,
            payload={"contact_id": "201"},
        )
        assert status == 201
        assert headers["content-type"].startswith("application/json")
        created = {
            "id": 1,
            **silent("201"),
            "contact_id": "201",
            "status": "open",
            "assignee": None,
            "automation_paused_until": None,
            "automation_paused_forever": False,
            "created_at": 500.0,
            "updated_at": 500.0,
        }
        assert json_body(data) == {"ok": True, "data": created}

        # A repeat for the same contact conflicts without mutating the thread.
        clock.now = 600.0
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads",
            tok=write,
            payload={"contact_id": "201"},
        )
        assert_error(status, headers, data, 409, "conflict")
        assert b"201" not in data
        assert db.q1("SELECT COUNT(*) FROM threads")[0] == 1
        assert db.q1("SELECT updated_at FROM threads WHERE id=1")[0] == 500.0

        # A thread created by inbound history also blocks explicit creation.
        with db.tx() as c:
            assert record_inbound(
                c, "202", external_id="dm:seed", text="hi", now=400.0
            ) is True
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads",
            tok=write,
            payload={"contact_id": "202"},
        )
        assert_error(status, headers, data, 409, "conflict")
        assert db.q1("SELECT COUNT(*) FROM threads")[0] == 2
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 1

        # Missing and tombstoned contacts are not resurrected.
        for contact_id in ("999", "203"):
            status, headers, data = json_request(
                port,
                "POST",
                "/api/v1/inbox/threads",
                tok=write,
                payload={"contact_id": contact_id},
            )
            assert_error(status, headers, data, 404, "not_found")
        assert db.q1(
            "SELECT COUNT(*) FROM threads WHERE contact_id='203'"
        )[0] == 0

        # Unknown query parameters are rejected before any body handling.
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads?foo=SECRET-QUERY",
            tok=write,
            payload={"contact_id": "201"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-QUERY" not in data

        before = db.q1("SELECT COUNT(*) FROM threads")[0]
        bad_payloads = [
            {},
            {"contact_id": 201},
            {"contact_id": None},
            {"contact_id": True},
            {"contact_id": ["201"]},
            {"contact_id": {"id": "201"}},
            {"contact_id": ""},
            {"contact_id": "bad id"},
            {"contact_id": "201 "},
            {"contact_id": "9" * 26},
            {"contact_id": "\u0661"},
            {"contact_id": "201", "extra": "SECRET-INPUT"},
            {"contact_id": "201", "contact": "SECRET-INPUT"},
        ]
        for payload in bad_payloads:
            status, headers, data = json_request(
                port,
                "POST",
                "/api/v1/inbox/threads",
                tok=write,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-INPUT" not in data

        for raw in (b"[]", b"null", b'"201"', b"123", b"true"):
            status, headers, data = json_request(
                port, "POST", "/api/v1/inbox/threads", tok=write, raw=raw
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        for raw in (
            b"",
            b"{not-json",
            b'{"contact_id":"201","contact_id":"202"}',
        ):
            status, headers, data = json_request(
                port, "POST", "/api/v1/inbox/threads", tok=write, raw=raw
            )
            assert_error(status, headers, data, 400, "invalid_json")

        assert db.q1("SELECT COUNT(*) FROM threads")[0] == before
        assert db.q1("SELECT updated_at FROM threads WHERE id=1")[0] == 500.0


def test_list_threads_filters_order_pagination_and_history(db):
    for igsid in ("401", "402", "403", "404", "405"):
        add_contact(db, igsid)
    t1 = create_thread(db, "401", now=10.0)["id"]
    t2 = create_thread(db, "402", now=20.0)["id"]
    t3 = create_thread(db, "403", now=30.0)["id"]
    t4 = create_thread(db, "404", now=40.0)["id"]
    t5 = create_thread(db, "405", now=50.0)["id"]
    update_thread(db, t1, {"status": "closed", "assignee": "alice"}, now=200.0)
    update_thread(db, t2, {"status": "open", "assignee": "alice"}, now=150.0)
    update_thread(db, t3, {"status": "closed", "assignee": "bob"}, now=150.0)
    update_thread(db, t4, {"status": "snoozed", "assignee": None}, now=300.0)
    delete_contact(db, "401", now=400.0)
    read = token(db, "reader", ("read",))

    with running(db) as (port, _):
        def list_threads(query=""):
            target = "/api/v1/inbox/threads" + (("?" + query) if query else "")
            status, headers, data = request(
                port, "GET", target, headers=auth(read)
            )
            if status != 200:
                return status, headers, data
            body = json_body(data)
            assert body["ok"] is True
            return status, headers, [t["id"] for t in body["data"]]

        status, headers, data = request(
            port, "GET", "/api/v1/inbox/threads", headers=auth(read)
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        body = json_body(data)
        assert body["ok"] is True
        assert [t["id"] for t in body["data"]] == [t4, t1, t3, t2, t5]
        historical = {
            "id": t1,
            **silent("401"),
            "contact_id": "401",
            "status": "closed",
            "assignee": "alice",
            "automation_paused_until": None,
            "automation_paused_forever": False,
            "created_at": 10.0,
            "updated_at": 200.0,
        }
        assert body["data"][1] == historical

        status, _, data = request(
            port, "GET", f"/api/v1/inbox/threads/{t1}", headers=auth(read)
        )
        assert status == 200 and json_body(data)["data"] == historical
        status, _, data = request(
            port, "GET", f"/api/v1/inbox/threads/{t1}/messages", headers=auth(read)
        )
        assert status == 200 and json_body(data) == {"ok": True, "data": []}

        expected = {
            "": [t4, t1, t3, t2, t5],
            "status=closed": [t1, t3],
            "status=open": [t2, t5],
            "status=snoozed": [t4],
            "limit=2": [t4, t1],
            "limit=2&offset=2": [t3, t2],
            "limit=2&offset=4": [t5],
            "limit=200": [t4, t1, t3, t2, t5],
            f"offset={MAX_OFFSET}": [],
            "limit=001&offset=000": [t4],
            "status=closed&limit=1&offset=1": [t3],
            "q=": [t4, t1, t3, t2, t5],
            "q=nobody": [],
            "needs_reply=true": [],
            "needs_reply=false&limit=1": [t4],
            "contact_id=401": [t1],
            "contact_id=401&status=open": [],
            "contact_id=999": [],
        }
        for query, ids in expected.items():
            status, _, got = list_threads(query)
            assert status == 200 and got == ids

        invalid_queries = [
            "status=",
            "status=OPEN",
            "status=pending",
            "status=%20open",
            "assignee=alice",
            "needs_reply=",
            "needs_reply=1",
            "needs_reply=TRUE",
            "contact_id=",
            "contact_id=abc",
            "q=" + "a" * 121,
            "foo=1",
            "unknown=SECRET-VALUE",
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=+1",
            "limit=1.0",
            "limit=1e2",
            "limit=abc",
            "limit=",
            "limit=%D9%A1",
            "limit=" + LONG_DIGITS,
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "offset=" + LONG_DIGITS,
            "status=closed&unknown=SECRET-VALUE",
        ]
        for query in invalid_queries:
            status, headers, data = list_threads(query)
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data


def test_get_and_patch_thread_contract_errors_and_history(db):
    add_contact(db, "501")
    tid = create_thread(db, "501", now=100.0)["id"]
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))

    with running(db) as (port, clock):
        status, headers, data = request(
            port, "GET", f"/api/v1/inbox/threads/{tid}", headers=auth(read)
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        original = {
            "id": tid,
            **silent("501"),
            "contact_id": "501",
            "status": "open",
            "assignee": None,
            "automation_paused_until": None,
            "automation_paused_forever": False,
            "created_at": 100.0,
            "updated_at": 100.0,
        }
        assert json_body(data) == {"ok": True, "data": original}

        # Leading zeroes parse as the same bounded ASCII decimal id.
        status, _, data = request(
            port, "GET", f"/api/v1/inbox/threads/{tid:03d}", headers=auth(read)
        )
        assert status == 200 and json_body(data)["data"] == original

        status, headers, data = request(
            port, "GET", "/api/v1/inbox/threads/999", headers=auth(read)
        )
        assert_error(status, headers, data, 404, "not_found")

        status, headers, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{tid}?foo=SECRET-QUERY",
            headers=auth(read),
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-QUERY" not in data

        clock.now = 150.0
        status, _, data = json_request(
            port,
            "PATCH",
            f"/api/v1/inbox/threads/{tid}",
            tok=write,
            payload={"status": "closed", "assignee": "alice"},
        )
        assert status == 200
        updated = json_body(data)["data"]
        assert updated == {
            **original,
            "status": "closed",
            "assignee": "alice",
            "updated_at": 150.0,
        }

        # Earlier timestamps still patch fields without pulling activity back.
        clock.now = 120.0
        status, _, data = json_request(
            port,
            "PATCH",
            f"/api/v1/inbox/threads/{tid}",
            tok=write,
            payload={"assignee": "bob"},
        )
        assert status == 200
        assert json_body(data)["data"] == {
            **updated,
            "assignee": "bob",
        }

        # Empty and same-value patches return the unchanged thread.
        before_row = thread_row(db, tid)
        clock.now = 200.0
        for payload in ({}, {"status": "closed", "assignee": "bob"}):
            status, _, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{tid}",
                tok=write,
                payload=payload,
            )
            assert status == 200
            assert json_body(data)["data"]["updated_at"] == 150.0
            assert thread_row(db, tid) == before_row

        # Unknown query keys and invalid patch shapes never write.
        for payload, marker in (
            ({"status": "open"}, b"SECRET-QUERY"),
        ):
            status, headers, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{tid}?foo=SECRET-QUERY",
                tok=write,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert marker not in data
            assert thread_row(db, tid) == before_row

        bad_payloads = [
            {"contact_id": "501"},
            {"id": 1},
            {"updated_at": 1},
            {"created_at": 1},
            {"status": "open", "extra": "SECRET-INPUT"},
            {"status": ""},
            {"status": "OPEN"},
            {"status": "pending"},
            {"status": " open"},
            {"status": None},
            {"status": 1},
            {"status": True},
            {"status": ["open"]},
            {"status": {"x": "open"}},
            {"assignee": 1},
            {"assignee": True},
            {"assignee": ["ops"]},
            {"assignee": {"x": "ops"}},
            {"assignee": "a" * 121},
            {"assignee": "bad\nname"},
            {"assignee": "bad\x00"},
            {"assignee": "bad\ud800"},
            {"status": "open", "assignee": "bad\nname"},
        ]
        for payload in bad_payloads:
            status, headers, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{tid}",
                tok=write,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-INPUT" not in data
            assert thread_row(db, tid) == before_row

        for raw in (b"[]", b"null", b'"status"', b"1"):
            status, headers, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{tid}",
                tok=write,
                raw=raw,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert thread_row(db, tid) == before_row

        for raw in (
            b"",
            b"{not-json",
            b'{"status":"open","status":"closed"}',
        ):
            status, headers, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{tid}",
                tok=write,
                raw=raw,
            )
            assert_error(status, headers, data, 400, "invalid_json")
            assert thread_row(db, tid) == before_row

        status, headers, data = json_request(
            port,
            "PATCH",
            "/api/v1/inbox/threads/999",
            tok=write,
            payload={"status": "open"},
        )
        assert_error(status, headers, data, 404, "not_found")

        # Historical threads remain readable and patchable after deletion.
        delete_contact(db, "501", now=500.0)
        status, _, data = request(
            port, "GET", f"/api/v1/inbox/threads/{tid}", headers=auth(read)
        )
        assert status == 200 and json_body(data)["data"]["contact_id"] == "501"
        clock.now = 600.0
        status, _, data = json_request(
            port,
            "PATCH",
            f"/api/v1/inbox/threads/{tid}",
            tok=write,
            payload={"status": "snoozed", "assignee": None},
        )
        assert status == 200
        assert json_body(data)["data"]["status"] == "snoozed"
        assert json_body(data)["data"]["assignee"] is None
        assert json_body(data)["data"]["updated_at"] == 600.0


def test_list_messages_pagination_after_shape_and_history(db):
    add_contact(db, "601")
    add_contact(db, "602")
    t1 = create_thread(db, "601", now=10.0)["id"]
    t2 = create_thread(db, "602", now=10.0)["id"]
    with db.tx() as c:
        c.execute(
            "INSERT INTO messages (thread_id, direction, author_type, payload, "
            "external_id, job_id, text, status, created_at) "
            "VALUES (?, 'out', 'automation', '{}', NULL, NULL, ?, 'delivered', ?)",
            (t1, "auto", 100.0),
        )
    for i in range(1, 6):
        with db.tx() as c:
            assert record_inbound(
                c, "601", external_id=f"dm:{i}", text=f"m{i}", now=100.0 + i
            ) is True
    with db.tx() as c:
        assert record_inbound(
            c, "602", external_id="dm:other", text="other", now=200.0
        ) is True
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))

    expected = [
        {
            "id": 1,
            "thread_id": t1,
            "direction": "out",
            "author_type": "automation",
            "status": "delivered",
            "text": "auto",
            "created_at": 100.0,
            "type": "text",
        },
        {
            "id": 2,
            "thread_id": t1,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "m1",
            "created_at": 101.0,
            "type": "text",
        },
        {
            "id": 3,
            "thread_id": t1,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "m2",
            "created_at": 102.0,
            "type": "text",
        },
        {
            "id": 4,
            "thread_id": t1,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "m3",
            "created_at": 103.0,
            "type": "text",
        },
        {
            "id": 5,
            "thread_id": t1,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "m4",
            "created_at": 104.0,
            "type": "text",
        },
        {
            "id": 6,
            "thread_id": t1,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "m5",
            "created_at": 105.0,
            "type": "text",
        },
    ]

    with running(db) as (port, _):
        status, headers, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{t1}/messages",
            headers=auth(read),
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        assert json_body(data) == {"ok": True, "data": expected}

        def list_messages(query=""):
            target = f"/api/v1/inbox/threads/{t1}/messages"
            if query:
                target += "?" + query
            status, headers, data = request(
                port, "GET", target, headers=auth(read)
            )
            if status != 200:
                return status, headers, data
            body = json_body(data)
            assert body["ok"] is True
            return status, headers, [m["id"] for m in body["data"]]

        cases = {
            "": [1, 2, 3, 4, 5, 6],
            "limit=2": [1, 2],
            "limit=2&offset=2": [3, 4],
            "limit=2&offset=4": [5, 6],
            "limit=200": [1, 2, 3, 4, 5, 6],
            f"offset={MAX_OFFSET}": [],
            "limit=001&offset=000": [1],
            "after=0": [1, 2, 3, 4, 5, 6],
            "after=1": [2, 3, 4, 5, 6],
            "after=2": [3, 4, 5, 6],
            "after=6": [],
            "after=7": [],
            f"after={MAX_OFFSET}": [],
            "after=002": [3, 4, 5, 6],
            "after=2&limit=2": [3, 4],
            "after=2&offset=1&limit=2": [4, 5],
            "after=2&offset=2&limit=2": [5, 6],
            "after=2&offset=4&limit=2": [],
            "after=1&limit=10&offset=0": [2, 3, 4, 5, 6],
        }
        for query, ids in cases.items():
            status, _, got = list_messages(query)
            assert status == 200 and got == ids

        # `after` filters before pagination and returns full message shapes.
        status, _, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{t1}/messages?after=2&limit=2",
            headers=auth(read),
        )
        assert status == 200
        assert json_body(data)["data"] == expected[2:4]

        status, _, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{t2}/messages",
            headers=auth(read),
        )
        assert status == 200
        assert json_body(data)["data"] == [{
            "id": 7,
            "thread_id": t2,
            "direction": "in",
            "author_type": "contact",
            "status": "received",
            "text": "other",
            "created_at": 200.0,
            "type": "text",
        }]

        status, headers, data = request(
            port,
            "GET",
            "/api/v1/inbox/threads/999/messages",
            headers=auth(read),
        )
        assert_error(status, headers, data, 404, "not_found")

        invalid_queries = [
            "after=-1",
            "after=+1",
            "after=1.0",
            "after=1e2",
            "after=abc",
            "after=",
            "after=%D9%A1",
            "after=" + LONG_DIGITS,
            f"after={MAX_OFFSET + 1}",
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=1.0",
            "limit=",
            "limit=" + LONG_DIGITS,
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "offset=" + LONG_DIGITS,
            "before=-1",
            "before=",
            "order=newest",
            "order=",
            "status=open",
            "foo=1",
            "unknown=SECRET-VALUE",
            "after=2&unknown=SECRET-VALUE",
        ]
        before = db.q1("SELECT COUNT(*) FROM messages")[0]
        for query in invalid_queries:
            status, headers, data = list_messages(query)
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == before

        # Historical messages and reads survive contact deletion.
        delete_contact(db, "601", now=300.0)
        status, _, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{t1}/messages",
            headers=auth(read),
        )
        assert status == 200 and json_body(data)["data"] == expected
        status, _, data = request(
            port,
            "GET",
            f"/api/v1/inbox/threads/{t1}/messages?after=4",
            headers=auth(read),
        )
        assert status == 200 and [m["id"] for m in json_body(data)["data"]] == [5, 6]
        status, _, data = request(
            port, "GET", "/api/v1/inbox/threads", headers=auth(read)
        )
        assert status == 200
        assert [t["id"] for t in json_body(data)["data"]] == [t2, t1]
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads",
            tok=write,
            payload={"contact_id": "601"},
        )
        assert_error(status, headers, data, 404, "not_found")


def test_invalid_thread_ids_queries_and_unmounted_methods(db):
    add_contact(db, "701")
    tid = create_thread(db, "701", now=10.0)["id"]
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))

    with running(db) as (port, _):
        bad_ids = [
            "0",
            "-1",
            "+1",
            "abc",
            "bad-SECRET",
            "1.5",
            "1%20",
            "%D9%A1",
            "9223372036854775808",
            "9" * 100,
        ]
        for bad in bad_ids:
            status, headers, data = request(
                port, "GET", f"/api/v1/inbox/threads/{bad}", headers=auth(read)
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = json_request(
                port,
                "PATCH",
                f"/api/v1/inbox/threads/{bad}",
                tok=write,
                payload={"status": "open"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = request(
                port,
                "GET",
                f"/api/v1/inbox/threads/{bad}/messages",
                headers=auth(read),
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{bad}/messages",
                tok=write,
                payload={"text": "bad id"},
                extra_headers={"Idempotency-Key": "bad-id-key"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{bad}/pause",
                tok=write,
                payload={},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{bad}/resume",
                headers=auth(write),
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = request(
                port,
                "GET",
                f"/api/v1/inbox/threads/{bad}/notes",
                headers=auth(read),
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{bad}/notes",
                tok=write,
                payload={"body": "bad id"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"bad-SECRET" not in data

        # Max signed 64-bit id parses but does not exist.
        for path in (
            f"/api/v1/inbox/threads/{MAX_OFFSET}",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/messages",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/notes",
        ):
            status, headers, data = request(
                port, "GET", path, headers=auth(read)
            )
            assert_error(status, headers, data, 404, "not_found")

        status, headers, data = json_request(
            port,
            "POST",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/messages",
            tok=write,
            payload={"text": "missing thread"},
            extra_headers={"Idempotency-Key": "max-id-key"},
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port,
            "POST",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/pause",
            tok=write,
            payload={},
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = request(
            port,
            "POST",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/resume",
            headers=auth(write),
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port,
            "POST",
            f"/api/v1/inbox/threads/{MAX_OFFSET}/notes",
            tok=write,
            payload={"body": "missing thread"},
        )
        assert_error(status, headers, data, 404, "not_found")

        # Mounted routes expose their allowed methods; unsupported methods 405.
        for method in ("PUT", "PATCH", "DELETE"):
            status, headers, data = request(
                port,
                method,
                f"/api/v1/inbox/threads/{tid}/messages",
                headers=auth(write),
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "GET, POST"

        for method in ("PUT", "PATCH", "DELETE"):
            status, headers, data = request(
                port,
                method,
                f"/api/v1/inbox/threads/{tid}/notes",
                headers=auth(write),
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "GET, POST"

        for suffix in ("pause", "resume"):
            for method in ("GET", "PUT", "PATCH", "DELETE"):
                status, headers, data = request(
                    port,
                    method,
                    f"/api/v1/inbox/threads/{tid}/{suffix}",
                    headers=auth(write),
                )
                assert_error(status, headers, data, 405, "method_not_allowed")
                assert headers.get("allow") == "POST"

        for method in ("PUT", "DELETE"):
            status, headers, data = request(
                port,
                method,
                f"/api/v1/inbox/threads/{tid}",
                headers=auth(write),
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "GET, PATCH"

        for method in ("PUT", "PATCH", "DELETE"):
            status, headers, data = request(
                port, method, "/api/v1/inbox/threads", headers=auth(write)
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "GET, POST"

        for path in (
            f"/api/v1/inbox/threads/{tid}/unknown",
            f"/api/v1/inbox/threads/{tid}/messages/extra",
            f"/api/v1/inbox/threads/{tid}/pause/extra",
            "/api/v1/inbox",
        ):
            status, headers, data = request(
                port, "GET", path, headers=auth(read)
            )
            assert_error(status, headers, data, 404, "not_found")

        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM thread_notes")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0
        assert thread_row(db, tid) == (
            tid,
            "701",
            "open",
            None,
            None,
            0,
            10.0,
            10.0,
        )


def test_reply_queues_message_idempotency_scope_and_pause(db):
    add_contact(db, "801", action_at=900.0, optin="in")
    add_contact(db, "802", action_at=900.0, optin="in")
    t1 = create_thread(db, "801", now=100.0)["id"]
    t2 = create_thread(db, "802", now=100.0)["id"]
    add_run(
        db,
        1,
        "801",
        "running",
        data='{"step":1}',
        next_due_at=1500.0,
        updated_at=10.0,
    )
    write = token(db, "writer", ("write",))
    path1 = f"/api/v1/inbox/threads/{t1}/messages"
    path2 = f"/api/v1/inbox/threads/{t2}/messages"

    with running(db) as (port, clock):
        clock.now = 1000.0
        text = " Hello\nworld \U0001F680 "
        status, headers, data = json_request(
            port,
            "POST",
            path1,
            tok=write,
            payload={"text": text},
            extra_headers={"Idempotency-Key": "req-1"},
        )
        assert status == 202
        assert headers["content-type"].startswith("application/json")
        created = {
            "id": 1,
            "thread_id": t1,
            "direction": "out",
            "author_type": "agent",
            "status": "queued",
            "text": text,
            "created_at": 1000.0,
            "type": "text",
        }
        assert json_body(data) == {"ok": True, "data": created}

        jobs = db.q("SELECT * FROM jobs ORDER BY id ASC")
        assert len(jobs) == 1
        job = jobs[0]
        assert job["id"] == 1
        assert job["run_id"] is None
        assert job["contact_id"] == "801"
        assert job["kind"] == "send_dm"
        assert job["due_at"] == 1000.0
        assert job["deadline_at"] == 900.0 + DM_WINDOW
        assert job["status"] == "pending"
        assert job["priority"] == 0
        assert job["dedupe_key"] == f"manual_reply:{t1}:req-1"
        assert json.loads(job["params"]) == {
            "text": text,
            "buttons": [],
            "author_type": "agent",
        }
        message = db.q1("SELECT * FROM messages WHERE id=1")
        assert message["job_id"] == 1
        assert message["status"] == "queued"
        assert message["payload"] == "{}"

        thread = thread_row(db, t1)
        assert thread == (t1, "801", "open", None, None, 1, 100.0, 1000.0)
        run = db.q1(
            "SELECT state, data, next_due_at, updated_at FROM flow_runs WHERE id=1"
        )
        assert run["state"] == "paused"
        assert run["next_due_at"] == 1500.0
        assert run["updated_at"] == 1000.0
        assert json.loads(run["data"]) == {
            "step": 1,
            "_takeover": {"state": "running", "next_due_at": 1500.0},
        }

        # Replaying the same intent returns the original message without a new
        # job and without touching the thread or pause state.
        clock.now = 1100.0
        status, _, data = json_request(
            port,
            "POST",
            path1,
            tok=write,
            payload={"text": text},
            extra_headers={"Idempotency-Key": "req-1"},
        )
        assert status == 202
        assert json_body(data) == {"ok": True, "data": created}
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 1
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 1
        assert thread_row(db, t1) == thread

        # The same key with a different payload is a conflict.
        status, headers, data = json_request(
            port,
            "POST",
            path1,
            tok=write,
            payload={"text": "different"},
            extra_headers={"Idempotency-Key": "req-1"},
        )
        assert_error(status, headers, data, 409, "conflict")
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 1
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 1

        # Idempotency keys are scoped per thread.
        clock.now = 1200.0
        status, _, data = json_request(
            port,
            "POST",
            path2,
            tok=write,
            payload={"text": "other text"},
            extra_headers={"Idempotency-Key": "req-1"},
        )
        assert status == 202
        other = json_body(data)["data"]
        assert other["id"] == 2
        assert other["thread_id"] == t2
        assert other["text"] == "other text"
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 2

        # Replay still returns the linked message in its current status after
        # opt-out, window expiry and message state changes.
        with db.tx() as c:
            c.execute("UPDATE messages SET status='delivered' WHERE id=1")
        set_consent(db._con, "801", "out", now=1250.0)
        clock.now = 900.0 + DM_WINDOW + 1000.0
        status, _, data = json_request(
            port,
            "POST",
            path1,
            tok=write,
            payload={"text": text},
            extra_headers={"Idempotency-Key": "req-1"},
        )
        assert status == 202
        assert json_body(data)["data"] == {**created, "status": "delivered"}
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 2
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 2
        assert thread_row(db, t1) == thread


def test_reply_rejects_bad_headers_bodies_windows_and_consent(db):
    add_contact(db, "811", action_at=900.0, optin="in")
    add_contact(db, "813", action_at=900.0, optin="out")
    add_contact(db, "814", optin="in")
    add_contact(db, "815", action_at=900.0, optin="in")
    add_contact(db, "816", action_at=900.0, optin="in")
    add_contact(db, "817", action_at=900.0, optin="in")
    t811 = create_thread(db, "811", now=100.0)["id"]
    t813 = create_thread(db, "813", now=100.0)["id"]
    t814 = create_thread(db, "814", now=100.0)["id"]
    t815 = create_thread(db, "815", now=100.0)["id"]
    t816 = create_thread(db, "816", now=100.0)["id"]
    t817 = create_thread(db, "817", now=100.0)["id"]
    delete_contact(db, "815", now=200.0)
    with db.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=0 WHERE igsid='816'")
    write = token(db, "writer", ("write",))
    path = f"/api/v1/inbox/threads/{t811}/messages"

    with running(db) as (port, clock):
        clock.now = 1000.0
        before_thread = thread_row(db, t811)

        # Missing, duplicate, empty, blank, oversized and control headers.
        status, headers, data = json_request(
            port, "POST", path, tok=write, payload={"text": "hi"}
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        body = b'{"text":"hi"}'
        auth_line = "Authorization: Bearer " + write["token"]
        for header_lines in (
            (
                auth_line,
                "Content-Type: application/json",
                "Idempotency-Key: one",
                "Idempotency-Key: two",
            ),
            (
                auth_line,
                "Content-Type: application/json",
                "Idempotency-Key: same",
                "idempotency-key: same",
            ),
        ):
            status, headers, data = raw_http_request(
                port, "POST", path, header_lines=header_lines, body=body
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        for header_lines in (
            (auth_line, "Content-Type: application/json", "Idempotency-Key:"),
            (auth_line, "Content-Type: application/json", "Idempotency-Key:    "),
            (
                auth_line,
                "Content-Type: application/json",
                "Idempotency-Key: bad\x01id",
            ),
        ):
            status, headers, data = raw_http_request(
                port, "POST", path, header_lines=header_lines, body=body
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        for key in ("", "   ", "r" * 101):
            status, headers, data = json_request(
                port,
                "POST",
                path,
                tok=write,
                payload={"text": "hi"},
                extra_headers={"Idempotency-Key": key},
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        # Unicode header values rejected by the same handler validation.
        for bad_key in ("bad\u202eid", "bad\ud800id"):
            req = Request(
                store=db,
                wake=lambda: None,
                now=1000.0,
                params={"thread_id": str(t811)},
                query={},
                headers=Headers({"Idempotency-Key": bad_key}),
                body=b'{"text":"hi"}',
            )
            with pytest.raises(APIError) as ei:
                api_inbox._reply_to_thread(req)
            assert ei.value.status == 422
            assert ei.value.code == "invalid_contact"

        # Unknown query keys are rejected before body handling.
        status, headers, data = json_request(
            port,
            "POST",
            path + "?foo=SECRET-QUERY",
            tok=write,
            payload={"text": "hi"},
            extra_headers={"Idempotency-Key": "query-key"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-QUERY" not in data

        for raw in (
            b"",
            b"{not-json",
            b'{"text":"a","text":"b"}',
            b'{"text":"hi",}',
        ):
            status, headers, data = json_request(
                port,
                "POST",
                path,
                tok=write,
                raw=raw,
                extra_headers={"Idempotency-Key": "json-key"},
            )
            assert_error(status, headers, data, 400, "invalid_json")

        for raw in (b"[]", b"null", b'"hi"', b"1", b"true"):
            status, headers, data = json_request(
                port,
                "POST",
                path,
                tok=write,
                raw=raw,
                extra_headers={"Idempotency-Key": "object-key"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        bad_payloads = [
            {},
            {"text": "hi", "extra": "SECRET-INPUT"},
            {"text": "hi", "author_type": "agent"},
            {"text": "hi", "buttons": []},
            {"txt": "hi"},
            {"text": None},
            {"text": 1},
            {"text": True},
            {"text": ["hi"]},
            {"text": {"x": "hi"}},
            {"text": ""},
            {"text": " \n\t"},
            {"text": "a" * 1001},
            {"text": "\u00e9" * 501},
            {"text": "\U0001F680" * 251},
            {"text": "bad\x00"},
            {"text": "bad\x01"},
            {"text": "bad\x1f"},
            {"text": "bad\u202e"},
            {"text": "bad\ud800"},
        ]
        for index, payload in enumerate(bad_payloads):
            status, headers, data = json_request(
                port,
                "POST",
                path,
                tok=write,
                payload=payload,
                extra_headers={"Idempotency-Key": f"bad-body-{index}"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-INPUT" not in data

        # Closed, zeroed and missing messaging windows conflict without writing.
        for thread_id, key in (
            (t814, "no-action"),
            (t816, "zero-action"),
            (t813, "optout"),
        ):
            before = thread_row(db, thread_id)
            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{thread_id}/messages",
                tok=write,
                payload={"text": "hi"},
                extra_headers={"Idempotency-Key": key},
            )
            assert_error(status, headers, data, 409, "conflict")
            assert thread_row(db, thread_id) == before

        clock.now = 900.0 + DM_WINDOW
        for key in ("deadline", "past"):
            before = thread_row(db, t817)
            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{t817}/messages",
                tok=write,
                payload={"text": "hi"},
                extra_headers={"Idempotency-Key": key},
            )
            assert_error(status, headers, data, 409, "conflict")
            assert thread_row(db, t817) == before
            clock.now += 0.001

        # Deleted contacts and missing threads are 404; nothing is written.
        for thread_id in (t815, 999):
            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{thread_id}/messages",
                tok=write,
                payload={"text": "hi"},
                extra_headers={"Idempotency-Key": f"missing-{thread_id}"},
            )
            assert_error(status, headers, data, 404, "not_found")

        assert thread_row(db, t811) == before_thread
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 0
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0

        # Exact 1000-byte text, 100-character key and one tick before deadline.
        clock.now = 900.0 + DM_WINDOW - 0.001
        boundary_text = "a" * 990 + "\n\t" + "\U0001F680" * 2
        assert len(boundary_text.encode("utf-8")) == 1000
        status, _, data = json_request(
            port,
            "POST",
            path,
            tok=write,
            payload={"text": boundary_text},
            extra_headers={"Idempotency-Key": "r" * 100},
        )
        assert status == 202
        assert json_body(data)["data"]["text"] == boundary_text
        assert db.q1("SELECT COUNT(*) FROM messages")[0] == 1
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 1


def test_pause_resume_returns_thread_and_restores_runs(db):
    add_contact(db, "821")
    tid = create_thread(db, "821", now=100.0)["id"]
    add_run(
        db, 1, "821", "running", data='{"a":1}',
        next_due_at=1500.0, updated_at=10.0,
    )
    add_run(
        db, 2, "821", "waiting", data='{"await":1}',
        next_due_at=None, updated_at=10.0,
    )
    add_run(
        db, 3, "821", "delayed", data='{"b":2}',
        next_due_at=500.0, updated_at=10.0,
    )
    add_run(
        db, 4, "821", "delayed", data='{"c":3}',
        next_due_at=1500.0, updated_at=10.0,
    )
    write = token(db, "writer", ("write",))
    path = f"/api/v1/inbox/threads/{tid}"

    with running(db) as (port, clock):
        clock.now = 1000.0
        # Omitted body means an indefinite pause.
        status, headers, data = request(
            port, "POST", path + "/pause", headers=auth(write)
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        expected = {
            "id": tid,
            **silent("821"),
            "contact_id": "821",
            "status": "open",
            "assignee": None,
            "automation_paused_until": None,
            "automation_paused_forever": True,
            "created_at": 100.0,
            "updated_at": 1000.0,
        }
        assert json_body(data) == {"ok": True, "data": expected}
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0

        originals = {
            1: ("running", 1500.0, {"a": 1}),
            2: ("waiting", None, {"await": 1}),
            3: ("delayed", 500.0, {"b": 2}),
            4: ("delayed", 1500.0, {"c": 3}),
        }
        for run_id, (state, due, original) in originals.items():
            row = db.q1(
                "SELECT state, data, next_due_at, updated_at "
                "FROM flow_runs WHERE id=?",
                (run_id,),
            )
            assert row["state"] == "paused"
            assert row["next_due_at"] == due
            assert row["updated_at"] == 1000.0
            payload = json.loads(row["data"])
            assert payload["_takeover"] == {"state": state, "next_due_at": due}
            assert {
                key: value for key, value in payload.items() if key != "_takeover"
            } == original

        saved_data = db.q1("SELECT data FROM flow_runs WHERE id=1")["data"]

        # A finite pause updates the thread without re-snapshotting paused runs.
        clock.now = 1100.0
        status, _, data = json_request(
            port,
            "POST",
            path + "/pause",
            tok=write,
            payload={"until": 2000.0},
        )
        assert status == 200
        assert json_body(data)["data"] == {
            **expected,
            "automation_paused_until": 2000.0,
            "automation_paused_forever": False,
            "updated_at": 1100.0,
        }
        assert db.q1("SELECT data FROM flow_runs WHERE id=1")["data"] == saved_data

        # An earlier clock still updates the timeout but never pulls activity back.
        clock.now = 1050.0
        status, _, data = json_request(
            port,
            "POST",
            path + "/pause",
            tok=write,
            payload={"until": 2100.0},
        )
        assert status == 200
        assert json_body(data)["data"] == {
            **expected,
            "automation_paused_until": 2100.0,
            "automation_paused_forever": False,
            "updated_at": 1100.0,
        }

        clock.now = 1200.0
        status, _, data = request(
            port, "POST", path + "/resume", headers=auth(write)
        )
        assert status == 200
        assert json_body(data)["data"] == {
            **expected,
            "automation_paused_forever": False,
            "updated_at": 1200.0,
        }

        for run_id, (state, due, original) in originals.items():
            row = db.q1(
                "SELECT state, data, next_due_at, updated_at "
                "FROM flow_runs WHERE id=?",
                (run_id,),
            )
            assert row["state"] == state
            assert row["next_due_at"] == due
            assert row["updated_at"] == 1200.0
            assert json.loads(row["data"]) == original

        jobs = db.q("SELECT * FROM jobs ORDER BY run_id ASC")
        assert [
            (
                job["run_id"],
                job["contact_id"],
                job["kind"],
                job["status"],
                job["due_at"],
                job["deadline_at"],
                job["priority"],
                job["params"],
                job["dedupe_key"],
                job["created_at"],
                job["updated_at"],
            )
            for job in jobs
        ] == [
            (1, "821", "run_step", "pending", 1500.0, None, 5, "{}", "resume:1:0", 1200.0, 1200.0),
            (3, "821", "run_step", "pending", 1200.0, None, 5, "{}", "resume:3:0", 1200.0, 1200.0),
            (4, "821", "run_step", "pending", 1500.0, None, 5, "{}", "resume:4:0", 1200.0, 1200.0),
        ]
        assert db.q1("SELECT COUNT(*) FROM jobs WHERE run_id=2")[0] == 0


def test_pause_body_forms_validation_conflicts_and_transaction_rollback(db):
    add_contact(db, "822")
    add_contact(db, "823")
    add_contact(db, "825")
    t822 = create_thread(db, "822", now=100.0)["id"]
    t823 = create_thread(db, "823", now=100.0)["id"]
    t825 = create_thread(db, "825", now=100.0)["id"]
    delete_contact(db, "823", now=200.0)
    add_run(db, 50, "825", "running", data="{bad", next_due_at=100.0)
    write = token(db, "writer", ("write",))
    p822 = f"/api/v1/inbox/threads/{t822}"

    with running(db) as (port, clock):
        clock.now = 1000.0

        # Omitted, empty-object and null until all mean an indefinite pause.
        for raw in (None, b"{}", b'{"until":null}'):
            if raw is None:
                status, _, data = request(
                    port, "POST", p822 + "/pause", headers=auth(write)
                )
            else:
                status, _, data = json_request(
                    port, "POST", p822 + "/pause", tok=write, raw=raw
                )
            assert status == 200
            paused = json_body(data)["data"]
            assert paused["automation_paused_until"] is None
            assert paused["automation_paused_forever"] is True
            status, _, data = request(
                port, "POST", p822 + "/resume", headers=auth(write)
            )
            assert status == 200
            assert json_body(data)["data"]["automation_paused_forever"] is False

        # Finite pauses accept integer and fractional numbers greater than now.
        for payload, until in (
            ({"until": 1500}, 1500.0),
            ({"until": 2500.5}, 2500.5),
        ):
            status, _, data = json_request(
                port, "POST", p822 + "/pause", tok=write, payload=payload
            )
            assert status == 200
            thread = json_body(data)["data"]
            assert thread["automation_paused_until"] == until
            assert thread["automation_paused_forever"] is False
            status, _, data = request(
                port, "POST", p822 + "/resume", headers=auth(write)
            )
            assert status == 200

        before = thread_row(db, t822)

        # Resume rejects any non-empty body.
        for raw in (b"{}", b'{"until":null}', b"null", b" ", b"not-json"):
            status, headers, data = json_request(
                port, "POST", p822 + "/resume", tok=write, raw=raw
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert thread_row(db, t822) == before
        for payload in ({"until": 1}, {"x": 1}):
            status, headers, data = json_request(
                port, "POST", p822 + "/resume", tok=write, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert thread_row(db, t822) == before

        status, headers, data = json_request(
            port,
            "POST",
            p822 + "/pause?foo=SECRET-QUERY",
            tok=write,
            payload={},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-QUERY" not in data

        for raw in (
            b" ",
            b"\n",
            b"{not-json",
            b'{"until":1500,"until":2000}',
            b'{"until":NaN}',
            b'{"until":Infinity}',
            b'{"until":-Infinity}',
            b'{"until":1e999}',
        ):
            status, headers, data = json_request(
                port, "POST", p822 + "/pause", tok=write, raw=raw
            )
            assert_error(status, headers, data, 400, "invalid_json")
            assert thread_row(db, t822) == before

        for raw in (b"[]", b"null", b'"x"', b"1", b"true"):
            status, headers, data = json_request(
                port, "POST", p822 + "/pause", tok=write, raw=raw
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert thread_row(db, t822) == before

        bad_payloads = [
            {"until": 1500.0, "extra": "SECRET-INPUT"},
            {"forever": True},
            {"until": True},
            {"until": False},
            {"until": "1500"},
            {"until": []},
            {"until": {}},
            {"until": 0},
            {"until": -1},
            {"until": 1000.0},
            {"until": 999.999},
        ]
        for payload in bad_payloads:
            status, headers, data = json_request(
                port, "POST", p822 + "/pause", tok=write, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-INPUT" not in data
            assert thread_row(db, t822) == before

        status, headers, data = json_request(
            port,
            "POST",
            p822 + "/pause",
            tok=write,
            raw=b'{"until":' + b"9" * 400 + b"}",
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert thread_row(db, t822) == before

        # Missing threads and tombstoned contacts with history return 404.
        for thread_id in (999, t823):
            before_missing = thread_row(db, thread_id)
            status, headers, data = json_request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{thread_id}/pause",
                tok=write,
                payload={},
            )
            assert_error(status, headers, data, 404, "not_found")
            status, headers, data = request(
                port,
                "POST",
                f"/api/v1/inbox/threads/{thread_id}/resume",
                headers=auth(write),
            )
            assert_error(status, headers, data, 404, "not_found")
            assert thread_row(db, thread_id) == before_missing

        # A failing run snapshot rolls the whole pause transaction back.
        before_t825 = thread_row(db, t825)
        before_run = tuple(db.q1("SELECT * FROM flow_runs WHERE id=50"))
        status, headers, data = json_request(
            port,
            "POST",
            f"/api/v1/inbox/threads/{t825}/pause",
            tok=write,
            payload={},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert thread_row(db, t825) == before_t825
        assert tuple(db.q1("SELECT * FROM flow_runs WHERE id=50")) == before_run
        assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0


def test_resume_reuses_pending_or_sending_run_jobs(db):
    add_contact(db, "826")
    tid = create_thread(db, "826", now=50.0)["id"]
    add_run(db, 10, "826", "running", next_due_at=80.0, updated_at=10.0)
    add_run(db, 11, "826", "delayed", next_due_at=90.0, updated_at=10.0)
    add_run(db, 12, "826", "running", next_due_at=80.0, updated_at=10.0)
    add_job(
        db, 20, 10, "826", "run_step", "pending",
        dedupe_key="auto:10", due_at=70.0, updated_at=20.0,
    )
    add_job(
        db, 21, 11, "826", "send_dm", "sending",
        dedupe_key="auto:11", due_at=60.0, updated_at=21.0,
    )
    add_job(
        db, 22, 12, "826", "run_step", "done",
        dedupe_key="auto:12", due_at=50.0, updated_at=22.0,
    )
    write = token(db, "writer", ("write",))
    path = f"/api/v1/inbox/threads/{tid}"

    with running(db) as (port, clock):
        clock.now = 100.0
        status, _, data = request(
            port, "POST", path + "/pause", headers=auth(write)
        )
        assert status == 200
        before_jobs = {
            job_id: tuple(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)))
            for job_id in (20, 21, 22)
        }

        clock.now = 200.0
        status, _, data = request(
            port, "POST", path + "/resume", headers=auth(write)
        )
        assert status == 200
        for run_id, job_id in ((10, 20), (11, 21)):
            assert [
                row["id"]
                for row in db.q("SELECT id FROM jobs WHERE run_id=?", (run_id,))
            ] == [job_id]
            assert (
                tuple(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)))
                == before_jobs[job_id]
            )

        jobs12 = db.q("SELECT * FROM jobs WHERE run_id=12 ORDER BY id ASC")
        assert len(jobs12) == 2
        assert jobs12[0]["id"] == 22
        new_job = jobs12[1]
        assert new_job["kind"] == "run_step"
        assert new_job["status"] == "pending"
        assert new_job["dedupe_key"] == "resume:12:22"
        assert new_job["due_at"] == 200.0
        assert new_job["deadline_at"] is None
        assert new_job["priority"] == 5
        assert new_job["params"] == "{}"
        assert (
            tuple(db.q1("SELECT * FROM jobs WHERE id=22")) == before_jobs[22]
        )


def test_notes_add_list_pagination_shape_order_and_history(db):
    add_contact(db, "901")
    add_contact(db, "902")
    t1 = create_thread(db, "901", now=100.0)["id"]
    t2 = create_thread(db, "902", now=100.0)["id"]
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    p1 = f"/api/v1/inbox/threads/{t1}/notes"

    with running(db) as (port, clock):
        clock.now = 200.0
        first_body = "first\nline \U0001F680"
        status, headers, data = json_request(
            port, "POST", p1, tok=write, payload={"body": first_body}
        )
        assert status == 201
        assert headers["content-type"].startswith("application/json")
        n1 = {"id": 1, "thread_id": t1, "body": first_body, "created_at": 200.0}
        assert json_body(data) == {"ok": True, "data": n1}
        assert thread_row(db, t1)[-1] == 200.0

        # Out-of-order timestamps never pull thread activity backwards.
        clock.now = 150.0
        status, _, data = json_request(
            port, "POST", p1, tok=write, payload={"body": "second"}
        )
        assert status == 201
        n2 = {"id": 2, "thread_id": t1, "body": "second", "created_at": 150.0}
        assert json_body(data)["data"] == n2
        assert thread_row(db, t1)[-1] == 200.0

        clock.now = 250.0
        status, _, data = json_request(
            port, "POST", p1, tok=write, payload={"body": first_body}
        )
        assert status == 201
        n3 = {"id": 3, "thread_id": t1, "body": first_body, "created_at": 250.0}
        assert json_body(data)["data"] == n3
        assert thread_row(db, t1)[-1] == 250.0

        clock.now = 260.0
        status, _, data = json_request(
            port, "POST", p1, tok=write, payload={"body": ""}
        )
        assert status == 201
        n4 = {"id": 4, "thread_id": t1, "body": "", "created_at": 260.0}
        assert json_body(data)["data"] == n4

        clock.now = 270.0
        mixed = "\tline\r\nline"
        status, _, data = json_request(
            port, "POST", p1, tok=write, payload={"body": mixed}
        )
        assert status == 201
        n5 = {"id": 5, "thread_id": t1, "body": mixed, "created_at": 270.0}
        assert json_body(data)["data"] == n5
        assert thread_row(db, t1)[-1] == 270.0
        all_notes = [n1, n2, n3, n4, n5]

        def get_notes(path, query=""):
            target = path + (("?" + query) if query else "")
            status, headers, data = request(
                port, "GET", target, headers=auth(read)
            )
            if status != 200:
                return status, headers, data
            body = json_body(data)
            assert body["ok"] is True
            return status, headers, body["data"]

        status, headers, data = request(
            port, "GET", p1, headers=auth(read)
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        assert json_body(data) == {"ok": True, "data": all_notes}

        for query, expected_notes in (
            ("limit=2", all_notes[:2]),
            ("limit=2&offset=2", all_notes[2:4]),
            ("limit=2&offset=4", all_notes[4:]),
            ("limit=2&offset=10", []),
            ("limit=200", all_notes),
            ("limit=001&offset=000", all_notes[:1]),
            (f"offset={MAX_OFFSET}", []),
        ):
            status, _, got = get_notes(p1, query)
            assert status == 200 and got == expected_notes

        status, _, got = get_notes(f"/api/v1/inbox/threads/{t2}/notes")
        assert status == 200 and got == []
        status, headers, data = get_notes("/api/v1/inbox/threads/999/notes")
        assert_error(status, headers, data, 404, "not_found")

        invalid_queries = [
            "foo=1",
            "unknown=SECRET-VALUE",
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=+1",
            "limit=1.0",
            "limit=1e2",
            "limit=abc",
            "limit=",
            "limit=%D9%A1",
            "limit=" + LONG_DIGITS,
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "offset=" + LONG_DIGITS,
            "after=1",
            "status=open",
        ]
        for query in invalid_queries:
            status, headers, data = get_notes(p1, query)
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data

        # Notes and history survive contact deletion; new notes still work.
        delete_contact(db, "901", now=300.0)
        status, _, got = get_notes(p1)
        assert status == 200 and got == all_notes
        status, _, got = get_notes(p1, "limit=2&offset=3")
        assert status == 200 and got == all_notes[3:]
        clock.now = 350.0
        status, _, data = json_request(
            port, "POST", p1, tok=write, payload={"body": "after tombstone"}
        )
        assert status == 201
        n6 = {
            "id": 6,
            "thread_id": t1,
            "body": "after tombstone",
            "created_at": 350.0,
        }
        assert json_body(data)["data"] == n6
        assert thread_row(db, t1)[-1] == 350.0
        status, _, got = get_notes(p1)
        assert status == 200 and got == all_notes + [n6]


def test_note_post_validation_unknown_fields_and_bounds(db):
    add_contact(db, "902")
    tid = create_thread(db, "902", now=100.0)["id"]
    write = token(db, "writer", ("write",))
    path = f"/api/v1/inbox/threads/{tid}/notes"

    with running(db) as (port, clock):
        clock.now = 1000.0
        before = thread_row(db, tid)

        status, headers, data = json_request(
            port,
            "POST",
            path + "?foo=SECRET-QUERY",
            tok=write,
            payload={"body": "x"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-QUERY" not in data

        for raw in (
            b"",
            b"{not-json",
            b'{"body":"a","body":"b"}',
        ):
            status, headers, data = json_request(
                port, "POST", path, tok=write, raw=raw
            )
            assert_error(status, headers, data, 400, "invalid_json")

        for raw in (b"[]", b"null", b'"x"', b"1", b"true"):
            status, headers, data = json_request(
                port, "POST", path, tok=write, raw=raw
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        bad_payloads = [
            {},
            {"text": "x"},
            {"body": "x", "extra": "SECRET-INPUT"},
            {"body": "x", "thread_id": tid},
            {"body": None},
            {"body": 1},
            {"body": True},
            {"body": ["x"]},
            {"body": {"x": 1}},
            {"body": "x" * 4097},
            {"body": "bad\x00"},
            {"body": "bad\x01"},
            {"body": "bad\u202e"},
            {"body": "bad\ud800"},
        ]
        for payload in bad_payloads:
            status, headers, data = json_request(
                port, "POST", path, tok=write, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-INPUT" not in data

        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/inbox/threads/999/notes",
            tok=write,
            payload={"body": "x"},
        )
        assert_error(status, headers, data, 404, "not_found")

        assert db.q1("SELECT COUNT(*) FROM thread_notes")[0] == 0
        assert thread_row(db, tid) == before

        # Accepted boundaries: 4096 characters, empty, and tabs/newlines.
        for body_text in ("z" * 4096, "", "\tline\r\nline"):
            status, _, data = json_request(
                port, "POST", path, tok=write, payload={"body": body_text}
            )
            assert status == 201
            note = json_body(data)["data"]
            assert note["body"] == body_text
            assert note["thread_id"] == tid
            assert note["created_at"] == 1000.0
        assert [
            row["body"]
            for row in db.q("SELECT body FROM thread_notes ORDER BY id")
        ] == ["z" * 4096, "", "\tline\r\nline"]
        assert thread_row(db, tid)[-1] == 1000.0
