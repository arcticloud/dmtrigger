"""FlowSpec draft and publication REST routes over real loopback HTTP."""
from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

from dmtrigger import cli
from dmtrigger.api import Route, make_server
from dmtrigger.api_flows import (
    FLOWS_PATH,
    FLOW_PATH,
    PUBLISH_PATH,
    STATS_PATH,
    VERSIONS_PATH,
    flow_routes,
)
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.flow_defs import RESERVED_IDS
from dmtrigger.flow_spec import ValidationError, parse_spec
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
    database = Store(tmp_path / "api_flows.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",), *, now=10.0):
    return create_token(db, name, list(scopes), now=now)


def auth(tok):
    return {"Authorization": "Bearer " + tok["token"]}


@contextlib.contextmanager
def running(db, *, routes=None):
    clock = Clock()
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: None,
        origins=(),
        clock=clock,
        routes=flow_routes() if routes is None else routes,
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


def make_doc(*, flow_id="gaid", name="Guide", text="Hello {{contact.username}}"):
    return {
        "schema": 1,
        "id": flow_id,
        "name": name,
        "entry": "start",
        "variables": {"src": "reel"},
        "triggers": [
            {
                "id": "comment",
                "type": "comment_keyword",
                "match": {"whole_word": ["guide"]},
            }
        ],
        "nodes": {
            "start": {"type": "start", "next": "greet", "ui": {"x": 0, "y": 0}},
            "greet": {
                "type": "message",
                "next": "end",
                "blocks": [{"type": "text", "text": text}, {"type": "buttons", "buttons": [
                    {"id": "ok", "type": "postback", "title": "OK", "next": "end"}]}],
                "ui": {"x": 260.5, "y": -10},
            },
            "end": {"type": "end"},
        },
    }


def test_route_table_exposes_exact_flow_routes():
    routes = flow_routes()
    assert isinstance(routes, tuple)
    assert all(isinstance(route, Route) and callable(route.handler) for route in routes)
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", FLOWS_PATH, "read"),
        ("POST", FLOWS_PATH, "write"),
        ("GET", FLOW_PATH, "read"),
        ("PUT", FLOW_PATH, "write"),
        ("DELETE", FLOW_PATH, "write"),
        ("GET", STATS_PATH, "read"),
        ("GET", "/api/v1/flows/{flow_id}/variants/{node_id}", "read"),
        ("GET", VERSIONS_PATH, "read"),
        ("GET", "/api/v1/flows/{flow_id}/review", "read"),
        ("GET", "/api/v1/flows/{flow_id}/check", "read"),
        ("POST", PUBLISH_PATH, "write"),
        ("POST", "/api/v1/flows/{flow_id}/stop", "write"),
        ("POST", "/api/v1/flows/{flow_id}/simulate", "read"),
        ("POST", "/api/v1/flows/simulate", "read"),
        ("GET", "/api/v1/flow-templates", "read"),
        ("POST", "/api/v1/flow-templates/{template_id}", "read"),
    ]
    assert (FLOWS_PATH, FLOW_PATH, VERSIONS_PATH, PUBLISH_PATH) == (
        "/api/v1/flows",
        "/api/v1/flows/{flow_id}",
        "/api/v1/flows/{flow_id}/versions",
        "/api/v1/flows/{flow_id}/publish",
    )
    assert routes == flow_routes()
    assert {(r.method, r.path.removeprefix(FLOWS_PATH), r.log) for r in routes if r.log} == {
        ("POST", "", "flow.save"), ("PUT", "/{flow_id}", "flow.save"), ("DELETE", "/{flow_id}", "flow.delete"),
        ("POST", "/{flow_id}/publish", "flow.publish"), ("POST", "/{flow_id}/stop", "flow.stop")}


def test_cli_mounts_flow_routes_without_touching_other_control_routes():
    mounted = [(r.method, r.path, r.scope) for r in cli._control_routes()]
    for route in flow_routes():
        assert (route.method, route.path, route.scope) in mounted


def test_loopback_create_get_edit_publish_history_delete(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, clock):
        status, headers, data = request(
            port, "GET", FLOWS_PATH, headers=auth(writer)
        )
        assert api_ok(status, headers, data) == []

        clock.now = 1000.0
        first_doc = make_doc(name="V1", text="one")
        first_draft = parse_spec(first_doc)
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer, payload=first_doc
        )
        created = api_ok(status, headers, data, 201)
        assert list(created) == [
            "id",
            "name",
            "draft",
            "revision",
            "issues",
            "status",
            "active_version",
            "created_at",
            "updated_at",
            "next_media",
            "agent",
        ]
        assert created == {
            "id": "gaid",
            "name": "V1",
            "draft": first_draft,
            "revision": created["revision"],
            "issues": [],
            "status": "draft",
            "active_version": None,
            "created_at": 1000.0,
            "updated_at": 1000.0,
            "next_media": [],
            "agent": None,
        }
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == created
        status, headers, data = request(
            port, "GET", FLOWS_PATH, headers=auth(writer)
        )
        no_stats = {"runs": 0, "delivered": 0, "clicks": 0, "errors": 0}
        assert api_ok(status, headers, data) == [{**created, "live_triggers": [], "stats": no_stats}]
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == []

        # Publish before any edit: the immutable snapshot becomes version 1.
        clock.now = 1010.0
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/gaid/publish", tok=writer
        )
        v1 = api_ok(status, headers, data, 201)
        assert list(v1) == ["flow_id", "version", "spec", "created_at"]
        assert v1 == {
            "flow_id": "gaid",
            "version": 1,
            "spec": first_draft,
            "created_at": 1010.0,
        }
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        flow = api_ok(status, headers, data)
        assert flow["active_version"] == 1
        assert flow["updated_at"] == 1010.0
        assert flow["draft"] == first_draft

        # Editing after publication changes only the live draft and name.
        clock.now = 1020.0
        second_doc = make_doc(name="V2", text="two")
        second_draft = parse_spec(second_doc)
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer, payload=second_doc
        )
        edited = api_ok(status, headers, data)
        assert edited == {
            "id": "gaid",
            "name": "V2",
            "draft": second_draft,
            "revision": edited["revision"],
            "issues": [],
            "status": "live",
            "active_version": 1,
            "created_at": 1000.0,
            "updated_at": 1020.0,
            "next_media": [],
            "agent": None,
        }
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [v1]
        assert (
            v1["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "one"
        )

        # Publishing again allocates version 2 without mutating version 1.
        clock.now = 1030.0
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/gaid/publish", tok=writer
        )
        v2 = api_ok(status, headers, data, 201)
        assert v2 == {
            "flow_id": "gaid",
            "version": 2,
            "spec": second_draft,
            "created_at": 1030.0,
        }
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == [v1, v2]

        # A later draft edit leaves both published versions immutable.
        clock.now = 1040.0
        third_doc = make_doc(name="V3", text="three")
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer, payload=third_doc
        )
        latest = api_ok(status, headers, data)
        assert latest["active_version"] == 2
        assert latest["draft"]["name"] == "V3"
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(writer)
        )
        history = api_ok(status, headers, data)
        assert history == [v1, v2]
        assert history[0]["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "one"
        assert history[1]["spec"]["nodes"]["greet"]["blocks"][0]["text"] == "two"

        # Repeated publish while editing drafts is strictly increasing.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/gaid/publish", tok=writer
        )
        v3 = api_ok(status, headers, data, 201)
        assert v3["version"] == 3
        assert v3["spec"] == parse_spec(third_doc)
        assert v3["created_at"] == 1040.0
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(writer)
        )
        assert [item["version"] for item in api_ok(status, headers, data)] == [1, 2, 3]

        # Duplicate create collides with 409 and never overwrites the live flow.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer,
            payload=make_doc(name="Duplicate", text="dup"),
        )
        assert_error(status, headers, data, 409, "already_exists")
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {
            "id": "gaid",
            "name": "V3",
            "draft": parse_spec(third_doc),
            "revision": latest["revision"],
            "issues": [],
            "status": "live",
            "active_version": 3,
            "created_at": 1000.0,
            "updated_at": 1040.0,
            "next_media": [],
            "agent": None,
        }

        # Deterministic list order and bounded pagination, excluding deleted rows.
        for flow_id in ("zeta", "alpha", "mid"):
            status, headers, data = json_request(
                port, "POST", FLOWS_PATH, tok=writer,
                payload=make_doc(flow_id=flow_id, name=flow_id),
            )
            assert api_ok(status, headers, data, 201)["id"] == flow_id
        clock.now = 1050.0

        def list_ids(query=""):
            target = FLOWS_PATH + (("?" + query) if query else "")
            status, headers, data = request(
                port, "GET", target, headers=auth(writer)
            )
            return [item["id"] for item in api_ok(status, headers, data)]

        assert list_ids() == ["alpha", "gaid", "mid", "zeta"]
        assert list_ids("limit=2&offset=1") == ["gaid", "mid"]
        assert list_ids("limit=001&offset=000") == ["alpha"]
        assert list_ids("limit=200&offset=0") == ["alpha", "gaid", "mid", "zeta"]
        assert list_ids(f"offset={MAX_OFFSET}") == []
        assert list_ids("limit=1&offset=10") == []

        # Soft delete returns {deleted:true}, hides the flow and keeps stored history.
        clock.now = 1060.0
        status, headers, data = request(
            port, "DELETE", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {"deleted": True}
        assert list_ids() == ["alpha", "mid", "zeta"]
        for method, target in (
            ("GET", FLOWS_PATH + "/gaid"),
            ("GET", FLOWS_PATH + "/gaid/versions"),
            ("POST", FLOWS_PATH + "/gaid/publish"),
            ("DELETE", FLOWS_PATH + "/gaid"),
        ):
            status, headers, data = json_request(port, method, target, tok=writer)
            assert_error(status, headers, data, 404, "not_found")
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer,
            payload=make_doc(name="Again"),
        )
        assert_error(status, headers, data, 404, "not_found")
        # Deleted IDs are never recycled.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer,
            payload=make_doc(name="Reborn"),
        )
        assert_error(status, headers, data, 409, "already_exists")

        assert len(
            db.q("SELECT * FROM flow_versions WHERE flow_id = ?", ("gaid",))
        ) == 3
        stored = db.q1(
            "SELECT deleted_at, active_version FROM flow_defs WHERE id = ?",
            ("gaid",),
        )
        assert stored is not None
        assert stored["deleted_at"] == 1060.0
        assert stored["active_version"] == 3

        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer,
            payload=make_doc(flow_id="replacement", name="Replacement"),
        )
        assert api_ok(status, headers, data, 201)["id"] == "replacement"
        assert list_ids() == ["alpha", "mid", "replacement", "zeta"]


def test_auth_scopes_methods_and_revoked_tokens(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("write",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True

    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer, payload=make_doc()
        )
        assert api_ok(status, headers, data, 201)["id"] == "gaid"

        operations = (
            ("GET", FLOWS_PATH),
            ("POST", FLOWS_PATH),
            ("GET", FLOWS_PATH + "/gaid"),
            ("PUT", FLOWS_PATH + "/gaid"),
            ("DELETE", FLOWS_PATH + "/gaid"),
            ("GET", FLOWS_PATH + "/gaid/versions"),
            ("POST", FLOWS_PATH + "/gaid/publish"),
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
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

        # Read scope can use every GET route.
        read_routes = (
            ("GET", FLOWS_PATH),
            ("GET", FLOWS_PATH + "/gaid"),
            ("GET", FLOWS_PATH + "/gaid/versions"),
        )
        for method, target in read_routes:
            for tok in (reader, writer, admin):
                status, headers, data = request(
                    port, method, target, headers=auth(tok)
                )
                returned = api_ok(status, headers, data)
                assert returned is not None

        # Read scope cannot mutate, even with malformed JSON: auth rejects first.
        mutation_routes = (
            ("POST", FLOWS_PATH),
            ("PUT", FLOWS_PATH + "/gaid"),
            ("DELETE", FLOWS_PATH + "/gaid"),
            ("POST", FLOWS_PATH + "/gaid/publish"),
        )
        for method, target in mutation_routes:
            status, headers, data = json_request(
                port, method, target, tok=reader, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Write can perform every mutation; admin implies write.
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer,
            payload=make_doc(name="Edited"),
        )
        assert api_ok(status, headers, data)["name"] == "Edited"
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/gaid/publish", tok=writer
        )
        assert api_ok(status, headers, data, 201)["version"] == 1
        status, headers, data = request(
            port, "DELETE", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {"deleted": True}

        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=admin,
            payload=make_doc(flow_id="adminflow", name="Admin"),
        )
        assert api_ok(status, headers, data, 201)["id"] == "adminflow"
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/adminflow", tok=admin,
            payload=make_doc(flow_id="adminflow", name="Admin edited"),
        )
        assert api_ok(status, headers, data)["name"] == "Admin edited"
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/adminflow/publish", tok=admin
        )
        assert api_ok(status, headers, data, 201)["version"] == 1
        status, headers, data = request(
            port, "DELETE", FLOWS_PATH + "/adminflow", headers=auth(admin)
        )
        assert api_ok(status, headers, data) == {"deleted": True}


def test_query_body_and_method_validation(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        for flow_id in ("alpha", "gaid", "zeta"):
            status, headers, data = json_request(
                port, "POST", FLOWS_PATH, tok=writer,
                payload=make_doc(flow_id=flow_id, name=flow_id),
            )
            assert api_ok(status, headers, data, 201)["id"] == flow_id

        # List accepts only bounded ASCII decimal limit/offset.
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
            status, headers, data = request(
                port, "GET", FLOWS_PATH + "?" + query, headers=auth(reader)
            )
            assert_error(status, headers, data, 422, "invalid_flow")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data

        status, headers, data = request(
            port, "GET", FLOWS_PATH + "?limit=2&offset=1", headers=auth(reader)
        )
        assert [item["id"] for item in api_ok(status, headers, data)] == ["gaid", "zeta"]

        # Unknown query parameters are rejected on every non-list route.
        non_list = (
            ("GET", FLOW_PATH.format(flow_id="gaid"), None),
            ("POST", FLOWS_PATH, make_doc(flow_id="newflow")),
            ("PUT", FLOW_PATH.format(flow_id="gaid"), make_doc()),
            ("DELETE", FLOW_PATH.format(flow_id="gaid"), None),
            ("GET", VERSIONS_PATH.format(flow_id="gaid"), None),
            ("POST", PUBLISH_PATH.format(flow_id="gaid"), None),
        )
        for method, target, payload in non_list:
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, method, target + "?foo=1", tok=writer, **extra
            )
            assert_error(status, headers, data, 422, "invalid_flow")
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(reader)
        )
        assert api_ok(status, headers, data) == []
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(reader)
        )
        assert api_ok(status, headers, data)["name"] == "gaid"

        # Delete and publish take no body; any nonempty body is rejected untouched.
        for method, target in (
            ("DELETE", FLOW_PATH.format(flow_id="gaid")),
            ("POST", PUBLISH_PATH.format(flow_id="gaid")),
        ):
            for raw in (b"{}", b'{"x":1}', b"null", b"[]", b" "):
                status, headers, data = json_request(
                    port, method, target, tok=writer, raw=raw
                )
                assert_error(status, headers, data, 422, "invalid_flow")
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(reader)
        )
        flow = api_ok(status, headers, data)
        assert flow["active_version"] is None
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid/versions", headers=auth(reader)
        )
        assert api_ok(status, headers, data) == []

        # Shared transport JSON errors stay 400.
        for method, target in (
            ("POST", FLOWS_PATH),
            ("PUT", FLOW_PATH.format(flow_id="gaid")),
        ):
            status, headers, data = json_request(
                port, method, target, tok=writer, raw=b"{not-json"
            )
            assert_error(status, headers, data, 400, "invalid_json")
            status, headers, data = json_request(
                port, method, target, tok=writer,
                raw=b'{"id":"gaid","id":"other"}',
            )
            assert_error(status, headers, data, 400, "invalid_json")

        # Method sets follow OpenAPI exactly.
        for method, target, allow in (
            ("PUT", FLOWS_PATH, "GET, POST"),
            ("DELETE", FLOWS_PATH, "GET, POST"),
            ("POST", FLOW_PATH.format(flow_id="gaid"), "DELETE, GET, PUT"),
            ("PATCH", FLOW_PATH.format(flow_id="gaid"), "DELETE, GET, PUT"),
            ("POST", VERSIONS_PATH.format(flow_id="gaid"), "GET"),
            ("GET", PUBLISH_PATH.format(flow_id="gaid"), "POST"),
        ):
            status, headers, data = request(
                port, method, target, headers=auth(writer)
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers.get("allow") == allow


def test_validation_errors_map_statuses_and_preserve_pointer_details(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        bad = {
            "schema": 2,
            "id": "bad id",
            "name": "",
            "entry": "missing",
            "triggers": [
                {
                    "id": "c",
                    "type": "comment_keyword",
                    "match": {"cooldown_s": -1},
                }
            ],
            "nodes": {},
        }
        with pytest.raises(ValidationError) as parser_error:
            parse_spec(bad)
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer, payload=bad
        )
        err = assert_error(status, headers, data, 422, "invalid_flow", details=None)
        assert err["details"] == parser_error.value.errors
        assert {item["path"] for item in err["details"]} >= {
            "/schema",
            "/id",
            "/name",
            "/entry",
        }

        # Non-object JSON documents keep the parser's root pointer detail.
        for payload in ([], "text", 1, None, True):
            status, headers, data = json_request(
                port, "POST", FLOWS_PATH, tok=writer, payload=payload
            )
            assert_error(
                status, headers, data, 422, "invalid_flow",
                details=[{"path": "", "message": "a flow document must be a JSON object"}],
            )
        status, headers, data = request(
            port, "GET", FLOWS_PATH, headers=auth(reader)
        )
        assert api_ok(status, headers, data) == []

        # Seed one valid flow for update and lookup checks.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer, payload=make_doc()
        )
        original = api_ok(status, headers, data, 201)

        # PUT accepts only a full FlowSpec whose id equals the route id.
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer,
            payload=make_doc(flow_id="other", name="Rename attempt"),
        )
        assert_error(
            status, headers, data, 422, "invalid_flow",
            details=[{"path": "/id", "message": "must match URL flow id"}],
        )
        missing_id = make_doc(name="No id")
        missing_id.pop("id")
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer, payload=missing_id
        )
        err = assert_error(status, headers, data, 422, "invalid_flow", details=None)
        assert any(item["path"] == "/id" for item in err["details"])

        partial = {"id": "gaid", "name": "Partial"}
        status, headers, data = json_request(
            port, "PUT", FLOWS_PATH + "/gaid", tok=writer, payload=partial
        )
        err = assert_error(status, headers, data, 422, "invalid_flow", details=None)
        assert "/schema" in {item["path"] for item in err["details"]}
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == original
        status, headers, data = request(
            port, "GET", FLOWS_PATH, headers=auth(reader)
        )
        assert [item["id"] for item in api_ok(status, headers, data)] == ["gaid"]

        # Invalid URL ids are 422 everywhere.
        for method, target, payload in (
            ("GET", "/api/v1/flows/bad%20id", None),
            ("DELETE", "/api/v1/flows/bad%20id", None),
            ("GET", "/api/v1/flows/" + "x" * 41, None),
            ("POST", "/api/v1/flows/bad%20id/publish", None),
            ("GET", "/api/v1/flows/bad%20id/versions", None),
        ):
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, method, target, tok=writer, **extra
            )
            assert_error(status, headers, data, 422, "invalid_flow")
        status, headers, data = json_request(
            port, "PUT", "/api/v1/flows/bad%20id", tok=writer,
            payload=make_doc(flow_id="bad id"),
        )
        err = assert_error(status, headers, data, 422, "invalid_flow", details=None)
        assert "/id" in {item["path"] for item in err["details"]}

        # Missing live flows are 404 for every lookup/mutation.
        missing = make_doc(flow_id="missing")
        for method, target, payload in (
            ("GET", FLOWS_PATH + "/missing", None),
            ("PUT", FLOWS_PATH + "/missing", missing),
            ("DELETE", FLOWS_PATH + "/missing", None),
            ("GET", FLOWS_PATH + "/missing/versions", None),
            ("POST", FLOWS_PATH + "/missing/publish", None),
        ):
            extra = {} if payload is None else {"payload": payload}
            status, headers, data = json_request(
                port, method, target, tok=writer, **extra
            )
            assert_error(status, headers, data, 404, "not_found")

        # Duplicate create is 409 and does not overwrite.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH, tok=writer,
            payload=make_doc(name="Duplicate"),
        )
        assert_error(status, headers, data, 409, "already_exists")
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == original

        # Publish then delete over HTTP; a second delete is 404.
        status, headers, data = json_request(
            port, "POST", FLOWS_PATH + "/gaid/publish", tok=writer
        )
        assert api_ok(status, headers, data, 201)["version"] == 1
        status, headers, data = request(
            port, "DELETE", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert api_ok(status, headers, data) == {"deleted": True}
        status, headers, data = request(
            port, "DELETE", FLOWS_PATH + "/gaid", headers=auth(writer)
        )
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = request(
            port, "GET", FLOWS_PATH + "/gaid", headers=auth(reader)
        )
        assert_error(status, headers, data, 404, "not_found")


def test_unfinished_draft_is_saved_but_neither_published_nor_simulated(db):
    writer = token(db, "writer", ("write",))
    doc = make_doc(text="")
    issue = {"path": "/nodes/greet/blocks/0/text", "message": "message text must be a nonblank string"}
    with running(db) as (port, _):
        def send(method, path, payload=_MISSING):
            return json_request(port, method, FLOWS_PATH + path, tok=writer, payload=payload)

        assert api_ok(*send("POST", "", doc), 201)["issues"] == [{**issue, "blocking": True}]
        assert api_ok(*send("PUT", "/gaid", doc))["issues"] == [{**issue, "blocking": True}]
        assert api_ok(*send("GET", ""))[0]["issues"] == [{**issue, "blocking": True}]

        assert_error(*send("POST", "/gaid/publish"), 422, "invalid_flow", details=[issue])
        assert_error(*send("POST", "/gaid/simulate"), 422, "invalid_flow", details=[issue])
        assert_error(*send("POST", "/simulate", {"spec": doc}), 422, "invalid_flow", details=[issue])
        assert api_ok(*send("GET", "/gaid/versions")) == []

        # A broken document is still refused, together with what is merely unfinished.
        broken = make_doc(text="")
        broken["nodes"]["greet"]["surprise"] = 1
        err = assert_error(*send("PUT", "/gaid", broken), 422, "invalid_flow", details=None)
        assert err["details"] == [
            {"path": "/nodes/greet/surprise", "message": "unknown field 'surprise'"}, issue]


def test_stop_needs_write_and_repeats_safely(db):
    reader, writer = token(db, "reader"), token(db, "writer", ("write",))
    with running(db) as (port, clock):
        def send(method, path, tok=writer, **kw):
            return json_request(port, method, FLOWS_PATH + path, tok=tok, **kw)

        api_ok(*send("POST", "", payload=make_doc()), 201)
        api_ok(*send("POST", "/gaid/publish"), 201)
        assert_error(*send("POST", "/gaid/stop", reader), 403, "forbidden")
        assert_error(*send("POST", "/gaid/stop", payload={}), 422, "invalid_flow")
        assert_error(*send("POST", "/nope/stop"), 404, "not_found")
        clock.now += 5
        stopped = api_ok(*send("POST", "/gaid/stop"))
        assert (stopped["status"], stopped["active_version"]) == ("stopped", None)
        clock.now += 5
        assert api_ok(*send("POST", "/gaid/stop")) == stopped == api_ok(*send("GET", "/gaid"))
        assert api_ok(*send("POST", "/gaid/publish"), 201)["version"] == 2
        assert api_ok(*send("GET", ""))[0]["status"] == "live"


def test_if_match_refuses_to_overwrite_a_newer_draft(db):
    writer = token(db, "writer", ("write",))
    with running(db) as (port, _):
        def put(text, *match):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.putrequest("PUT", FLOWS_PATH + "/gaid")
                body = json.dumps(make_doc(text=text)).encode()
                for name, value in (*auth(writer).items(), ("Content-Length", str(len(body))),
                                    *(("If-Match", value) for value in match)):
                    conn.putheader(name, value)
                conn.endheaders(body)
                reply = conn.getresponse()
                return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
            finally:
                conn.close()

        created = api_ok(*json_request(port, "POST", FLOWS_PATH, tok=writer, payload=make_doc()), 201)
        old = created["revision"]
        edited = api_ok(*put("two", old))
        assert edited["revision"] != old
        for stale in (old, f'"{old}"', "", "nonsense"):
            assert_error(*put("three", stale), 409, "conflict")
        assert_error(*put("three", old, edited["revision"]), 422, "invalid_flow")
        assert api_ok(*request(port, "GET", FLOWS_PATH + "/gaid", headers=auth(writer))) == edited
        quoted = api_ok(*put("three", f'"{edited["revision"]}"'))
        assert quoted["draft"]["nodes"]["greet"]["blocks"][0]["text"] == "three"
        for match in ((), ("*",)):
            api_ok(*put("any", *match))


def test_templates_are_listed_built_and_saved(db):
    tok = token(db, scopes=("read", "write"))
    with running(db) as (port, _):
        for lang in ("en", "ru"):
            listed = api_ok(*json_request(port, "GET", f"/api/v1/flow-templates?lang={lang}", tok=tok))
            assert len(listed) == 16 and all(parse_spec(item["spec"]) and item["params"] for item in listed)
        made = api_ok(*json_request(port, "POST", "/api/v1/flow-templates/guide", tok=tok, payload={
            "lang": "ru", "id": "spring", "params": {"word": "весна", "link": "https://shop.test/a"}}))
        assert made["spec"]["id"] == "spring" and "весна" in made["post"]
        assert len(made["spec"]["nodes"]["hello"]["blocks"][0]["variants"]) == 20
        assert api_ok(*json_request(port, "GET", FLOWS_PATH, tok=tok)) == []          # building saves nothing
        api_ok(*json_request(port, "POST", FLOWS_PATH, tok=tok, payload=made["spec"]), 201)


@pytest.mark.parametrize("target,payload,status,code", [
    ("nope", {}, 404, "not_found"), ("guide", {"lang": "de"}, 422, "invalid_flow"), ("guide", {"lang": 1}, 422, "invalid_flow"),
    ("guide", {"extra": 1}, 422, "invalid_flow"), ("guide", [], 422, "invalid_flow"), ("guide", {"params": []}, 422, "invalid_flow"),
    ("guide", {"params": {"link": "http://a.test"}}, 422, "invalid_flow"), ("guide", {"greetings": 99}, 422, "invalid_flow"),
])
def test_bad_template_requests_are_explained(db, target, payload, status, code):
    tok = token(db)
    with running(db) as (port, _):
        assert_error(*json_request(port, "POST", f"/api/v1/flow-templates/{target}", tok=tok, payload=payload), status, code, details=None)
        assert_error(*json_request(port, "GET", "/api/v1/flow-templates?lang=de", tok=tok), 422, "invalid_flow", details=None)


def made_earlier(db, port, writer, flow_id):
    """A published flow under an id that only an earlier version could give it."""
    status, headers, data = json_request(port, "POST", FLOWS_PATH, tok=writer, payload=make_doc(flow_id="gaid"))
    api_ok(status, headers, data, 201)
    api_ok(*request(port, "POST", PUBLISH_PATH.format(flow_id="gaid"), headers=auth(writer)), 201)
    with db.tx() as c:
        c.execute("PRAGMA defer_foreign_keys = ON")         # the version points at the id that changes
        c.execute("UPDATE flow_defs SET id = ?, draft = json_set(draft, '$.id', ?)", (flow_id, flow_id))
        c.execute("UPDATE flow_versions SET flow_id = ?, spec = json_set(spec, '$.id', ?)", (flow_id, flow_id))


@pytest.mark.parametrize("flow_id", sorted(RESERVED_IDS))
def test_a_flow_with_a_reserved_id_is_opened_edited_and_deleted(db, flow_id):
    writer, reader = token(db, "writer", ("write",)), token(db, "reader", ("read",))
    agent = token(db, "helper", ("draft",))
    path = FLOW_PATH.format(flow_id=flow_id)
    with running(db, routes=cli._control_routes()) as (port, _):
        made_earlier(db, port, writer, flow_id)
        for key in (writer, reader, agent):
            assert api_ok(*request(port, "GET", path, headers=auth(key)))["id"] == flow_id
        edited = {**make_doc(flow_id=flow_id, name="Edited"), "variables": {}}      # nothing hidden from agents
        for method, payload in (("PUT", edited), ("DELETE", _MISSING)):
            assert_error(*json_request(port, method, path, tok=reader, payload=payload), 403, "forbidden")
        assert_error(*request(port, "DELETE", path, headers=auth(agent)), 403, "forbidden")
        # an agent has to name the draft it has read, as on any other flow
        assert_error(*json_request(port, "PUT", path, tok=agent, payload=edited), 428, "revision_required")
        saved = api_ok(*json_request(port, "PUT", path, tok=writer, payload=edited))
        assert (saved["id"], saved["name"]) == (flow_id, "Edited")
        status, headers, data = request(
            port, "PUT", path, headers={**auth(agent), "If-Match": saved["revision"]}, body=json.dumps(edited).encode())
        assert api_ok(status, headers, data)["id"] == flow_id
        status, headers, data = request(port, "PATCH", path, headers=auth(writer))
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers["allow"] == "DELETE, GET, POST, PUT"
        assert api_ok(*request(port, "DELETE", path, headers=auth(writer))) == {"deleted": True}
        assert_error(*request(port, "GET", path, headers=auth(writer)), 404, "not_found")
    assert [(row["action"], row["object"]) for row in db.q(
        "SELECT action, object FROM audit WHERE action = 'flow.delete'")] == [("flow.delete", flow_id)]


@pytest.mark.parametrize("flow_id", sorted(RESERVED_IDS))
def test_put_does_not_create_a_flow_with_a_reserved_id(db, flow_id):
    writer = token(db, "writer", ("write",))
    with running(db, routes=cli._control_routes()) as (port, _):
        doc = make_doc(flow_id=flow_id)
        assert_error(*json_request(port, "PUT", FLOW_PATH.format(flow_id=flow_id), tok=writer, payload=doc),
                     404, "not_found")
        assert_error(*json_request(port, "POST", FLOWS_PATH, tok=writer, payload=doc), 422, "invalid_flow",
                     details=[])
    assert db.q("SELECT id FROM flow_defs") == []
