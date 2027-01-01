"""The question node: waiting, validation, retries, timeout and everything that may interrupt it."""
import json

import pytest

from conftest import (USER, comment_env, dm_env, feed, graph_spec, make_spec, postback_env, publish, run_row, say, sent)
from dmtrigger import admin, contact_attributes, contacts, inbox
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import RuntimeValidationError, evaluate, parse_answer, simulate

ASK = {"type": "question", "text": "Your email?", "save_to": "contact.email", "format": "email",
       "retry_text": "That is not an email", "next": "thanks", "else": "later"}


def text_node(text, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], **kw}


def flow(flow_id="flow", word="go", **ask):
    question = {k: v for k, v in {**ASK, **ask}.items() if v is not None}
    return graph_spec({"first": question, "thanks": text_node("Saved {{contact.email}}"),
                       "later": text_node("Maybe later")}, flow_id=flow_id, word=word)


def texts(e):
    return [m["text"] for m in sent(e)]


def ask(e, **kw):
    publish(e, flow(**kw))
    say(e, "go", "start")
    e.clock.advance(5)


def email(e):
    with e.store.tx() as c:
        return contacts._load_from_conn(c, USER)["email"]


def pending(e):
    return e.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"]


# ---------------------------------------------------------------- validator
def errors(**ask):
    with pytest.raises(ValidationError) as exc:
        parse_spec(flow(**ask))
    return [e["path"] for e in exc.value.errors]


@pytest.mark.parametrize("change,path", [
    ({"text": " "}, "text"), ({"text": "ы" * 501}, "text"), ({"retry_text": ""}, "retry_text"),
    ({"text": "{{contact.phone}}"}, "text"), ({"save_to": "contact.username"}, "save_to"),
    ({"save_to": "field."}, "save_to"), ({"save_to": ["contact.email"]}, "save_to"), ({"format": "date"}, "format"),
    ({"max_retries": 6}, "max_retries"), ({"max_retries": True}, "max_retries"), ({"timeout_s": 59}, "timeout_s"),
    ({"timeout_s": 86_401}, "timeout_s"), ({"next": "ghost"}, "next"), ({"else": "ghost"}, "else")])
def test_validator_points_at_the_field(change, path):
    assert f"/nodes/first/{path}" in errors(**change)


def test_validator_accepts_defaults_loops_and_requires_next():
    parse_spec(flow(retry_text=None, **{"else": None}))
    parse_spec(flow(**{"else": "first"}))
    assert "/nodes/first/next" in errors(next=None)


def test_question_cannot_answer_a_comment():
    spec = flow()
    spec["triggers"][0]["type"] = "comment_keyword"
    with pytest.raises(ValidationError, match="first_reply"):
        parse_spec(spec)
    with pytest.raises(RuntimeValidationError, match="first_reply"):
        evaluate(spec, "first", {"contact": {}, "private_reply_pending": True}, seed=1, step=0, now=0)


@pytest.mark.parametrize("fmt,text,value", [
    ("email", " me@mail.example ", "me@mail.example"), ("email", "me at mail", None), ("email", "a@b@c.example", None),
    ("email", "x@y", None), ("phone", "+1 (555) 123-45-67", "+15551234567"), ("phone", "12345", None),
    ("phone", "call me", None), ("number", "42", 42), ("number", "1 500,5", 1500.5), ("number", "1,500", 1500),
    ("number", "0,125", 0.125), ("number", "-3", -3), ("number", "nan", None), ("number", "1e5", None),
    ("number", "9" * 16, None), ("text", "  Maya ", "Maya"), ("text", "  ", None)])
def test_answer_formats(fmt, text, value):
    got = parse_answer(fmt, text)
    assert got == value and type(got) is type(value)


# ---------------------------------------------------------------- simulator
def test_simulator_answers_retries_and_timeout():
    good = simulate(flow(), {"answers": ["nope", "me@mail.example"]})
    assert [m["text"] for m in good["messages"]] == ["Your email?", "That is not an email", "Saved me@mail.example"]
    assert good["state"] == "done"
    bad = simulate(flow(max_retries=1), {"answers": ["a", "b"]})
    assert [m["text"] for m in bad["messages"]] == ["Your email?", "That is not an email", "Maybe later"]
    silent = simulate(flow(timeout_s=60), {"answers": [None], "now": 10})
    assert silent["messages"][-1] == {"node_id": "later", "at": 70, "delivery": "dm", "text": "Maybe later",
                                      "buttons": []}
    waiting = simulate(flow(), {})
    assert waiting["state"] == "waiting" and waiting["trace"][-1]["state"] == "waiting"
    ended = simulate(flow(max_retries=0, **{"else": None}), {"answers": ["x"]})
    assert ended["state"] == "done" and len(ended["messages"]) == 1
    with pytest.raises(ValidationError):
        simulate(flow(), {"answers": [1]})


# ---------------------------------------------------------------- live
def test_answer_is_saved_recorded_and_consumed(env):
    publish(env, flow("other", word="me@mail.example"))        # would start on the very same DM
    ask(env)
    assert texts(env) == ["Your email?"] and run_row(env)["state"] == "waiting"
    say(env, "me@mail.example", "a1")
    assert texts(env) == ["Your email?", "Saved me@mail.example"]
    assert email(env) == "me@mail.example"
    assert run_row(env)["state"] == "done" and run_row(env, "other") is None
    row = env.store.q1("SELECT text, payload FROM messages WHERE external_id='dm:a1'")
    assert row["text"] == "me@mail.example" and json.loads(row["payload"]) == {"run_id": run_row(env)["id"]}
    assert pending(env) == 0                                   # the timeout went away with the answer


def test_answer_does_not_start_a_legacy_word(env):
    ask(env, format="text", save_to="contact.first_name")
    admin.word_add(env.store, make_spec(word="гайд"), now=env.clock())
    say(env, "гайд", "a1")
    assert env.store.q1("SELECT 1 FROM flows") is None
    assert texts(env)[-1].startswith("Saved")


def test_retries_then_else(env):
    ask(env, max_retries=1)
    say(env, "nope", "a1")
    assert texts(env)[-1] == "That is not an email" and run_row(env)["state"] == "waiting"
    say(env, "still nope", "a2")
    assert texts(env) == ["Your email?", "That is not an email", "Maybe later"]
    assert run_row(env)["state"] == "done" and email(env) is None and pending(env) == 0


def test_without_else_the_run_is_done(env):
    ask(env, max_retries=0, **{"else": None})
    say(env, "nope", "a1")
    assert texts(env) == ["Your email?"]
    assert (run_row(env)["state"], run_row(env)["error"]) == ("done", None)


def test_parts_sent_in_one_go_cost_one_retry(env):
    ask(env, max_retries=1)
    for n, text in enumerate(("hello", "my mail is", "me@mail.example")):
        feed(env, dm_env(text, mid=f"a{n}", ts=int(env.clock() * 1000) + n))
    env.drain()
    assert texts(env) == ["Your email?", "Saved me@mail.example"]       # the queued retry was cancelled


def test_timeout_goes_to_else_once(env):
    ask(env, timeout_s=60)
    env.run_for(50)
    assert texts(env) == ["Your email?"]
    env.run_for(15)
    assert texts(env) == ["Your email?", "Maybe later"] and run_row(env)["state"] == "done"
    say(env, "me@mail.example", "late")
    assert email(env) is None


def test_retry_restarts_the_timeout(env):
    ask(env, timeout_s=60)
    env.run_for(40)
    say(env, "nope", "a1")
    env.run_for(50)
    assert run_row(env)["state"] == "waiting"
    env.run_for(15)
    assert texts(env)[-1] == "Maybe later"


def test_default_timeout_keeps_else_inside_the_window(env):
    ask(env)
    env.run_for(83_000, step=500)
    assert texts(env)[-1] == "Maybe later"


def test_dm_written_before_the_question_arrived_is_not_an_answer(env):
    publish(env, flow())
    early = int(env.clock() * 1000) - 1000
    say(env, "go", "start")
    env.clock.advance(3)
    feed(env, dm_env("anyone here?", mid="early", ts=early))
    env.drain()
    assert texts(env) == ["Your email?"] and run_row(env)["state"] == "waiting"


def test_stop_wins(env):
    ask(env)
    say(env, "STOP", "s1")
    assert run_row(env)["state"] == "cancelled" and pending(env) == 0
    say(env, "me@mail.example", "a1")
    env.run_for(83_000, step=1000)
    assert texts(env) == ["Your email?"] and email(env) is None


def test_takeover_pauses_the_question_and_its_timeout(env):
    ask(env, timeout_s=60)
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=True, until=None, now=env.clock())
    say(env, "human@mail.example", "h1")                       # talking to a person, not to the flow
    env.run_for(120)
    assert email(env) is None and run_row(env)["state"] == "paused" and texts(env) == ["Your email?"]
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=False, until=None, now=env.clock())
    env.drain()
    assert texts(env)[-1] == "Maybe later"                     # the overdue timeout fires after the takeover


def test_question_continues_after_a_short_takeover(env):
    ask(env)
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=True, until=env.clock() + 60, now=env.clock())
    env.clock.advance(61)
    say(env, "me@mail.example", "a1")                          # first tick after the pause ran out
    assert texts(env)[-1] == "Saved me@mail.example"


def test_newer_question_replaces_the_older_one(env):
    ask(env)
    publish(env, flow("second", text="Your name?", save_to="contact.first_name", format="text"))
    from dmtrigger.flow_runs import start
    with env.store.tx() as c:
        start(c, flow_id="second", contact_id=USER, event={"id": "api:1", "type": "api"}, now=env.clock())
    env.drain()
    env.clock.advance(5)
    old = run_row(env)
    assert (old["state"], old["error"]) == ("cancelled", "question_superseded")
    say(env, "Maya", "a1")
    assert run_row(env, "second")["state"] == "done"
    assert env.store.q1("SELECT first_name FROM contacts")["first_name"] == "Maya"
    before = texts(env)
    say(env, "thanks!", "a2")
    assert texts(env) == before


def test_question_survives_a_newer_run_without_one(env):
    ask(env)
    comment = graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, {
        "type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "B", "next": "end"}]}]}},
        trigger="comment_keyword", flow_id="comment")
    publish(env, comment)
    feed(env, comment_env("go", at=int(env.clock())))
    env.drain()
    payload = sent(env)[-1]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock() * 1000)))
    env.drain()
    say(env, "me@mail.example", "a1")
    assert email(env) == "me@mail.example" and run_row(env, "comment")["state"] == "done"


def test_restart_and_duplicate_webhooks(env):
    ask(env, max_retries=1)
    env.worker.recover()
    for body in (dm_env("nope", mid="a1", ts=int(env.clock() * 1000)),
                 dm_env("nope", mid="a1", ts=int(env.clock() * 1000)),
                 dm_env("nope", mid="a1", ts=int(env.clock() * 1000) + 1)):   # redelivered with another body
        feed(env, body)
        env.drain()
        env.worker.recover()
    assert texts(env) == ["Your email?", "That is not an email"]
    env.clock.advance(5)
    say(env, "me@mail.example", "a2")
    say(env, "me@mail.example", "a2")
    assert texts(env)[-1] == "Saved me@mail.example" and len(texts(env)) == 3


def test_question_lost_in_a_crash_is_not_resent_but_still_answerable(env):
    publish(env, flow())
    feed(env, dm_env("go", ts=int(env.clock() * 1000)))
    env.engine.process_inbox()
    while env.store.q1("SELECT 1 FROM jobs WHERE kind='send_dm'") is None:
        env.worker.tick()
    env.store._con.execute("UPDATE jobs SET status='sending' WHERE kind='send_dm'")
    env.worker.recover()
    env.drain()
    assert texts(env) == []
    env.clock.advance(5)
    say(env, "me@mail.example", "a1")
    assert texts(env) == ["Saved me@mail.example"]


def test_failed_question_fails_the_run(env):
    publish(env, flow())
    env.meta.next_send = [(400, {"error": {"code": 100}})]
    say(env, "go", "start")
    assert (run_row(env)["state"], run_row(env)["error"]) == ("failed", "message_failed")
    say(env, "me@mail.example", "a1")
    assert email(env) is None


@pytest.mark.parametrize("kind,options,fmt,text,stored", [
    ("number", [], "number", "90", 90), ("text", [], "number", "90 000", "90 000"),
    ("enum", ["red", "blue"], "text", "red", "red"), ("enum", ["red", "blue"], "text", "green", None),
    ("date", [], "text", "tomorrow", None)])
def test_fields_use_their_own_validator(env, kind, options, fmt, text, stored):
    contact_attributes.save_field(env.store, "f", "F", kind, options, create=True)
    ask(env, save_to="field.f", format=fmt)
    say(env, text, "a1")
    row = env.store.q1("SELECT value FROM contact_fields WHERE field_key='f'")
    assert (json.loads(row["value"]) if row else None) == stored
    assert run_row(env)["state"] == ("done" if stored is not None else "waiting")


def test_missing_field_fails_the_run_instead_of_nagging(env):
    contact_attributes.save_field(env.store, "gone", "Gone", "text", [], create=True)    # publication needs it
    ask(env, save_to="field.gone", format="text")
    contact_attributes.delete_field(env.store, "gone")
    say(env, "anything", "a1")
    assert (run_row(env)["state"], run_row(env)["error"]) == ("failed", "not_found")
    assert texts(env) == ["Your email?"]


def test_saved_field_raises_field_changed(env):
    contact_attributes.save_field(env.store, "city", "City", "text", [], create=True)
    follow = graph_spec({"first": text_node("City noted")}, flow_id="follow")
    follow["triggers"] = [{"id": "f", "type": "field_changed", "match": {"field": "city"}}]
    publish(env, follow)
    ask(env, save_to="field.city", format="text")
    say(env, "Oslo", "a1")
    assert "City noted" in texts(env)
