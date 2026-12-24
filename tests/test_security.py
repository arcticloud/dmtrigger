"""Regression tests for the security review. Loopback sockets and fake transports only."""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from dmtrigger import admin, analytics, api, api_tokens, broadcasts, contact_csv, contacts, flow_defs, outbound_http, worker
from dmtrigger.config import Limits, load_account
from dmtrigger.erasure import erase_contact
from dmtrigger.http_limits import BoundedHTTPServer
from dmtrigger.inbox import list_threads
from dmtrigger.store import Store

from conftest import USER, comment_env, dm_env, feed, make_spec
from test_connection import IG, connect, form, make, seed_contacts, served, signed, state_of  # noqa: F401
from test_erasure import SECRETS, everything, fill


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "security.db")
    yield store
    store.close()


@pytest.fixture
def serve():
    """Run a server in the background and return its port."""
    running = []

    def start(server):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        running.append((server, thread))
        return server.server_address[1]

    yield start
    for server, thread in running:
        server.shutdown()
        server.server_close()
        thread.join(5)


def fetch(port, request: str, timeout=5):
    """Send raw request text; return (status, lowercase headers, body)."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(request.encode("latin-1"))
        raw = b""
        while chunk := sock.recv(65536):
            raw += chunk
    head, _, body = raw.partition(b"\r\n\r\n")
    first, *lines = head.decode("latin-1").split("\r\n")
    headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines)}
    return int(first.split()[1]), headers, body


# ------------------------------------------------------------------ panel headers
def test_panel_and_api_carry_browser_protections(db, serve, tmp_path):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (root / "assets" / "index-Dx3_kP-9.js").write_text("1", encoding="utf-8")
    (root / "assets" / "logo.svg").write_text("<svg/>", encoding="utf-8")
    port = serve(api.make_server("127.0.0.1", 0, store=db, wake=lambda: None, static_dir=root, routes=[
        api.Route("GET", "/api/v1/x", "read", lambda req: api.json_ok({"private": 1}))]))
    token = api_tokens.create_token(db, "t", ["read"], now=1.0)["token"]

    seen = {}
    for name, path in {"page": "/", "spa": "/flows/one", "asset": "/assets/index-Dx3_kP-9.js",
                       "plain": "/assets/logo.svg", "missing": "/assets/none-Dx3_kP-9.js",
                       "api": "/api/v1/x"}.items():
        seen[name] = fetch(port, f"GET {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n\r\n")
    malformed = fetch(port, "BREW / HTTP/1.1\r\nHost: x\r\n\r\n")

    for status, headers, _ in [*seen.values(), malformed]:
        policy = dict(part.strip().partition(" ")[::2] for part in headers["content-security-policy"].split(";"))
        assert policy["default-src"] == "'none'" and policy["frame-ancestors"] == "'none'"
        assert policy["script-src"] == policy["connect-src"] == policy["style-src"] == "'self'"
        assert "https:" in policy["img-src"] and policy["style-src-attr"] == "'unsafe-inline'"
        assert policy["base-uri"] == "'none'"
        assert headers["x-frame-options"] == "DENY" and headers["referrer-policy"] == "no-referrer"
        assert headers["x-content-type-options"] == "nosniff"
    cache = {name: headers.get("cache-control") for name, (_, headers, _) in seen.items()}
    assert cache == {"page": "no-cache", "spa": "no-cache", "plain": "no-cache",
                     "asset": "public, max-age=31536000, immutable",
                     "missing": None, "api": "no-store"}


def test_the_panel_keeps_its_files_to_itself_and_asks_for_https_when_it_has_it(db, serve, tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    seen = {}
    for address in ("https://panel.example.com", "http://127.0.0.1:8702", ""):
        port = serve(api.make_server("127.0.0.1", 0, store=db, wake=lambda: None, static_dir=tmp_path,
                                     panel_url=address))
        status, headers, _ = fetch(port, "GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assert status == 200 and headers["cross-origin-resource-policy"] == "same-origin"
        seen[address] = headers.get("strict-transport-security")
    assert seen == {"https://panel.example.com": "max-age=31536000", "http://127.0.0.1:8702": None, "": None}


# ------------------------------------------------------------------ slow and idle clients
def webhook_server(**kw):
    from dmtrigger import webhook

    return webhook.make_server("127.0.0.1", 0, app_secret="s", verify_token="v",
                               ingest=lambda raw: True, wake=lambda: None, **kw)


def drip(port, seconds):
    """Send one header byte at a time; return how long the server kept the connection."""
    started = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"GET / HTTP/1.1\r\nX-Slow: ")
        sock.settimeout(0.05)
        while time.monotonic() - started < seconds:
            try:
                sock.sendall(b"a")
                if sock.recv(1) == b"":
                    break
            except TimeoutError:
                continue
            except OSError:
                break
    return time.monotonic() - started


def test_api_limits_the_total_time_for_request_headers(db, serve, monkeypatch):
    monkeypatch.setattr(api, "READ_TIMEOUT", 0.4)
    port = serve(api.make_server("127.0.0.1", 0, store=db, wake=lambda: None))
    assert drip(port, 4) < 2
    assert fetch(port, "GET /health HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 200


def test_webhook_limits_the_total_time_for_request_headers(serve, monkeypatch):
    from dmtrigger import webhook

    monkeypatch.setattr(webhook, "READ_DEADLINE_S", 0.4)
    port = serve(webhook_server())
    assert drip(port, 4) < 2
    assert fetch(port, "GET /health HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 200


def test_webhook_caps_idle_connections(serve, monkeypatch):
    from dmtrigger import webhook

    monkeypatch.setattr(webhook, "READ_DEADLINE_S", 1.5)
    port = serve(webhook_server())
    before = threading.active_count()
    idle = []
    try:
        for _ in range(90):
            idle.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        time.sleep(0.4)
        assert threading.active_count() - before <= BoundedHTTPServer.max_connections < len(idle)
    finally:
        for sock in idle:
            sock.close()
    time.sleep(0.3)
    assert fetch(port, "GET /health HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 200


# --------------------------------------------------------------- opt-out and account pauses
def test_stop_is_honoured_when_the_message_id_is_too_long_to_store(env):
    admin.word_add(env.store, make_spec("mk", "MACTOOL"), now=env.clock())
    feed(env, dm_env("hello", mid="d1"))
    feed(env, dm_env("STOP", mid="m" * 300))
    feed(env, dm_env("MACTOOL", mid="d2"))
    env.drain()
    with env.store.tx() as c:
        assert contacts.opted_out(c, USER)
    assert env.meta.posts() == []


def caption_lookups(env, answer):
    plain, asked = env.meta.__call__, []

    def transport(method, url, headers, body):
        if "fields=caption" in url:
            asked.append(url)
            return answer
        return plain(method, url, headers, body)

    env.engine.graph.transport = transport
    return asked


def test_caption_lookup_waits_while_the_account_is_paused(env):
    admin.word_add(env.store, make_spec("mk", "MACTOOL"), now=env.clock())
    asked = caption_lookups(env, (200, {}, b'{"caption": "Comment \\"MACTOOL\\" for it"}'))
    with env.store.tx() as c:
        Store.set_state(c, "pause_all_until", env.clock() + 600)
    feed(env, comment_env("nice one", cid="c1", user="u1", media="M1"))
    env.engine.process_inbox()
    assert asked == []
    env.clock.advance(601)
    feed(env, comment_env("nice one", cid="c2", user="u2", media="M1", at=int(env.clock())))
    env.engine.process_inbox()
    assert len(asked) == 1


def test_caption_lookup_rate_limit_pauses_the_account_and_is_not_repeated(env):
    admin.word_add(env.store, make_spec("mk", "MACTOOL"), now=env.clock())
    asked = caption_lookups(env, (400, {}, b'{"error": {"code": 4, "message": "limit"}}'))
    for n in range(5):
        feed(env, comment_env("nice one", cid=f"c{n}", user=f"u{n}", media="M1"))
    env.engine.process_inbox()
    assert len(asked) == 1
    assert env.store.get_state("pause_all_until", 0) > env.clock()


def test_failed_caption_lookup_backs_off(env):
    admin.word_add(env.store, make_spec("mk", "MACTOOL"), now=env.clock())
    asked = caption_lookups(env, (500, {}, b'{"error": {"code": 2, "message": "down"}}'))
    for n in range(5):
        feed(env, comment_env("nice one", cid=f"c{n}", user=f"u{n}", media=f"M{n}"))
    env.engine.process_inbox()
    assert len(asked) == 1


# --------------------------------------------------------------- automation volume per person
def publish(env, flow_id, nodes, triggers=(), *, create=True):
    flow_defs.save_flow(env.store, {
        "schema": 1, "id": flow_id, "name": flow_id, "entry": "start", "triggers": list(triggers),
        "nodes": {"start": {"type": "start", "next": "a"}, **nodes, "end": {"type": "end"}},
    }, create=create, now=env.clock())
    flow_defs.publish(env.store, flow_id, now=env.clock())


def say(text):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], "next": "end"}


def dm_posts(env):
    return [body for _, body in env.meta.posts() if "message" in body]


def test_a_looping_flow_cannot_flood_a_silent_person(env):
    publish(env, "loop", {"a": {**say("again"), "next": "wait"},
                          "wait": {"type": "delay", "seconds": 0, "next": "a"}},
            [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}])
    feed(env, dm_env("go", mid="d1"))
    env.drain(400)
    assert len(dm_posts(env)) == 20
    assert env.store.q1("SELECT state FROM flow_runs")["state"] == "failed"

    env.clock.advance(60)                                   # an answer opens a new allowance
    feed(env, dm_env("go", mid="d2", ts=int(env.clock() * 1000)))
    env.drain(400)
    assert len(dm_posts(env)) == 40


def test_two_bots_cannot_keep_answering_each_other(env):
    publish(env, "fallback", {"a": say("hi")}, [{"id": "t", "type": "default_reply"}])
    for n in range(60):
        env.clock.advance(2)
        feed(env, dm_env(f"auto {n}", mid=f"d{n}", ts=int(env.clock() * 1000)))
        env.drain()
    assert len(dm_posts(env)) == 30
    env.clock.advance(3601)
    feed(env, dm_env("hello again", mid="late", ts=int(env.clock() * 1000)))
    env.drain()
    assert len(dm_posts(env)) == 31


def test_flows_that_start_each_other_do_not_multiply(env):
    for name in ("f1", "f2", "f3"):
        publish(env, name, {"a": say("hi")})                # a flow can start only the ones that exist already
    for name in ("f1", "f2", "f3"):
        publish(env, name, {"a": {"type": "action", "next": "end", "actions": [
            {"type": "start_flow", "flow_id": other} for other in ("f1", "f2", "f3")]}},
            [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}] if name == "f1" else [], create=False)
    feed(env, dm_env("go", mid="d1"))
    env.drain(3000)
    assert env.store.q1("SELECT count(*) n FROM flow_runs")["n"] == 30


# --------------------------------------------------------------- Meta callbacks and account changes
def test_a_deletion_request_cannot_be_repeated_by_changing_the_form(make):
    env = make()
    connect(env)
    seed_contacts(env, 1)
    body = form(signed("500000"))
    first = env.c.data_deletion(body)
    env.drain()
    env.clock.advance(60)
    env.engine.ingest(json.dumps(dm_env("hi again", user="500000", ts=int(env.clock() * 1000))).encode())
    env.drain()
    assert env.c.data_deletion(body + b"&x=1").body == first.body
    env.drain()
    assert env.store.q1("SELECT 1 FROM contacts WHERE igsid='500000'"), "the person came back after the erasure"


def test_a_late_owner_deletion_keeps_the_new_connection(make):
    env = make()
    connect(env)
    seed_contacts(env, 2)
    requested = int(env.clock()) + 10
    env.clock.advance(3600)
    connect(env)                                            # the owner has signed in again since
    env.engine.ingest(json.dumps(dm_env("hi", user="600000", ts=int(env.clock() * 1000) + 1000)).encode())
    env.clock.advance(5)
    env.drain()
    env.c.data_deletion(form(signed(issued_at=requested)))
    env.drain()
    assert env.c.status()["connected"]
    assert [r["igsid"] for r in env.store.q("SELECT igsid FROM contacts")] == ["600000"]


def switch_account(env, **start):
    env.c.disconnect()
    env.meta.user_id, env.meta.username, env.meta.token = "17841400000000002", "other", "other-token"
    return env.c.callback({"state": state_of(env.c.start(env.token_id, **start)), "code": "auth-code"}).location


def rows(env, *tables):
    return {table: env.store.q1(f"SELECT COUNT(*) n FROM {table}")["n"] for table in tables}


ACCOUNT_DATA = ("contacts", "contact_tags", "contact_fields", "contact_optins", "contact_arrivals", "threads", "messages",
                "thread_notes", "flow_runs", "run_buttons", "sequence_subscriptions", "flows", "comment_claims", "jobs",
                "sends", "seen_events", "inbox", "media_home")


def test_another_account_is_not_connected_while_old_data_is_there(make):
    env = make()
    connect(env)
    seed_contacts(env, 2)
    before = rows(env, *ACCOUNT_DATA, "events")
    assert env.c.status()["previous_username"] is None
    assert switch_account(env).endswith("connect_error=previous_account_data")
    assert env.c.grant is None and rows(env, *ACCOUNT_DATA, "events") == before
    assert env.c.status()["previous_username"] == "my.brand"
    env.meta.user_id, env.meta.username, env.meta.token = IG, "my.brand", "long-token"
    assert env.c.callback({"state": state_of(env.c.start(env.token_id, erase_previous=True)),
                           "code": "auth-code"}).location.endswith("connected=1")
    assert rows(env, *ACCOUNT_DATA, "events") == before, "the same account keeps everything"
    assert env.c.status()["previous_username"] is None


def test_a_disconnect_drops_the_comments_that_wait(make):
    env = make()
    connect(env)
    with env.store.tx() as c:
        c.execute("INSERT INTO held_comments (comment_id, contact_id, event, next_at, created_at) "
                  "VALUES ('c', '1', '{}', 0, 0)")
    env.c.disconnect()
    assert rows(env, "held_comments") == {"held_comments": 0}


def test_connecting_another_account_erases_the_people_and_keeps_the_setup(make):
    env = make()
    connect(env)
    cast = fill(env)
    feed(env, dm_env("STOP", user="500000", mid="stop", ts=int(env.clock() * 1000)))
    feed(env, comment_env("гайд", cid="late", user="500001"))
    env.engine.process_inbox()                              # its greeting is still queued
    setup = ("words", "flow_defs", "flow_versions", "tags", "custom_fields", "sequences", "sequence_steps", "broadcasts",
             "api_tokens")
    kept, newest, sent = rows(env, *setup), env.store.q1("SELECT MAX(id) n FROM events")["n"], len(env.meta.graph.posts())
    assert switch_account(env, erase_previous=True).endswith("connected=1")
    env.drain()
    assert set(rows(env, *ACCOUNT_DATA).values()) == {0} and rows(env, *setup) == kept
    assert len(env.meta.graph.posts()) == sent and broadcasts.get_broadcast(env.store, cast)["status"] != "running"
    events = env.store.q("SELECT id, type, contact_id FROM events")
    assert [(row["type"], row["contact_id"]) for row in events] == [("account_changed", None)]
    assert events[0]["id"] > newest, "event streams go on from a higher id"
    dump = everything(env.store)
    assert [secret for secret in (*SECRETS, "500000", "500001", "my.brand") if secret in dump] == []
    assert env.store.q("PRAGMA foreign_key_check") == [] and env.c.status()["previous_username"] is None
    with env.store.tx() as c:                               # ids are per account, yet a STOP is never forgotten
        contacts.ensure_contact(c, "500000", now=env.clock())
        assert contacts.opted_out(c, "500000")


def test_switching_accounts_during_a_send_does_not_bring_anybody_back(make):
    env = make()
    connect(env)
    admin.word_add(env.store, make_spec(), now=env.clock())
    plain, switched = env.engine.graph.transport, []

    def transport(method, url, headers, body):
        if method == "POST" and url.endswith("/messages") and not switched:
            switched.append(switch_account(env, erase_previous=True))
        return plain(method, url, headers, body)

    env.engine.graph.transport = transport
    feed(env, comment_env("гайд", user="500000"))
    env.drain()
    env.clock.advance(3600)
    env.drain()
    assert switched[0].endswith("connected=1") and "500000" not in everything(env.store)
    assert env.store.q("SELECT 1 FROM jobs WHERE status IN ('pending', 'sending')") == []


def test_a_token_file_of_another_account_does_not_mix_the_data(make, tmp_path):
    env = make()
    connect(env)
    seed_contacts(env, 1)
    env.c.disconnect()
    env.store.close()
    env.meta.user_id, env.meta.username = "17841400000000002", "other"
    env = make(token="other-token", meta=env.meta, clock=env.clock)
    env.drain()
    status = env.c.status()
    assert not status["connected"] and status["previous_username"] == "my.brand"
    assert "previous_account_data" in [problem["code"] for problem in status["problems"]]
    assert rows(env, "contacts") == {"contacts": 1}


def test_start_says_what_will_be_erased(served):
    connect(served)
    seed_contacts(served, 1)
    served.c.disconnect()
    for body, status in ((None, 200), (b"{}", 200), (b'{"erase_previous": true}', 200), (b'{"erase_previous": 1}', 422),
                         (b'{"other": true}', 422), (b"[]", 422), (b"{", 400)):
        code, _, raw = served.api("POST", "/start", "admin", body)
        assert code == status, body
        if code == 200:
            data = json.loads(raw)["data"]
            assert data["previous_username"] == "my.brand"
            assert data["erase_previous"] is (body is not None and b"true" in body)


# --------------------------------------------------------------- erased people stay erased
@pytest.mark.parametrize("answer", [True, 500])
def test_erasure_during_a_follower_read_leaves_nothing_behind(env, answer):
    publish(env, "f", {"a": {"type": "condition", "branches": [
        {"when": {"field": "contact.is_follower", "op": "is_true"}, "next": "b"}], "else": "b"}, "b": say("hi")},
        [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}])
    plain = env.meta.__call__

    def transport(method, url, headers, body):
        if method == "GET":
            erase_contact(env.store, USER, now=env.clock())
            if answer == 500:
                return 500, {}, b"{}"
        return plain(method, url, headers, body)

    env.engine.graph.transport = transport
    feed(env, dm_env("go", mid="d1"))
    env.run_for(120)
    assert env.meta.posts() == [] and USER not in everything(env.store)
    assert env.store.q("SELECT 1 FROM jobs WHERE status IN ('pending', 'sending')") == []


def test_an_erased_person_is_not_asked_or_heard_by_an_old_question(env):
    publish(env, "q", {"a": {"type": "question", "text": "email?", "save_to": "contact.email", "format": "email",
                             "timeout_s": 60, "next": "end", "else": "b"}, "b": say("bye")},
            [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}])
    feed(env, dm_env("go", mid="d1"))
    env.drain()
    env.clock.advance(5)
    late = dm_env("me@example.com", mid="d2", ts=int(env.clock() * 1000))
    env.clock.advance(1)
    erase_contact(env.store, USER, now=env.clock())
    feed(env, late)
    env.run_for(120)
    assert len(env.meta.posts()) == 1
    assert env.store.q("SELECT 1 FROM contacts") == env.store.q("SELECT 1 FROM flow_runs") == []
    feed(env, dm_env("new@example.com", mid="d3", ts=int(env.clock() * 1000)))
    env.drain()
    assert env.store.q1("SELECT email FROM contacts")["email"] is None and len(env.meta.posts()) == 1


# --------------------------------------------------------------- queue, network and files
def test_one_broken_run_does_not_block_the_others(env, monkeypatch):
    publish(env, "f", {"a": say("hi")}, [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}])
    feed(env, dm_env("go", user="100001", mid="d1"))
    feed(env, dm_env("go", user="100002", mid="d2"))
    env.engine.process_inbox()
    broken = env.store.q1("SELECT id FROM flow_runs WHERE contact_id='100001'")["id"]
    real = worker.advance

    def advance(c, run_id, *, now):
        if run_id == broken:
            raise KeyError("unexpected")
        real(c, run_id, now=now)

    monkeypatch.setattr(worker, "advance", advance)
    for _ in range(20):
        try:
            env.worker.tick()
        except KeyError:
            pass
    assert [body["recipient"]["id"] for body in dm_posts(env)] == ["100002"]
    row = env.store.q1("SELECT state, error FROM flow_runs WHERE id=?", (broken,))
    assert tuple(row) == ("failed", "internal_error")


@pytest.mark.parametrize("address", [
    "10.0.0.1", "127.0.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fc00::1", "fec0::1",
    "::ffff:10.0.0.1", "::10.0.0.1", "64:ff9b::a00:1", "64:ff9b:1::1", "2002:a00:1::1", "2001:db8::1", "ff02::1"])
def test_outbound_requests_refuse_addresses_that_are_not_public(monkeypatch, address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(family, socket.SOCK_STREAM, 6, "", (address, 443))])
    with pytest.raises(outbound_http.OutboundError, match="not_public"):
        outbound_http._resolve("allowed.example")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_database_is_private_from_the_start(tmp_path):
    before = os.umask(0o022)
    try:
        store = Store(tmp_path / "private.db")
        try:
            modes = {path.name: path.stat().st_mode & 0o077 for path in tmp_path.glob("private.db*")}
        finally:
            store.close()
    finally:
        os.umask(before)
    assert len(modes) == 3 and set(modes.values()) == {0}


# --------------------------------------------------------------- deployment files
ROOT = Path(__file__).resolve().parents[1]


def test_the_container_runs_with_as_little_as_it_needs():
    service = (ROOT / "compose.yaml").read_text(encoding="utf-8").split("\n  init:\n")[0]
    for line in ("read_only: true\n    cap_drop: [ALL]", "no-new-privileges:true", "pids_limit:", "mem_limit:",
                 "max-size:", "/run/dmtrigger:uid=10001,gid=10001,mode=0700"):
        assert line in service, line
    published = re.findall(r"^      - '([^']+:\d+)'$", service, re.M)
    assert published and all(port.startswith("127.0.0.1:") for port in published)


def test_ci_has_read_only_access_and_leaves_no_token_behind():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read\n" in text and "pull_request_target" not in text
    assert text.count("persist-credentials: false") == text.count("actions/checkout@")
    assert text.count("timeout-minutes:") == text.count("runs-on:")
    refs = re.findall(r"uses: \S+@(\S+)", text)
    assert refs and all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs)
    updates = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert re.findall(r"package-ecosystem: (\S+)", updates) == ["github-actions", "npm", "docker"]


# --------------------------------------------------------------- consent in imports
@pytest.mark.parametrize("erased", [False, True])
def test_an_import_never_turns_a_stop_into_consent(env, erased):
    feed(env, dm_env("STOP", mid="d1"))
    env.drain()
    if erased:
        erase_contact(env.store, USER, now=env.clock())
    text = f"id,username,first_name,email,optin,tags,fields\r\n{USER},maya,,,in,[],{{}}\r\n77777,new,,,in,[],{{}}\r\n"
    result = contact_csv.import_contacts(env.store, text, now=env.clock() + 1)
    assert result == {"created": 1 + erased, "updated": 1 - erased, "skipped_consent": [USER]}
    maya, new = (contacts.get_contact(env.store, igsid) for igsid in (USER, "77777"))
    assert (maya["optin"], maya["username"], new["optin"]) == ("out", "maya", "in")


# --------------------------------------------------------------- campaigns and people who wrote
def campaign(env, count):
    for igsid in map(str, range(200000, 200000 + count)):
        with env.store.tx() as c:
            contacts.ensure_contact(c, igsid, action_at=env.clock(), now=env.clock())
            contacts.set_consent(c, igsid, "in", now=env.clock())
    cast = broadcasts.save_broadcast(env.store, {"name": "n", "filters": {"optin": "in"},
                                                 "message": {"text": "news"}}, now=env.clock())
    broadcasts.schedule_broadcast(env.store, cast["id"], at=env.clock(), now=env.clock())


def texts(env):
    return [body["message"].get("text") for body in dm_posts(env)]


def set_limits(env, **values):
    env.engine.lim = env.worker.lim = replace(env.engine.lim, **values)


def test_answers_go_out_before_a_running_campaign(env):
    publish(env, "f", {"a": say("answer")}, [{"id": "t", "type": "dm_keyword", "match": {"equals": ["go"]}}])
    campaign(env, 6)
    while len(texts(env)) < 2:
        env.worker.tick()
    feed(env, dm_env("go", mid="d1", ts=int(env.clock() * 1000)))
    env.drain()
    assert texts(env) == ["news", "news", "answer"] + ["news"] * 4


def test_a_campaign_has_its_own_hourly_cap_and_never_uses_up_the_answers(env):
    set_limits(env, dms_per_hour=3, campaign_dms_per_hour=2)
    publish(env, "f", {"a": say("answer")}, [{"id": "t", "type": "dm_keyword", "match": {"contains": ["go"]}}])
    campaign(env, 5)
    env.drain()
    assert texts(env) == ["news"] * 2
    for n in range(4):
        feed(env, dm_env(f"go {n}", mid=f"d{n}", user=str(300000 + n), ts=int(env.clock() * 1000)))
    env.drain()
    assert texts(env) == ["news"] * 2 + ["answer"] * 3
    env.clock.advance(3601)
    env.drain()
    assert texts(env)[5:] == ["answer"] + ["news"] * 2
    env.clock.advance(86400)
    env.drain()
    assert len(texts(env)) == 8, "a message held back past the 24-hour window is not sent late"
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='expired'")["n"] == 1


def test_a_campaign_that_waits_for_its_cap_is_not_a_backlog(env):
    set_limits(env, campaign_dms_per_hour=1)
    campaign(env, 105)
    env.drain(300)
    env.clock.advance(1000)
    env.drain()
    codes = [json.loads(row["meta"])["code"] for row in env.store.q("SELECT meta FROM events WHERE type='owner_alert'")]
    assert codes == []


@pytest.mark.parametrize("name", ["dms_per_hour", "campaign_dms_per_hour"])
@pytest.mark.parametrize("value", [-1, 1.5, "10", True])
def test_dm_caps_are_checked_when_the_settings_load(name, value):
    with pytest.raises(ValueError, match=name):
        Limits(**{name: value})


# --------------------------------------------------------------- how long personal data stays
def test_housekeeping_forgets_old_messages_and_keeps_numbers_and_open_conversations(env):
    env.engine.acc = replace(env.engine.acc, retention_days=30)
    publish(env, "f", {"a": say("SECRET answer")}, [{"id": "t", "type": "dm_keyword", "match": {"contains": ["go"]}}])
    publish(env, "q", {"a": {"type": "message", "blocks": [{"type": "text", "text": "pick"}, {"type": "buttons", "buttons": [
        {"id": "b", "type": "postback", "title": "Yes", "next": "end"}]}]}},
        [{"id": "t", "type": "dm_keyword", "match": {"contains": ["menu"]}}])
    for user in ("100001", "100002"):
        feed(env, dm_env("go SECRET", user=user, mid="old" + user, ts=int(env.clock() * 1000)))
        env.drain()
    feed(env, dm_env("menu SECRET", user="100002", mid="menu", ts=int(env.clock() * 1000)))
    env.drain()
    env.clock.advance(20 * 86400)
    feed(env, dm_env("still here", user="100002", mid="new", ts=int(env.clock() * 1000)))
    env.drain()
    env.clock.advance(11 * 86400)
    since, until = env.clock() - 40 * 86400, env.clock() + 1
    before = analytics.overview(env.store, since=since, until=until), env.store.q1("SELECT COUNT(*) n FROM sends")["n"]

    env.engine.housekeeping()

    assert (analytics.overview(env.store, since=since, until=until),
            env.store.q1("SELECT COUNT(*) n FROM sends")["n"]) == before
    assert [row["text"] for row in env.store.q("SELECT text FROM messages")] == ["still here"]
    run = env.store.q1("SELECT state, error, data FROM flow_runs WHERE flow_id='q'")
    assert (run["state"], run["error"]) == ("cancelled", "abandoned") and "SECRET" not in run["data"]
    dump = everything(env.store)
    published = "".join(row["spec"] for row in env.store.q("SELECT spec FROM flow_versions"))
    assert dump.count("SECRET") == 2 * published.count("SECRET"), "only the flow itself (draft and version) has the word"
    assert env.store.q("SELECT 1 FROM events WHERE contact_id IS NOT NULL AND at<?", (env.clock() - 30 * 86400,)) == []
    threads = {row["contact"]["id"]: row for row in list_threads(env.store)}
    assert threads["100002"]["last_message"]["text"] == "still here" and threads["100001"]["last_message"] is None


def test_an_open_conversation_keeps_its_last_message(env):
    env.engine.acc = replace(env.engine.acc, retention_days=30)
    for n in range(2):
        feed(env, dm_env(f"question {n}", mid=f"m{n}", ts=int(env.clock() * 1000)))
        env.drain()
    env.clock.advance(31 * 86400)
    with env.store.tx() as c:
        c.execute("UPDATE threads SET updated_at=?", (env.clock() - 86400,))        # an operator worked on it yesterday
    env.engine.housekeeping()
    assert [row["text"] for row in env.store.q("SELECT text FROM messages")] == ["question 1"]


def test_zero_retention_days_keeps_everything(env):
    env.engine.acc = replace(env.engine.acc, retention_days=0)
    feed(env, dm_env("hello", mid="m"))
    env.drain()
    env.clock.advance(5000 * 86400)
    env.engine.housekeeping()
    assert env.store.q1("SELECT text FROM messages")["text"] == "hello"


@pytest.mark.parametrize("value,ok", [("90", True), ("0", True), ("-1", False), ("1.5", False), ("true", False)])
def test_retention_days_setting(tmp_path, value, ok):
    path = tmp_path / "account.toml"
    text = 'name = "a"\nusername = "a"\nig_user_id = "12345"\napp_id = "12345"\n'
    path.write_text(text, encoding="utf-8")
    assert load_account(path).retention_days == 365
    path.write_text(text + f"retention_days = {value}\n", encoding="utf-8")
    if ok:
        assert load_account(path).retention_days == int(value)
    else:
        with pytest.raises(ValueError, match="retention_days"):
            load_account(path)


# --------------------------------------------------------------- the owner's deletion request and a new login
def comment(env, cid, user, media="m1"):
    env.engine.ingest(json.dumps(comment_env("\u0433\u0430\u0439\u0434", cid=cid, user=user, media=media)).encode())
    env.drain()


def direct(env, text, user):
    env.engine.ingest(json.dumps(dm_env(text, mid=f"mid{env.clock():.0f}", user=user, ts=int(env.clock() * 1000))).encode())
    env.drain()


def test_a_late_owner_deletion_removes_only_what_is_older_than_the_new_login(make):
    env = make()
    connect(env)
    seed_contacts(env, 1)                                    # 500000 commented before the new login only
    direct(env, "OLDTEXT", "600000")
    asked_at = int(env.clock())
    env.c.disconnect()
    env.clock.advance(3600)
    connect(env)
    comment(env, "later", "700000")                          # never wrote or pressed anything: no time of a last action
    direct(env, "NEWTEXT", "600000")
    env.c.data_deletion(form(signed(issued_at=asked_at)))
    env.drain()
    assert env.c.status()["connected"]
    assert [row["igsid"] for row in env.store.q("SELECT igsid FROM contacts ORDER BY igsid")] == ["600000", "700000"]
    assert env.store.q1("SELECT 1 FROM comment_claims WHERE igsid='700000'")
    dump = everything(env.store)
    assert "OLDTEXT" not in dump and "NEWTEXT" in dump and "500000" not in dump


def test_people_who_write_after_a_new_login_survive_a_running_owner_deletion(make):
    env = make()
    connect(env)
    seed_contacts(env, 60)                                   # more than one step
    env.c.data_deletion(form(signed(issued_at=int(env.clock()) + 1)))
    assert env.c.run_request() and env.c.grant is None       # disconnected, the first people are erased
    env.clock.advance(3600)
    connect(env)
    env.engine.ingest(json.dumps(dm_env("NEWTEXT", mid="n", user="900000", ts=int(env.clock() * 1000))).encode())
    env.engine.process_inbox()
    env.drain()
    assert env.c.status()["connected"]
    assert [row["igsid"] for row in env.store.q("SELECT igsid FROM contacts")] == ["900000"]
    assert "NEWTEXT" in everything(env.store)


def test_an_owner_deletion_disconnects_after_a_crash_before_the_disconnect(make, monkeypatch):
    env = make()
    connect(env)
    seed_contacts(env, 1)
    drop, calls = env.c._drop, []

    def crash_once():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk")
        drop()
    monkeypatch.setattr(env.c, "_drop", crash_once)
    env.c.data_deletion(form(signed(issued_at=int(env.clock()) + 1)))
    env.drain()
    env.clock.advance(3600)
    env.drain()
    assert env.c.grant is None and env.store.q("SELECT 1 FROM contacts") == []


# ------------------------------------------------------------------ STOP and API keys
def test_an_api_key_cannot_turn_a_stop_back_into_consent(make, serve):
    from dmtrigger.api_contacts import contact_routes

    env = make()
    connect(env)
    env.engine.ingest(json.dumps(dm_env("STOP", ts=int(env.clock() * 1000))).encode())
    env.engine.process_inbox()
    port = serve(api.make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, routes=contact_routes()))
    token = api_tokens.create_token(env.store, "helper", ["operator", "write"], now=1.0)["token"]

    def call(method, path, payload):
        body = json.dumps(payload)
        status, _, raw = fetch(port, f"{method} /api/v1/contacts{path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "
                                     f"{token}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                                     f"Connection: close\r\n\r\n{body}")
        return status, json.loads(raw)

    status, answer = call("PATCH", f"/{USER}", {"optin": "in", "first_name": "Eve"})
    assert (status, answer["error"]["code"]) == (409, "conflict")
    person = contacts.get_contact(env.store, USER)
    assert (person["optin"], person["first_name"]) == ("out", None)
    assert call("PATCH", f"/{USER}", {"first_name": "Eve"})[0] == 200

    assert erase_contact(env.store, USER, now=env.clock())
    assert call("POST", "", {"id": USER, "optin": "in"})[0] == 409
    assert contacts.get_contact(env.store, USER) is None
    status, answer = call("POST", "", {"id": USER})
    assert (status, answer["data"]["optin"]) == (201, "out")
