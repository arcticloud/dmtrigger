"""The layer between the core and a messenger, on a made-up channel without a window and with odd ids."""
import http.client
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin, channels, events
from dmtrigger.channels import refs
from dmtrigger.channels.base import Channel, NotSent, Result
from dmtrigger.config import CHANNELS, Secrets, load_account, load_secrets
from dmtrigger.contacts import ensure_contact
from dmtrigger.erasure import erase_contact
from dmtrigger.inbox import list_threads
from dmtrigger.meta import Graph
from dmtrigger.webhook import make_server
from dmtrigger.window import DM_WINDOW, NO_WINDOW, dm_window


class Pigeon(Channel):
    name = "telegram"
    dm_window = NO_WINDOW
    needs_app_secret = False
    DRY = {"fine": True}

    def __init__(self, *a):
        self.acknowledged, self.starts = [], []
        super().__init__(*a)

    def verify(self, headers, raw):
        return headers.get("X-Pigeon") == self.verify_token

    def handshake(self, query):
        return None

    def parse(self, envelope, account_id):
        who = refs.contact_id(self.store, envelope["from"], envelope["roof"])
        if "tap" in envelope:
            return [events.Postback(envelope["id"], who, refs.expand(self.store, envelope["tap"]), envelope["at"])]
        return [events.DirectText(envelope["id"], who, envelope["text"], envelope["at"],
                                  username=envelope.get("nick"), first_name=envelope.get("name"))]

    def received(self, envelope):
        self.acknowledged.append(envelope)

    def start(self):
        self.starts.append(1)
        return len(self.starts) > 1

    def classify(self, status, payload, headers, *, sends):
        if status == 429:
            return Result("rate_limit", status, retry_after=payload["wait"])
        return Result("ok" if payload.get("fine") else "permanent", status, data=payload)

    def _fly(self, contact, **body):
        return self.request("POST", "https://pigeon.example/fly", body={"roof": refs.address(self.store, contact), **body})

    def dm_text(self, contact, text):
        return self._fly(contact, text=text)

    def dm_buttons(self, contact, text, buttons):
        return self._fly(contact, text=text, buttons=[
            {**b, "payload": refs.shorten(self.store, b["payload"])} if "payload" in b else b for b in buttons])


def test_the_token_goes_only_to_the_messenger_and_only_encrypted():
    # a process of its own: the opener is built when the module is loaded
    code = '''
import urllib.request
from dmtrigger.channels import base
from dmtrigger.channels.max import Max
for opener in (base._OPENER, Max.network().keywords["opener"]):
    names = {type(handler).__name__ for handler in opener.handlers}
    assert names == {"HTTPSHandler", "_NoRedirect", "HTTPDefaultErrorHandler", "HTTPErrorProcessor"}, names
    assert not any(getattr(handler, "proxies", None) for handler in opener.handlers)
    assert set(opener.handle_open) == {"https"}, opener.handle_open
for url in ("file:///etc/passwd", "http://example.com/", "ftp://example.com/", "data:,x", "HTTP://example.com/", ""):
    try:
        base.urllib_transport("GET", url, {}, None)
    except base.NotSent:
        continue
    raise AssertionError(url)
'''
    source = Path(__file__).parents[1] / "src"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env={
        **os.environ, "PYTHONPATH": str(source), "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9"})
    assert done.returncode == 0, done.stderr


@pytest.fixture
def e(tmp_path, monkeypatch):
    monkeypatch.setattr(channels, "channel_class", lambda name: Pigeon)
    env = channel_env(tmp_path, "telegram", account_id="1", app_secret="", verify_token="vt")
    yield env
    env.store.close()


def note(e, text="go", mid="m1", **more):
    e.feed({"id": mid, "from": "bird-7", "roof": "roof-1", "at": e.clock(), "text": text, **more})
    e.drain()


def test_a_flow_runs_through_a_channel_with_foreign_ids_and_short_payloads(e):
    publish(e, graph_spec({
        "first": {"type": "message", "blocks": [{"type": "text", "text": "Hi {{contact.first_name}}"}, {
            "type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "More", "next": "second"}]}]},
        "second": {"type": "message", "blocks": [{"type": "text", "text": "Here"}], "next": "end"}}))
    note(e, name="Ann\u202e\n", nick="ann")
    body = e.net.calls[-1][2]
    assert (body["roof"], body["text"]) == ("roof-1", "Hi Ann")
    token = body["buttons"][0]["payload"]
    assert len(token) == 32
    e.feed({"id": "t1", "from": "bird-7", "roof": "roof-2", "at": e.clock(), "tap": token})
    e.drain()
    assert e.net.calls[-1][2] == {"roof": "roof-2", "text": "Here"}            # the newest address wins
    contact = e.store.q1("SELECT * FROM contacts")
    assert contact["username"] == "ann" and len(contact["igsid"]) == 25 and contact["igsid"].isdigit()
    assert len(e.channel.acknowledged) == 2


def test_a_code_word_works_without_comments(e):
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    note(e, "\u0433\u0430\u0439\u0434", nick="ann")
    assert "ann" in e.net.calls[-1][2]["text"]


def test_no_window_means_an_answer_a_week_later(e):
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 7 * 86400, "next": "late"},
                           "late": {"type": "message", "blocks": [{"type": "text", "text": "Still here"}], "next": "end"}}))
    note(e)
    assert not e.net.calls
    e.clock.advance(7 * 86400 + 1)
    e.drain()
    assert e.net.calls[-1][2]["text"] == "Still here"


def test_an_exact_wait_replaces_the_default_pause(e):
    publish(e, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}))
    e.net.script = [(429, {"wait": 7})]
    note(e)
    assert len(e.net.calls) == 1
    e.clock.advance(6)
    e.drain()
    assert len(e.net.calls) == 1
    e.clock.advance(2)
    e.drain()
    assert len(e.net.calls) == 2
    assert not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


def test_start_is_repeated_until_it_worked(e):
    e.drain()
    assert len(e.channel.starts) == 1
    e.clock.advance(61)
    e.drain()
    e.clock.advance(600)
    e.drain()
    assert len(e.channel.starts) == 2


def test_erasing_a_person_removes_the_channel_ids(e):
    note(e, "hello there")
    who = e.store.q1("SELECT contact_id FROM channel_contacts")["contact_id"]
    assert erase_contact(e.store, who, now=e.clock())
    assert not e.store.q("SELECT 1 FROM channel_contacts")
    assert all(b"bird-7" not in bytes(row["body"]) for row in e.store.q("SELECT body FROM inbox"))


def test_what_was_not_sent_is_retried_and_what_is_unclear_is_not(e):
    e.net.script = [NotSent("x"), TimeoutError()]
    assert e.channel.dm_text("5", "a").outcome == "retry"
    assert e.channel.dm_text("5", "a").outcome == "unconfirmed"


def test_the_window_of_the_channel_is_kept_in_the_database(e, env):
    with e.store.tx() as c:
        assert dm_window(c) == NO_WINDOW
    note(e, "hello there")
    assert list_threads(e.store)[0]["window_closes_at"] == e.clock() + NO_WINDOW
    with env.store.tx() as c:
        assert dm_window(c) == DM_WINDOW
        assert not c.execute("SELECT 1 FROM account_state WHERE key='dm_window'").fetchone()


def test_the_webhook_asks_the_channel(e):
    server = make_server("127.0.0.1", 0, app_secret=(), verify_token="vt", ingest=e.engine.ingest, wake=lambda: None,
                         channel=e.channel)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/"

    def status(request):
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        assert status(urllib.request.Request(base, data=b"{}", headers={"X-Pigeon": "vt"})) == 200
        assert status(urllib.request.Request(base, data=b"{}", headers={"X-Pigeon": "no"})) == 401
        assert status(base + "?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=1") == 403
    finally:
        server.shutdown()
        server.server_close()


def test_an_empty_secret_signs_nothing():
    assert Secrets(access_token="t", app_secret="", verify_token="v").signing_secrets == ()


def test_settings_of_other_channels(tmp_path):
    assert set(channels.CLASSES) == set(CHANNELS)
    assert channels.CLASSES["instagram"] == (Graph.__module__, Graph.__name__)
    path = tmp_path / "account.toml"
    path.write_text('name = "a"\nchannel = "telegram"\naccount_id = "123"\n[telegram]\nx = 1\n', encoding="utf-8")
    acc = load_account(path)
    assert (acc.channel, acc.ig_user_id, acc.options) == ("telegram", "123", {"x": 1})
    for bad in ('channel = "fax"\naccount_id = "1"', 'channel = "telegram"', 'channel = "telegram"\naccount_id = "a b"',
                'channel = "telegram"\naccount_id = "1"\nlogin = "facebook"'):
        path.write_text('name = "a"\n' + bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError):
            load_account(path)
    for name in ("access_token", "verify_token"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert load_secrets(str(tmp_path), require_app_secret=False).app_secret == ""
    with pytest.raises(OSError):
        load_secrets(str(tmp_path))


def test_a_dry_run_never_prints_the_address(e, caplog):
    caplog.set_level("INFO")
    status, _, body = channels.dry_transport(Pigeon)("POST", "https://x/secret-token", {}, b"{}")
    assert (status, json.loads(body)) == (200, {"fine": True})
    assert "secret-token" not in caplog.text


def test_the_size_limit_of_a_webhook_belongs_to_the_channel(e):
    e.channel.max_body = 2_000_000
    server = make_server("127.0.0.1", 0, app_secret=(), verify_token="vt", ingest=lambda raw: True, wake=lambda: None,
                         channel=e.channel)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/", data=b" " * 1_500_000,
                                         headers={"X-Pigeon": "vt"})
        with urllib.request.urlopen(request, timeout=10) as r:
            assert r.status == 200
    finally:
        server.shutdown()
        server.server_close()


def test_a_database_belongs_to_one_account(e, env):
    claim = channels.claim_database
    claim(e.store, e.acc)
    note(e, "hello there")
    claim(e.store, e.acc)
    for other in (replace(e.acc, ig_user_id="2"), replace(e.acc, channel="whatsapp"), replace(e.acc, channel="instagram")):
        with pytest.raises(RuntimeError, match="another account"):
            claim(e.store, other)
    claim(env.store, env.acc)                          # Instagram leaves no mark and may change its account
    assert env.store.get_state(channels.OWNER_KEY) is None
    ensure(env.store, "5")
    with pytest.raises(RuntimeError):
        claim(env.store, e.acc)


def ensure(store, contact):
    with store.tx() as c:
        ensure_contact(c, contact, action_at=1.0, now=1.0)


def test_an_event_without_a_time_does_not_bring_an_erased_person_back(e):
    publish(e, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}))
    note(e)
    who = e.store.q1("SELECT contact_id FROM channel_contacts")["contact_id"]
    e.feed({"id": "m2", "from": "bird-7", "roof": "roof-9", "at": 0, "text": "go"})     # received, not handled yet
    e.clock.advance(5)
    erase_contact(e.store, who, now=e.clock())
    e.drain()
    assert len(e.net.calls) == 1 and not e.store.q("SELECT 1 FROM contacts")
    e.clock.advance(5)
    note(e, "back again", "m3", at=0)
    assert len(e.store.q("SELECT 1 FROM contacts")) == 1


def test_a_webhook_from_before_the_erasure_leaves_nothing(e):
    note(e, "hello there")
    before = e.clock()
    who = e.store.q1("SELECT contact_id FROM channel_contacts")["contact_id"]
    e.clock.advance(5)
    erase_contact(e.store, who, now=e.clock())
    note(e, "late", "m2", at=before)
    assert not e.store.q("SELECT 1 FROM contacts") and not e.store.q("SELECT 1 FROM channel_contacts")
    assert all(b"bird-7" not in bytes(r["body"]) and b"roof-1" not in bytes(r["body"])
               for r in e.store.q("SELECT body FROM inbox"))


def test_an_answer_cut_in_the_middle(e, env):
    e.net.script = [http.client.IncompleteRead(b"{")]
    assert e.channel.dm_text("5", "a").outcome == "unconfirmed"
    e.net.answer = lambda *a: (_ for _ in ()).throw(http.client.BadStatusLine("x"))
    assert e.channel.request("GET", "https://pigeon.example/", sends=False).outcome == "retry"


def test_what_a_channel_notes_concerns_the_whole_account(e):
    e.channel.note(Result("token", 401))
    assert e.store.get_state("token_blocked")


def test_payloads_live_as_long_as_their_run_and_go_with_the_person(e):
    publish(e, graph_spec({
        "first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, {
            "type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "More", "next": "second"}]}]},
        "second": {"type": "message", "blocks": [{"type": "text", "text": "Here"}], "next": "end"}}))
    note(e)
    refs.shorten(e.store, "nobody")
    e.clock.advance(refs.PAYLOAD_KEEP + 86400)
    with e.store.tx() as c:                              # a run that waits for longer than 30 days ends
        c.execute("UPDATE flow_runs SET updated_at=?", (e.clock(),))
    e.engine.housekeeping()
    (left,) = e.store.q("SELECT payload FROM channel_payloads")
    assert left["payload"].startswith("dmtrigger2:")
    erase_contact(e.store, e.store.q1("SELECT contact_id FROM channel_contacts")["contact_id"], now=e.clock())
    assert not e.store.q("SELECT 1 FROM channel_payloads")
