"""A VK community through the real engine, queue and worker. No request leaves the machine, all ids are made up.

The shapes of the events follow VK's own schema, github.com/VKCOM/vk-api-schema:
objects.json in callback, messages and wall.
"""
import http.client
import json
import logging
import threading

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin
from dmtrigger.channels import dry_transport, make_channel, refs
from dmtrigger.channels.base import NotSent
from dmtrigger.channels.vk import API, KEY, VERSION, VK
from dmtrigger.api_events import _failure_reason
from dmtrigger.contacts import ContactError, set_consent
from dmtrigger.erasure import erase_account, erase_contact
from dmtrigger.events import Comment, DirectText, Postback
from dmtrigger.flow_defs import FlowError, get_flow
from dmtrigger.inbox import ensure_thread, manual_reply
from dmtrigger.webhook import make_server
from dmtrigger.window import NO_WINDOW

GROUP, ANN, BOB, POST = 700100, 5550001, 5550002, 45
TOKEN, SECRET = "vk1.a.made-up_TOKEN", "made_up_key_of_the_webhook"
WORD = "\u0433\u0430\u0439\u0434"
URL = "https://bot.example.com/vk"
PEOPLE = {ANN: {"id": ANN, "first_name": "Ann", "last_name": "E", "screen_name": "ann_example"},
          BOB: {"id": BOB, "first_name": "Bob", "last_name": "E", "screen_name": f"id{BOB}"}}
RUN = "dmtrigger2:12:first:" + "0a" * 16
MORE = {"id": "b", "type": "postback", "title": "More", "next": "second"}


def error(code):
    return 200, {"error": {"error_code": code, "error_msg": "echo of a secret text", "request_params": []}}


def answers(special=None):
    """Every method answers as documented; ``special`` replaces single ones: {method: (status, payload)}."""
    def answer(verb, url, body):
        method = url.removeprefix(API)
        if method in (special or {}):
            found = special[method]
            return found(body) if callable(found) else found
        return 200, {"response": {
            "users.get": lambda: [PEOPLE[int(body["user_ids"])]], "groups.isMember": lambda: 1,
            "groups.getById": lambda: {"groups": [{"id": GROUP}], "profiles": []},
            "wall.createComment": lambda: {"comment_id": 99, "parents_stack": []}}.get(method, lambda: 777)()}
    return answer


@pytest.fixture
def make(tmp_path):
    opened = []

    def build(**kw):
        folder = tmp_path / str(len(opened))
        folder.mkdir()
        e = channel_env(folder, "vk", **{"account_id": str(GROUP), "token": TOKEN, "app_secret": "",
                                         "verify_token": SECRET, **kw})
        e.net.answer = answers()
        opened.append(e)
        return e
    yield build
    for e in opened:
        e.store.close()


@pytest.fixture
def e(make):
    """Started already: the key is known to be ours."""
    e = make()
    e.drain()
    e.net.calls.clear()
    e.net.headers.clear()
    return e


def event(kind, found, group=GROUP, **more):
    return {"group_id": group, "type": kind, "event_id": "f0e1d2", "v": VERSION, "object": found,
            "secret": SECRET, **more}


def message(e, text="go", number=10, who=ANN, **kw):
    return event("message_new", {
        "message": {"date": int(e.clock()), "from_id": who, "id": 900 + number, "version": 1, "out": 0,
                    "fwd_messages": [], "important": False, "is_hidden": False, "attachments": [],
                    "conversation_message_id": number,
                    "text": text, "peer_id": who, "random_id": 0, **kw},
        "client_info": {"button_actions": ["text", "callback", "open_link"], "keyboard": True, "inline_keyboard": True,
                        "carousel": True, "lang_id": 0}})


def comment(e, text=WORD, number=70, who=ANN, **kw):
    return event("wall_reply_new", {"id": number, "from_id": who, "date": int(e.clock()), "text": text, "post_id": POST,
                                    "owner_id": -GROUP, "parents_stack": [], "thread": {"count": 0}, **kw})


def press(e, button, number=20, who=ANN):
    return message(e, button["action"]["label"], number, who, payload=button["action"]["payload"])


def go(e, body):
    e.feed(body)
    e.drain()


def later(e, seconds=30):
    for _ in range(seconds):
        e.clock.advance(1)
        e.drain()


def calls(e, *methods):
    out = [(url.removeprefix(API), body) for _, url, body in e.net.calls]
    return [c for c in out if c[0] in (methods or ("messages.send", "wall.createComment"))]


def texts(e):
    return [body["message"] for _, body in calls(e, "messages.send")]


def keyboard(body):
    return json.loads(body["keyboard"])


def buttons_of(body):
    return [b for row in keyboard(body)["buttons"] for b in row]


def text(value, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": value}], **({"next": "end"} | kw)}


def asks(value, *items, **kw):
    blocks = [{"type": "text", "text": value}, {"type": "buttons", "buttons": list(items)}]
    return {"type": "message", "blocks": blocks, **kw}


def job(e, kind="send_dm"):
    return e.store.q1("SELECT * FROM jobs WHERE kind=? ORDER BY id DESC", (kind,))


# ------------------------------------------------------------------------------------------------ the whole way
def test_a_word_a_button_a_press(e):
    publish(e, graph_spec({
        "first": asks("Hi {{contact.first_name}}", MORE,
                      {"id": "u", "type": "url", "title": "Site", "url": "https://example.com/"}),
        "second": text("Here")}))
    go(e, message(e))
    (_, body), = calls(e)
    assert (body["peer_id"], body["message"], body["v"]) == (str(ANN), "Hi Ann", VERSION)
    assert 0 < int(body["random_id"]) < 2 ** 31
    more, site = buttons_of(body)
    assert keyboard(body)["inline"] is True and keyboard(body)["one_time"] is False
    assert site == {"action": {"type": "open_link", "link": "https://example.com/", "label": "Site"}}
    assert (more["action"]["type"], more["action"]["label"]) == ("text", "More")

    go(e, press(e, more, who=BOB))                              # somebody else's button
    assert texts(e) == ["Hi Ann"]
    go(e, press(e, more))
    go(e, press(e, more, number=21))                            # a one-time button
    assert texts(e) == ["Hi Ann", "Here"]
    assert e.store.q1("SELECT 1 FROM messages WHERE text='More'")
    assert len(calls(e, "users.get")) == 2                      # one for each person, whatever they send


def test_a_code_word_from_the_word_to_the_material(e):
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    go(e, message(e, WORD))
    (_, greeting), = calls(e)
    assert "ann_example" in greeting["message"]
    go(e, press(e, buttons_of(greeting)[0]))
    assert buttons_of(calls(e)[-1][1])[0]["action"]["link"] == "https://example.com/gaid"


def test_the_follow_check(make):
    e = make(limits={"follow_gate": True})
    member = [0]
    e.net.answer = answers({"groups.isMember": lambda body: (200, {"response": member[0]})})
    spec = make_spec()
    admin.word_add(e.store, spec, now=e.clock())
    go(e, message(e, WORD))
    go(e, press(e, buttons_of(calls(e)[-1][1])[0]))
    later(e, 60)
    assert texts(e)[-1] == spec["not_subscribed"]
    member[0] = 1
    go(e, press(e, buttons_of(calls(e)[-1][1])[0], number=21))
    later(e, 60)
    assert texts(e)[-1] == spec["material"]
    asked = calls(e, "groups.isMember")[0][1]
    assert (asked["group_id"], asked["user_id"]) == (str(GROUP), str(ANN))


@pytest.mark.parametrize("answer,follows", [
    ((200, {"response": 1}), True), ((200, {"response": 0}), False), ((200, {"response": {"member": 1}}), None),
    ((200, {"response": True}), None), (error(15), None)])
def test_what_vk_says_about_a_member(e, answer, follows):
    e.net.answer = answers({"groups.isMember": answer})
    assert e.channel.follows_us(str(ANN))[0] is follows


# ------------------------------------------------------------------------------------------------ links and Start
def test_a_link_with_a_ref_and_the_start_button(e):
    spec = graph_spec({"first": text("Ref {{trigger.ref}}")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {"ref": ["summer-1"]}}]
    publish(e, spec)
    publish(e, graph_spec({"first": text("Welcome")}, word="start", flow_id="plain"))
    start = {"payload": '{"command":"start"}'}
    go(e, message(e, "\u041d\u0430\u0447\u0430\u0442\u044c", ref="summer-1", ref_source="qr", **start))
    assert texts(e) == ["Ref summer-1"]
    go(e, message(e, "\u041d\u0430\u0447\u0430\u0442\u044c", who=BOB, **start))
    go(e, message(e, "\u041d\u0430\u0447\u0430\u0442\u044c", 11, who=BOB, ref="winter", **start))
    assert texts(e)[1:] == ["Welcome", "Welcome"]
    assert e.channel.parse(message(e, "x", ref="<bad ref>"), str(GROUP))[0].referral is None


def ref_flow(e):
    spec = graph_spec({"first": text("Ref {{trigger.ref}}")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {}}]
    publish(e, spec)


def test_a_repeated_ref_opens_its_flow_once(e):
    ref_flow(e)
    publish(e, graph_spec({"first": text("Welcome")}, word="start", flow_id="plain"))
    go(e, message(e, "hello", 10, ref="summer"))
    go(e, {**message(e, "hello", 10, ref="summer"), "event_id": "again"})
    go(e, message(e, "start", 11, ref="summer"))                # ordinary text now, so code words work
    assert texts(e) == ["Ref summer", "Welcome"]
    for number in range(12, 16):                                # every message with it counts from anew
        e.clock.advance(20 * 3600)
        go(e, message(e, "hello", number, ref="summer"))
    assert len(texts(e)) == 2
    e.clock.advance(24 * 3600)
    go(e, message(e, "hello", 16, ref="summer"))
    assert len(texts(e)) == 2
    e.clock.advance(24 * 3600 + 1)
    go(e, message(e, "hello", 17, ref="summer"))
    go(e, message(e, "hello", 18, ref="winter"))
    go(e, message(e, "hello", 19, ref="summer"))
    assert texts(e)[2:] == ["Ref summer", "Ref winter", "Ref summer"]
    go(e, message(e, "hello", 20, who=BOB, ref="summer"))
    assert texts(e)[-1] == "Ref summer" and len(texts(e)) == 6


def test_the_answer_to_a_question_may_carry_the_ref(e):
    spec = graph_spec({"first": {"type": "question", "text": "Name?", "save_to": "contact.first_name",
                                 "format": "text", "next": "thanks"}, "thanks": text("Thanks")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {}}]
    publish(e, spec)
    go(e, message(e, "hello", 10, ref="summer"))
    go(e, message(e, "Annie", 11, ref="summer"))
    assert texts(e) == ["Name?", "Thanks"]


def test_a_ref_on_a_press_and_on_a_late_message(e):
    ref_flow(e)
    publish(e, graph_spec({"first": asks("Hi", MORE), "second": text("Here")}, flow_id="chat"))
    late = message(e, "hello", 9, ref="autumn")
    e.clock.advance(5)
    go(e, message(e, "go", 10))
    more = buttons_of(calls(e)[0][1])[0]["action"]["payload"]
    go(e, message(e, "More", 11, payload=more, ref="summer"))   # an old button instead of the start button
    go(e, message(e, "hello", 12, ref="summer"))
    assert texts(e) == ["Hi", "Here", "Ref summer"]
    go(e, late)
    go(e, message(e, "hello", 13, ref="summer"))
    e.clock.advance(86400)
    go(e, message(e, "More", 14, payload=more, ref="summer"))
    e.clock.advance(60)
    go(e, message(e, "hello", 15, ref="summer"))
    assert len(texts(e)) == 3


def test_a_message_read_again_after_a_crash_still_opens(e):
    """Reading writes nothing: whether the ref is new is decided together with the message."""
    ref_flow(e)
    first, second = (message(e, "hello", n, ref="summer") for n in (10, 11))
    for body in (first, first, second):
        assert e.channel.parse(body, str(GROUP))[0].referral.ref == "summer"
    assert not e.store.q("SELECT 1 FROM channel_payloads")
    go(e, first)
    go(e, second)
    assert texts(e) == ["Ref summer"]


def test_two_refs_within_a_second_arrive_in_the_wrong_order(e):
    ref_flow(e)
    old, new = message(e, "hello", 10, ref="summer"), message(e, "hello", 11, ref="winter")
    go(e, new)
    go(e, old)                                                  # VK numbers messages, so it is known to be the older one
    go(e, message(e, "hello", 12, ref="winter"))
    assert texts(e) == ["Ref winter"]


def test_the_start_button_answers_no_question(e):
    spec = graph_spec({"first": {"type": "question", "text": "Name?", "save_to": "contact.first_name",
                                 "format": "text", "next": "thanks"}, "thanks": text("Thanks")})
    publish(e, spec)
    go(e, message(e))
    go(e, message(e, "\u041d\u0430\u0447\u0430\u0442\u044c", 11, payload='{"command":"start"}'))
    assert texts(e) == ["Name?"]
    go(e, message(e, "Annie", 12))
    assert texts(e) == ["Name?", "Thanks"]


def test_a_ban_does_not_forget_the_ref(e):
    ref_flow(e)
    go(e, message(e, "hello", 10, ref="summer"))
    go(e, deny())
    assert e.channel.dm_text(str(ANN), "Hi").code == 901
    go(e, message(e, "hello", 11, ref="summer"))
    assert e.channel.dm_text(str(ANN), "Hi").ok and texts(e) == ["Ref summer", "Hi"]


# ------------------------------------------------------------------------------------------------ comments
def comment_flow(e):
    publish(e, graph_spec({"first": asks("Hi, press", MORE, next="under"),
                           "under": {**text("Write the word in the chat"), "delivery": "comment_reply"},
                           "second": text("Here")}, trigger="comment_keyword", word=WORD))


def test_a_comment_of_a_person_who_allowed_messages(e):
    comment_flow(e)
    go(e, comment(e))
    (_, private), (method, public) = calls(e)
    assert private["peer_id"] == str(ANN) and method == "wall.createComment"
    assert {k: public[k] for k in ("owner_id", "post_id", "reply_to_comment", "from_group", "message")} == {
        "owner_id": f"-{GROUP}", "post_id": str(POST), "reply_to_comment": "70", "from_group": str(GROUP),
        "message": "Write the word in the chat"}
    assert public["guid"]
    go(e, press(e, buttons_of(private)[0]))
    assert texts(e)[-1] == "Here"
    go(e, {**comment(e), "event_id": "other"})                  # the same comment delivered again
    assert len(calls(e)) == 3


@pytest.mark.parametrize("code", [901, 902, 1021])
def test_a_comment_of_a_stranger_gets_only_the_public_reply(e, code):
    comment_flow(e)
    e.net.answer = answers({"messages.send": error(code)})
    for n in range(4):
        PEOPLE.setdefault(ANN + 100 + n, {"id": ANN + 100 + n, "first_name": "Eve"})
        go(e, comment(e, number=70 + n, who=ANN + 100 + n))
    assert [method for method, _ in calls(e)] == ["messages.send", "wall.createComment"] * 4
    assert job(e, "send_private")["status"] == "failed" and job(e, "send_comment")["status"] == "done"
    assert not e.store.get_state("pause_private_until") and not e.store.get_state("pause_all_until")
    assert not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


def test_a_code_word_of_a_stranger_works_after_they_write(e):
    admin.word_add(e.store, make_spec(), now=e.clock())
    e.net.answer = answers({"messages.send": error(901)})
    go(e, comment(e))
    later(e)
    assert [method for method, _ in calls(e)] == ["messages.send", "wall.createComment"]
    e.clock.advance(3600)
    e.drain()
    assert len(calls(e)) == 2                                   # and nobody tries the refused message again
    e.net.answer = answers()
    go(e, message(e, WORD))
    assert len(calls(e)) == 3 and buttons_of(calls(e)[-1][1])


def test_other_refusals_of_a_private_answer_bring_no_public_reply(e):
    comment_flow(e)
    e.net.answer = answers({"messages.send": error(900)})
    go(e, comment(e))
    assert [method for method, _ in calls(e)] == ["messages.send"]


@pytest.mark.parametrize("code", [9, 14, 29, 222, 223, 212])
def test_a_refused_comment_does_not_stop_the_messages(e, code):
    comment_flow(e)
    publish(e, graph_spec({"first": text("Hi")}, flow_id="chat"))
    e.net.answer = answers({"wall.createComment": error(code)})
    go(e, comment(e))
    go(e, message(e, who=BOB))
    assert job(e, "send_comment")["status"] == "failed" and texts(e)[-1] == "Hi"


def test_an_unclear_comment_is_not_repeated(e):
    comment_flow(e)
    e.net.answer = answers({"wall.createComment": error(10)})
    go(e, comment(e))
    later(e, 600)
    assert len(calls(e, "wall.createComment")) == 1 and job(e, "send_comment")["status"] == "unconfirmed"


def test_which_comments_count(e):
    assert e.channel.parse(comment(e), str(GROUP)) == [
        Comment(f"{POST}_70_{ANN}", str(ANN), None, str(POST), WORD, e.clock())]
    for change in ({"from_id": -GROUP}, {"from_id": -5}, {"from_id": 0}, {"from_id": str(ANN)}, {"text": None},
                   {"post_id": None}, {"id": 0}, {"owner_id": -5}, {"post_owner_id": 5}):
        assert e.channel.parse(comment(e, **change), str(GROUP)) == []
    assert e.engine.reconcile() == 0 and e.net.calls == []      # the key may not read a wall


def test_a_flow_that_waits_for_the_next_post_loses_no_comment(e):
    first = asks("Hi", {"id": "ok", "type": "postback", "title": "OK", "next": "end"})
    spec = graph_spec({"first": first}, trigger="comment_keyword", word=WORD, flow_id="next")
    spec["triggers"][0]["match"]["next_media"] = True
    publish(e, spec)
    comment_flow(e)
    go(e, comment(e))
    assert not e.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")
    later(e, 1900)                                              # nobody can tell which post is the next one
    assert texts(e) == ["Hi, press"]


# ------------------------------------------------------------------------------------------------ what comes in
def test_shapes_that_are_ignored(e):
    publish(e, graph_spec({"first": text("Hi")}))
    whole = message(e)
    for body in (message(e, peer_id=2_000_000_001), message(e, who=-5), message(e, from_id=0), message(e, out=1),
                 message(e, None), message(e, "  "), message(e, action={"type": "chat_invite_user"}),
                 message(e, conversation_message_id=None), {**whole, "group_id": 5}, {**whole, "group_id": None},
                 {**whole, "type": "message_reply"}, {**whole, "type": "message_edit"}, {**whole, "object": None},
                 {**whole, "object": whole["object"]["message"]}, event("message_allow", {"user_id": ANN, "key": "go"}),
                 event("message_deny", {"user_id": ANN}), event("group_join", {"user_id": ANN, "join_type": "join"}),
                 event("message_event", {"user_id": ANN, "peer_id": ANN, "event_id": "x", "payload": {"a": 1}}),
                 event("video_comment_new", {"id": 1, "from_id": ANN, "text": "go", "video_id": 4}),
                 {}, [], None, "go"):
        assert e.channel.parse(body, str(GROUP)) == []
        go(e, body)
    assert e.net.calls == [] and not e.store.q("SELECT 1 FROM contacts")
    assert not e.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")


def test_payloads(e):
    def parsed(payload):
        return e.channel.parse(message(e, "Label", payload=payload), str(GROUP))[0]
    for ours in (RUN, "dmtrigger:7:g:0123456789abcdef", "dmtrigger:7:r2:0123456789abcdef"):
        assert parsed(json.dumps({KEY: ours})) == Postback(f"{ANN}:10", str(ANN), ours, e.clock(), "Label",
                                                          username="ann_example", first_name="Ann")
    foreign = refs.shorten(e.store, "somebody else's")
    # a button of another program or a payload somebody made up: the words on the button count as a message
    for payload in ('{"cmd":"help"}', "[]", "no json", "[" * 100_000, 7, json.dumps({KEY: "~unknown"}),
                    json.dumps({KEY: 5}), json.dumps({KEY: "p"}), json.dumps({KEY: f"~{foreign}"}),
                    json.dumps({KEY: "dmtrigger2:1"}), json.dumps({KEY: f"{RUN}:x"}), json.dumps({KEY: "dmtrigger-item:1"})):
        assert parsed(payload) == DirectText(f"{ANN}:10", str(ANN), "Label", e.clock(), username="ann_example",
                                             first_name="Ann")


def test_a_foreign_payload_does_not_swallow_the_answer_to_a_question(e):
    question = {"type": "question", "text": "Your name?", "save_to": "contact.first_name",
                "format": "text", "next": "thanks"}
    publish(e, graph_spec({"first": question, "thanks": text("Thanks")}))
    go(e, message(e))
    go(e, message(e, "Annie", 11, payload=json.dumps({KEY: "p"})))
    assert texts(e) == ["Your name?", "Thanks"]


def test_a_repeated_event_is_answered_once(e):
    publish(e, graph_spec({"first": text("Hi")}))
    body = message(e)
    go(e, body)
    go(e, body)
    go(e, {**body, "event_id": "another"})
    assert texts(e) == ["Hi"]


def test_a_name_that_cannot_be_read_stops_nothing(e):
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"users.get": error(10)})
    go(e, message(e))
    go(e, message(e, number=11))
    assert texts(e) == ["Hi", "Hi"] and len(calls(e, "users.get")) == 1
    e.clock.advance(61)
    e.net.answer = answers()
    go(e, message(e, number=12))
    assert e.store.q1("SELECT first_name FROM contacts")["first_name"] == "Ann"


def test_a_typed_stop_wins_over_a_payload(e):
    publish(e, graph_spec({"first": asks("Hi", MORE), "second": text("Here")}))
    go(e, message(e))
    more, = buttons_of(calls(e)[0][1])
    for payload in (more["action"]["payload"], '{"command":"start"}', '{"cmd":"help"}'):
        found, = e.channel.parse(message(e, " Stop ", payload=payload), str(GROUP))
        assert isinstance(found, DirectText) and found.text == " Stop "
    go(e, message(e, "\u0421\u0422\u041e\u041f", 11, payload=more["action"]["payload"]))
    assert e.store.q1("SELECT optin FROM contact_optins WHERE contact_id=?", (str(ANN),))["optin"] == "out"
    go(e, press(e, more))
    assert texts(e) == ["Hi"]


def test_stop_and_no_window(e):
    assert e.engine.dm_window == NO_WINDOW
    wait = {"type": "delay", "seconds": 7 * 86400, "next": "late"}
    publish(e, graph_spec({"first": wait, "late": text("Still here")}))
    go(e, message(e))
    go(e, message(e, who=BOB))
    go(e, message(e, "stop", 11, who=BOB))
    e.clock.advance(7 * 86400 + 1)
    e.drain()
    assert [body["peer_id"] for _, body in calls(e)] == [str(ANN)]


# ------------------------------------------------------------------------------------------------ permission to write
def deny(who=ANN):
    return event("message_deny", {"user_id": who})


def allow(who=ANN):
    return event("message_allow", {"user_id": who, "key": "k"}, event_id="other")


def test_a_person_who_forbids_messages_gets_none(e):
    wait = {"type": "delay", "seconds": 600, "next": "late"}
    publish(e, graph_spec({"first": wait, "late": text("Later")}))
    go(e, message(e))
    go(e, message(e, who=BOB))
    go(e, deny())
    assert e.store.q1("SELECT state FROM flow_runs WHERE contact_id=?", (str(ANN),))["state"] == "cancelled"
    e.clock.advance(601)
    e.drain()
    assert [body["peer_id"] for _, body in calls(e)] == [str(BOB)]
    r = e.channel.dm_text(str(ANN), "Hi")
    assert (r.outcome, r.code) == ("permanent", 901) and len(calls(e)) == 1
    assert not e.store.q("SELECT 1 FROM contact_optins")        # the messenger's switch is not our STOP
    go(e, allow())
    assert e.channel.dm_text(str(ANN), "Hi").ok


def test_a_comment_after_the_ban_gets_only_the_public_reply(e):
    comment_flow(e)
    go(e, message(e, "nothing"))
    go(e, deny())
    go(e, comment(e))
    assert [method for method, _ in calls(e)] == ["wall.createComment"]


def test_allowed_messages_do_not_undo_a_stop(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "stop"))
    go(e, deny())
    go(e, allow())
    go(e, message(e, number=11))
    assert e.store.q1("SELECT optin FROM contact_optins WHERE contact_id=?", (str(ANN),))["optin"] == "out"
    assert calls(e) == []


def test_whoever_writes_again_is_answered(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e))
    go(e, deny())
    go(e, message(e, number=11))
    assert texts(e) == ["Hi", "Hi"]


def thread(e):
    with e.store.tx() as c:
        return ensure_thread(c, str(ANN), now=e.clock())


def denied(e):
    return not e.channel.dm_text(str(ANN), "x").ok


def test_a_repeated_or_late_message_does_not_lift_the_ban(e):
    go(e, message(e, "nothing"))
    first, late = message(e, "nothing"), message(e, "nothing", 11)
    e.clock.advance(5)
    go(e, deny())
    go(e, {**first, "event_id": "again"})                       # the same message, delivered once more
    go(e, late)                                                 # and one that was written before the ban
    assert denied(e)
    e.clock.advance(5)
    go(e, message(e, "nothing", 12))
    assert not denied(e)


def test_a_repeated_ban_does_not_cancel_what_came_after_it(e):
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 60, "next": "late"}, "late": text("Later")}))
    go(e, message(e, "nothing"))
    go(e, deny())
    e.clock.advance(5)
    go(e, message(e, number=11))
    go(e, {**deny(), "v": "5.200"})
    e.clock.advance(61)
    e.drain()
    assert texts(e) == ["Later"]


def test_the_ban_and_the_end_of_the_plans_are_one_step(e, monkeypatch):
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 60, "next": "late"}, "late": text("Later")}))
    go(e, message(e))

    def crash(*args):
        raise RuntimeError
    with monkeypatch.context() as m:
        m.setattr("dmtrigger.flow._cancel_contact_work", crash)
        go(e, deny())
    assert not denied(e)
    go(e, {**deny(), "v": "5.200"})                             # the event was not used up
    assert denied(e) and e.store.q1("SELECT state FROM flow_runs")["state"] == "cancelled"


def test_allowed_messages_open_the_conversation(e):
    """A person known from a comment only pressed "allow messages"."""
    comment_flow(e)
    e.net.answer = answers({"messages.send": error(901)})
    go(e, comment(e))
    e.net.answer = answers()
    with pytest.raises(ContactError):
        manual_reply(e.store, thread(e), "Hello", request_id="a", now=e.clock())
    go(e, allow())
    manual_reply(e.store, thread(e), "Hello", request_id="b", now=e.clock())
    e.drain()
    assert texts(e)[-1] == "Hello"


def test_a_permission_from_before_the_erasure_leaves_nothing(e):
    go(e, message(e, "nothing"))
    e.feed(deny())                                              # received, not handled yet
    e.clock.advance(5)
    assert erase_contact(e.store, str(ANN), now=e.clock())
    e.clock.advance(5)
    e.feed(message(e, "nothing", 11))                           # and the person is back
    e.drain()
    assert not denied(e)


# ------------------------------------------------------------------------------------------------ answers of VK
@pytest.mark.parametrize("code,status", [
    (100, "failed"), (15, "failed"), (7, "failed"), (18, "failed"), (900, "failed"), (901, "failed"), (902, "failed"),
    (911, "failed"), (912, "failed"), (913, "failed"), (914, "failed")])
def test_a_refused_message_is_not_repeated(e, code, status):
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"messages.send": error(code)})
    go(e, message(e))
    later(e, 600)
    assert len(calls(e)) == 1 and job(e)["status"] == status and not e.store.get_state("pause_all_until")


@pytest.mark.parametrize("code", [43, 601, 1105])
def test_a_temporary_refusal_is_tried_again_later(e, code):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))
    e.net.script = [error(code)]
    go(e, message(e, number=11))
    assert len(calls(e)) == 1 and job(e)["status"] == "pending" and not e.store.get_state("pause_all_until")
    later(e, 60)
    assert len(calls(e)) == 2 and job(e)["status"] == "done"
    assert not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


@pytest.mark.parametrize("step", [error(1), error(10), error(36), (502, None), TimeoutError()])
def test_an_unclear_answer_is_asked_again_once_with_the_same_random_id(e, step):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))                                # the name is known from here on
    e.net.script = [step]
    go(e, message(e, number=11))
    first, second = calls(e)
    assert first == second and job(e)["status"] == "done"

    e.net.script = [step, step]
    go(e, message(e, number=12))
    later(e, 4000)
    assert len(calls(e)) == 4 and job(e)["status"] == "unconfirmed"
    assert calls(e)[2][1]["random_id"] == calls(e)[3][1]["random_id"] != first[1]["random_id"]


@pytest.mark.parametrize("change", ["stop", "erase"])
def test_an_unclear_message_is_not_asked_again_after_a_stop(e, change):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))

    def slow(body):
        if change == "erase":
            erase_contact(e.store, str(ANN), now=e.clock())
        else:
            with e.store.tx() as c:
                set_consent(c, str(ANN), "out", now=e.clock())
        return error(10)
    e.net.answer = answers({"messages.send": slow})
    go(e, message(e, number=11))
    assert len(calls(e, "messages.send")) == 1


def test_a_send_of_its_own_has_its_own_random_id(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e))
    for _ in range(2):
        e.channel.dm_text(str(ANN), "x")
    assert len({body["random_id"] for _, body in calls(e, "messages.send")}) == 3 and e.channel.send_key == ""


UNEXPECTED = [None, {}, [], {"response": None}, {"response": 0}, {"response": True}, {"response": "777"},
              {"response": {}}, {"response": [777]}]


@pytest.mark.parametrize("payload", UNEXPECTED)
def test_an_unexpected_answer_to_a_message_is_unconfirmed(e, payload):
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"messages.send": (200, payload)})
    go(e, message(e))
    later(e, 600)
    assert len(calls(e)) == 1 and job(e)["status"] == "unconfirmed"


@pytest.mark.parametrize("payload", [*UNEXPECTED, {"response": 777}, {"response": {"comment_id": 0}}])
def test_an_unexpected_answer_to_a_comment_is_unconfirmed(e, payload):
    comment_flow(e)
    e.net.answer = answers({"wall.createComment": (200, payload)})
    go(e, comment(e))
    later(e, 600)
    assert len(calls(e, "wall.createComment")) == 1 and job(e, "send_comment")["status"] == "unconfirmed"


@pytest.mark.parametrize("method,response", [
    ("getCallbackConfirmationCode", {"code": 5}), ("getCallbackServers", {"items": None}), ("getCallbackServers", []),
    ("addCallbackServer", 1), ("setCallbackSettings", 0), ("setCallbackSettings", {})])
def test_an_unexpected_answer_does_not_end_the_registration(make, method, response):
    e = make(public_url=URL)
    Servers(e)
    answer, wrong = e.net.answer, [(200, {"response": response})]
    e.net.answer = lambda *call: wrong.pop() if wrong and call[1].endswith(method) else answer(*call)
    e.drain()
    assert names(e)[-1] == method and not wrong
    later(e, 61)
    assert names(e)[-1] == "setCallbackSettings" and names(e).count(method) >= 2


def test_a_refusal_after_an_unclear_answer_proves_nothing(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))
    e.net.script = [error(10), error(5)]
    go(e, message(e, number=11))
    assert job(e)["status"] == "unconfirmed" and e.store.get_state("token_blocked")


def test_too_fast_waits_a_second_and_keeps_the_random_id(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))
    e.net.script = [error(6), NotSent()]
    go(e, message(e, number=11))
    assert len(calls(e)) == 1
    later(e, 200)
    assert len(calls(e)) == 3 and len({body["random_id"] for _, body in calls(e)}) == 1
    assert job(e)["status"] == "done" and not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


def test_flood_control_pauses_the_account(e):
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"messages.send": error(9)})
    go(e, message(e))
    e.clock.advance(600)
    e.drain()
    assert len(calls(e)) == 1 and job(e)["status"] == "pending"


@pytest.mark.parametrize("code", [5, 27, 28])
def test_a_dead_key_stops_everything(e, code):
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"messages.send": error(code)})
    go(e, message(e))
    go(e, message(e, who=BOB))
    assert len(calls(e)) == 1 and e.store.get_state("token_blocked")


def test_classify_reads(e):
    def outcome(status, payload):
        r = e.channel.classify(status, payload, {}, sends=False)
        assert "secret" not in repr(r)
        return r.outcome
    assert outcome(*error(10)) == outcome(502, {}) == "retry" and outcome(429, {}) == "rate_limit"
    assert outcome(200, {"error": {}, "response": 1}) == "retry"


def test_a_crash_in_the_middle_of_a_send(e):
    publish(e, graph_spec({"first": text("Hi")}))
    go(e, message(e, "nothing"))

    class Crash(BaseException):
        pass
    original = e.channel.transport

    def dies(method, url, headers, body):
        if url.endswith("messages.send"):
            raise Crash
        return original(method, url, headers, body)
    e.channel.transport = dies
    with pytest.raises(Crash):
        go(e, message(e, number=11))
    e.channel.transport = original
    assert e.worker.recover() == 1
    later(e, 60)
    assert calls(e) == [] and job(e)["status"] == "unconfirmed"


# ------------------------------------------------------------------------------------------------ what goes out
def postback(n, payload="p"):
    return {"type": "postback", "title": f"B{n}", "payload": f"{payload}{n}"}


def link(n):
    return {"type": "web_url", "title": f"L{n}", "url": f"https://example.com/{n}"}


@pytest.mark.parametrize("count,inline,rows", [(1, True, 1), (6, True, 6), (7, True, 4), (10, True, 5), (11, False, 6),
                                               (13, False, 7), (30, False, 10)])
def test_sizes_of_a_keyboard(e, count, inline, rows):
    assert e.channel.dm_quick_replies(str(ANN), "Hi", [postback(n) for n in range(count)]).ok
    board = keyboard(calls(e)[-1][1])
    assert (board["inline"], board["one_time"], len(board["buttons"])) == (inline, not inline, rows)
    assert max(map(len, board["buttons"])) <= 5
    assert len(buttons_of(calls(e)[-1][1])) == count


def test_links_that_do_not_fit_go_into_the_text(e):
    e.channel.dm_buttons(str(ANN), "Hi", [link(1), *(postback(n) for n in range(10))])
    (_, body), = calls(e)
    assert body["message"] == "Hi\nL1: https://example.com/1"
    assert keyboard(body)["inline"] and len(buttons_of(body)) == 10
    e.channel.dm_buttons(str(ANN), "Hi", [link(n) for n in range(11)])
    assert "keyboard" not in calls(e)[-1][1] and calls(e)[-1][1]["message"].count("https://") == 11


def test_long_payloads_labels_and_texts(e):
    fox = "\U0001f98a"
    long = "dmtrigger2:9223372036854775807:" + "n" * 40 + ":" + "0a" * 16
    for payload in (RUN, long, long.replace("n", "n" * 5)):
        e.channel.dm_buttons(str(ANN), "Hi", [{"type": "postback", "title": fox * 30, "payload": payload}])
        action = buttons_of(calls(e)[-1][1])[0]["action"]
        assert len(action["payload"].encode()) <= 255 and len(action["label"].encode("utf-16-le")) <= 80
        found, = e.channel.parse(message(e, "B", payload=action["payload"]), str(GROUP))
        assert found.payload == payload
    e.channel.dm_text(str(ANN), "a" * 9001)
    assert len(texts(e)[-1]) == 9000 and texts(e)[-1].endswith("\u2026")


def test_an_image_and_cards(e):
    tea = {"title": "Tea", "subtitle": "Green", "image_url": "https://cdn.example/tea.jpg", "buttons": [postback(1)]}
    e.channel.dm_image(str(ANN), tea["image_url"])
    e.channel.dm_cards(str(ANN), [tea])
    e.channel.dm_cards(str(ANN), [tea, {"title": "C" * 80}])
    assert texts(e) == [tea["image_url"], f"Tea\nGreen\n{tea['image_url']}", "Tea\nGreen\n\n" + "C" * 80]
    assert [buttons_of(body)[0]["action"]["label"] for _, body in calls(e)[1:]] == ["B1", "Tea: B1"]


def long_link(n, size):
    return {"type": "web_url", "title": f"Link {n}", "url": f"https://example.com/{n}/".ljust(size, "x")}


def many_cards(size, count=30, **kw):
    """``count`` link buttons, three on a card."""
    links = [long_link(n, size) for n in range(count)]
    return [{"title": f"Card {n}", "buttons": links[n:n + 3], **kw} for n in range(0, count, 3)]


def test_long_cards_lose_text_before_links(e):
    def sent(elements):
        r = e.channel.dm_cards(str(ANN), elements)
        return r, texts(e)[-1] if texts(e) else ""
    for size in (250, 270, 290, 299):
        elements = many_cards(size, subtitle="s" * 80)
        r, found = sent(elements)
        assert r.ok and len(found.encode("utf-16-le")) <= 18000
        assert [b["url"] for card in elements for b in card["buttons"]] == [
            word for word in found.split() if word.startswith("https://")]
        assert ("Link 0: " in found) == (size < 280)
    count = len(calls(e))
    r, _ = sent(many_cards(300))                                # 30 links and 29 line breaks
    assert (r.outcome, r.status, len(calls(e))) == ("too_long", 0, count)


def test_a_link_inside_a_text_is_not_cut(e):
    for tail in ("https://example.com/abcdef", "vk.com/abcdef"):
        assert e.channel.dm_text(str(ANN), "a" * 8990 + " " + tail).outcome == "too_long"
        assert e.channel.dm_text(str(ANN), tail + " " + "a" * 9000).ok and tail in texts(e)[-1]
    assert e.channel.dm_image(str(ANN), "https://example.com/".ljust(9001, "x")).outcome == "too_long"
    assert e.channel.dm_image(str(ANN), "https://example.com/".ljust(9000, "x")).ok
    one = {"title": "T", "subtitle": "S" * 80, "image_url": "https://example.com/".ljust(8990, "x")}
    assert e.channel.dm_cards(str(ANN), [one]).ok and texts(e)[-1].endswith("\n" + one["image_url"])


def card_flow(size, count=30):
    cards = [{"title": card["title"], "buttons": [
        {"id": f"b{b['title'][5:]}", "type": "url", "title": b["title"], "url": b["url"]} for b in card["buttons"]]}
        for card in many_cards(size, count)]
    return graph_spec({"first": {"type": "message", "blocks": [{"type": "cards", "cards": cards}], "next": "end"}})


@pytest.mark.parametrize("size,count,fits", [(299, 30, True), (300, 30, False), (5000, 9, True), (5000, 12, False)])
def test_cards_that_can_never_be_sent_are_not_published(e, size, count, fits):
    if fits:
        publish(e, card_flow(size, count))
        go(e, message(e))
        assert job(e)["status"] == "done"
        return
    with pytest.raises(FlowError) as exc:
        publish(e, card_flow(size, count))
    issue = {"path": "/nodes/first/blocks", "message": "the links do not fit into one message"}
    assert exc.value.details == [issue]
    assert get_flow(e.store, "flow")["issues"] == [{**issue, "blocking": True}]


def test_counted_links_are_short_enough_to_publish(make):
    e = make(public_url=URL, track_links=True, options={"confirmation_code": "a1b2"})
    publish(e, card_flow(5000))
    go(e, message(e))
    assert job(e)["status"] == "done" and texts(e)[-1].count(URL + "/r/") == 30


def test_a_message_that_became_too_long_fails_with_a_reason(e):
    publish(e, card_flow(299))
    with e.store.tx() as c:                                     # published when links were counted, for example
        c.execute("UPDATE flow_versions SET spec=replace(spec, '.com/1/', '.com/1/' || ?)", ("y" * 100,))
    go(e, message(e))
    assert calls(e) == [] and job(e)["status"] == "failed"
    assert _failure_reason(job(e)["result"]) == "too_long"


def test_line_breaks_and_dashes_survive_the_form(e):
    value = "a\n--b\r\n\u0436 \U0001f98a \"q\""
    e.channel.dm_text(str(ANN), value)
    assert texts(e) == [value]


# ------------------------------------------------------------------------------------------------ erasure
def test_erasure_leaves_no_id(e):
    comment_flow(e)
    publish(e, graph_spec({"first": asks("Hi", MORE), "second": text("Here")}, flow_id="chat"))
    admin.word_add(e.store, make_spec(word="\u0447\u0435\u043a"), now=e.clock())
    go(e, comment(e))
    go(e, comment(e, "\u0447\u0435\u043a", 71, post_id=POST + 1))
    go(e, message(e, "go", ref="summer"))
    go(e, message(e, "\u0447\u0435\u043a", 11))
    go(e, press(e, buttons_of(calls(e)[0][1])[0]))
    later(e)
    go(e, deny())

    def traces():
        return [(table, str(v)) for (table,) in e.store.q("SELECT name FROM sqlite_master WHERE type='table'")
                for row in e.store.q(f'SELECT * FROM "{table}"')
                for v in (bytes(v).decode() if isinstance(v, bytes) else str(v) for v in tuple(row))
                if str(ANN) in v or "ann_example" in v]
    assert traces()
    late = message(e, "go", 12)
    assert erase_contact(e.store, str(ANN), now=e.clock() + 1)
    assert traces() == []
    go(e, late)                                                 # written before the erasure, delivered after it
    assert not e.store.q("SELECT 1 FROM contacts WHERE igsid=?", (str(ANN),)) and traces() == []
    erase_account(e.store, now=e.clock())
    assert not e.store.q("SELECT 1 FROM channel_payloads")


def test_names_are_not_kept_in_memory(e):
    publish(e, graph_spec({"first": text("Hi {{contact.first_name}}")}))
    go(e, message(e))
    go(e, message(e, number=11))
    go(e, comment(e))
    assert len(calls(e, "users.get")) == 1                      # the contact has the name from here on
    assert e.channel.parse(comment(e), str(GROUP))[0].username == "ann_example"
    assert "Ann" not in repr(vars(e.channel)) and str(ANN) not in repr(vars(e.channel))
    e.clock.advance(5)
    assert erase_contact(e.store, str(ANN), now=e.clock())
    found, = e.channel.parse(comment(e), str(GROUP))
    assert (found.username, found.first_name) == (None, None)
    e.clock.advance(5)
    go(e, message(e, number=12))
    assert len(calls(e, "users.get")) == 2 and texts(e)[-1] == "Hi Ann"


# ------------------------------------------------------------------------------------------------ webhook over HTTP
@pytest.fixture
def web():
    """web(e) starts the web server of an instance and returns post(body) -> (status, answer)."""
    servers = []

    def start(e):
        srv = make_server("127.0.0.1", 0, app_secret="", verify_token=SECRET, ingest=e.engine.ingest,
                          wake=lambda: None, channel=e.channel)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

        def post(body):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request("POST", "/webhook", body if isinstance(body, bytes) else json.dumps(body).encode())
            r = conn.getresponse()
            answer = r.status, r.read()
            conn.close()
            return answer
        return post
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_the_web_server_answers_as_vk_expects(make, web):
    e = make(options={"confirmation_code": "a1b2c3"})
    post, stored = web(e), "SELECT COUNT(*) n FROM inbox"
    check = {"type": "confirmation", "group_id": GROUP}
    assert post(check) == post({**check, "secret": SECRET}) == (200, b"a1b2c3")
    for bad in ({**check, "group_id": 5}, {**check, "secret": "wrong"}, {**check, "secret": None},
                {**message(e), "secret": "wrong"}, {**message(e), "secret": ""}, {**message(e), "secret": ["x"]},
                {k: v for k, v in message(e).items() if k != "secret"}, {**message(e), "group_id": 5},
                {**message(e), "group_id": str(GROUP)}, [], b"", b"no json", b"[" * 100_000, b"\xff"):
        assert post(bad) == (401, b"")
    assert e.store.q1(stored)["n"] == 0
    assert post(message(e)) == (200, b"ok") and e.store.q1(stored)["n"] == 1


def test_an_unknown_confirmation_code_is_an_error(e, web, caplog):
    post, check = web(e), {"type": "confirmation", "group_id": GROUP}
    assert post({**check, "secret": SECRET}) == post({**check, "secret": SECRET}) == (503, b"")
    assert post({**check, "group_id": 5, "secret": SECRET}) == post({"type": "confirmation"}) == (401, b"")
    assert caplog.text.count("confirmation code is not known") == 2 and not e.store.q("SELECT 1 FROM inbox")


def test_only_vk_gets_the_confirmation_code_of_an_address_we_registered(make, web):
    e = make(public_url=URL)
    Servers(e)
    assert e.channel.start()
    post, check = web(e), {"type": "confirmation", "group_id": GROUP}
    for stranger in (check, {**check, "secret": ""}, {**check, "secret": None}, {**check, "secret": "wrong"}):
        assert post(stranger) == (401, b"")
    assert post({**check, "secret": SECRET}) == (200, b"c0de")


def test_the_secret_key_is_not_stored(e, web):
    publish(e, graph_spec({"first": text("Hi")}))
    post, body = web(e), message(e, "go \U0001f98a \u0436")
    assert post(body) == post(body) == (200, b"ok")             # VK repeats an event it got no answer to
    (row,), = e.store.q("SELECT body FROM inbox")
    assert json.loads(row) == {k: v for k, v in body.items() if k != "secret"}
    e.drain()
    assert texts(e) == ["Hi"]
    assert not e.store.q("SELECT 1 FROM inbox WHERE instr(body, CAST(? AS BLOB))", (SECRET,))


def test_without_a_secret_nothing_is_genuine(make):
    e = make(verify_token="")
    for body in (message(e), {**message(e), "secret": ""}, {"type": "confirmation", "group_id": GROUP}):
        assert not e.channel.verify({}, json.dumps(body).encode())
    assert e.channel.handshake({"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"}) is None


# ------------------------------------------------------------------------------------------------ setup
class Servers:
    """groups.*Callback* of a community; ``status`` is what a new address gets."""

    def __init__(self, e, *items, status="ok"):
        self.e, self.items, self.status, self.confirmed = e, list(items), status, None
        e.net.answer = answers({
            "groups.getCallbackConfirmationCode": (200, {"response": {"code": "c0de"}}),
            "groups.getCallbackServers": lambda body: (
                200, {"response": {"count": len(self.items), "items": self.items}}),
            "groups.setCallbackSettings": (200, {"response": 1}),
            "groups.addCallbackServer": self.add, "groups.editCallbackServer": self.edit})

    def add(self, body):
        self.confirmed = self.e.channel.confirm(json.dumps({"type": "confirmation", "group_id": GROUP}).encode())
        self.items.append({"id": 3, "url": body["url"], "secret_key": body["secret_key"], "title": body["title"],
                           "creator_id": 0, "status": self.status})
        return 200, {"response": {"server_id": 3}}

    def edit(self, body):
        self.items = [s for s in self.items if str(s["id"]) != body["server_id"]]
        self.add(body)
        return 200, {"response": 1}


def owner_alerts(e):
    return e.store.q1("SELECT COUNT(*) n FROM events WHERE type='owner_alert'")["n"]


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("found", [(200, {"response": {"groups": [{"id": 5}], "profiles": []}}),
                                   (200, {"response": {"groups": [], "profiles": []}}), error(100)])
def test_a_key_of_somebody_else_sends_nothing(make, found, by_hand):
    e = make(options={"confirmation_code": "a1b2"} if by_hand else {})
    publish(e, graph_spec({"first": text("Hi")}))
    e.net.answer = answers({"groups.getById": found})
    go(e, message(e))
    later(e, 200)
    assert names(e) == ["getById"] and e.store.get_state("token_blocked") and owner_alerts(e) == 1
    assert e.channel.dm_text(str(ANN), "Hi").outcome == "retry" and names(e) == ["getById"]

    e.net.answer = answers()                                    # the right key and a restart
    e.channel.use("vk1.a.another_TOKEN", str(GROUP))
    e.worker.recover()
    e.worker._channel_started = False
    later(e, 61)
    assert texts(e) == ["Hi"] and not e.store.get_state("token_blocked")


@pytest.mark.parametrize("step", [error(1), error(10), error(43), error(15), (502, None), (200, {"response": 1}),
                                  (200, {"response": {"groups": [None]}}), TimeoutError(), NotSent()])
def test_nothing_is_sent_until_vk_tells_whose_key_it_is(make, step):
    e = make()
    publish(e, graph_spec({"first": text("Hi {{contact.first_name}}")}))
    e.net.script = [step, step]
    go(e, message(e))
    later(e, 61)
    assert names(e) == ["getById"] * 2 and job(e, "run_step")["status"] == "pending"
    assert not e.store.get_state("token_blocked") and owner_alerts(e) == 0
    later(e, 61)
    assert len(texts(e)) == 1 and job(e)["status"] == "done"
    go(e, message(e, number=11))
    assert texts(e)[-1] == "Hi Ann"                             # and the name was only postponed


def names(e):
    return [url.rpartition(".")[2] for _, url, _ in e.net.calls]


def test_the_address_is_entered_at_the_start(make):
    e = make(public_url=URL)
    servers = Servers(e, {"id": 1, "url": "https://other.example/", "secret_key": "x", "status": "ok"})
    e.drain()
    assert servers.confirmed == b"c0de" and [s["id"] for s in servers.items] == [1, 3]
    assert names(e) == ["getById", "getCallbackConfirmationCode", "getCallbackServers", "addCallbackServer",
                        "getCallbackServers", "setCallbackSettings"]
    added, settings = e.net.calls[3][2], e.net.calls[5][2]
    assert (added["url"], added["secret_key"], len(added["title"]) <= 14) == (URL + "/webhook", SECRET, True)
    assert settings == {"group_id": str(GROUP), "server_id": "3", "api_version": VERSION, "v": VERSION,
                        **dict.fromkeys(("message_new", "message_allow", "message_deny", "wall_reply_new"), "1")}
    later(e, 200)
    assert len(names(e)) == 6


@pytest.mark.parametrize("known", [{"secret_key": "old", "status": "ok"}, {"secret_key": SECRET, "status": "failed"}])
def test_an_address_with_an_old_key_is_edited(make, known):
    e = make(public_url=URL)
    servers = Servers(e, {"id": 3, "url": URL + "/webhook", **known})
    e.drain()
    assert "editCallbackServer" in names(e) and "addCallbackServer" not in names(e) and len(servers.items) == 1
    assert names(e)[-1] == "setCallbackSettings"


def test_an_address_that_waits_is_looked_at_again(make):
    e = make(public_url=URL)
    servers = Servers(e, status="wait")
    e.drain()
    assert "setCallbackSettings" not in names(e)
    servers.items[0]["status"] = "ok"
    later(e, 61)
    assert names(e)[-1] == "setCallbackSettings" and names(e).count("addCallbackServer") == 1


@pytest.mark.parametrize("method", ["getCallbackConfirmationCode", "getCallbackServers", "addCallbackServer",
                                    "setCallbackSettings"])
def test_a_temporary_refusal_does_not_end_the_registration(make, method):
    e = make(public_url=URL)
    Servers(e)
    answer, refused = e.net.answer, [error(43)]
    e.net.answer = lambda *call: refused.pop() if refused and call[1].endswith(method) else answer(*call)
    e.drain()
    assert names(e)[-1] == method and not refused
    later(e, 61)
    assert names(e)[-1] == "setCallbackSettings" and names(e).count(method) >= 2


def test_a_key_that_may_not_manage(make, caplog):
    e = make(public_url=URL)
    e.net.answer = answers({"groups.getCallbackConfirmationCode": error(15)})
    e.drain()
    later(e, 200)
    assert names(e) == ["getById", "getCallbackConfirmationCode"]
    assert "code 15" in caplog.text and "by hand" in caplog.text and "secret text" not in caplog.text


def test_by_hand_and_without_an_address_nothing_is_registered(make, caplog):
    for e in (make(public_url=URL, options={"confirmation_code": "a1b2"}), make()):
        e.drain()
        assert names(e) == ["getById"]
    assert caplog.text.count("no public_url") == 1


def test_check_of_the_key(e):
    def health(rights, groups=({"id": GROUP},)):
        e.net.answer = answers({
            "groups.getTokenPermissions": (200, {"response": {"mask": 1, "permissions": rights}}),
            "groups.getById": (200, {"response": {"groups": list(groups), "profiles": []}})})
        return e.channel.token_health().outcome
    may = [{"name": "photos", "setting": 4}, {"name": "messages", "setting": 4096}]
    assert health(may) == "ok" and health(may, [{"id": 5}]) == "token"
    assert health(may[:1]) == "permanent" and health(None) == "retry"
    e.net.answer = answers({"groups.getTokenPermissions": error(5)})
    assert e.channel.token_health().outcome == "token"


@pytest.mark.parametrize("bad", [
    {"account_id": "shop"}, {"account_id": "-5"}, {"account_id": "0"}, {"verify_token": "a b" * 9},
    {"verify_token": "a" * 51}, {"verify_token": "short"}, {"verify_token": "a" * 23}, {"options": {"confirmation_code": ""}},
    {"options": {"confirmation_code": 5}}, {"options": {"code": "x"}}])
def test_wrong_settings_stop_the_start(make, bad):
    with pytest.raises(ValueError) as exc:
        make(**bad)
    assert TOKEN not in str(exc.value)
    assert ("verify_token" in str(exc.value)) == ("verify_token" in bad)


def test_the_key_is_only_in_the_header(make, caplog):
    caplog.set_level(logging.DEBUG)
    e = make(public_url=URL)
    publish(e, graph_spec({"first": text("Hi")}))
    for step in ((500, None), TimeoutError(), RuntimeError("x"), error(5)):
        e.net.script = [step] * 3
        go(e, message(e, number=len(e.net.calls) + 1))
        e.clock.advance(61)
    assert all(h["Authorization"] == f"Bearer {TOKEN}" for h in e.net.headers)
    assert all(TOKEN not in url and TOKEN not in json.dumps(body) for _, url, body in e.net.calls)
    assert caplog.records and TOKEN not in caplog.text + repr(e.channel) and SECRET not in caplog.text


def test_a_dry_run(e):
    dry = make_channel(e.acc, e.channel._secrets, dry_transport(VK))
    dry.bind(e.store)
    dry._dry = True
    assert dry.start() and dry.dm_text(str(ANN), "Hi").ok and dry.comment_reply("1_2_3", "Hi").ok
    assert isinstance(dry.parse(message(e), str(GROUP))[0], DirectText)


def test_the_names_of_a_rush_do_not_hold_the_messages(e, monkeypatch):
    ticks = iter(range(0, 10000, 4))                            # every answer takes four seconds
    monkeypatch.setattr("dmtrigger.channels.vk.monotonic", lambda: float(next(ticks)))
    e.net.answer = answers({"users.get": (200, {"response": [PEOPLE[ANN]]})})
    for who in range(1, 11):
        e.feed(message(e, "hello", who=who))
    e.drain()
    assert len(calls(e, "users.get")) == 3
    e.clock.advance(61)
    go(e, message(e, "hello", 11, who=10))
    assert len(calls(e, "users.get")) == 4


def test_a_press_brings_the_name(e):
    comment_flow(e)
    e.net.answer = answers({"users.get": error(10)})
    go(e, comment(e))
    more = buttons_of(calls(e, "messages.send")[0][1])[0]
    e.net.answer = answers()
    e.clock.advance(61)
    go(e, press(e, more))
    assert e.store.q1("SELECT first_name FROM contacts WHERE igsid=?", (str(ANN),))["first_name"] == "Ann"


def test_links_that_cannot_be_counted_keep_their_length_when_publishing(make):
    e = make(public_url=URL, track_links=True, options={"confirmation_code": "a1b2"})
    spec = card_flow(1000, 12)
    for card in spec["nodes"]["first"]["blocks"][0]["cards"]:
        for button in card["buttons"]:
            button["url"] = "https://stra\u00dfe.example/" + "x" * 1000
    with pytest.raises(FlowError):
        publish(e, spec)


def test_files_are_named_by_their_kinds(e):
    attached = [{"type": kind, kind: {}} for kind in ("photo", "sticker", "audio_message", "video", "doc", "wall")]
    (found,) = e.channel.parse(message(e, "", attachments=attached), str(GROUP))
    assert found.text == "" and found.media == ("image", "audio", "video", "file")
    assert e.channel.parse(message(e, "", attachments=[{"type": "sticker"}, {"type": ["photo"]}, 1]), str(GROUP)) == []
