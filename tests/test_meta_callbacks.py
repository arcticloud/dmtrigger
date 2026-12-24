"""Meta's deauthorize and data-deletion forms on the channels without a login of their own: Messenger and WhatsApp."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from channel_env import channel_env
from dmtrigger import cli
from dmtrigger.channels import make_channel
from dmtrigger.config import Secrets
from dmtrigger.connection import MetaCallbacks
from dmtrigger.flow import Engine
from dmtrigger.inbox import manual_reply
from dmtrigger.webhook import make_server
from dmtrigger.worker import Worker
from test_connection import form, signed

PUBLIC = "https://bot.example.com/hook"
SECRET, ACCOUNT, PERSON, STRANGER = "s3cret", "100200300400500", "7001002003004005", "7001002003004999"


def call(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body, headers or {})
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


@pytest.fixture(params=["messenger", "whatsapp"])
def e(request, tmp_path):
    env = channel_env(tmp_path, request.param, account_id=ACCOUNT, app_secret=SECRET, public_url=PUBLIC)
    env.sec = Secrets("token", SECRET, "vt")
    env.callbacks = env.worker.connection = MetaCallbacks(env.acc, env.sec, env.store, clock=env.clock)
    srv = make_server("127.0.0.1", 0, app_secret=SECRET, verify_token="vt", ingest=env.engine.ingest,
                      wake=lambda: None, connection=env.callbacks, channel=env.channel)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    env.http = lambda *a, **k: call(srv.server_address[1], *a, **k)
    env.drain()
    env.net.calls.clear()
    yield env
    srv.shutdown()
    srv.server_close()
    env.store.close()


def write(e, who=PERSON):
    """The person says hello, and an answer to them waits in the queue."""
    now = int(e.clock())
    if e.acc.channel == "messenger":
        body = {"object": "page", "entry": [{"id": ACCOUNT, "time": now, "messaging": [{
            "sender": {"id": who}, "recipient": {"id": ACCOUNT}, "timestamp": now * 1000,
            "message": {"mid": "m_1", "text": "hello"}}]}]}
    else:
        body = {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{
            "field": "messages", "value": {
                "messaging_product": "whatsapp", "metadata": {"phone_number_id": ACCOUNT},
                "contacts": [{"profile": {"name": "Ann"}, "wa_id": who}],
                "messages": [{"from": who, "id": "wamid.1", "timestamp": str(now), "type": "text",
                              "text": {"body": "hello"}}]}}]}]}
    e.feed(body)
    e.drain()


def queue_answer(e, key):
    thread = e.store.q1("SELECT id FROM threads WHERE contact_id=?", (PERSON,))["id"]
    manual_reply(e.store, thread, "hello again", request_id=key, now=e.clock())


def sends(e):
    return [url for method, url, _ in e.net.calls if url.endswith("/messages")]


def alert_codes(e):
    return [json.loads(r["meta"])["code"] for r in e.store.q("SELECT meta FROM events WHERE type='owner_alert'")]


@pytest.mark.parametrize("prefix", ["", "/hook"])
def test_a_deletion_request_gets_its_address_and_code(e, prefix):
    write(e)
    for user, before, after in ((STRANGER, 1, b"holds no data"), (PERSON, 1, b"has been deleted")):
        assert e.store.q1("SELECT COUNT(*) n FROM contacts")["n"] == before
        status, raw = e.http("POST", prefix + "/meta/data-deletion", form(signed(user, secret=SECRET)))
        answer = json.loads(raw)
        assert status == 200 and set(answer) == {"url", "confirmation_code"}
        assert answer["url"] == f"{PUBLIC}/meta/deletion-status?code={answer['confirmation_code']}"
        page = f"{prefix}/meta/deletion-status?code={answer['confirmation_code']}"
        status, raw = e.http("GET", page)
        assert status == 200 and b"in progress" in raw
        e.drain()
        status, raw = e.http("GET", page)
        assert status == 200 and after in raw
    assert e.store.q("SELECT 1 FROM contacts") == []
    assert PERSON not in "\n".join(e.store._con.iterdump())


def test_forged_and_unknown_requests_are_refused(e):
    for path in ("/meta/data-deletion", "/meta/deauthorize"):
        assert e.http("POST", path, form(signed(secret="wrong")))[0] == 403
        assert e.http("POST", path, form(signed("abc", secret=SECRET)))[0] == 400
        assert e.http("GET", path)[0] == 403
    assert e.http("GET", "/meta/deletion-status?code=" + "0" * 32)[0] == 404
    assert e.http("GET", "/connect/callback?state=x")[0] == 403                 # there is no login here
    assert e.store.q("SELECT 1 FROM jobs") == []


def test_ordinary_webhooks_work_as_before(e):
    body = b'{"object": "page", "entry": []}'
    for secret, expected in ((SECRET, 200), ("wrong", 401)):
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert e.http("POST", "/webhook", body, {"X-Hub-Signature-256": signature})[0] == expected
    assert e.http("GET", "/webhook?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42") == (200, b"42")


def test_deauthorize_alerts_the_owner_and_stops_sends_until_there_is_a_new_token(e):
    write(e)
    queue_answer(e, "first")
    e.drain()
    assert len(sends(e)) == 1
    assert e.http("POST", "/meta/deauthorize", form(signed(secret=SECRET)))[0] == 200
    e.drain()
    assert alert_codes(e) == ["meta_deauthorized"]
    queue_answer(e, "second")
    e.drain()
    assert len(sends(e)) == 1

    for token, sent in (("token", 1), ("another-token", 2)):                    # a restart of the service
        sec = Secrets(token, SECRET, "vt")
        engine = Engine(e.acc, e.store, make_channel(e.acc, sec, transport=e.net), clock=e.clock)
        worker = Worker(engine, clock=e.clock, sleep=e.clock.advance,
                        connection=MetaCallbacks(e.acc, sec, e.store, clock=e.clock))
        worker.recover()
        while worker.tick():
            pass
        assert len(sends(e)) == sent


@pytest.mark.parametrize("channel", ["messenger", "whatsapp"])
def test_the_real_program_answers_the_callbacks(tmp_path, monkeypatch, channel):
    """`serve` over loopback; only the Unix socket and the signals are doubles, as in test_control_service."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (tmp_path / "account.toml").write_text(
        f'name = "shop"\nchannel = "{channel}"\naccount_id = "{ACCOUNT}"\nlisten_port = {port}\n'
        f'public_url = "{PUBLIC}"\ndry_run = true\n', encoding="utf-8")
    (tmp_path / "credentials").mkdir()
    for name, value in (("access_token", "token"), ("app_secret", SECRET), ("verify_token", "vt")):
        (tmp_path / "credentials" / name).write_text(value, encoding="utf-8")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path / "run"))
    handlers, codes = [], []
    quiet = SimpleNamespace(shutdown=lambda: None, close=lambda timeout=None: None)
    monkeypatch.setattr(cli.admin, "serve", lambda *a, **kw: quiet)
    monkeypatch.setattr(cli.signal, "signal", lambda number, handler: handlers.append(handler))
    args = SimpleNamespace(account=str(tmp_path / "account.toml"), secrets=str(tmp_path / "credentials"))
    program = threading.Thread(target=lambda: codes.append(cli.cmd_serve(args)), daemon=True)
    program.start()

    def until(ready):
        deadline = time.monotonic() + 15
        while not ready():
            assert time.monotonic() < deadline
            time.sleep(.02)

    until(lambda: len(handlers) == 2)
    try:
        status, raw = call(port, "POST", "/meta/data-deletion", form(signed(STRANGER, secret=SECRET)))
        assert status == 200
        page = "/meta/deletion-status?code=" + json.loads(raw)["confirmation_code"]
        until(lambda: b"holds no data" in call(port, "GET", page)[1])
        assert call(port, "POST", "/meta/deauthorize", form(signed(secret="wrong")))[0] == 403
    finally:
        handlers[0]()
        program.join(15)
    assert codes == [0]
