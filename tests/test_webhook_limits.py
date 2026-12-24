"""Limits of the public listener: bodies that do not arrive, unsigned floods and what the answers give away."""
from __future__ import annotations

import hashlib
import hmac
import logging
import socket
import threading
import time

import pytest

from dmtrigger import webhook

BODY = b'{"object":"instagram","entry":[]}'


@pytest.fixture
def listener():
    stored = []
    server = webhook.make_server("127.0.0.1", 0, app_secret="s", verify_token="v",
                                 ingest=lambda raw: stored.append(raw) or True, wake=lambda: None)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield server.server_address[1], stored
    server.shutdown()
    server.server_close()
    thread.join(5)


def answer(sock) -> bytes:
    raw = b""
    while chunk := sock.recv(65536):
        raw += chunk
    return raw


def ask(port, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        return answer(sock)


def status(raw: bytes) -> int:
    return int(raw.split(None, 2)[1])


def head(body: bytes = BODY, secret: bytes = b"s") -> bytes:
    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return (f"POST /webhook HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n"
            f"X-Hub-Signature-256: sha256={signature}\r\n\r\n").encode()


def silent(port, count) -> list[socket.socket]:
    """POST requests that announce a body and never send it."""
    held = []
    for _ in range(count):
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.sendall(b"POST /webhook HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\n")
        held.append(sock)
    return held


@pytest.mark.parametrize("wait", [0, 0.6])
def test_posts_without_a_body_do_not_stop_a_signed_webhook(listener, wait):
    port, stored = listener
    held = silent(port, 2 * webhook.MAX_CONCURRENT)
    try:
        time.sleep(wait)
        assert status(ask(port, head() + BODY)) == 200
        assert stored == [BODY]
    finally:
        for sock in held:
            sock.close()


def test_a_body_that_never_comes_is_given_up_soon_and_its_place_is_free_again(listener, monkeypatch):
    monkeypatch.setattr(webhook, "BODY_READ_S", 2)
    port, stored = listener
    started = time.monotonic()
    held = silent(port, webhook.MAX_BODIES)
    time.sleep(webhook.BODY_AT_ONCE_S + 0.3)
    held += silent(port, 3)
    answers = sorted(status(answer(sock)) for sock in held)
    assert answers == [408] * webhook.MAX_BODIES + [503] * 3
    assert time.monotonic() - started < 6
    for sock in held:
        sock.close()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:      # late, in two parts, and in time
        sock.sendall(head() + BODY[:10])
        time.sleep(webhook.BODY_AT_ONCE_S + 0.1)
        sock.sendall(BODY[10:])
        assert status(answer(sock)) == 200
    assert stored == [BODY]


def test_the_public_listener_does_not_name_its_software(listener):
    port, _ = listener
    for request, code in ((b"PUT /x HTTP/1.1\r\nHost: x\r\n\r\n", 501),
                          (b"PUT /x<script> HTTP/1.1\r\nHost: x\r\n\r\n", 501),
                          (b"GET /x HTTP/9.9\r\n\r\n", 505),
                          (b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n", 200)):
        raw = ask(port, request)
        first, _, body = raw.partition(b"\r\n\r\n")
        assert status(raw) == code
        assert body == (b"ok" if code == 200 else b"")
        assert b"\r\nServer: dmtrigger\r\n" in first and b"Content-Type: text/plain" in first
        assert b"ig" b"dm" not in raw.lower() and b"Error response" not in raw and b"script" not in raw


def test_unsigned_requests_do_not_fill_the_log(listener, caplog, monkeypatch):
    port, stored = listener
    caplog.set_level(logging.INFO)
    lines = lambda: [r.getMessage() for r in caplog.records if "bad signature" in r.getMessage()]  # noqa: E731
    for _ in range(100):
        assert status(ask(port, head(secret=b"wrong") + BODY)) == 401
    assert 1 <= len(lines()) <= 2 and not stored
    before = len(lines())
    monkeypatch.setattr(webhook, "REJECTED_EVERY_S", 0)
    ask(port, head(secret=b"wrong") + BODY)
    assert len(lines()) == before + 1 and "100" in lines()[-1]      # all that came since the first line
