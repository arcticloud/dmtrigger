from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

from dmtrigger.api import make_server
from dmtrigger.api_registries import registry_routes
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contact_attributes import set_field, unset_field
from dmtrigger.contacts import create_contact, get_contact
from dmtrigger.store import Store

MAX_OFFSET = (1 << 63) - 1


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_registries.db")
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
        routes=registry_routes(),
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


def json_request(port, method, target, *, tok=None, payload=None, raw=None):
    headers = {}
    if tok is not None:
        headers.update(auth(tok))
    if raw is not None:
        body = raw
    else:
        body = json.dumps(payload).encode("utf-8")
    headers["Content-Type"] = "application/json"
    return request(port, method, target, headers=headers, body=body)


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


def api_ok(status, headers, data, expected_status=200):
    assert status == expected_status
    assert headers["content-type"].startswith("application/json")
    payload = json_body(data)
    assert payload["ok"] is True
    assert set(payload) == {"ok", "data"}
    return payload["data"]


def test_openapi_shapes_crud_and_lifecycle(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        for target in ("tags", "fields", "segments"):
            status, headers, data = request(
                port, "GET", "/api/v1/" + target, headers=auth(writer)
            )
            assert api_ok(status, headers, data) == []

        status, headers, data = json_request(
            port, "POST", "/api/v1/tags", tok=writer,
            payload={"key": "vip", "name": "VIP"},
        )
        assert api_ok(status, headers, data, 201) == {"key": "vip", "name": "VIP"}
        for key, name in (("zeta", "Zeta"), ("alpha", "Alpha")):
            status, headers, data = json_request(
                port, "POST", "/api/v1/tags", tok=writer,
                payload={"key": key, "name": name},
            )
            assert api_ok(status, headers, data, 201) == {"key": key, "name": name}

        status, headers, data = json_request(
            port, "POST", "/api/v1/fields", tok=writer,
            payload={
                "key": "tier",
                "name": "Tier",
                "type": "enum",
                "options": ["gold", "silver"],
            },
        )
        assert api_ok(status, headers, data, 201) == {
            "key": "tier", "name": "Tier", "type": "enum",
            "options": ["gold", "silver"],
        }
        # Field options are optional and default to an empty array.
        status, headers, data = json_request(
            port, "POST", "/api/v1/fields", tok=writer,
            payload={"key": "note", "name": "Note", "type": "text"},
        )
        assert api_ok(status, headers, data, 201) == {
            "key": "note", "name": "Note", "type": "text", "options": [],
        }

        status, headers, data = json_request(
            port, "POST", "/api/v1/segments", tok=writer,
            payload={
                "key": "beta_in",
                "name": "Beta in",
                "filters": {
                    "tags": ["beta", "beta", "vip"],
                    "optin": "in",
                    "q": "Hello",
                    "fields": {"score": 1, "flag": True},
                },
            },
        )
        assert api_ok(status, headers, data, 201) == {
            "key": "beta_in",
            "name": "Beta in",
            "filters": {
                "q": "Hello",
                "tags": ["beta", "vip"],
                "optin": "in",
                "fields": {"score": 1, "flag": True},
            },
        }
        status, headers, data = json_request(
            port, "POST", "/api/v1/segments", tok=writer,
            payload={"key": "empty", "name": "Empty", "filters": {}},
        )
        assert api_ok(status, headers, data, 201) == {
            "key": "empty", "name": "Empty", "filters": {},
        }

        status, headers, data = request(
            port, "GET", "/api/v1/tags", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {"key": "alpha", "name": "Alpha"},
            {"key": "vip", "name": "VIP"},
            {"key": "zeta", "name": "Zeta"},
        ]
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {"key": "note", "name": "Note", "type": "text", "options": []},
            {
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            },
        ]
        status, headers, data = request(
            port, "GET", "/api/v1/segments", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {"key": "beta_in", "name": "Beta in", "filters": {
                "q": "Hello", "tags": ["beta", "vip"], "optin": "in",
                "fields": {"score": 1, "flag": True},
            }},
            {"key": "empty", "name": "Empty", "filters": {}},
        ]

        # Tag update uses PUT with the complete Tag body. The body key must
        # match the URL key; omitted or different keys cannot rename a tag.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/tags/vip", tok=writer,
            payload={"key": "vip", "name": "Very Important"},
        )
        assert api_ok(status, headers, data) == {
            "key": "vip", "name": "Very Important",
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/tags/vip", tok=writer,
            payload={"key": "vip", "name": "VIP"},
        )
        assert api_ok(status, headers, data) == {"key": "vip", "name": "VIP"}
        status, headers, data = json_request(
            port, "PUT", "/api/v1/tags/vip", tok=writer,
            payload={"key": "SECRET-RENAMED", "name": "Nope"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-RENAMED" not in data

        # Field update is a full replacement; options default to [].
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Tier Renamed", "type": "enum",
                "options": ["gold", "silver"],
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "tier", "name": "Tier Renamed", "type": "enum",
            "options": ["gold", "silver"],
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Tier Renamed", "type": "enum",
                "options": ["gold", "silver", "platinum"],
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "tier", "name": "Tier Renamed", "type": "enum",
            "options": ["gold", "silver", "platinum"],
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "tier", "name": "Tier", "type": "enum",
            "options": ["gold", "silver"],
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/note", tok=writer,
            payload={"key": "note", "name": "Note 2", "type": "text"},
        )
        assert api_ok(status, headers, data) == {
            "key": "note", "name": "Note 2", "type": "text", "options": [],
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={"key": "other", "name": "Nope", "type": "text"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"other" not in data

        # Segment update uses PUT with the complete Segment body.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/beta_in", tok=writer,
            payload={
                "key": "beta_in", "name": "Beta opt-in",
                "filters": {
                    "tags": ["beta", "beta", "vip"],
                    "optin": "in",
                    "q": "Hello",
                    "fields": {"score": 1, "flag": True},
                },
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "beta_in", "name": "Beta opt-in",
            "filters": {
                "q": "Hello", "tags": ["beta", "vip"], "optin": "in",
                "fields": {"score": 1, "flag": True},
            },
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/beta_in", tok=writer,
            payload={
                "key": "beta_in", "name": "Beta opt-in",
                "filters": {"optin": "out"},
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "beta_in", "name": "Beta opt-in", "filters": {"optin": "out"},
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/beta_in", tok=writer,
            payload={
                "key": "beta_in", "name": "Beta final",
                "filters": {"tags": ["vip"]},
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "beta_in", "name": "Beta final", "filters": {"tags": ["vip"]},
        }
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/beta_in", tok=writer,
            payload={"key": "other", "name": "Nope", "filters": {}},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"other" not in data

        # Deletes return {deleted: bool} and repeat idempotently.
        for target in (
            "/api/v1/tags/vip",
            "/api/v1/fields/note",
            "/api/v1/segments/empty",
        ):
            status, headers, data = request(
                port, "DELETE", target, headers=auth(writer)
            )
            assert api_ok(status, headers, data) == {"deleted": True}
            status, headers, data = request(
                port, "DELETE", target, headers=auth(writer)
            )
            assert api_ok(status, headers, data) == {"deleted": False}

        status, headers, data = request(
            port, "GET", "/api/v1/tags", headers=auth(writer)
        )
        assert [item["key"] for item in api_ok(status, headers, data)] == ["alpha", "zeta"]
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert [item["key"] for item in api_ok(status, headers, data)] == ["tier"]
        status, headers, data = request(
            port, "GET", "/api/v1/segments", headers=auth(writer)
        )
        assert [item["key"] for item in api_ok(status, headers, data)] == ["beta_in"]


def test_scope_authentication_and_error_separation(db):
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))

    routes = (
        ("GET", "/api/v1/tags"),
        ("POST", "/api/v1/tags"),
        ("PUT", "/api/v1/tags/vip"),
        ("DELETE", "/api/v1/tags/vip"),
        ("GET", "/api/v1/fields"),
        ("POST", "/api/v1/fields"),
        ("PUT", "/api/v1/fields/tier"),
        ("DELETE", "/api/v1/fields/tier"),
        ("GET", "/api/v1/segments"),
        ("POST", "/api/v1/segments"),
        ("PUT", "/api/v1/segments/seg"),
        ("DELETE", "/api/v1/segments/seg"),
    )
    with running(db) as (port, _):
        for method, target in routes:
            status, headers, data = request(port, method, target)
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

        # A read token can list all registries.
        for target in ("/api/v1/tags", "/api/v1/fields", "/api/v1/segments"):
            status, headers, data = request(port, "GET", target, headers=auth(read))
            assert api_ok(status, headers, data) == []

        # Read scope cannot mutate, even with malformed JSON; auth rejects first.
        for method, target in (
            ("POST", "/api/v1/tags"),
            ("PUT", "/api/v1/tags/vip"),
            ("DELETE", "/api/v1/tags/vip"),
            ("POST", "/api/v1/fields"),
            ("PUT", "/api/v1/fields/tier"),
            ("DELETE", "/api/v1/fields/tier"),
            ("POST", "/api/v1/segments"),
            ("PUT", "/api/v1/segments/seg"),
            ("DELETE", "/api/v1/segments/seg"),
        ):
            status, headers, data = json_request(
                port, method, target, tok=read, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Write implies read, and admin implies write and read.
        for index, tok in enumerate((write, admin), start=1):
            suffix = str(index)
            tag_key = "tag" + suffix
            field_key = "field" + suffix
            segment_key = "segment" + suffix
            status, headers, data = json_request(
                port, "POST", "/api/v1/tags", tok=tok,
                payload={"key": tag_key, "name": "Tag " + suffix},
            )
            assert api_ok(status, headers, data, 201)["key"] == tag_key
            status, headers, data = json_request(
                port, "POST", "/api/v1/fields", tok=tok,
                payload={"key": field_key, "name": "Field " + suffix, "type": "text"},
            )
            assert api_ok(status, headers, data, 201)["key"] == field_key
            status, headers, data = json_request(
                port, "POST", "/api/v1/segments", tok=tok,
                payload={"key": segment_key, "name": "Segment " + suffix, "filters": {}},
            )
            assert api_ok(status, headers, data, 201)["key"] == segment_key
            for target in ("/api/v1/tags", "/api/v1/fields", "/api/v1/segments"):
                status, headers, data = request(port, "GET", target, headers=auth(tok))
                assert isinstance(api_ok(status, headers, data), list)
            status, headers, data = json_request(
                port, "PUT", "/api/v1/tags/" + tag_key, tok=tok,
                payload={"key": tag_key, "name": "Updated " + suffix},
            )
            assert api_ok(status, headers, data)["name"] == "Updated " + suffix
            status, headers, data = json_request(
                port, "PUT", "/api/v1/fields/" + field_key, tok=tok,
                payload={
                    "key": field_key, "name": "Updated " + suffix, "type": "text",
                },
            )
            assert api_ok(status, headers, data)["name"] == "Updated " + suffix
            status, headers, data = json_request(
                port, "PUT", "/api/v1/segments/" + segment_key, tok=tok,
                payload={
                    "key": segment_key, "name": "Updated " + suffix, "filters": {},
                },
            )
            assert api_ok(status, headers, data)["name"] == "Updated " + suffix
            for target in (
                "/api/v1/tags/" + tag_key,
                "/api/v1/fields/" + field_key,
                "/api/v1/segments/" + segment_key,
            ):
                status, headers, data = request(
                    port, "DELETE", target, headers=auth(tok)
                )
                assert api_ok(status, headers, data) == {"deleted": True}

        # Revocation remains 401, not 403.
        admin_id = admin["record"]["id"]
        assert revoke_token(db, admin_id, now=50.0) is True
        status, headers, data = request(
            port, "GET", "/api/v1/tags", headers=auth(admin)
        )
        assert_error(status, headers, data, 401, "unauthorized")


def test_list_pagination_unknown_query_and_method_precedence(db):
    writer = token(db, "writer", ("write",))
    reader = token(db, "reader", ("read",))
    with running(db) as (port, _):
        for key in ("a", "b", "c", "d"):
            status, _, data = json_request(
                port, "POST", "/api/v1/tags", tok=writer,
                payload={"key": key, "name": key.upper()},
            )
            assert status == 201
            status, _, data = json_request(
                port, "POST", "/api/v1/fields", tok=writer,
                payload={"key": key, "name": key.upper(), "type": "text"},
            )
            assert status == 201
            status, _, data = json_request(
                port, "POST", "/api/v1/segments", tok=writer,
                payload={"key": key, "name": key.upper(), "filters": {}},
            )
            assert status == 201

        for target in ("/api/v1/tags", "/api/v1/fields", "/api/v1/segments"):
            def list_keys(query=""):
                url = target + (("?" + query) if query else "")
                status, headers, data = request(
                    port, "GET", url, headers=auth(reader)
                )
                if status != 200:
                    return status, headers, data
                return status, headers, [item["key"] for item in api_ok(status, headers, data)]

            status, headers, keys = list_keys()
            assert status == 200 and keys == ["a", "b", "c", "d"]
            status, headers, keys = list_keys("limit=2&offset=1")
            assert status == 200 and keys == ["b", "c"]
            status, headers, keys = list_keys("limit=001&offset=000")
            assert status == 200 and keys == ["a"]
            status, headers, keys = list_keys("limit=200&offset=0")
            assert status == 200 and keys == ["a", "b", "c", "d"]
            status, headers, keys = list_keys(f"offset={MAX_OFFSET}")
            assert status == 200 and keys == []
            status, headers, keys = list_keys("limit=1&offset=10")
            assert status == 200 and keys == []

            invalid_queries = [
                "limit=0",
                "limit=201",
                "limit=-1",
                "limit=+1",
                "limit=1.0",
                "limit=1e2",
                "limit=abc",
                "limit=",
                "limit=%D9%A1",
                "limit=" + ("9" * 5000),
                "offset=-1",
                f"offset={MAX_OFFSET + 1}",
                "offset=1.5",
                "offset=",
                "offset=" + ("9" * 5000),
                "foo=1",
                "unknown=SECRET-VALUE",
                "q=x",
                "tag=vip",
                "optin=in",
                "segment=default",
            ]
            for query in invalid_queries:
                status, headers, data = list_keys(query)
                assert_error(status, headers, data, 422, "invalid_contact")
                assert b"SECRET-VALUE" not in data
                assert b"5000" not in data

        # Only the documented methods exist on detail paths: PATCH is
        # unsupported, while PUT is the single update verb.
        for target in ("/api/v1/tags/a", "/api/v1/fields/a", "/api/v1/segments/a"):
            status, headers, data = request(port, "GET", target, headers=auth(reader))
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "DELETE, PUT"
            status, headers, data = json_request(
                port, "PATCH", target, tok=writer, payload={"name": "A"}
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == "DELETE, PUT"
        status, headers, data = json_request(
            port, "POST", "/api/v1/tags/a", tok=writer, payload={"name": "A"}
        )
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers.get("allow") == "DELETE, PUT"
        for target, payload in (
            ("/api/v1/tags/a", {"key": "a", "name": "Alpha"}),
            ("/api/v1/fields/a", {"key": "a", "name": "Alpha", "type": "text"}),
            ("/api/v1/segments/a", {"key": "a", "name": "Alpha", "filters": {}}),
        ):
            status, headers, data = json_request(
                port, "PUT", target, tok=writer, payload=payload
            )
            updated = api_ok(status, headers, data)
            assert updated["key"] == "a"
            assert updated["name"] == "Alpha"


def test_body_validation_required_fields_defaults_and_no_input_echo(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        # Malformed or duplicate-key JSON is handled by the shared transport.
        status, headers, data = json_request(
            port, "POST", "/api/v1/tags", tok=writer, raw=b"{not-json"
        )
        assert_error(status, headers, data, 400, "invalid_json")
        status, headers, data = json_request(
            port, "POST", "/api/v1/tags", tok=writer,
            raw=b'{"key":"a","key":"b","name":"N"}',
        )
        assert_error(status, headers, data, 400, "invalid_json")

        for target in ("/api/v1/tags", "/api/v1/fields", "/api/v1/segments"):
            for payload in ([], "text", 1, None, True):
                status, headers, data = json_request(
                    port, "POST", target, tok=writer, payload=payload
                )
                assert_error(status, headers, data, 422, "invalid_contact")

        def invalid(target, payload, marker=None):
            status, headers, data = json_request(
                port, "POST", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            if marker is not None:
                assert marker.encode("utf-8") not in data

        invalid("/api/v1/tags", {})
        invalid("/api/v1/tags", {"key": "onlykey"})
        invalid("/api/v1/tags", {"name": "onlyname"})
        invalid(
            "/api/v1/tags",
            {"key": "k", "name": "N", "extra": "SECRET-EXTRA"},
            "SECRET-EXTRA",
        )
        invalid(
            "/api/v1/tags",
            {"key": "bad SECRET-ID", "name": "N"},
            "SECRET-ID",
        )
        invalid(
            "/api/v1/tags",
            {"key": "k", "name": "SECRET\nNAME"},
            "SECRET",
        )
        invalid("/api/v1/tags", {"key": "k", "name": ""})
        invalid("/api/v1/tags", {"key": "k", "name": "x" * 121})

        invalid("/api/v1/fields", {})
        invalid("/api/v1/fields", {"name": "Field", "type": "text"})
        invalid("/api/v1/fields", {"key": "f", "type": "text"})
        invalid("/api/v1/fields", {"key": "f", "name": "Field"})
        invalid(
            "/api/v1/fields",
            {"key": "f", "name": "Field", "type": "text", "extra": "SECRET-EXTRA"},
            "SECRET-EXTRA",
        )
        for options in (None, "abc", {"a": 1}, [1], ["SECRET-OPTION", "SECRET-OPTION"]):
            marker = "SECRET-OPTION" if isinstance(options, list) else None
            invalid(
                "/api/v1/fields",
                {"key": "f", "name": "Field", "type": "enum", "options": options},
                marker,
            )
        invalid(
            "/api/v1/fields",
            {"key": "f", "name": "Field", "type": "SECRET-TYPE"},
            "SECRET-TYPE",
        )
        invalid(
            "/api/v1/fields",
            {"key": "bad SECRET-ID", "name": "Field", "type": "text"},
            "SECRET-ID",
        )
        invalid(
            "/api/v1/fields",
            {"key": "f", "name": "SECRET\nNAME", "type": "text"},
            "SECRET",
        )

        invalid("/api/v1/segments", {})
        invalid("/api/v1/segments", {"name": "Seg", "filters": {}})
        invalid("/api/v1/segments", {"key": "s", "filters": {}})
        invalid("/api/v1/segments", {"key": "s", "name": "Seg"})
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "Seg", "filters": {}, "extra": "SECRET-EXTRA"},
            "SECRET-EXTRA",
        )
        for filters in (None, [], "filters", 1):
            invalid("/api/v1/segments", {"key": "s", "name": "Seg", "filters": filters})
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "Seg", "filters": {"unknown": "SECRET-FILTER"}},
            "SECRET-FILTER",
        )
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "Seg", "filters": {"optin": "SECRET-OPTIN"}},
            "SECRET-OPTIN",
        )
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "Seg", "filters": {"tags": "SECRET-TAGS"}},
            "SECRET-TAGS",
        )
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "Seg", "filters": {"fields": {"x": None}}},
        )
        invalid(
            "/api/v1/segments",
            {"key": "bad SECRET-ID", "name": "Seg", "filters": {}},
            "SECRET-ID",
        )
        invalid(
            "/api/v1/segments",
            {"key": "s", "name": "SECRET\nNAME", "filters": {}},
            "SECRET",
        )

        # Failed creates leave all registries empty.
        for target in ("/api/v1/tags", "/api/v1/fields", "/api/v1/segments"):
            status, headers, data = request(
                port, "GET", target, headers=auth(writer)
            )
            assert api_ok(status, headers, data) == []

        # Create valid records, then exercise update validation.
        for target, payload in (
            ("/api/v1/tags", {"key": "vip", "name": "VIP"}),
            ("/api/v1/fields", {"key": "tier", "name": "Tier", "type": "text"}),
            ("/api/v1/segments", {"key": "seg", "name": "Seg", "filters": {}}),
        ):
            status, _, _ = json_request(port, "POST", target, tok=writer, payload=payload)
            assert status == 201

        # Updates use the same complete body schema as creates.
        for target, payload, marker in (
            (
                "/api/v1/tags/vip",
                {"key": "vip", "name": "N", "extra": "SECRET"},
                "SECRET",
            ),
            (
                "/api/v1/fields/tier",
                {"key": "tier", "name": "N", "type": "text", "extra": "SECRET"},
                "SECRET",
            ),
            (
                "/api/v1/segments/seg",
                {"key": "seg", "name": "N", "filters": {}, "extra": "SECRET"},
                "SECRET",
            ),
        ):
            status, headers, data = json_request(
                port, "PUT", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert marker.encode("utf-8") not in data

        # Incomplete bodies and mismatched body keys are rejected.
        for target, payload in (
            ("/api/v1/tags/vip", {}),
            ("/api/v1/tags/vip", {"name": "N"}),
            ("/api/v1/tags/vip", {"key": "vip"}),
            ("/api/v1/tags/vip", {"key": "other", "name": "N"}),
            ("/api/v1/fields/tier", {}),
            ("/api/v1/fields/tier", {"key": "tier"}),
            ("/api/v1/fields/tier", {"name": "N", "type": "text"}),
            ("/api/v1/fields/tier", {"key": "tier", "name": "N"}),
            ("/api/v1/fields/tier", {"key": "tier", "type": "text"}),
            (
                "/api/v1/fields/tier",
                {"key": "other", "name": "N", "type": "text"},
            ),
            ("/api/v1/segments/seg", {}),
            ("/api/v1/segments/seg", {"key": "seg"}),
            ("/api/v1/segments/seg", {"name": "N", "filters": {}}),
            ("/api/v1/segments/seg", {"key": "seg", "name": "N"}),
            ("/api/v1/segments/seg", {"key": "seg", "filters": {}}),
            (
                "/api/v1/segments/seg",
                {"key": "other", "name": "N", "filters": {}},
            ),
        ):
            status, headers, data = json_request(
                port, "PUT", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"other" not in data

        # Invalid domain inputs on updates do not echo raw values.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/tags/vip", tok=writer,
            payload={"key": "vip", "name": "SECRET\nNAME"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET" not in data
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={"key": "tier", "name": "SECRET\nNAME", "type": "text"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET" not in data
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/seg", tok=writer,
            payload={
                "key": "seg", "name": "Seg",
                "filters": {"optin": "SECRET-OPTIN"},
            },
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-OPTIN" not in data

        # Malformed path identifiers are 422 and not echoed.
        for target, payload in (
            (
                "/api/v1/tags/bad%20SECRET-ID",
                {"key": "bad SECRET-ID", "name": "N"},
            ),
            (
                "/api/v1/fields/bad%20SECRET-ID",
                {"key": "bad SECRET-ID", "name": "N", "type": "text"},
            ),
            (
                "/api/v1/segments/bad%20SECRET-ID",
                {"key": "bad SECRET-ID", "name": "N", "filters": {}},
            ),
        ):
            status, headers, data = json_request(
                port, "PUT", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-ID" not in data

        # Missing update targets are 404 without altering existing records.
        for target, payload in (
            ("/api/v1/tags/missing", {"key": "missing", "name": "N"}),
            (
                "/api/v1/fields/missing",
                {"key": "missing", "name": "N", "type": "text"},
            ),
            (
                "/api/v1/segments/missing",
                {"key": "missing", "name": "N", "filters": {}},
            ),
        ):
            status, headers, data = json_request(
                port, "PUT", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 404, "not_found")

        # After all rejected updates, the stored records are unchanged.
        status, headers, data = request(
            port, "GET", "/api/v1/tags", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [{"key": "vip", "name": "VIP"}]
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {"key": "tier", "name": "Tier", "type": "text", "options": []}
        ]
        status, headers, data = request(
            port, "GET", "/api/v1/segments", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {"key": "seg", "name": "Seg", "filters": {}}
        ]


def test_duplicate_create_missing_update_and_atomic_field_option_change(db):
    writer = token(db, "writer", ("write",))
    create_contact(db, "1", {"username": "alice"}, now=1.0)
    with running(db) as (port, _):
        for target, payload in (
            ("/api/v1/tags", {"key": "vip", "name": "VIP"}),
            (
                "/api/v1/fields",
                {
                    "key": "tier", "name": "Tier", "type": "enum",
                    "options": ["gold", "silver"],
                },
            ),
            ("/api/v1/segments", {"key": "seg", "name": "Seg", "filters": {}}),
        ):
            status, _, _ = json_request(port, "POST", target, tok=writer, payload=payload)
            assert status == 201
            status, headers, data = json_request(
                port, "POST", target, tok=writer, payload=payload
            )
            assert_error(status, headers, data, 409, "conflict")
            assert b"vip" not in data and b"Tier" not in data and b"Seg" not in data

        with db.tx() as c:
            assert set_field(c, "1", "tier", "gold", now=2.0) is True

        # Changing a field while a used enum option is removed conflicts and
        # rolls back both the option and name changes atomically.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Changed Name", "type": "enum",
                "options": ["silver", "SECRET-OPT"],
            },
        )
        assert_error(status, headers, data, 409, "conflict")
        assert b"SECRET-OPT" not in data
        assert get_contact(db, "1")["fields"] == {"tier": "gold"}

        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            }
        ]

        # Type changes are also rejected while an assignment exists.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Changed Type", "type": "text",
                "options": [],
            },
        )
        assert_error(status, headers, data, 409, "conflict")
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            }
        ]

        # Incomplete bodies cannot alter a field while an assignment exists.
        for payload in (
            {"name": "Incomplete", "type": "text", "options": []},
            {"key": "tier", "name": "Incomplete"},
            {"key": "other", "name": "Incomplete", "type": "text"},
        ):
            status, headers, data = json_request(
                port, "PUT", "/api/v1/fields/tier", tok=writer,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            }
        ]

        # Invalid option shapes return 422 and change nothing.
        for options, marker in (
            (None, None),
            (["SECRET-OPTION", "SECRET-OPTION"], "SECRET-OPTION"),
            (["gold", 1], None),
        ):
            status, headers, data = json_request(
                port, "PUT", "/api/v1/fields/tier", tok=writer,
                payload={
                    "key": "tier", "name": "Invalid", "type": "enum",
                    "options": options,
                },
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            if marker is not None:
                assert marker.encode("utf-8") not in data
        status, headers, data = request(
            port, "GET", "/api/v1/fields", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {
                "key": "tier", "name": "Tier", "type": "enum",
                "options": ["gold", "silver"],
            }
        ]

        # Adding an option and renaming remain allowed while values exist.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={
                "key": "tier", "name": "Tier Plus", "type": "enum",
                "options": ["gold", "silver", "platinum"],
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "tier", "name": "Tier Plus", "type": "enum",
            "options": ["gold", "silver", "platinum"],
        }
        assert get_contact(db, "1")["fields"] == {"tier": "gold"}

        # Once the assignment is removed, changing type is allowed.
        with db.tx() as c:
            assert unset_field(c, "1", "tier") is True
        status, headers, data = json_request(
            port, "PUT", "/api/v1/fields/tier", tok=writer,
            payload={"key": "tier", "name": "Tier Text", "type": "text"},
        )
        assert api_ok(status, headers, data) == {
            "key": "tier", "name": "Tier Text", "type": "text", "options": [],
        }


def test_segment_lifecycle_and_key_immutability(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        filters = {
            "q": "Hello",
            "tags": ["vip", "beta", "vip"],
            "optin": "in",
            "fields": {"score": 1.5, "active": False, "note": "Привет"},
        }
        status, headers, data = json_request(
            port, "POST", "/api/v1/segments", tok=writer,
            payload={"key": "seg1", "name": "Segment 1", "filters": filters},
        )
        created = api_ok(status, headers, data, 201)
        assert created == {
            "key": "seg1",
            "name": "Segment 1",
            "filters": {
                "q": "Hello", "tags": ["vip", "beta"], "optin": "in",
                "fields": {"score": 1.5, "active": False, "note": "Привет"},
            },
        }
        assert created["filters"]["tags"] == ["vip", "beta"]

        status, headers, data = json_request(
            port, "POST", "/api/v1/segments", tok=writer,
            payload={"key": "seg1", "name": "Duplicate", "filters": {}},
        )
        assert_error(status, headers, data, 409, "conflict")
        assert b"Duplicate" not in data

        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/seg1", tok=writer,
            payload={
                "key": "seg1", "name": "Renamed", "filters": filters,
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "seg1", "name": "Renamed", "filters": created["filters"],
        }

        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/seg1", tok=writer,
            payload={
                "key": "seg1", "name": "Renamed",
                "filters": {"tags": ["beta"], "optin": "out"},
            },
        )
        assert api_ok(status, headers, data) == {
            "key": "seg1", "name": "Renamed",
            "filters": {"tags": ["beta"], "optin": "out"},
        }

        # A mismatched key is rejected and leaves the segment untouched.
        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/seg1", tok=writer,
            payload={"key": "seg2", "name": "Moved", "filters": {}},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"seg2" not in data and b"Moved" not in data
        status, headers, data = request(
            port, "GET", "/api/v1/segments", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [
            {
                "key": "seg1", "name": "Renamed",
                "filters": {"tags": ["beta"], "optin": "out"},
            }
        ]

        status, headers, data = json_request(
            port, "PUT", "/api/v1/segments/missing", tok=writer,
            payload={"key": "missing", "name": "Nope", "filters": {}},
        )
        assert_error(status, headers, data, 404, "not_found")

        status, headers, data = request(
            port, "DELETE", "/api/v1/segments/seg1", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {"deleted": True}
        status, headers, data = request(
            port, "DELETE", "/api/v1/segments/seg1", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {"deleted": False}
        status, headers, data = request(
            port, "GET", "/api/v1/segments", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == []
