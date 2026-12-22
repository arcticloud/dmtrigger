from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

import dmtrigger.api_contacts as api_contacts_module
from dmtrigger.api import make_server
from dmtrigger.api_contacts import contact_routes
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contact_attributes import save_field, save_tag, set_field, set_tag
from dmtrigger.contacts import create_contact, delete_contact, get_contact
from dmtrigger.store import Store

_MISSING = object()


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_contact_assignments.db")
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
        routes=contact_routes(),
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


def api_ok(status, headers, data):
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    payload = json_body(data)
    assert payload["ok"] is True
    return payload["data"]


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


def setup_registry(db):
    save_tag(db, "vip", "VIP", create=True)
    save_tag(db, "beta", "Beta", create=True)
    save_field(db, "note", "Note", "text", None, create=True)
    save_field(db, "score", "Score", "number", None, create=True)
    save_field(db, "flag", "Flag", "bool", None, create=True)
    save_field(db, "born", "Born", "date", None, create=True)
    save_field(db, "tier", "Tier", "enum", ["gold", "silver"], create=True)


def seed_contact(db, contact_id="10"):
    setup_registry(db)
    return create_contact(
        db,
        contact_id,
        {
            "username": "alice",
            "first_name": "Alice",
            "email": "alice@example.com",
            "optin": "in",
        },
        now=1.0,
    )


def assert_no_side_effects(db):
    assert db.q1("SELECT COUNT(*) FROM jobs")[0] == 0
    assert db.q1("SELECT COUNT(*) FROM sends")[0] == 0


def test_route_table_exposes_exact_assignment_routes():
    expected = [
        ("GET", "/api/v1/contacts", "read"),
        ("POST", "/api/v1/contacts", "write"),
        ("GET", "/api/v1/contacts/export", "read"),
        ("POST", "/api/v1/contacts/import", "write"),
        ("GET", "/api/v1/contacts/{contact_id}", "read"),
        ("PATCH", "/api/v1/contacts/{contact_id}", "operator"),
        ("DELETE", "/api/v1/contacts/{contact_id}", "write"),
        ("POST", "/api/v1/contacts/{contact_id}/tags", "operator"),
        ("DELETE", "/api/v1/contacts/{contact_id}/tags/{tag_key}", "operator"),
        ("PUT", "/api/v1/contacts/{contact_id}/fields/{field_key}", "operator"),
        ("DELETE", "/api/v1/contacts/{contact_id}/fields/{field_key}", "operator"),
    ]
    assert [(r.method, r.path, r.scope) for r in contact_routes()] == expected


def test_assignment_methods_scopes_and_auth(db):
    seed_contact(db, "1")
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))

    with running(db) as (port, _):
        # Exact method sets on each assignment path; wrong verbs are 405 with Allow.
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            status, headers, data = json_request(
                port, method, "/api/v1/contacts/1/tags", tok=write, payload={"tag": "vip"}
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "POST"
        for method in ("GET", "POST", "PUT", "PATCH"):
            status, headers, data = json_request(
                port, method, "/api/v1/contacts/1/tags/vip", tok=write, payload={"tag": "vip"}
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "DELETE"
        for method in ("GET", "POST", "PATCH"):
            status, headers, data = json_request(
                port, method, "/api/v1/contacts/1/fields/note", tok=write,
                payload={"value": "x"},
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "DELETE, PUT"

        status, headers, data = request(
            port, "GET", "/api/v1/contacts/1/fields/note", headers=auth(read)
        )
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers.get("allow") == "DELETE, PUT"

        # Missing or revoked tokens are 401 on all four assignment routes.
        operations = (
            ("POST", "/api/v1/contacts/1/tags", {"tag": "vip"}),
            ("DELETE", "/api/v1/contacts/1/tags/vip", _MISSING),
            ("PUT", "/api/v1/contacts/1/fields/note", {"value": "x"}),
            ("DELETE", "/api/v1/contacts/1/fields/note", _MISSING),
        )
        for method, target, payload in operations:
            if payload is _MISSING:
                status, headers, data = request(port, method, target)
                assert "www-authenticate" in headers
                assert_error(status, headers, data, 401, "unauthorized")
                status, headers, data = request(port, method, target, headers=auth(read))
                assert_error(status, headers, data, 403, "forbidden")
                continue
            status, headers, data = json_request(port, method, target, payload=payload)
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")
            # Read scope is rejected before the body is parsed.
            status, headers, data = json_request(
                port, method, target, tok=read, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Write and admin both work for all four mutations; bodies are exact.
        for index, tok in enumerate((write, admin), start=10):
            cid = str(index)
            create_contact(db, cid, {"username": "user" + cid, "optin": "in"}, now=1.0)
            status, headers, data = json_request(
                port, "POST", f"/api/v1/contacts/{cid}/tags", tok=tok,
                payload={"tag": "vip"},
            )
            assert api_ok(status, headers, data)["tags"] == ["vip"]
            status, headers, data = json_request(
                port, "PUT", f"/api/v1/contacts/{cid}/fields/note", tok=tok,
                payload={"value": "hello"},
            )
            assert api_ok(status, headers, data)["fields"] == {"note": "hello"}
            status, headers, data = json_request(
                port, "DELETE", f"/api/v1/contacts/{cid}/tags/vip", tok=tok
            )
            assert api_ok(status, headers, data)["tags"] == []
            status, headers, data = json_request(
                port, "DELETE", f"/api/v1/contacts/{cid}/fields/note", tok=tok
            )
            assert api_ok(status, headers, data)["fields"] == {}

        # Existing contact detail route still works and unknown depths are 404.
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/1", headers=auth(read)
        )
        assert api_ok(status, headers, data)["id"] == "1"
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/1/unknown", headers=auth(read)
        )
        assert_error(status, headers, data, 404, "not_found")

        # Revocation remains 401, not 403 or 405.
        admin_id = admin["record"]["id"]
        assert revoke_token(db, admin_id, now=50.0) is True
        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts/1/tags", tok=admin, payload={"tag": "vip"}
        )
        assert_error(status, headers, data, 401, "unauthorized")


def test_tags_add_repeat_and_remove_with_contact_contract(db):
    seed_contact(db, "10")
    create_contact(db, "20", {"username": "bob"}, now=1.0)
    with db.tx() as c:
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid = ?",
            (777.0, "10"),
        )
    write = token(db, "writer", ("write",))
    read = token(db, "reader", ("read",))

    with running(db) as (port, clock):
        clock.now = 1000.0
        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts/10/tags", tok=write,
            payload={"tag": "vip"},
        )
        assert headers["content-type"].startswith("application/json")
        contact = api_ok(status, headers, data)
        assert contact == {
            "id": "10",
            "username": "alice",
            "first_name": "Alice",
            "email": "alice@example.com",
            "last_user_action_at": 777.0,
            "optin": "in",
            "tags": ["vip"],
            "fields": {},
        }
        row = db.q1(
            "SELECT added_at FROM contact_tags WHERE contact_id = ? AND tag_key = ?",
            ("10", "vip"),
        )
        assert row[0] == 1000.0

        # Adding the same tag again is a 200 no-op and keeps added_at.
        clock.now = 2000.0
        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts/10/tags", tok=write,
            payload={"tag": "vip"},
        )
        assert api_ok(status, headers, data)["tags"] == ["vip"]
        row = db.q1(
            "SELECT added_at FROM contact_tags WHERE contact_id = ? AND tag_key = ?",
            ("10", "vip"),
        )
        assert row[0] == 1000.0

        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts/10/tags", tok=write,
            payload={"tag": "beta"},
        )
        assert api_ok(status, headers, data)["tags"] == ["beta", "vip"]

        # Removing returns the refreshed contact and is repeatable.
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/tags/vip", tok=write
        )
        contact = api_ok(status, headers, data)
        assert contact["tags"] == ["beta"]
        assert contact["optin"] == "in"
        clock.now = 3000.0
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/tags/vip", tok=write
        )
        assert api_ok(status, headers, data)["tags"] == ["beta"]

        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/tags/beta", tok=write
        )
        assert api_ok(status, headers, data)["tags"] == []

        # Loopback responses match the stored contact and other rows are untouched.
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/10", headers=auth(read)
        )
        assert api_ok(status, headers, data) == {
            "id": "10",
            "username": "alice",
            "first_name": "Alice",
            "email": "alice@example.com",
            "last_user_action_at": 777.0,
            "optin": "in",
            "tags": [],
            "fields": {},
        }
        assert get_contact(db, "20")["tags"] == []
        assert_no_side_effects(db)


def test_typed_fields_set_repeat_change_and_unset(db):
    seed_contact(db, "10")
    create_contact(db, "20", {"username": "bob", "optin": "out"}, now=1.0)
    write = token(db, "writer", ("write",))
    read = token(db, "reader", ("read",))

    def put_field(port, key, value):
        return json_request(
            port, "PUT", f"/api/v1/contacts/10/fields/{key}", tok=write,
            payload={"value": value},
        )

    def field_row(key):
        return db.q1(
            "SELECT value, updated_at FROM contact_fields "
            "WHERE contact_id = ? AND field_key = ?",
            ("10", key),
        )

    with running(db) as (port, clock):
        clock.now = 1000.0
        status, headers, data = put_field(port, "note", "Hello")
        contact = api_ok(status, headers, data)
        assert contact["fields"] == {"note": "Hello"}
        assert contact["tags"] == [] and contact["optin"] == "in"
        assert field_row("note")[0] == '"Hello"'
        assert field_row("note")[1] == 1000.0

        # Repeating the same text value is a no-op that keeps updated_at.
        clock.now = 2000.0
        status, headers, data = put_field(port, "note", "Hello")
        assert api_ok(status, headers, data)["fields"] == {"note": "Hello"}
        assert field_row("note")[1] == 1000.0

        clock.now = 3000.0
        status, headers, data = put_field(port, "note", "Changed")
        assert api_ok(status, headers, data)["fields"] == {"note": "Changed"}
        assert field_row("note")[0] == '"Changed"'
        assert field_row("note")[1] == 3000.0

        # Numbers keep int/float value equality on repeats and store updates.
        clock.now = 4000.0
        status, headers, data = put_field(port, "score", 42)
        assert api_ok(status, headers, data)["fields"]["score"] == 42
        assert type(api_ok(*put_field(port, "score", 42))["fields"]["score"]) is int
        assert field_row("score")[1] == 4000.0
        clock.now = 5000.0
        status, headers, data = put_field(port, "score", 42.0)
        assert api_ok(status, headers, data)["fields"]["score"] == 42
        assert field_row("score")[1] == 4000.0
        clock.now = 6000.0
        status, headers, data = put_field(port, "score", 43.5)
        contact = api_ok(status, headers, data)
        assert contact["fields"]["score"] == 43.5
        assert field_row("score")[0] == "43.5"
        assert field_row("score")[1] == 6000.0

        # Bool, date and enum values round-trip and are typed in storage.
        status, headers, data = put_field(port, "flag", True)
        assert api_ok(status, headers, data)["fields"]["flag"] is True
        assert field_row("flag")[0] == "true"
        status, headers, data = put_field(port, "born", "2024-02-29")
        assert api_ok(status, headers, data)["fields"]["born"] == "2024-02-29"
        status, headers, data = put_field(port, "tier", "gold")
        assert api_ok(status, headers, data)["fields"]["tier"] == "gold"
        status, headers, data = put_field(port, "tier", "silver")
        contact = api_ok(status, headers, data)
        assert contact["fields"] == {
            "note": "Changed",
            "score": 43.5,
            "flag": True,
            "born": "2024-02-29",
            "tier": "silver",
        }
        assert contact["tags"] == []
        assert contact["optin"] == "in"

        # Unsetting removes one field, refreshes the response, and is repeatable.
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/note", tok=write
        )
        contact = api_ok(status, headers, data)
        assert "note" not in contact["fields"]
        assert contact["fields"]["score"] == 43.5
        assert field_row("note") is None
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/note", tok=write
        )
        assert api_ok(status, headers, data)["fields"] == contact["fields"]

        # Unsetting a defined field that is not assigned is also a 200 no-op.
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/note", tok=write
        )
        assert api_ok(status, headers, data)["fields"] == contact["fields"]

        # The response matches GET and the other contact was not touched.
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/10", headers=auth(read)
        )
        assert api_ok(status, headers, data)["fields"] == contact["fields"]
        assert get_contact(db, "20")["fields"] == {}
        assert get_contact(db, "20")["optin"] == "out"
        assert_no_side_effects(db)


def test_invalid_bodies_types_and_targets_leave_state_unchanged(db):
    seed_contact(db, "10")
    with db.tx() as c:
        set_tag(c, "10", "vip", present=True, now=2.0)
        set_field(c, "10", "note", "keep", now=2.0)
        set_field(c, "10", "score", 1, now=2.0)
        set_field(c, "10", "flag", False, now=2.0)
        set_field(c, "10", "born", "2024-01-02", now=2.0)
        set_field(c, "10", "tier", "gold", now=2.0)
    baseline = get_contact(db, "10")
    write = token(db, "writer", ("write",))

    with running(db) as (port, _):
        # POST /tags: invalid JSON, duplicate keys, non-objects, missing/extra keys.
        for raw in (
            b"",
            b"{not-json",
            b'{"tag":"vip","tag":"beta"}',
            b"[]",
            b'""',
            b"1",
            b"null",
        ):
            status, headers, data = json_request(
                port, "POST", "/api/v1/contacts/10/tags", tok=write, raw=raw
            )
            if raw in (b"", b"{not-json", b'{"tag":"vip","tag":"beta"}'):
                assert_error(status, headers, data, 400, "invalid_json")
            else:
                assert_error(status, headers, data, 422, "invalid_contact")
        for payload in (
            {},
            {"tag": None},
            {"tag": 5},
            {"tag": ["vip"]},
            {"tag": ""},
            {"tag": "bad tag"},
            {"tag": "x" * 41},
            {"tag": "-vip"},
            {"tag": "vip", "extra": 1},
            {"tag": "SECRET VALUE"},
        ):
            status, headers, data = json_request(
                port, "POST", "/api/v1/contacts/10/tags", tok=write, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET" not in data
        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts/10/tags", tok=write,
            payload={"tag": "missing"},
        )
        assert_error(status, headers, data, 404, "not_found")
        for query in ("?x=1", "?limit=1", "?tag=vip"):
            status, headers, data = json_request(
                port, "POST", "/api/v1/contacts/10/tags" + query, tok=write,
                payload={"tag": "beta"},
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        # DELETE /tags/{tag_key}: invalid path keys, unknown tags, bad queries.
        for tag_key, expected in (
            ("bad%20tag", 422),
            ("x" * 41, 422),
            ("missing", 404),
        ):
            status, headers, data = json_request(
                port, "DELETE", "/api/v1/contacts/10/tags/" + tag_key, tok=write
            )
            assert_error(
                status, headers, data, expected,
                "invalid_contact" if expected == 422 else "not_found",
            )
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/tags/SECRET%20KEY", tok=write
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET" not in data
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/tags/vip?x=1", tok=write
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        # PUT /fields/{field_key}: invalid JSON and exact {value} body shape.
        for raw in (
            b"",
            b"{not-json",
            b'{"value":"a","value":"b"}',
            b"[]",
            b'"text"',
            b"true",
            b"null",
            b'{"value": NaN}',
            b'{"value": 1e400}',
        ):
            status, headers, data = json_request(
                port, "PUT", "/api/v1/contacts/10/fields/note", tok=write, raw=raw
            )
            if raw in (b"", b"{not-json", b'{"value":"a","value":"b"}', b'{"value": NaN}', b'{"value": 1e400}'):
                assert_error(status, headers, data, 400, "invalid_json")
            else:
                assert_error(status, headers, data, 422, "invalid_contact")
        for payload in (
            {},
            {"value": "x", "extra": 1},
            {"key": "note", "value": "x"},
            {"value": None},
        ):
            status, headers, data = json_request(
                port, "PUT", "/api/v1/contacts/10/fields/note", tok=write,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")

        # Unsupported or malformed typed values are 422 with no raw echo.
        bad_values = (
            ("note", 1),
            ("note", "SECRET-TEXT" * 400),
            ("note", "\ud800"),
            ("score", True),
            ("score", "1"),
            ("score", None),
            ("flag", 1),
            ("flag", "true"),
            ("born", "2024-02-30"),
            ("born", "2024-2-3"),
            ("born", 20240229),
            ("tier", "bronze"),
            ("tier", 1),
        )
        for field_key, value in bad_values:
            status, headers, data = json_request(
                port, "PUT", f"/api/v1/contacts/10/fields/{field_key}", tok=write,
                payload={"value": value},
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-TEXT" not in data

        # Unknown fields and malformed field keys map to 404 or 422.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/contacts/10/fields/missing", tok=write,
            payload={"value": "x"},
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "PUT", "/api/v1/contacts/10/fields/bad%20key", tok=write,
            payload={"value": "x"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        status, headers, data = json_request(
            port, "PUT", "/api/v1/contacts/10/fields/note?x=1", tok=write,
            payload={"value": "x"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        # DELETE /fields/{field_key}: invalid keys, unknown fields, bad queries.
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/missing", tok=write
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/bad%20key", tok=write
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/10/fields/note?x=1", tok=write
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        # Malformed contact ids fail validation on all four routes.
        for method, target, payload in (
            ("POST", "/api/v1/contacts/abc/tags", {"tag": "beta"}),
            ("DELETE", "/api/v1/contacts/abc/tags/vip", _MISSING),
            ("PUT", "/api/v1/contacts/abc/fields/note", {"value": "x"}),
            ("DELETE", "/api/v1/contacts/abc/fields/note", _MISSING),
            ("POST", "/api/v1/contacts/" + "9" * 26 + "/tags", {"tag": "beta"}),
            ("PUT", "/api/v1/contacts/" + "9" * 26 + "/fields/note", {"value": "x"}),
        ):
            if payload is _MISSING:
                status, headers, data = request(
                    port, method, target, headers=auth(write)
                )
            else:
                status, headers, data = json_request(
                    port, method, target, tok=write, payload=payload
                )
            assert_error(status, headers, data, 422, "invalid_contact")

    assert get_contact(db, "10") == baseline
    assert_no_side_effects(db)


def test_missing_and_tombstoned_contacts_are_404(db):
    seed_contact(db, "10")
    create_contact(
        db, "3", {"username": "tomb", "first_name": "Tomb", "optin": "in"}, now=1.0
    )
    with db.tx() as c:
        set_tag(c, "3", "vip", present=True, now=2.0)
        set_field(c, "3", "note", "old", now=2.0)
    assert delete_contact(db, "3", now=3.0) is True
    write = token(db, "writer", ("write",))

    with running(db) as (port, _):
        for contact_id in ("3", "999"):
            for method, target, payload in (
                ("POST", f"/api/v1/contacts/{contact_id}/tags", {"tag": "vip"}),
                ("DELETE", f"/api/v1/contacts/{contact_id}/tags/vip", _MISSING),
                ("PUT", f"/api/v1/contacts/{contact_id}/fields/note", {"value": "new"}),
                ("DELETE", f"/api/v1/contacts/{contact_id}/fields/note", _MISSING),
                ("POST", f"/api/v1/contacts/{contact_id}/tags", {"tag": "missing"}),
                ("PUT", f"/api/v1/contacts/{contact_id}/fields/missing", {"value": "x"}),
            ):
                if payload is _MISSING:
                    status, headers, data = request(
                        port, method, target, headers=auth(write)
                    )
                else:
                    status, headers, data = json_request(
                        port, method, target, tok=write, payload=payload
                    )
                assert_error(status, headers, data, 404, "not_found")

        # GET follows the same tombstone boundary.
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/3", headers=auth(write)
        )
        assert_error(status, headers, data, 404, "not_found")

    assert get_contact(db, "3") is None
    assert get_contact(db, "999") is None
    # Tombstoned rows keep their existing assignments and gain no new ones.
    tag_rows = db.q(
        "SELECT contact_id, tag_key FROM contact_tags "
        "WHERE contact_id IN ('3','999') ORDER BY contact_id, tag_key"
    )
    assert [(row[0], row[1]) for row in tag_rows] == [("3", "vip")]
    field_rows = db.q(
        "SELECT contact_id, field_key, value FROM contact_fields "
        "WHERE contact_id IN ('3','999') ORDER BY contact_id, field_key"
    )
    assert [(row[0], row[1], row[2]) for row in field_rows] == [
        ("3", "note", '"old"')
    ]
    assert_no_side_effects(db)


def test_rollback_when_the_transaction_fails(db, monkeypatch):
    seed_contact(db, "10")
    with db.tx() as c:
        set_tag(c, "10", "vip", present=True, now=2.0)
        set_field(c, "10", "note", "before", now=2.0)
    baseline = get_contact(db, "10")
    note_row = db.q1(
        "SELECT value, updated_at FROM contact_fields "
        "WHERE contact_id = ? AND field_key = ?",
        ("10", "note"),
    )
    write = token(db, "writer", ("write",))

    def fail_load(conn, igsid):
        raise RuntimeError("boom after mutation")

    with running(db) as (port, _):
        monkeypatch.setattr(api_contacts_module, "_load_from_conn", fail_load)
        for method, target, payload in (
            ("POST", "/api/v1/contacts/10/tags", {"tag": "beta"}),
            ("DELETE", "/api/v1/contacts/10/tags/vip", _MISSING),
            ("PUT", "/api/v1/contacts/10/fields/note", {"value": "after"}),
            ("DELETE", "/api/v1/contacts/10/fields/note", _MISSING),
        ):
            if payload is _MISSING:
                status, headers, data = request(
                    port, method, target, headers=auth(write)
                )
            else:
                status, headers, data = json_request(
                    port, method, target, tok=write, payload=payload
                )
            assert_error(status, headers, data, 500, "internal_error")

        # Every mutation was rolled back before the failed load could commit.
        assert get_contact(db, "10") == baseline
        assert db.q1(
            "SELECT added_at FROM contact_tags WHERE contact_id = ? AND tag_key = ?",
            ("10", "vip"),
        )[0] == 2.0
        assert db.q1(
            "SELECT COUNT(*) FROM contact_tags WHERE contact_id = ? AND tag_key = ?",
            ("10", "beta"),
        )[0] == 0
        row = db.q1(
            "SELECT value, updated_at FROM contact_fields "
            "WHERE contact_id = ? AND field_key = ?",
            ("10", "note"),
        )
        assert (row[0], row[1]) == (note_row[0], note_row[1])

        # With the real loader restored, loopback reads still see the old state.
        monkeypatch.undo()
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/10", headers=auth(write)
        )
        assert api_ok(status, headers, data) == baseline
        assert_no_side_effects(db)
