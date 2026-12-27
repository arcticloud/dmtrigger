"""The MAX channel through the real engine, queue and worker. No request leaves the machine.

The webhook bodies are the ones of MAX's own client library (max-messenger/max-bot-api-client-go, stabs/webhook.*.json)
and of dev.max.ru; only the ids of our bot and the texts are changed.
"""
import copy
import hashlib
import itertools
import json
import logging
import ssl
import urllib.error
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin, channels
from dmtrigger.channels import base
from dmtrigger.channels.base import NotSent
from dmtrigger.channels.max import API, UPDATES, Max
from dmtrigger.channels.max_ca import ROOT_PEM
from dmtrigger.contacts import ContactError, set_consent
from dmtrigger.erasure import erase_account, erase_contact
from dmtrigger.flow_runs import start
from dmtrigger.inbox import manual_reply
from dmtrigger.window import NO_WINDOW

BOT, ANN = 229229229, 123456789
TOKEN, SECRET = "AAHdq-made_up", "made-up-secret-of-the-webhook"
HOOK = {"X-Max-Bot-Api-Secret": SECRET}
URL = "https://bot.example.com/max"
CHANNEL = -70801090403050
CARD = {"title": "Tea", "subtitle": "Green", "image_url": "https://cdn.example/tea.jpg"}
JOHN = {"user_id": ANN, "first_name": "John", "last_name": "Doe", "is_bot": False,
        "last_activity_time": 1775024330000, "name": "John Doe"}
UNIBOT = {"user_id": BOT, "first_name": "UniBot", "username": "unit_bot", "is_bot": True,
          "last_activity_time": 1775026702261, "name": "UniBot"}


@pytest.fixture(autouse=True)
def slow_people(monkeypatch):
    """A second passes between two looks at the clock that paces the acknowledgements."""
    ticks = itertools.count(1)
    monkeypatch.setattr("dmtrigger.channels.max.monotonic", lambda: float(next(ticks)))


@pytest.fixture
def make(tmp_path):
    opened = []

    def build(proven=True, **kw):
        folder = tmp_path / str(len(opened))
        folder.mkdir()
        e = channel_env(folder, "max", **{"account_id": str(BOT), "token": TOKEN, "app_secret": "",
                                          "verify_token": SECRET, **kw})
        opened.append(e)
        if proven:                                                              # the question whose key this is
            assert e.channel.token_health().ok
            e.net.calls.clear()
            e.net.headers.clear()
        return e
    yield build
    for e in opened:
        e.store.close()


@pytest.fixture
def e(make):
    return make()


def ms(e):
    return int(e.clock() * 1000)


def message(e, text="go", mid="mid.000000000adf429c019d47b1ce4600ff", user=JOHN, to=BOT, chat="dialog", **body):
    return {"message": {
        "recipient": {"chat_id": 182182182, "chat_type": chat, "user_id": to}, "timestamp": ms(e),
        "body": {"mid": mid, "seq": 116327994376978687, "text": text, **body}, "sender": user},
        "timestamp": ms(e), "user_locale": "ru", "update_type": "message_created"}


def started(e, payload=None, user=JOHN, at=None):
    return {"timestamp": at or ms(e), "chat_id": 182182182, "user": user, "user_locale": "ru",
            "user_id": user["user_id"], "update_type": "bot_started", **({"payload": payload} if payload else {})}


def press(e, payload, press_id="f9LHodD0cOJf4_DkJGeq8BkDgc5vgSwZ", user=JOHN, chat="dialog", sender=UNIBOT, buttons=None):
    return {"callback": {"timestamp": ms(e), "callback_id": press_id, "user": user, "payload": payload},
            "message": {"recipient": {"chat_id": 182182182, "chat_type": chat, "user_id": user["user_id"]},
                        "timestamp": 1775026671403, "sender": sender,
                        "body": {"mid": "mid.000000000adf429c019d47d58f2b3d9e", "seq": 116328147937082782, "text": "Hello",
                                 **({"attachments": [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]}
                                    if buttons else {})}},
            "timestamp": 1775025604499, "user_locale": "ru", "update_type": "message_callback"}


def go(e, update):
    e.feed(update)
    e.drain()


def calls(e, path="/messages", method="POST"):
    """(query, body) of the calls so far."""
    out = []
    for (verb, url, body), headers in zip(e.net.calls, e.net.headers):
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}" == API and headers["Authorization"] == TOKEN and TOKEN not in url
        if (verb, parts.path) == (method, path):
            out.append(({k: v[0] for k, v in parse_qs(parts.query).items()}, body))
    return out


def texts(e):
    return [body.get("text") for _, body in calls(e)]


def keyboard(body):
    (board,) = [a for a in body["attachments"] if a["type"] == "inline_keyboard"]
    return board["payload"]["buttons"]


def answers(e, table):
    """Answers by path; the rest succeed."""
    rest = {"/me": UNIBOT}
    e.net.answer = lambda verb, url, body: table.get(
        path := urlsplit(url).path, (200, rest.get(path, e.channel.DRY)))


def text(value, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": value}], **({"next": "end"} | kw)}


def more_flow(kind="buttons"):
    block = {"type": "buttons", "buttons": [{"id": "more", "type": "postback", "title": "More", "next": "second"},
                                            {"id": "site", "type": "url", "title": "Site", "url": "https://example.com/"}]}
    if kind == "quick_replies":
        block = {"type": "quick_replies", "replies": [{"id": "y", "title": "Yes", "next": "second"}]}
    return graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi {{contact.first_name}}"}, block]},
                       "second": text("Here")})


def hello(e, value="Hi"):
    publish(e, graph_spec({"first": text(value)}))


def link_flow(*refs):
    spec = graph_spec({"first": text("Ref {{trigger.ref}}")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {"ref": list(refs)}}]
    return spec


def send_status(e):
    return e.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"]


# ------------------------------------------------------------------------------------------------ the whole way
def test_a_flow_from_the_word_to_the_second_message(e):
    publish(e, more_flow())
    go(e, message(e))
    (query, body), = calls(e)
    assert query == {"user_id": str(ANN)} and body["text"] == "Hi John" and "format" not in body
    (more,), (site,) = keyboard(body)
    assert site == {"type": "link", "text": "Site", "url": "https://example.com/"}
    assert (more["type"], more["text"]) == ("callback", "More") and more["payload"].startswith("dmtrigger2:")

    e.clock.advance(5)
    update = press(e, more["payload"], buttons=keyboard(body))
    go(e, update)
    assert texts(e) == ["Hi John", "Here"]
    assert calls(e, "/answers") == [({"callback_id": update["callback"]["callback_id"]}, {})]
    assert e.store.q1("SELECT text FROM messages WHERE text='More'")           # what the person saw on the button
    e.clock.advance(5)
    go(e, press(e, more["payload"], press_id="another"))                        # a one-time button
    assert texts(e) == ["Hi John", "Here"]


def test_a_code_word_from_the_word_to_the_material(e):
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    go(e, message(e, "\u0433\u0430\u0439\u0434"))
    (_, greeting), = calls(e)
    payload = keyboard(greeting)[0][0]["payload"]
    assert payload.startswith("dmtrigger:")
    go(e, press(e, payload))
    assert keyboard(calls(e)[-1][1]) == [[
        {"type": "link", "text": "\u0417\u0430\u0431\u0440\u0430\u0442\u044c", "url": "https://example.com/gaid"}]]


def test_quick_replies_and_a_press_whose_message_was_deleted(e):
    publish(e, more_flow("quick_replies"))
    go(e, message(e))
    (yes,), = keyboard(calls(e)[0][1])
    assert (yes["type"], yes["text"]) == ("callback", "Yes")
    go(e, {**press(e, yes["payload"]), "message": None})
    assert texts(e) == ["Hi John", "Here"]


def test_an_answer_a_week_later(e):
    assert e.engine.dm_window == NO_WINDOW
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 7 * 86400, "next": "late"}, "late": text("Still here")}))
    go(e, message(e))
    e.clock.advance(7 * 86400 + 1)
    e.drain()
    assert texts(e) == ["Still here"]


def test_stop_is_respected(e):
    hello(e)
    go(e, message(e, "STOP"))
    go(e, message(e, "go", "mid.2"))
    assert calls(e) == []


# ------------------------------------------------------------------------------------------------ links
def test_a_deep_link_starts_its_flow(e):
    publish(e, link_flow("promo_summer2025"))
    publish(e, graph_spec({"first": text("Welcome")}, word="start", flow_id="plain"))
    go(e, started(e, "promo_summer2025"))
    assert texts(e) == ["Ref promo_summer2025"]
    go(e, started(e, user={**JOHN, "user_id": 2}))
    go(e, started(e, "winter", user={**JOHN, "user_id": 3}))
    go(e, started(e, "<x>", user={**JOHN, "user_id": 4}))
    assert texts(e)[1:] == ["Welcome"] * 3                                      # a link nobody waits for opens the bot


def test_the_documented_example_of_a_link(e):
    """docs/chatbots/bots-coding/prepare: this example has neither is_bot nor first_name."""
    event, = e.channel.parse({
        "update_type": "bot_started", "timestamp": 1573226679188, "chat_id": 1234567890,
        "user": {"user_id": 1234567890, "name": "\u0418\u0432\u0430\u043d", "username": "ivan_petrov"},
        "payload": "promo_summer2025"}, str(BOT))
    assert (event.igsid, event.text, event.at, event.username) == ("1234567890", "/start", 1573226679.188, "ivan_petrov")
    assert (event.referral.kind, event.referral.ref) == ("ref_link", "promo_summer2025")


def test_a_repeated_delivery_is_answered_once(e):
    publish(e, link_flow("a", "b"))
    hello(e)
    first, word = started(e, "a"), message(e)
    for update in (first, first, {**first, "user_locale": "en"}, word, {**word, "user_locale": "en"}):
        go(e, update)
    assert texts(e) == ["Ref a", "Hi"]
    go(e, {**first, "payload": "b"})                                            # another link in the same millisecond
    assert texts(e) == ["Ref a", "Hi", "Ref b"]


def test_presses_are_told_apart_by_their_time(e):
    one = press(e, "x")
    e.clock.advance(1)
    two = press(e, "x")
    ids = [e.channel.parse(u, str(BOT))[0].mid for u in (one, one, two)]
    assert ids[0] == ids[1] != ids[2]


# ------------------------------------------------------------------------------------------------ answers of MAX
def error(code):
    return {"code": code, "message": "echo of a secret text"}


@pytest.mark.parametrize("step,status", [
    ((403, error("chat.denied")), "failed"), ((400, error("proto.payload")), "failed"), ((404, error("not.found")), "failed"),
    ((500, None), "unconfirmed"), ((503, None), "unconfirmed"), ((200, None), "unconfirmed"), ((200, {}), "unconfirmed"),
    ((408, None), "unconfirmed"), ((302, None), "unconfirmed"), (TimeoutError(), "unconfirmed"),
    ((200, {"message": {}}), "unconfirmed"), ((200, {"message": {"body": None}}), "unconfirmed"),
    ((200, {"message": {"body": {"mid": ""}}}), "unconfirmed"), ((200, {"success": True}), "unconfirmed"),
    ((200, {"success": False, "code": "x"}), "unconfirmed")])
def test_a_send_that_failed_or_is_unclear_is_not_repeated(e, step, status):
    hello(e)
    e.net.script = [step]
    go(e, message(e))
    e.clock.advance(3600)
    e.drain()
    assert len(calls(e)) == 1 and send_status(e) == status


@pytest.mark.parametrize("step", [(400, error("attachment.not.ready")), NotSent("x")])
def test_what_was_surely_not_sent_is_tried_again(e, step):
    hello(e)
    e.net.script = [step]
    go(e, message(e))
    e.clock.advance(29)
    e.drain()
    assert len(calls(e)) == 1
    e.clock.advance(2)
    e.drain()
    assert len(calls(e)) == 2 and send_status(e) == "done"


def test_429_pauses_the_account(e):
    hello(e)
    e.net.script = [(429, error("too.many.requests"))]
    go(e, message(e))
    e.clock.advance(14 * 60)
    e.drain()
    assert len(calls(e)) == 1
    e.clock.advance(4 * 60)
    e.drain()
    assert len(calls(e)) == 2 and send_status(e) == "done"


def test_a_dead_token_stops_everything(e):
    hello(e)
    e.net.script = [(401, error("verify.token"))]
    go(e, message(e))
    go(e, message(e, mid="mid.2", user={**JOHN, "user_id": 2}))
    assert len(calls(e)) == 1 and e.store.get_state("token_blocked")


def test_classify(e):
    def outcome(status, payload, sends):
        return e.channel.classify(status, payload, {}, sends=sends).outcome
    assert outcome(200, {"message": {"body": {"mid": "mid.1"}}}, True) == "ok"
    assert outcome(200, {"success": True}, False) == "ok" and outcome(200, {"success": True}, True) == "unconfirmed"
    assert outcome(200, {"success": False, **error("not.found")}, False) == "permanent"
    assert outcome(500, {}, False) == "retry" and outcome(429, {}, True) == "rate_limit"
    assert "secret" not in repr(e.channel.classify(400, error("proto.payload"), {}, sends=True))
    assert e.channel.classify(400, error("Bad words here"), {}, sends=True).data is None


def test_a_crash_in_the_middle_of_a_send(e):
    hello(e)
    e.feed(message(e))
    e.channel.transport = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        e.drain()
    assert send_status(e) == "sending"
    e.channel.transport = e.net
    e.worker.recover()
    e.clock.advance(3600)
    e.drain()
    assert send_status(e) == "unconfirmed" and calls(e) == []


def test_a_failed_acknowledgement_changes_nothing(e):
    publish(e, more_flow())
    go(e, message(e))
    answers(e, {"/answers": (400, error("proto.payload"))})
    go(e, press(e, keyboard(calls(e)[0][1])[0][0]["payload"]))
    assert texts(e) == ["Hi John", "Here"]


# ------------------------------------------------------------------------------------------------ what comes in
def test_only_the_secret_of_the_webhook_opens_it(e, make):
    assert e.channel.verify(HOOK, b"{}")
    for headers in ({}, {"X-Max-Bot-Api-Secret": ""}, {"X-Max-Bot-Api-Secret": SECRET.upper()},
                    {"X-Max-Bot-Api-Secret": "\u00e9\udcff"}, {"X-Telegram-Bot-Api-Secret-Token": SECRET}):
        assert not e.channel.verify(headers, b"{}")
    empty = make(verify_token="").channel
    assert not empty.verify({"X-Max-Bot-Api-Secret": ""}, b"{}") and not empty.verify(HOOK, b"{}")
    assert e.channel.handshake({"hub.mode": "subscribe", "hub.verify_token": SECRET, "hub.challenge": "1"}) is None


def test_foreign_shapes_are_ignored(e):
    hello(e)
    plain, robot = message(e), {**JOHN, "is_bot": True}
    without_body = copy.deepcopy(plain)
    without_body["message"]["body"] = None                                      # documented for a forwarded message
    channel_comment = {"message": {"recipient": {"chat_type": "channel", "chat_id": CHANNEL, "post_id": "mid.fff"},
                                   "timestamp": 1788528471428, "body": {"mid": "mid.fff", "seq": 1, "text": "go"}},
                       "timestamp": 1788528471428, "update_type": "comment_created"}
    ignored = [message(e, chat="chat"), message(e, chat="channel"), message(e, to=BOT + 1), message(e, user=robot),
               message(e, user=UNIBOT), message(e, user=None), message(e, user={**JOHN, "user_id": str(ANN)}),
               message(e, None), message(e, "  "), message(e, ["go"]), message(e, mid=None), without_body, channel_comment,
               {**channel_comment, "update_type": "message_created"}, {**plain, "update_type": "message_edited"},
               {**plain, "update_type": ["message_created"]}, {"message": plain["message"]},
               started(e, user=robot), {**started(e), "timestamp": None}, {**stopped(e, robot)}, {**stopped(e), "timestamp": None},
               {**started(e), "update_type": "dialog_removed"}, {**started(e), "update_type": "dialog_cleared"},
               press(e, "x", user=robot), press(e, "x", chat="chat"), press(e, "x", sender={**UNIBOT, "user_id": 1}),
               press(e, ""), press(e, "x", press_id=""), {"update_type": "message_callback"}, {}, [], None, "go"]
    for update in ignored:
        assert e.channel.parse(update, str(BOT)) == [], update
        go(e, update)
    assert calls(e) == [] and not e.store.q("SELECT 1 FROM contacts")
    assert not e.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")


def all_values(store):
    for (table,) in store.q("SELECT name FROM sqlite_master WHERE type='table'"):
        for row in store.q(f'SELECT * FROM "{table}"'):
            for v in tuple(row):
                yield table, bytes(v).decode() if isinstance(v, bytes) else str(v)


def busy_person(e):
    publish(e, link_flow("summer"))
    publish(e, more_flow())
    go(e, started(e, "summer"))
    go(e, message(e))
    go(e, press(e, keyboard(calls(e)[1][1])[0][0]["payload"], buttons=keyboard(calls(e)[1][1])))


def test_erasure_leaves_no_id(e):
    busy_person(e)

    def traces():
        return [(t, v) for t, v in all_values(e.store) if str(ANN) in v or "John" in v or "0adf429c" in v]
    assert {"contacts", "inbox", "seen_events"} <= {t for t, _ in traces()}
    assert erase_contact(e.store, str(ANN), now=e.clock())
    assert traces() == []


def test_another_account_inherits_nothing(e):
    busy_person(e)
    erase_account(e.store, now=e.clock())
    assert not [t for t, v in all_values(e.store) if str(ANN) in v or "John" in v]


# ------------------------------------------------------------------------------------------------ what goes out
def test_an_image_and_cards(e):
    buy = {"type": "web_url", "title": "Buy", "url": "https://example.com/tea"}
    ask = {"type": "postback", "title": "Ask", "payload": "ask"}
    picture = {"type": "image", "payload": {"url": CARD["image_url"]}}
    assert e.channel.dm_image(str(ANN), CARD["image_url"]).ok
    assert e.channel.dm_cards(str(ANN), [{**CARD, "buttons": [buy]}]).ok
    assert e.channel.dm_cards(str(ANN), [{**CARD, "buttons": [buy, ask]}, {"title": "C" * 80, "buttons": [ask]}]).ok
    assert e.channel.dm_cards(str(ANN), [{**CARD, "buttons": [ask] * 3}] * 10).ok
    image, one, many, full = (body for _, body in calls(e))
    assert image == {"attachments": [picture]}
    assert one == {"text": "Tea\nGreen", "attachments": [picture, {"type": "inline_keyboard", "payload": {
        "buttons": [[{"type": "link", "text": "Buy", "url": buy["url"]}]]}}]}
    assert many["text"] == "Tea\nGreen\n\n" + "C" * 80 and many["attachments"][0] == picture
    assert [row[0]["text"] for row in keyboard(many)] == ["Tea: Buy", "Tea: Ask", "C" * 29 + "\u2026: Ask"]
    assert len(full["attachments"]) == 11 and len(keyboard(full)) == 30         # MAX allows 12 attachments and 30 rows


def test_limits_of_a_message(e):
    fox = "\U0001f98a"
    e.channel.dm_text(str(ANN), fox * 4000)
    e.channel.dm_buttons(str(ANN), "Hi", [{"type": "postback", "title": "T" * 200, "payload": "p" * 1000}] * 40)
    (_, long_text), (_, board) = calls(e)
    assert long_text == {"text": fox * 1999 + "\u2026"}
    assert len(keyboard(board)) == 30
    assert keyboard(board)[0] == [{"type": "callback", "text": "T" * 127 + "\u2026", "payload": "p" * 1000}]


# ------------------------------------------------------------------------------------------------ the subscription
@pytest.mark.parametrize("status,body,answer,known", [
    (200, {"members": [{"user_id": ANN, "is_admin": False}]}, "yes", True), (200, {"members": []}, "no", False),
    (200, {"members": [{"user_id": 5}]}, "no", False), (200, {}, "no", None), (403, error("chat.denied"), "no", None),
    (404, error("chat.not.found"), "no", None), (500, None, "no", None)])
def test_the_subscription_decides(make, status, body, answer, known, caplog):
    e = make(options={"subscribe_chat": CHANNEL})
    path = f"/chats/{CHANNEL}/members"
    answers(e, {path: (status, body)})
    publish(e, graph_spec({
        "first": {"type": "condition", "branches": [
            {"when": {"field": "contact.is_follower", "op": "is_true"}, "next": "yes"}], "else": "no"},
        "yes": text("yes"), "no": text("no")}))
    go(e, message(e))
    for _ in range(6):                                                          # a read that failed is repeated
        e.clock.advance(300)
        e.drain()
    assert calls(e, path, "GET")[0] == ({"user_ids": str(ANN)}, None)
    assert texts(e) == [answer]
    assert e.channel.follows_us(str(ANN))[0] is known
    assert ("administrator" in caplog.text) == (status in (403, 404)) and "secret text" not in caplog.text


def test_without_the_option_nobody_is_asked(e):
    follows, name, r = e.channel.follows_us(str(ANN))
    assert (follows, name, r.ok, e.net.calls) == (None, None, True, [])


def test_the_log_tells_the_number_of_a_channel(e, caplog):
    caplog.set_level(logging.INFO)
    go(e, {"timestamp": 1775025604499, "chat_id": CHANNEL, "is_channel": True, "update_type": "bot_added"})
    assert f"the channel {CHANNEL}" in caplog.text and calls(e) == []


def test_an_older_stop_does_not_hide_a_newer_one(e):
    hello(e)
    go(e, message(e, "nothing"))
    at = ms(e)
    e.clock.advance(300)
    go(e, stopped(e, at=at + 300_000))
    go(e, stopped(e, at=at + 200_000))
    go(e, started(e, at=at + 250_000))                                          # between the two
    assert e.store.q1("SELECT bot_stopped_at FROM contacts")[0] == at / 1000 + 300
    go(e, message(e, "go", "mid.2"))
    assert texts(e) == ["Hi"]


def thread(e):
    return e.store.q1("SELECT id FROM threads")["id"]


def test_a_refusal_shows_that_the_bot_was_stopped(e):
    """The event about it was lost. Nothing else is tried, and the person comes back by writing."""
    publish(e, slow_flow())
    go(e, message(e))
    e.clock.advance(3601)
    e.net.script = [(403, error("chat.denied"))]
    e.drain()
    assert e.store.q1("SELECT bot_stopped_at FROM contacts")[0] and consent(e) is None
    assert e.store.q1("SELECT state FROM flow_runs")["state"] in ("cancelled", "failed")
    with pytest.raises(ContactError):
        manual_reply(e.store, thread(e), "Hello", request_id="a", now=e.clock())
    e.clock.advance(5)
    go(e, message(e, "go", "mid.2"))
    assert texts(e)[-1] == "One"


def test_a_used_button_still_shows_that_the_person_is_here(e):
    button = {"id": "b", "type": "postback", "title": "More", "next": "second"}
    publish(e, graph_spec({"first": {"type": "message", "blocks": [
        {"type": "text", "text": "Hi"}, {"type": "buttons", "buttons": [button]}]}, "second": text("Here")}))
    go(e, message(e))
    payload = keyboard(calls(e)[0][1])[0][0]["payload"]
    go(e, press(e, payload, "one"))
    e.clock.advance(2 * 86400)
    go(e, press(e, payload, "two"))
    assert texts(e) == ["Hi", "Here"]
    assert e.store.q1("SELECT last_user_action_at FROM contacts")[0] == ms(e) / 1000


# ------------------------------------------------------------------------------------------------ setup
def test_a_webhook_without_all_events_is_registered_again(make, caplog):
    e = make(public_url=URL)
    status, body = subscriptions(URL + "/webhook")
    table = {"/subscriptions": (status, body)}
    answers(e, table)
    e.drain()
    body["subscriptions"][0]["update_types"] = list(UPDATES)
    e.clock.advance(3601)
    e.drain()
    assert len(registered(e)) == 1
    body["subscriptions"][0]["update_types"] = ["message_created"]
    e.clock.advance(3601)
    e.drain()
    assert len(registered(e)) == 2 and "a part of its events" in caplog.text


def subscriptions(*urls):
    """The list, and also the answer to a registration, which has the same path."""
    return 200, {"success": True, "subscriptions": [{"url": u, "time": 1775025604499, "update_types": None} for u in urls]}


def registered(e):
    return calls(e, "/subscriptions")


def test_the_webhook_is_registered_and_watched(make, caplog):
    e = make(proven=False, public_url=URL)
    table = {"/me": (200, UNIBOT), "/subscriptions": subscriptions()}
    answers(e, table)
    e.drain()
    wanted = ({}, {"url": URL + "/webhook", "update_types": UPDATES, "secret": SECRET})
    assert registered(e) == [wanted]
    table["/subscriptions"] = subscriptions(URL + "/webhook")
    for _ in range(3):
        e.clock.advance(3601)
        e.drain()
    assert registered(e) == [wanted] and "dropped" not in caplog.text
    table["/subscriptions"] = subscriptions()                                   # eight hours of failures
    e.clock.advance(3601)
    e.drain()
    assert registered(e) == [wanted] * 2 and "dropped" in caplog.text
    assert len(calls(e, "/me", "GET")) == 1


@pytest.mark.parametrize("bad", [{}, {"success": None}, {"subscriptions": []}])
def test_an_unclear_answer_registers_nothing(make, caplog, bad):
    e = make(public_url=URL)
    answers(e, {"/subscriptions": subscriptions()})
    e.net.script = [(200, bad)]
    e.drain()
    assert "webhook not registered" in caplog.text
    e.clock.advance(61)
    e.drain()
    assert len(registered(e)) == 2
    e.clock.advance(61)
    e.drain()
    assert len(registered(e)) == 2


def test_an_unclear_list_of_webhooks_changes_nothing(make, caplog):
    e = make(public_url=URL)
    table = {"/subscriptions": subscriptions(URL + "/webhook")}
    answers(e, table)
    e.drain()
    table["/subscriptions"] = (200, {})
    e.clock.advance(3601)
    e.drain()
    assert len(registered(e)) == 1 and "dropped" not in caplog.text


def test_a_refused_webhook_is_tried_again(make, caplog):
    e = make(public_url=URL)
    answers(e, {"/me": (200, UNIBOT), "/subscriptions": subscriptions("https://other.example/hook")})
    e.net.script = [(200, {"success": False, **error("bad.url")})]
    e.drain()
    e.clock.advance(61)
    e.drain()
    assert len(registered(e)) == 2 and "code bad.url" in caplog.text and "secret text" not in caplog.text
    assert "another webhook" in caplog.text and "other.example" not in caplog.text


@pytest.mark.parametrize("address", [{}, {"public_url": URL}])
def test_the_token_of_another_bot_sends_nothing(make, caplog, address):
    e = make(proven=False, **address)
    answers(e, {"/me": (200, {**UNIBOT, "user_id": 77})})
    hello(e)
    go(e, message(e))
    e.clock.advance(1800)
    e.drain()
    assert [urlsplit(url).path for _, url, _ in e.net.calls] == ["/me"]
    assert e.store.q1("SELECT 1 FROM jobs WHERE status='pending'")
    assert e.store.get_state("token_blocked") and "the bot 77" in caplog.text
    assert e.store.q1("SELECT 1 FROM events WHERE json_extract(meta, '$.code')='meta_token_rejected'")


@pytest.mark.parametrize("address", [{}, {"public_url": URL}])
@pytest.mark.parametrize("failure", [(500, None), (200, {}), TimeoutError()])
def test_nothing_is_sent_until_max_has_said_whose_token_it_is(make, address, failure):
    e = make(proven=False, **address)

    def fails(verb, url, body):
        if isinstance(failure, Exception):
            raise failure
        return failure
    e.net.answer = fails
    hello(e)
    go(e, message(e))
    e.clock.advance(61)
    e.drain()
    assert {urlsplit(url).path for _, url, _ in e.net.calls} == {"/me"} and len(e.net.calls) == 2
    assert not e.store.get_state("token_blocked")
    answers(e, {"/subscriptions": subscriptions(URL + "/webhook")})
    e.clock.advance(61)
    e.drain()
    assert texts(e) == ["Hi"]


def test_a_corrected_number_of_the_bot_is_enough(e, make):
    assert make(proven=False, account_id="77").channel.token_fp != e.channel.token_fp      # token_blocked is lifted


def test_without_an_address_nothing_is_registered(e, caplog):
    e.drain()
    e.clock.advance(7200)
    e.drain()
    assert e.net.calls == [] and caplog.text.count("public_url") == 1


def test_token_health(e):
    answers(e, {"/me": (200, UNIBOT)})
    assert e.channel.token_health().ok
    answers(e, {"/me": (401, error("verify.token"))})
    assert e.channel.token_health().outcome == "token"
    answers(e, {"/me": (200, {})})
    assert e.channel.token_health().outcome == "retry"


@pytest.mark.parametrize("bad", [
    {"token": "a b"}, {"account_id": "unit_bot"}, {"verify_token": "vt"}, {"verify_token": "a" * 23},
    {"verify_token": "with_underscore_in_the_middle"},
    {"verify_token": "a" * 257}, {"public_url": "https://bot.example.com:8443/max"},
    {"options": {"subscribe_chat": "@channel"}}, {"options": {"subscribe_chat": True}}, {"options": {"chat": 1}}])
def test_wrong_settings_stop_the_start(make, bad):
    with pytest.raises(ValueError):
        make(**bad)


def test_the_root_certificate_is_the_published_one_and_only_for_max():
    assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(ROOT_PEM)).hexdigest().upper() == (
        "D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31")

    def roots(transport):
        opener = transport.keywords["opener"] if hasattr(transport, "keywords") else base._OPENER
        (handler,) = [h for h in opener.handlers if hasattr(h, "https_open")]
        context = handler._context
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        return {dict(pair[0] for pair in c["subject"]).get("commonName") for c in context.get_ca_certs()}
    assert "Russian Trusted Root CA" in roots(Max.network())
    assert "Russian Trusted Root CA" not in roots(channels.channel_class("telegram").network())


def test_a_refused_certificate_means_not_sent(monkeypatch):
    class Opener:
        def open(self, *a, **kw):
            raise urllib.error.URLError(ssl.SSLCertVerificationError("x"))
    with pytest.raises(NotSent):
        base.urllib_transport("POST", "https://example.com/", {}, b"{}", opener=Opener())


def test_the_token_is_never_shown(make, caplog):
    caplog.set_level(logging.DEBUG)
    e = make(public_url=URL, options={"subscribe_chat": CHANNEL})
    answers(e, {"/me": (200, UNIBOT)})
    hello(e)
    for n, step in enumerate(((500, None), TimeoutError(), RuntimeError("x"), (401, error("verify.token")))):
        e.net.script = [step] * 3
        go(e, message(e, mid=f"mid.{n}"))
        go(e, press(e, "x", press_id=str(n)))
        e.clock.advance(61)
    dry = channels.make_channel(SimpleNamespace(**{**vars(e.acc), "dry_run": True}), e.channel._secrets)
    dry.bind(e.store)
    assert dry.start() and dry.dm_text(str(ANN), "Hi").ok
    shown = caplog.text + repr(e.channel) + repr(e.channel.dm_text(str(ANN), "Hi")) + repr(dry) + repr(e.channel._secrets)
    assert caplog.records and TOKEN not in shown and SECRET not in shown
    assert TOKEN not in json.dumps([url for _, url, _ in e.net.calls])


# ------------------------------------------------------------------------------------------------ a press without a message
def without_message(e, payload, **kw):
    return {**press(e, payload, **kw), "message": None}


def test_a_press_without_a_message_counts_only_with_a_button_sent_to_this_person(e):
    BOB = {**JOHN, "user_id": 5}
    listener = graph_spec({"first": text("Pressed")}, flow_id="listener")
    listener["triggers"] = [{"id": "t", "type": "postback", "match": {"payload": "anything"}}]
    publish(e, listener)
    publish(e, more_flow())
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    go(e, message(e))
    go(e, message(e, "\u0433\u0430\u0439\u0434", "mid.2"))
    more, word = (keyboard(body)[0][0]["payload"] for _, body in calls(e))
    assert more.startswith("dmtrigger2:") and word.startswith("dmtrigger:")
    sent = len(calls(e))
    for payload in ("anything", "dmtrigger3:1", "dmtrigger:1:g", "dmtrigger2:1", more[:-1] + "x", word[:-1] + "x"):
        go(e, without_message(e, payload, press_id=payload))
    for payload in ("anything", more, word):                                    # Bob has never written to the bot
        go(e, without_message(e, payload, press_id=payload, user=BOB))
    assert len(calls(e)) == sent and calls(e, "/answers") == []
    assert [r["igsid"] for r in e.store.q("SELECT igsid FROM contacts")] == [str(ANN)]
    assert not [v for table, v in all_values(e.store) if table != "inbox" and v.startswith(("5:", "pb:5:"))]
    go(e, without_message(e, more, press_id="a"))
    go(e, without_message(e, word, press_id="b"))
    assert len(calls(e)) == sent + 2 and "Here" in texts(e) and len(calls(e, "/answers")) == 2


# ------------------------------------------------------------------------------------------------ acknowledgements
def test_a_press_is_acknowledged_once(e):
    one = press(e, "x")
    for update in (one, {**one, "user_locale": "en"}, {**one, "user_locale": "de"}):
        go(e, update)
    assert len(calls(e, "/answers")) == 1


def test_a_paused_account_acknowledges_nothing(e):
    e.net.script = [(429, error("too.many.requests"))]
    for n in range(4):                                                          # the first answer pauses the account
        e.feed(press(e, "x", press_id=str(n), user={**JOHN, "user_id": n + 1}))
    e.drain()
    assert len(calls(e, "/answers")) == 1
    until = e.store.get_state("pause_all_until")
    e.clock.advance(60)
    go(e, press(e, "x", press_id="later"))
    assert len(calls(e, "/answers")) == 1 and e.store.get_state("pause_all_until") == until
    e.clock.t = until + 1
    go(e, press(e, "x", press_id="after"))
    assert [query["callback_id"] for query, _ in calls(e, "/answers")] == ["0", "after"]
    assert not e.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")


def test_acknowledgements_are_paced(e, monkeypatch):
    now, sent = [100.0], []
    monkeypatch.setattr("dmtrigger.channels.max.monotonic", lambda: now[0])
    monkeypatch.setattr("dmtrigger.channels.max.sleep", lambda s: now.__setitem__(0, now[0] + s))
    e.net.answer = lambda verb, url, body: (sent.append(now[0]), (200, e.channel.DRY))[1]
    for n in range(5):
        e.feed(press(e, "x", press_id=f"ann{n}"))
    for who in range(1, 11):
        e.feed(press(e, "x", press_id=f"p{who}", user={**JOHN, "user_id": who}))
    e.drain()
    pressed = [query["callback_id"] for query, _ in calls(e, "/answers")]
    assert pressed == ["ann0", *(f"p{who}" for who in range(1, 11))]            # MAX allows two in a second in one dialog
    assert all(b - a >= 0.099 for a, b in zip(sent, sent[1:]))                  # and 30 requests in a second in total
    now[0] += 1
    go(e, press(e, "x", press_id="ann9"))
    assert calls(e, "/answers")[-1][0]["callback_id"] == "ann9"


# ------------------------------------------------------------------------------------------------ the person stops the bot
def stopped(e, user=JOHN, at=None):
    """stabs/webhook.bot_stopped.json"""
    return {"chat_id": 182182182, "user": user, "timestamp": at or ms(e), "user_locale": "ru", "update_type": "bot_stopped"}


def consent(e):
    row = e.store.q1("SELECT optin FROM contact_optins WHERE contact_id=?", (str(ANN),))
    return row and row["optin"]


def slow_flow():
    return graph_spec({"first": text("One", next="wait"), "wait": {"type": "delay", "seconds": 3600, "next": "late"},
                       "late": text("Late")})


def test_the_event_is_ordered():
    assert "bot_stopped" in UPDATES


@pytest.mark.parametrize("optin", [None, "in"])
def test_who_stops_the_bot_gets_nothing_until_the_next_start(e, optin):
    publish(e, slow_flow())
    go(e, message(e))
    if optin:
        with e.store.tx() as c:
            set_consent(c, str(ANN), optin, now=e.clock())
    e.clock.advance(5)
    go(e, stopped(e))
    assert not e.store.q("SELECT 1 FROM jobs WHERE status='pending'") and consent(e) == optin
    with e.store.tx() as c:                                                     # an occasion from another side
        assert start(c, flow_id="flow", contact_id=str(ANN), now=e.clock(),
                     event={"id": "api:1", "type": "api", "at": e.clock(), "contact_id": str(ANN)}) is None
    thread = e.store.q1("SELECT id FROM threads")["id"]
    with pytest.raises(ContactError, match="has stopped the bot"):
        manual_reply(e.store, thread, "Hello", request_id="r1", now=e.clock())
    go(e, press(e, "x"))
    e.clock.advance(5)
    go(e, started(e))
    e.clock.advance(7200)
    e.drain()
    assert texts(e) == ["One"] and consent(e) == optin                          # the old message does not come back
    go(e, message(e, "go", "mid.2"))
    assert texts(e) == ["One", "One"]


def test_starting_the_bot_again_does_not_lift_a_stop(e):
    hello(e)
    go(e, message(e, "STOP"))
    for update in (stopped, started):
        e.clock.advance(5)
        go(e, update(e))
    go(e, message(e, "go", "mid.2"))
    assert texts(e) == [] and consent(e) == "out"


def test_events_out_of_order(e):
    hello(e)
    go(e, message(e))
    late, early = stopped(e, at=ms(e) + 1000), message(e, "go", "mid.2")
    e.clock.advance(60)
    go(e, started(e))
    go(e, late)                                                                 # it was stopped before the last start
    go(e, message(e, "go", "mid.3"))
    assert texts(e) == ["Hi", "Hi"]
    e.clock.advance(60)
    go(e, stopped(e))
    go(e, early)                                                                # and this was written before the stop
    assert texts(e) == ["Hi", "Hi"]
    e.clock.advance(60)
    go(e, message(e, "go", "mid.4"))                                            # writing needs a started bot: that one was lost
    assert texts(e) == ["Hi", "Hi", "Hi"]


def test_a_stranger_who_stops_the_bot_leaves_nothing(e):
    go(e, stopped(e))
    assert not [v for table, v in all_values(e.store) if table != "inbox" and str(ANN) in v]
    go(e, message(e))
    go(e, stopped(e))
    assert erase_contact(e.store, str(ANN), now=e.clock())
    assert not [v for _, v in all_values(e.store) if str(ANN) in v]


def test_files_are_named_by_their_kinds(e):
    attached = [{"type": "image"}, {"type": "sticker"}, {"type": "audio"}, {"type": "video"}, {"type": "file"}]
    (found,) = e.channel.parse(message(e, "", attachments=attached), str(BOT))
    assert found.text == "" and found.media == ("image", "audio", "video", "file")
    assert e.channel.parse(message(e, "", attachments=[{"type": "sticker"}]), str(BOT)) == []
