import contextlib
import http.client
import json
import socket
import threading
import time

import pytest

from dmtrigger.api import APIError, Request, Route, json_ok, make_server
from dmtrigger.api_events import (
    DEFAULT_MAX_LIFETIME,
    HEARTBEAT_FRAME,
    MAX_PAGE_SIZE,
    MAX_STREAMS,
    SSE_CONTENT_TYPE,
    STREAM_PATH,
    event_routes,
    events_stream_route,
)
from dmtrigger.api_tokens import create_session, create_token, revoke_token
from dmtrigger.store import Store
from test_worker_manual_reply import queue_reply


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "events.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",)):
    return create_token(db, name, list(scopes), now=10.0)["token"]


def auth_headers(tok):
    return {"Authorization": "Bearer " + tok}


def insert_event(
    db,
    *,
    event_id=None,
    at=100.0,
    type_="comment",
    contact_id="contact-1",
    flow_id="flow-1",
    node_id="node-1",
    button_id="button-1",
    meta=None,
    event_key=None,
):
    meta_json = json.dumps(meta if meta is not None else {"secret": "RAW-META-SECRET"})
    key = event_key if event_key is not None else f"RAW-EVENT-KEY-{event_id}-{at}"
    with db.tx() as c:
        if event_id is None:
            cur = c.execute(
                "INSERT INTO events (event_key, at, type, contact_id, flow_id, node_id, button_id, meta) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, at, type_, contact_id, flow_id, node_id, button_id, meta_json),
            )
            return int(cur.lastrowid)
        c.execute(
            "INSERT INTO events (id, event_key, at, type, contact_id, flow_id, node_id, button_id, meta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (event_id, key, at, type_, contact_id, flow_id, node_id, button_id, meta_json),
        )
        return event_id


@contextlib.contextmanager
def running(db, *, routes=(), origins=()):
    clock = Clock()
    wakes = []
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: wakes.append(1),
        origins=origins,
        clock=clock,
        routes=routes,
    )
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield srv, srv.server_address[1], clock, wakes
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def http_request(port, method, target, *, headers=None, body=None, timeout=5):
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


def raw_request(port, header_lines, *, timeout=3):
    lines = [
        f"GET {STREAM_PATH} HTTP/1.1",
        f"Host: 127.0.0.1:{port}",
        *header_lines,
        "Connection: close",
    ]
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        stream = sock.makefile("rb")
        try:
            status_line = stream.readline()
            if not status_line:
                raise AssertionError("connection closed before response")
            parts = status_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
            status = int(parts[1])
            headers = {}
            while True:
                line = stream.readline()
                if not line:
                    raise AssertionError("connection closed inside headers")
                line = line.rstrip(b"\r\n")
                if not line:
                    break
                if b":" in line:
                    key, value = line.split(b":", 1)
                    headers[key.decode("latin-1").lower()] = value.decode("latin-1").strip()
            length = int(headers.get("content-length", "0"))
            body = stream.read(length) if length else b""
            return status, headers, body
        finally:
            stream.close()


class SSEClient:
    def __init__(
        self,
        port,
        token_value=None,
        *,
        header_lines=(),
        host_line=None,
        timeout=3,
        query="",
    ):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.sock.settimeout(timeout)
        lines = [
            f"GET {STREAM_PATH}{query} HTTP/1.1",
            host_line or f"Host: 127.0.0.1:{port}",
            "Connection: close",
        ]
        if token_value is not None:
            lines.append("Authorization: Bearer " + token_value)
        lines.extend(header_lines)
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        self.stream = self.sock.makefile("rb")
        self.status, self.headers = self._read_headers()
        length = self.headers.get("content-length")
        self.body = self.stream.read(int(length)) if length is not None else b""

    def _read_headers(self):
        status_line = self.stream.readline()
        if not status_line:
            raise AssertionError("connection closed before response")
        parts = status_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/"):
            raise AssertionError(f"malformed status line: {status_line!r}")
        status = int(parts[1])
        headers = {}
        while True:
            line = self.stream.readline()
            if not line:
                raise AssertionError("connection closed inside headers")
            line = line.rstrip(b"\r\n")
            if not line:
                break
            if b":" in line:
                key, value = line.split(b":", 1)
                headers[key.decode("latin-1").lower()] = value.decode("latin-1").strip()
        return status, headers

    def read_frame(self):
        lines = []
        while True:
            line = self.stream.readline()
            if not line:
                return None if not lines else lines
            stripped = line.rstrip(b"\r\n")
            if stripped == b"":
                if not lines:
                    continue
                return [item.decode("utf-8") for item in lines]
            lines.append(stripped)

    def close(self):
        try:
            self.stream.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def parse_frame(lines):
    event = None
    event_id = None
    data_lines = []
    comments = []
    for line in lines:
        if line.startswith(":"):
            comments.append(line)
            continue
        field, sep, value = line.partition(":")
        assert sep, f"invalid SSE line: {line!r}"
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "id":
            assert event_id is None, f"multiple id fields: {lines!r}"
            event_id = value
        elif field == "data":
            data_lines.append(value)
        else:
            raise AssertionError(f"unexpected SSE field: {field!r}")
    data = None
    if data_lines:
        assert len(data_lines) == 1, f"event must have one JSON data line: {lines!r}"
        data = json.loads(data_lines[0])
    return {
        "event": event,
        "id": event_id,
        "data": data,
        "data_lines": data_lines,
        "comments": comments,
        "lines": lines,
    }


def read_event(client, timeout=3.0):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("timed out waiting for SSE event")
        client.sock.settimeout(remaining)
        frame = client.read_frame()
        if frame is None:
            raise EOFError("stream closed before event")
        parsed = parse_frame(frame)
        if parsed["comments"] and not parsed["data_lines"]:
            continue
        return parsed


def read_event_count(client, count, timeout=5.0):
    events = []
    deadline = time.monotonic() + timeout
    while len(events) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"timed out after {len(events)} of {count} events")
        events.append(read_event(client, timeout=remaining))
    return events


def read_frames_until_eof(client, timeout=3.0):
    frames = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("timed out waiting for stream close")
        client.sock.settimeout(remaining)
        frame = client.read_frame()
        if frame is None:
            return frames
        frames.append(parse_frame(frame))


def open_stream(port, token_value, *, header_lines=(), query=""):
    return SSEClient(port, token_value, header_lines=header_lines, query=query)


def wait_stream_available(port, token_value, *, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        client = SSEClient(port, token_value, timeout=1)
        try:
            if client.status == 200:
                return True
            assert client.status == 503
            assert json_body(client.body)["error"]["code"] == "service_unavailable"
        finally:
            client.close()
        time.sleep(0.05)
    return False


def test_sse_auth_headers_and_exact_origin_cors(db):
    tok = token(db, "read-token", ("read",))
    revoked_record = create_token(db, "revoked-token", ["read"], now=10.0)
    revoke_token(db, revoked_record["record"]["id"], now=20.0)
    revoked = revoked_record["token"]
    routes = (
        events_stream_route(
            idle_wait=0.02, heartbeat_interval=0.05, max_lifetime=0.25
        ),
    )
    with running(db, routes=routes, origins=("https://app.example",)) as (_, port, _, _):
        for headers in ({}, auth_headers("not-a-valid-token"), auth_headers(revoked)):
            status, response_headers, body = http_request(
                port, "GET", STREAM_PATH, headers=headers
            )
            assert status == 401
            assert response_headers["content-type"].startswith("application/json")
            assert response_headers.get("cache-control") != "no-store"
            payload = json_body(body)
            assert payload["ok"] is False
            assert payload["error"]["code"] == "unauthorized"

        # A token in the URL never authenticates.
        status, _, body = http_request(
            port, "GET", f"{STREAM_PATH}?access_token={tok}"
        )
        assert status == 401
        assert json_body(body)["error"]["code"] == "unauthorized"

        with SSEClient(
            port,
            tok,
            header_lines=["Origin: https://app.example"],
        ) as client:
            assert client.status == 200
            assert client.headers["content-type"] == SSE_CONTENT_TYPE
            assert client.headers["cache-control"] == "no-store"
            assert client.headers["x-accel-buffering"] == "no"
            assert client.headers["x-content-type-options"] == "nosniff"
            assert client.headers["connection"] == "close"
            assert client.headers["access-control-allow-origin"] == "https://app.example"
            assert "Origin" in client.headers.get("vary", "")
            assert "content-length" not in client.headers
            assert "transfer-encoding" not in client.headers
            assert client.body == b""

        # Wrong Origin, even with spoofed proxy/host headers, gets no CORS grant.
        with SSEClient(
            port,
            tok,
            host_line="Host: app.example",
            header_lines=[
                "Origin: https://evil.example",
                "X-Forwarded-Proto: https",
                "X-Forwarded-Host: app.example",
            ],
        ) as client:
            assert client.status == 200
            assert client.headers["content-type"] == SSE_CONTENT_TYPE
            assert "access-control-allow-origin" not in client.headers
            assert "Origin" in client.headers.get("vary", "")

        # Same-origin browser requests need no CORS headers.
        with SSEClient(port, tok) as client:
            assert client.status == 200
            assert "access-control-allow-origin" not in client.headers

        # Only GET is mounted: there is no POST stream or product event route.
        status, headers, body = http_request(
            port,
            "POST",
            STREAM_PATH,
            headers={**auth_headers(tok), "Content-Length": "0"},
        )
        assert status == 405
        assert headers.get("allow") == "GET"
        assert json_body(body)["error"]["code"] == "method_not_allowed"
        status, _, _ = http_request(
            port, "GET", "/api/v1/events", headers=auth_headers(tok)
        )
        assert status == 404


def test_replay_ordered_resume_fields_and_bounded_paging(db, monkeypatch):
    tok = token(db, scopes=("read",))
    for idx in range(1, 206):
        insert_event(
            db,
            event_id=idx,
            at=1000.0 + idx,
            type_=("comment", "dm", "button")[idx % 3],
            contact_id=f"contact-{idx}",
            flow_id=None if idx % 4 == 0 else f"flow-{idx}",
            node_id=None if idx % 5 == 0 else f"node-{idx}",
            button_id=None if idx % 2 == 0 else f"button-{idx}",
            meta={"secret": f"RAW-META-{idx}"},
            event_key=f"RAW-EVENT-KEY-{idx}",
        )

    recorded_limits = []
    original_q = db.q

    def recording_q(sql, args=()):
        if sql.startswith("SELECT id, at, type") and "FROM events" in sql:
            recorded_limits.append(int(args[-1]))
        return original_q(sql, args)

    monkeypatch.setattr(db, "q", recording_q)

    routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=0.2,
            max_lifetime=2.0,
            page_size=500,  # must still be bound to 100
        ),
    )
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, tok, query="?after=0") as client:
            assert client.status == 200
            events = read_event_count(client, 205, timeout=5.0)
        assert [int(event["id"]) for event in events] == list(range(1, 206))
        for event in events:
            index = int(event["id"])
            assert event["event"] is None  # default SSE message event
            assert event["comments"] == []
            assert len(event["lines"]) == 2
            assert event["lines"][0] == f"id: {index}"
            assert event["lines"][1].startswith("data: ")
            payload = event["data"]
            assert list(payload) == [
                "id",
                "at",
                "type",
                "contact_id",
                "flow_id",
                "node_id",
                "button_id",
            ]
            assert payload == {
                "id": index,
                "at": 1000.0 + index,
                "type": ("comment", "dm", "button")[index % 3],
                "contact_id": f"contact-{index}",
                "flow_id": None if index % 4 == 0 else f"flow-{index}",
                "node_id": None if index % 5 == 0 else f"node-{index}",
                "button_id": None if index % 2 == 0 else f"button-{index}",
            }
            raw = "".join(event["lines"])
            assert "meta" not in payload and "event_key" not in payload
            assert "RAW-META-" not in raw
            assert "RAW-EVENT-KEY-" not in raw

        assert recorded_limits, "stream never queried events"
        assert all(0 < limit <= MAX_PAGE_SIZE == 100 for limit in recorded_limits)
        assert recorded_limits[0] == 100

        # Resume exclusively after 200: only 201..205 replay.
        with open_stream(port, tok, header_lines=["Last-Event-ID: 200"]) as client:
            assert client.status == 200
            resumed = read_event_count(client, 5, timeout=3.0)
        assert [event["id"] for event in resumed] == ["201", "202", "203", "204", "205"]

        # Cursor at the tip replays nothing newer.
        with open_stream(port, tok, header_lines=["Last-Event-ID: 205"]) as client:
            assert client.status == 200
            client.sock.settimeout(0.15)
            try:
                client.read_frame()
            except socket.timeout:
                pass


def test_new_event_delivered_while_idle_and_db_lock_not_held(db):
    tok = token(db, scopes=("read",))
    insert_event(db, event_id=1, at=10.0, type_="comment", meta={"secret": "old"})
    routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=10.0,
            max_lifetime=2.0,
        ),
    )
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, tok, header_lines=["Last-Event-ID: 1"]) as client:
            assert client.status == 200
            started = time.monotonic()
            insert_event(
                db,
                event_id=2,
                at=20.5,
                type_="button",
                contact_id="contact-2",
                flow_id="flow-2",
                node_id="node-2",
                button_id="button-2",
                meta={"secret": "NEW-RAW-INPUT"},
                event_key="NEW-RAW-KEY",
            )
            assert time.monotonic() - started < 0.5

            event = read_event(client, timeout=2.0)
            assert event["id"] == "2"
            assert event["event"] is None
            assert event["data"] == {
                "id": 2,
                "at": 20.5,
                "type": "button",
                "contact_id": "contact-2",
                "flow_id": "flow-2",
                "node_id": "node-2",
                "button_id": "button-2",
            }
            assert "NEW-RAW-INPUT" not in "".join(event["lines"])
            assert "NEW-RAW-KEY" not in "".join(event["lines"])

            # While the stream waits idle, ordinary transactions still acquire
            # the Store lock promptly (no mutex held across idle waits).
            started = time.monotonic()
            insert_event(db, event_id=3, at=30.0, type_="dm")
            assert time.monotonic() - started < 0.5
            event3 = read_event(client, timeout=2.0)
            assert event3["id"] == "3"
            assert event3["data"]["type"] == "dm"


def test_heartbeat_comment_frames(db):
    tok = token(db, scopes=("read",))
    routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=0.08,
            max_lifetime=0.8,
        ),
    )
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, tok) as client:
            assert client.status == 200
            deadline = time.monotonic() + 1.5
            heartbeat = None
            while time.monotonic() < deadline:
                client.sock.settimeout(max(0.05, deadline - time.monotonic()))
                frame = client.read_frame()
                assert frame is not None
                parsed = parse_frame(frame)
                if parsed["comments"]:
                    heartbeat = parsed
                    break
            assert heartbeat is not None
            assert heartbeat["comments"] == [": heartbeat"]
            assert heartbeat["id"] is None
            assert heartbeat["data_lines"] == []
            assert HEARTBEAT_FRAME == b": heartbeat\n\n"


def test_malformed_last_event_id_rejected_before_streaming(db):
    tok = token(db, scopes=("read",))
    routes = (
        events_stream_route(
            idle_wait=0.02, heartbeat_interval=0.05, max_lifetime=0.15
        ),
    )
    with running(db, routes=routes) as (_, port, _, _):
        bad_values = (
            "-1",
            "+1",
            "1.5",
            "1,2",
            "1 2",
            "abc",
            "0x10",
            "1_0",
            "",
            " ",
            "\u00b2",
            "9223372036854775808",
            "9" * 5000,
        )
        for value in bad_values:
            status, headers, body = raw_request(
                port,
                [f"Authorization: Bearer {tok}", f"Last-Event-ID: {value}"],
            )
            assert status == 400, value[:30]
            assert headers["content-type"].startswith("application/json")
            assert headers.get("content-type") != SSE_CONTENT_TYPE
            assert headers.get("cache-control") != "no-store"
            payload = json_body(body)
            assert payload["ok"] is False
            assert payload["error"]["code"] == "invalid_request"

        # Repeated cursor headers are ambiguous and rejected.
        status, headers, body = raw_request(
            port,
            [
                f"Authorization: Bearer {tok}",
                "Last-Event-ID: 1",
                "Last-Event-ID: 2",
            ],
        )
        assert status == 400
        assert headers["content-type"].startswith("application/json")
        assert json_body(body)["error"]["code"] == "invalid_request"

        for valid in ("0", "0007", "9223372036854775807"):
            with open_stream(
                port, tok, header_lines=[f"Last-Event-ID: {valid}"]
            ) as client:
                assert client.status == 200
                assert client.headers["content-type"] == SSE_CONTENT_TYPE


def test_cap_returns_503_before_headers_and_ordinary_api_responds(db):
    tok = token(db, scopes=("read",))
    keys = [token(db, f"key {n}") for n in range(4)]          # one key gets two streams

    def echo(req):
        return json_ok({"one": req.store.q1("SELECT 1 AS one")["one"]})

    routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=0.05,
            max_lifetime=2.0,
        ),
        Route("GET", "/api/v1/echo", "read", echo),
    )
    assert MAX_STREAMS == 8
    with running(db, routes=routes) as (_, port, _, _):
        clients = []
        try:
            for n in range(8):
                client = open_stream(port, keys[n // 2])
                clients.append(client)
                assert client.status == 200
                assert client.headers["content-type"] == SSE_CONTENT_TYPE

            status, headers, body = http_request(
                port,
                "GET",
                STREAM_PATH,
                headers=auth_headers(tok),
                timeout=2,
            )
            assert status == 503
            assert headers["content-type"].startswith("application/json")
            assert headers.get("content-type") != SSE_CONTENT_TYPE
            assert headers.get("retry-after") == "1"
            payload = json_body(body)
            assert payload["ok"] is False
            assert payload["error"]["code"] == "service_unavailable"

            # Ordinary API calls stay responsive while every SSE slot is held.
            started = time.monotonic()
            for _ in range(5):
                status, headers, body = http_request(
                    port, "GET", "/api/v1/echo", headers=auth_headers(tok), timeout=2
                )
                assert status == 200
                assert json_body(body)["data"] == {"one": 1}
            assert time.monotonic() - started < 1.5

            # Store transactions are not blocked by the live streams either.
            started = time.monotonic()
            insert_event(db, at=77.0, type_="manual")
            assert time.monotonic() - started < 0.5
        finally:
            for client in clients:
                client.close()

        # All slots return after the clients disconnect.
        assert wait_stream_available(port, tok, timeout=4.0)


def test_disconnect_releases_stream_cap(db):
    tok = token(db, scopes=("read",))
    routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=0.04,
            max_lifetime=5.0,
            max_streams=2,
        ),
    )
    with running(db, routes=routes) as (_, port, _, _):
        first = open_stream(port, tok)
        second = open_stream(port, tok)
        try:
            assert first.status == 200 and second.status == 200
            status, headers, _ = http_request(
                port, "GET", STREAM_PATH, headers=auth_headers(tok), timeout=2
            )
            assert status == 503
            assert headers.get("content-type", "").startswith("application/json")

            # Abruptly disconnect one client; heartbeat write failure must hit
            # the finally cleanup and return its slot.
            first.close()
            deadline = time.monotonic() + 4.0
            reopened = None
            while time.monotonic() < deadline:
                candidate = SSEClient(port, tok, timeout=1)
                if candidate.status == 200:
                    reopened = candidate
                    break
                try:
                    assert candidate.status == 503
                    assert json_body(candidate.body)["error"]["code"] == "service_unavailable"
                finally:
                    candidate.close()
                time.sleep(0.05)
            assert reopened is not None, "disconnected stream did not release its slot"
            reopened.close()
        finally:
            first.close()
            second.close()


def test_lifetime_expires_and_server_shutdown_closes_stream(db):
    assert DEFAULT_MAX_LIFETIME == 60.0
    tok = token(db, scopes=("read",))
    lifetime_routes = (
        events_stream_route(
            idle_wait=0.02,
            heartbeat_interval=0.05,
            max_lifetime=0.18,
            max_streams=1,
        ),
    )
    with running(db, routes=lifetime_routes) as (_, port, _, _):
        with open_stream(port, tok) as client:
            assert client.status == 200
            frames = read_frames_until_eof(client, timeout=2.0)
        assert any(frame["comments"] == [": heartbeat"] for frame in frames)

        # Lifetime expiry released the sole slot.
        with open_stream(port, tok) as client:
            assert client.status == 200

    # Server shutdown wakes an idle stream and closes it promptly.
    shutdown_routes = (
        events_stream_route(
            idle_wait=0.05,
            heartbeat_interval=10.0,
            max_lifetime=10.0,
        ),
    )
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: None,
        clock=Clock(),
        routes=shutdown_routes,
    )
    server_thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    server_thread.start()
    port = srv.server_address[1]
    client = open_stream(port, tok, query="?after=0")
    saw_eof = []

    def reader():
        client.sock.settimeout(3.0)
        started = time.monotonic()
        try:
            frame = client.read_frame()
            saw_eof.append((frame is None, time.monotonic() - started))
        except Exception as exc:  # pragma: no cover - diagnostic path
            saw_eof.append((False, repr(exc)))

    read_thread = threading.Thread(target=reader, daemon=True)
    try:
        assert client.status == 200
        read_thread.start()
        started = time.monotonic()
        srv.shutdown()
        srv.server_close()
        server_thread.join(5)
        read_thread.join(2)
        assert not read_thread.is_alive()
        assert time.monotonic() - started < 2.0
        assert saw_eof and saw_eof[0][0] is True, saw_eof
    finally:
        client.close()
        if server_thread.is_alive():
            srv.shutdown()
            srv.server_close()
            server_thread.join(5)


@pytest.mark.parametrize("how", ["revoked", "expired"])
def test_the_stream_ends_with_its_key(db, how):
    made = create_token(db, "leaving", ["read"], now=10.0)
    staying = token(db)
    routes = (events_stream_route(idle_wait=0.05, heartbeat_interval=20.0, max_lifetime=20.0),)
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, made["token"], query="?after=0") as client, \
                open_stream(port, staying, query="?after=0") as other:
            insert_event(db, event_id=1)
            assert client.read_frame()[0] == other.read_frame()[0] == "id: 1"
            if how == "revoked":
                revoke_token(db, made["record"]["id"], now=20.0)
            else:
                with db.tx() as c:
                    c.execute("UPDATE api_tokens SET expires_at=? WHERE id=?", (20.0, made["record"]["id"]))
            insert_event(db, event_id=2)
            client.sock.settimeout(5.0)
            assert client.read_frame() is None
            assert other.read_frame()[0] == "id: 2"


def test_a_new_stream_starts_at_the_end_and_says_where_it_is(db):
    tok = token(db)
    for index in (1, 2, 3):
        insert_event(db, event_id=index)
    routes = (events_stream_route(idle_wait=0.02, heartbeat_interval=5.0, max_lifetime=2.0),)
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, tok) as client:
            assert client.read_frame() == ["id: 3"]          # no data: a browser remembers the id, no event fires
            insert_event(db, event_id=4)
            assert read_event(client)["data"]["id"] == 4
        with open_stream(port, tok, header_lines=["Last-Event-ID: 3"]) as client:
            assert read_event(client)["data"]["id"] == 4
        with open_stream(port, tok, query="?after=1") as client:
            assert [event["data"]["id"] for event in read_event_count(client, 3)] == [2, 3, 4]
        # a browser reconnects to the same URL with the header it has reached
        with open_stream(port, tok, query="?after=1", header_lines=["Last-Event-ID: 3"]) as client:
            assert read_event(client)["data"]["id"] == 4
        for query in ("?after=-1", "?after=x", "?after=9223372036854775808", "?from=1"):
            with open_stream(port, tok, query=query) as client:
                assert client.status == 400, query
                assert json_body(client.body)["error"]["code"] == "invalid_query"


def test_an_empty_history_starts_at_zero(db):
    tok = token(db)
    routes = (events_stream_route(idle_wait=0.02, max_lifetime=1.0),)
    with running(db, routes=routes) as (_, port, _, _):
        with open_stream(port, tok) as client:
            assert client.read_frame() == ["id: 0"]
            insert_event(db, event_id=1)
            assert read_event(client)["data"]["id"] == 1


def list_events(db, **query):
    handler = next(route.handler for route in event_routes() if route.method == "GET")
    response = handler(Request(db, lambda: None, 1000.0, {}, query, {}, b""))
    return json_body(response.body)["data"]


def test_events_of_a_period(db):
    for index, at in enumerate((10.0, 20.0, 20.5, 30.0), start=1):
        insert_event(db, event_id=index, at=at, type_="comment" if index % 2 else "dm", meta={})

    def found(**query):
        return [event["id"] for event in list_events(db, **query)]

    assert found() == [1, 2, 3, 4]                             # no default period
    assert found(**{"from": "20"}) == [2, 3, 4]
    assert found(to="30") == [1, 2, 3]                         # the end is not included, as in the statistics
    assert found(**{"from": "20", "to": "20.5"}) == [2]
    assert found(**{"from": "15", "type": "comment", "after": "1", "limit": "1"}) == [3]
    assert found(**{"from": "20", "to": "20"}) == []
    for query in ({"from": "x"}, {"to": "1e999"}, {"from": "nan"}, {"from": "30", "to": "20"}, {"since": "1"}):
        with pytest.raises(APIError) as caught:
            list_events(db, **query)
        assert (caught.value.status, caught.value.code) == (400, "invalid_query"), query


@pytest.mark.parametrize("answer, reason", [
    ((400, {"error": {"code": 190}}), "not_connected"),
    ((400, {"error": {"code": 100, "error_subcode": 2534001}}), "thread_refused"),
    ((400, {"error": {"code": 10, "error_subcode": 2534022}}), "window_closed"),
    ((400, {"error": {"code": 100, "error_subcode": 2018001}}), "user_unavailable"),
    ((400, {"error": {"code": 551}}), "user_unavailable"),
    ((403, {"error": {"code": 200, "error_subcode": 2534037}}), "other_app"),
    ((400, {"error": {"code": 100, "message": "SECRET https://meta.example/token"}}), "rejected"),
])
def test_a_failed_message_names_its_reason_without_the_text_of_meta(env, answer, reason):
    _, _, job = queue_reply(env)
    env.meta.next_send = [answer]
    assert env.worker.tick()
    (event,) = list_events(env.store, type="message_failed")
    assert event["meta"] == {"reason": reason}
    assert "event_key" not in event and "SECRET" not in json.dumps(event)

    # the job may be forgotten later: the event stays, without a reason
    env.store.q("UPDATE jobs SET result = NULL WHERE id = ?", (job["id"],))
    assert list_events(env.store, type="message_failed")[0]["meta"] == {}


def test_a_message_that_never_left_and_our_own_error_have_reasons(env):
    _, _, job = queue_reply(env)
    env.store.q("UPDATE jobs SET params = json_set(params, '$.text', '') WHERE id = ?", (job["id"],))
    assert env.worker.tick()
    assert list_events(env.store, type="message_failed")[0]["meta"] == {"reason": "internal_error"}
    env.store.q("UPDATE jobs SET result = 'not sent after retries' WHERE id = ?", (job["id"],))
    assert list_events(env.store, type="message_failed")[0]["meta"] == {"reason": "not_sent"}


def test_one_key_cannot_take_every_stream(db):
    viewer, owner = token(db, "viewer"), token(db, "owner", ("admin",))
    routes = (events_stream_route(idle_wait=0.02, heartbeat_interval=0.05, max_lifetime=30.0),)
    with running(db, routes=routes) as (_, port, _, _):
        clients = [SSEClient(port, viewer) for _ in range(MAX_STREAMS)]
        try:
            assert [client.status for client in clients] == [200, 200] + [429] * 6
            assert json_body(clients[2].body)["error"]["code"] == "rate_limited"
            assert clients[2].headers["retry-after"] == "1"
            with open_stream(port, owner) as other:
                assert other.status == 200
        finally:
            for client in clients:
                client.close()
        assert wait_stream_available(port, viewer, timeout=4.0)


def test_one_person_cannot_take_every_stream_with_new_keys(db):
    def walk(key, nonce):
        return create_session(db, name="Ann", role="viewer", issuer="profile", issuer_url="https://panel.example",
                              issuer_key=key, nonce=nonce, ticket_expires_at=time.time() + 60, now=time.time())["token"]

    ann, bob = [walk(1, f"a{n}") for n in range(4)], walk(2, "b")
    routes = (events_stream_route(idle_wait=0.02, heartbeat_interval=0.05, max_lifetime=30.0),)
    with running(db, routes=routes) as (_, port, _, _):
        clients = [SSEClient(port, key) for key in ann for _ in range(2)]
        try:
            assert [client.status for client in clients] == [200] * 4 + [429] * 4
            with open_stream(port, bob) as other:
                assert other.status == 200
        finally:
            for client in clients:
                client.close()
        assert wait_stream_available(port, ann[3], timeout=4.0)


def test_a_page_that_is_loaded_again_gets_its_stream(db):
    tok = token(db)
    routes = (events_stream_route(heartbeat_interval=30.0),)
    with running(db, routes=routes) as (_, port, _, _):
        for _ in range(6):
            with open_stream(port, tok) as client:
                assert client.status == 200
