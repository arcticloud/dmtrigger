import contextlib
import http.client
import json
import logging
import socket
import threading
import time

import pytest

import dmtrigger.api as api
from dmtrigger.api import (
    APIError,
    MAX_BODY_BYTES,
    Request,
    Response,
    Route,
    json_error,
    json_ok,
    make_server,
)
from dmtrigger.api_tokens import create_token, list_tokens, revoke_token
from dmtrigger.store import Store

class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "transport.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",)):
    return create_token(db, name, list(scopes), now=10.0)


@contextlib.contextmanager
def running(db, *, routes=(), static_dir=None, origins=(), clock=None):
    clock = clock or Clock()
    wakes = []
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: wakes.append(1),
        static_dir=static_dir,
        origins=origins,
        clock=clock,
        routes=routes,
    )
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield srv, srv.server_address[1], clock, wakes
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def request(port, method, target, *, body=None, headers=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


def raw_request(port, payload: bytes, *, timeout=5):
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split(b" ")[1]) if lines and len(lines[0].split(b" ")) > 1 else 0
    headers = {}
    for line in lines[1:]:
        if b":" in line:
            k, v = line.split(b":", 1)
            headers[k.decode("latin-1").lower()] = v.decode("latin-1").strip()
    return status, headers, body


def read_http_response(stream):
    """Read one HTTP/1.1 response (including interim 100) from a socket file."""
    status_line = stream.readline()
    if not status_line:
        raise AssertionError("connection closed before an HTTP response")
    parts = status_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/"):
        raise AssertionError(f"malformed status line: {status_line!r}")
    status = int(parts[1])
    headers = {}
    while True:
        line = stream.readline()
        if not line:
            raise AssertionError("connection closed inside response headers")
        line = line.rstrip(b"\r\n")
        if not line:
            break
        if b":" in line:
            key, value = line.split(b":", 1)
            headers[key.decode("latin-1").lower()] = value.decode("latin-1").strip()
    if status in (204, 304) or 100 <= status < 200:
        body = b""
    else:
        length = int(headers.get("content-length", "0"))
        body = stream.read(length) if length else b""
    return status, headers, body


def headers_first_request(port, method, target, headers, *, timeout=5):
    """Send only request headers and await the final response.

    Used for rejection paths so the server can answer based on declared framing
    without the client eagerly uploading a body or closing with unread bytes.
    """
    lines = [f"{method} {target} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    lines.extend(headers)
    lines.append("Connection: close")
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        stream = sock.makefile("rb")
        try:
            return read_http_response(stream)
        finally:
            stream.close()


def json_body(data: bytes):
    return json.loads(data.decode("utf-8"))


def test_health_is_public_and_returns_boolean(db):
    with running(db) as (_, port, _, _):
        status, headers, body = request(port, "GET", "/health")
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        assert json_body(body) == {"ok": True}

        status, headers, body = request(port, "HEAD", "/health")
        assert status == 200
        assert body == b""
        assert int(headers["content-length"]) > 0

        status, headers, body = request(port, "POST", "/health")
        assert status == 405
        assert headers["allow"] == "GET, HEAD"
        assert json_body(body)["ok"] is False


def test_injected_route_request_fields_and_json(db):
    clock = Clock(1234.5)
    seen = []

    def echo(req: Request) -> Response:
        seen.append(req)
        if req.method == "POST":
            return json_ok({"body": req.json(), "raw": len(req.body)}, status=201)
        req.wake()
        return json_ok(
            {
                "id": req.params["item_id"],
                "query": req.query,
                "hdr": req.headers.get("X-Test"),
                "auth": req.headers.get("authorization") is not None,
                "now": req.now,
            }
        )

    routes = (
        Route("GET", "/api/v1/echo/{item_id}", "read", echo),
        Route("POST", "/api/v1/echo/{item_id}", "write", echo),
    )
    tok = token(db, scopes=("read", "write"))
    with running(db, routes=routes, clock=clock) as (_, port, _, wakes):
        status, headers, body = request(
            port, "GET", "/api/v1/echo/a%20b?x=1&empty=&x=2",
            headers={"Authorization": "Bearer " + tok["token"], "X-Test": "hello"},
        )
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        assert json_body(body) == {
            "ok": True,
            "data": {
                "id": "a b", "query": {"x": "1", "empty": ""},
                "hdr": "hello", "auth": True, "now": 1234.5,
            },
        }
        assert wakes == [1]
        assert seen[0].store is db
        assert seen[0].method == "GET"
        assert seen[0].path == "/api/v1/echo/a b"

        status, _, body = request(
            port, "POST", "/api/v1/echo/x",
            body=b'{"name":"\\u043f\\u0440\\u0438\\u0432\\u0435\\u0442"}',
            headers={"Authorization": "Bearer " + tok["token"], "Content-Type": "application/json"},
        )
        assert status == 201
        assert json_body(body)["data"] == {"body": {"name": "привет"}, "raw": 47}


def test_static_matches_before_dynamic_and_separators_rejected(db):
    calls = []

    def dynamic(req):
        calls.append(("dynamic", req.params))
        return json_ok({"dynamic": req.params["flow_id"]})

    def static(req):
        calls.append(("static", req.params))
        return json_ok({"static": True})

    routes = (
        Route("GET", "/api/v1/flows/{flow_id}", "read", dynamic),
        Route("GET", "/api/v1/flows/simulate", "read", static),
        Route("POST", "/api/v1/flows/simulate", "write", static),
    )
    tok = token(db, scopes=("read", "write"))
    auth = {"Authorization": "Bearer " + tok["token"]}
    with running(db, routes=routes) as (_, port, _, _):
        status, _, body = request(port, "GET", "/api/v1/flows/simulate", headers=auth)
        assert status == 200 and json_body(body)["data"] == {"static": True}

        status, _, body = request(port, "POST", "/api/v1/flows/simulate", headers=auth)
        assert status == 200 and json_body(body)["data"] == {"static": True}

        status, _, body = request(port, "GET", "/api/v1/flows/42", headers=auth)
        assert status == 200 and json_body(body)["data"] == {"dynamic": "42"}

        # Dynamic route still serves the path for another method when static lacks it.
        status, headers, body = request(port, "POST", "/api/v1/flows/42", headers=auth)
        assert status == 405
        assert headers["allow"] == "GET"
        assert json_body(body)["error"]["code"] == "method_not_allowed"

        before = len(calls)
        for bad in ("/api/v1/flows/a%2Fb", "/api/v1/flows/a%5Cb", "/api/v1/flows/%2e%2e"):
            status, _, body = request(port, "GET", bad, headers=auth)
            assert status == 400
            assert json_body(body)["ok"] is False
        assert len(calls) == before

        for unknown in ("/api", "/api/", "/api/v1/unknown"):
            status, headers, body = request(port, "GET", unknown, headers=auth)
            assert status == 404
            assert headers["content-type"].startswith("application/json")
            assert json_body(body)["error"]["code"] == "not_found"


def test_method_not_allowed_returns_json_and_allow(db):
    routes = (Route("GET", "/api/v1/things", "read", lambda req: json_ok([])),)
    with running(db, routes=routes) as (_, port, _, _):
        status, headers, body = request(port, "DELETE", "/api/v1/things")
        assert status == 405
        assert headers["allow"] == "GET"
        assert json_body(body)["ok"] is False


def test_reserved_static_shape_wins_before_method_selection(db):
    calls = []

    def dynamic_get(req):
        calls.append(("dynamic_get", req.params["flow_id"]))
        return json_ok({"method": "dynamic_get", "id": req.params["flow_id"]})

    def dynamic_post(req):
        calls.append(("dynamic_post", req.params["flow_id"]))
        return json_ok({"method": "dynamic_post", "id": req.params["flow_id"]})

    def static_get(req):
        calls.append(("static_get", None))
        return json_ok({"method": "static_get"})

    routes = (
        Route("GET", "/api/v1/flows/{flow_id}", "read", dynamic_get),
        Route("POST", "/api/v1/flows/{flow_id}", "write", dynamic_post),
        Route("GET", "/api/v1/flows/simulate", "read", static_get),
    )
    tok = token(db, scopes=("read", "write"))
    auth = {"Authorization": "Bearer " + tok["token"]}
    with running(db, routes=routes) as (_, port, _, _):
        # The reserved static path wins before method selection: POST must not
        # fall through to the parameterized POST resource.
        status, headers, body = request(port, "POST", "/api/v1/flows/simulate", headers=auth)
        assert status == 405
        assert headers["allow"] == "GET"
        assert json_body(body)["error"]["code"] == "method_not_allowed"
        assert calls == []

        status, _, body = request(port, "GET", "/api/v1/flows/simulate", headers=auth)
        assert status == 200 and json_body(body)["data"] == {"method": "static_get"}

        # Parallel methods on one parameterized shape remain available.
        status, _, body = request(port, "GET", "/api/v1/flows/42", headers=auth)
        assert status == 200
        assert json_body(body)["data"] == {"method": "dynamic_get", "id": "42"}
        status, _, body = request(port, "POST", "/api/v1/flows/42", headers=auth)
        assert status == 200
        assert json_body(body)["data"] == {"method": "dynamic_post", "id": "42"}
        assert calls == [
            ("static_get", None),
            ("dynamic_get", "42"),
            ("dynamic_post", "42"),
        ]

    # Two parallel static methods on the reserved path both resolve statically.
    routes = (
        Route("GET", "/api/v1/flows/{flow_id}", "read", dynamic_get),
        Route("POST", "/api/v1/flows/{flow_id}", "write", dynamic_post),
        Route("GET", "/api/v1/flows/simulate", "read", lambda req: json_ok("static_get")),
        Route("POST", "/api/v1/flows/simulate", "write", lambda req: json_ok("static_post")),
    )
    with running(db, routes=routes) as (_, port, _, _):
        status, _, body = request(port, "GET", "/api/v1/flows/simulate", headers=auth)
        assert status == 200 and json_body(body)["data"] == "static_get"
        status, _, body = request(port, "POST", "/api/v1/flows/simulate", headers=auth)
        assert status == 200 and json_body(body)["data"] == "static_post"
        status, headers, body = request(port, "DELETE", "/api/v1/flows/simulate", headers=auth)
        assert status == 405
        assert headers["allow"] == "GET, POST"
        assert json_body(body)["error"]["code"] == "method_not_allowed"


def test_auth_401_403_scopes_revocation_and_last_used(db):
    calls = []

    def handler(req):
        calls.append(req)
        return json_ok(True)

    routes = (
        Route("GET", "/api/v1/r", "read", handler),
        Route("POST", "/api/v1/w", "write", handler),
        Route("DELETE", "/api/v1/a", "admin", handler),
    )
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    with running(db, routes=routes) as (_, port, _, _):
        for path, method in (("/api/v1/r", "GET"), ("/api/v1/w", "POST"), ("/api/v1/a", "DELETE")):
            for bad_header in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                status, headers, body = request(port, method, path, headers=bad_header)
                assert status == 401
                assert headers.get("www-authenticate") == "Bearer"
                assert json_body(body)["error"]["code"] == "unauthorized"
        assert calls == []

        for path, method in (("/api/v1/w", "POST"), ("/api/v1/a", "DELETE")):
            status, _, body = request(
                port, method, path, headers={"Authorization": "Bearer " + read["token"]}
            )
            assert status == 403
            assert json_body(body)["error"]["code"] == "forbidden"
        assert not any(t["last_used_at"] is not None for t in list_tokens(db))

        status, _, body = request(
            port, "GET", "/api/v1/r", headers={"Authorization": "Bearer " + write["token"]}
        )
        assert status == 200
        status, _, body = request(
            port, "POST", "/api/v1/w", headers={"Authorization": "Bearer " + write["token"]}
        )
        assert status == 200
        for method, path in (("GET", "/api/v1/r"), ("POST", "/api/v1/w"), ("DELETE", "/api/v1/a")):
            status, _, body = request(
                port, method, path, headers={"Authorization": "Bearer " + admin["token"]}
            )
            assert status == 200
        assert len(calls) == 5

        admin_id = admin["record"]["id"]
        assert revoke_token(db, admin_id, now=50.0) is True
        status, _, body = request(
            port, "GET", "/api/v1/r", headers={"Authorization": "Bearer " + admin["token"]}
        )
        assert status == 401
        assert json_body(body)["error"]["code"] == "unauthorized"


def test_cors_exact_configured_origins_and_preflight(db):
    routes = (Route("GET", "/api/v1/r", "read", lambda req: json_ok("ok")),)
    tok = token(db)
    auth = {"Authorization": "Bearer " + tok["token"]}
    with running(db, routes=routes, origins=("https://app.example",)) as (_, port, _, _):
        same = f"http://127.0.0.1:{port}"
        status, headers, _ = request(port, "GET", "/api/v1/r", headers={**auth, "Origin": same})
        assert status == 200
        assert "access-control-allow-origin" not in headers
        assert "Origin" in headers["vary"]

        status, headers, _ = request(
            port, "GET", "/api/v1/r", headers={**auth, "Origin": "https://app.example"}
        )
        assert status == 200 and headers["access-control-allow-origin"] == "https://app.example"

        for bogus in ("https://evil.example", "https://app.example/", "null",
                      "https://APP.example"):
            status, headers, body = request(
                port, "GET", "/api/v1/r", headers={**auth, "Origin": bogus}
            )
            assert status == 200
            assert "access-control-allow-origin" not in headers
            assert json_body(body)["data"] == "ok"

        # CORS headers also travel on 401 responses for an allowed origin only.
        status, headers, _ = request(
            port, "GET", "/api/v1/r", headers={"Origin": "https://app.example"}
        )
        assert status == 401 and headers["access-control-allow-origin"] == "https://app.example"
        status, headers, _ = request(port, "GET", "/api/v1/r", headers={"Origin": same})
        assert status == 401 and "access-control-allow-origin" not in headers

        # Exact configured origin preflight, without credentials.
        status, headers, body = request(
            port, "OPTIONS", "/api/v1/r",
            headers={
                "Origin": "https://app.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
        )
        assert status == 204 and body == b""
        assert headers["access-control-allow-origin"] == "https://app.example"
        assert "POST" in headers["access-control-allow-methods"]
        assert headers["access-control-allow-headers"] == "Authorization, Content-Type"
        assert "Origin" in headers["vary"]

        # Disallowed origins (including same-host) preflight is rejected.
        for origin in ("https://evil.example", same):
            status, headers, body = request(
                port, "OPTIONS", "/api/v1/r",
                headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
            )
            assert status == 403
            assert "access-control-allow-origin" not in headers
            assert json_body(body)["ok"] is False


def test_cors_proxy_headers_and_wildcard_never_expand_access(db):
    routes = (Route("GET", "/api/v1/r", "read", lambda req: json_ok(True)),)
    tok = token(db)
    auth = {"Authorization": "Bearer " + tok["token"]}
    with running(db, routes=routes, origins=("*",)) as (_, port, _, _):
        status, headers, _ = request(
            port, "GET", "/api/v1/r",
            headers={**auth, "Host": "api.example", "X-Forwarded-Proto": "https",
                     "Origin": "https://api.example"},
        )
        assert status == 200
        assert "access-control-allow-origin" not in headers
        status, headers, _ = request(
            port, "GET", "/api/v1/r",
            headers={**auth, "Origin": "https://evil.example"},
        )
        assert status == 200
        assert "access-control-allow-origin" not in headers

    # Spoofed Host/X-Forwarded-Proto neither expands access nor changes the
    # exact configured origin that is emitted.
    with running(db, routes=routes, origins=("https://configured.example",)) as (_, port, _, _):
        status, headers, _ = request(
            port, "GET", "/api/v1/r",
            headers={**auth, "Host": "api.example", "X-Forwarded-Proto": "https",
                     "Origin": "https://api.example"},
        )
        assert status == 200
        assert "access-control-allow-origin" not in headers
        status, headers, _ = request(
            port, "GET", "/api/v1/r",
            headers={**auth, "Host": "evil.example", "X-Forwarded-Proto": "http",
                     "Origin": "https://configured.example"},
        )
        assert status == 200
        assert headers["access-control-allow-origin"] == "https://configured.example"


def test_static_index_spa_fallback_and_containment(db, tmp_path):
    root = tmp_path / "web"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html><body>UI index</body></html>", encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log('ui');", encoding="utf-8")
    (root / "assets" / "style.css").write_text("body{color:#fff}", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-OUTSIDE", encoding="utf-8")

    with running(db, static_dir=root) as (_, port, _, _):
        status, headers, body = request(port, "GET", "/")
        assert status == 200
        assert headers["content-type"].startswith("text/html")
        assert b"UI index" in body

        status, headers, body = request(port, "GET", "/index.html")
        assert status == 200 and b"UI index" in body

        status, headers, body = request(port, "GET", "/assets/app.js")
        assert status == 200
        assert "javascript" in headers["content-type"]
        assert body == b"console.log('ui');"

        status, headers, body = request(port, "GET", "/assets/style.css")
        assert status == 200 and headers["content-type"].startswith("text/css")

        for spa_path in ("/dashboard", "/dashboard/", "/flows/42/edit"):
            status, headers, body = request(port, "GET", spa_path)
            assert status == 200
            assert headers["content-type"].startswith("text/html")
            assert b"UI index" in body

        status, headers, body = request(port, "GET", "/missing.js")
        assert status == 404
        assert headers["content-type"].startswith("application/json")
        assert b"UI index" not in body

        status, headers, body = request(port, "GET", "/api/v1/unknown")
        assert status == 404
        assert headers["content-type"].startswith("application/json")
        assert b"UI index" not in body

        status, headers, body = request(port, "HEAD", "/assets/app.js")
        assert status == 200 and body == b""
        assert int(headers["content-length"]) == len(b"console.log('ui');")

        for bad in (
            "/../secret.txt",
            "/%2e%2e/secret.txt",
            "/%2e%2e%2fsecret.txt",
            "/assets/..%2F..%2Fsecret.txt",
            "/assets/%2e%2e/%2e%2e/secret.txt",
            "/..%5csecret.txt",
        ):
            status, headers, body = request(port, "GET", bad)
            assert status in (400, 404)
            assert b"TOP-SECRET-OUTSIDE" not in body
            assert b"UI index" not in body

        # Even a doubled slash API path never falls back to the SPA.
        status, headers, body = raw_request(
            port,
            (f"GET //api/v1/unknown HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             "Connection: close\r\n\r\n").encode(),
        )
        assert status == 404
        assert b"UI index" not in body and b'"not_found"' in body

    # Read-only UI artifacts are served only when a static root is configured.
    with running(db) as (_, port, _, _):
        status, headers, body = request(port, "GET", "/")
        assert status == 404
        assert json_body(body)["error"]["code"] == "not_found"


def test_api_error_envelopes_and_safe_failures(db):
    def validation(req):
        raise APIError(422, "validation_error", "Invalid input",
                       details=[{"path": "/name", "message": "required"}])

    def boom(req):
        raise RuntimeError("secret internal detail should not leak")

    def bad_return(req):
        return {"ok": True}

    def parse_json(req):
        return json_ok(req.json())

    def direct_json(req):
        return json_ok(json.loads(req.body.decode("utf-8")))

    routes = (
        Route("GET", "/api/v1/validation", "read", validation),
        Route("GET", "/api/v1/boom", "read", boom),
        Route("GET", "/api/v1/bad-return", "read", bad_return),
        Route("POST", "/api/v1/parse", "write", parse_json),
        Route("POST", "/api/v1/direct", "write", direct_json),
    )
    tok = token(db, scopes=("read", "write"))
    auth = {"Authorization": "Bearer " + tok["token"]}
    with running(db, routes=routes) as (_, port, _, _):
        status, headers, body = request(port, "GET", "/api/v1/validation", headers=auth)
        assert status == 422
        assert headers["content-type"].startswith("application/json")
        assert json_body(body) == {
            "ok": False,
            "error": {
                "code": "validation_error",
                "message": "Invalid input",
                "details": [{"path": "/name", "message": "required"}],
            },
        }

        status, headers, body = request(port, "GET", "/api/v1/boom", headers=auth)
        assert status == 500
        assert json_body(body) == {
            "ok": False,
            "error": {
                "code": "internal_error",
                "message": "Internal server error",
                "details": [],
            },
        }
        assert b"secret internal detail" not in body

        status, _, body = request(port, "GET", "/api/v1/bad-return", headers=auth)
        assert status == 500 and json_body(body)["ok"] is False

        for path in ("/api/v1/parse", "/api/v1/direct"):
            for bad in (b"{not json", b"", b"\xff\xfe"):
                status, headers, body = request(port, "POST", path, body=bad, headers=auth)
                assert status == 400
                assert headers["content-type"].startswith("application/json")
                assert json_body(body)["error"]["code"] == "invalid_json"
                assert b"<html" not in body.lower()


def test_json_duplicate_nonfinite_and_deep_rejected(db):
    def parse_json(req):
        return json_ok(req.json())

    def direct_json(req):
        return json_ok(json.loads(req.body.decode("utf-8")))

    routes = (
        Route("POST", "/api/v1/parse", "write", parse_json),
        Route("POST", "/api/v1/direct", "write", direct_json),
    )
    tok = token(db, scopes=("write",))
    auth = {"Authorization": "Bearer " + tok["token"]}
    deep = b"[" * 10000 + b"0" + b"]" * 10000
    deep_object = b'{"a":' * 10000 + b"1" + b"}" * 10000
    bad_json = (
        b'{"a":1,"a":2}',
        b'{"outer":{"x":1,"x":2}}',
        b'[{"k":1,"k":2}]',
        b'{"a":1,"\\u0061":2}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":-Infinity}',
        b'{"a":1e400}',
        b'{"a":[-1e999]}',
        b'{"a":1} trailing',
        deep,
        deep_object,
        b"[" * 2500 + b"0" + b"]" * 2500,
    )
    with running(db, routes=routes) as (_, port, _, _):
        for bad in bad_json:
            status, headers, body = request(
                port, "POST", "/api/v1/parse", body=bad, headers=auth
            )
            assert status == 400, bad[:60]
            assert headers["content-type"].startswith("application/json")
            assert json_body(body)["error"]["code"] == "invalid_json"

        for bad in (deep, deep_object, b'{"a":'):
            status, headers, body = request(
                port, "POST", "/api/v1/direct", body=bad, headers=auth
            )
            assert status == 400, bad[:60]
            assert headers["content-type"].startswith("application/json")
            assert json_body(body)["error"]["code"] == "invalid_json"

        good = b'{"a":1.5,"b":-2e3,"c":"ok","d":[1,2],"e":null,"f":true}'
        status, _, body = request(port, "POST", "/api/v1/parse", body=good, headers=auth)
        assert status == 200
        assert json_body(body)["data"] == {
            "a": 1.5, "b": -2000.0, "c": "ok", "d": [1, 2], "e": None, "f": True
        }


def test_request_payload_query_and_auth_are_not_logged(db, caplog, capfd):
    def parse_json(req):
        return json_ok(req.json())

    routes = (Route("POST", "/api/v1/parse", "write", parse_json),)
    tok = token(db, scopes=("write",))
    sentinel = "SENTINEL-SECRET-PAYLOAD"
    good_auth = {"Authorization": "Bearer " + tok["token"]}
    bad_bodies = (
        ('{"secret":"' + sentinel + '",}').encode(),
        ('{"secret":"' + sentinel + '","secret":"again"}').encode(),
        ('{"secret":NaN,"x":"' + sentinel + '"}').encode(),
        (b"[" * 10000) + sentinel.encode() + (b"]" * 10000),
    )
    with caplog.at_level(logging.DEBUG):
        with running(db, routes=routes) as (_, port, _, _):
            for bad in bad_bodies:
                status, _, body = request(
                    port, "POST", "/api/v1/parse?q=" + sentinel, body=bad, headers=good_auth
                )
                assert status == 400
                assert sentinel.encode() not in body
            # Invalid bearer token and query must not appear in logs either.
            status, _, body = request(
                port, "POST", "/api/v1/parse?q=" + sentinel,
                body=('{"secret":"' + sentinel + '"}').encode(),
                headers={"Authorization": "Bearer " + sentinel},
            )
            assert status == 401
            # Valid request carrying the sentinel in body and query is not logged.
            status, _, body = request(
                port, "POST", "/api/v1/parse?q=" + sentinel,
                body=('{"secret":"' + sentinel + '"}').encode(),
                headers=good_auth,
            )
            assert status == 200
    captured = capfd.readouterr()
    assert sentinel not in caplog.text
    assert sentinel not in captured.out
    assert sentinel not in captured.err



def test_body_cap_ambiguous_length_and_chunked_rejected(db):
    calls = []

    def echo(req):
        calls.append(len(req.body))
        return json_ok({"len": len(req.body)})

    routes = (Route("POST", "/api/v1/echo", "write", echo),)
    tok = token(db, scopes=("write",))
    auth_line = "Authorization: Bearer " + tok["token"]
    with running(db, routes=routes) as (_, port, _, _):
        auth = {"Authorization": "Bearer " + tok["token"]}

        # Keep a real 1 MiB upload working end-to-end.
        ok_body = b"x" * MAX_BODY_BYTES
        status, _, body = request(port, "POST", "/api/v1/echo", body=ok_body, headers=auth)
        assert status == 200 and json_body(body)["data"] == {"len": MAX_BODY_BYTES}

        # Oversized declared bodies are rejected from headers alone; the client
        # never uploads (or closes with unread) an oversized body.
        status, _, body = headers_first_request(
            port, "POST", "/api/v1/echo",
            [auth_line, f"Content-Length: {MAX_BODY_BYTES + 1}"],
        )
        assert status == 413
        assert json_body(body)["error"]["code"] == "payload_too_large"
        assert calls == [MAX_BODY_BYTES]

        # Rejected before auth/handler as well.
        status, _, body = headers_first_request(
            port, "POST", "/api/v1/echo",
            [f"Content-Length: {MAX_BODY_BYTES + 1}"],
        )
        assert status == 413 and json_body(body)["ok"] is False

        rejected_headers = (
            [
                "Content-Length: 5",
                "Content-Length: 5",
            ],
            [
                "Content-Length: 5",
                "Content-Length: 6",
            ],
            ["Content-Length: 5, 5"],
            ["Content-Length: +5"],
            ["Content-Length: abc"],
            ["Content-Length:"],
            ["Transfer-Encoding: chunked"],
            ["Transfer-Encoding: chunked", "Content-Length: 5"],
            ["Transfer-Encoding: gzip"],
        )
        for header_lines in rejected_headers:
            status, headers, body = headers_first_request(
                port, "POST", "/api/v1/echo", [auth_line, *header_lines]
            )
            assert status == 400, header_lines
            assert headers["content-type"].startswith("application/json")
            assert json_body(body)["ok"] is False
        assert calls == [MAX_BODY_BYTES]


def test_malformed_long_content_length_is_bounded(db):
    calls = []
    routes = (Route("POST", "/api/v1/echo", "write",
                    lambda req: calls.append(len(req.body)) or json_ok(len(req.body))),)
    tok = token(db, scopes=("write",))
    auth_line = "Authorization: Bearer " + tok["token"]
    with running(db, routes=routes) as (_, port, _, _):
        started = time.monotonic()
        for value in ("9" * 5000, "1" + "0" * 5000, "999999999999999999999999"):
            status, headers, body = headers_first_request(
                port, "POST", "/api/v1/echo", [auth_line, f"Content-Length: {value}"]
            )
            assert status == 413
            assert headers["content-type"].startswith("application/json")
            assert json_body(body)["error"]["code"] == "payload_too_large"
        assert time.monotonic() - started < 3.0

        status, _, body = raw_request(
            port,
            (f"POST /api/v1/echo HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             f"{auth_line}\r\nContent-Length: {'9' * 5000}\r\n"
             "Connection: close\r\n\r\n").encode(),
        )
        assert status == 413 and json_body(body)["ok"] is False

        # Non-digit long garbage is a malformed length (400), never a 500.
        status, _, body = headers_first_request(
            port, "POST", "/api/v1/echo",
            [auth_line, "Content-Length: " + "x" * 5000],
        )
        assert status == 400 and json_body(body)["ok"] is False
        assert calls == []

        # Leading zeros do not defeat the cap or change the effective length.
        status, _, body = raw_request(
            port,
            (f"POST /api/v1/echo HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             f"{auth_line}\r\nContent-Length: {'0' * 5000}5\r\n"
             "Connection: close\r\n\r\nhello").encode(),
        )
        assert status == 200 and json_body(body)["data"] == 5
        assert calls == [5]


def test_expect_100_continue_validates_framing_first(db):
    calls = []

    def echo(req):
        calls.append(req.json())
        return json_ok(req.json())

    routes = (Route("POST", "/api/v1/echo", "write", echo),)
    tok = token(db, scopes=("write",))
    auth_line = "Authorization: Bearer " + tok["token"]
    with running(db, routes=routes) as (_, port, _, _):
        bad_headers = (
            (413, [f"Content-Length: {MAX_BODY_BYTES + 1}"], "payload_too_large"),
            (413, [f"Content-Length: {'9' * 5000}"], "payload_too_large"),
            (400, ["Transfer-Encoding: chunked"], "invalid_request"),
            (400, ["Transfer-Encoding: chunked", "Content-Length: 5"], "invalid_request"),
            (400, ["Content-Length: 5", "Content-Length: 5"], "invalid_request"),
            (400, ["Content-Length: +5"], "invalid_request"),
            (400, ["Content-Length: abc"], "invalid_request"),
        )
        for expected_status, framing, code in bad_headers:
            status, headers, body = headers_first_request(
                port, "POST", "/api/v1/echo",
                [auth_line, "Expect: 100-continue", *framing],
            )
            assert status == expected_status, framing
            assert json_body(body)["error"]["code"] == code
        assert calls == []

        # Valid framing gets 100 Continue, then the body is read and handled.
        payload = b'{"hello":"world"}'
        lines = [
            "POST /api/v1/echo HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            auth_line,
            "Expect: 100-continue",
            f"Content-Length: {len(payload)}",
            "Content-Type: application/json",
        ]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            stream = sock.makefile("rb")
            try:
                interim = read_http_response(stream)
                assert interim[0] == 100
                assert interim[2] == b""
                sock.sendall(payload)
                final = read_http_response(stream)
                assert final[0] == 200
                assert json_body(final[2])["data"] == {"hello": "world"}
            finally:
                stream.close()
        assert calls == [{"hello": "world"}]

        # Expect with an oversized declared body and no credentials is still
        # rejected from headers without uploading or waiting for auth.
        status, _, body = headers_first_request(
            port, "POST", "/api/v1/echo",
            ["Expect: 100-continue", f"Content-Length: {MAX_BODY_BYTES + 1}"],
        )
        assert status == 413
        assert json_body(body)["error"]["code"] == "payload_too_large"

        # Plain oversized headers (without Expect) return 413 without waiting.
        status, _, body = headers_first_request(
            port, "POST", "/api/v1/echo",
            ["Expect: something-else", f"Content-Length: {MAX_BODY_BYTES + 1}"],
        )
        assert status == 413 and json_body(body)["ok"] is False
        assert calls == [{"hello": "world"}]


def test_body_read_deadline_returns_408(db, monkeypatch):
    monkeypatch.setattr(api, "BODY_READ_TIMEOUT", 0.25)
    routes = (Route("POST", "/api/v1/echo", "write", lambda req: json_ok(req.json())),)
    tok = token(db, scopes=("write",))
    with running(db, routes=routes) as (_, port, _, _):
        started = time.monotonic()
        status, _, body = raw_request(
            port,
            (f"POST /api/v1/echo HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             f"Authorization: Bearer {tok['token']}\r\nContent-Length: 100\r\n"
             "Connection: close\r\n\r\n" + '{"a":').encode(),
            timeout=3,
        )
        elapsed = time.monotonic() - started
        assert status == 408
        assert json_body(body)["error"]["code"] == "request_timeout"
        assert elapsed < 2.0


def test_invalid_query_and_route_configuration(db):
    routes = (Route("GET", "/api/v1/q", "read", lambda req: json_ok(req.query)),)
    tok = token(db)
    with running(db, routes=routes) as (_, port, _, _):
        query = "&".join(f"k{i}=v" for i in range(api.MAX_QUERY_FIELDS + 1))
        status, _, body = request(
            port, "GET", "/api/v1/q?" + query,
            headers={"Authorization": "Bearer " + tok["token"]},
        )
        assert status == 400
        assert json_body(body)["error"]["code"] == "invalid_query"

    with pytest.raises(ValueError):
        make_server("127.0.0.1", 0, store=db, wake=lambda: None,
                    routes=(Route("GET", "/api/v1/x", "root", lambda req: json_ok(1)),))
    with pytest.raises(ValueError):
        make_server("127.0.0.1", 0, store=db, wake=lambda: None,
                    routes=(Route("GET", "no-slash", "read", lambda req: json_ok(1)),))
    with pytest.raises(ValueError):
        make_server("127.0.0.1", 0, store=db, wake=lambda: None,
                    routes=(Route("GET", "/api/v1/x", "read", "not-callable"),))
    with pytest.raises(ValueError):
        make_server("127.0.0.1", 0, store=db, wake=lambda: None,
                    routes=(Route("TRACE", "/api/v1/x", "read", lambda req: json_ok(1)),))


def test_routes_can_be_mounted_outside_api_prefix(db):
    routes = (Route("GET", "/ping/{name}", "read", lambda req: json_ok(req.params["name"])),)
    tok = token(db)
    with running(db, routes=routes) as (_, port, _, _):
        status, _, body = request(
            port, "GET", "/ping/ann",
            headers={"Authorization": "Bearer " + tok["token"]},
        )
        assert status == 200 and json_body(body) == {"ok": True, "data": "ann"}


def test_helpers_never_expose_internal_error_or_invalid_headers(db):
    ok = json_ok({"a": 1})
    err = json_error(422, "bad", "Bad input", [{"path": "/a", "message": "x"}],
                     {"X-Trace": "t1"})
    assert ok.status == 200 and json_body(ok.body) == {"ok": True, "data": {"a": 1}}
    assert err.status == 422
    assert err.headers == {"X-Trace": "t1"}
    assert json_body(err.body)["error"]["details"] == [{"path": "/a", "message": "x"}]

    def injected(req):
        return Response(200, b"{}", "application/json", {"X-Ok": "yes", "X-Bad": "a\r\nb"})

    routes = (Route("GET", "/api/v1/h", "read", injected),)
    tok = token(db)
    with running(db, routes=routes) as (_, port, _, _):
        status, headers, _ = request(
            port, "GET", "/api/v1/h", headers={"Authorization": "Bearer " + tok["token"]}
        )
        assert status == 200
        assert headers["x-ok"] == "yes"
        assert "x-bad" not in headers


def test_silent_connections_do_not_stop_the_api(db):
    tok = token(db)
    routes = (Route("GET", "/api/v1/me", "read", lambda req: json_ok({})),)
    with running(db, routes=routes) as (_, port, _, _):
        idle = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(64)]
        try:
            time.sleep(0.3)
            for _ in range(3):
                status, _, _ = request(port, "GET", "/api/v1/me", headers={"Authorization": "Bearer " + tok["token"]})
                assert status == 200
        finally:
            for sock in idle:
                sock.close()


def test_a_burst_of_real_requests_is_answered(db):
    tok = token(db)
    routes = (Route("GET", "/api/v1/me", "read", lambda req: json_ok({})),)
    with running(db, routes=routes) as (_, port, _, _):
        answers = []
        ask = lambda: answers.append(  # noqa: E731
            request(port, "GET", "/api/v1/me", headers={"Authorization": "Bearer " + tok["token"]}, timeout=20)[0])
        people = [threading.Thread(target=ask) for _ in range(50)]
        for person in people:
            person.start()
        for person in people:
            person.join()
        assert answers == [200] * 50


@pytest.mark.parametrize("path", ["/api/v1/echo", "/api/v1/accounts/enter", "/api/v1/nowhere"])
def test_bodies_of_strangers_do_not_stop_the_api(db, path):
    tok = token(db)
    routes = (Route("GET", "/api/v1/me", "read", lambda req: json_ok({})),
              Route("POST", "/api/v1/echo", "write", lambda req: json_ok({})),
              Route("POST", "/api/v1/accounts/enter", api.NO_KEY, lambda req: json_ok(req.json())))
    with running(db, routes=routes) as (_, port, _, _):
        held = []
        try:
            for _ in range(64):
                sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                sock.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\n".encode())
                held.append(sock)
            time.sleep(0.3)
            status, _, _ = request(port, "GET", "/api/v1/me", headers={"Authorization": "Bearer " + tok["token"]})
            assert status == 200
            status, _, body = request(port, "POST", "/api/v1/accounts/enter", body=b'{"a":1}')
            assert status == 200 and json_body(body)["data"] == {"a": 1}
        finally:
            for sock in held:
                sock.close()


def test_the_key_is_checked_before_the_body_arrives(db):
    calls = []
    routes = (Route("POST", "/api/v1/echo", "write", lambda req: calls.append(1) or json_ok({})),)
    reader = token(db)["token"]
    with running(db, routes=routes) as (_, port, _, _):
        for lines, expected in (([], 401), (["Authorization: Bearer " + reader], 403)):
            started = time.monotonic()
            status, _, _ = headers_first_request(port, "POST", "/api/v1/echo", [*lines, "Content-Length: 1000"])
            assert status == expected and time.monotonic() - started < 2
        # A refused upload still gets its answer instead of a reset connection.
        for _ in range(5):
            assert request(port, "POST", "/api/v1/echo", body=b"x" * MAX_BODY_BYTES)[0] == 401
    assert calls == []


def test_a_key_revoked_while_the_body_arrives_does_nothing(db):
    calls = []
    routes = (Route("POST", "/api/v1/echo", "write", lambda req: calls.append(1) or json_ok({})),)
    made = token(db, scopes=("write",))
    with running(db, routes=routes) as (_, port, _, _):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall((f"POST /api/v1/echo HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {made['token']}\r\n"
                          "Content-Length: 2\r\n\r\n").encode())
            time.sleep(0.3)
            revoke_token(db, made["record"]["id"], now=1000.0)
            sock.sendall(b"{}")
            assert sock.recv(100).split()[1] == b"401"
    assert calls == []


def test_the_panel_does_not_name_its_software(db):
    with running(db) as (_, port, _, _):
        for method, expected in (("PUT", 405), ("BREW", 501), ("GET", 404)):
            status, headers, body = request(port, method, "/x")
            assert status == expected and headers["server"] == "dmtrigger"
            if method != "GET":
                assert body == b"" and headers["content-type"] == "text/plain"
            assert b"ig" b"dm" not in body and "ig" "dm" not in str(headers) and b"Error response" not in body
