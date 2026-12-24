"""Meta blocks the account, one person floods it, or an outside server is slow: the queue behind them keeps its order."""
from __future__ import annotations

import json
import threading
import time

import pytest

from conftest import comment_env, dm_env, feed, graph_spec, publish, run_row, say, sent
from dmtrigger import alerts, flow_messages, messaging_profile
from dmtrigger.api_events import _failure_reason
from dmtrigger.flow import POLICY_PAUSE_S
from dmtrigger.meta import classify
from dmtrigger.worker import Worker

BLOCK = (400, {"error": {"code": 368, "error_subcode": 1404006, "message": "SECRET"}})
NO_PERMISSION = (403, {"error": {"code": 200}})
HOUR = 3600


def text(value, following="end"):
    return {"type": "message", "blocks": [{"type": "text", "text": value}], "next": following}


def write_all(env, count):
    for i in range(count):
        feed(env, dm_env("go", user=str(700000 + i), mid=f"mid{i}", ts=int(env.clock() * 1000)))


def alert_codes(env):
    return [row[0] for row in env.store.q(
        "SELECT json_extract(meta, '$.code') FROM events WHERE type='owner_alert' ORDER BY id")]


def statuses(env, kind="send_dm"):
    return dict(map(tuple, env.store.q("SELECT status, COUNT(*) FROM jobs WHERE kind=? GROUP BY status", (kind,))))


# ---------------------------------------------------------------------------------------------- the block
def test_classify_tells_a_blocked_account_from_a_person_who_cannot_be_reached():
    def outcome(code, sub=None, *, status=400, post=True):
        return classify(status, {"error": {"code": code, "error_subcode": sub}}, post=post).outcome

    assert outcome(368) == outcome(368, post=False) == outcome(10) == outcome(200) == outcome(299) == "blocked"
    assert outcome(10, post=False) == outcome(200, post=False) == outcome(300) == outcome(100) == "permanent"
    assert outcome(368, status=500) == outcome(200, status=503) == "unconfirmed"
    # the window of one person is over, another app has the conversation, the person is not available
    for code, sub in ((10, 2534022), (10, 2018278), (10, 2018300), (200, 2534037), (200, 1545041), (200, 2018108)):
        assert outcome(code, sub) == "permanent", (code, sub)


@pytest.mark.parametrize("refusal", [BLOCK, NO_PERMISSION])
def test_a_block_stops_the_queue_after_one_call_and_keeps_every_message(env, refusal):
    publish(env, graph_spec({"first": text("hello")}))
    env.meta.next_send = [refusal] * 40
    write_all(env, 40)
    env.run_for(120)
    assert len(sent(env)) == 1
    assert env.store.get_state("pause_all_until") == pytest.approx(env.clock() - 120 + POLICY_PAUSE_S, abs=5)
    assert alert_codes(env) == ["account_blocked"]
    waiting = env.store.q1("SELECT COUNT(DISTINCT contact_id) FROM jobs WHERE status='pending'")[0]
    assert waiting == 40 and env.store.q1("SELECT COUNT(*) FROM jobs WHERE status IN ('failed','expired')")[0] == 0

    env.meta.next_send = []
    env.run_for(HOUR + 60, step=30)
    assert statuses(env) == {"done": 40} and len(sent(env)) == 41
    assert run_row(env)["state"] == "done"


def test_a_blocked_message_expires_when_its_window_closes_before_the_pause_ends(env):
    publish(env, graph_spec({"first": text("hello")}))
    feed(env, dm_env("go", mid="m", ts=int((env.clock() - 24 * HOUR + 600) * 1000)))
    env.meta.next_send = [BLOCK]
    env.drain()
    assert statuses(env) == {"expired": 1} and run_row(env)["error"] == "message_expired"
    env.run_for(2 * HOUR, step=60)
    assert len(sent(env)) == 1


def test_a_block_with_a_server_error_pauses_and_the_message_is_not_repeated(env):
    publish(env, graph_spec({"first": text("hello")}))
    env.meta.next_send = [(500, BLOCK[1])]
    write_all(env, 2)
    env.run_for(60)
    assert len(sent(env)) == 1 and alert_codes(env) == ["account_blocked"]
    env.run_for(2 * HOUR, step=60)
    assert statuses(env) == {"unconfirmed": 1, "done": 1} and len(sent(env)) == 2


def test_a_refusal_that_concerns_one_message_does_not_stop_the_account_every_hour(env):
    publish(env, graph_spec({"first": text("hello")}))
    write_all(env, 3)
    real = env.engine.graph.transport

    def transport(method, url, headers, body):
        if body and json.loads(body).get("recipient", {}).get("id") == "700000":
            env.meta.next_send = [NO_PERMISSION]
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.run_for(6 * HOUR, step=60)
    assert statuses(env) == {"done": 2, "failed": 1} and len(sent(env)) == 4
    assert env.store.get_state("pause_all_until") < env.clock() - 4 * HOUR
    assert alert_codes(env) == ["account_blocked"]
    result = env.store.q1("SELECT result FROM jobs WHERE kind='send_dm' AND status='failed'")["result"]
    assert _failure_reason(result) == "no_permission"


def test_a_block_noticed_outside_the_queue_pauses_too(env):
    refused = classify(*BLOCK)
    assert not env.engine.note_limits(refused)
    assert env.store.get_state("pause_all_until") == env.clock() + POLICY_PAUSE_S
    assert alert_codes(env) == ["account_blocked"]
    assert messaging_profile._failure(refused) == ("rate_limited", True)


def test_a_missing_permission_for_the_menu_does_not_stop_the_messages(env):
    env.engine.note_limits(classify(403, NO_PERMISSION[1], post=True))
    assert not env.store.get_state("pause_all_until") and alert_codes(env) == []


def test_a_comment_reply_refused_by_a_block_is_kept(env):
    publish(env, graph_spec({"first": {**text("hello"), "delivery": "comment_reply"}}, trigger="comment_keyword"))
    env.meta.next_send = [BLOCK]
    feed(env, comment_env("go"))
    env.drain()
    assert statuses(env, "send_comment") == {"pending": 1}
    env.run_for(HOUR + 60, step=30)
    assert statuses(env, "send_comment") == {"done": 1}


# ---------------------------------------------------------------------------------------------- one person
def flood(env, count=40, nodes=20):
    steps = {("first" if i == 1 else f"n{i}"): text(f"part {i}", "end" if i == nodes else f"n{i + 1}")
             for i in range(1, nodes + 1)}
    publish(env, graph_spec(steps))
    for i in range(count):
        feed(env, dm_env("go", user="666", mid=f"a{i}", ts=int(env.clock() * 1000)))
        env.drain(2000)
        env.clock.advance(1)


def to(env, contact):
    return [d for u, d in env.meta.posts() if u.endswith("/messages") and d["recipient"].get("id") == contact]


def test_one_person_cannot_take_the_budget_of_the_others(env):
    flood(env)
    assert len(to(env, "666")) == flow_messages.MAX_PER_HOUR == 40
    assert env.store.q1("SELECT error FROM flow_runs WHERE contact_id='666' AND state='failed' ORDER BY id DESC"
                        )["error"] == "contact_hourly_cap"
    feed(env, dm_env("go", user="777", mid="other", ts=int(env.clock() * 1000)))
    env.drain(2000)
    assert len(to(env, "777")) == 20

    env.clock.advance(HOUR)
    say(env, "go", "later", user="666")
    env.drain(2000)
    assert len(to(env, "666")) == 60


def test_a_picture_and_its_text_count_as_two_messages(env):
    flood(env, count=2, nodes=20)
    env.store.q("UPDATE jobs SET status='cancelled' WHERE id=(SELECT MAX(id) FROM jobs WHERE kind='send_dm')")
    assert len(to(env, "666")) == 40
    publish(env, graph_spec({"first": {"type": "message", "blocks": [
        {"type": "text", "text": "look"}, {"type": "image", "url": "https://example.com/a.png"}], "next": "end"}},
        flow_id="picture", word="show"))
    say(env, "show", "p", user="666")
    assert len(to(env, "666")) == 40 and run_row(env, "picture")["error"] == "contact_hourly_cap"


def test_replies_of_a_human_are_neither_counted_nor_stopped_by_the_cap(env):
    from dmtrigger.inbox import manual_reply

    flood(env, count=3)
    assert len(to(env, "666")) == 40
    thread = env.store.q1("SELECT id FROM threads WHERE contact_id='666'")["id"]
    manual_reply(env.store, thread, "a person writes", request_id="r1", now=env.clock())
    env.drain()
    assert len(to(env, "666")) == 41


# ---------------------------------------------------------------------------------------------- slow servers
class SlowServer:
    def __init__(self):
        self.gate, self.asked = threading.Event(), []

    def request(self, url, method, body, *, read_json=True):
        self.asked.append(url)
        assert self.gate.wait(10)
        return {}


def ask_crm(env):
    publish(env, graph_spec({"first": {"type": "action", "actions": [
        {"type": "http_request", "method": "POST", "url": "https://crm.example/hook", "body": {}}], "next": "told"},
        "told": text("told")}, flow_id="crm", word="crm"))
    publish(env, graph_spec({"first": text("hello")}))
    env.worker._action_http = SlowServer()
    return env.worker._action_http


def until(env, condition):
    end = time.monotonic() + 5
    while not condition() and time.monotonic() < end:
        env.worker.tick()
        time.sleep(0.005)
    assert condition()


def http_jobs(env):
    return [row[0] for row in env.store.q("SELECT status FROM jobs WHERE kind='action_http' ORDER BY id")]


def test_a_slow_server_does_not_hold_up_the_messages(env):
    server = ask_crm(env)
    try:
        say(env, "crm", "c1", user="501")
        say(env, "crm", "c2", user="502")
        started = time.monotonic()
        env.worker.tick()
        assert time.monotonic() - started < 0.5
        assert http_jobs(env) == ["sending", "pending"]              # one request at a time
        say(env, "go", "g", user="503")
        assert len(to(env, "503")) == 1 and http_jobs(env) == ["sending", "pending"]
    finally:
        server.gate.set()
    until(env, lambda: len(to(env, "501")) == len(to(env, "502")) == 1)
    assert http_jobs(env) == ["done", "done"] and len(server.asked) == 2


def test_a_restart_during_the_request_never_repeats_it(env):
    server = ask_crm(env)
    say(env, "crm", "c1", user="501")
    try:
        assert http_jobs(env) == ["sending"]
        after = Worker(env.engine, clock=env.clock)
        after._action_http = server
        after.recover()
        after.tick()
        assert http_jobs(env) == ["unconfirmed"] and run_row(env, "crm")["error"] == "http_unconfirmed"
    finally:
        server.gate.set()
    env.worker._actions.join()
    env.drain()                                                      # a late answer changes nothing
    assert http_jobs(env) == ["unconfirmed"] and len(server.asked) == 1 and to(env, "501") == []


def test_a_normal_stop_waits_for_the_answer(env):
    server = ask_crm(env)
    say(env, "crm", "c1", user="501")
    env.worker.recover = lambda: 0
    env.worker.stop.set()
    server.gate.set()
    env.worker.run()
    assert http_jobs(env) == ["done"]


def test_a_slow_alert_address_does_not_hold_up_the_messages(env):
    publish(env, graph_spec({"first": text("hello")}))
    server = SlowServer()
    env.worker._alert_webhook, env.worker._alert_http = "https://alerts.example/", server
    with env.store.tx() as c:
        alerts.emit(c, "account_blocked", now=env.clock())
        alerts.emit(c, "queue_backlog", now=env.clock())
    try:
        started = time.monotonic()
        env.worker.tick()
        assert time.monotonic() - started < 0.5
        say(env, "go", "g", user="503")
        assert len(to(env, "503")) == 1 and statuses(env, "owner_alert") == {"sending": 1, "pending": 1}
    finally:
        server.gate.set()
    until(env, lambda: statuses(env, "owner_alert") == {"done": 2})


def test_the_alert_about_a_block_says_what_to_look_at(env):
    bodies = []

    class Server:
        def request(self, url, method, body, *, read_json):
            bodies.append(body)

    env.worker._alert_webhook, env.worker._alert_http = "https://alerts.example/", Server()
    with env.store.tx() as c:
        alerts.emit(c, "account_blocked", now=env.clock())
    until(env, lambda: statuses(env, "owner_alert") == {"done": 1})
    assert bodies == [{"account": "test", "code": "account_blocked", "at": env.clock(),
                       "text": alerts.TEXTS["account_blocked"]}]
    assert "Account Status" in bodies[0]["text"]
