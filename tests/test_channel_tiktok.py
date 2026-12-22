"""TikTok through the real engine on a fake network. Every id and token is made up."""
import functools
import hashlib
import hmac
import json
import os
import stat
from types import SimpleNamespace

import channel_env as harness
import pytest
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin
from dmtrigger.channels import base, tiktok
from dmtrigger.channels.base import NotSent
from dmtrigger.config import Account, Secrets, load_account, load_secrets
from dmtrigger.erasure import erase_contact

US = "_000madeUpBusinessId"
PERSON = "+ABc1D2/E0fMadeUp=="
APP = "7300000000000000001"
SEND, REFRESH, REGISTER, INFO = (tiktok.API + path for path in (
    "business/message/send/", "tt_user/oauth2/refresh_token/", "business/webhook/update/", "tt_user/token_info/get/"))
OK = {"code": 0, "message": "OK", "data": {"message": {"message_id": "out-1"}}}
CARD = {"first": {"type": "message", "blocks": [{"type": "text", "text": "Which one?"}, {"type": "buttons", "buttons": [
            {"id": "a", "type": "postback", "title": "Red", "next": "red"},
            {"id": "b", "type": "postback", "title": "Blue", "next": "blue"}]}]},
        "red": {"type": "message", "blocks": [{"type": "text", "text": "You took red"}], "next": "end"},
        "blue": {"type": "message", "blocks": [{"type": "text", "text": "You took blue"}], "next": "end"}}
LIST = json.loads(json.dumps(CARD).replace("Which one?", "Which of the two colours would you like to have?"))
HELLO = {"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}


def make(tmp_path, monkeypatch, *, refresh="", app_id=APP, token="access-0", **kw):
    monkeypatch.setattr(harness, "Account", lambda **a: Account(**{**a, "app_id": app_id}))
    monkeypatch.setattr(harness, "Secrets", functools.partial(Secrets, refresh_token=refresh))
    e = harness.channel_env(tmp_path, "tiktok", account_id=US, token=token, app_secret="app-s3cret", **kw)
    e.grants, e.refused = 0, {}

    def answer(method, url, body):
        if url in e.refused:
            return e.refused[url]
        if url == REFRESH:
            e.grants += 1
            return 200, {"code": 0, "data": {"access_token": f"access-{e.grants}", "expires_in": 86400,
                                             "refresh_token": f"refresh-{e.grants}", "open_id": US}}
        return 200, OK

    e.net.answer = answer
    e.posts = lambda url=SEND: [body for _, called, body in e.net.calls if called == url]
    e.texts = lambda: [body["text"]["body"] for body in e.posts() if "text" in body]
    return e


@pytest.fixture
def e(tmp_path, monkeypatch):
    env = make(tmp_path, monkeypatch)
    yield env
    env.store.close()


@pytest.fixture
def r(tmp_path, monkeypatch):
    """With a refresh token."""
    env = make(tmp_path, monkeypatch, refresh="refresh-0")
    yield env
    env.store.close()


def event(e, kind, content, *, account=US):
    at = e.clock()
    ours, theirs = {"id": account, "role": "business_account"}, {"id": "person-1", "role": "personal_account"}
    sender, recipient = (ours, theirs) if kind == "im_send_msg" else (theirs, ours)
    return {"client_key": APP, "event": kind, "create_time": int(at), "user_openid": account, "content": json.dumps({
        "from": "ann" if sender is theirs else "shop", "to": "shop", "unique_identifier": PERSON, "from_user": sender,
        "to_user": recipient, "conversation_id": "conv+1==", "timestamp": int(at * 1000), **content})}


def write(e, text, mid, **more):
    e.feed(event(e, "im_receive_msg", {"message_id": mid, "type": "text", "text": {"body": text}, **more}))
    e.drain()


def press(e, mid, n=0):
    button = e.posts()[-1]["template"]["buttons"][n]
    write(e, button["title"], mid, reply_source_payload={"reply_source_msg_id": "out-1",
                                                         "reply_source_unique_id": button["id"]})


def contact(e):
    return e.store.q1("SELECT contact_id FROM channel_contacts")["contact_id"]


def jobs(e):
    return [row["status"] for row in e.store.q("SELECT status FROM jobs WHERE kind <> 'owner_alert' ORDER BY id")]


# ---- conversations ----
def test_a_code_word_with_the_check_of_the_subscription(tmp_path, monkeypatch):
    e = make(tmp_path, monkeypatch, limits={"follow_gate": True})
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    write(e, "\u0433\u0430\u0439\u0434", "m1", is_follower=False)
    greeting = e.posts()[-1]
    assert (greeting["business_id"], greeting["recipient_type"], greeting["recipient"]) == (US, "CONVERSATION", "conv+1==")
    assert greeting["message_type"] == "TEXT" and "ann" in greeting["text"]["body"]
    assert greeting["text"]["body"].endswith(
        "1. \u041f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c \u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0443\n\n"
        "\u041e\u0442\u0432\u0435\u0442\u044c\u0442\u0435 \u0446\u0438\u0444\u0440\u043e\u0439 1")
    assert e.net.headers[-1]["Access-Token"] == "access-0"

    def wait():
        for _ in range(60):
            e.clock.advance(5)
            e.drain()

    wait()
    write(e, "1", "m2", is_follower=False)
    wait()
    assert "\u041f\u043e\u043a\u0430 \u043d\u0435 \u0432\u0438\u0436\u0443" in e.texts()[-1]
    write(e, "1", "m3", is_follower=True)
    wait()
    assert "\u0417\u0430\u0431\u0440\u0430\u0442\u044c: https://example.com/gaid" in e.texts()[-1]
    e.store.close()


def test_real_buttons_on_a_card(e):
    publish(e, graph_spec(CARD))
    write(e, "go", "m1")
    body = e.posts()[-1]
    assert body["message_type"] == "TEMPLATE" and body["template"]["type"] == "QA_BUTTON_CARD"
    assert body["template"]["title"] == "Which one?"
    assert [(b["type"], b["title"], len(b["id"])) for b in body["template"]["buttons"]] == [
        ("REPLY", "Red", 32), ("REPLY", "Blue", 32)]
    press(e, "m2", 1)
    assert e.texts() == ["You took blue"]


def test_a_title_typed_under_a_card_counts_but_a_number_nobody_showed_does_not(e):
    publish(e, graph_spec(CARD))
    write(e, "go", "m1")
    write(e, "2", "m2")
    assert e.texts() == []
    write(e, " blue ", "m3")
    assert e.texts() == ["You took blue"]


@pytest.mark.parametrize("answer", ["2", "2.", " 2) ", "BLUE"])
def test_a_numbered_list_is_answered_by_number_or_title(e, answer):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    assert e.texts()[-1] == ("Which of the two colours would you like to have?\n\n1. Red\n2. Blue\n\nReply with a number")
    write(e, answer, "m2")
    assert e.texts()[-1] == "You took blue"


@pytest.mark.parametrize("answer", ["3", "0", "12", "2 please", "\u00b2", "stop", "re"])
def test_anything_else_stays_an_ordinary_message(e, answer):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    write(e, answer, "m2")
    assert not any("You took" in text for text in e.texts())


def test_an_answer_with_two_meanings_is_not_guessed(e):
    write(e, "hello", "m1")
    buttons = [{"title": "2", "payload": "one"}, {"title": "3", "payload": "two"}, {"title": "Same", "payload": "three"},
               {"title": "same", "payload": "four"}]
    assert e.channel.dm_buttons(contact(e), "How many?", buttons).ok

    def meaning(text, mid):
        got, = e.channel.parse(event(e, "im_receive_msg", {"message_id": mid, "type": "text", "text": {"body": text}}), US)
        return getattr(got, "payload", None)

    assert [meaning(text, f"q{n}") for n, text in enumerate(("1", "2", "same", "4"))] == ["one", None, None, "four"]


def test_a_quoted_older_message_is_not_an_answer_to_the_list(e):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    write(e, "2", "m2", referenced_message_info={"referenced_message_id": "older"})
    assert len(e.texts()) == 1
    write(e, "2", "m3", referenced_message_info={"referenced_message_id": "out-1"})
    assert e.texts()[-1] == "You took blue"


@pytest.mark.parametrize("source, answered", [("APP", False), ("WEB", False), ("API", True), ("UNKNOWN_SOURCE", True)])
def test_after_a_human_wrote_a_number_answers_the_human(e, source, answered):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    e.clock.advance(5)
    e.feed(event(e, "im_send_msg", {"message_id": "h1", "type": "text", "text": {"body": "How old are you?"},
                                    "message_tag": {"source": source}}))
    e.drain()
    write(e, "2", "m2")
    assert ("You took blue" in e.texts()) is answered


def test_only_the_last_list_can_be_answered_by_number(e):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    assert e.channel.dm_text(contact(e), "One more thing").ok
    write(e, "2", "m2")
    assert "You took blue" not in e.texts()


def test_a_repeated_delivery_means_what_it_meant_the_first_time(e):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    again = event(e, "im_receive_msg", {"message_id": "m2", "type": "text", "text": {"body": "2"}})
    e.feed(again)
    e.drain()
    assert e.channel.dm_buttons(contact(e), "x" * 50, [{"title": "New", "payload": "n"}, {"title": "Newer", "payload": "o"}]).ok
    sent = len(e.posts())
    e.feed(again)
    e.feed({**again, "create_time": again["create_time"] + 1})         # the same message, other bytes
    e.drain()
    assert len(e.posts()) == sent


def test_links_images_and_cards_become_text(e):
    write(e, "hello", "m1")
    who, link = contact(e), {"type": "web_url", "title": "Shop", "url": "https://example.com/s"}
    assert e.channel.dm_buttons(who, "Look", [link, {"title": "More", "payload": "p"}]).ok
    assert e.channel.dm_image(who, "https://example.com/a.png").ok
    assert e.channel.dm_quick_replies(who, "Ok?", [{"content_type": "text", "title": "Yes", "payload": "y"}]).ok
    assert e.channel.dm_cards(who, [{"title": "A", "subtitle": "first", "buttons": [{"title": "Take", "payload": "1"}]},
                                    {"title": "B", "image_url": "https://example.com/b.png", "buttons": [link]}]).ok
    assert e.texts() == ["Look\n\nShop: https://example.com/s\n\n1. More\n\nReply with 1", "https://example.com/a.png",
                         "A\nfirst\n1. Take\n\nB\nhttps://example.com/b.png\nShop: https://example.com/s\n\nReply with 1"]
    assert e.posts()[2]["template"]["title"] == "Ok?"


def test_what_tiktok_could_not_deliver_is_refused_without_a_call(e):
    write(e, "hello", "m1")
    assert e.channel.dm_text(contact(e), "x" * 6001).outcome == "permanent"
    assert e.channel.dm_text("9" * 25, "never wrote to us").outcome == "permanent"
    assert not e.posts()


def test_one_person_stays_one_contact_when_the_conversation_changes(e):
    publish(e, graph_spec(HELLO))
    write(e, "hello", "m1")
    e.clock.advance(1)
    write(e, "go", "m2", conversation_id="conv+2==")
    assert e.posts()[-1]["recipient"] == "conv+2=="
    person = e.store.q1("SELECT * FROM contacts")
    assert person["igsid"] == contact(e) and person["username"] == "ann"
    assert len(e.store.q("SELECT 1 FROM contacts")) == 1


def test_a_link_counts_with_the_first_message_and_only_once(e):
    publish(e, graph_spec(HELLO, trigger="ref_link", word="x") | {"triggers": [
        {"id": "t", "type": "ref_link", "match": {"ref": ["spring"]}}]})
    opened = event(e, "im_referral_msg", {"referral": {"source": "short_link", "short_link": {"ref": "spring"}}})
    e.feed(opened)
    e.drain()
    assert not e.posts()                    # nobody who has not written may be answered
    e.clock.advance(30)
    write(e, "hello", "m1")
    assert e.texts() == ["Hi"]
    e.feed({**opened, "create_time": opened["create_time"] + 1})
    write(e, "hello again", "m2")
    assert e.texts() == ["Hi"]


def test_an_old_link_or_a_strange_one_is_forgotten(e):
    def read(mid):
        got, = e.channel.parse(event(e, "im_receive_msg", {"message_id": mid, "type": "text", "text": {"body": "x"}}), US)
        return got.referral

    def opened(referral):
        assert e.channel.parse(event(e, "im_referral_msg", {"referral": referral}), US) == []

    for strange in (None, "x", {"source": "short_link"}, {"source": "short_link", "short_link": {"ref": "a b"}},
                    {"source": "elsewhere", "elsewhere": {"ref": "a"}}):
        opened(strange)
    assert read("m1") is None
    opened({"source": "ad", "ad": {"ad_id": "1234"}})
    assert (read("m2").kind, read("m2").ad_id, read("m3")) == ("ad_click", "1234", None)
    opened({"source": "short_link", "short_link": {"ref": "late"}})
    e.clock.advance(86401)
    assert read("m4") is None


# ---- order and repetition ----
def written(e):
    return [row["text"] for row in e.store.q("SELECT text FROM messages WHERE direction = 'in' ORDER BY id")]


def test_a_message_read_as_text_never_becomes_a_press(e):
    publish(e, graph_spec(LIST))
    early = event(e, "im_receive_msg", {"message_id": "m0", "type": "text", "text": {"body": "2"}})
    e.feed(early)
    for n in range(tiktok.READ_KEEP + 1):
        write(e, "hello", f"n{n}")
    write(e, "go", "m1")                        # the list appears in the same second
    e.feed({**early, "create_time": early["create_time"] + 1})
    e.drain()
    assert len(e.texts()) == 1
    write(e, "2", "m2")
    assert e.texts()[-1] == "You took blue"


@pytest.mark.parametrize("nodes", [LIST, CARD])
def test_a_press_never_becomes_a_text(e, nodes):
    publish(e, graph_spec(nodes))
    write(e, "go", "m1")
    pressed = event(e, "im_receive_msg", {"message_id": "m2", "type": "text", "text": {"body": "Blue"}})
    e.feed(pressed)
    e.drain()
    for n in range(tiktok.READ_KEEP + 1):
        write(e, "hello", f"n{n}")
    before = written(e), e.texts()
    e.feed({**pressed, "create_time": pressed["create_time"] + 1})
    e.drain()
    assert (written(e), e.texts()) == before and e.texts()[-1] == "You took blue"


def test_the_marks_of_messages_name_nobody(e):
    write(e, "hello", "m-secret")
    keys = [row["key"] for row in e.store.q("SELECT key FROM seen_events WHERE key LIKE 'tiktok:%'")]
    assert keys == [f"tiktok:{hashlib.sha256(b'm-secret').hexdigest()}:text"]


def two_lists(e):
    publish(e, graph_spec(LIST))
    publish(e, graph_spec(json.loads(json.dumps(LIST).replace("You took", "Second list:")), flow_id="other", word="more"))
    write(e, "go", "m1")


def test_after_an_unclear_list_a_typed_number_presses_nothing(e):
    two_lists(e)
    e.net.script = [TimeoutError()]
    write(e, "more", "m2")
    write(e, "2", "m3")
    assert len(e.texts()) == 2                  # both lists and nothing after them
    write(e, "more", "m4")                      # a list that did arrive can be answered again
    write(e, "2", "m5")
    assert e.texts()[-1] == "Second list: blue"


def test_the_button_of_an_unclear_card_still_works(e):
    publish(e, graph_spec(CARD))
    e.net.script = [TimeoutError()]
    write(e, "go", "m1")
    write(e, "Blue", "m2")
    assert e.texts() == []
    press(e, "m3", 1)
    assert e.texts() == ["You took blue"]


def test_after_a_crash_in_a_send_a_typed_number_presses_nothing(e):
    two_lists(e)
    answer = e.net.answer

    def killed(*call):
        raise SystemExit

    e.net.answer = killed
    with pytest.raises(SystemExit):
        write(e, "more", "m2")
    e.net.answer = answer
    e.worker.recover()
    write(e, "2", "m3")
    assert len(e.texts()) == 2


def test_a_refused_list_leaves_the_one_before_it(e):
    two_lists(e)
    e.net.script = [(200, {"code": 40064})]
    write(e, "more", "m2")
    write(e, "2", "m3")
    assert e.texts()[-1] == "You took blue"


def test_a_number_written_before_the_list_arrived_is_not_an_answer_to_it(e):
    publish(e, graph_spec(LIST))
    early = event(e, "im_receive_msg", {"message_id": "m2", "type": "text", "text": {"body": "2"}})
    e.clock.advance(2)
    write(e, "go", "m1")
    e.feed(early)
    undated = json.loads(early["content"]) | {"message_id": "m3", "timestamp": None}
    e.feed({**early, "content": json.dumps(undated)})
    e.drain()
    assert len(e.texts()) == 1


def test_an_event_without_the_id_of_the_person_makes_no_second_contact(e, caplog):
    publish(e, graph_spec(HELLO))
    write(e, "stop", "m1")
    for n, missing in enumerate((None, "")):
        write(e, "go", f"x{n}", unique_identifier=missing, from_user={"id": PERSON, "role": "personal_account"})
    write(e, "go", "m2")
    assert not e.posts() and len(e.store.q("SELECT 1 FROM contacts")) == 1
    assert "without unique_identifier" in caplog.text
    assert not any(name in caplog.text for name in (PERSON, "conv+1", US, "ann"))


@pytest.mark.parametrize("offset, answered", [(1, False), (-10, False), (None, False), (-60, True)])
def test_a_human_who_wrote_while_the_list_was_being_sent(e, offset, answered):
    publish(e, graph_spec(LIST))
    started, answer = e.clock(), e.net.answer

    def slow(*call):
        e.clock.advance(3)
        return answer(*call)

    e.net.answer = slow
    write(e, "go", "m1")
    e.feed(event(e, "im_send_msg", {"message_id": "h1", "message_tag": {"source": "APP"},
                                    "timestamp": None if offset is None else int((started + offset) * 1000)}))
    write(e, "2", "m2")
    assert ("You took blue" in e.texts()) is answered


def test_a_late_webhook_brings_back_neither_the_conversation_nor_the_subscription(e):
    publish(e, graph_spec(HELLO))
    old = event(e, "im_receive_msg", {"message_id": "m1", "type": "text", "text": {"body": "hello"}, "is_follower": False})
    e.feed(old)
    e.clock.advance(60)
    write(e, "hello", "m2", conversation_id="conv+2==", is_follower=True)
    e.feed({**old, "create_time": int(e.clock())})
    e.feed({**old, "content": json.dumps(json.loads(old["content"]) | {"message_id": "m0", "timestamp": None})})
    write(e, "go", "m3", conversation_id="conv+3==", timestamp=int((e.clock() - 30) * 1000))
    assert e.posts()[-1]["recipient"] == "conv+2==" and e.channel.follows_us(contact(e))[0] is True


def test_only_a_new_message_takes_a_fresh_link(e):
    publish(e, graph_spec(HELLO, trigger="ref_link", word="x") | {"triggers": [
        {"id": "t", "type": "ref_link", "match": {"ref": ["spring"]}}]})
    old = event(e, "im_receive_msg", {"message_id": "m1", "type": "text", "text": {"body": "hello"}})
    late = event(e, "im_receive_msg", {"message_id": "m0", "type": "text", "text": {"body": "hello"}})
    winter = event(e, "im_referral_msg", {"referral": {"source": "short_link", "short_link": {"ref": "winter"}}})
    e.feed(old)
    e.feed(winter)
    e.drain()
    e.clock.advance(60)
    e.feed(event(e, "im_referral_msg", {"referral": {"source": "short_link", "short_link": {"ref": "spring"}}}))
    e.feed({**winter, "create_time": winter["create_time"] + 1})
    e.feed({**old, "create_time": old["create_time"] + 1})
    e.feed(late)
    e.drain()
    assert not e.posts()
    write(e, "hello", "m2")
    assert e.texts() == ["Hi"]


# ---- webhooks ----
def test_the_same_delivery_twice_is_answered_once(e):
    publish(e, graph_spec(HELLO))
    write(e, "go", "m1")
    write(e, "go", "m1")
    e.clock.advance(1)
    write(e, "go", "m1")
    assert e.texts() == ["Hi"]


def test_our_own_messages_and_other_accounts_are_ignored(e):
    publish(e, graph_spec(HELLO))
    text = {"message_id": "m1", "type": "text", "text": {"body": "go"}}
    e.feed(event(e, "im_send_msg", {**text, "message_tag": {"source": "API"}}))
    e.feed(event(e, "im_receive_msg", text, account="_000someoneElse"))
    foreign = event(e, "im_receive_msg", {**text, "to_user": {"id": "_000someoneElse", "role": "business_account"}})
    e.feed(foreign)
    e.feed(event(e, "im_receive_msg", {**text, "from_user": {"id": US, "role": "business_account"}}))
    e.drain()
    assert not e.net.calls and not e.store.q("SELECT 1 FROM contacts")


def test_unknown_shapes_are_ignored(e):
    good = event(e, "im_receive_msg", {"message_id": "m1", "type": "text", "text": {"body": "go"}})
    parse = functools.partial(e.channel.parse, account_id=US)
    for bad in (None, [], "x", {}, {**good, "event": "im_mark_read_msg"}, {**good, "event": "im_receive_msg_eu"},
                {**good, "event": ["x"]}, {**good, "content": {}}, {**good, "content": "[]"}):
        assert parse(bad) == []
    for change in ({"message_id": None}, {"message_id": ""}, {"conversation_id": None}, {"unique_identifier": 5},
                   {"unique_identifier": "x" * 513}, {"to_user": None}, {"text": None}, {"text": {"body": 1}},
                   {"type": "sticker"}, {"type": "reaction"}):
        assert parse(event(e, "im_receive_msg", {"message_id": "m1", "type": "text", "text": {"body": "go"}, **change})) == []
    e.feed({**good, "content": "{"})
    e.feed(good)
    e.drain()                               # what cannot be read does not stop the queue
    assert e.store.q1("SELECT COUNT(*) AS n FROM contacts")["n"] == 1


def sign(raw, at, secret="app-s3cret"):
    return hmac.new(secret.encode(), f"{at}.".encode() + raw, hashlib.sha256).hexdigest()


def test_the_signature(e):
    raw, now = b'{"a": "\xd0\xb3"}', int(e.clock())
    good = sign(raw, now)

    def check(header, body=raw, name="TikTok-Signature"):
        return e.channel.verify({} if header is None else {name: header}, body)

    assert check(f"t={now},s={good}") and check(f"s={good}, t={now}", name="tiktok-signature")
    assert check(f"t={now - 299},s={sign(raw, now - 299)}") and check(f"t={now + 299},s={sign(raw, now + 299)}")
    assert not check(f"t={now},s={good}", body=raw + b" ")
    for bad in (None, "", "t", good, f"t={now}", f"s={good}", f"t={now},s=", f"t=,s={good}", f"t={now},s={good[:-1]}",
                f"t={now},s={good.upper()}", f"t={now},s={'0' * 64}", f"t={now + 1},s={good}", f"t={now},t={now},s={good}",
                f"t={now},s={good},s={good}", f"t= {now},s={good}", f"t={now}\u0661,s={good}", f"t={now},s=\u0433{good[1:]}",
                f"t={now},s={sign(raw, now, 'other')}", f"t={now - 301},s={sign(raw, now - 301)}",
                f"t={now + 301},s={sign(raw, now + 301)}"):
        assert not check(bad), bad
    assert e.channel.handshake({"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "1"}) is None


def test_no_secret_means_no_webhook(tmp_path):
    acc = Account(name="t", username="", ig_user_id=US, app_id=APP, state_dir=tmp_path, runtime_dir=tmp_path, channel="tiktok")
    channel = tiktok.TikTok(acc, Secrets(access_token="a", app_secret="", verify_token="v"))
    channel.store = SimpleNamespace(clock=lambda: 1000.0)
    assert not channel.verify({"TikTok-Signature": f"t=1000,s={sign(b'{}', 1000, '')}"}, b"{}")


# ---- answers of TikTok ----
@pytest.mark.parametrize("status, body, sending, reading", [
    (200, {"code": 0}, "ok", "ok"),
    (500, {"code": 0}, "unconfirmed", "retry"),
    (200, {"code": 40100}, "rate_limit", "rate_limit"),
    (200, {"code": 40133}, "rate_limit", "rate_limit"),
    (429, {}, "rate_limit", "rate_limit"),
    (200, {"code": 40102}, "token", "token"),
    (200, {"code": 40105}, "token", "token"),
    (401, {"code": 40104}, "token", "token"),
    (200, {"code": 40113}, "token", "token"),
    (200, {"code": 40001}, "permanent", "permanent"),
    (200, {"code": 40002}, "permanent", "permanent"),
    (200, {"code": 40007}, "permanent", "permanent"),
    (200, {"code": 40064}, "permanent", "permanent"),
    (404, {}, "permanent", "permanent"),
    (200, {"code": 50000}, "unconfirmed", "retry"),
    (200, {"code": 51065}, "unconfirmed", "retry"),
    (200, {"code": 99999}, "unconfirmed", "retry"),
    (200, {"code": "0"}, "unconfirmed", "retry"),
    (200, {"code": False}, "unconfirmed", "retry"),
    (200, {}, "unconfirmed", "retry"),
    (502, {}, "unconfirmed", "retry"),
])
def test_every_class_of_answer(e, status, body, sending, reading):
    assert e.channel.classify(status, body, {}, sends=True).outcome == sending
    assert e.channel.classify(status, body, {}, sends=False).outcome == reading


@pytest.mark.parametrize("step, calls, last", [
    ((200, {"code": 50000}), 1, "unconfirmed"), (TimeoutError(), 1, "unconfirmed"), ((200, ["?"]), 1, "unconfirmed"),
    ((200, {"code": 40064, "message": "x"}), 1, "failed"), (NotSent("x"), 2, "done")])
def test_only_what_surely_was_not_sent_is_repeated(e, step, calls, last):
    publish(e, graph_spec(HELLO))
    e.net.script = [step]
    write(e, "go", "m1")
    e.clock.advance(3600)
    e.drain()
    assert (len(e.posts()), jobs(e)[-1]) == (calls, last)


def test_the_documented_wait_after_the_rate_limit(e):
    publish(e, graph_spec(HELLO))
    e.net.script = [(200, {"code": 40100})]
    write(e, "go", "m1")
    e.clock.advance(299)
    e.drain()
    assert len(e.posts()) == 1
    e.clock.advance(2)
    e.drain()
    assert len(e.posts()) == 2


@pytest.mark.parametrize("wait, sent", [(48 * 3600 - 60, 1), (48 * 3600 + 60, 0)])
def test_the_window_of_48_hours(e, wait, sent):
    publish(e, graph_spec({"first": {"type": "delay", "seconds": wait, "next": "late"},
                           "late": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}))
    write(e, "go", "m1")
    e.clock.advance(wait + 1)
    e.drain()
    assert len(e.posts()) == sent


def test_a_dead_token_without_a_refresh_token_stops_everything_and_tells_the_owner(e):
    publish(e, graph_spec(HELLO))
    e.net.script = [(200, {"code": 40105})]
    write(e, "go", "m1")
    e.clock.advance(3600)
    e.drain()
    assert len(e.net.calls) == 1 and e.store.get_state("token_blocked")
    assert e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


def test_the_token_check(e):
    def answered(**data):
        e.refused[INFO] = 200, {"code": 0, "data": data}
        return e.channel.token_health().outcome

    assert answered(creator_id=US, scope="user.info.basic,message.list.send") == "ok"
    assert e.posts(INFO)[-1] == {"app_id": APP, "access_token": "access-0"}
    assert answered(creator_id="_000someoneElse", scope="message.list.send") == "permanent"
    assert answered(creator_id=US, scope="message.list.sending") == "permanent"
    assert answered(creator_id=US) == "permanent"
    e.refused[INFO] = 200, {"code": 40105}
    assert e.channel.token_health().outcome == "token"


# ---- webhook registration ----
def test_the_webhook_is_registered_once(tmp_path, monkeypatch):
    e = make(tmp_path, monkeypatch, public_url="https://bot.example.com/tt")
    e.drain()
    e.clock.advance(7200)
    e.drain()
    assert e.posts(REGISTER) == [{"app_id": APP, "secret": "app-s3cret", "event_type": "DIRECT_MESSAGE",
                                  "callback_url": "https://bot.example.com/tt/webhook"}]
    e.store.close()


@pytest.mark.parametrize("step, wait", [(NotSent("x"), 61), (TimeoutError(), 61), ((200, {"code": 40002}), 3601)])
def test_a_registration_that_failed_is_tried_again(tmp_path, monkeypatch, step, wait):
    e = make(tmp_path, monkeypatch, public_url="https://bot.example.com/tt")
    e.net.script = [step]
    e.drain()
    e.clock.advance(wait - 2 if wait > 61 else 30)
    e.drain()
    assert len(e.posts(REGISTER)) == 1
    e.clock.advance(wait)
    e.drain()
    assert len(e.posts(REGISTER)) == 2
    e.store.close()


@pytest.mark.parametrize("kw", [{"options": {"register_webhook": False}}, {"app_id": ""}, {"dry_run": True}])
def test_when_the_webhook_is_not_registered(tmp_path, monkeypatch, kw):
    e = make(tmp_path, monkeypatch, public_url="https://bot.example.com/tt",
             refresh="refresh-0" if "dry_run" in kw else "", **kw)
    e.drain()
    e.clock.advance(7200)
    e.drain()
    assert not e.net.calls
    e.store.close()


# ---- the access token ----
def used(e):
    """The access token of every send."""
    return [headers["Access-Token"] for (_, url, _), headers in zip(e.net.calls, e.net.headers) if url == SEND]


def again(e, tmp_path, monkeypatch, **kw):
    """The program restarted: a new instance on the same directory, at the same time of day."""
    now = e.clock()
    e.store.close()
    e = make(tmp_path, monkeypatch, **{"refresh": "refresh-0", **kw})
    e.clock.t = now
    e.worker.recover()
    return e


def test_the_token_is_refreshed_ahead_of_time_and_survives_a_restart(r, tmp_path, monkeypatch):
    publish(r, graph_spec(HELLO))
    r.drain()
    assert r.posts(REFRESH) == [{"client_id": APP, "client_secret": "app-s3cret", "grant_type": "refresh_token",
                                 "refresh_token": "refresh-0"}]
    write(r, "go", "m1")
    assert used(r) == ["access-1"]
    r.clock.advance(17 * 3600)
    r.drain()
    assert r.grants == 1
    r.clock.advance(2 * 3600)
    r.drain()
    assert [body["refresh_token"] for body in r.posts(REFRESH)] == ["refresh-0", "refresh-1"]
    r = again(r, tmp_path, monkeypatch)
    write(r, "go", "m2")
    assert used(r) == ["access-2"] and not r.posts(REFRESH)
    r.clock.advance(20 * 3600)
    r.drain()
    assert r.posts(REFRESH)[0]["refresh_token"] == "refresh-2"
    r.store.close()


def test_the_tokens_are_in_a_private_file_and_nowhere_else(r, tmp_path, caplog):
    caplog.set_level("DEBUG")
    publish(r, graph_spec(HELLO))
    write(r, "go", "m1")
    r.refused[REFRESH] = 200, {"code": 40103, "message": "refresh-1 is bad"}
    r.net.script = [(200, {"code": 40105, "message": "access-1 is bad"})]
    r.clock.advance(3600)
    write(r, "go", "m2")
    r.store.q("PRAGMA wal_checkpoint(TRUNCATE)")
    secrets = ("access-", "refresh-", "app-s3cret")
    for path in tmp_path.iterdir():
        if path.name != "tiktok.json":
            assert not any(secret.encode() in path.read_bytes() for secret in secrets), path.name
    grant = r.channel._grant
    shown = caplog.text + repr(r.channel) + repr(grant) + repr(r.channel._secrets) + repr(r.engine.acc)
    assert "refused to refresh" in caplog.text and not any(secret in shown for secret in secrets)
    assert "refresh-0" not in (tmp_path / "tiktok.json").read_text(encoding="utf-8")
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "tiktok.json").stat().st_mode) == 0o600


def test_a_refused_token_is_replaced_and_the_message_sent_once(r):
    publish(r, graph_spec(HELLO))
    r.drain()
    r.clock.advance(3600)
    r.net.script = [(200, {"code": 40102})]
    write(r, "go", "m1")
    r.clock.advance(3600)
    r.drain()
    assert used(r) == ["access-1", "access-2"] and jobs(r)[-1] == "done"
    assert not r.store.get_state("token_blocked")


def test_a_new_token_that_is_refused_as_well_is_not_refreshed_forever(r):
    publish(r, graph_spec(HELLO))
    r.refused[SEND] = 200, {"code": 40105}
    write(r, "go", "m1")
    r.clock.advance(3600)
    r.drain()
    assert (r.grants, len(r.posts())) == (1, 1) and r.store.get_state("token_blocked")


def test_a_final_refusal_stops_everything_until_new_credentials(r, tmp_path, monkeypatch):
    publish(r, graph_spec(HELLO))
    r.refused[REFRESH] = 200, {"code": 40103}
    write(r, "go", "m1")
    r.clock.advance(7200)
    r.drain()
    assert len(r.posts(REFRESH)) == 1 and not r.posts() and r.store.get_state("token_blocked")
    assert r.channel.dm_text(contact(r), "x").outcome == "token"
    r = again(r, tmp_path, monkeypatch, refresh="refresh-new", token="access-new")
    write(r, "go", "m2")
    assert r.posts(REFRESH)[0]["refresh_token"] == "refresh-new" and not r.store.get_state("token_blocked")
    assert used(r)[-1] == "access-1"
    r.store.close()


@pytest.mark.parametrize("step", [NotSent("x"), TimeoutError(), (500, {}), (200, {"code": 50000}),
                                  (200, {"code": 0}), (200, {"code": 0, "data": {"access_token": "a b"}}),
                                  (200, {"code": 0, "data": {"access_token": ""}})])
def test_an_unclear_refresh_is_tried_again_in_a_minute(r, step):
    r.net.script = [step]
    r.drain()
    assert len(r.posts(REFRESH)) == 1 and r.channel.ready and r.channel._token == "access-0"
    r.clock.advance(61)
    r.drain()
    assert len(r.posts(REFRESH)) == 2 and r.channel._token == "access-1"


def test_a_limited_refresh_waits_as_long_as_documented(r):
    r.net.script = [(200, {"code": 40100})]
    r.drain()
    for wait, tried in ((61, 1), (200, 1), (61, 2)):
        r.clock.advance(wait)
        r.drain()
        assert len(r.posts(REFRESH)) == tried


def test_a_new_refresh_token_is_kept_even_without_an_access_token(r, tmp_path):
    r.net.script = [(200, {"code": 0, "data": {"access_token": "", "refresh_token": "refresh-new", "open_id": US}})]
    r.drain()
    assert json.loads((tmp_path / "tiktok.json").read_text(encoding="utf-8"))["refresh_token"] == "refresh-new"
    r.clock.advance(61)
    r.drain()
    assert [body["refresh_token"] for body in r.posts(REFRESH)] == ["refresh-0", "refresh-new"]


def test_the_next_good_token_resumes_sending(r):
    publish(r, graph_spec(HELLO))
    r.drain()
    r.net.script = [(200, {"code": 40102})]
    write(r, "go", "m1")
    assert r.store.get_state("token_blocked")
    r.clock.advance(86400 - tiktok.REFRESH_BELOW + 61)
    r.drain()
    assert not r.store.get_state("token_blocked")
    write(r, "go", "m2")
    assert used(r)[-1] == "access-2"


def test_unsaved_tokens_are_written_at_shutdown(r, tmp_path, monkeypatch):
    write_private = tiktok.write_private
    monkeypatch.setattr(tiktok, "write_private", lambda *a: (_ for _ in ()).throw(OSError()))
    r.drain()
    assert not (tmp_path / "tiktok.json").exists()
    monkeypatch.setattr(tiktok, "write_private", write_private)
    r.channel.close()
    assert json.loads((tmp_path / "tiktok.json").read_text(encoding="utf-8"))["refresh_token"] == "refresh-1"


def test_messages_wait_while_an_expired_token_cannot_be_refreshed(r):
    publish(r, graph_spec(HELLO))
    r.drain()
    r.refused[REFRESH] = 503, {}
    r.clock.advance(86401)
    write(r, "go", "m1")
    for _ in range(20):
        r.clock.advance(61)
        r.drain()
    assert not r.posts()
    del r.refused[REFRESH]
    r.clock.advance(61)
    r.drain()
    assert used(r) == ["access-2"]


def test_a_crash_between_the_refresh_and_saving_it(r, tmp_path, monkeypatch):
    publish(r, graph_spec(HELLO))
    monkeypatch.setattr(tiktok, "write_private", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        r.drain()
    assert not r.posts()                        # a pair that is not saved is never used
    monkeypatch.undo()
    r = again(r, tmp_path, monkeypatch)
    r.refused[REFRESH] = 200, {"code": 40103}   # the worst case: TikTok no longer takes the old refresh token
    write(r, "go", "m1")
    assert r.posts(REFRESH)[0]["refresh_token"] == "refresh-0"
    assert not r.posts() and r.store.get_state("token_blocked")
    assert r.store.q("SELECT 1 FROM events WHERE type='owner_alert'")
    r.store.close()


def test_a_full_disk_does_not_lose_the_new_tokens(r, tmp_path, monkeypatch, caplog):
    write_private = tiktok.write_private

    def full(path, data):
        raise OSError("disk full: " + data.decode())

    monkeypatch.setattr(tiktok, "write_private", full)
    publish(r, graph_spec(HELLO))
    write(r, "go", "m1")
    assert used(r) == ["access-1"] and "OSError" in caplog.text and "refresh-1" not in caplog.text
    monkeypatch.setattr(tiktok, "write_private", write_private)
    r.clock.advance(61)
    r.drain()
    assert r.grants == 1 and json.loads((tmp_path / "tiktok.json").read_text(encoding="utf-8"))["refresh_token"] == "refresh-1"


@pytest.mark.parametrize("damage", ["", "{", "[]", "{}", None])
def test_a_damaged_token_file_never_brings_the_old_token_back(r, tmp_path, monkeypatch, damage):
    r.drain()
    path = tmp_path / "tiktok.json"
    if damage is None:
        damage = json.dumps({**json.loads(path.read_text(encoding="utf-8")), "access_token": ""})
    path.write_text(damage, encoding="utf-8")
    r = again(r, tmp_path, monkeypatch)
    publish(r, graph_spec(HELLO))
    write(r, "go", "m1")
    assert not r.net.calls and r.store.get_state("token_blocked")
    r.store.close()


def test_a_refresh_token_of_another_account_is_not_used(r):
    r.refused[REFRESH] = 200, {"code": 0, "data": {"access_token": "theirs", "refresh_token": "x", "open_id": "_other"}}
    publish(r, graph_spec(HELLO))
    write(r, "go", "m1")
    assert not r.posts() and r.store.get_state("token_blocked")


# ---- erasure ----
def test_erasing_a_person_leaves_nothing_behind(e):
    publish(e, graph_spec(LIST))
    write(e, "go", "m1", is_follower=True)
    who = contact(e)
    assert e.channel.follows_us(who)[0] is True
    assert erase_contact(e.store, who, now=e.clock())
    assert not e.store.q("SELECT 1 FROM channel_contacts")
    assert not e.store.q("SELECT 1 FROM channel_payloads WHERE token LIKE 'contact:%'")
    for row in e.store.q("SELECT body FROM inbox"):
        assert not any(part in bytes(row["body"]) for part in (PERSON.encode(), b"conv+1", b"person-1", b"ann"))
    e.channel._keep(who, {"menu": None})        # a send that was in flight comes back
    assert not e.store.q("SELECT 1 FROM channel_payloads WHERE token LIKE 'contact:%'")
    assert e.channel.dm_text(who, "x").outcome == "permanent"


def test_what_arrives_late_does_not_bring_an_erased_person_back(e):
    message = event(e, "im_receive_msg", {"message_id": "m1", "type": "text", "text": {"body": "hello"}})
    link = event(e, "im_referral_msg", {"referral": {"source": "short_link", "short_link": {"ref": "spring"}}})
    sticker = event(e, "im_receive_msg", {"message_id": "m2", "type": "sticker"})
    echo = event(e, "im_send_msg", {"message_id": "h1", "message_tag": {"source": "APP"}})
    e.feed(message)
    e.drain()
    assert erase_contact(e.store, contact(e), now=e.clock())
    e.clock.advance(60)
    for late in ({**message, "create_time": message["create_time"] + 1}, link, sticker, echo):
        e.feed(late)
    e.drain()
    for table in ("contacts", "channel_contacts", "channel_payloads"):
        assert not e.store.q(f"SELECT 1 FROM {table}"), table


# ---- settings ----
def test_a_late_event_does_not_bring_an_erased_person_back(e):
    write(e, "hello", "m1")
    late = event(e, "im_receive_msg", {"message_id": "m2", "type": "text", "text": {"body": "hi"}})
    late["content"] = " " + late["content"].replace("=", "\\u003d")
    who = contact(e)
    e.clock.advance(5)
    e.feed(late)
    assert erase_contact(e.store, who, now=e.clock())
    e.feed({**late, "create_time": 1})
    e.drain()
    for table in ("contacts", "channel_contacts", "channel_payloads"):
        assert not e.store.q(f"SELECT 1 FROM {table}"), table
    assert all(bytes(row["body"]) == b"{}" for row in e.store.q("SELECT body FROM inbox"))


def test_settings(tmp_path):
    path = tmp_path / "account.toml"
    path.write_text(f'name = "a"\nchannel = "tiktok"\naccount_id = "{US}"\napp_id = "ab12"\n[tiktok]\nbutton_hint = ""\n',
                    encoding="utf-8")
    acc = load_account(path)
    assert (acc.ig_user_id, acc.app_id) == (US, "ab12")
    for name in ("access_token", "app_secret", "verify_token"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert load_secrets(str(tmp_path)).refresh_token == ""
    (tmp_path / "refresh_token").write_text("r\n", encoding="utf-8")
    secrets = load_secrets(str(tmp_path))
    assert secrets.refresh_token == "r" and "refresh_token" not in repr(secrets)
    channel = tiktok.TikTok(acc, secrets)
    assert isinstance(channel, base.Channel) and not channel.has_comments


@pytest.mark.parametrize("options, app_id", [({"nope": 1}, APP), ({"button_hint": 5}, APP), ({"button_hint": "x" * 201}, APP),
                                             ({"register_webhook": "yes"}, APP), ({}, "")])
def test_bad_settings(tmp_path, monkeypatch, options, app_id):
    with pytest.raises(ValueError):
        make(tmp_path, monkeypatch, options=options, app_id=app_id, refresh="refresh-0")


@pytest.mark.parametrize("hint, end", [("", "2. Blue"), ("Write 1 or 2", "\n\nWrite 1 or 2")])
def test_the_hint_can_be_changed(tmp_path, monkeypatch, hint, end):
    e = make(tmp_path, monkeypatch, options={"button_hint": hint})
    publish(e, graph_spec(LIST))
    write(e, "go", "m1")
    assert e.texts()[-1].endswith(end)
    e.store.close()
