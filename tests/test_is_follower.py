"""contact.is_follower: a live read through the job queue, never a stale or a guessed answer."""
import json

import pytest

from conftest import USER, graph_spec, postback_env, feed, publish, run_row, say, sent
from dmtrigger import inbox
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate


def text_node(text, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], **kw}


def flow(op="is_true"):
    return graph_spec({
        "first": {"type": "condition", "branches": [
            {"when": {"field": "contact.is_follower", "op": op}, "next": "yes"}], "else": "no"},
        "yes": text_node("branch"),
        "no": {"type": "message", "blocks": [{"type": "text", "text": "else"}, {"type": "buttons", "buttons": [
            {"id": "again", "type": "postback", "title": "Check again", "next": "first"}]}]}})


def reads(e):
    return [url for method, url, _ in e.meta.calls if method == "GET"]


def label(message):
    return message["text"] if "text" in message else message["attachment"]["payload"]["text"]


def test_predicate_only():
    parse_spec(flow())
    spec = flow()
    spec["nodes"]["yes"]["blocks"][0]["text"] = "{{contact.is_follower}}"
    with pytest.raises(ValidationError, match="unsupported template path"):
        parse_spec(spec)


def test_simulator_takes_the_status_from_the_contact():
    assert simulate(flow(), {"contact": {"is_follower": True}})["messages"][0]["text"] == "branch"
    assert simulate(flow(), {"contact": {"is_follower": False}})["messages"][0]["text"] == "else"
    assert simulate(flow("is_false"), {})["messages"][0]["text"] == "else"


@pytest.mark.parametrize("op,follow,expected", [("is_true", True, "branch"), ("is_true", False, "else"),
                                                ("is_false", False, "branch"), ("is_false", True, "else")])
def test_live_read_decides_the_branch(env, op, follow, expected):
    env.meta.follow = follow
    publish(env, flow(op))
    say(env, "go", "m1")
    assert [label(m) for m in sent(env)] == [expected]
    assert len(reads(env)) == 1 and f"/{USER}?" in reads(env)[0]
    assert "_follower" not in json.loads(run_row(env)["data"])


def test_check_again_reads_again(env):
    env.meta.follow = False
    publish(env, flow())
    say(env, "go", "m1")
    env.meta.follow = True
    env.clock.advance(3)
    payload = sent(env)[0]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock() * 1000)))
    env.drain()
    assert [label(m) for m in sent(env)] == ["else", "branch"] and len(reads(env)) == 2


def answer_reads(env, *replies):
    """Script the GET answers; the last one repeats."""
    replies, original = list(replies), env.meta.__call__

    def transport(method, url, headers, body):
        if method != "GET":
            return original(method, url, headers, body)
        env.meta.calls.append((method, url, None))
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply[0], {}, json.dumps(reply[1]).encode()
    env.engine.graph.transport = transport


@pytest.mark.parametrize("op", ["is_true", "is_false"])
@pytest.mark.parametrize("reply", [(400, {"error": {"code": 100}}), (500, {"error": {"code": 2}}), (200, {}),
                                   ValueError("broken")])
def test_failed_read_is_false_and_never_fails_the_run(env, op, reply):
    answer_reads(env, reply)
    publish(env, flow(op))
    say(env, "go", "m1")
    env.run_for(300, step=10)
    assert (run_row(env)["state"], run_row(env)["current_node"]) == ("waiting", "no")
    assert [label(m) for m in sent(env)] == ["else"]


def test_rejected_token_holds_the_run_until_it_is_replaced(env):
    answer_reads(env, (400, {"error": {"code": 190}}), (200, {"is_user_follow_business": True}))
    publish(env, flow())
    say(env, "go", "m1")
    env.run_for(300, step=10)
    assert sent(env) == [] and run_row(env)["state"] == "running"
    env.engine.graph.token_fp = "replaced"
    env.worker.recover()
    env.drain()
    assert [label(m) for m in sent(env)] == ["branch"] and len(reads(env)) == 2


def test_rate_limited_read_waits_and_is_repeated(env):
    answer_reads(env, (400, {"error": {"code": 613}}), (200, {"is_user_follow_business": True}))
    publish(env, flow())
    say(env, "go", "m1")
    assert sent(env) == []
    env.run_for(40 * 60, step=60)
    assert [label(m) for m in sent(env)] == ["branch"]


def test_crash_during_the_read_repeats_it(env):
    publish(env, flow())
    from conftest import dm_env
    feed(env, dm_env("go", ts=int(env.clock() * 1000)))
    env.engine.process_inbox()
    while env.store.q1("SELECT 1 FROM jobs WHERE kind='read_follower'") is None:
        env.worker.tick()
    env.store._con.execute("UPDATE jobs SET status='sending' WHERE kind='read_follower'")
    env.worker.recover()
    env.drain()
    assert [label(m) for m in sent(env)] == ["branch"]


def test_answer_older_than_a_minute_is_read_again(env):
    publish(env, flow())
    original = env.meta.__call__

    def takeover_during_read(method, url, headers, body):
        if method == "GET" and not reads(env):
            with env.store.tx() as c:
                inbox.set_pause(c, USER, paused=True, until=env.clock() + 3600, now=env.clock())
        return original(method, url, headers, body)
    env.engine.graph.transport = takeover_during_read
    say(env, "go", "m1")
    assert run_row(env)["state"] == "paused" and sent(env) == []
    env.meta.follow = False                                     # unfollowed while a human had the conversation
    env.clock.advance(3601)
    env.drain()
    assert len(reads(env)) == 2 and [label(m) for m in sent(env)] == ["else"]


def test_stop_during_the_read(env):
    answer_reads(env, (400, {"error": {"code": 613}}), (200, {"is_user_follow_business": True}))
    publish(env, flow())
    say(env, "go", "m1")
    say(env, "stop", "m2")
    env.run_for(40 * 60, step=60)
    assert sent(env) == [] and run_row(env)["state"] == "cancelled" and len(reads(env)) == 1
