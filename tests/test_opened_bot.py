"""A person who opens the bot through a link or the Start button has typed nothing, in Telegram and in MAX."""
import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin
from dmtrigger.api_channel import describe
from dmtrigger.flow_defs import FlowError, save_flow
from dmtrigger.flow_defs import publish as publish_flow

ANN = 123456789


def telegram(e, text, start):
    e.n += 1
    ann = {"id": ANN, "is_bot": False, "first_name": "Ann"}
    return {"update_id": e.n, "message": {"message_id": e.n, "from": ann, "chat": {"id": ANN, "type": "private"},
                                          "date": int(e.clock()), "text": text if start is None else f"/start {start}"}}


def max_(e, text, start):
    e.n += 1
    ann, at = {"user_id": ANN, "is_bot": False, "first_name": "Ann"}, int(e.clock() * 1000) + e.n
    if start is not None:
        return {"update_type": "bot_started", "timestamp": at, "chat_id": 1, "user": ann, "payload": start or None}
    return {"update_type": "message_created", "timestamp": at, "message": {
        "sender": ann, "recipient": {"chat_id": 1, "chat_type": "dialog", "user_id": 77}, "timestamp": at,
        "body": {"mid": f"mid.{e.n}", "seq": e.n, "text": text}}}


@pytest.fixture(params=["telegram", "max"])
def e(request, tmp_path):
    token = {"telegram": "77:AAHdq-made_up_token_of_a_test_bot00", "max": "made-up"}[request.param]
    e = channel_env(tmp_path, request.param, account_id="77", token=token, app_secret="", verify_token="made-up-secret-of-the-webhook")
    e.n, update = 0, {"telegram": telegram, "max": max_}[request.param]

    def go(text=None, start=None):
        e.clock.advance(5)
        e.feed(update(e, text, start))
        e.drain()
    e.go = go
    e.texts = lambda: [r["text"] for r in e.store.q("SELECT text FROM messages WHERE direction='out' ORDER BY id")]
    yield e
    e.store.close()


def say(text):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], "next": "end"}


def link(ref, **match):
    spec = graph_spec({"first": say("From the link")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {"ref": [ref], **match}}]
    return spec


@pytest.mark.parametrize("start", ["summer", "winter", "<x>", ""])
def test_an_opened_bot_answers_no_question(e, start):
    publish(e, link("summer", cooldown_s=86400))
    publish(e, graph_spec({
        "first": {"type": "question", "text": "Your name?", "format": "text", "save_to": "contact.first_name",
                  "next": "thanks"},
        "thanks": say("Thanks")}, flow_id="ask"))
    e.go(start="summer")
    e.go("go")
    assert e.texts() == ["From the link", "Your name?"]
    e.go(start=start)
    assert e.texts() == ["From the link", "Your name?"]
    assert e.store.q1("SELECT first_name FROM contacts")["first_name"] == "Ann"
    e.go("Maya")
    assert e.texts()[-1] == "Thanks" and e.store.q1("SELECT first_name FROM contacts")["first_name"] == "Maya"


def test_a_link_is_no_code_word_and_the_start_button_is(e):
    publish(e, link("summer", cooldown_s=86400))
    assert admin.word_add(e.store, make_spec("start", "start"), now=e.clock())
    for start in ("summer", "summer", "winter", "<x>"):
        e.go(start=start)
    assert e.texts() == ["From the link"] and not e.store.q("SELECT 1 FROM flows")
    e.go(start="")
    assert len(e.store.q("SELECT 1 FROM flows")) == 1


def test_a_label_the_messenger_would_drop_is_not_published(e):
    longest = {"telegram": 64, "max": 128}[e.channel.name]
    assert describe(e.acc, e.channel)["link_label_max"] == longest
    publish(e, link("s" * longest))
    long = link("fine")
    long["id"] = "long"
    long["triggers"][0]["match"]["ref"].append("s" * (longest + 1))
    flow = save_flow(e.store, long, create=True, now=e.clock())
    issue, = flow["issues"]
    assert issue["path"] == "/triggers/0/match/ref/1" and str(longest) in issue["message"] and issue["blocking"]
    with pytest.raises(FlowError) as caught:
        publish_flow(e.store, "long", now=e.clock())
    assert caught.value.errors == [{"path": issue["path"], "message": issue["message"]}]


def test_an_ad_may_have_a_longer_label(e):
    spec = link("s" * 200)
    spec["triggers"][0]["type"] = "ad_click"
    publish(e, spec)
