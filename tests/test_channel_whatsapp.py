"""WhatsApp Cloud API through the real engine. Every id and number is made up."""
import base64
import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin, events
from dmtrigger.channels import refs
from dmtrigger.channels.base import NotSent
from dmtrigger.channels.whatsapp import LONG_ID, _distinct, _fit, _size
from dmtrigger.erasure import erase_contact
from dmtrigger.webhook import make_server

NUMBER, WABA = "106540352242922", "102290129340398"
PHONE, BSUID, TOKEN = "16505550123", "US.13491208655302741918", "EAAwaSecretToken"
WAMID = "wamid." + base64.b64encode(b"\x1c\x18\x0b" + PHONE.encode() + b"\x15\x02\x00\x11").decode()


@pytest.fixture
def start(tmp_path):
    made = []

    def make(options=None, **kw):
        made.append(channel_env(tmp_path, "whatsapp", account_id=NUMBER, token=TOKEN, options=options, **kw))
        return made[-1]

    yield make
    for env in made:
        env.store.close()


@pytest.fixture
def e(start):
    return start()


def hook(e, *messages, phone=PHONE, bsuid=BSUID, name="Ann Lee", nick=None, number=NUMBER, **value):
    """A webhook as Meta sends it; without a phone number wa_id and from are missing."""
    ids = {key: v for key, v in (("wa_id", phone), ("user_id", bsuid)) if v}
    senders = {key: v for key, v in (("from", phone), ("from_user_id", bsuid)) if v}
    profile = {"name": name, **({"username": nick} if nick else {})}
    return {"object": "whatsapp_business_account", "entry": [{"id": WABA, "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "15550783881", "phone_number_id": number},
        **({"contacts": [{"profile": profile, **ids}]} if messages else {}),
        **({"messages": [{**senders, "timestamp": str(int(e.clock())), **m} for m in messages]} if messages else {}),
        **value}}]}]}


def text(body, mid=WAMID, **more):
    return {"id": mid, "type": "text", "text": {"body": body}, **more}


def press(button, title="More", mid="wamid.press", kind="button_reply"):
    return {"id": mid, "type": "interactive", "interactive": {"type": kind, kind: {"id": button, "title": title}}}


def write(e, *messages, **kw):
    e.feed(hook(e, *messages, **kw))
    e.drain()


def bodies(e):
    return [body for method, url, body in e.net.calls if url.endswith("/messages")]


def say(*blocks, **more):
    return {"type": "message", "blocks": list(blocks), "next": "end", **more}


def flow(e, first, **nodes):
    publish(e, graph_spec({"first": first, **nodes}))


def person(e):
    return refs.paired_contact_id(e.store, BSUID, PHONE)


HI = {"type": "text", "text": "Hi {{contact.first_name}}"}
LINK = {"id": "l", "type": "url", "title": "Site", "url": "https://example.com/a"}
MORE = {"id": "b", "type": "postback", "title": "More", "next": "second"}


# ---- conversations ----
def test_the_greeting_of_a_code_word_uses_the_first_name(e):
    """WhatsApp gives a name with every message, a username only sometimes."""
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    write(e, text("\u0433\u0430\u0439\u0434"), name="Ann")
    assert ", Ann!" in bodies(e)[-1]["interactive"]["body"]["text"]


def test_a_code_word_leads_to_the_material(e):
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    write(e, text("\u0433\u0430\u0439\u0434"), nick="ann.lee")
    method, url, body = e.net.calls[-1]
    assert (method, url) == ("POST", f"https://graph.facebook.com/{e.acc.graph_version}/{NUMBER}/messages")
    assert {k: body[k] for k in ("messaging_product", "recipient_type", "to", "type")} == {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": "+" + PHONE, "type": "interactive"}
    assert "ann.lee" in body["interactive"]["body"]["text"]
    (button,) = body["interactive"]["action"]["buttons"]
    write(e, press(button["reply"]["id"], button["reply"]["title"]))
    material = bodies(e)[-1]["interactive"]
    assert material["type"] == "cta_url"
    assert material["action"]["parameters"]["url"] == "https://example.com/gaid"


def test_a_flow_with_buttons_and_a_press(e):
    flow(e, say(HI, {"type": "buttons", "buttons": [MORE]}), second=say({"type": "text", "text": "Here"}))
    write(e, text("go"))
    sent = bodies(e)[-1]["interactive"]
    assert (sent["type"], sent["body"]) == ("button", {"text": "Hi Ann Lee"})
    reply = sent["action"]["buttons"][0]
    assert reply["type"] == "reply" and reply["reply"]["title"] == "More" and _size(reply["reply"]["id"]) <= 256
    write(e, press(reply["reply"]["id"]))
    assert bodies(e)[-1]["text"] == {"body": "Here"}
    write(e, press(reply["reply"]["id"], mid="wamid.again"))
    assert len(bodies(e)) == 2


def test_links_next_to_buttons_go_into_the_text(e):
    flow(e, say(HI, {"type": "buttons", "buttons": [LINK, MORE]}), second=say({"type": "text", "text": "Here"}))
    write(e, text("go"))
    (body,) = bodies(e)
    assert body["interactive"]["body"]["text"] == "Hi Ann Lee\n\nSite: https://example.com/a"
    assert [b["reply"]["title"] for b in body["interactive"]["action"]["buttons"]] == ["More"]


def test_five_quick_replies_become_a_list(e):
    replies = [{"id": f"r{i}", "title": f"Option {i}", "next": "second"} for i in range(5)]
    flow(e, say(HI, {"type": "quick_replies", "replies": replies}), second=say({"type": "text", "text": "Here"}))
    write(e, text("go"))
    sent = bodies(e)[-1]["interactive"]
    (section,) = sent["action"]["sections"]
    assert sent["type"] == "list" and sent["action"]["button"] == "Choose" and "header" not in sent
    assert [row["title"] for row in section["rows"]] == [f"Option {i}" for i in range(5)]
    write(e, press(section["rows"][3]["id"], "Option 3", kind="list_reply"))
    assert bodies(e)[-1]["text"]["body"] == "Here"


def test_nothing_is_sent_after_the_window_closed(e):
    flow(e, {"type": "delay", "seconds": 86400 + 60, "next": "late"}, late=say({"type": "text", "text": "Too late"}))
    write(e, text("go"))
    e.clock.advance(86400 + 120)
    e.drain()
    assert not bodies(e)


def test_repeated_deliveries_are_handled_once(e):
    flow(e, say(HI))
    write(e, text("go"))
    write(e, text("go"))
    e.clock.advance(1)
    write(e, text("go"), statuses=[])          # another body with the same message
    assert len(bodies(e)) == 1


# ---- who writes ----
def test_a_person_with_and_without_a_phone_number_is_one_contact(e):
    flow(e, say(HI))
    write(e, text("go"))
    e.clock.advance(60)
    write(e, text("go", "wamid.2"), phone=None, nick="ann")
    assert len(e.store.q("SELECT 1 FROM contacts")) == 1
    first, second = bodies(e)
    assert first["to"] == "+" + PHONE and "recipient" not in first
    assert second["recipient"] == BSUID and "to" not in second
    write(e, text("hello", "wamid.3"))
    assert refs.address(e.store, person(e)) == PHONE


def test_a_webhook_without_a_bsuid_uses_the_phone_number(e):
    flow(e, say(HI))
    write(e, text("go"), bsuid=None)
    assert [row["igsid"] for row in e.store.q("SELECT igsid FROM contacts")] == [PHONE]
    assert bodies(e)[0]["to"] == "+" + PHONE


def test_the_name_belongs_to_the_sender(e):
    body = hook(e, text("one", "wamid.1"), text("two", "wamid.2"))
    value = body["entry"][0]["changes"][0]["value"]
    value["contacts"].append({"profile": {"name": "Bob"}, "user_id": "DE.777"})
    value["messages"][1].update({"from_user_id": "DE.777"})
    del value["messages"][1]["from"]
    parsed = e.channel.parse(body, NUMBER)
    assert [(m.text, m.first_name) for m in parsed] == [("one", "Ann Lee"), ("two", "Bob")]
    assert parsed[0].igsid != parsed[1].igsid


def test_erasure_leaves_no_trace_of_the_ids(e, tmp_path):
    flow(e, say(HI))
    write(e, text("go"))
    write(e, statuses=[{"id": "wamid.s", "status": "delivered", "recipient_id": PHONE, "recipient_user_id": BSUID}])
    write(e, statuses=[{"id": "wamid.f", "status": "failed", "recipient_id": PHONE, "errors": [{"code": 131026}]}])
    write(e, text("hello", "wamid.2"), phone="4915550001", bsuid="DE.777", name="Bob")
    assert erase_contact(e.store, person_id := e.store.q1(
        "SELECT contact_id FROM channel_contacts WHERE stable_id=?", (BSUID,))["contact_id"], now=e.clock())
    for (table,) in e.store.q("SELECT name FROM sqlite_master WHERE type='table'"):
        content = b"\n".join(bytes(v) if isinstance(v, bytes) else str(v).encode()
                             for row in e.store.q(f'SELECT * FROM "{table}"') for v in tuple(row))
        for trace in (PHONE, BSUID, person_id, WAMID, "Ann Lee"):
            assert trace.encode() not in content, (table, trace)
    assert e.store.q("SELECT 1 FROM channel_contacts WHERE stable_id='DE.777'")


def contacts(e):
    return [row["igsid"] for row in e.store.q("SELECT igsid FROM contacts")]


def test_a_stop_from_the_number_alone_holds_for_the_person(e):
    flow(e, say(HI))
    write(e, text("STOP"), bsuid=None)
    write(e, text("go", "wamid.2"))
    write(e, text("go", "wamid.3"), phone=None)
    write(e, text("go", "wamid.4"), bsuid=None)
    assert contacts(e) == [PHONE] and not bodies(e)


def test_two_contacts_that_turn_out_to_be_one_person(e):
    flow(e, say(HI))
    write(e, text("hello"), phone=None)
    write(e, text("STOP", "wamid.2"), bsuid=None)
    assert len(contacts(e)) == 2
    sent = len(bodies(e))
    write(e, text("go", "wamid.3"))
    assert len(bodies(e)) == sent
    assert erase_contact(e.store, person(e), now=e.clock())
    assert contacts(e) == []


def test_a_number_that_moved_to_somebody_else(e):
    flow(e, say(HI))
    write(e, text("STOP"))
    write(e, text("go", "wamid.2"), bsuid="DE.777")
    assert len(contacts(e)) == 2 and len(bodies(e)) == 1
    write(e, text("go", "wamid.3"), phone=None)
    assert len(bodies(e)) == 1


@pytest.mark.parametrize("first,late", [({}, {}), ({}, {"phone": None}), ({}, {"bsuid": None}), ({"bsuid": None}, {})])
def test_a_late_webhook_does_not_bring_an_erased_person_back(e, first, late):
    flow(e, say(HI))
    write(e, text("go"), **first)
    write(e, text("go", "wamid.2"))
    write(e, statuses=[{"id": "wamid.f", "status": "failed", "recipient_id": PHONE, "errors": [{"code": 131026}]}])
    write(e, text("go", "wamid.3"), phone=None)
    old, sent = hook(e, text("go", "wamid.4"), statuses=[], **late), len(bodies(e))
    e.clock.advance(9)
    assert erase_contact(e.store, contacts(e)[0], now=e.clock())
    e.feed(old)
    e.drain()
    assert contacts(e) == [] and len(bodies(e)) == sent
    for table in ("channel_contacts", "channel_aliases"):
        assert not e.store.q(f"SELECT 1 FROM {table}")
    for row in e.store.q("SELECT body FROM inbox"):
        assert PHONE.encode() not in bytes(row["body"]) and BSUID.encode() not in bytes(row["body"])


def test_an_erasure_keeps_the_messages_of_others_in_the_same_change(e):
    flow(e, say(HI))
    write(e, text("go"))
    body = hook(e, text("go", "wamid.2"), text("go", "wamid.3"))
    value = body["entry"][0]["changes"][0]["value"]
    value["contacts"].append({"profile": {"name": "Bob"}, "wa_id": "4915550001", "user_id": "DE.777"})
    value["messages"][1].update({"from": "4915550001", "from_user_id": "DE.777"})
    e.feed(body)
    e.clock.advance(1)
    assert erase_contact(e.store, person(e), now=e.clock())
    e.drain()
    assert bodies(e)[-1]["to"] == "+4915550001" and bodies(e)[-1]["text"] == {"body": "Hi Bob"}
    assert len(contacts(e)) == 1


def test_an_answer_without_an_id_is_unclear(e):
    e.net.script = [(200, {}), (200, {"messages": [{"id": ""}]}), (400, {"error": {"code": 131064}})]
    assert [e.channel.dm_text(PHONE, "a").outcome for _ in range(3)] == ["unconfirmed", "unconfirmed", "rate_limit"]


def test_a_link_without_a_text_is_sent_as_text(e):
    assert e.channel.dm_buttons(PHONE, " ", [{"title": "Site", "url": "https://example.com/a"}]).ok
    assert bodies(e)[-1]["text"] == {"body": "Site: https://example.com/a"}


# ---- what a webhook means ----
def test_only_messages_to_our_number_count(e):
    flow(e, say(HI))
    write(e, text("go"), number="999")
    foreign = hook(e, text("go", "wamid.2"))
    for change in ({"field": "smb_message_echoes"}, {"value": None}, {"value": {"messages": [text("go")]}}):
        broken = json.loads(json.dumps(foreign))
        broken["entry"][0]["changes"][0].update(change)
        assert e.channel.parse(broken, NUMBER) == []
    for envelope in (None, [], {}, {**foreign, "object": "instagram"}, {**foreign, "entry": [1, {"changes": 5}]}):
        assert e.channel.parse(envelope, NUMBER) == []
    assert not e.net.calls and not e.store.q("SELECT 1 FROM contacts") and not e.store.q("SELECT 1 FROM channel_contacts")


def test_statuses_are_ignored_but_a_failure_leaves_its_code_in_the_log(e, caplog):
    write(e, statuses=[{"id": "wamid.s", "status": "read", "recipient_id": PHONE, "recipient_user_id": BSUID},
                       {"id": "wamid.f", "status": "failed", "recipient_id": PHONE,
                        "errors": [{"code": 131047, "title": "private title"}]}])
    assert "code 131047" in caplog.text and "private title" not in caplog.text and PHONE not in caplog.text
    assert not e.net.calls and not e.store.q("SELECT 1 FROM contacts")


def test_kinds_of_messages(e):
    def parse(message, **kw):
        return e.channel.parse(hook(e, {"id": "wamid.1", **message}, **kw), NUMBER)

    for kind in ("image", "video", "document"):
        (event,) = parse({"type": kind, kind: {"id": "1", "caption": "guide"}})
        assert isinstance(event, events.DirectText) and event.text == "guide" and event.at == e.clock()
        assert event.media == (("file",) if kind == "document" else (kind,))
    # a template button counts as writing its label
    (event,) = parse({"type": "button", "button": {"payload": "x", "text": "Stop"}})
    assert isinstance(event, events.DirectText) and event.text == "Stop"
    for kind, expected in (("image", "image"), ("audio", "audio"), ("voice", "audio"), ("video", "video"),
                           ("document", "file")):
        (event,) = parse({"type": kind, kind: {"id": "1"}})
        assert event.text == "" and event.media == (expected,), kind
    for ignored in ({"type": "sticker", "sticker": {"id": "1"}}, {"type": "image"},
                    {"type": "reaction", "reaction": {"emoji": "!"}}, {"type": "unsupported", "errors": [{"code": 131051}]},
                    {"type": "system", "system": {"type": "user_changed_number", "body": "x"}}, {"type": "text"},
                    {"type": "text", "text": {"body": "  "}}, {"type": ["text"]}, {**text("go"), "group_id": "G1"},
                    {**text("go"), "id": None}, {"type": "interactive", "interactive": {"type": "nfm_reply"}},
                    {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"title": "x"}}}):
        assert parse(ignored) == [], ignored
    assert parse(text("go"), phone=None, bsuid=None) == []
    assert parse(text("go"), phone="abc", bsuid="../x") == []
    assert parse({**text("go"), "timestamp": "soon"})[0].at == 0


def test_an_ad_is_a_referral(e):
    def referral(raw, message=None):
        found = e.channel.parse(hook(e, {**(message or text("hi")), "referral": raw}), NUMBER)
        return found[0].referral if found else None

    ad = {"source_type": "ad", "source_id": "120226305854810726", "source_url": "https://fb.me/x", "ctwa_clid": "c"}
    assert referral(ad).fields() == {"ad_id": "120226305854810726"} and referral(ad).kind == "ad_click"
    assert referral(ad, {"id": "wamid.1", "type": "audio", "audio": {"id": "1"}}).kind == "ad_click"
    assert referral({**ad, "source_id": "1; drop"}).fields() == {}
    assert referral({**ad, "source_type": "post"}) is None and referral("x") is None


def test_the_signature_is_checked(e):
    raw = json.dumps(hook(e, text("go"))).encode()
    good = "sha256=" + hmac.new(b"s3cret", raw, hashlib.sha256).hexdigest()
    server = make_server("127.0.0.1", 0, app_secret=(), verify_token="vt", ingest=e.engine.ingest, wake=lambda: None,
                         channel=e.channel)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/"

    def answer(url=base, **kw):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, **kw), timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, b""

    try:
        for headers in ({}, {"X-Hub-Signature-256": "sha256=" + "0" * 64}, {"X-Hub-Signature-256": good[7:]}):
            assert answer(data=raw, headers=headers)[0] == 401
        assert not e.store.q("SELECT 1 FROM inbox")
        assert answer(data=raw, headers={"X-Hub-Signature-256": good})[0] == 200
        assert answer(base + "?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42") == (200, b"42")
        assert answer(base + "?hub.mode=subscribe&hub.verify_token=no&hub.challenge=42")[0] == 403
    finally:
        server.shutdown()
        server.server_close()


# ---- answers of Meta ----
@pytest.mark.parametrize("status,code,outcome", [
    (400, 130429, "rate_limit"), (400, 80007, "rate_limit"), (400, 80008, "rate_limit"), (400, 131048, "rate_limit"),
    (400, 131056, "rate_limit"), (400, 4, "rate_limit"), (400, 613, "rate_limit"), (429, None, "rate_limit"),
    (401, 190, "token"), (401, 0, "token"), (401, 102, "token"),
    (400, 131047, "permanent"), (400, 131026, "permanent"), (400, 131051, "permanent"), (400, 100, "permanent"),
    (403, 10, "permanent"), (403, 200, "permanent"), (403, 131005, "permanent"), (403, 368, "permanent"),
    (403, 131031, "permanent"), (400, 131042, "permanent"), (400, 131009, "permanent"), (400, 131062, "permanent"),
    (400, 131057, "retry"),
    (400, 1, "unconfirmed"), (400, 2, "unconfirmed"), (400, 131000, "unconfirmed"), (400, 131016, "unconfirmed"),
    (503, None, "unconfirmed"), (500, 130429, "unconfirmed"), (400, None, "unconfirmed"), (400, True, "unconfirmed"),
])
def test_every_class_of_error(e, status, code, outcome):
    error = {} if code is None else {"error": {"code": code, "message": "x"}}
    e.net.script = [(status, error)]
    r = e.channel.dm_text("5", "a")
    assert (r.outcome, r.data) == (outcome, None)
    assert r.retry_after == (6 if code == 131056 else 0)
    if outcome == "unconfirmed":                # nobody gets a repeated read twice
        assert e.channel.classify(status, error, {}, sends=False).outcome == ("rate_limit" if code == 130429 else "retry")


@pytest.mark.parametrize("known,other", [("554899990757", "5548999990757"), ("5548999990757", "554899990757")])
def test_a_brazilian_number_is_tried_in_its_other_spelling(e, known, other):
    """A test number of Meta lists the recipient with the ninth digit, the webhook names the person without it."""
    refused = (400, {"error": {"code": 131030}})
    e.net.script = [refused]
    assert e.channel.dm_text(known, "a").ok
    assert [b["to"] for b in bodies(e)] == ["+" + known, "+" + other]
    e.net.script = [refused, refused]
    assert e.channel.dm_text(known, "a").outcome == "permanent" and len(bodies(e)) == 4


@pytest.mark.parametrize("number,status,code", [
    (PHONE, 400, 131030), ("554899990757", 400, 131026), ("554899990757", 500, 131030)])
def test_no_other_refusal_is_sent_again(e, number, status, code):
    e.net.script = [(status, {"error": {"code": code}})]
    assert not e.channel.dm_text(number, "a").ok and len(bodies(e)) == 1


def test_the_usage_header_pauses(e):
    usage = {"X-Business-Use-Case-Usage": json.dumps({WABA: [{"call_count": 100, "estimated_time_to_regain_access": 3}]})}
    assert e.channel.classify(200, {"messages": []}, usage, sends=True).pause_s == 180


def test_an_unclear_answer_is_not_repeated(e):
    flow(e, say(HI))
    e.net.script = [(503, {})]
    write(e, text("go"))
    e.clock.advance(3600)
    e.drain()
    assert len(bodies(e)) == 1
    assert e.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"] == "unconfirmed"


def test_the_pair_limit_is_a_short_wait(e):
    flow(e, say(HI))
    e.net.script = [NotSent("x"), (400, {"error": {"code": 131056}})]
    write(e, text("go"))
    e.clock.advance(31)
    e.drain()
    assert len(bodies(e)) == 2
    e.clock.advance(7)
    e.drain()
    assert len(bodies(e)) == 3 and not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


def test_a_dead_token_stops_everything(e):
    flow(e, say(HI))
    e.net.script = [(401, {"error": {"code": 190}})]
    write(e, text("go"))
    write(e, text("go", "wamid.2"), bsuid="DE.777", phone=None)
    assert len(bodies(e)) == 1 and e.store.get_state("token_blocked")


# ---- shapes of a message ----
def post(title, payload="p"):
    return {"type": "postback", "title": title, "payload": payload}


def url(title="Site", link="https://example.com/a"):
    return {"type": "web_url", "title": title, "url": link}


def test_shapes_of_buttons(e):
    send = e.channel.dm_buttons

    def last():
        body = bodies(e)[-1]
        return body[body["type"]]

    assert send("5", "Hi", []).ok and last() == {"body": "Hi"}
    assert send("5", "Hi", [url("A very long title of a link")]).ok
    assert last()["action"] == {"name": "cta_url", "parameters": {
        "display_text": "A very long title o\u2026", "url": "https://example.com/a"}}
    assert send("5", "Hi", [url("A"), url("B")]).ok
    assert last() == {"body": "Hi\n\nA: https://example.com/a\nB: https://example.com/a"}
    assert send("5", "x" * 1025, [url()]).ok and last()["body"].endswith("Site: https://example.com/a")
    assert send("5", "Hi", [post(f"T{i}", f"p{i}") for i in range(4)]).ok and last()["type"] == "list"
    calls = len(e.net.calls)
    assert send("5", "x" * 1010, [url(), post("More")]).outcome == "permanent"
    assert send("5", "x" * 4090, [url("A"), url("B")]).outcome == "permanent"
    assert e.channel.dm_quick_replies("5", "Hi", [post(str(i), str(i)) for i in range(11)]).outcome == "permanent"
    assert len(e.net.calls) == calls


def test_a_long_payload_gets_a_short_id_and_comes_back(e):
    for count, limit, kind in ((1, 256, "button_reply"), (4, 200, "list_reply")):
        for payload in ("x" * (limit + 1), LONG_ID + "fake"):
            assert e.channel.dm_quick_replies("5", "Hi", [post(f"T{i}", payload) for i in range(count)]).ok
            action = bodies(e)[-1]["interactive"]["action"]
            short = action["buttons"][0]["reply"]["id"] if count == 1 else action["sections"][0]["rows"][0]["id"]
            assert short.startswith(LONG_ID) and len(short) <= limit and short != payload
            (event,) = e.channel.parse(hook(e, press(short, kind=kind)), NUMBER)
            assert (event.payload, event.title) == (payload, "More")
    assert e.channel.parse(hook(e, press(LONG_ID + "0" * 32)), NUMBER)[0].payload == LONG_ID + "0" * 32


def test_titles_fit_and_differ():
    assert _fit("Short", 20) == "Short" and _fit("a\n b", 20) == "a b"
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    assert _size(_fit(family * 5, 20)) <= 20 and "\u200d\u2026" not in _fit(family * 5, 20)
    long = "The same beginning of a title"
    titles = _distinct([long, long + "!", "Buy", "Buy"], 20)
    assert len(set(titles)) == 4 and all(_size(t) <= 20 for t in titles) and titles[2:] == ["Buy", "Buy 2"]


def test_cards(e):
    def cards(*elements):
        assert e.channel.dm_cards("5", list(elements)).ok
        body = bodies(e)[-1]
        return body["type"], body[body["type"]]

    picture = "https://example.com/p.png"
    kind, body = cards({"title": "Tea", "subtitle": "Green", "image_url": picture, "buttons": [post("Buy")]})
    assert body["header"] == {"type": "image", "image": {"link": picture}} and body["body"]["text"] == "Tea\nGreen"
    assert cards({"title": "Tea", "image_url": picture, "buttons": [url()]})[1]["type"] == "cta_url"
    assert cards({"title": "Tea", "image_url": picture}) == ("image", {"link": picture, "caption": "Tea"})
    assert cards({"title": "Tea", "subtitle": "Green"}) == ("text", {"body": "Tea\nGreen"})
    calls = len(e.net.calls)
    kind, body = cards({"title": "Tea", "image_url": picture, "buttons": [post("Buy", "1"), url()]},
                       {"title": "Coffee", "buttons": [post("Buy", "2"), post("Ask", "3")]})
    assert len(e.net.calls) == calls + 1 and "header" not in body
    assert body["body"]["text"] == "1. Tea\nSite: https://example.com/a\n\n2. Coffee"
    assert [(b["reply"]["id"], b["reply"]["title"]) for b in body["action"]["buttons"]] == [
        ("1", "Buy 1"), ("2", "Buy 2"), ("3", "Ask")]


def test_an_image_is_sent_by_link(e):
    assert e.channel.dm_image("5", "https://example.com/p.png").ok
    assert bodies(e)[-1]["image"] == {"link": "https://example.com/p.png"} and bodies(e)[-1]["to"] == "+5"


# ---- settings, start, reads ----
def test_the_app_subscribes_until_it_worked(start):
    e = start({"waba_id": WABA})
    e.net.script = [NotSent("x"), (503, {}), (200, {"success": True})]
    for _ in range(5):
        e.drain()
        e.clock.advance(61)
    assert [(m, u) for m, u, _ in e.net.calls] == [
        ("POST", f"https://graph.facebook.com/{e.acc.graph_version}/{WABA}/subscribed_apps")] * 3


def test_a_refused_subscription_is_reported_once(start, caplog):
    e = start({"waba_id": WABA})
    e.net.script = [(403, {"error": {"code": 200, "message": "private text"}})]
    for _ in range(3):
        e.drain()
        e.clock.advance(61)
    assert len(e.net.calls) == 1 and caplog.text.count("code 200") == 1 and "private text" not in caplog.text


def test_reading_is_acknowledged_only_when_asked(start, e):
    write(e, text("hello"))
    assert not e.net.calls
    e = start({"mark_read": True}, app_secret="other")
    write(e, text("hello", "wamid.a"), text("there", "wamid.b"), {"id": "wamid.c", "type": "sticker", "sticker": {}})
    write(e, statuses=[{"id": "wamid.s", "status": "read"}])
    write(e, text("hello", "wamid.d"), number="999")
    assert bodies(e) == [{"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.b"}]


def test_a_repeated_press_does_not_hide_a_new_message(start):
    e = start({"mark_read": True}, app_secret="other")
    again = {"id": "wamid.p", "type": "interactive", "interactive": {
        "type": "button_reply", "button_reply": {"id": "dmtrigger:1:g:0a", "title": "More"}}}
    write(e, again)
    write(e, again, text("hello", "wamid.n"))
    assert [body["message_id"] for body in bodies(e)] == ["wamid.p", "wamid.n"]
    write(e, again, again)
    assert len(bodies(e)) == 2


@pytest.mark.parametrize("options", [{"waba": WABA}, {"waba_id": int(WABA)}, {"waba_id": "1/2"}, {"waba_id": ""},
                                     {"mark_read": 1}, {"mark_read": "yes"}])
def test_wrong_settings_are_refused(start, options):
    with pytest.raises(ValueError):
        start(options)


def test_the_account_id_is_a_number(tmp_path):
    with pytest.raises(ValueError):
        channel_env(tmp_path, "whatsapp", account_id="+15550783881")


def test_the_token_stays_in_the_header(e, caplog):
    caplog.set_level("DEBUG")
    flow(e, say(HI))
    write(e, text("go"))
    assert e.channel.token_health().ok
    assert e.net.calls[-1][:2] == ("GET", f"https://graph.facebook.com/{e.acc.graph_version}/{NUMBER}?fields=id")
    assert all(h["Authorization"] == f"Bearer {TOKEN}" for h in e.net.headers)
    assert TOKEN not in caplog.text + repr(e.channel) + json.dumps(e.net.calls)
    assert e.channel.follows_us("5")[0] is None
