"""The Telegram channel through the real engine, queue and worker. No request leaves the machine, all ids are made up."""
import logging
from types import SimpleNamespace

import pytest
from channel_env import channel_env
from conftest import graph_spec, make_spec, publish

from dmtrigger import admin, channels
from dmtrigger.channels.telegram import SHORT, _cut
from dmtrigger.erasure import erase_contact
from dmtrigger.events import DirectText
from dmtrigger.window import NO_WINDOW

BOT, SECRET_PART = "7000001", "made-up_TOKEN"
TOKEN = f"{BOT}:{SECRET_PART}"
ANN = 5550001
SECRET = "made-up-secret-of-the-webhook"
HOOK = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
CARD = {"title": "Tea", "subtitle": "Green", "image_url": "https://cdn.example/tea.jpg"}


@pytest.fixture
def make(tmp_path):
    opened = []

    def build(**kw):
        folder = tmp_path / str(len(opened))
        folder.mkdir()
        e = channel_env(folder, "telegram", **{"account_id": BOT, "token": TOKEN, "app_secret": "", **kw})
        opened.append(e)
        return e
    yield build
    for e in opened:
        e.store.close()


@pytest.fixture
def e(make):
    return make()


def user(who=ANN, **kw):
    return {"id": who, "is_bot": False, "first_name": "Ann", "username": "ann_example", **kw}


def message(e, text="go", number=10, sender=None, chat=None, **kw):
    sender = sender or user()
    return {"update_id": 9000 + number, "message": {
        "message_id": number, "from": sender, "chat": chat or {"id": sender["id"], "type": "private"},
        "date": int(e.clock()), **({} if text is None else {"text": text}), **kw}}


def press(data, press_id="cb1", sender=None, markup=None, **kw):
    sender = sender or user()
    return {"update_id": 1, "callback_query": {
        "id": press_id, "from": sender, "chat_instance": "1", "data": data, "message": {
            "message_id": 11, "date": 0, "chat": {"id": sender["id"], "type": "private"},
            **({"reply_markup": markup} if markup else {}), **kw}}}


def go(e, update):
    e.feed(update)
    e.drain()


def calls(e, *methods):
    """(method, body) of the calls so far; without arguments only the messages."""
    out = []
    for verb, url, body in e.net.calls:
        assert verb == "POST" and url.startswith(f"https://api.telegram.org/bot{TOKEN}/")
        out.append((url.rpartition("/")[2], body))
    return [c for c in out if c[0] in (methods or ("sendMessage", "sendPhoto"))]


def texts(e):
    return [body.get("text") or body.get("caption") for _, body in calls(e)]


def keyboard(body):
    return body["reply_markup"]["inline_keyboard"]


def refuse(e, method, status, **payload):
    """Every call of one method gets this answer, the rest succeed."""
    e.net.answer = lambda verb, url, body: (
        (status, {"ok": False, "error_code": status, "description": "echo of a secret text", **payload})
        if url.endswith("/" + method) else (200, e.channel.DRY))


def text(value, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": value}], **({"next": "end"} | kw)}


def hello(e, value="Hi"):
    publish(e, graph_spec({"first": text(value)}))


def link_flow(*refs):
    spec = graph_spec({"first": text("Ref {{trigger.ref}}")}, flow_id="link")
    spec["triggers"] = [{"id": "t", "type": "ref_link", "match": {"ref": list(refs)}}]
    return spec


# ------------------------------------------------------------------------------------------------ the whole way
def test_a_flow_with_long_payloads(e):
    step = "a_step_with_a_long_name_from_a_person"
    publish(e, graph_spec({
        "start": {"type": "start", "next": step},
        step: {"type": "message", "blocks": [{"type": "text", "text": "Hi {{contact.first_name}}"}, {
            "type": "buttons", "buttons": [{"id": "more", "type": "postback", "title": "More", "next": "second"},
                                           {"id": "site", "type": "url", "title": "Site", "url": "https://example.com/"}]}]},
        "second": text("Here")}))
    go(e, message(e))
    (method, body), = calls(e)
    assert (method, body["chat_id"], body["text"]) == ("sendMessage", ANN, "Hi Ann") and "parse_mode" not in body
    (more,), (site,) = keyboard(body)
    assert site == {"text": "Site", "url": "https://example.com/"}
    assert more["callback_data"].startswith(SHORT) and len(more["callback_data"].encode()) <= 64
    stored = e.store.q1("SELECT payload FROM channel_payloads")["payload"]
    assert len(stored) > 64 and stored.startswith("dmtrigger2:")

    go(e, press(more["callback_data"], markup=body["reply_markup"]))
    assert texts(e) == ["Hi Ann", "Here"]
    assert calls(e, "answerCallbackQuery") == [("answerCallbackQuery", {"callback_query_id": "cb1"})]
    assert e.store.q1("SELECT text FROM messages WHERE text='More'")           # what the person saw on the button
    go(e, press(more["callback_data"], press_id="cb2"))                         # a one-time button
    assert texts(e) == ["Hi Ann", "Here"]


def test_a_code_word_from_the_word_to_the_material(e):
    assert admin.word_add(e.store, make_spec(), now=e.clock())
    go(e, message(e, "\u0433\u0430\u0439\u0434"))
    (_, greeting), = calls(e)
    data = keyboard(greeting)[0][0]["callback_data"]
    assert "ann_example" in greeting["text"] and data.startswith("dmtrigger:")       # it fits, so it is sent as it is
    go(e, press(data))
    assert keyboard(calls(e)[-1][1]) == [[{"text": "\u0417\u0430\u0431\u0440\u0430\u0442\u044c", "url": "https://example.com/gaid"}]]


@pytest.mark.parametrize("member,answer", [
    ({"status": "creator"}, "yes"), ({"status": "administrator"}, "yes"), ({"status": "member"}, "yes"),
    ({"status": "restricted", "is_member": True}, "yes"), ({"status": "restricted", "is_member": False}, "no"),
    ({"status": "left"}, "no"), ({"status": "kicked"}, "no"), (None, "no")])
def test_the_subscription_decides(make, member, answer):
    e = make(options={"subscribe_chat": "@example_channel"})
    if member is None:
        refuse(e, "getChatMember", 400)
    else:
        e.net.answer = lambda verb, url, body: (200, {"ok": True, "result": member} if "getChat" in url else e.channel.DRY)
    publish(e, graph_spec({
        "first": {"type": "condition", "branches": [
            {"when": {"field": "contact.is_follower", "op": "is_true"}, "next": "yes"}], "else": "no"},
        "yes": text("yes"), "no": text("no")}))
    go(e, message(e))
    assert calls(e, "getChatMember") == [("getChatMember", {"chat_id": "@example_channel", "user_id": ANN})]
    assert texts(e) == [answer]
    assert e.channel.follows_us(str(ANN))[0] is (None if member is None else answer == "yes")


def test_a_code_word_with_a_subscription(make):
    e = make(options={"subscribe_chat": -1001234567}, limits={"follow_gate": True})
    status = ["left"]
    e.net.answer = lambda verb, url, body: (
        200, {"ok": True, "result": {"status": status[0]}} if "getChat" in url else e.channel.DRY)
    spec = make_spec()
    admin.word_add(e.store, spec, now=e.clock())

    def later():
        for _ in range(60):
            e.clock.advance(1)
            e.drain()
    go(e, message(e, "\u0433\u0430\u0439\u0434"))
    go(e, press(keyboard(calls(e)[-1][1])[0][0]["callback_data"]))
    later()
    assert texts(e)[-1] == spec["not_subscribed"]
    status[0] = "member"
    go(e, press(keyboard(calls(e)[-1][1])[0][0]["callback_data"], press_id="cb2"))
    later()
    assert texts(e)[-1] == spec["material"]
    assert {body["chat_id"] for _, body in calls(e, "getChatMember")} == {"-1001234567"}


def test_without_the_option_nobody_is_asked(e):
    follows, name, r = e.channel.follows_us(str(ANN))
    assert (follows, name, r.ok, e.net.calls) == (None, None, True, [])


# ------------------------------------------------------------------------------------------------ deep links
def test_a_deep_link_starts_its_flow(e):
    publish(e, link_flow("summer-1"))
    publish(e, graph_spec({"first": text("Welcome")}, word="start", flow_id="plain"))
    go(e, message(e, "/start summer-1"))
    assert texts(e) == ["Ref summer-1"]
    go(e, message(e, "/start", 12, user(ANN + 1)))
    go(e, message(e, "/start winter", 13, user(ANN + 2)))
    assert texts(e)[1:] == ["Welcome", "Welcome"]                               # a link nobody waits for opens the bot


@pytest.mark.parametrize("raw,text_,ref", [
    ("/start a_B-9", "/start", "a_B-9"), ("/start", "/start", None), ("/start a b", "/start", None),
    ("/start <x>", "/start", None), ("/started x", "/started x", None), ("go /start x", "go /start x", None)])
def test_what_counts_as_a_deep_link(e, raw, text_, ref):
    event, = e.channel.parse(message(e, raw), BOT)
    assert (event.text, event.referral and (event.referral.kind, event.referral.ref)) == (text_, ref and ("ref_link", ref))


# ------------------------------------------------------------------------------------------------ answers of Telegram
def test_429_waits_exactly_as_long_as_asked(e):
    hello(e)
    refuse(e, "sendMessage", 429, parameters={"retry_after": 7})
    go(e, message(e))
    e.clock.advance(6.5)
    e.drain()
    assert len(calls(e)) == 1
    e.net.answer = lambda *a: (200, e.channel.DRY)
    e.clock.advance(1)
    e.drain()
    assert len(calls(e)) == 2 and e.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"] == "done"
    assert not e.store.q("SELECT 1 FROM events WHERE type='owner_alert'")


@pytest.mark.parametrize("step,status", [
    ((403, {"ok": False, "error_code": 403}), "failed"), ((400, {"ok": False, "error_code": 400}), "failed"),
    ((502, {"ok": False, "error_code": 502}), "unconfirmed"), ((502, None), "unconfirmed"), ((200, None), "unconfirmed"),
    ((404, None), "unconfirmed"), (TimeoutError(), "unconfirmed")])
def test_a_send_that_failed_or_is_unclear_is_not_repeated(e, step, status):
    hello(e)
    e.net.script = [step]
    go(e, message(e))
    e.clock.advance(3600)
    e.drain()
    assert len(calls(e)) == 1 and e.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"] == status


def test_a_dead_token_stops_everything(e):
    hello(e)
    e.net.script = [(401, {"ok": False, "error_code": 401})]
    go(e, message(e))
    go(e, message(e, number=11, sender=user(ANN + 1)))
    assert len(calls(e)) == 1 and e.store.get_state("token_blocked")


def test_classify(e):
    def outcome(status, payload, sends):
        r = e.channel.classify(status, payload, {}, sends=sends)
        return r.outcome, r.code, r.retry_after
    assert outcome(404, {"ok": False, "error_code": 404}, True) == ("token", 404, 0)
    assert outcome(500, {"ok": False, "error_code": 500}, False) == ("retry", 500, 0)
    assert outcome(502, {}, False) == ("retry", None, 0)
    assert outcome(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 3}}, True) == ("rate_limit", 429, 3)
    assert outcome(429, {}, True) == ("rate_limit", None, 0)
    r = e.channel.classify(400, {"ok": False, "error_code": 400, "description": "private"}, {}, sends=True)
    assert "private" not in repr(r)


# ------------------------------------------------------------------------------------------------ what comes in
def test_only_the_secret_of_the_webhook_opens_it(e, make):
    assert e.channel.verify(HOOK, b"{}")
    for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": ""}, {"X-Telegram-Bot-Api-Secret-Token": SECRET.upper()},
                    {"X-Telegram-Bot-Api-Secret-Token": "\u00e9\udcff"}):
        assert not e.channel.verify(headers, b"{}")
    empty = make(verify_token="").channel
    assert not empty.verify({"X-Telegram-Bot-Api-Secret-Token": ""}, b"{}") and not empty.verify(HOOK, b"{}")
    assert e.channel.handshake({"hub.mode": "subscribe", "hub.verify_token": SECRET, "hub.challenge": "1"}) is None


def test_foreign_shapes_are_ignored(e):
    hello(e)
    group = {"id": -100777, "type": "supergroup"}
    plain = message(e)["message"]
    for update in (message(e, chat=group), message(e, chat={"id": ANN + 1, "type": "private"}),
                   message(e, sender=user(is_bot=True)), message(e, None), message(e, None, new_chat_title="go"),
                   message(e, "  "), message(e, ["go"]), {"edited_message": plain}, {"channel_post": plain},
                   {"message": None}, {"message": {**plain, "from": None}}, {"message": {**plain, "message_id": "10"}},
                   {}, [], None, "go",
                   press("x", sender=user(is_bot=True)), press("x", chat=group), press(""), press(SHORT + "0" * 32),
                   press(SHORT), {"callback_query": {"id": "1", "from": user(), "data": "x"}}):
        assert e.channel.parse(update, BOT) == []
        go(e, update)
    assert calls(e) == [] and not e.store.q("SELECT 1 FROM contacts")
    assert not e.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")


def test_a_message_and_a_caption(e):
    at = float(int(e.clock()))
    assert e.channel.parse(message(e, "hey"), BOT) == [
        DirectText(f"{ANN}:10", str(ANN), "hey", at, username="ann_example", first_name="Ann")]
    assert e.channel.parse(message(e, None, caption="look", photo=[{"file_id": "x"}]), BOT)[0].text == "look"


def test_a_repeated_update_is_answered_once(e):
    hello(e)
    update = message(e)
    go(e, update)
    go(e, update)
    go(e, {**update, "update_id": 1})                    # the same message in another envelope
    assert texts(e) == ["Hi"]


def test_emoji_and_right_to_left_names(e):
    hello(e, "Hi {{contact.first_name}} \U0001f44b")
    names = ("\U0001f98a Fox", "\u05d3\u05e0\u05d4", "Eve\u202e\u200f\n")
    for n, name in enumerate(names):
        go(e, message(e, number=n + 1, sender=user(ANN + n, first_name=name, username=None)))
    assert texts(e) == [f"Hi {name} \U0001f44b" for name in ("\U0001f98a Fox", "\u05d3\u05e0\u05d4", "Eve")]


def test_an_answer_a_week_later(e):
    assert e.engine.dm_window == NO_WINDOW
    publish(e, graph_spec({"first": {"type": "delay", "seconds": 7 * 86400, "next": "late"}, "late": text("Still here")}))
    go(e, message(e))
    e.clock.advance(7 * 86400 + 1)
    e.drain()
    assert texts(e) == ["Still here"]


def test_a_failed_acknowledgement_changes_nothing(e):
    publish(e, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, {
        "type": "quick_replies", "replies": [{"id": "y", "title": "Yes", "next": "second"}]}]}, "second": text("Here")}))
    go(e, message(e))
    refuse(e, "answerCallbackQuery", 400)
    go(e, press(keyboard(calls(e)[0][1])[0][0]["callback_data"]))
    assert texts(e) == ["Hi", "Here"]


def test_erasure_leaves_no_id(e):
    publish(e, link_flow("summer"))
    publish(e, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, {
        "type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "More", "next": "second"}]}]},
        "second": text("Here")}))
    admin.word_add(e.store, make_spec(), now=e.clock())
    for n, words in enumerate(("/start summer", "go", "\u0433\u0430\u0439\u0434", "hello")):
        go(e, message(e, words, n + 1))
    go(e, press(keyboard(calls(e)[1][1])[0][0]["callback_data"]))

    def traces():
        rows = []
        for (table,) in e.store.q("SELECT name FROM sqlite_master WHERE type='table'"):
            for row in e.store.q(f'SELECT * FROM "{table}"'):
                values = [bytes(v).decode() if isinstance(v, bytes) else str(v) for v in tuple(row)]
                rows += [(table, v) for v in values if str(ANN) in v or "ann_example" in v]
        return rows
    assert traces()
    assert erase_contact(e.store, str(ANN), now=e.clock())
    assert traces() == []


# ------------------------------------------------------------------------------------------------ what goes out
def test_payloads_that_look_like_a_short_token(e):
    for payload in ("p" * 64, "p" * 65, "\u0436" * 33, SHORT + "x"):
        assert e.channel.dm_buttons(str(ANN), "Hi", [{"type": "postback", "title": "B", "payload": payload}]).ok
        data = keyboard(calls(e)[-1][1])[0][0]["callback_data"]
        assert len(data.encode()) <= 64 and data.startswith(SHORT) == (payload != "p" * 64)
        assert e.channel.parse(press(data), BOT)[0].payload == payload


def test_an_image_and_cards(e):
    assert e.channel.dm_image(str(ANN), CARD["image_url"]).ok
    buy = {"type": "web_url", "title": "Buy", "url": "https://example.com/tea"}
    ask = {"type": "postback", "title": "Ask", "payload": "ask"}
    assert e.channel.dm_cards(str(ANN), [{**CARD, "buttons": [buy]}]).ok
    assert e.channel.dm_cards(str(ANN), [{**CARD, "buttons": [buy, ask]}, {"title": "C" * 80, "buttons": [ask]}]).ok
    assert e.channel.dm_cards(str(ANN), [{"title": "Plain", "buttons": [ask]}]).ok
    image, one, many, plain = calls(e)
    assert image == ("sendPhoto", {"chat_id": ANN, "photo": CARD["image_url"]})
    assert one == ("sendPhoto", {"chat_id": ANN, "photo": CARD["image_url"], "caption": "Tea\nGreen", "reply_markup": {
        "inline_keyboard": [[{"text": "Buy", "url": buy["url"]}]]}})
    assert many[0] == "sendMessage" and many[1]["text"] == "Tea\nGreen\n\n" + "C" * 80
    assert [row[0]["text"] for row in keyboard(many[1])] == ["Tea: Buy", "Tea: Ask", "C" * 29 + "\u2026: Ask"]
    assert plain[1]["text"] == "Plain" and keyboard(plain[1])[0][0]["text"] == "Ask"


def test_limits_of_a_message(e):
    fox = "\U0001f98a"
    e.channel.dm_text(str(ANN), fox * 4096)
    e.channel.dm_cards(str(ANN), [{**CARD, "subtitle": "s" * 2000}])
    long_text, caption = texts(e)
    assert long_text == fox * 2047 + "\u2026" and len(caption) == 1024
    assert _cut("a" * 4096, 4096) == "a" * 4096


# ------------------------------------------------------------------------------------------------ setup
def test_the_webhook_is_registered_at_start(make, caplog):
    e = make(public_url="https://bot.example.com/tg")
    refuse(e, "setWebhook", 400)
    e.drain()
    e.net.answer = lambda *a: (200, e.channel.DRY)
    e.clock.advance(61)
    e.drain()
    e.clock.advance(600)
    e.drain()
    assert calls(e, "setWebhook") == [("setWebhook", {
        "url": "https://bot.example.com/tg/webhook", "secret_token": SECRET, "allowed_updates": ["message", "callback_query"]})] * 2
    assert "code 400" in caplog.text and "secret text" not in caplog.text
    caplog.clear()
    quiet = make()
    quiet.drain()
    quiet.clock.advance(600)
    quiet.drain()
    assert quiet.net.calls == [] and caplog.text.count("public_url") == 1


@pytest.mark.parametrize("bad", [
    {"token": "7000002:x"}, {"token": BOT}, {"token": f"{BOT}:"}, {"token": f"{BOT}:a/b"}, {"account_id": "shop"},
    {"verify_token": "a b" * 9}, {"verify_token": "a" * 257}, {"verify_token": "short"}, {"verify_token": "a" * 23}, {"options": {"subscribe_chat": "example"}},
    {"options": {"subscribe_chat": "-5"}}, {"options": {"subscribe_chat": True}}, {"options": {"subscribe_chat": ["@example"]}},
    {"options": {"chat": "@example"}}])
def test_wrong_settings_stop_the_start(make, bad):
    with pytest.raises(ValueError) as exc:
        make(**bad)
    assert SECRET_PART not in str(exc.value)
    assert ("verify_token" in str(exc.value)) == ("verify_token" in bad)


def test_token_health(e):
    e.net.answer = lambda *a: (200, {"ok": True, "result": {"id": int(BOT), "is_bot": True}})
    assert e.channel.token_health().ok
    e.net.answer = lambda *a: (200, {"ok": True, "result": {"id": 1, "is_bot": True}})
    assert e.channel.token_health().outcome == "token"
    assert {method for method, _ in calls(e, "getMe", "sendMessage")} == {"getMe"}


def test_the_token_is_never_shown(make, caplog):
    caplog.set_level(logging.DEBUG)
    e = make(public_url="https://bot.example.com/tg", options={"subscribe_chat": "@example_channel"})
    hello(e)
    for step in ((500, None), TimeoutError(), RuntimeError("x"), (401, {"ok": False, "error_code": 401})):
        e.net.script = [step] * 3
        go(e, message(e, number=len(e.net.calls) + 1))
        go(e, press("x", press_id=str(len(e.net.calls))))
        e.clock.advance(61)
    dry = channels.make_channel(SimpleNamespace(**{**vars(e.acc), "dry_run": True}), e.channel._secrets)
    dry.bind(e.store)
    assert dry.start() and dry.dm_text(str(ANN), "Hi").ok
    r = e.channel.dm_text(str(ANN), "Hi")
    shown = caplog.text + repr(e.channel) + str(e.channel) + repr(r) + repr(dry) + repr(e.channel._secrets)
    assert caplog.records and SECRET_PART not in shown


def test_a_paused_account_acknowledges_no_press(e):
    e.net.script = [(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 30}})]
    for n in range(3):
        e.feed(press("x", press_id=f"cb{n}"))
    e.drain()
    assert len(calls(e, "answerCallbackQuery")) == 1
    e.clock.advance(31)
    go(e, press("x", press_id="after"))
    assert len(calls(e, "answerCallbackQuery")) == 2


@pytest.mark.parametrize("description,gone", [
    ("Forbidden: bot was blocked by the user", True), ("Forbidden: user is deactivated", True),
    ("Forbidden: not enough rights", False)])
def test_a_person_who_blocked_the_bot(e, description, gone):
    publish(e, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}))
    e.net.script = [(403, {"ok": False, "error_code": 403, "description": description})]
    go(e, message(e))
    assert (e.store.q1("SELECT bot_stopped_at FROM contacts")[0] is not None) == gone
    e.clock.advance(5)
    go(e, message(e, number=11))
    assert len(calls(e)) == 2 and e.store.q1("SELECT bot_stopped_at FROM contacts")[0] is None


@pytest.mark.parametrize("field,kind", [("photo", "image"), ("voice", "audio"), ("audio", "audio"), ("video", "video"),
                                        ("video_note", "video"), ("document", "file")])
def test_a_file_is_an_event_with_its_kind(e, field, kind):
    value = [{"file_id": "a"}] if field == "photo" else {"file_id": "a"}
    (event,) = e.channel.parse(message(e, text=None, **{field: value}), BOT)
    assert event.text == "" and event.media == (kind,)
    (event,) = e.channel.parse(message(e, text=None, caption="look", **{field: value}), BOT)
    assert event.text == "look" and event.media == (kind,)


def test_a_sticker_and_a_gif_are_no_files(e):
    assert e.channel.parse(message(e, text=None, sticker={"file_id": "a"}), BOT) == []
    assert e.channel.parse(message(e, text=None, animation={"file_id": "a"}, document={"file_id": "a"}), BOT) == []
