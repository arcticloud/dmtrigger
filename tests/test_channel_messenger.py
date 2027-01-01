"""A Facebook Page on a fake network, through the real engine, queue and worker."""
import hashlib
import hmac
import json
import time
import urllib.parse
from datetime import datetime, timezone

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin, events, messaging_profile
from dmtrigger.channels.base import NotSent
from dmtrigger.erasure import erase_contact

PAGE, ANN, BOB, POST = "100200300400500", "7001002003004005", "7001002003004006", "100200300400500_900"
API = "https://graph.facebook.com/v24.0"
TOKEN = "EAAmadeuptoken"
SENT = {"recipient_id": ANN, "message_id": "m_sent"}


@pytest.fixture
def e(tmp_path):
    env = channel_env(tmp_path, "messenger", account_id=PAGE, token=TOKEN)
    env.net.answer = lambda method, url, body: (200, SENT)
    env.drain()                                     # the subscription at the start
    env.started = list(env.net.calls)
    env.net.calls.clear()
    yield env
    env.store.close()


def feed(e, *, changes=(), messaging=(), page=PAGE, kind="page"):
    e.feed({"object": kind, "entry": [{"id": page, "time": int(e.clock()), "changes": list(changes),
                                       "messaging": list(messaging)}]})
    e.drain()


def comment(e, text="guide", cid="900_1", who=ANN, **value):
    return {"field": "feed", "value": {
        "from": {"id": who, "name": "Ann Example"}, "item": "comment", "verb": "add", "comment_id": cid, "post_id": POST,
        "parent_id": POST, "created_time": int(e.clock()), "message": text, **value}}


def item(e, who=ANN, to=PAGE, **content):
    return {"sender": {"id": who}, "recipient": {"id": to}, "timestamp": int(e.clock() * 1000), **content}


def write(e, text, mid="m_1", **message):
    feed(e, messaging=[item(e, message={"mid": mid, "text": text, **message})])


def press(e, payload, title="More", mid="m_p", **more):
    feed(e, messaging=[item(e, postback={"mid": mid, "title": title, "payload": payload, **more})])


def sent(e):
    """(path, body) of every call that changes something at Meta."""
    return [(url.removeprefix(API + "/"), body) for method, url, body in e.net.calls if method != "GET"]


def template(body):
    return body["message"]["attachment"]["payload"]


def text_node(text, next="end"):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], "next": next}


def buttons(text, *items, **more):
    return {"type": "message", "blocks": [{"type": "text", "text": text}, {"type": "buttons", "buttons": list(items)}], **more}


MORE = {"id": "b", "type": "postback", "title": "More", "next": "second"}


# ---------------------------------------------------------------------------------------------- comments
def test_a_comment_leads_to_the_material(e):
    publish(e, graph_spec({
        "first": buttons("Hi {{contact.first_name}}, press", MORE, next="under"),
        "under": {**text_node("Look in Messenger"), "delivery": "comment_reply"},
        "second": buttons("Here it is", {"id": "u", "type": "url", "title": "Open", "url": "https://example.com/x"},
                          next="end"),
    }, trigger="comment_keyword", word="guide"))
    feed(e, changes=[comment(e)])
    (private_path, private), (public_path, public) = sent(e)
    assert (private_path, private["recipient"]) == (f"{PAGE}/messages", {"comment_id": "900_1"})
    assert private["messaging_type"] == "RESPONSE" and template(private)["template_type"] == "button"
    assert template(private)["text"] == "Hi Ann, press"
    assert (public_path, public) == ("900_1/comments", {"message": "Look in Messenger"})

    payload = template(private)["buttons"][0]["payload"]
    feed(e, messaging=[item(e, who=BOB, postback={"mid": "m_b", "title": "More", "payload": payload})])
    assert len(sent(e)) == 2                        # somebody else's button
    press(e, payload)
    path, material = sent(e)[-1]
    assert (path, material["recipient"], material["messaging_type"]) == (f"{PAGE}/messages", {"id": ANN}, "RESPONSE")
    assert template(material)["buttons"] == [{"type": "web_url", "title": "Open", "url": "https://example.com/x"}]
    assert len(sent(e)) == 3
    feed(e, changes=[comment(e)])                   # the same comment delivered again
    assert len(sent(e)) == 3


def test_a_code_word_under_a_post(e):
    assert admin.word_add(e.store, make_spec(word="guide"), now=e.clock())
    feed(e, changes=[comment(e, "Guide please")])
    e.clock.advance(10)
    e.drain()
    greeting, reply = sent(e)
    assert greeting[1]["recipient"] == {"comment_id": "900_1"} and reply[0] == "900_1/comments"
    assert "{name}" not in template(greeting[1])["text"]
    assert e.store.q1("SELECT first_name FROM contacts WHERE igsid=?", (ANN,))["first_name"] == "Ann"
    press(e, template(greeting[1])["buttons"][0]["payload"])
    assert sent(e)[-1][1]["recipient"] == {"id": ANN} and "example.com" in json.dumps(sent(e)[-1][1])


def test_the_word_a_post_advertises(e):
    assert admin.word_add(e.store, make_spec(word="guide"), now=e.clock())
    e.net.answer = lambda method, url, body: (200, {"message": 'Comment "guide" below', "id": POST} if method == "GET" else SENT)
    feed(e, changes=[comment(e, "giude")])
    assert e.net.calls[0][:2] == ("GET", f"{API}/{POST}?fields=message")
    assert sent(e)[0][1]["recipient"] == {"comment_id": "900_1"}


@pytest.mark.parametrize("change", [
    {"verb": "edited"}, {"verb": "remove"}, {"verb": "hide"}, {"item": "reaction"}, {"item": "post"}, {"from": None},
    {"from": {"id": PAGE, "name": "The Page"}}, {"message": None}, {"post_id": None}, {"comment_id": None}])
def test_what_is_not_a_new_comment_of_a_person_is_ignored(e, change):
    assert e.channel.parse({"object": "page", "entry": [{"id": PAGE, "changes": [comment(e)]}]}, PAGE) == [
        events.Comment("900_1", ANN, None, POST, "guide", e.clock(), first_name="Ann")]
    assert e.channel.parse({"object": "page", "entry": [{"id": PAGE, "changes": [comment(e, **change)]}]}, PAGE) == []


def test_lost_comments_are_found_by_polling(e):
    assert admin.word_add(e.store, make_spec(word="guide"), now=e.clock())
    stamp = datetime.fromtimestamp(e.clock() - 1200, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

    def answer(method, url, body):
        if method != "GET":
            return 200, SENT
        if "/published_posts" in url:
            return 200, {"data": [{"id": POST, "created_time": stamp}]}
        rows = [{"id": "900_7", "message": "guide", "created_time": stamp, "from": {"id": ANN, "name": "Ann Example"}},
                {"id": "900_8", "message": "guide", "created_time": stamp, "from": {"id": PAGE, "name": "The Page"}},
                {"id": "900_9", "message": "guide", "created_time": stamp}]
        return 200, {"data": rows, "paging": {"cursors": {"after": "abc"}}}

    e.net.answer = answer
    assert e.engine.reconcile() == 1
    e.drain()
    assert [body["recipient"] for path, body in sent(e) if path.endswith("/messages")] == [{"comment_id": "900_7"}]
    assert urllib.parse.parse_qs(e.net.calls[1][1].partition("?")[2])["fields"] == [
        "id,message,created_time,from,is_hidden"]
    assert e.engine.reconcile() == 0


# ---------------------------------------------------------------------------------------------- messages
def test_polling_skips_edited_and_hidden_comments_and_knows_the_name(e):
    publish(e, graph_spec({"first": buttons("{{contact.first_name}}", MORE), "second": text_node("Here")},
                          trigger="comment_keyword", word="guide"))
    feed(e, changes=[comment(e, "hello", "900_5"), comment(e, "guide", "900_5", verb="edited")])
    feed(e, changes=[comment(e, "guide", "900_8", is_hidden=True)])
    assert not sent(e)
    e.clock.advance(3600)
    asked = []

    def answer(method, url, body):
        def when(ago):
            return time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(e.clock() - ago))
        if "/published_posts" in url:
            return 200, {"data": [{"id": POST, "created_time": when(7200)}]}
        if "/comments" in url and method == "GET":
            asked.append(urllib.parse.parse_qs(url.partition("?")[2]))
            who = {"id": ANN, "name": "Ann Example"}
            return 200, {"data": [
                {"id": cid, "message": "guide", "created_time": when(1200), "from": who, "is_hidden": hidden}
                for cid, hidden in (("900_5", False), ("900_6", True), ("900_7", False))] + [{"id": "900_9"}]}
        return 200, SENT
    e.net.answer = answer
    e.engine.reconcile()
    e.drain()
    ((_, body),) = sent(e)
    assert body["recipient"] == {"comment_id": "900_7"} and template(body)["text"] == "Ann"
    assert int(asked[0]["since"][0]) == int(e.clock() - e.acc.limits.reconcile_lookback_s)


def test_a_long_payload_starts_its_flow(e):
    parsed = e.channel.parse({"object": "page", "entry": [{"id": PAGE, "messaging": [
        item(e, postback={"mid": "m", "title": "More", "payload": "x" * 999})]}]}, PAGE)
    assert parsed[0].payload == "x" * 999


def test_the_start_waits_for_the_pause_of_the_account(e):
    e.worker._channel_started = False
    e.net.script = [(400, refusal(80006))]
    e.clock.advance(61)
    e.drain()
    tried = len(e.net.calls)
    e.clock.advance(120)
    e.drain()
    assert tried == len(e.net.calls) == 1
    e.clock.advance(e.acc.limits.rate_limit_pause_s)
    e.drain()
    assert len(e.net.calls) == 2


def test_a_code_word_in_a_message(e):
    assert admin.word_add(e.store, make_spec(word="guide"), now=e.clock())
    write(e, "guide")
    path, body = sent(e)[0]
    assert path == f"{PAGE}/messages" and body["recipient"] == {"id": ANN}


def test_quick_replies_cards_and_an_image(e):
    publish(e, graph_spec({
        "first": {"type": "message", "blocks": [{"type": "text", "text": "Which?"}, {"type": "quick_replies", "replies": [
            {"id": "a", "title": "Cards", "next": "cards"}, {"id": "b", "title": "Image", "next": "image"}]}]},
        "cards": {"type": "message", "blocks": [{"type": "cards", "cards": [
            {"title": "One", "subtitle": "First", "buttons": [
                {"id": "u", "type": "url", "title": "Open", "url": "https://example.com/1"}]}]}], "next": "end"},
        "image": {"type": "message", "blocks": [{"type": "text", "text": "Look"},
                                                {"type": "image", "url": "https://example.com/i.png"}], "next": "end"}}))
    write(e, "go")
    message = sent(e)[0][1]["message"]
    assert message["text"] == "Which?" and [r["title"] for r in message["quick_replies"]] == ["Cards", "Image"]
    write(e, "Cards", mid="m_2", quick_reply={"payload": message["quick_replies"][0]["payload"]})
    assert template(sent(e)[1][1])["template_type"] == "generic" and len(sent(e)) == 2
    write(e, "go", mid="m_3")
    replies = sent(e)[2][1]["message"]["quick_replies"]
    write(e, "Image", mid="m_4", quick_reply={"payload": replies[1]["payload"]})
    assert [body["message"] for _, body in sent(e)[3:]] == [
        {"attachment": {"type": "image", "payload": {"url": "https://example.com/i.png"}}}, {"text": "Look"}]


def test_links_in_old_and_new_chats(e):
    publish(e, graph_spec({"first": text_node("From the link")}, trigger="ref_link") | {
        "triggers": [{"id": "t", "type": "ref_link", "match": {"ref": ["summer"]}}]})
    link = {"ref": "summer", "source": "SHORTLINK", "type": "OPEN_THREAD"}
    feed(e, messaging=[item(e, referral=link)])
    assert [body["message"] for _, body in sent(e)] == [{"text": "From the link"}]
    feed(e, messaging=[item(e, who=BOB, postback={
        "mid": "m_g", "title": "Get Started", "payload": "dmtrigger3:get_started", "referral": link})])
    assert sent(e)[1][1]["recipient"] == {"id": BOB} and len(sent(e)) == 2


def test_the_get_started_button_is_answered_by_the_welcome_flow(e):
    publish(e, graph_spec({"first": text_node("Welcome")}) | {"triggers": [{"id": "t", "type": "welcome", "match": {}}]})
    press(e, "dmtrigger3:get_started", title="Get Started")
    assert [body["message"] for _, body in sent(e)] == [{"text": "Welcome"}]


def test_what_does_not_come_from_a_person_starts_nothing(e):
    publish(e, graph_spec({"first": text_node("Hello")}))
    message = {"mid": "m_1", "text": "go"}
    feed(e, messaging=[
        item(e, who=PAGE, to=ANN, message={**message, "is_echo": True, "app_id": 1}),
        item(e, message={**message, "is_echo": True}),
        item(e, who=PAGE, to=PAGE, message=message),
        item(e, to="999", message=message),
        item(e, delivery={"mids": ["m_1"], "watermark": 1}),
        item(e, read={"watermark": 1}),
        item(e, reaction={"mid": "m_1", "action": "react"}),
        item(e, message={"admin_text": "go"}),
        "go"])
    feed(e, page="999", changes=[comment(e, "go")], messaging=[item(e, message=message)])
    feed(e, kind="instagram", messaging=[item(e, message=message)])
    assert not e.net.calls and not e.store.q("SELECT 1 FROM contacts")
    for body in (None, [], {"object": "page"}, {"object": "page", "entry": [1, {"id": PAGE, "changes": 1, "messaging": 1}]}):
        assert e.channel.parse(body, PAGE) == []
    write(e, "go")
    assert len(sent(e)) == 1


def test_signature_and_handshake(e):
    raw = b'{"object":"page"}'
    good = "sha256=" + hmac.new(b"s3cret", raw, hashlib.sha256).hexdigest()
    assert e.channel.verify({"X-Hub-Signature-256": good}, raw)
    for headers, body in (({"X-Hub-Signature-256": good}, raw + b" "), ({}, raw),
                          ({"X-Hub-Signature-256": "sha256=" + "0" * 64}, raw)):
        assert not e.channel.verify(headers, body)
    ask = {"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "42"}
    assert e.channel.handshake(ask) == b"42"
    assert e.channel.handshake({**ask, "hub.verify_token": "no"}) is None


# ---------------------------------------------------------------------------------------------- outcomes
def refusal(code, sub=None):
    return {"error": {"code": code, "error_subcode": sub, "message": "SECRET text of Meta"}}


@pytest.mark.parametrize("status, body, outcome", [
    (200, SENT, "ok"),
    (400, refusal(190), "token"), (400, refusal(102), "token"),
    (400, refusal(4), "rate_limit"), (400, refusal(32), "rate_limit"), (400, refusal(613), "rate_limit"),
    (400, refusal(80001), "rate_limit"), (400, refusal(80006), "rate_limit"), (429, {}, "rate_limit"),
    (400, refusal(10, 1893063), "rate_limit"),
    (500, refusal(1), "unconfirmed"), (400, refusal(1), "unconfirmed"), (400, refusal(2), "unconfirmed"),
    (503, {}, "unconfirmed"), (TimeoutError(), None, "unconfirmed"), (NotSent("x"), None, "retry"),
    (400, refusal(10, 2534022), "permanent"), (400, refusal(10, 2018300), "permanent"),
    (400, refusal(100, 2018001), "permanent"), (400, refusal(200, 1545041), "permanent"),
    (400, refusal(551), "permanent"), (400, refusal(100, 2534001), "permanent"), (400, refusal(100, 2534025), "permanent"),
])
def test_outcomes(e, status, body, outcome):
    step = status if isinstance(status, Exception) else (status, body)
    e.net.script = [step, step, step]
    assert e.channel.dm_text(ANN, "a").outcome == outcome
    assert e.channel.private_reply_button("900_1", "a", "b", "c").outcome == outcome
    assert e.channel.comment_reply("900_1", "a").outcome == outcome


@pytest.mark.parametrize("step", [(500, refusal(2)), (400, refusal(1)), TimeoutError()])
def test_what_may_have_arrived_is_not_sent_again(e, step):
    publish(e, graph_spec({"first": text_node("Hello")}))
    e.net.script = [step]
    write(e, "go")
    e.clock.advance(3600)
    e.drain()
    assert len(sent(e)) == 1
    assert e.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"] == "unconfirmed"


def test_a_rate_limit_waits_and_a_dead_token_stops(e):
    publish(e, graph_spec({"first": text_node("Hello")}))
    e.net.script = [(400, refusal(80006)), (400, refusal(190))]
    write(e, "go")
    e.clock.advance(600)
    e.drain()
    assert len(sent(e)) == 1
    e.clock.advance(600)
    e.drain()
    assert len(sent(e)) == 2 and e.store.get_state("token_blocked")
    write(e, "go", mid="m_2")
    assert len(sent(e)) == 2


# ---------------------------------------------------------------------------------------------- the Page
def test_the_start_subscribes_the_page(e, caplog):
    fields = "messages,messaging_postbacks,messaging_referrals,feed"
    method, url, body = e.started[0]
    assert (method, urllib.parse.unquote(url), body) == (
        "POST", f"{API}/{PAGE}/subscribed_apps?subscribed_fields={fields}", None)
    assert len(e.started) == 1
    e.net.script = [(500, {}), TimeoutError(), NotSent("x"), (400, refusal(4)), (400, refusal(200)), (400, refusal(190))]
    assert [e.channel.start() for _ in range(6)] == [False] * 4 + [True] * 2
    assert e.store.get_state("token_blocked")                  # a dead token stops the whole account, whoever notices it
    assert len([r for r in caplog.records if r.name == "dmtrigger.messenger"]) == 2
    assert "200/None" in caplog.text and "SECRET" not in caplog.text


def test_starters_and_menu(e):
    publish(e, graph_spec({"first": text_node("Prices")}))
    messaging_profile.save(e.store, {
        "starters": [{"question": "How much?", "flow_id": "flow"}],
        "menu": [{"type": "flow", "title": "Prices", "flow_id": "flow"},
                 {"type": "url", "title": "Site", "url": "https://example.com/"}]})
    e.drain()
    (path, starters), (_, menu) = sent(e)
    assert path == f"{PAGE}/messenger_profile" and list(starters) == ["ice_breakers"]
    assert list(menu) == ["get_started", "persistent_menu"]          # Meta refuses a menu without the button
    assert menu["get_started"] == {"payload": "dmtrigger3:get_started"}
    assert messaging_profile.view(e.store)["sync"]["status"] == "applied"
    assert "instagram" not in json.dumps(e.net.calls)
    press(e, menu["persistent_menu"][0]["call_to_actions"][0]["payload"], title="Prices")
    assert sent(e)[-1][1]["message"] == {"text": "Prices"}
    e.net.calls.clear()
    messaging_profile.save(e.store, {"starters": [], "menu": []})
    e.drain()
    assert [(m, body) for m, _, body in e.net.calls] == [
        ("DELETE", {"fields": ["ice_breakers"]}), ("DELETE", {"fields": ["persistent_menu"]})]


def test_reads(e):
    assert e.channel.follows_us(ANN)[0] is None and not e.net.calls
    assert e.channel.token_health().ok
    assert e.net.calls == [("GET", f"{API}/{PAGE}?fields=id", None)]


def test_erasing_a_person(e):
    first = buttons("Hello", {"id": "ok", "type": "postback", "title": "OK", "next": "end"})
    publish(e, graph_spec({"first": first}, trigger="comment_keyword", word="other"))
    feed(e, changes=[comment(e, "other"), comment(e, "other", cid="900_2", who=BOB)])
    write(e, "my secret")
    assert erase_contact(e.store, ANN, now=e.clock())
    bodies = b"".join(bytes(row["body"]) for row in e.store.q("SELECT body FROM inbox"))
    assert ANN.encode() not in bodies and b"my secret" not in bodies and BOB.encode() in bodies
    assert not e.store.q("SELECT 1 FROM comment_claims WHERE igsid=?", (ANN,))
    assert not e.store.q("SELECT 1 FROM contacts WHERE igsid=?", (ANN,))


def test_the_token_stays_in_its_header(e, caplog):
    caplog.set_level("DEBUG")
    publish(e, graph_spec({"first": text_node("Hello")}))
    e.net.script = [(400, refusal(190))]
    write(e, "go")
    assert {h["Authorization"] for h in e.net.headers} == {f"Bearer {TOKEN}"}
    assert TOKEN not in caplog.text + repr(e.channel) + json.dumps(e.net.calls) and "SECRET" not in caplog.text


@pytest.mark.parametrize("settings", [
    {"account_id": "my.page"}, {"options": {"x": 1}}, {"limits": {"follow_gate": True}},
    {"graph_host": "https://graph.instagram.com"}])
def test_settings_that_cannot_work_are_refused(tmp_path, settings):
    with pytest.raises(ValueError):
        channel_env(tmp_path, "messenger", **{"account_id": PAGE, **settings})


def test_a_photo_is_an_event_and_a_sticker_is_not(e):
    def parse(payload):
        item = {"sender": {"id": "55"}, "recipient": {"id": PAGE}, "timestamp": int(e.clock() * 1000),
                "message": {"mid": "m_photo", "attachments": [{"type": "image", "payload": payload}]}}
        return e.channel.parse({"object": "page", "entry": [{"id": PAGE, "messaging": [item]}]}, PAGE)

    (found,) = parse({"url": "https://example.com/1.jpg"})
    assert found.media == ("image",) and found.text == ""
    assert parse({"url": "https://example.com/like.png", "sticker_id": 369239263222822}) == []
