"""Links, ads, starters and the menu as ways into a chat: webhook in, exactly one run out."""
import json

import pytest

from conftest import IG, USER, dm_env, feed, graph_spec, make_spec, postback_env, publish, run_row, say, sent
from dmtrigger import admin, flow_defs, messaging_profile
from dmtrigger.contacts import set_consent
from dmtrigger.entrypoints import Referral, parse_referral
from dmtrigger.erasure import erase_contact, forget_older
from dmtrigger.events import DirectText, Postback, ReferralOpen, parse
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.inbox import list_threads, set_pause
from dmtrigger.runtime import simulate

LINK = {"ref": "summer", "source": "SHORTLINK", "type": "OPEN_THREAD"}
AD = {"ref": "promo", "ad_id": "23850000000000", "source": "ADS", "type": "OPEN_THREAD",
      "ads_context_data": {"ad_title": "Sale"}}


def reply(text):
    return {"first": {"type": "message", "blocks": [{"type": "text", "text": text}], "next": "end"}}


def entry_flow(flow_id, trigger, text=None, **match):
    spec = graph_spec(reply(text or flow_id), trigger=trigger, flow_id=flow_id)
    spec["triggers"][0]["match"] = match
    return spec


def ms(env, ago=0):
    return int((env.clock() - ago) * 1000)


def open_env(env, referral, *, ago=0, user=USER):
    envelope = dm_env("x", user=user, ts=ms(env, ago))
    event = envelope["entry"][0]["messaging"][0]
    del event["message"]
    event["referral"] = referral
    return envelope


def text_env(env, text, referral, mid="dm1", **kw):
    envelope = dm_env(text, mid=mid, ts=ms(env), **kw)
    envelope["entry"][0]["messaging"][0]["message"]["referral"] = referral
    return envelope


def tap_env(env, payload, title="What do you sell?", referral=None, mid="tap1", **kw):
    envelope = postback_env(payload, mid=mid, ts=ms(env), **kw)
    postback = envelope["entry"][0]["messaging"][0]["postback"]
    postback["title"] = title
    if referral:
        postback["referral"] = referral
    return envelope


def go(env, envelope):
    feed(env, envelope)
    env.drain()
    assert not env.store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")


def texts(env):
    return [message["text"] for message in sent(env)]


def runs(env):
    return [(r["flow_id"], r["source"]) for r in env.store.q("SELECT flow_id, source FROM flow_runs ORDER BY id")]


def action_at(env):
    row = env.store.q1("SELECT last_user_action_at FROM contacts WHERE igsid=?", (USER,))
    return row and row["last_user_action_at"]


def items(env, starters=(), menu=()):
    """Save the starters and menu items as (title, flow) and return their payloads in that order."""
    messaging_profile.save(env.store, {
        "starters": [{"question": title, "flow_id": flow} for title, flow in starters],
        "menu": [{"type": "flow", "title": title, "flow_id": flow} for title, flow in menu]})
    view = messaging_profile.view(env.store)
    env.drain()
    env.meta.calls.clear()
    return ["dmtrigger3:" + item["id"] for item in view["starters"] + view["menu"]]


# ------------------------------------------------------------------------------------------------ parsing
@pytest.mark.parametrize("raw,expected", [
    (LINK, Referral("ref_link", "summer")),
    ({**LINK, "source": "SHORTLINKS"}, Referral("ref_link", "summer")),
    ({"ref": "a-b_c=1"}, Referral("ref_link", "a-b_c=1")),
    (AD, Referral("ad_click", "promo", "23850000000000")),
    ({**AD, "ad_id": 23850000000000, "ref": "<b>"}, Referral("ad_click", None, "23850000000000")),
    ({"source": "ADS"}, Referral("ad_click")),
    ({"ref": "x" * 2083}, Referral("ref_link", "x" * 2083)),
    ({"ref": "x" * 2084}, None), ({"ref": "два"}, None), ({"ref": "a b"}, None), ({"ref": "a\n"}, None),
    ({"ref": ""}, None), ({"ref": ["a"]}, None), ({"ref": 5}, None), ({"product": {"id": "1"}}, None),
    ("summer", None), (None, None),
])
def test_a_referral_is_taken_only_in_the_documented_form(raw, expected):
    assert parse_referral(raw) == expected


def test_the_three_shapes_of_a_referral(env):
    link = Referral("ref_link", "summer")
    assert parse(open_env(env, LINK), IG) == [ReferralOpen(USER, link, env.clock())]
    assert parse(text_env(env, "hi", LINK), IG) == [DirectText("dm1", USER, "hi", env.clock(), link)]
    assert parse(tap_env(env, "p", "Q", LINK), IG) == [Postback("tap1", USER, "p", env.clock(), "Q", link)]
    assert parse(open_env(env, {"ref": "?"}), IG) == []
    no_text = text_env(env, "", LINK)
    del no_text["entry"][0]["messaging"][0]["message"]["text"]
    assert parse(no_text, IG) == [DirectText("dm1", USER, "", env.clock(), link)]
    assert parse(text_env(env, "mine", LINK, echo=True), IG) == []


# ------------------------------------------------------------------------------------------------ validation
def test_trigger_validation():
    for trigger, match in (("ref_link", {"ref": ["summer"], "cooldown_s": 60}), ("ref_link", {}), ("ad_click", {}),
                           ("ad_click", {"ad_ids": ["123"], "ref": ["promo"]})):
        parse_spec(entry_flow("f", trigger, **match))
    for trigger, match, path in (
            ("ref_link", {"ref": ["a b"]}, "/ref/0"), ("ref_link", {"ref": "summer"}, "/ref"),
            ("ref_link", {"ref": ["a"] * 101}, "/ref"), ("ref_link", {"ad_ids": ["1"]}, "/ad_ids"),
            ("ad_click", {"ad_ids": ["1", 2]}, "/ad_ids/1"), ("ad_click", {"cooldown_s": -1}, "/cooldown_s")):
        with pytest.raises(ValidationError) as exc:
            parse_spec(entry_flow("f", trigger, **match))
        assert [e["path"] for e in exc.value.errors] == ["/triggers/0/match" + path]
    with pytest.raises(ValidationError, match="internal run namespace"):
        parse_spec(entry_flow("f", "postback", payload="dmtrigger3:" + "a" * 32))


# ------------------------------------------------------------------------------------------------ links and ads
def test_a_link_in_an_open_chat_starts_its_flow_once_and_opens_the_window(env):
    publish(env, entry_flow("summer", "ref_link", "Ref {{trigger.ref}}", ref=["summer"]))
    publish(env, entry_flow("other", "ref_link", ref=["winter"]))
    envelope = open_env(env, LINK)
    go(env, envelope)
    envelope["entry"][0]["time"] += 1                  # the same event in another delivery
    go(env, envelope)
    assert texts(env) == ["Ref summer"] and runs(env) == [("summer", "ref_link")]
    assert action_at(env) == env.clock()
    event = env.store.q1("SELECT meta FROM events WHERE type='run_started'")
    assert json.loads(event["meta"])["ref"] == "summer"


def test_an_exact_ref_goes_before_any_link(env):
    publish(env, entry_flow("a-any", "ref_link"))
    publish(env, entry_flow("b-exact", "ref_link", ref=["summer"]))
    go(env, open_env(env, LINK))
    go(env, open_env(env, {**LINK, "ref": "Summer"}, ago=1))      # refs are case-sensitive
    assert texts(env) == ["b-exact", "a-any"]


def test_an_ad_matches_by_id_and_ref(env):
    publish(env, entry_flow("a-any", "ad_click"))
    publish(env, entry_flow("b-ref", "ad_click", ref=["promo"]))
    publish(env, entry_flow("c-both", "ad_click", "{{trigger.ad_id}}", ref=["promo"], ad_ids=["23850000000000"]))
    publish(env, entry_flow("link", "ref_link"))
    go(env, text_env(env, "hi", AD))
    go(env, text_env(env, "hi", {**AD, "ad_id": "7"}, mid="dm2"))
    go(env, text_env(env, "hi", {"source": "ADS", "ad_id": "7"}, mid="dm3"))
    assert texts(env) == ["23850000000000", "b-ref", "a-any"]


def test_an_ad_alone_does_not_open_the_window(env):
    publish(env, entry_flow("ad", "ad_click"))
    go(env, open_env(env, AD))
    assert runs(env) == [] and action_at(env) is None           # nothing could be sent to this person
    say(env, "hello", "dm1")
    at = action_at(env)
    env.clock.advance(60)
    go(env, open_env(env, AD))
    assert runs(env) == [("ad", "ad_click")] and action_at(env) == at


@pytest.mark.parametrize("with_link,expected", [(True, "link"), (False, "word")])
def test_ref_and_text_start_one_run(env, with_link, expected):
    if with_link:
        publish(env, entry_flow("link", "ref_link", ref=["summer"]))
    publish(env, graph_spec(reply("word"), flow_id="word"))
    publish(env, entry_flow("hello", "welcome"))
    publish(env, entry_flow("rest", "default_reply"))
    go(env, text_env(env, "go", LINK))
    assert texts(env) == [expected] and len(runs(env)) == 1


def test_a_link_goes_before_a_legacy_word_and_a_word_still_works_without_a_match(env):
    admin.word_add(env.store, make_spec(), now=env.clock())
    publish(env, entry_flow("link", "ref_link", ref=["summer"]))
    go(env, text_env(env, "гайд", LINK))
    assert texts(env) == ["link"] and not env.store.q("SELECT 1 FROM flows")
    go(env, text_env(env, "гайд", {**LINK, "ref": "else"}, mid="dm2"))
    assert len(env.store.q("SELECT 1 FROM flows")) == 1


def test_an_unmatched_ref_is_visible_to_the_flow_that_starts(env):
    publish(env, graph_spec(reply("word {{trigger.ref}}"), flow_id="word"))
    go(env, text_env(env, "go", LINK))
    say(env, "go", "dm2")
    assert texts(env) == ["word summer", "word "]


def test_a_message_without_text_starts_only_the_link(env):
    publish(env, entry_flow("rest", "default_reply"))
    go(env, text_env(env, "", LINK))
    assert runs(env) == [] and action_at(env) == env.clock()
    publish(env, entry_flow("link", "ref_link"))
    go(env, text_env(env, "", LINK, mid="dm2"))
    assert texts(env) == ["link"]


def test_a_link_takes_the_message_before_an_open_question(env):
    publish(env, graph_spec({"first": {"type": "question", "text": "Email?", "save_to": "contact.email",
                                       "format": "email", "next": "end"}}, word="ask", flow_id="ask"))
    publish(env, entry_flow("link", "ref_link"))
    say(env, "ask", "dm1")
    go(env, text_env(env, "a@example.com", LINK, mid="dm2"))
    assert texts(env) == ["Email?", "link"]
    say(env, "a@example.com", "dm3")
    assert env.store.q1("SELECT email FROM contacts")["email"] == "a@example.com"


def test_the_message_that_came_with_a_link_needs_no_reply(env):
    publish(env, entry_flow("link", "ref_link"))
    go(env, text_env(env, "hi", LINK))
    assert not list_threads(env.store)[0]["needs_reply"]


def test_welcome_does_not_follow_a_link(env):
    publish(env, entry_flow("hello", "welcome"))
    publish(env, entry_flow("link", "ref_link"))
    go(env, open_env(env, LINK))
    say(env, "hi", "dm1")
    assert texts(env) == ["link"]


def test_stop_takeover_lateness_and_the_run_cap(env):
    publish(env, entry_flow("link", "ref_link"))
    go(env, open_env(env, LINK, ago=86400))
    assert not env.store.q("SELECT 1 FROM contacts")
    say(env, "hi", "dm1")
    with env.store.tx() as c:
        set_pause(c, USER, paused=True, until=None, now=env.clock())
    go(env, open_env(env, LINK, ago=1))
    assert runs(env) == []                              # a person has taken over
    with env.store.tx() as c:
        set_pause(c, USER, paused=False, until=None, now=env.clock())
    for n in range(35):
        go(env, open_env(env, LINK, ago=2 + n))
    assert len(runs(env)) == 30
    env.clock.advance(3700)
    at = action_at(env)
    go(env, text_env(env, "STOP", LINK, mid="stop"))
    go(env, open_env(env, LINK))
    assert len(runs(env)) == 30 and env.store.q1("SELECT optin FROM contact_optins")["optin"] == "out"
    assert at < env.clock() == action_at(env)           # by the STOP message; the link after it changes nothing


def test_cooldown(env):
    publish(env, entry_flow("link", "ref_link", cooldown_s=600))
    go(env, open_env(env, LINK))
    env.clock.advance(60)
    go(env, open_env(env, LINK))
    env.clock.advance(600)
    go(env, open_env(env, LINK))
    assert len(runs(env)) == 2


# ------------------------------------------------------------------------------------------------ starters and menu
def test_a_tap_starts_the_flow_of_the_item_once(env):
    publish(env, entry_flow("sell", "external_event", "Bread", name="never"))
    publish(env, entry_flow("rest", "default_reply"))
    starter, menu = items(env, [("What do you sell?", "sell")], [("Shop", "sell")])
    envelope = tap_env(env, starter, "spoofed title")
    go(env, envelope)
    envelope["entry"][0]["time"] += 1
    go(env, envelope)
    assert texts(env) == ["Bread"] and runs(env) == [("sell", "starter")]
    assert action_at(env) == env.clock()
    thread = list_threads(env.store)[0]
    assert not thread["needs_reply"]
    row = env.store.q1("SELECT text, payload FROM messages WHERE direction='in'")
    assert row["text"] == "What do you sell?" and json.loads(row["payload"])["type"] == "press"
    go(env, tap_env(env, menu, "Shop", mid="tap2"))
    assert runs(env)[-1] == ("sell", "menu")


@pytest.mark.parametrize("payload", [
    "dmtrigger3:" + "0" * 32, "dmtrigger3:sell", "dmtrigger3:", "dmtrigger3:" + "0" * 32 + ":sell", "dmtrigger3:' OR 1=1 --"])
def test_a_forged_or_removed_item_is_only_a_typed_text(env, payload):
    publish(env, entry_flow("sell", "external_event", name="never"))
    publish(env, graph_spec(reply("word"), flow_id="word", word="price"))
    items(env, [("Q", "sell")])
    go(env, tap_env(env, payload, "price"))
    assert runs(env) == [("word", "dm")]
    go(env, tap_env(env, payload, "something", mid="tap2"))
    go(env, tap_env(env, payload, "", mid="tap3"))
    assert len(runs(env)) == 1 and list_threads(env.store)[0]["needs_reply"]


@pytest.mark.parametrize("end", ["stop", "delete"])
def test_an_item_of_a_stopped_or_deleted_flow_falls_through(env, end):
    publish(env, entry_flow("sell", "external_event", name="never"))
    publish(env, entry_flow("rest", "default_reply"))
    payload, = items(env, menu=[("Shop", "sell")])
    if end == "delete":
        flow_defs.delete_flow(env.store, "sell", now=env.clock())
    else:
        with env.store.tx() as c:
            c.execute("UPDATE flow_defs SET active_version=NULL WHERE id='sell'")
    assert messaging_profile.view(env.store)["menu"][0]["flow_status"] == {"stop": "stopped", "delete": "missing"}[end]
    go(env, tap_env(env, payload))
    assert runs(env) == [("rest", "dm")]
    assert env.store.q1("SELECT text FROM messages WHERE direction='in'")["text"] == "Shop"


@pytest.mark.parametrize("ref,expected", [("summer", ("link", "ref_link")), ("other", ("sell", "starter"))])
def test_a_link_goes_before_the_starter(env, ref, expected):
    publish(env, entry_flow("sell", "external_event", "ref {{trigger.ref}}", name="never"))
    publish(env, entry_flow("link", "ref_link", ref=["summer"]))
    payload, = items(env, [("What do you sell?", "sell")])
    go(env, tap_env(env, payload, referral={**LINK, "ref": ref}))
    assert runs(env) == [expected] and texts(env) == ["link" if ref == "summer" else "ref other"]


def test_a_tap_never_answers_a_question(env):
    publish(env, graph_spec({"first": {"type": "question", "text": "Name?", "save_to": "contact.first_name",
                                       "format": "text", "next": "end"}}, word="ask", flow_id="ask"))
    say(env, "ask", "dm1")
    go(env, tap_env(env, "dmtrigger3:" + "0" * 32, "Old item"))
    assert run_row(env, "ask")["state"] == "waiting"


def test_taps_respect_stop_and_takeover(env):
    publish(env, entry_flow("sell", "external_event", name="never"))
    payload, = items(env, [("Q", "sell")])
    say(env, "hi", "dm1")
    with env.store.tx() as c:
        set_pause(c, USER, paused=True, until=None, now=env.clock())
    go(env, tap_env(env, payload))
    assert runs(env) == [] and list_threads(env.store)[0]["needs_reply"]        # the operator sees what was asked
    with env.store.tx() as c:
        set_pause(c, USER, paused=False, until=None, now=env.clock())
        set_consent(c, USER, "out", now=env.clock())
    go(env, tap_env(env, payload, mid="tap2"))
    assert runs(env) == [] and sent(env) == []


def test_somebody_elses_postback_with_a_link(env):
    publish(env, entry_flow("other", "postback", payload="GET_STARTED"))
    go(env, tap_env(env, "GET_STARTED", referral=LINK))
    publish(env, entry_flow("link", "ref_link"))
    go(env, tap_env(env, "GET_STARTED", referral=LINK, mid="tap2"))
    assert runs(env) == [("other", "postback"), ("link", "ref_link")]


# ------------------------------------------------------------------------------------------------ personal data
def test_erasure_and_retention_forget_the_ref(env):
    publish(env, entry_flow("link", "ref_link"))
    publish(env, entry_flow("ad", "ad_click"))
    secret, ad = {**LINK, "ref": "SECRETREF"}, {**AD, "ad_id": "987654321012", "ref": "SECRETREF"}

    def everything():
        tables = [r["name"] for r in env.store.q("SELECT name FROM sqlite_master WHERE type='table'")]
        return repr([tuple(bytes(v) if isinstance(v, bytes) else v for v in row)
                     for table in tables for row in env.store.q(f"SELECT * FROM {table}")])

    envelope = open_env(env, secret)
    go(env, envelope)
    go(env, text_env(env, "hi", ad))
    assert "SECRETREF" in everything() and "987654321012" in everything()
    erase_contact(env.store, USER, now=env.clock())
    assert not [word for word in ("SECRETREF", "987654321012", USER) if word in everything()]
    envelope["entry"][0]["time"] += 1
    go(env, envelope)                                   # a late repeat does not bring the person back
    assert not env.store.q("SELECT 1 FROM contacts")

    env.clock.advance(10)
    go(env, open_env(env, secret))
    with env.store.tx() as c:
        c.execute("DELETE FROM inbox")
    env.clock.advance(100)
    forget_older(env.store, env.clock())
    assert "SECRETREF" not in everything()


# ------------------------------------------------------------------------------------------------ simulator
def test_simulator():
    spec = graph_spec({"first": {"type": "condition", "else": "end", "branches": [
        {"when": {"field": "trigger.ref", "op": "eq", "value": "summer"}, "next": "yes"}]},
        "yes": {"type": "message", "when": {"source": "dm"},
                "blocks": [{"type": "text", "text": "{{trigger.ref}}/{{trigger.ad_id}}"}], "next": "end"}},
        trigger="ad_click")
    spec["triggers"][0]["match"] = {}
    for kind in ("ref_link", "ad_click", "starter", "menu", "dm"):
        out = simulate(spec, {"event": {"type": kind, "ref": "summer", "ad_id": "12"}})
        assert [m["text"] for m in out["messages"]] == ["summer/12"], kind
    assert simulate(spec, {"event": {"type": "ref_link"}})["messages"] == []
    for bad in ({"ref": "a b"}, {"ref": 5}, {"ad_id": "x"}):
        with pytest.raises(ValidationError) as exc:
            simulate(spec, {"event": {"type": "ref_link", **bad}})
        assert exc.value.errors[0]["path"] == "/event/" + next(iter(bad))
