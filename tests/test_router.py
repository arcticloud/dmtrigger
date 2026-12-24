"""One Meta app in front of several real instances: webhooks, login, Meta's forms and `router add`."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import http.server
import json
import logging
import os
import signal
import sqlite3
import threading
import time
import urllib.parse
from types import SimpleNamespace

import pytest

from conftest import comment_env
from dmtrigger import cli, router as router_module
from dmtrigger.api_tokens import create_token
from dmtrigger.config import Account, Limits, Secrets, load_account, load_secrets
from dmtrigger.connection import Connection, identity_signature
from dmtrigger.flow import Engine
from dmtrigger.meta import Graph
from dmtrigger.router import Router, RouterError, load_config, make_server, parse_config
from dmtrigger.store import Store
from dmtrigger.webhook import make_server as make_instance_server
from dmtrigger.worker import Worker
from test_connection import OAuthMeta, form, signed, state_of

SECRET, VERIFY = "sharedAppSecret00001", "routerVerifyToken"
PUBLIC = "https://bot.example.com"
IG_A, IG_B, IG_C = "17841411111111111", "17841470374995796", "17841470374995797"
PERSON = "1600000000000007"
ONLY_B = "1679980283746999"


def request(port, method, path, body=None, headers=None, timeout=15):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body, headers or {})
        answer = conn.getresponse()
        return answer.status, dict(answer.getheaders()), answer.read()
    finally:
        conn.close()


def sign(body, secret=SECRET):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def entry(ig, text, cid):
    return comment_env(text, cid=cid)["entry"][0] | {"id": ig}


def envelope(*entries):
    # the spaces show whether the bytes were left alone
    return json.dumps({"object": "instagram", "entry": list(entries)}, ensure_ascii=False, indent=1).encode()


def wait_for(check, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class RealInstance:
    """Everything of `serve` that the router talks to. `down` and `up` keep the port and the database."""

    def __init__(self, folder, name, ig, *, router_name=None, public_url=PUBLIC):
        folder.mkdir()
        self.name, self.ig = name, ig
        self.meta = OAuthMeta()
        self.meta.user_id, self.meta.username = ig, name
        self.acc = Account(name=name, username="", ig_user_id="", app_id="100000000000001", login="instagram",
                           graph_host="https://graph.instagram.com", public_url=public_url,
                           panel_url=f"https://{name}.example.com", state_dir=folder, runtime_dir=folder,
                           limits=Limits(sends_min_gap_s=0, reconcile_every_s=0),
                           router_name=name if router_name is None else router_name)
        sec = Secrets("", SECRET, "own")
        self.store = Store(folder / "t.db")
        engine = Engine(self.acc, self.store, Graph(self.acc, sec, transport=self.meta))
        self.c = Connection(self.acc, sec, self.store, transport=self.meta)
        self.c.attach(engine)
        self.engine, self.worker = engine, Worker(engine, sleep=lambda s: None, connection=self.c)
        self.token_id = create_token(self.store, "owner", ["admin"], now=time.time())["record"]["id"]
        self.port, self.server = 0, None
        self.up()

    def up(self):
        self.server = make_instance_server("127.0.0.1", self.port, app_secret=SECRET, verify_token="own",
                                           ingest=self.engine.ingest, wake=lambda: None, connection=self.c)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def down(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def login(self):
        reply = self.c.callback({"state": state_of(self.c.start(self.token_id)), "code": "auth-code"})
        assert reply.location.endswith("?connected=1")
        return self

    def bodies(self):
        return [bytes(row["body"]) for row in self.store.q("SELECT body FROM inbox ORDER BY id")]

    def drain(self):
        for _ in range(200):
            if not self.worker.tick():
                return


class Hanging(http.server.ThreadingHTTPServer):
    """Tells its account id and then never answers a webhook."""
    daemon_threads = True

    def __init__(self, ig):
        self.release, self.asked = threading.Event(), 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/router/identity":
                    body = json.dumps({"user_ids": [ig]}).encode()
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    outer.asked += 1
                    outer.release.wait(30)

            def log_message(self, *args):
                pass
        super().__init__(("127.0.0.1", 0), Handler)
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.fixture
def world(tmp_path):
    """Builds instances and a router in front of them."""
    closing = []

    def instance(name, ig, *, connected=True, **options):
        one = RealInstance(tmp_path / name, name, ig, **options)
        closing.append(lambda: (one.down(), one.store.close()))
        return one.login() if connected else one

    def hanging(ig):
        one = Hanging(ig)
        closing.append(lambda: (one.release.set(), one.shutdown(), one.server_close()))
        return one

    def start(instances, *, public_url=PUBLIC, clock=time.time, refresh=True):
        config = router_module.Config(8700, public_url, "100000000000001", tmp_path, tmp_path / "router",
                                      tuple((name, one.port) for name, one in instances.items()))
        r = Router(config, Secrets("", SECRET, VERIFY), clock=clock)
        server = make_server(r, 0)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        if refresh:
            r.refresh()
        port = server.server_address[1]

        def post(body, signature=None):
            return request(port, "POST", "/webhook", body, {"X-Hub-Signature-256": signature or sign(body)})[0]
        closing.append(lambda: (r.close(), server.shutdown(), server.server_close(), r.requests.close()))
        return SimpleNamespace(r=r, port=port, post=post, file=tmp_path / "router" / "requests.db",
                               ask=lambda *a, **k: request(port, *a, **k))

    yield SimpleNamespace(instance=instance, hanging=hanging, start=start, tmp=tmp_path)
    for close in reversed(closing):
        close()


@pytest.fixture
def two(world):
    a, b = world.instance("anna", IG_A), world.instance("boris", IG_B)
    return SimpleNamespace(a=a, b=b, router=world.start({"anna": a, "boris": b}), world=world)


# ------------------------------------------------------------------------------------------------ webhooks
def test_a_webhook_for_one_account_arrives_byte_for_byte(two):
    body = envelope(entry(IG_A, "привет", "c1"), entry(IG_A, "ещё", "c2"))
    assert two.router.post(body) == 200
    assert two.a.bodies() == [body] and two.b.bodies() == []


def test_an_envelope_of_two_accounts_is_split(two):
    body = envelope(entry(IG_A, "for anna", "c1"), entry(IG_B, "for борис", "c2"), entry(IG_A, "anna again", "c3"),
                    entry(IG_C, "for a stranger", "c4"))
    assert two.router.post(body) == 200
    (a,), (b,) = two.a.bodies(), two.b.bodies()
    assert json.loads(a) == {"object": "instagram", "entry": [entry(IG_A, "for anna", "c1"),
                                                              entry(IG_A, "anna again", "c3")]}
    assert json.loads(b) == {"object": "instagram", "entry": [entry(IG_B, "for борис", "c2")]}
    assert two.router.post(body) == 200                             # Meta repeats itself: the same parts again
    assert len(two.a.bodies()) == len(two.b.bodies()) == 1


def test_an_entry_of_a_stranger_does_not_reach_a_customer(two):
    assert two.router.post(envelope(entry(IG_A, "mine", "c1"), entry(IG_C, "secret", "c2"))) == 200
    (body,) = two.a.bodies()
    assert b"secret" not in body


def test_a_forged_signature_reaches_nobody(two):
    body = envelope(entry(IG_A, "x", "c1"))
    for signature in (sign(body, "wrong"), "sha256=", "sha256=é", "x"):
        assert two.router.post(body, signature.encode("latin-1").decode("latin-1")) == 401
    assert request(two.router.port, "POST", "/webhook", body)[0] == 401
    assert two.a.bodies() == two.b.bodies() == []


def test_an_unknown_account_is_dropped_without_its_text_in_the_log(two, caplog):
    caplog.set_level(logging.DEBUG)
    assert two.router.post(envelope(entry(IG_C, "very private words", "c1"))) == 200
    assert two.a.bodies() == two.b.bodies() == []
    assert "very private" not in caplog.text and IG_C not in caplog.text


@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}", b'{"entry": 5}', b'{"entry": []}', b"\xff",
                                  b'{"entry": [5, null, {}, {"id": null}, {"id": [1]}, {"id": "x"}]}', b"[" * 5000])
def test_signed_nonsense_is_dropped(two, body):
    assert two.router.post(body) == 200
    assert two.a.bodies() == two.b.bodies() == []


def test_an_instance_that_is_down_makes_meta_repeat(two):
    body = envelope(entry(IG_A, "a", "c1"), entry(IG_B, "b", "c2"))
    two.b.down()
    assert two.router.post(body) == 503
    assert len(two.a.bodies()) == 1                                 # its neighbour does not wait
    two.b.up()
    assert two.router.post(body) == 200 and two.router.post(body) == 200
    assert len(two.a.bodies()) == len(two.b.bodies()) == 1


def test_an_unknown_account_waits_while_an_instance_has_not_told_its_own(world):
    a, b = world.instance("anna", IG_A), world.instance("boris", IG_B)
    b.down()
    r = world.start({"anna": a, "boris": b})
    assert r.post(envelope(entry(IG_B, "b", "c1"))) == 503          # the router has just started and cannot know
    b.up()
    r.r._rechecked = None
    assert r.post(envelope(entry(IG_B, "b", "c1"))) == 200 and len(b.bodies()) == 1


def test_a_hanging_instance_does_not_stop_the_others(world, monkeypatch):
    monkeypatch.setattr(router_module, "INSTANCE_TIMEOUT_S", 3)
    monkeypatch.setattr(router_module.Instance.call, "__defaults__", (None, None, 3))
    a, b = world.instance("anna", IG_A), world.hanging(IG_B)
    r = world.start({"anna": a, "boris": b})
    results = []

    def to_b(i):
        results.append(r.post(envelope(entry(IG_B, "b", f"b{i}"))))
    threads = [threading.Thread(target=to_b, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    assert wait_for(lambda: b.asked >= 1)
    began = time.monotonic()
    for i in range(10):
        assert r.post(envelope(entry(IG_A, "a", f"a{i}"))) == 200
    assert time.monotonic() - began < 2.5
    for t in threads:
        t.join()
    assert results == [503] * 20 and b.asked <= 2 * router_module.MAX_PER_INSTANCE
    assert len(a.bodies()) == 10


def test_an_account_in_two_instances_reaches_neither(world, caplog):
    a, b, c = world.instance("anna", IG_A), world.instance("boris", IG_A), world.instance("clara", IG_C)
    r = world.start({"anna": a, "boris": b, "clara": c})
    assert r.post(envelope(entry(IG_A, "x", "c1"))) == 503
    assert a.bodies() == b.bodies() == [] and "anna, boris" in caplog.text
    assert r.post(envelope(entry(IG_C, "x", "c1"))) == 200 and len(c.bodies()) == 1
    b.c.disconnect()
    r.r._rechecked = None
    assert r.post(envelope(entry(IG_A, "x", "c1"))) == 200          # asked again at once, not a minute later
    assert len(a.bodies()) == 1 and b.bodies() == []


# ------------------------------------------------------------------------------------------------ the listener
def test_handshake_and_other_paths(two):
    ask = two.router.ask

    def shake(token=VERIFY, challenge="42", path="/webhook"):
        query = urllib.parse.urlencode({"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": challenge})
        return ask("GET", f"{path}?{query}")
    assert shake()[::2] == (200, b"42")
    for answer in (shake("own"), shake("é"), shake(challenge="<b>"), shake(challenge="1" * 64), shake(challenge="٤٢")):
        assert answer[0] == 403 and answer[2] == b""
    assert ask("GET", "/health")[::2] == (200, b"ok")
    for method, path in (("GET", "/"), ("POST", "/"), ("POST", "/router/identity"), ("GET", "/router/identity"),
                         ("GET", "/webhook/x"), ("PUT", "/webhook"), ("GET", "/r/abc"), ("GET", "/api/v1/connection")):
        status, headers, body = ask(method, path, b"" if method != "GET" else None)
        assert (status, body) == (404, b""), path
        assert "ig" "dm" not in str(headers).lower() and "python" not in str(headers).lower()


def test_large_and_slow_bodies_are_refused(two):
    assert two.router.ask("POST", "/webhook", headers={"Content-Length": str(2 << 20)})[0] == 413
    assert two.router.ask("POST", "/meta/deauthorize", headers={"Content-Length": "20000"})[0] == 413
    assert two.router.ask("POST", "/webhook", headers={"Content-Length": "10"})[0] == 408


# ------------------------------------------------------------------------------------------------ login
@pytest.mark.parametrize("public_url,prefix", [(PUBLIC, ""), (PUBLIC + "/hooks", "/hooks"), (PUBLIC + "/hooks", "")])
def test_the_whole_login_lands_in_the_right_instance(world, public_url, prefix):
    a = world.instance("anna", IG_A, connected=False, public_url=public_url)
    b = world.instance("boris", IG_B, connected=False, public_url=public_url)
    r = world.start({"anna": a, "boris": b}, public_url=public_url)
    url = b.c.start(b.token_id)
    state = state_of(url)
    assert state.startswith("boris.")
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["redirect_uri"] == [public_url + "/connect/callback"]
    status, headers, _ = r.ask("GET", f"{prefix}/connect/callback?code=auth-code%23_&state={state}")
    assert (status, headers["Location"]) == (302, "https://boris.example.com/#/settings?connected=1")
    assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
    assert b.c.grant.ig_user_id == IG_B and a.c.grant is None and a.meta.calls == []
    assert r.post(envelope(entry(IG_B, "first", "c1"))) == 200 and len(b.bodies()) == 1     # known at once
    assert r.ask("GET", f"{prefix}/connect/callback?code=auth-code&state={state}")[0] == 400      # works once


def test_a_state_of_another_instance_is_refused(world):
    a, b = world.instance("anna", IG_A, connected=False), world.instance("boris", IG_B, connected=False)
    r = world.start({"anna": a, "boris": b})
    secret = state_of(a.c.start(a.token_id)).partition(".")[2]
    b.c.start(b.token_id)
    answers = [r.ask("GET", "/connect/callback?" + urllib.parse.urlencode({"code": "auth-code", "state": state}))
               for state in (f"boris.{secret}", f"nobody.{secret}", secret, f".{secret}", "", f"boris.{secret}\r\nX: y")]
    answers.append(r.ask("GET", "/connect/callback"))
    assert {status for status, _, _ in answers} == {400}
    assert len({body for _, _, body in answers}) == 1               # the names of the customers cannot be found out
    assert len({tuple(sorted(h for h in headers)) for _, headers, _ in answers}) == 1
    assert a.meta.calls == b.meta.calls == [] and a.c.grant is b.c.grant is None
    assert r.ask("GET", f"/connect/callback?code=auth-code&state=anna.{secret}")[0] == 302


def test_a_login_while_the_instance_is_down(two):
    state = state_of(two.b.c.start(two.b.token_id))
    two.b.down()
    status, _, body = two.router.ask("GET", f"/connect/callback?code=x&state={state}")
    assert status == 503 and b"boris" not in body


# ------------------------------------------------------------------------------------------------ Meta's forms
def write(one, person):
    at = int(time.time() * 1000)
    one.engine.ingest(json.dumps({"object": "instagram", "entry": [{"id": one.ig, "time": at, "messaging": [
        {"sender": {"id": person}, "recipient": {"id": one.ig}, "timestamp": at,
         "message": {"mid": "m-" + person, "text": "hello"}}]}]}).encode())
    one.drain()
    assert one.store.q1("SELECT 1 FROM contacts WHERE igsid=?", (person,))


def test_a_deletion_waits_for_an_instance_that_is_down(world):
    a, b = world.instance("anna", IG_A), world.instance("boris", IG_B)
    write(b, ONLY_B)
    now = [time.time()]
    r = world.start({"anna": a, "boris": b}, clock=lambda: now[0])
    b.down()
    value = signed(ONLY_B, secret=SECRET)
    status, _, raw = r.ask("POST", "/meta/data-deletion", form(value))
    answer = json.loads(raw)
    code = answer["confirmation_code"]
    assert status == 200 and answer == {"url": f"{PUBLIC}/meta/deletion-status?code={code}", "confirmation_code": code}
    r.r.deliver()
    a.drain()

    def page():
        status, _, body = r.ask("GET", f"/meta/deletion-status?code={code}")
        text = body.decode()
        assert status == 200 and "anna" not in text and "boris" not in text and "2" not in text.splitlines()[1]
        return text
    assert "in progress" in page()
    r.r.requests.close()                                            # a restart of the router
    r.r.requests = router_module.Requests(r.file)
    b.up()
    r.r.deliver()                                                   # too early
    assert b.store.q("SELECT 1 FROM jobs WHERE kind='meta_request'") == []
    now[0] += 31
    r.r.refresh()
    now[0] += 1
    r.r.deliver()
    assert "in progress" in page()                                  # accepted, but the work is not done yet
    b.drain()
    text = page()
    assert "completed" in text and "has been deleted" in text and "Finished" in text
    assert b.store.q("SELECT 1 FROM contacts") == []
    b.down()
    assert page() == text                                           # the result is kept
    r.r.requests.close()
    content = r.file.read_bytes()
    assert ONLY_B.encode() not in content and value.encode() not in content
    assert value.split(".")[1].encode() not in content and code.encode() not in content
    assert [p.name for p in r.file.parent.iterdir()] == ["requests.db"]
    r.r.requests = router_module.Requests(r.file)
    again = json.loads(r.ask("POST", "/meta/data-deletion", form(value))[2])
    assert again == answer                                          # a repeated delivery changes nothing
    assert r.r.requests.q("SELECT signed_request s FROM requests")[0]["s"] is None


def test_the_pauses_grow_and_other_requests_wait_too(world, monkeypatch):
    a = world.instance("anna", IG_A)
    now = [time.time()]
    r = world.start({"anna": a}, clock=lambda: now[0])
    calls = []

    def refused(self, method, path, *args, **kwargs):
        calls.append(path)
        raise ConnectionRefusedError
    monkeypatch.setattr(router_module.Instance, "call", refused)
    for person in (PERSON, ONLY_B):
        assert r.ask("POST", "/meta/data-deletion", form(signed(person, secret=SECRET)))[0] == 200
    pauses = []
    for _ in range(9):
        r.r.deliver()
        due = {row["due_at"] for row in r.r.requests.q("SELECT due_at FROM parts")}
        assert len(due) == 1
        pauses.append(round(due.pop() - now[0]))
        now[0] += pauses[-1]
    assert pauses == [30, 60, 120, 240, 480, 960, 1920, 3600, 3600] and len(calls) == 9     # one try for both


def test_a_person_nobody_knows_and_an_unknown_code(two):
    code = json.loads(two.router.ask("POST", "/meta/data-deletion", form(signed(PERSON, secret=SECRET)))[2])[
        "confirmation_code"]
    two.router.r.deliver()
    two.a.drain()
    assert b"in progress" in two.router.ask("GET", f"/meta/deletion-status?code={code}")[2]
    two.b.drain()
    assert b"holds no data" in two.router.ask("GET", f"/meta/deletion-status?code={code}")[2]
    for wrong in ("0" * 32, "", "x", code.upper()):
        assert two.router.ask("GET", f"/meta/deletion-status?code={wrong}")[0] == 404


def test_deauthorize_reaches_the_owner_only_and_nothing_is_kept(two):
    two.b.c._grant = two.b.c.grant.__class__(**{**two.b.c.grant.__dict__, "user_ids": (IG_B,)})
    now = int(time.time()) + 100
    assert two.router.ask("POST", "/meta/deauthorize", form(signed(IG_A, secret=SECRET, issued_at=now)))[::2] == (
        200, b'{"ok": true}')
    two.router.r.deliver()
    two.a.drain()
    two.b.drain()
    assert two.a.c.grant is None and two.b.c.grant.ig_user_id == IG_B
    assert two.router.r.requests.q("SELECT 1 FROM requests") == two.router.r.requests.q("SELECT 1 FROM parts") == []


def test_forged_forms_are_refused(two):
    for path in ("/meta/data-deletion", "/meta/deauthorize"):
        assert two.router.ask("POST", path, form(signed(PERSON, secret="wrong")))[0] == 403
        assert two.router.ask("POST", path, b"\xff")[0] == 403
        assert two.router.ask("POST", path, b"")[0] == 403
        assert two.router.ask("POST", path, form(signed("abc", secret=SECRET)))[0] == 400
    assert two.router.r.requests.q("SELECT 1 FROM requests") == []


def test_a_form_does_not_go_to_a_port_that_is_not_an_instance_of_the_router(world):
    """Messenger and WhatsApp stop sending on any deauthorization, and a wrong port may be anything."""
    other = world.instance("other", IG_A, router_name="")
    r = world.start({"other": other})
    assert r.ask("POST", "/meta/deauthorize", form(signed(IG_A, secret=SECRET)))[0] == 200
    r.r.deliver()
    assert other.store.q("SELECT 1 FROM jobs WHERE kind='meta_request'") == []
    assert len(r.r.requests.q("SELECT 1 FROM parts WHERE status='waiting' AND attempts=1")) == 1


def test_a_removed_instance_is_given_up_after_a_day(world, caplog):
    a, b = world.instance("anna", IG_A), world.instance("boris", IG_B)
    now = [time.time()]
    r = world.start({"anna": a, "boris": b}, clock=lambda: now[0])
    b.down()
    code = json.loads(r.ask("POST", "/meta/data-deletion", form(signed(PERSON, secret=SECRET)))[2])["confirmation_code"]
    gone = r.r.instances.pop("boris")
    r.r.deliver()
    a.drain()
    now[0] += 80000
    r.r.instances["boris"] = gone                                   # it was a mistake, the clock starts again
    r.r.deliver()
    del r.r.instances["boris"]
    for wait, text in ((0, b"in progress"), (80000, b"in progress"), (6401, b"completed")):
        now[0] += wait
        r.r.deliver()
        assert text in r.ask("GET", f"/meta/deletion-status?code={code}")[2]
    assert "boris was removed" in caplog.text
    assert r.r.requests.q("SELECT signed_request s FROM requests")[0]["s"] is None


def test_a_full_disk_answers_503(two, monkeypatch):
    def broken(*args):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(two.router.r.requests, "add", broken)
    assert two.router.ask("POST", "/meta/data-deletion", form(signed(PERSON, secret=SECRET)))[0] == 503


# ------------------------------------------------------------------------------------------------ identity
def question(name="anna", *, at=None, nonce="0" * 32, secret=SECRET):
    at = int(time.time()) if at is None else at
    return json.dumps({"timestamp": at, "nonce": nonce,
                       "signature": identity_signature(secret, name, at, nonce)}).encode()


def test_the_identity_is_told_only_to_the_router(world):
    a = world.instance("anna", IG_A)

    def ask(body, port=a.port):
        status, headers, raw = request(port, "POST", "/router/identity", body)
        return status, {k: v for k, v in headers.items() if k != "Date"}, raw
    unknown = {k: v for k, v in request(a.port, "POST", "/nothing/here", b"{}")[1].items() if k != "Date"}
    status, _, raw = ask(question())
    assert status == 200 and json.loads(raw) == {"user_ids": [IG_A, "9912345678901234"]}
    now = int(time.time())
    refused = [question(), question(nonce="1" * 32, at=now - 70), question(nonce="1" * 32, at=now + 70),
               question(nonce="1" * 32, secret="wrong"), question("boris", nonce="1" * 32), b"", b"{}", b"[]", b"\xff",
               b"[" * 5000, question(nonce="short"), json.dumps({"timestamp": now, "nonce": "1" * 32,
                                                                 "signature": "é"}).encode(),
               json.dumps({"timestamp": True, "nonce": "1" * 32, "signature": "x"}).encode()]
    for body in refused:
        assert ask(body) == (401, unknown, b""), body
    assert request(a.port, "GET", "/router/identity")[0] == 403
    assert ask(question(nonce="1" * 32))[0] == 200                  # none of the refused ones used up the number

    plain = world.instance("plain", IG_B, router_name="")
    assert ask(question("", nonce="2" * 32), plain.port)[0] == ask(question("plain"), plain.port)[0] == 401


def test_an_instance_whose_account_is_not_known_yet_says_so(world):
    a = world.instance("anna", IG_A, connected=False)
    assert json.loads(request(a.port, "POST", "/router/identity", question())[2]) == {"user_ids": []}
    a.c._damaged = True
    assert request(a.port, "POST", "/router/identity", question(nonce="1" * 32))[0] == 503


def test_without_a_router_the_state_and_the_status_stay_as_they_were(world):
    a, plain = world.instance("anna", IG_A, connected=False), world.instance("plain", IG_B, connected=False, router_name="")
    assert "." not in state_of(plain.c.start(plain.token_id))
    codes = [[p["code"] for p in one.c.status()["problems"]] for one in (a, plain)]
    assert "webhook_not_verified" not in codes[0] and "webhook_not_verified" in codes[1]


# ------------------------------------------------------------------------------------------------ settings
BASE = 'listen_port = 8700\npublic_url = "https://bot.example.com"\napp_id = "100000000000001"\n'


def one(name="anna", port=8711, more=""):
    return f'[[instance]]\nname = "{name}"\nport = {port}\n{more}'


def test_settings(tmp_path):
    config = parse_config(BASE + one() + one("boris-2", 8713), tmp_path)
    assert config.instances == (("anna", 8711), ("boris-2", 8713)) and config.credentials_dir == tmp_path / "credentials"
    for wrong in (one("Anna"), one("a" * 33), one("a.b"), one(""), one() + one(port=8713), one() + one("boris"),
                  one(port=8700), one(port=0), one(port="true"), one(port='"8711"'), one(more='host = "10.0.0.1"\n'),
                  'listen_host = "0.0.0.0"\n', "instance = 5\n", "[[instance]]\nname = 'a'\n"):
        with pytest.raises(RouterError):
            parse_config(BASE + wrong, tmp_path)
    with pytest.raises(ValueError):
        parse_config(BASE.replace("https", "http"), tmp_path)


def test_router_name_in_account_toml(tmp_path):
    path = tmp_path / "account.toml"
    text = 'name = "a"\napp_id = "100000000000001"\nlogin = "instagram"\n'
    path.write_text(text, encoding="utf-8")
    assert load_account(path).router_name == ""
    path.write_text(text + 'router_name = "anna"\n', encoding="utf-8")
    assert load_account(path).router_name == "anna"
    for wrong in ('"a.b"', '"A"', "5", '"a\\n"'):
        path.write_text(text + f"router_name = {wrong}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="router_name"):
            load_account(path)
    path.write_text('name = "a"\nchannel = "messenger"\naccount_id = "100200300"\nrouter_name = "a"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="router_name"):
        load_account(path)


def test_a_changed_file_adds_an_instance_without_a_restart(world, monkeypatch, caplog):
    monkeypatch.setattr(router_module, "WATCH_EVERY_S", 0.05)
    a, b = world.instance("anna", IG_A), world.instance("boris", IG_B)
    path = world.tmp / "router.toml"
    path.write_text(BASE + one("anna", a.port), encoding="utf-8")
    r = Router(load_config(path), Secrets("", SECRET, VERIFY), path=path)
    watching = threading.Thread(target=r.watch, daemon=True)
    watching.start()
    try:
        assert wait_for(lambda: r.instances["anna"].ids)
        kept = r.instances["anna"]
        path.write_text(BASE + "[[instance]]\nname = 5\n", encoding="utf-8")
        assert wait_for(lambda: "has a mistake" in caplog.text) and list(r.instances) == ["anna"]
        path.write_text(BASE + one("anna", a.port) + one("boris", b.port), encoding="utf-8")
        assert wait_for(lambda: "boris" in r.instances and IG_B in r.instances["boris"].ids)
        assert r.instances["anna"] is kept
        body = envelope(entry(IG_B, "x", "c1"))
        assert r.webhook(body, sign(body)) == 200 and len(b.bodies()) == 1
    finally:
        r.close()
        watching.join(5)
        r.requests.close()


# ------------------------------------------------------------------------------------------------ the commands
@pytest.fixture
def folder(tmp_path, monkeypatch):
    for name in ("STATE_DIRECTORY", "RUNTIME_DIRECTORY", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "credentials").mkdir()
    (tmp_path / "credentials/app_secret").write_text(SECRET, encoding="utf-8")
    (tmp_path / "credentials/verify_token").write_text(VERIFY, encoding="utf-8")
    path = tmp_path / "router.toml"
    path.write_text("# mine\n" + BASE, encoding="utf-8", newline="\n")
    return path


def test_router_add_creates_an_instance(folder, capsys):
    assert cli.main(["router", "add", "anna", "--config", str(folder), "--panel-url", "https://anna.example.com",
                     "--username", "anna.shop"]) == 0
    assert cli.main(["router", "--config", str(folder), "add", "boris"]) == 0
    printed = capsys.readouterr()
    text = folder.read_text(encoding="utf-8")
    assert text.startswith("# mine\n" + BASE)
    (anna, port), (boris, port_b) = load_config(folder).instances
    assert (anna, boris) == ("anna", "boris") and port_b not in (port, port + 1)
    root = folder.parent / "instances" / "anna"
    acc = load_account(root / "account.toml")
    assert (acc.name, acc.router_name, acc.login, acc.app_id) == ("anna", "anna", "instagram", "100000000000001")
    assert (acc.public_url, acc.panel_url, acc.username) == (PUBLIC, "https://anna.example.com", "anna.shop")
    assert (acc.listen_host, acc.listen_port, acc.control.host, acc.control.port) == (
        "127.0.0.1", port, "127.0.0.1", port + 1)
    secrets = load_secrets(str(root / "credentials"), require_token=False)
    assert secrets.app_secret == SECRET and secrets.access_token == "" and secrets.panel_secret == ""
    assert "dmtrigger@anna" in printed.out and "token create owner" in printed.out
    for secret in (SECRET, VERIFY, secrets.verify_token):
        assert secret not in printed.out + printed.err + text
    assert not list(folder.parent.glob("*.lock"))
    if os.name == "posix":
        assert (root / "credentials").stat().st_mode & 0o777 == 0o700 and root.stat().st_mode & 0o777 == 0o755


def test_router_add_hands_on_the_configuration_of_the_unified_login(folder):
    folder.write_text(BASE + 'config_id = "1200000000000001"\n', encoding="utf-8", newline="\n")
    assert cli.main(["router", "add", "anna", "--config", str(folder)]) == 0
    acc = load_account(folder.parent / "instances" / "anna" / "account.toml")
    assert (acc.login, acc.config_id, acc.graph_host) == ("unified", "1200000000000001", "https://graph.facebook.com")
    folder.write_text(BASE + 'config_id = "x"\n', encoding="utf-8", newline="\n")
    assert cli.main(["router", "add", "boris", "--config", str(folder)]) == 1


def test_router_add_refuses_an_existing_name(folder, capsys):
    assert cli.main(["router", "add", "anna", "--config", str(folder)]) == 0
    before = folder.read_bytes(), (folder.parent / "instances/anna/account.toml").read_bytes()
    assert cli.main(["router", "add", "anna", "--config", str(folder)]) == 1
    assert "already" in capsys.readouterr().out
    assert before == (folder.read_bytes(), (folder.parent / "instances/anna/account.toml").read_bytes())
    folder.write_text(BASE, encoding="utf-8", newline="\n")                 # taken out of the file, the folder is still there
    assert cli.main(["router", "add", "anna", "--config", str(folder)]) == 1
    assert folder.read_text(encoding="utf-8") == BASE


@pytest.mark.parametrize("flags", [["../x"], ["An"], ["a", "--panel-url", "javascript:x"], ["a", "--username", 'a"b']])
def test_router_add_with_bad_values_leaves_nothing(folder, flags):
    before = folder.read_bytes()
    assert cli.main(["router", "add", *flags, "--config", str(folder)]) == 1
    assert folder.read_bytes() == before
    assert not (folder.parent / "instances").exists() or not list((folder.parent / "instances").iterdir())


def test_a_failure_at_the_end_takes_the_new_folder_back(folder, monkeypatch):
    def broken(*args):
        raise PermissionError(13, "no", "router.toml")
    monkeypatch.setattr(router_module, "_replace_text", broken)
    before = folder.read_bytes()
    assert cli.main(["router", "add", "anna", "--config", str(folder)]) == 1
    assert folder.read_bytes() == before and list((folder.parent / "instances").iterdir()) == []


def test_the_router_command_serves_until_it_is_told_to_stop(folder, monkeypatch):
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda number, handler: handlers.__setitem__(number, handler))
    with router_module.socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    folder.write_text(BASE.replace("8700", str(port)), encoding="utf-8")
    result = []
    thread = threading.Thread(target=lambda: result.append(cli.main(["router", "--config", str(folder)])), daemon=True)
    thread.start()

    def alive():
        try:
            return request(port, "GET", "/health")[0] == 200
        except OSError:
            return False
    assert wait_for(alive) and (folder.parent / "router-state/requests.db").is_file()
    handlers[signal.SIGTERM]()
    thread.join(10)
    assert result == [0]


def test_the_unit_is_as_strict_as_the_one_of_an_instance():
    from pathlib import Path
    deploy = Path(__file__).resolve().parents[1] / "deploy"
    ours = set((deploy / "dmtrigger-router.service").read_text(encoding="utf-8").splitlines())
    theirs = (deploy / "dmtrigger@.service").read_text(encoding="utf-8").split("# hardening\n")[1].split("\n[Install]")[0]
    own = {"SystemCallFilter=chown fchown fchownat lchown", "TasksMax=192"}
    assert {line for line in theirs.splitlines() if line and line[0] != "#"} - own <= ours
    assert "DynamicUser=yes" in ours and "IPAddressDeny=any" in ours
