from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import threading

import pytest

from dmtrigger.api import Route, make_server
from dmtrigger.api_token_routes import (
    MAX_TOKEN_ID,
    TOKEN_PATH,
    TOKENS_PATH,
    token_routes,
)
from dmtrigger.api_tokens import create_token, list_tokens, revoke_token
from dmtrigger.store import Store

_MISSING = object()
_RECORD_KEYS = {
    "id",
    "name",
    "scopes",
    "created_at",
    "last_used_at",
    "revoked_at",
    "shared",
    "expires_at",
    "signed_in_from",
    "accounts",
}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_token_routes.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("admin",), now=10.0):
    return create_token(db, name, list(scopes), now=now)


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
        routes=token_routes(),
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


def assert_error(status, headers, data, expected_status, expected_code="invalid_token"):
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


def test_route_table_exposes_exact_token_routes():
    routes = token_routes()
    assert isinstance(routes, tuple)
    assert all(isinstance(route, Route) and callable(route.handler) for route in routes)
    assert [(r.method, r.path, r.scope) for r in routes] == [
        ("GET", "/api/v1/tokens", "admin"),
        ("POST", "/api/v1/tokens", "admin"),
        ("DELETE", "/api/v1/tokens/{token_id}", "admin"),
        ("GET", "/api/v1/me", "read"),
    ]
    assert (TOKENS_PATH, TOKEN_PATH) == (
        "/api/v1/tokens",
        "/api/v1/tokens/{token_id}",
    )


def test_admin_scope_auth_methods_and_revoked_admin(db):
    reader = token(db, "reader", ("read",))
    writer = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    revoked = token(db, "revoked", ("admin",))
    assert revoke_token(db, revoked["record"]["id"], now=50.0) is True
    create_token(db, "victim", ["read"], now=20.0)

    operations = (
        ("GET", TOKENS_PATH),
        ("POST", TOKENS_PATH),
        ("DELETE", TOKENS_PATH + "/2"),
    )
    with running(db) as (port, _):
        # Missing, malformed and revoked credentials are 401 in the JSON envelope.
        for method, target in operations:
            status, headers, data = request(port, method, target)
            assert headers["www-authenticate"] == "Bearer"
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = request(
                port, method, target, headers={"Authorization": "Bearer invalid token"}
            )
            assert_error(status, headers, data, 401, "unauthorized")
            status, headers, data = request(
                port, method, target, headers=auth(revoked)
            )
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

        # Read and write tokens are live but lack admin: 403 before body parsing.
        for tok in (reader, writer):
            for method, target in operations:
                status, headers, data = json_request(
                    port, method, target, tok=tok, raw=b"{not-json"
                )
                assert_error(status, headers, data, 403, "forbidden")

        # Admin token can list and revoke; POST needs a valid body later.
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(admin))
        assert [item["name"] for item in api_ok(status, headers, data)] == [
            "reader",
            "writer",
            "admin",
            "revoked",
            "victim",
        ]

        # Exact method sets: GET/POST on the collection, DELETE on an item.
        for method in ("PUT", "PATCH", "DELETE"):
            status, headers, data = json_request(
                port, method, TOKENS_PATH, tok=admin, payload={}
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers["allow"] == "GET, POST"
        for method in ("GET", "POST", "PUT", "PATCH"):
            status, headers, data = json_request(
                port, method, TOKENS_PATH + "/1", tok=admin, payload={}
            )
            assert_error(status, headers, data, 405, "method_not_allowed")
            assert headers["allow"] == "DELETE"
        for method, target in (
            ("HEAD", TOKENS_PATH),
            ("HEAD", TOKENS_PATH + "/1"),
            ("OPTIONS", TOKENS_PATH + "/1"),
        ):
            status, headers, data = request(port, method, target)
            if method == "OPTIONS":
                assert status == 204
            else:
                assert status == 405
                assert headers["content-type"] == "application/json; charset=utf-8"
                assert headers["allow"] == (
                    "GET, POST" if target == TOKENS_PATH else "DELETE"
                )
                assert data == b""

        # Admin remains able to list after the revoked admin is rejected.
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(admin))
        assert api_ok(status, headers, data)


def test_list_and_post_create_exact_shape_and_no_store(db):
    admin = token(db, "root", ("admin",), now=100.0)
    with running(db) as (port, clock):
        clock.now = 2000.5
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(admin))
        assert api_ok(status, headers, data) == [
            {
                "id": admin["record"]["id"],
                "name": "root",
                "scopes": ["admin"],
                "created_at": 100.0,
                "last_used_at": 2000.5,
                "revoked_at": None,
                "shared": False,
                "expires_at": None,
                "signed_in_from": None,
                "accounts": None,
            }
        ]

        status, headers, data = json_request(
            port,
            "POST",
            TOKENS_PATH,
            tok=admin,
            payload={"name": "  deploy bot  ", "scopes": ["write", "read", "write"]},
        )
        created = api_ok(status, headers, data, expected_status=201)
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert headers["cache-control"] == "no-store"
        assert list(created) == ["token", "record"]
        plaintext = created["token"]
        record = created["record"]
        assert isinstance(plaintext, str) and len(plaintext) >= 43
        assert list(record) == [
            "id",
            "name",
            "scopes",
            "created_at",
            "last_used_at",
            "revoked_at",
            "shared",
            "expires_at",
            "signed_in_from",
            "accounts",
        ]
        assert record == {
            "id": admin["record"]["id"] + 1,
            "name": "deploy bot",
            "scopes": ["read", "write"],
            "created_at": 2000.5,
            "last_used_at": None,
            "revoked_at": None,
            "shared": False,
            "expires_at": None,
            "signed_in_from": None,
            "accounts": None,
        }
        digest = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()
        assert digest not in data.decode("utf-8")
        assert b"token_hash" not in data
        assert plaintext.encode("utf-8") not in json.dumps(record).encode("utf-8")

        # The plaintext is returned only once and never appears in the list.
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(admin))
        listed = api_ok(status, headers, data)
        assert [item["id"] for item in listed] == [
            admin["record"]["id"],
            record["id"],
        ]
        assert listed[1] == record
        raw_list = data.decode("utf-8")
        assert plaintext not in raw_list
        assert digest not in raw_list
        assert "token_hash" not in raw_list
        for item in listed:
            assert set(item) == _RECORD_KEYS
            assert "token" not in item
        assert list_tokens(db)[1] == record

        # A second create with admin token itself records last_used_at on use.
        assert list_tokens(db)[0]["last_used_at"] == 2000.5


def test_fresh_token_authenticates_then_second_admin_revokes_and_replay_fails(db):
    admin_one = token(db, "admin-one", ("admin",), now=10.0)
    admin_two = token(db, "admin-two", ("admin",), now=10.0)

    with running(db) as (port, clock):
        clock.now = 100.0
        status, headers, data = json_request(
            port,
            "POST",
            TOKENS_PATH,
            tok=admin_one,
            payload={"name": "fresh admin", "scopes": ["admin"]},
        )
        created = api_ok(status, headers, data, expected_status=201)
        fresh = {"token": created["token"], "record": created["record"]}
        fresh_id = created["record"]["id"]
        fresh_digest = hashlib.sha256(fresh["token"].encode("utf-8")).hexdigest()

        # The freshly minted token authenticates over real HTTP.
        clock.now = 200.0
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(fresh))
        listed = api_ok(status, headers, data)
        assert [item["id"] for item in listed] == [
            admin_one["record"]["id"],
            admin_two["record"]["id"],
            fresh_id,
        ]
        assert listed[-1]["last_used_at"] == 200.0
        assert fresh["token"] not in data.decode("utf-8")
        assert fresh_digest not in data.decode("utf-8")

        # A second admin revokes the fresh token; no plaintext or hash comes back.
        clock.now = 300.0
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/" + str(fresh_id), tok=admin_two
        )
        assert api_ok(status, headers, data) == {"deleted": True}
        assert fresh["token"] not in data.decode("utf-8")
        assert fresh_digest not in data.decode("utf-8")
        assert b"token_hash" not in data

        # Replay is rejected as revoked, not merely lacking scope.
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(fresh))
        assert headers["www-authenticate"] == "Bearer"
        assert_error(status, headers, data, 401, "unauthorized")
        status, headers, data = request(
            port, "POST", TOKENS_PATH, headers=auth(fresh), body=b"{}"
        )
        assert_error(status, headers, data, 401, "unauthorized")

        # Revocation is idempotent: second call and missing id return false.
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/" + str(fresh_id), tok=admin_two
        )
        assert api_ok(status, headers, data) == {"deleted": False}
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/999999", tok=admin_two
        )
        assert api_ok(status, headers, data) == {"deleted": False}

        # The original admins remain active and the revoked record is retained.
        status, headers, data = request(port, "GET", TOKENS_PATH, headers=auth(admin_one))
        listed = api_ok(status, headers, data)
        revoked_record = listed[-1]
        assert revoked_record["id"] == fresh_id
        assert revoked_record["revoked_at"] == 300.0
        assert revoked_record["last_used_at"] == 200.0
        assert revoked_record["name"] == "fresh admin"
        assert "token" not in revoked_record and "token_hash" not in revoked_record


def test_post_body_validation_and_unknown_query_without_echo(db):
    admin = token(db, "root", ("admin",))
    with running(db) as (port, _):
        invalid_payloads = (
            ({"name": "bot"}, 422, "invalid_token"),
            ({"scopes": ["read"]}, 422, "invalid_token"),
            ({"name": "bot", "scopes": ["read"], "extra": 1}, 422, "invalid_token"),
            ({"name": "bot", "scopes": ["read"], "SECRET_FIELD": "SECRET_VALUE"}, 422, "invalid_token"),
            ({"name": "SECRET_NAME\nNAME", "scopes": ["read"]}, 422, "invalid_token"),
            ({"name": "SECRET_NAME", "scopes": ["read", "SECRET_SCOPE"]}, 422, "invalid_token"),
            ({"name": "bot", "scopes": []}, 422, "invalid_token"),
            ({"name": "bot", "scopes": "read"}, 422, "invalid_token"),
            ({"name": "bot", "scopes": ["delete"]}, 422, "invalid_token"),
            ({"name": "bot", "scopes": [1]}, 422, "invalid_token"),
            ({"name": "   ", "scopes": ["read"]}, 422, "invalid_token"),
            ({"name": 5, "scopes": ["read"]}, 422, "invalid_token"),
            ({"name": "x" * 101, "scopes": ["read"]}, 422, "invalid_token"),
            ({"name": "bot", "scopes": ["read"], "id": 1}, 422, "invalid_token"),
            (["not", "an", "object"], 422, "invalid_token"),
            ("not an object", 422, "invalid_token"),
            (None, 422, "invalid_token"),
        )
        for payload, expected_status, expected_code in invalid_payloads:
            status, headers, data = json_request(
                port, "POST", TOKENS_PATH, tok=admin, payload=payload
            )
            assert_error(status, headers, data, expected_status, expected_code)
            assert "cache-control" not in headers or headers["cache-control"] != "no-store"
            assert b"SECRET_" not in data
            assert b"token_hash" not in data

        # Missing or syntactically invalid JSON bodies keep transport 400 errors.
        for raw in (b"", b"{not-json", b'{"name":"a","name":"b","scopes":["read"]}'):
            status, headers, data = request(
                port,
                "POST",
                TOKENS_PATH,
                headers={**auth(admin), "Content-Type": "application/json"},
                body=raw,
            )
            assert_error(status, headers, data, 400, "invalid_json")

        # Undocumented query keys are 422 on every route and never echoed.
        for method, target, payload in (
            ("GET", TOKENS_PATH, _MISSING),
            ("POST", TOKENS_PATH, {"name": "bot", "scopes": ["read"]}),
            ("DELETE", TOKENS_PATH + "/1", _MISSING),
        ):
            for query in (
                "?x=1",
                "?SECRET_PARAM=SECRET_VALUE",
                "?limit=1",
                "?name=bot",
            ):
                status, headers, data = json_request(
                    port, method, target + query, tok=admin, payload=payload
                )
                assert_error(status, headers, data, 422, "invalid_token")
                assert b"SECRET_" not in data
                assert query.strip("?") not in json_body(data)["error"]["message"]

        # No rejected POST created a token; only the root admin exists.
        assert [item["name"] for item in list_tokens(db)] == ["root"]


def test_delete_token_id_validation_bound_and_idempotency(db):
    admin = token(db, "root", ("admin",))
    created = create_token(db, "victim", ["read"], now=20.0)
    victim_id = created["record"]["id"]

    invalid_paths = (
        "0",
        "00",
        "-1",
        "%2B1",
        "+1",
        "1.0",
        "1.5",
        "1e2",
        "0x1",
        "abc",
        "SECRET_ID",
        "%201",
        "1%20",
        "1%2C000",
        "%D9%A1",
        "%EF%BC%91",
        str(MAX_TOKEN_ID + 1),
        str((1 << 64) - 1),
        str((1 << 64)),
        "9" * 400,
        "0" * 400,
    )
    with running(db) as (port, clock):
        for raw in invalid_paths:
            status, headers, data = request(
                port, "DELETE", TOKENS_PATH + "/" + raw, headers=auth(admin)
            )
            assert_error(status, headers, data, 422, "invalid_token")
            assert raw.encode("ascii", "ignore") not in data
            if len(raw) < 100:
                assert raw.encode("utf-8") not in data
            assert b"SECRET_" not in data

        # The signed 64-bit maximum is accepted and simply misses.
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/" + str(MAX_TOKEN_ID), tok=admin
        )
        assert api_ok(status, headers, data) == {"deleted": False}

        # Leading zeros are accepted bounded ASCII decimal, matching other routes.
        clock.now = 500.0
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/000" + str(victim_id), tok=admin
        )
        assert api_ok(status, headers, data) == {"deleted": True}
        row = list_tokens(db)[-1]
        assert row["id"] == victim_id
        assert row["revoked_at"] == 500.0
        assert row["last_used_at"] is None
        assert "token_hash" not in row and "token" not in row

        # Second revocation and an unknown id both return false and keep rows.
        clock.now = 600.0
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/" + str(victim_id), tok=admin
        )
        assert api_ok(status, headers, data) == {"deleted": False}
        status, headers, data = json_request(
            port, "DELETE", TOKENS_PATH + "/999999", tok=admin
        )
        assert api_ok(status, headers, data) == {"deleted": False}
        assert list_tokens(db)[-1]["revoked_at"] == 500.0

        # Revoked token no longer authenticates over HTTP.
        status, headers, data = request(
            port, "GET", TOKENS_PATH, headers=auth(created)
        )
        assert_error(status, headers, data, 401, "unauthorized")


def test_an_agent_key_asks_who_it_is_and_touches_no_keys(db):
    bot = token(db, "bot", ("draft",))
    with running(db) as (port, clock):
        status, headers, data = request(port, "GET", "/api/v1/me", headers=auth(bot))
        assert api_ok(status, headers, data) == {"name": "bot", "role": "agent"}
        assert list_tokens(db)[0]["last_used_at"] == clock.now
        # Live but not let in: 403, not the 401 of a key that is gone.
        status, headers, data = json_request(port, "POST", TOKENS_PATH, tok=bot, payload={"name": "x", "scopes": ["admin"]})
        assert_error(status, headers, data, 403, "forbidden")
    assert [item["name"] for item in list_tokens(db)] == ["bot"]


def test_an_owner_makes_agent_keys_and_no_mixtures(db):
    owner = token(db)
    with running(db) as (port, _):
        status, headers, data = json_request(
            port, "POST", TOKENS_PATH, tok=owner, payload={"name": "bot", "scopes": ["draft"]})
        assert api_ok(status, headers, data, 201)["record"]["scopes"] == ["draft"]
        status, headers, data = json_request(
            port, "POST", TOKENS_PATH, tok=owner, payload={"name": "x", "scopes": ["draft", "read"]})
        assert_error(status, headers, data, 422)


@pytest.mark.parametrize("flags", [{"agent": 1}, {"log": None}, {"agent": True, "scope": "none"}])
def test_a_route_with_broken_marks_is_not_mounted(db, flags):
    route = {"method": "POST", "path": "/api/v1/accounts/enter", "scope": "read", "handler": lambda req: None, **flags}
    with pytest.raises(ValueError):
        make_server("127.0.0.1", 0, store=db, wake=lambda: None, routes=(Route(**route),))
