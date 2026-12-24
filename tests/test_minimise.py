"""What is not needed is not kept: strangers who comment, runs nobody continues, webhooks of other accounts."""
from __future__ import annotations

import json

import pytest

from dmtrigger.contacts import opted_out, set_consent
from dmtrigger.erasure import erase_contact

from conftest import USER, comment_env, dm_env, env, feed, graph_spec, publish, run_row, say  # noqa: F401

TEXT = {"type": "text", "text": "hello there"}
GREET = {"type": "message", "blocks": [TEXT, {"type": "buttons", "buttons": [
    {"id": "b", "type": "postback", "title": "B", "next": "end"}]}]}
DAY = 86400


def count(env, table, where="1=1"):
    return env.store.q1(f"SELECT COUNT(*) n FROM {table} WHERE {where}")["n"]


# ------------------------------------------------------------------ comments
def test_a_commenter_without_the_word_is_not_stored(env):
    publish(env, graph_spec({"first": GREET}, trigger="comment_keyword", word="guide"))
    feed(env, comment_env("nice video, thanks", cid="c1", user="555000111", username="some.stranger"))
    env.drain()
    assert count(env, "contacts") == count(env, "contact_arrivals") == count(env, "flow_runs") == 0
    assert count(env, "events", "type='contact_created'") == 0
    assert env.meta.posts() == []

    feed(env, comment_env("guide please", cid="c2", user="555000111", username="some.stranger"))
    env.drain()
    row = env.store.q1("SELECT igsid, username FROM contacts")
    assert tuple(row) == ("555000111", "some.stranger")
    assert count(env, "contact_arrivals") == count(env, "events", "type='contact_created'") == 1
    assert run_row(env)["state"] == "waiting" and env.meta.posts()


def test_a_comment_without_the_word_leaves_a_known_person_untouched(env):
    publish(env, graph_spec({"first": GREET}, trigger="comment_keyword", word="guide"))
    say(env, "hello", "m1")
    before = tuple(env.store.q1("SELECT * FROM contacts WHERE igsid=?", (USER,)))
    feed(env, comment_env("nice", username="renamed"))
    env.drain()
    assert tuple(env.store.q1("SELECT * FROM contacts WHERE igsid=?", (USER,))) == before


def test_a_comment_without_the_word_does_not_use_up_the_stop_of_an_erased_person(env):
    publish(env, graph_spec({"first": GREET}, trigger="comment_keyword", word="guide"))
    say(env, "stop", "m1")
    assert erase_contact(env.store, USER, now=env.clock())
    env.clock.advance(60)
    for cid, text in (("c1", "nice"), ("c2", "guide")):
        feed(env, comment_env(text, cid=cid, at=int(env.clock())))
        env.drain()
        assert count(env, "erased_contacts", "opted_out=1") + count(env, "contact_optins", "optin='out'") == 1
        assert count(env, "flow_runs") == 0 and env.meta.posts() == []


# ------------------------------------------------------------------ runs that wait
def test_a_run_nobody_continues_ends_and_loses_its_text(env):
    publish(env, graph_spec({"first": GREET}))
    say(env, "go my secret phone is 5550001", "m-old")
    assert run_row(env)["state"] == "waiting" and "5550001" in run_row(env)["data"]
    env.clock.advance(29 * DAY)
    env.engine.housekeeping()
    assert run_row(env)["state"] == "waiting" and count(env, "run_buttons") == 1

    env.clock.advance(2 * DAY)
    env.engine.housekeeping()
    assert (run_row(env)["state"], run_row(env)["error"]) == ("cancelled", "abandoned")
    assert count(env, "run_buttons") == 0 and "5550001" in run_row(env)["data"]

    env.clock.advance(369 * DAY)
    env.engine.housekeeping()
    assert run_row(env)["state"] == "cancelled" and "5550001" not in run_row(env)["data"]


def test_a_run_abandoned_for_longer_than_the_retention_is_cleaned_at_once(env):
    publish(env, graph_spec({"first": GREET}))
    say(env, "go my secret phone is 5550001", "m-old")
    env.clock.advance(400 * DAY)
    env.engine.housekeeping()
    assert run_row(env)["state"] == "cancelled" and count(env, "run_buttons") == 0
    assert "5550001" not in run_row(env)["data"]


@pytest.mark.parametrize("status, state", [("pending", "waiting"), ("sending", "waiting"), ("done", "cancelled")])
def test_a_run_with_work_of_its_own_ahead_is_not_abandoned(env, status, state):
    question = {"type": "question", "text": "Your name?", "save_to": "contact.first_name", "format": "text",
                "timeout_s": 3600, "next": "end", "else": "end"}
    spec = graph_spec({"first": question})
    publish(env, spec)
    say(env, "go", "m-old")
    assert count(env, "jobs", "status='pending' AND kind='run_step'") == 1          # the timeout
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status=? WHERE status='pending' AND kind='run_step'", (status,))
    env.clock.advance(31 * DAY)                          # for example the server was off
    env.engine.housekeeping()
    assert run_row(env)["state"] == state


# ------------------------------------------------------------------ webhooks
def test_a_webhook_of_another_account_keeps_no_text(env):
    for envelope in (comment_env("private words"), dm_env("private words")):
        envelope["entry"][0]["id"] = "17841400000000001"
        feed(env, envelope)
    env.engine.process_inbox()
    rows = env.store.q("SELECT body, processed_at, error FROM inbox")
    assert [(bytes(row["body"]), row["error"]) for row in rows] == [(b"{}", None)] * 2
    assert all(row["processed_at"] for row in rows)


def test_a_webhook_that_could_not_be_read_or_was_handled_stays(env):
    env.engine.ingest(b"not json")
    feed(env, dm_env("hello"))
    env.engine.process_inbox()
    rows = env.store.q("SELECT body, error FROM inbox ORDER BY id")
    assert bytes(rows[0]["body"]) == b"not json" and rows[0]["error"]
    assert b"hello" in bytes(rows[1]["body"])


# ------------------------------------------------------------------ consent
def test_a_flow_can_still_record_consent(env):
    spec = graph_spec({"first": {"type": "action", "actions": [{"type": "set_optin"}], "next": "end"}})
    publish(env, spec)
    say(env, "go", "m1")
    with env.store.tx() as c:
        assert not opted_out(c, USER)
    assert count(env, "contact_optins", "optin='in'") == 1
    with env.store.tx() as c:                            # the helper the action uses is not the refused path
        set_consent(c, USER, "out", now=env.clock())
        set_consent(c, USER, "in", now=env.clock())
    assert count(env, "contact_optins", "optin='in'") == 1
