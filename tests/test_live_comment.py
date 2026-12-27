"""live_comment: the comment rules with a short deadline and no public reply."""
import copy

import pytest

from conftest import IG, comment_env, feed, graph_spec, make_spec, postback_env, publish, run_row, sent
from dmtrigger import admin
from dmtrigger.events import parse, parse_product
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate

NODES = {
    "first": {"type": "message", "blocks": [{"type": "text", "text": "Hi {{contact.username}}"}, {
        "type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "Get", "next": "done"}]}],
        "next": "public"},
    "public": {"type": "message", "delivery": "comment_reply", "when": {"source": "comment"},
               "blocks": [{"type": "text", "text": "Sent!"}]},
    "done": {"type": "message", "blocks": [{"type": "text", "text": "Here"}]}}


def flow(**kw):
    return graph_spec(copy.deepcopy(NODES), trigger="live_comment", first_comment_per_user_per_post=True, **kw)


def live_env(text="go", cid="live1", **kw):
    envelope = comment_env(text, cid=cid, username="maya", **kw)
    change = envelope["entry"][0]["changes"][0]
    change["field"] = "live_comments"
    change["value"]["comment_id"] = change["value"].pop("id")
    return envelope


def test_events():
    assert parse(live_env(), IG)[0].live and not parse(comment_env("go"), IG)[0].live
    event = parse_product(live_env(), IG)[0]
    assert (event["type"], event["id"], event["comment_id"]) == ("live_comment", "comment:live1", "live1")


def test_validator_treats_it_as_a_comment():
    parse_spec(flow(media_ids=["m100"]))
    spec = flow()
    spec["nodes"]["first"]["blocks"].append({"type": "image", "url": "https://e.com/a.png"})
    with pytest.raises(ValidationError, match="first_reply"):
        parse_spec(spec)


def test_private_reply_press_and_no_public_reply(env):
    publish(env, flow())
    feed(env, live_env())
    env.run_for(30)
    url, body = env.meta.posts()[0]
    assert body["recipient"] == {"comment_id": "live1"} and len(env.meta.posts()) == 1
    job = env.store.q1("SELECT created_at, deadline_at FROM jobs WHERE kind='send_private'")
    assert job["deadline_at"] - job["created_at"] == 600
    payload = sent(env)[0]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock() * 1000)))
    env.drain()
    assert sent(env)[-1] == {"text": "Here"} and run_row(env)["state"] == "done"


def test_only_its_own_trigger_and_no_legacy_words(env):
    admin.word_add(env.store, make_spec(), now=env.clock())
    publish(env, graph_spec(copy.deepcopy(NODES), trigger="comment_keyword", flow_id="reels"))
    feed(env, live_env("go"))
    feed(env, live_env("гайд", cid="live2"))
    env.run_for(5)
    assert env.meta.calls == []
    publish(env, flow(flow_id="live", word="now"))
    feed(env, comment_env("now", cid="c9"))
    env.run_for(5)
    assert env.meta.posts() == []


def test_the_same_comment_is_answered_once(env):
    publish(env, flow())
    publish(env, graph_spec(copy.deepcopy(NODES), trigger="comment_keyword", flow_id="reels"))
    feed(env, live_env(cid="x"))
    feed(env, comment_env("go", cid="x"))
    env.run_for(30)
    assert len(sent(env)) == 1 and env.store.q1("SELECT COUNT(*) n FROM flow_runs")["n"] == 1


def test_late_comments_are_dropped_and_blocked_replies_expire(env):
    publish(env, flow())
    feed(env, live_env(at=int(env.clock()) - 601))
    env.drain()
    assert run_row(env) is None
    env.meta.next_send = [(400, {"error": {"code": 613}})]
    feed(env, live_env(cid="live2", at=int(env.clock())))
    env.run_for(40 * 60, step=60)
    assert len(env.meta.posts()) == 1
    assert (run_row(env)["state"], run_row(env)["error"]) == ("failed", "message_expired")


def test_simulator():
    out = simulate(flow(), {"event": {"type": "live_comment"}, "presses": ["b"]})
    assert [(m["node_id"], m["delivery"]) for m in out["messages"]] == [("first", "private_reply"), ("done", "dm")]


@pytest.mark.parametrize("once, answers", [(True, 1), (False, 2)])
def test_a_second_comment_under_the_same_post(env, once, answers):
    publish(env, graph_spec(copy.deepcopy(NODES), trigger="comment_keyword", first_comment_per_user_per_post=once))
    for cid in ("c1", "c2", "c1", "c2"):                         # Meta delivers again, or the check finds them again
        feed(env, comment_env("go", cid=cid))
        env.run_for(30)
    private = [body["recipient"]["comment_id"] for _, body in env.meta.posts() if "recipient" in body]
    assert private == ["c1", "c2"][:answers]
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs WHERE state='failed'")["n"] == 0
