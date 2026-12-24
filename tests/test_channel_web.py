"""The chat on the owner's site through the real engine, queue, worker and public server."""
import http.client
import json
import logging
import socket
import threading
import time
from contextlib import contextmanager
from email.message import Message
from types import SimpleNamespace

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish
from test_booking import SUNDAY, body as booking_service
from test_booking_flow import flow as booking_flow

from dmtrigger import admin, booking, broadcasts, cli, mailings, sequences, webchat
from dmtrigger.channels import make_channel
from dmtrigger.config import Account, Limits, Secrets, load_secrets
from dmtrigger.erasure import erase_account, erase_contact
from dmtrigger.flow import Engine
from dmtrigger.links import Links
from dmtrigger.webchat import WebChat
from dmtrigger.webhook import MAX_CHAT_BODIES, make_server
from dmtrigger.worker import Worker

SITE = "https://shop.example"
CARD = {"title": "Tea", "subtitle": "Green", "image_url": "https://cdn.example/tea.jpg"}


@pytest.fixture
def make(tmp_path):
    opened = []

    def build(**kw):
        folder = tmp_path / str(len(opened))
        folder.mkdir()
        options = {"allowed_origins": [SITE], **kw.pop("options", {})}
        kw["limits"] = {"follow_gate": False, **kw.get("limits", {})}
        e = channel_env(folder, "web", **{"account_id": "shop-site", "token": "", "app_secret": "", "verify_token": "",
                                          "public_url": "https://bot.example/chat-shop", "options": options, **kw})
        attach(e)
        opened.append(e)
        return e
    yield build
    for e in opened:
        e.store.close()


@pytest.fixture
def e(make):
    return make()


def attach(e):
    """What cli.py does: the public side of the chat around the engine."""
    e.wakes = []
    e.chat = WebChat(e.engine, wake=lambda: e.wakes.append(1), monotonic=e.clock)


def ask(e, method, name, query=None, body=None, *, peer="127.0.0.1", raw=None, **headers):
    message = Message()
    for key, value in {"Origin": SITE, **headers}.items():
        if value is not None:
            message[key.replace("_", "-")] = value
    data = raw if raw is not None else b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
    answer = e.chat.handle(method, name, query or {}, message, data, peer)
    return answer.status, json.loads(answer.body) if answer.body else None, answer.headers


class Visitor:
    """One browser."""
    number = 0

    def __init__(self, e, *, key=None):
        Visitor.number += 1
        self.e, self.home = e, f"10.0.{Visitor.number // 200}.{Visitor.number % 200 + 1}"
        if key is None:
            status, body, _ = ask(e, "POST", "session", peer=self.home)
            assert status == 201
            key = body["key"]
        self.key = key
        self.auth = {"Authorization": f"Bearer {key}"}
        self.sent = 0

    @property
    def id(self):
        return self.e.store.q1("SELECT visitor FROM web_sessions WHERE key_hash=?", (webchat._hash(self.key),))["visitor"]

    def post(self, body):
        self.sent += 1
        return ask(self.e, "POST", "messages", body={"id": f"client-{self.sent:04}", **body}, **self.auth)[:2]

    def say(self, text):
        status, body = self.post({"text": text})
        assert status == 202, body
        self.e.drain()
        return self.read()

    def press(self, title, *, status=202):
        """Press the newest button with this title, like the script does: by message and place."""
        for message in reversed(self.read()):
            for button in buttons(message):
                if button["title"] == title and "press" in button:
                    got = self.post({"message": message["id"], "button": button["press"]})
                    assert got[0] == status, got
                    self.e.drain()
                    return self.read()
        raise AssertionError(f"no button {title}")

    def read(self, after=0):
        status, body, _ = ask(self.e, "GET", "messages", {"after": str(after), "wait": "0"}, **self.auth)
        assert status == 200, body
        return body["messages"]


def buttons(message):
    yield from message.get("buttons", ())
    yield from message.get("replies", ())
    for card in message.get("cards", ()):
        yield from card["buttons"]


def texts(messages, who="bot"):
    return [m.get("text") for m in messages if m["from"] == who]


def flow(**kw):
    """hello -> button -> link, picture, cards and quick replies."""
    return graph_spec({
        "first": {"type": "message", "blocks": [
            {"type": "text", "text": "Send it?"},
            {"type": "buttons", "buttons": [{"id": "yes", "type": "postback", "title": "Yes", "next": "file"}]}]},
        "file": {"type": "message", "blocks": [
            {"type": "text", "text": "Here"},
            {"type": "image", "url": "https://cdn.example/a.jpg"},
            {"type": "buttons", "buttons": [{"id": "open", "type": "url", "title": "Open", "url": "https://example.com/a"},
                                            {"id": "more", "type": "postback", "title": "More", "next": "cards"}]}]},
        "cards": {"type": "message", "blocks": [{"type": "cards", "cards": [
            {**CARD, "buttons": [{"id": "take", "type": "postback", "title": "Take", "next": "when"}]}, CARD]}]},
        "when": {"type": "message", "blocks": [
            {"type": "text", "text": "When?"},
            {"type": "quick_replies", "replies": [{"id": "now", "title": "Now", "next": "done"}]}]},
        "done": {"type": "message", "blocks": [{"type": "text", "text": "Done"}], "next": "end"}}, **kw)


# ---------------------------------------------------------------------------- the way of a visitor
def test_word_button_link(e):
    publish(e, flow())
    ann = Visitor(e)
    got = ann.say("go")
    assert [m["from"] for m in got] == ["visitor", "bot"] and got[1]["text"] == "Send it?" and e.wakes
    assert got[0]["client_id"] == "client-0001"
    got = ann.press("Yes")
    assert [m.get("image") for m in got].count("https://cdn.example/a.jpg") == 1
    assert {"title": "Open", "url": "https://example.com/a"} in list(buttons(got[-1]))
    cards = ann.press("More")[-1]["cards"]
    assert cards[0] == {**CARD, "buttons": [{"title": "Take", "press": 0}]} and cards[1]["buttons"] == []
    assert ann.press("Take")[-1]["replies"] == [{"title": "Now", "press": 0}]
    got = ann.press("Now")
    assert texts(got)[-1] == "Done" and texts(got, "visitor") == ["go", "Yes", "More", "Take", "Now"]
    assert e.net.calls == [] and "dmtrigger2:" not in json.dumps(got)    # nothing leaves the server, payloads stay in it
    assert e.store.q("SELECT 1 FROM jobs WHERE status NOT IN ('done')") == []


def test_code_word_of_the_registry_greets_without_a_name(e):
    admin.word_add(e.store, make_spec(), now=e.clock())
    got = Visitor(e).say("гайд")
    assert got[1]["text"] and "{name}" not in got[1]["text"] and ", !" not in got[1]["text"]


def test_a_text_with_a_name_does_without_it(e):
    publish(e, graph_spec({"first": {"type": "message", "next": "end", "blocks": [
        {"type": "text", "text": "Hi, {{contact.first_name}}! Welcome"}]}}))
    text = texts(Visitor(e).say("go"))[0]
    assert "{" not in text and "None" not in text and "Welcome" in text


def test_two_visitors_do_not_see_each_other(e):
    publish(e, flow())
    ann, bob = Visitor(e), Visitor(e)
    seen = ann.say("go")
    assert bob.read() == [] and ann.id != bob.id
    status, body = bob.post({"message": seen[1]["id"], "button": 0})          # a button of somebody else
    assert (status, body) == (422, {"error": "button"})
    assert texts(bob.say("go")) == ["Send it?"] and len(ann.read()) == 2


def test_a_press_of_an_old_run_moves_nothing(e):
    publish(e, flow())
    ann = Visitor(e)
    old = ann.say("go")[1]["id"]
    ann.press("Yes")
    before = len(texts(ann.read()))
    e.clock.advance(3600)
    ann.say("go")
    assert ann.post({"message": old, "button": 0})[0] == 202
    e.drain()
    runs = e.store.q("SELECT state FROM flow_runs ORDER BY id")
    assert len(runs) == 2 and texts(ann.read()).count("Here") == 1 and len(texts(ann.read())) >= before


def test_the_contact_appears_with_the_first_message(e):
    ann = Visitor(e)
    assert e.store.q("SELECT 1 FROM contacts") == []
    ann.say("hello")
    assert [r["igsid"] for r in e.store.q("SELECT igsid FROM contacts")] == [ann.id]


# ---------------------------------------------------------------------------- keys and sites
@pytest.mark.parametrize("origin", ["https://other.example", "https://shop.example.other.example", "http://shop.example",
                                    "https://shop.example:8443", "null", None])
@pytest.mark.parametrize("call", [("POST", "session"), ("POST", "messages"), ("GET", "messages"), ("OPTIONS", "messages")])
def test_another_site_gets_nothing(e, origin, call):
    status, body, headers = ask(e, *call, Origin=origin, **Visitor(e).auth)
    assert (status, body) == (403, {"error": "origin"}) and "Access-Control-Allow-Origin" not in headers


def test_the_preview_page_of_the_bot_itself_may_talk(e):
    assert ask(e, "POST", "session", Origin="https://bot.example")[0] == 201
    ann = Visitor(e)
    assert ask(e, "GET", "messages", {"wait": "0"}, Origin=None, Sec_Fetch_Site="same-origin", **ann.auth)[0] == 200
    assert ask(e, "GET", "messages", {"wait": "0"}, Origin=None, Sec_Fetch_Site="cross-site", **ann.auth)[0] == 403


def test_headers_name_the_exact_site(e):
    status, body, headers = ask(e, "OPTIONS", "messages")
    assert status == 204 and body is None
    assert headers["Access-Control-Allow-Origin"] == SITE and headers["Vary"] == "Origin"
    assert headers["Access-Control-Allow-Headers"] == "Authorization, Content-Type"
    assert "Access-Control-Allow-Credentials" not in headers
    assert ask(e, "GET", "session")[0] == 405


@pytest.mark.parametrize("value", [None, "", "Bearer", "Bearer short", "Basic " + "a" * 43, "Bearer " + "a" * 43])
def test_without_the_right_key_nothing_opens(e, value):
    Visitor(e).say("hello")
    for method, body in (("GET", None), ("POST", {"id": "client-0001", "text": "x"})):
        assert ask(e, method, "messages", {"wait": "0"}, body, Authorization=value)[:2] == (401, {"error": "session"})


def test_a_key_nobody_wrote_with_for_long_stops_working(e):
    ann, bob = Visitor(e), Visitor(e)
    for who in (ann, bob):
        who.say("hello")
    e.clock.advance(webchat.KEY_IDLE_S - 10)
    bob.say("still here")
    assert len(ann.read()) == 1
    e.clock.advance(10)
    assert ask(e, "GET", "messages", {"wait": "0"}, **ann.auth)[:2] == (401, {"error": "session"})
    assert ann.post({"text": "again"}) == (401, {"error": "session"})
    assert len(bob.read()) == 2
    with serving(e) as call:                        # the script opens a new conversation on 401 and gives up on 422
        body = json.dumps({"id": "client-0009", "text": "again"})
        for key in (ann.key, "x" * 43):
            status, answer, _ = call("POST", "/chat/messages", body, Origin=SITE, Authorization="Bearer " + key)
            assert (status, json.loads(answer)) == (401, {"error": "session"})


def test_the_key_is_not_kept(e):
    ann = Visitor(e)
    ann.say("hello")
    tables = [r["name"] for r in e.store.q("SELECT name FROM sqlite_master WHERE type='table'")]
    dump = repr([[tuple(row) for row in e.store.q(f"SELECT * FROM {table}")] for table in tables])
    assert ann.id in dump and ann.key not in dump


# ---------------------------------------------------------------------------- what may be written
def test_the_same_id_twice_is_one_message(e):
    publish(e, flow())
    ann = Visitor(e)
    first = ann.post({"id": "same-id-1", "text": "go"})
    e.drain()
    assert ann.post({"id": "same-id-1", "text": "go"}) == first
    e.drain()
    assert len(ann.read()) == 2
    bob = Visitor(e)                                # the id of one browser means nothing for another
    assert bob.post({"id": "same-id-1", "text": "go"})[0] == 202
    e.drain()
    assert len(bob.read()) == 2


def test_a_message_moves_into_a_new_conversation_with_its_id(e):
    """What the script does when the owner has deleted the conversation: the same message, a new key, once."""
    ann = Visitor(e)
    old = ann.say("hello")
    erase_contact(e.store, ann.id, now=e.clock())
    message = {"id": "same-id-1", "text": "again"}
    assert ann.post(message)[0] == 401
    back = Visitor(e)
    assert back.post({"id": "same-id-2", "message": old[0]["id"], "button": 0})[0] == 422      # an old button stays old
    assert back.post(message)[0] == 202 and back.post(message)[0] == 202
    e.drain()
    assert texts(back.read(), "visitor") == ["again"]


@pytest.mark.parametrize("body", [
    {}, {"id": "client-0001"}, {"text": "x"}, {"id": "short", "text": "x"}, {"id": "client-0001", "text": " \n"},
    {"id": "client-0001", "text": "x" * 1001}, {"id": "client-0001", "text": 5}, {"id": "client-0001", "text": "\ud800"},
    {"id": "client-0001", "text": "x", "payload": "dmtrigger2:1:first:yes"}, {"id": "client-0001", "message": 1},
    {"id": "client-0001", "message": 1, "button": -1}, {"id": "client-0001", "message": True, "button": 0},
    {"id": "client-0001", "message": 10**30, "button": 0}, {"id": "client-0001", "message": 1, "button": 0}, [], None])
def test_a_wrong_message_is_refused(e, body):
    raw = json.dumps(body).encode()
    assert ask(e, "POST", "messages", raw=raw, **Visitor(e).auth)[0] == 422
    assert e.store.q("SELECT 1 FROM inbox") == []


def test_broken_bodies_and_positions(e):
    ann = Visitor(e)
    for raw in (b"", b"{", b"\xff\xfe", b"[" * 5000):
        assert ask(e, "POST", "messages", raw=raw, **ann.auth)[0] == 422
    for after in ("-1", "x", "1" * 30, "٣"):
        assert ask(e, "GET", "messages", {"after": after}, **ann.auth)[0] == 422
    assert ann.post({"text": "a" * 1000})[0] == 202
    assert ann.post({"text": "a\x00b\x1b"})[0] == 202 and ann.read()[-1]["text"] == "ab"


# ---------------------------------------------------------------------------- limits
def test_one_address_opens_five_conversations_an_hour(e):
    def visit(**kw):
        return ask(e, "POST", "session", **kw)[0]

    assert [visit() for _ in range(6)] == [201] * 5 + [429]
    assert int(ask(e, "POST", "session")[2]["Retry-After"]) == 3600
    # Caddy on this machine is believed, and only the entry it added itself
    assert visit(X_Forwarded_For="203.0.113.5") == 201
    assert [visit(X_Forwarded_For=f"198.51.100.{n}, 203.0.113.5") for n in range(5)] == [201] * 4 + [429]
    # one home has a whole /64; an IPv4 address written as IPv6 is the same address
    assert [visit(X_Forwarded_For=f"2001:db8::{n}") for n in range(1, 7)] == [201] * 5 + [429]
    assert visit(X_Forwarded_For="2001:db8:0:1::1") == 201
    assert visit(X_Forwarded_For="::ffff:203.0.113.5") == 429
    assert visit(X_Forwarded_For="not an address") == 429           # counts as the proxy itself
    e.clock.advance(3601)
    assert visit() == 201


def test_a_stranger_cannot_choose_the_address(e, caplog):
    with caplog.at_level(logging.WARNING):
        got = [ask(e, "POST", "session", peer="198.51.100.7", X_Forwarded_For=f"203.0.113.{n}")[0] for n in range(7)]
    assert got == [201] * 5 + [429, 429]
    assert len(caplog.records) == 1 and "198.51" not in caplog.text and "203.0" not in caplog.text


def test_twenty_messages_a_minute(e):
    ann, bob = Visitor(e), Visitor(e)
    assert [ann.post({"text": "x"})[0] for _ in range(21)] == [202] * 20 + [429]
    assert bob.post({"text": "x"})[0] == 202
    e.clock.advance(61)
    assert ann.post({"text": "x"})[0] == 202


def test_a_conversation_cannot_fill_the_database(e):
    ann, bob = Visitor(e), Visitor(e)
    got = []
    for _ in range(60):
        got += [ann.post({"text": "x"})[0] for _ in range(20)]
        e.clock.advance(60)
    assert got == [202] * webchat.MESSAGES_PER_DAY + [429] * (1200 - webchat.MESSAGES_PER_DAY)
    status, body, headers = ask(e, "POST", "messages", body={"id": "client-9999", "text": "x"}, **ann.auth)
    assert (status, body) == (429, {"error": "too_many"}) and int(headers["Retry-After"]) > 3600
    count = e.store.q1("SELECT COUNT(*) FROM web_messages WHERE visitor=?", (ann.id,))[0]
    assert count == webchat.MESSAGES_PER_DAY
    assert ann.post({"id": "client-0001", "text": "x"})[0] == 202       # a repeat of what has arrived is no new message
    assert bob.post({"text": "x"})[0] == 202
    e.clock.advance(86400)
    assert ann.post({"text": "x"})[0] == 202


@pytest.mark.parametrize("limit,homes", [
    ("MESSAGES_PER_HOUR_ADDRESS", ["203.0.113.5", "203.0.113.5", "203.0.113.6"]),
    ("MESSAGES_PER_HOUR_NETWORK", ["203.0.113.5", "203.0.113.6", "203.0.114.5"]),
    ("MESSAGES_PER_HOUR", ["203.0.113.5", "198.51.100.7", None])])
def test_messages_of_an_hour_are_counted_over_conversations(make, monkeypatch, limit, homes):
    monkeypatch.setattr(webchat, limit, 3)
    e = make()

    def write(who, home):
        who.sent += 1
        return ask(e, "POST", "messages", body={"id": f"client-{who.sent:04}", "text": "x"}, peer=home, **who.auth)

    ann, bob, eve = Visitor(e), Visitor(e), Visitor(e)
    assert [write(ann, homes[0])[0] for _ in range(3)] == [202] * 3
    status, _, headers = write(bob, homes[1])
    assert status == 429 and int(headers["Retry-After"]) == 3600
    if homes[2]:
        assert write(eve, homes[2])[0] == 202               # somebody else still writes
    e.clock.advance(3601)
    assert write(bob, homes[1])[0] == 202


def test_an_address_holds_only_some_living_conversations(e, monkeypatch):
    monkeypatch.setattr(webchat, "LIVE_PER_ADDRESS", 6)

    def visit(peer="203.0.113.5"):
        status, body, headers = ask(e, "POST", "session", peer=peer)
        if status == 201:
            assert Visitor(e, key=body["key"]).post({"text": "x"})[0] == 202
        return status, headers.get("Retry-After")

    assert [visit()[0] for _ in range(5)] == [201] * 5
    e.clock.advance(3601)
    assert visit()[0] == 201 and visit() == (429, "3600")
    assert visit("203.0.113.6")[0] == 201
    e.clock.advance(86400)                                  # nobody wrote for a day: those are over
    assert visit()[0] == 201


def test_one_network_cannot_close_the_chat(e):
    got = [ask(e, "POST", "session", X_Forwarded_For=f"2001:db8:0:{n:x}::1")[0] for n in range(400) for _ in range(5)]
    assert got.count(201) == webchat.SESSIONS_PER_HOUR_NETWORK
    assert ask(e, "POST", "session", X_Forwarded_For="203.0.113.77")[0] == 201
    assert ask(e, "POST", "session", X_Forwarded_For="2001:db8:1::1")[0] == 201         # the next /48
    got = [ask(e, "POST", "session", X_Forwarded_For=f"198.51.100.{n}")[0] for n in range(200)]
    assert got.count(201) == webchat.SESSIONS_PER_HOUR_NETWORK
    e.clock.advance(3601)
    assert ask(e, "POST", "session", X_Forwarded_For="2001:db8::1")[0] == 201


def test_silent_conversations_and_polls(e, monkeypatch):
    monkeypatch.setattr(webchat, "MAX_SILENT", 2)
    ann = Visitor(e)
    ann.say("who writes takes no place")
    bob = Visitor(e)
    Visitor(e)
    status, body, headers = ask(e, "POST", "session", peer="10.9.9.9")
    assert (status, body) == (429, {"error": "full"}) and 0 < int(headers["Retry-After"]) <= webchat.SILENT_S
    ann.say("still works for those who came before")
    polls = [ask(e, "GET", "messages", {"wait": "0"}, **ann.auth)[0] for _ in range(webchat.POLLS_PER_MINUTE)]
    assert polls[0] == 200 and polls[-1] == 429
    bob.say("me too")
    e.clock.advance(webchat.SILENT_S + 1)
    Visitor(e)                                              # the silent one is forgotten, the others stay
    assert e.store.q1("SELECT COUNT(*) FROM web_sessions")[0] == 3 and len(bob.read()) == 1


# ---------------------------------------------------------------------------- bookings
def book_first_free(who):
    """The last text of the bot after the visitor has tried to take the first free time."""
    who.say("go")
    who.press(next(b["title"] for b in who.read()[-1]["replies"]))
    seen = who.press(next(b["title"] for b in who.read()[-1]["replies"] if ":" in b["title"]))
    return texts(seen)[-2]


def test_strangers_cannot_take_every_free_time(e):
    e.clock.t = SUNDAY
    booking.create_service(e.store, booking_service(duration=10, days_ahead=2), now=e.clock())
    publish(e, booking_flow())
    answers = []
    for _ in range(10):
        who = Visitor(e)
        for _ in range(3):
            answers.append(book_first_free(who))
            e.clock.advance(60)
    assert answers == ["I will confirm it soon"] * booking.NEW_PER_HOUR + ["Nothing is free"] * (30 - booking.NEW_PER_HOUR)
    # the service confirms by itself, but nobody knows who a visitor of a site is
    assert [row["state"] for row in e.store.q("SELECT state FROM bookings")] == ["pending"] * booking.NEW_PER_HOUR
    alerts = [json.loads(row["meta"])["text"] for row in e.store.q("SELECT meta FROM events WHERE type='owner_alert'")]
    assert len([text for text in alerts if text.startswith("Too many new bookings")]) == 1
    assert len(alerts) == booking.NEW_PER_HOUR + 1
    e.clock.advance(3600)
    assert book_first_free(Visitor(e)) == "I will confirm it soon"


# ---------------------------------------------------------------------------- waiting for an answer
def in_threads(count, work):
    out = []
    threads = [threading.Thread(target=lambda: out.append(work())) for _ in range(count)]
    for t in threads:
        t.start()
    return threads, out


def until(check, timeout=5):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(.01)


def test_the_answer_comes_to_the_one_who_waits(e):
    ann, bob = Visitor(e), Visitor(e)
    threads, out = in_threads(1, lambda: ask(e, "GET", "messages", **ann.auth)[1]["messages"])
    until(lambda: e.chat._waiting.total() == 1)
    e.channel.dm_text(bob.id, "not for you")
    time.sleep(.1)
    assert out == [] and threads[0].is_alive()
    e.channel.dm_text(ann.id, "for you")
    threads[0].join(5)
    assert texts(out[0]) == ["for you"] and not e.chat._waiting


def test_only_a_few_wait_and_stop_lets_them_go(e, monkeypatch):
    monkeypatch.setattr(webchat, "MAX_WAITING", 4)
    ann, bob, eve = Visitor(e), Visitor(e), Visitor(e)
    neighbour, home = Visitor(e), {"peer": "10.8.8.8"}
    threads, out = in_threads(3, lambda: ask(e, "GET", "messages", **ann.auth)[1])
    until(lambda: e.chat._waiting.total() == 3)
    began = time.monotonic()
    assert ask(e, "GET", "messages", **ann.auth)[:2] == (200, {"messages": []})       # the fourth tab
    assert ask(e, "GET", "messages", **neighbour.auth)[:2] == (200, {"messages": []})  # another visitor, the same address
    more, _ = in_threads(1, lambda: ask(e, "GET", "messages", **home, **bob.auth))
    until(lambda: e.chat._waiting.total() == 4)
    assert ask(e, "GET", "messages", peer="10.7.7.7", **eve.auth)[:2] == (200, {"messages": []})    # everybody's places
    assert time.monotonic() - began < 5
    e.chat.stop()
    for t in threads + more:
        t.join(5)
        assert not t.is_alive()
    assert out == [{"messages": []}] * 3 and not e.chat._waiting and not e.chat._waiting_at


def test_waiting_ends_by_itself(e, monkeypatch):
    monkeypatch.setattr(webchat, "WAIT_S", .2)
    assert ask(e, "GET", "messages", **Visitor(e).auth)[:2] == (200, {"messages": []})


# ---------------------------------------------------------------------------- the real public server
@contextmanager
def serving(e):
    srv = make_server("127.0.0.1", 0, app_secret=(), verify_token="", ingest=e.engine.ingest, wake=lambda: None,
                      channel=e.channel, links=Links(e.store, e.acc.public_url), chat=e.chat)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    thread.start()

    def call(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        try:
            conn.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
            answer = conn.getresponse()
            return answer.status, answer.read(), answer.headers
        finally:
            conn.close()
    call.server = srv
    try:
        yield call
    finally:
        e.chat.stop()
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_over_http(e):
    publish(e, flow())
    with serving(e) as call:
        status, body, headers = call("POST", "/chat/session", Origin=SITE)
        assert status == 201 and headers["Access-Control-Allow-Origin"] == SITE and "Set-Cookie" not in headers
        auth = {"Origin": SITE, "Authorization": "Bearer " + json.loads(body)["key"]}
        assert call("OPTIONS", "/chat/messages", Origin=SITE)[0] == 204
        assert call("OPTIONS", "/elsewhere", Origin=SITE)[0] == 501
        out = []
        waiting = [threading.Thread(target=lambda: out.append(call("GET", "/chat/messages?after=0", **auth)))
                   for _ in range(webchat.MAX_WAITING_EACH)]
        for t in waiting:
            t.start()
        until(lambda: e.chat._waiting.total() == len(waiting))
        began = time.monotonic()
        assert call("POST", "/", b"{}")[0] == 413                   # there are no webhooks: nothing of it is read
        assert call("GET", "/health")[0] == 200
        # the reverse proxy may leave the prefix of public_url in place
        message = json.dumps({"id": "client-0001", "text": "go"})
        assert call("POST", "/chat-shop/chat/messages", message, **auth)[0] == 202
        assert time.monotonic() - began < 5
        for t in waiting:
            t.join(5)
        assert {status for status, _, _ in out} == {200} and texts(json.loads(out[0][1])["messages"], "visitor") == ["go"]
        assert call("POST", "/chat/messages", Content_Length=str(webchat.MAX_BODY + 1), **auth)[0] == 413
        assert call("GET", "/chat/unknown", **auth)[0] != 200


def test_an_envelope_from_outside_is_never_accepted(e):
    forged = json.dumps({"visitor": Visitor(e).id, "id": "client-0001", "at": 1, "text": "go"}).encode()
    with serving(e) as call:
        assert call("POST", "/", forged)[0] == 413
        assert call("POST", "/", b"")[0] == 401
        assert call("GET", "/?hub.mode=subscribe&hub.verify_token=&hub.challenge=5")[0] == 403
    assert e.store.q("SELECT 1 FROM inbox") == []


def held(srv, head):
    """A connection of somebody who promises a body and never sends it."""
    conn = socket.create_connection(srv.server_address, timeout=10)
    conn.sendall(head.encode() + b"\r\nHost: x\r\nContent-Length: 5\r\n\r\n")
    return conn


def test_a_stranger_who_never_sends_the_body_takes_no_place(e):
    key, other = Visitor(e).key, Visitor(e).key
    page = f"\r\nOrigin: {SITE}"
    with serving(e) as call:
        for head in ("POST /chat.js HTTP/1.1", f"POST /chat/session HTTP/1.1{page}", "POST /chat/messages HTTP/1.1",
                     f"POST /chat/messages HTTP/1.1{page}\r\nAuthorization: Bearer {'x' * 43}", "POST / HTTP/1.1"):
            with held(call.server, head) as conn:
                assert conn.recv(20).startswith(b"HTTP/1.0 ")        # answered at once, without waiting for the body
        # a visitor who is known holds one place, and the others still open the chat, read and write
        slow = [held(call.server, f"POST /chat/messages HTTP/1.1{page}\r\nAuthorization: Bearer {key}")
                for _ in range(MAX_CHAT_BODIES)]
        body = json.dumps({"id": "client-0001", "text": "go"})
        assert call("POST", "/chat/messages", body, Origin=SITE, Authorization="Bearer " + key)[0] == 503
        assert call("POST", "/chat/messages", body, Origin=SITE, Authorization="Bearer " + other)[0] == 202
        assert call("GET", "/chat.js")[0] == 200
        assert call("POST", "/chat/session", Origin=SITE)[0] == 201
        for conn in slow:
            conn.close()
        until(lambda: call("POST", "/chat/messages", body, Origin=SITE, Authorization="Bearer " + key)[0] == 202)


def test_one_address_holds_two_bodies_and_not_for_long(e):
    people = [Visitor(e) for _ in range(4)]
    body = json.dumps({"id": "client-0001", "text": "go"})

    def head(who, home):
        return (f"POST /chat/messages HTTP/1.1\r\nOrigin: {SITE}\r\nX-Forwarded-For: {home}\r\n"
                f"Authorization: Bearer {who.key}")

    def write(who, home):
        return call("POST", "/chat/messages", body, Origin=SITE, X_Forwarded_For=home, **who.auth)[0]

    with serving(e) as call:
        slow = [held(call.server, head(who, "203.0.113.5")) for who in people[:2]]
        until(lambda: e.chat._bodies.total() == 4)                  # two visitors and twice their address
        assert write(people[2], "203.0.113.5") == 503 and write(people[2], "203.0.113.6") == 202
        began = time.monotonic()
        assert [conn.recv(20)[:12] for conn in slow] == [b"HTTP/1.0 408"] * 2
        assert time.monotonic() - began < 3
        until(lambda: not e.chat._bodies)
        assert write(people[3], "203.0.113.5") == 202
        for conn in slow:
            conn.close()


def test_all_public_places_fit_into_the_connections():
    from dmtrigger import http_limits, webhook

    places = webhook.MAX_CONCURRENT, webhook.MAX_LINKS, webhook.MAX_PAYMENTS, webhook.MAX_FEEDS, webhook.MAX_CHAT
    assert sum(places) < http_limits.BoundedHTTPServer.max_connections
    assert webchat.MAX_WAITING + webhook.MAX_CHAT_BODIES < webhook.MAX_CHAT


def test_a_closed_tab_gives_its_place_back(e, monkeypatch):
    monkeypatch.setattr(webchat, "LOOK_S", .05)
    key = Visitor(e).key
    with serving(e) as call:
        with socket.create_connection(call.server.server_address, timeout=10) as conn:
            conn.sendall(f"GET /chat/messages?after=0 HTTP/1.1\r\nHost: x\r\nOrigin: {SITE}\r\n"
                         f"Authorization: Bearer {key}\r\n\r\n".encode())
            until(lambda: e.chat._waiting.total() == 1)
            time.sleep(.2)
            assert e.chat._waiting.total() == 1                     # an open tab keeps it
        until(lambda: not e.chat._waiting)


def test_invisible_characters_do_not_hide_a_message(e):
    ann = Visitor(e)
    assert ann.post({"text": "\u202a+7 999 111-22-33\u202c\x85\r\nCall me"})[0] == 202
    e.drain()
    assert [row["text"] for row in e.store.q("SELECT text FROM messages")] == ["+7 999 111-22-33\nCall me"]
    assert ann.post({"text": "\u200e\u202c"})[0] == 422               # nothing is left of it


def test_the_preview_works_when_the_address_names_the_usual_port(make):
    e = make(public_url="https://bot.example:443/chat-shop")
    assert ask(e, "POST", "session", Origin="https://bot.example")[0] == 201


def test_the_script_and_the_preview(make):
    e = make(options={"title": "Clay </script> shop", "color": "#1c6b52", "greeting": "Hello"})
    with serving(e) as call:
        status, body, headers = call("GET", "/chat.js")
        assert status == 200 and headers["Content-Type"].startswith("text/javascript")
        assert b"/* settings */" not in body and b'"color": "#1c6b52"' in body and len(body) < 25_000
        for word in (b"innerHTML", b"document.cookie", b"eval(", b"insertAdjacentHTML"):
            assert word not in body
        tag = headers["ETag"]
        assert call("GET", "/chat.js", If_None_Match="W/" + tag)[:2] == (304, b"")
        assert call("GET", "/chat.js", If_None_Match='"other"')[0] == 200
        assert call("POST", "/chat.js")[0] == 405
        status, body, headers = call("GET", "/chat/preview?lang=ru")
        assert status == 200 and "Предпросмотр" in body.decode() and "'unsafe" not in headers["Content-Security-Policy"]
        assert b"Preview of the chat" in call("GET", "/chat/preview", Accept_Language="en-US,en")[1]


# ---------------------------------------------------------------------------- nothing is lost or doubled
def test_a_restart_between_the_message_and_the_answer(e):
    publish(e, flow())
    ann = Visitor(e)
    assert ann.post({"text": "go"})[0] == 202                       # written down, and the process stops here
    client = make_channel(e.acc, Secrets("", "", ""))
    e.engine = Engine(e.acc, e.store, client, clock=e.clock)
    worker = Worker(e.engine, clock=e.clock, sleep=e.clock.advance)
    e.channel = client
    attach(e)
    while worker.tick():
        pass
    got = ann.read()
    assert texts(got) == ["Send it?"] and texts(got, "visitor") == ["go"]
    assert ann.read(got[-1]["id"]) == [] and ann.read() == got       # reading takes nothing away


def test_a_send_that_was_cut_off_is_not_repeated(e):
    publish(e, flow())
    ann = Visitor(e)
    ann.post({"text": "go"})
    e.engine.process_inbox()
    with e.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending'")
    worker = Worker(e.engine, clock=e.clock, sleep=e.clock.advance)
    assert worker.recover() == 1
    for _ in range(20):
        worker.tick()
    assert texts(ann.read()) == []


# ---------------------------------------------------------------------------- forgetting
def test_an_erased_visitor_is_gone(e):
    publish(e, flow())
    ann, bob = Visitor(e), Visitor(e)
    ann.say("go")
    bob.say("go")
    ann_id = ann.id
    threads, out = in_threads(1, lambda: ask(e, "GET", "messages", {"after": "999"}, **ann.auth)[0])
    until(lambda: e.chat._waiting.total() == 1)
    erase_contact(e.store, ann_id, now=e.clock())
    e.channel.dm_text(bob.id, "wakes everybody")
    threads[0].join(5)
    assert out == [401] and ask(e, "GET", "messages", {"wait": "0"}, **ann.auth)[0] == 401
    assert ann.post({"text": "go"})[0] == 401
    assert e.store.q("SELECT 1 FROM web_messages WHERE visitor=?", (ann_id,)) == []
    assert e.channel.dm_text(ann_id, "late").outcome == "permanent"
    assert len(bob.read()) == 3


def test_an_account_change_removes_the_conversations(e):
    Visitor(e).say("hello")
    erase_account(e.store, now=e.clock())
    for table in ("web_sessions", "web_messages", "contacts", "inbox"):
        assert e.store.q(f"SELECT 1 FROM {table}") == []


def test_silent_visitors_go_after_a_day_the_others_with_retention(make):
    e = make(retention_days=30)
    silent_one, ann, bob = Visitor(e), Visitor(e), Visitor(e)
    ann.say("hello")
    bob.say("hello")
    e.clock.advance(86400 + 1)
    e.engine.housekeeping()
    assert silent_one.post({"text": "x"})[0] == 401 and len(ann.read()) == 1
    e.clock.advance(20 * 86400)
    bob.say("again")
    e.clock.advance(10 * 86400)
    e.engine.housekeeping()
    assert ann.post({"text": "x"})[0] == 401
    assert texts(bob.read(), "visitor") == ["again"]


# ---------------------------------------------------------------------------- the channel
def test_broadcasts_and_sequences_are_refused(e):
    ann = Visitor(e)
    ann.say("hello")
    with e.store.tx() as c:
        assert not mailings.allowed(c)
        with pytest.raises(sequences.SequenceError, match="not possible here"):
            sequences.subscribe(c, key="course", contact_id=ann.id, now=e.clock())
    cast = broadcasts.save_broadcast(e.store, {"name": "Sale", "message": {"text": "Sale"}}, now=e.clock())["id"]
    with pytest.raises(broadcasts.BroadcastError, match="not possible here"):
        broadcasts.schedule_broadcast(e.store, cast, at=e.clock(), now=e.clock())
    e.drain()
    assert texts(ann.read()) == []


def test_a_flow_goes_on_after_a_pause(e):
    """The visitor may be away by then: the message waits in the conversation."""
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 3 * 86400, "next": "last"},
                           "last": {"type": "message", "blocks": [{"type": "text", "text": "Later"}], "next": "end"}}))
    ann = Visitor(e)
    ann.say("go")
    e.clock.advance(3 * 86400 + 1)
    e.drain()
    assert texts(ann.read()) == ["Later"]


def test_dry_run_writes_nothing(make):
    e = make(dry_run=True)
    publish(e, flow())
    assert texts(Visitor(e).say("go")) == []


def test_the_logs_hold_no_words_and_no_keys(e, caplog):
    publish(e, flow())
    with caplog.at_level(logging.DEBUG), serving(e) as call:
        ann = Visitor(e)
        ann.say("go")
        call("POST", "/chat/messages", json.dumps({"id": "client-0009", "text": "private words"}), Origin=SITE, **ann.auth)
        e.drain()
    assert ann.key not in caplog.text and "private words" not in caplog.text and "Send it?" not in caplog.text


def test_the_panel_gets_what_it_shows(make):
    e = make(options={"title": "Clay"})
    about = e.channel.site_chat
    assert about["script_url"] == "https://bot.example/chat-shop/chat.js" and about["allowed_origins"] == [SITE]
    assert about["preview_url"] == "https://bot.example/chat-shop/chat/preview" and about["title"] == "Clay"
    assert make(public_url="").channel.site_chat["script_url"] is None


@pytest.mark.parametrize("options", [
    {"allowed_origins": SITE}, {"allowed_origins": ["*"]}, {"allowed_origins": ["http://shop.example"]},
    {"allowed_origins": [SITE + "/"]}, {"allowed_origins": ["https://Shop.example"]}, {"allowed_origins": [SITE + ":443"]},
    {"allowed_origins": ["https://*.example"]}, {"allowed_origins": [None]}, {"title": ""}, {"title": "x" * 41},
    {"greeting": 5}, {"greeting": "x" * 501}, {"color": "red"}, {"color": "#fff"}, {"privacy_url": "http://shop.example"},
    {"privacy_url": "javascript:alert(1)"}, {"colour": "#1c6b52"}])
def test_wrong_settings_are_named(make, options):
    with pytest.raises(ValueError, match="web"):
        make(options=options)


def test_settings_that_fit(make):
    make(options={"allowed_origins": ["http://localhost:3000", "https://xn--e1afmkfd.example"]})
    with pytest.raises(ValueError, match="follow_gate"):
        make(limits={"follow_gate": True})


def test_no_secrets_are_needed(tmp_path):
    acc = Account(name="shop", username="", ig_user_id="shop", app_id="", state_dir=tmp_path, runtime_dir=tmp_path,
                  channel="web", limits=Limits(follow_gate=False))
    for name in ("access_token", "app_secret", "verify_token"):
        (tmp_path / name).write_text("")
    assert cli._secrets(acc, str(tmp_path)).access_token == ""
    with pytest.raises(Exception):
        load_secrets(str(tmp_path))


def test_the_whole_program_starts_without_secrets_and_stops_while_somebody_waits(tmp_path, monkeypatch):
    """The real `serve` over loopback; only the Unix socket and the signals are doubles, as in test_control_service."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (tmp_path / "account.toml").write_text(f"""
name = "shop"
channel = "web"
account_id = "shop-site"
listen_port = {port}
[web]
allowed_origins = ["{SITE}"]
[limits]
sends_min_gap_s = 0
""", encoding="utf-8")
    (tmp_path / "credentials").mkdir()
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path / "run"))
    handlers, codes = [], []
    quiet = SimpleNamespace(shutdown=lambda: None, close=lambda timeout=None: None)
    monkeypatch.setattr(cli.admin, "serve", lambda *a, **kw: quiet)
    monkeypatch.setattr(cli.signal, "signal", lambda number, handler: handlers.append(handler))
    args = SimpleNamespace(account=str(tmp_path / "account.toml"), secrets=str(tmp_path / "credentials"))
    program = threading.Thread(target=lambda: codes.append(cli.cmd_serve(args)), daemon=True)
    program.start()
    until(lambda: handlers)

    def call(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request(method, path, body, {"Origin": SITE, **headers})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    status, body = call("POST", "/chat/session")
    assert status == 201
    auth = {"Authorization": "Bearer " + body["key"]}
    status, body = call("POST", "/chat/messages", json.dumps({"id": "client-0001", "text": "hi"}), **auth)
    assert status == 202
    out = []
    waiting = threading.Thread(target=lambda: out.append(call("GET", f"/chat/messages?after={body['id']}", **auth)))
    waiting.start()
    time.sleep(.3)
    began = time.monotonic()
    handlers[0]()
    waiting.join(10)
    program.join(15)
    assert codes == [0] and out == [(200, {"messages": []})] and time.monotonic() - began < 10
