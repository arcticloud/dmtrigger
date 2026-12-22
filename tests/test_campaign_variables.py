"""Variables in broadcast, sequence and contact-send texts follow the rules of a flow message."""
from __future__ import annotations

import json

import pytest
from conftest import comment_env, feed, graph_spec, publish, say, sent

from dmtrigger import broadcasts, contact_attributes, contacts, sequences

ANNA, BO = "17841400000000001", "17841400000000002"
OPEN = {"title": "Open", "url": "https://example.test/x"}


def person(e, igsid, fields=(), **profile):
    with e.store.tx() as c:
        contacts.ensure_contact(c, igsid, action_at=e.clock(), now=e.clock())
        contacts.set_consent(c, igsid, "in", now=e.clock())
        if profile:
            contacts._update_contact_conn(c, igsid, profile, now=e.clock())
        for key, value in dict(fields).items():
            contact_attributes.set_field(c, igsid, key, value, now=e.clock())


def broadcast(e, text, buttons=None):
    message = {"text": text, **({"buttons": buttons} if buttons else {})}
    row = broadcasts.save_broadcast(e.store, {"name": "News", "message": message}, now=e.clock())
    broadcasts.schedule_broadcast(e.store, row["id"], at=e.clock(), now=e.clock())
    e.drain()
    return broadcasts.get_broadcast(e.store, row["id"])


def sequence(e, igsid, text, buttons=None):
    message = {"text": text, **({"buttons": buttons} if buttons else {})}
    sequences.save_sequence(
        e.store, {"key": "s", "name": "S", "steps": [{"delay_s": 0, "message": message}]}, create=True)
    with e.store.tx() as c:
        sequences.subscribe(c, key="s", contact_id=igsid, now=e.clock())
    e.drain()


def received(e):
    """Text by recipient."""
    return {body["recipient"]["id"]: body["message"].get("text")
            or body["message"]["attachment"]["payload"]["text"] for url, body in e.meta.posts()}


TEXT = "Hi {{contact.username}}, {{ contact.first_name }}! {{field.city}} {{contact.tags}} {{flow.x}}{{message.text}}."


def test_every_person_gets_their_own_values(env):
    contact_attributes.save_field(env.store, "city", "City", "text", create=True)
    person(env, ANNA, username="anna", first_name="Анна", fields={"city": "Riga"})
    person(env, BO, username="maya.bakes")
    stats = broadcast(env, TEXT)["stats"]
    assert received(env) == {ANNA: "Hi anna, Анна! Riga [] .", BO: "Hi maya.bakes, !  [] ."}
    assert stats["delivered"] == 2
    assert {r["text"] for r in env.store.q("SELECT text FROM messages")} == set(received(env).values())


@pytest.mark.parametrize("buttons", [None, [OPEN]])
def test_sequence_and_flow_send_the_same_text(env, buttons):
    person(env, ANNA, username="maya.bakes")
    sequence(env, ANNA, TEXT, buttons)
    node = {"type": "message", "next": "end", "blocks": [{"type": "text", "text": TEXT.replace("{{message.text}}", "")}]}
    publish(env, graph_spec({"first": node}))
    say(env, "go", "m1", user=ANNA)
    texts = [body["message"].get("text") or body["message"]["attachment"]["payload"]["text"]
             for _, body in env.meta.posts()]
    assert texts == ["Hi maya.bakes, !  [] .", "Hi maya.bakes, !  [] ."]
    assert env.store.q1("SELECT state FROM sequence_subscriptions")["state"] == "done"


def test_retry_sends_the_text_that_was_queued(env):
    person(env, ANNA, first_name="Anna")
    env.meta.next_send.append((429, {"error": {"code": 4}}))
    sequence(env, ANNA, "Hi {{contact.first_name}}")
    person(env, ANNA, first_name="Anya")
    env.run_for(3 * 3600, step=300)
    assert [m["text"] for m in sent(env)] == ["Hi Anna", "Hi Anna"]
    assert env.store.q1("SELECT state FROM sequence_subscriptions")["state"] == "done"


@pytest.mark.parametrize("length, buttons", [(1001, None), (641, [OPEN])])
def test_text_over_the_limit_after_filling_in_fails_for_that_person_only(env, length, buttons):
    contact_attributes.save_field(env.store, "about", "About", "text", create=True)
    person(env, ANNA, fields={"about": "x" * length})
    person(env, BO, fields={"about": "short"})
    row = broadcast(env, "{{field.about}}", buttons)
    assert received(env) == {BO: "short"}
    assert (row["status"], row["stats"]["delivered"], row["stats"]["failed"]) == ("done", 1, 1)


def test_text_that_ends_up_empty_is_not_sent(env):
    person(env, ANNA)
    sequence(env, ANNA, "{{contact.first_name}}")
    assert env.meta.posts() == []
    assert tuple(env.store.q1("SELECT state, reason FROM sequence_subscriptions")) == ("failed", "not_sent")


def test_a_value_is_not_read_as_a_template(env):
    person(env, ANNA, first_name="{{contact.email}}", email="a@example.test")
    broadcast(env, "Hi {{contact.first_name}}")
    assert received(env) == {ANNA: "Hi {{contact.email}}"}


@pytest.mark.parametrize("name", ["name", "contact.phone", "contact.is_follower", "field.", "user.name"])
def test_unknown_names_are_rejected_when_saving(env, name):
    message = {"text": "Hi {{%s}}" % name}
    with pytest.raises(broadcasts.BroadcastError) as broadcast_error:
        broadcasts.save_broadcast(env.store, {"name": "News", "message": message}, now=1.0)
    assert broadcast_error.value.details == [
        {"path": "/message/text", "message": f"unsupported template path {name!r}"}]
    with pytest.raises(sequences.SequenceError) as sequence_error:
        sequences.save_sequence(
            env.store, {"key": "s", "name": "S", "steps": [{"delay_s": 0, "message": message}]}, create=True)
    assert sequence_error.value.details[0]["path"] == "/steps/0/message/text"


def test_a_broadcast_saved_before_the_check_is_still_listed(env):
    row = broadcasts.save_broadcast(env.store, {"name": "News", "message": {"text": "Hi"}}, now=1.0)
    with env.store.tx() as c:
        c.execute("UPDATE broadcasts SET spec=?", (json.dumps({"name": "News", "message": {"text": "Hi {{name}}"}}),))
    assert [b["id"] for b in broadcasts.list_broadcasts(env.store)] == [row["id"]]
    with pytest.raises(broadcasts.BroadcastError):
        broadcasts.save_broadcast(env.store, broadcasts.get_broadcast(env.store, row["id"])["spec"],
                                  broadcast_id=row["id"], now=1.0)


def test_contact_send_and_sequence_dry_run_fill_in_the_text(env):
    from types import SimpleNamespace

    from dmtrigger.api_send import _send
    from dmtrigger.api_sequences import _dry_run_sequence

    person(env, ANNA, first_name="Anna")

    def request(params, body):
        return SimpleNamespace(store=env.store, now=env.clock(), query={}, params=params, wake=lambda: None,
                               headers={"Idempotency-Key": "k1"}, json=lambda: body)

    for _ in range(2):
        assert _send(request({"contact_id": ANNA}, {"text": "Hi {{contact.first_name}}"})).status == 202
        person(env, ANNA, first_name="Anya")               # a repeated request is not a second message
    env.drain()
    assert [m["text"] for m in sent(env)] == ["Hi Anna"]
    sequences.save_sequence(env.store, {"key": "s", "name": "S", "steps": [
        {"delay_s": 0, "message": {"text": "Hi {{contact.first_name}}"}}]}, create=True)
    reply = _dry_run_sequence(request({"sequence_key": "s"}, {"contact_id": ANNA}))
    assert json.loads(reply.body)["data"]["steps"][0]["message"]["text"] == "Hi Anya"


def test_dotted_username_is_a_mention_in_the_first_reply_to_a_comment(env):
    """The only place without links: a name with a dot must not block the reply."""
    node = {"type": "message", "next": "end", "blocks": [
        {"type": "text", "text": "Hi {{contact.username}}"},
        {"type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "Go", "next": "end"}]}]}
    publish(env, graph_spec({"first": node}, trigger="comment_keyword"))
    feed(env, comment_env("go", user=ANNA, username="maya.bakes"))
    env.drain()
    assert "@maya.bakes" in json.dumps(sent(env))
    assert env.store.q1("SELECT state FROM flow_runs")["state"] != "failed"
