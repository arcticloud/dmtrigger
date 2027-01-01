"""messages_per_hour: one ceiling for greetings and DMs, a pause of the messages alone, and the newest greeting first."""
from __future__ import annotations

import dataclasses
import json
import logging

import pytest

from conftest import comment_env, dm_env, feed, graph_spec, make_spec, postback_env, publish, say, sent
from dmtrigger import admin
from dmtrigger.broadcasts import save_broadcast, schedule_broadcast
from dmtrigger.config import Limits
from dmtrigger.contacts import set_consent
from dmtrigger.flow import MESSAGE_KINDS, PRIVATE_KINDS
from dmtrigger.meta import USAGE_KEY, usage_percent, usage_text

REFUSED = (400, {"error": {"code": 4}})
APP = json.dumps({"call_count": 12, "total_cputime": 3, "total_time": 40})
BUSINESS = json.dumps({"17841400000000000": [{"type": "instagram", "call_count": 1, "total_cputime": 1,
                                              "total_time": 1, "estimated_time_to_regain_access": 0}]})


def limits(env, **values):
    lim = dataclasses.replace(env.engine.lim, catchup_after_s=10 ** 6, **values)
    env.engine.lim = env.worker.lim = lim


def add_word(env):
    admin.word_add(env.store, make_spec(), now=env.clock())


def comment(env, n):
    feed(env, comment_env("гайд", cid=f"c{n}", user=f"10{n}", media="m100"))


def greeted(env):
    """The comments that a first message was attempted for, in order."""
    return [body["recipient"]["comment_id"] for url, body in env.meta.posts()
            if url.endswith("/messages") and "comment_id" in body["recipient"]]


def replied(env):
    return [url.split("/")[-2] for url, _ in env.meta.posts() if url.endswith("/replies")]


def state(env, key):
    return env.store.get_state(key, 0) or 0


def set_state(env, key, value):
    with env.store.tx() as c:
        env.store.set_state(c, key, value)


def log_sends(env, count, kind="material"):
    with env.store.tx() as c:
        for _ in range(count):
            c.execute("INSERT INTO sends (at, kind, ok, igsid) VALUES (?, ?, 1, '1')", (env.clock(), kind))


def job_statuses(env, kind):
    return [r["status"] for r in env.store.q("SELECT status FROM jobs WHERE kind=? ORDER BY id", (kind,))]


def with_headers(env, headers):
    send = env.engine.graph.transport

    def transport(*args):
        status, _, raw = send(*args)
        return status, headers, raw

    env.engine.graph.transport = transport


# ---------------------------------------------------------------------------------------------- settings
def test_it_is_off_by_default():
    assert Limits().messages_per_hour == 0
    assert Limits(messages_per_hour=10_000).messages_per_hour == 10_000


@pytest.mark.parametrize("bad", [-1, 10_001, True, False, 1.5, "30", None])
def test_a_wrong_ceiling_is_refused(bad):
    with pytest.raises(ValueError, match="messages_per_hour"):
        Limits(messages_per_hour=bad)


def test_every_private_message_kind_is_a_message():
    assert set(MESSAGE_KINDS) == {"greet_comment", "greet_catchup", "send_private", "send_dm", "material",
                                  "not_subscribed", "greet_dm"}
    assert not {"comment_reply", "send_comment", "check"} & set(MESSAGE_KINDS)


# ---------------------------------------------------------------------------------------------- pauses
def test_when_off_a_refused_greeting_pauses_everything(env):
    add_word(env)
    comment(env, 1)
    env.drain()
    env.meta.next_send = [REFUSED]
    comment(env, 2)
    env.drain()
    env.run_for(600, step=10)
    assert state(env, "pause_all_until") > env.clock()
    assert env.store.get_state("pause_messages_until") is None
    assert replied(env) == [] and greeted(env) == ["c1", "c2"]


def test_a_refused_greeting_pauses_messages_and_public_replies_go_on(env, caplog):
    add_word(env)
    limits(env, messages_per_hour=100)
    comment(env, 1)
    env.drain()                                     # greeted, the public reply waits for its few seconds
    env.meta.next_send = [REFUSED]
    comment(env, 2)
    env.drain()
    assert state(env, "pause_messages_until") > env.clock() and not state(env, "pause_all_until")
    assert "messages paused" in caplog.text and "account paused" not in caplog.text
    env.run_for(20)
    assert replied(env) == ["c1"]
    comment(env, 3)
    env.run_for(600, step=10)
    assert greeted(env) == ["c1", "c2"], "no message during the pause"
    assert job_statuses(env, "greet_comment") == ["done", "pending", "pending"]

    env.run_for(600, step=10)
    assert sorted(greeted(env)) == ["c1", "c2", "c2", "c3"], "the refused one goes once more, the other once"
    assert job_statuses(env, "greet_comment") == ["done", "done", "done"]
    assert sorted(replied(env)) == ["c1", "c2", "c3"]


def test_a_refused_public_reply_still_pauses_everything(env):
    add_word(env)
    limits(env, messages_per_hour=100)
    comment(env, 1)
    env.drain()
    env.meta.next_send = [REFUSED]
    env.run_for(10)
    assert state(env, "pause_all_until") > env.clock() and not state(env, "pause_messages_until")
    comment(env, 2)
    env.drain()
    assert greeted(env) == ["c1"]


def test_a_quota_header_on_a_message_pauses_messages_only(env):
    add_word(env)
    limits(env, messages_per_hour=100)
    with_headers(env, {"X-App-Usage": json.dumps({"call_count": 95})})
    comment(env, 1)
    env.drain()
    assert state(env, "pause_messages_until") > env.clock() and not state(env, "pause_all_until")


# ---------------------------------------------------------------------------------------------- the count
def test_a_full_hour_stops_greetings_and_dms_until_it_has_passed(env):
    add_word(env)
    limits(env, messages_per_hour=6)
    log_sends(env, 6)
    blocked = env.worker.blocked_kinds(env.clock())
    assert set(MESSAGE_KINDS) <= blocked and "comment_reply" not in blocked
    comment(env, 1)
    feed(env, dm_env("гайд"))
    env.run_for(60, step=5)
    assert env.meta.posts() == []
    env.run_for(3600, step=30)
    assert greeted(env) == ["c1"]
    assert job_statuses(env, "greet_dm") == ["done"] and job_statuses(env, "greet_comment") == ["done"]


def test_public_replies_are_not_counted(env):
    limits(env, messages_per_hour=6)
    log_sends(env, 50, "comment_reply")
    log_sends(env, 50, "send_comment")
    assert not set(MESSAGE_KINDS) & env.worker.blocked_kinds(env.clock())


@pytest.mark.parametrize("cap, greetings_stop_at", [(1, 1), (2, 1), (5, 4), (12, 10), (30, 25)])
def test_the_reserve(env, cap, greetings_stop_at):
    limits(env, messages_per_hour=cap)
    log_sends(env, greetings_stop_at - 1)
    assert not set(PRIVATE_KINDS) & env.worker.blocked_kinds(env.clock())
    log_sends(env, 1)
    blocked = env.worker.blocked_kinds(env.clock())
    assert set(PRIVATE_KINDS) <= blocked
    assert ("material" in blocked) is (greetings_stop_at == cap)


def test_inside_the_reserve_the_material_goes_out_and_the_greeting_waits(env):
    add_word(env)
    limits(env, messages_per_hour=3)
    comment(env, 1)
    comment(env, 2)
    env.run_for(10)
    assert sorted(greeted(env)) == ["c1", "c2"]
    url, body = next(p for p in env.meta.posts() if p[1].get("recipient") == {"comment_id": "c1"})
    payload = body["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    comment(env, 3)
    feed(env, postback_env(payload, user="101"))
    env.run_for(30)
    assert job_statuses(env, "material") == ["done"]
    assert "c3" not in greeted(env)
    env.run_for(3700, step=30)
    assert greeted(env).count("c3") == 1


# ---------------------------------------------------------------------------------------------- the order
def queue_two(env):
    add_word(env)
    set_state(env, "pause_messages_until", env.clock() + 60)
    set_state(env, "pause_all_until", env.clock() + 60)           # holds them also with the setting off
    comment(env, 1)
    env.drain()
    env.clock.advance(5)
    comment(env, 2)
    env.drain()
    assert greeted(env) == []
    env.run_for(120)


def test_the_newest_greeting_goes_first(env):
    limits(env, messages_per_hour=100)
    queue_two(env)
    assert greeted(env) == ["c2", "c1"]


def test_when_off_the_oldest_greeting_goes_first(env):
    queue_two(env)
    assert greeted(env) == ["c1", "c2"]


def test_a_greeting_put_back_after_a_block_does_not_jump_ahead(env):
    add_word(env)
    limits(env, messages_per_hour=100)
    set_state(env, "pause_messages_until", env.clock() + 60)
    comment(env, 1)
    env.drain()
    env.clock.advance(5)
    comment(env, 2)
    env.drain()
    set_state(env, "pause_messages_until", 0)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET priority=6 WHERE dedupe_key=(SELECT MAX(dedupe_key) FROM jobs)")
    assert env.worker.next_job()["id"] == env.store.q1("SELECT MIN(id) FROM jobs")[0]


# ---------------------------------------------------------------------------------------------- reconcile
def reconciles(env):
    calls = []
    env.engine.reconcile = lambda: calls.append(1) or 0
    env.worker._last_reconcile = 0.0
    env.worker.tick()
    return bool(calls)


def test_reconcile_runs_when_only_the_count_blocks(env):
    limits(env, messages_per_hour=6, reconcile_every_s=60)
    log_sends(env, 6)
    assert set(PRIVATE_KINDS) <= env.worker.blocked_kinds(env.clock())
    assert reconciles(env)


@pytest.mark.parametrize("key", ["pause_messages_until", "pause_all_until", "pause_private_until"])
def test_reconcile_still_waits_for_a_pause(env, key):
    limits(env, messages_per_hour=6, reconcile_every_s=60)
    set_state(env, key, env.clock() + 600)
    assert not reconciles(env)


@pytest.mark.parametrize("ceiling", [0, 100])
def test_reconcile_still_waits_for_the_cap_of_private_replies(env, ceiling):
    limits(env, messages_per_hour=ceiling, private_replies_per_hour=1, reconcile_every_s=60)
    log_sends(env, 1, "greet_comment")
    assert not reconciles(env)


# ---------------------------------------------------------------------------------------------- what the owner sees
def test_the_status_shows_the_pause(env):
    assert admin.status(env.store, env.clock())["pause_messages_until"] == 0
    set_state(env, "pause_messages_until", env.clock() + 60)
    assert admin.status(env.store, env.clock())["pause_messages_until"] == env.clock() + 60


def test_usage_text_has_numbers_and_no_ids():
    text = usage_text({"X-App-Usage": APP, "x-business-use-case-usage": BUSINESS})
    assert text == "app calls=12 cpu=3 time=40; instagram calls=1 cpu=1 time=1 regain=0"
    assert "1784" not in text
    assert usage_text({"x-APP-usage": APP}) == "app calls=12 cpu=3 time=40"
    odd_type = json.dumps({"1": [{"type": "17841400000000000", "call_count": 2}]})
    assert usage_text({"X-Business-Use-Case-Usage": odd_type}) == "business calls=2"


@pytest.mark.parametrize("headers", [
    {}, None, [], {"x-app-usage": "{"}, {"x-app-usage": "[1]"}, {"x-app-usage": None}, {"x-app-usage": 5},
    {"x-app-usage": "[" * 100_000},
    {"x-app-usage": '{"call_count": "12", "total_time": true, "total_cputime": Infinity}'},
    {"x-app-usage": '{"call_count": NaN, "total_time": ' + "9" * 400 + "}"},
    {"x-business-use-case-usage": "[]"}, {"x-business-use-case-usage": '{"1": 5}'},
    {"x-business-use-case-usage": '{"1": [null, 3, {"type": []}]}'},
])
def test_usage_text_of_broken_headers_is_empty(headers):
    assert usage_text(headers) == ""


@pytest.mark.parametrize("ceiling", [0, 100])
def test_the_usage_is_logged_only_with_the_ceiling(env, caplog, ceiling):
    add_word(env)
    limits(env, messages_per_hour=ceiling)
    with_headers(env, {"X-App-Usage": APP})
    with caplog.at_level(logging.INFO, logger="dmtrigger.flow"):
        comment(env, 1)
        env.drain()
    assert env.engine.graph.usage == "app calls=12 cpu=3 time=40"
    assert ("usage after greet_comment: app calls=12 cpu=3 time=40" in caplog.text) is bool(ceiling)


# ---------------------------------------------------------------------------------------- found by the red team
def test_a_mailing_does_not_take_the_room_kept_for_people_who_press(env):
    add_word(env)
    limits(env, messages_per_hour=6)                      # the reserve is 1: greetings and mailings stop at 5
    comment(env, 1)
    env.run_for(10)
    assert greeted(env) == ["c1"]
    for n in range(10):                                   # their 24 hour windows are open
        feed(env, dm_env("hello", user=f"20{n}", mid=f"m{n}"))
    env.drain()
    with env.store.tx() as c:
        for n in range(10):
            set_consent(c, f"20{n}", "in", now=env.clock())
    draft = save_broadcast(env.store, {"name": "news", "message": {"text": "News"}}, now=env.clock())
    schedule_broadcast(env.store, draft["id"], at=env.clock(), now=env.clock())
    env.run_for(30)
    assert job_statuses(env, "send_dm").count("done") == 4
    body = next(b for _, b in env.meta.posts() if b.get("recipient") == {"comment_id": "c1"})
    payload = body["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, user="101", mid="press"))
    env.run_for(30)
    assert job_statuses(env, "material") == ["done"]


def test_an_expired_greeting_is_closed_while_newer_ones_keep_coming(env):
    add_word(env)
    limits(env, messages_per_hour=2)                      # one greeting an hour
    log_sends(env, 2)
    comment(env, 1)
    env.drain()
    env.clock.advance(8 * 86400)                          # past the 7 days of a private reply
    log_sends(env, 2)
    n = 1
    for _ in range(6):                                    # two comments an hour, more than can be greeted
        for _ in range(2):
            n += 1
            feed(env, comment_env("гайд", cid=f"c{n}", user=f"10{n}", media="m100", at=int(env.clock())))
            env.drain()
        env.clock.advance(3600)
        env.drain()
    assert len(greeted(env)) >= 5 and "c1" not in greeted(env)
    assert job_statuses(env, "greet_comment")[0] == "expired"


def test_a_comment_found_late_does_not_go_before_a_fresh_one(env):
    add_word(env)
    limits(env, messages_per_hour=2)
    log_sends(env, 2)
    now = int(env.clock())
    feed(env, comment_env("гайд", cid="fresh", user="101", media="m100", at=now - 60))
    env.drain()
    feed(env, comment_env("гайд", cid="old", user="102", media="m100", at=now - 5 * 3600))   # found by polling
    env.drain()
    assert greeted(env) == []
    env.clock.advance(3601)
    env.drain()
    assert greeted(env) == ["fresh"]


def test_switching_the_ceiling_off_keeps_a_pause_that_is_running(env):
    add_word(env)
    limits(env, messages_per_hour=100)
    env.meta.next_send = [REFUSED]
    comment(env, 1)
    env.drain()
    until = state(env, "pause_messages_until")
    assert until > env.clock()
    limits(env, messages_per_hour=0)
    comment(env, 2)
    env.drain()
    assert "c2" not in greeted(env)
    env.clock.advance(until - env.clock() + 1)
    env.drain()
    assert "c2" in greeted(env)


# -- what a flow sends after a long pause ------------------------------------------------------------------------------

def chain(env, seconds):
    """A person writes "go", gets a message and, after the pause, another one. Returns when the pause has run out."""
    publish(env, graph_spec({
        "first": {"type": "message", "blocks": [{"type": "text", "text": "the material"}], "next": "wait"},
        "wait": {"type": "delay", "seconds": seconds, "next": "later"},
        "later": {"type": "message", "blocks": [{"type": "text", "text": "the follow-up"}], "next": "end"}}))
    say(env, "go", "m1", user="101")
    assert [message["text"] for message in sent(env)] == ["the material"]


def queued(env, text):
    """Take steps without sending until the message is in the queue; its priority."""
    for _ in range(5):
        row = env.store.q1("SELECT priority FROM jobs WHERE status='pending' AND kind='send_dm' "
                           "AND json_extract(params, '$.text')=?", (text,))
        if row:
            return row["priority"]
        env.worker.tick()
    raise AssertionError("it was not queued")


@pytest.mark.parametrize("seconds, priority", [(10, 0), (899, 0), (900, 5), (7200, 5)])
def test_only_a_long_pause_makes_a_follow_up(env, seconds, priority):
    chain(env, seconds)
    env.clock.advance(seconds)
    assert queued(env, "the follow-up") == priority


def test_a_person_who_wrote_during_the_pause_is_waiting_again(env):
    chain(env, 7200)
    env.clock.advance(7000)
    say(env, "hello", "m2", user="101")
    env.clock.advance(200)
    assert queued(env, "the follow-up") == 0


def test_fresh_answers_go_before_a_follow_up(env):
    add_word(env)
    limits(env, messages_per_hour=28)
    chain(env, 7200)
    env.clock.advance(7200)
    queued(env, "the follow-up")
    comment(env, 7)                              # comes later and is greeted first
    before = len(env.meta.posts())
    env.drain()
    texts = [json.dumps(body, ensure_ascii=False) for url, body in env.meta.posts()[before:] if url.endswith("/messages")]
    assert len(texts) == 2 and "comment_id" in texts[0] and "the follow-up" in texts[1]


def test_a_follow_up_leaves_the_reserve_to_people_who_press(env):
    limits(env, messages_per_hour=6)
    chain(env, 7200)
    env.clock.advance(5000)
    log_sends(env, 5)                            # one message is left in this hour: the reserve
    env.clock.advance(2200)
    queued(env, "the follow-up")
    env.drain()
    assert [message["text"] for message in sent(env)] == ["the material"]
    env.clock.advance(1401)
    env.drain()
    assert [message["text"] for message in sent(env)] == ["the material", "the follow-up"]


def run_state(env):
    row = env.store.q1("SELECT state, error FROM flow_runs ORDER BY id DESC LIMIT 1")
    return row["state"], row["error"]


def test_a_follow_up_that_waited_an_hour_is_dropped_quietly(env):
    limits(env, messages_per_hour=6)
    chain(env, 7200)
    env.clock.advance(7200)
    queued(env, "the follow-up")
    log_sends(env, 5)                            # a busy hour, and the next one is busy too
    env.drain()
    env.clock.advance(3599)
    log_sends(env, 5)
    env.clock.advance(2)                         # only the reserve is left, now as before
    env.drain()
    assert [message["text"] for message in sent(env)] == ["the material"]
    assert run_state(env) == ("cancelled", "follow_up_dropped")
    assert not env.store.q("SELECT 1 FROM events WHERE type='run_failed'")
    env.clock.advance(3700)
    say(env, "hello", "m2", user="101")          # and it does not come back later
    env.drain()
    assert [message["text"] for message in sent(env)] == ["the material"]


# -- what Meta says about its own quota --------------------------------------------------------------------------------

def app_usage(percent):
    return {"X-App-Usage": json.dumps({"call_count": 3, "total_cputime": 1, "total_time": percent})}


def test_usage_percent_is_the_fullest_quota():
    assert usage_percent(usage_text({"X-App-Usage": APP, "X-Business-Use-Case-Usage": BUSINESS})) == 40
    assert usage_percent("") is None


@pytest.mark.parametrize("percent, first_messages, answers", [(69, True, True), (70, False, True), (85, False, False)])
def test_a_full_quota_holds_messages_before_meta_refuses(env, percent, first_messages, answers):
    limits(env, messages_per_hour=28)
    set_state(env, USAGE_KEY, [env.clock(), percent])
    blocked = env.worker.blocked_kinds(env.clock())
    assert (not blocked & set(PRIVATE_KINDS)) is first_messages
    assert ("send_dm" not in blocked) is answers
    assert "comment_reply" not in blocked
    env.clock.advance(301)                       # nobody knows any more: the next message asks Meta again
    assert not env.worker.blocked_kinds(env.clock()) & set(MESSAGE_KINDS)


def test_every_answer_of_meta_brings_the_number(env):
    add_word(env)
    limits(env, messages_per_hour=28)
    with_headers(env, app_usage(72))
    comment(env, 1)
    env.drain()
    assert greeted(env) == ["c1"] and env.store.get_state(USAGE_KEY)[1] == 72
    comment(env, 2)
    env.drain()
    assert greeted(env) == ["c1"]
    env.clock.advance(301)
    env.drain()
    assert greeted(env) == ["c1", "c2"]


def test_without_a_ceiling_the_number_changes_nothing(env):
    set_state(env, USAGE_KEY, [env.clock(), 99])
    assert not env.worker.blocked_kinds(env.clock()) & set(MESSAGE_KINDS)


def test_a_person_who_writes_hands_over_and_the_follow_up_never_leaves(env):
    """The recipe for "whoever writes gets a person": a default reply with pause_automation."""
    spec = graph_spec({"first": {"type": "action", "actions": [{"type": "pause_automation"}], "next": "end"}})
    spec.update(id="handover", triggers=[{"id": "any", "type": "default_reply"}])
    chain(env, 7200)
    publish(env, spec)
    env.clock.advance(3600)
    say(env, "a question of my own", "m2", user="101")
    env.drain()
    for _ in range(30):
        env.clock.advance(3600)
        env.drain()
    assert [message["text"] for message in sent(env)] == ["the material"]
