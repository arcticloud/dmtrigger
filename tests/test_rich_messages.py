"""image, quick_replies and cards: validation, simulation, delivery order and presses."""
import copy
import json

import pytest

from conftest import (USER, dm_env, feed, graph_spec, postback_env, publish, quick_reply_env, run_row, say, sent)
from dmtrigger import analytics
from dmtrigger.config import Secrets
from dmtrigger.events import DirectText, Postback, parse, parse_product
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.meta import Graph
from dmtrigger.runtime import RuntimeValidationError, evaluate, simulate

IMAGE = "https://cdn.example/cover.jpg"
TEXT = {"type": "text", "text": "Pick one"}
PIC = {"type": "image", "url": IMAGE}
QUICK = {"type": "quick_replies", "replies": [{"id": "yes", "title": "Yes", "next": "yes"},
                                              {"id": "no", "title": "No", "next": "no"}]}
CARDS = {"type": "cards", "cards": [
    {"title": "Basic for {{contact.username}}", "subtitle": "One call", "image_url": IMAGE,
     "buttons": [{"id": "buy", "type": "postback", "title": "Take it", "next": "yes"},
                 {"id": "see", "type": "url", "title": "See", "url": "https://example.com/basic"}]},
    {"title": "Pro", "buttons": [{"id": "pro", "type": "postback", "title": "Take it", "next": "no"}]}]}


def flow(*blocks, **kw):
    message = {"type": "message", "blocks": list(copy.deepcopy(blocks)), "next": "end"}
    return graph_spec({"first": message, "yes": {"type": "message", "blocks": [{"type": "text", "text": "yes!"}]},
                       "no": {"type": "message", "blocks": [{"type": "text", "text": "no!"}]}}, **kw)


def errors(spec):
    with pytest.raises(ValidationError) as exc:
        parse_spec(spec)
    return {e["path"]: e["message"] for e in exc.value.errors}


# ---------------------------------------------------------------- validator
@pytest.mark.parametrize("blocks", [(TEXT, PIC), (TEXT, QUICK), (TEXT, PIC, QUICK), (TEXT, QUICK, PIC), (CARDS,)])
def test_valid_shapes(blocks):
    parse_spec(flow(*blocks))


BUTTONS = {"type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "B", "next": "yes"}]}


@pytest.mark.parametrize("blocks", [
    (PIC, TEXT), (PIC,), (QUICK,), (TEXT, PIC, PIC), (TEXT, QUICK, BUTTONS), (TEXT, CARDS), (CARDS, CARDS),
    (TEXT, {"type": "video", "url": IMAGE}), (TEXT, {"type": ["image"], "url": IMAGE})])
def test_invalid_combinations(blocks):
    assert "/nodes/first/blocks" in errors(flow(*blocks))


def test_block_rules_point_at_the_field():
    assert "/nodes/first/blocks/1/url" in errors(flow(TEXT, {"type": "image", "url": "http://x.example/a.png"}))
    bad = copy.deepcopy(QUICK)
    bad["replies"][1] = {"id": "yes", "title": "x" * 21, "next": "ghost"}
    found = errors(flow(TEXT, bad))
    assert {"/nodes/first/blocks/1/replies/1/id", "/nodes/first/blocks/1/replies/1/title"} <= found.keys()
    bad["replies"][1] = {"id": "no", "title": "No", "next": "ghost"}
    assert "/nodes/first/blocks/1/replies/1/next" in errors(flow(TEXT, bad))
    many = {"type": "quick_replies", "replies": [{"id": f"r{i}", "title": "x", "next": "yes"} for i in range(14)]}
    assert "/nodes/first/blocks/1/replies" in errors(flow(TEXT, many))


def test_card_rules():
    cards = copy.deepcopy(CARDS)
    cards["cards"][1] = {"title": "t" * 81, "buttons": [{"id": "buy", "type": "postback", "title": "x", "next": "ghost"}]}
    found = errors(flow(cards))
    assert {"/nodes/first/blocks/0/cards/1/title", "/nodes/first/blocks/0/cards/1/buttons/0/id",
            "/nodes/first/blocks/0/cards/1/buttons/0/next"} <= found.keys()
    # Meta refuses an element that has nothing but a title
    assert "/nodes/first/blocks/0/cards/0" in errors(flow({"type": "cards", "cards": [{"title": "alone"}]}))
    assert "/nodes/first/blocks/0/cards" in errors(flow({"type": "cards", "cards": []}))


@pytest.mark.parametrize("blocks", [(TEXT, PIC), (TEXT, QUICK), (CARDS,)])
def test_public_reply_stays_text_only(blocks):
    spec = flow(*blocks)
    spec["nodes"]["first"]["delivery"] = "comment_reply"
    assert errors(spec)["/nodes/first/blocks"] == "public replies accept text only"


def test_presses_break_cycles():
    spec = flow(TEXT, QUICK)
    spec["nodes"]["yes"]["next"] = "first"
    parse_spec(spec)


# ---------------------------------------------------------------- runtime and simulator
@pytest.mark.parametrize("blocks", [(TEXT, PIC), (TEXT, QUICK), (CARDS,)])
def test_runtime_refuses_rich_first_reply(blocks):
    with pytest.raises(RuntimeValidationError) as exc:
        evaluate(flow(*blocks), "first", {"contact": {}, "private_reply_pending": True}, seed=1, step=0, now=0)
    assert exc.value.code == "first_reply"


def test_simulator_shows_blocks_and_follows_presses():
    out = simulate(flow(TEXT, PIC, QUICK), {"presses": ["no"]})
    assert out["state"] == "done"
    assert out["messages"][0]["image"] == IMAGE and out["messages"][0]["buttons"] == []
    assert [r["id"] for r in out["messages"][0]["quick_replies"]] == ["yes", "no"]
    assert out["messages"][1]["text"] == "no!"

    out = simulate(flow(CARDS), {"contact": {"username": "maya"}, "presses": ["buy"]})
    assert out["messages"][0]["cards"][0]["title"] == "Basic for maya"
    assert out["messages"][1]["text"] == "yes!"
    assert simulate(flow(CARDS), {})["state"] == "waiting"


def test_card_title_too_long_after_rendering_fails_the_run():
    context = {"contact": {"username": "u" * 90}}
    with pytest.raises(RuntimeValidationError, match="card_text_limit"):
        evaluate(flow(CARDS), "first", context, seed=1, step=0, now=0)


# ---------------------------------------------------------------- delivery
def payloads(message):
    return {r["title"]: r["payload"] for r in message["quick_replies"]}


def test_quick_reply_press_resumes_once_and_is_not_a_keyword(env):
    publish(env, flow(TEXT, QUICK, word="yes"))
    say(env, "yes", "m1")
    first = sent(env)[0]
    assert first["text"] == "Pick one"
    assert [(r["content_type"], r["title"]) for r in first["quick_replies"]] == [("text", "Yes"), ("text", "No")]
    both = payloads(first)
    env.clock.advance(5)
    # the title of the reply is also the keyword of the flow: the press must not start a second run
    for mid, payload in (("q1", both["Yes"]), ("q1", both["Yes"]), ("q2", both["Yes"]), ("q3", both["No"])):
        feed(env, quick_reply_env(payload, mid=mid, ts=int(env.clock() * 1000) + len(mid)))
        env.drain()
    assert [m["text"] for m in sent(env)] == ["Pick one", "yes!"]
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs")["n"] == 1
    assert run_row(env)["state"] == "done"
    assert env.store.q1("SELECT COUNT(*) n FROM events WHERE type=?", (analytics.BUTTON_CLICKED,))["n"] == 1


def test_quick_reply_events_are_presses():
    envelope = quick_reply_env("custom", title="guide", mid="q9")
    from conftest import IG
    assert parse(envelope, IG) == [Postback("q9", USER, "custom", 1_800_000_000.0, "guide")]
    assert [(e["type"], e["id"], e["payload"]) for e in parse_product(envelope, IG)] == [
        ("postback", "postback:q9", "custom")]
    del envelope["entry"][0]["messaging"][0]["message"]["quick_reply"]["payload"]
    assert isinstance(parse(envelope, IG)[0], DirectText)


def test_cards_payload_and_press(env):
    publish(env, flow(CARDS))
    say(env, "go", "m1")
    template = sent(env)[0]["attachment"]
    assert template["type"] == "template" and template["payload"]["template_type"] == "generic"
    basic, pro = template["payload"]["elements"]
    assert basic["subtitle"] == "One call" and basic["image_url"] == IMAGE
    assert basic["buttons"][1] == {"type": "web_url", "title": "See", "url": "https://example.com/basic"}
    assert set(pro) == {"title", "buttons"}
    feed(env, postback_env(pro["buttons"][0]["payload"], ts=int(env.clock() * 1000)))
    env.drain()
    feed(env, postback_env(basic["buttons"][0]["payload"], mid="pb2", ts=int(env.clock() * 1000)))
    env.drain()
    assert [m.get("text") for m in sent(env)] == [None, "no!"]


def test_image_goes_first_as_its_own_job(env):
    publish(env, flow(TEXT, PIC, QUICK))
    say(env, "go", "m1")
    image, text = sent(env)
    assert image == {"attachment": {"type": "image", "payload": {"url": IMAGE}}}
    assert text["text"] == "Pick one" and len(text["quick_replies"]) == 2
    jobs = env.store.q("SELECT dedupe_key, status FROM jobs WHERE kind='send_dm' ORDER BY id")
    run = run_row(env)["id"]
    assert [tuple(j) for j in jobs] == [(f"run:{run}:image:1", "done"), (f"run:{run}:message:1", "done")]
    assert [r["text"] for r in env.store.q("SELECT text FROM messages WHERE direction='out' ORDER BY id")] == [
        IMAGE, "Pick one"]
    assert env.store.q1("SELECT COUNT(*) n FROM events WHERE type='message_delivered'")["n"] == 1


def test_rate_limited_image_holds_the_text_back(env):
    publish(env, flow(TEXT, PIC))
    env.meta.next_send = [(400, {"error": {"code": 613}})]
    say(env, "go", "m1")
    assert len(sent(env)) == 1                    # only the refused image attempt
    env.run_for(40 * 60, step=60)
    kinds = ["image" if "attachment" in m else m["text"] for m in sent(env)]
    assert kinds == ["image", "image", "Pick one"]


@pytest.mark.parametrize("status,code,booked", [(400, 100, "failed"), (500, 2, "unconfirmed")])
def test_text_is_sent_when_the_image_is_not(env, status, code, booked):
    publish(env, flow(TEXT, PIC))
    env.meta.next_send = [(status, {"error": {"code": code}})]
    say(env, "go", "m1")
    assert [m.get("text") for m in sent(env)] == [None, "Pick one"]
    assert [r["status"] for r in env.store.q("SELECT status FROM messages WHERE direction='out' ORDER BY id")] == [
        booked, "delivered"]
    assert run_row(env)["state"] == "done"


def test_crash_during_the_image_never_resends_it(env):
    publish(env, flow(TEXT, PIC))
    feed(env, dm_env("go", ts=int(env.clock() * 1000)))
    env.engine.process_inbox()
    while env.store.q1("SELECT 1 FROM jobs WHERE kind='send_dm'") is None:
        env.worker.tick()
    env.store._con.execute("UPDATE jobs SET status='sending' WHERE kind='send_dm'")
    env.worker.recover()
    env.drain()
    assert [m.get("text") for m in sent(env)] == ["Pick one"]


def test_stop_between_image_and_text(env):
    publish(env, flow(TEXT, PIC))
    env.meta.next_send = [(400, {"error": {"code": 613}})]
    say(env, "go", "m1")
    say(env, "stop", "m2")
    env.run_for(40 * 60, step=60)
    assert len(sent(env)) == 1
    assert run_row(env)["state"] == "cancelled"


def test_image_key_follows_the_login_host(env):
    from dataclasses import replace
    acc = replace(env.acc, graph_host="https://graph.instagram.com")
    Graph(acc, Secrets("t", "s", "v"), transport=env.meta).dm_image(USER, IMAGE)
    assert sent(env)[-1] == {"attachments": {"type": "image", "payload": {"url": IMAGE}}}
    assert json.dumps(sent(env)[-1])
