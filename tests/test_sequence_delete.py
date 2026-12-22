"""Deleting a sequence: published flows and the people inside protect it."""
from __future__ import annotations

import pytest
from conftest import graph_spec, publish, say, sent

from dmtrigger import contacts, flow_defs, sequences
from dmtrigger.api_sequences import _api_error
from dmtrigger.sequences import SequenceError, delete_sequence

ANNA, BO = "17841400000000001", "17841400000000002"


def create(e, *delays, key="welcome"):
    return sequences.save_sequence(e.store, {"key": key, "name": "Welcome", "steps": [
        {"delay_s": delay, "message": {"text": f"{key} {i}"}} for i, delay in enumerate(delays)]}, create=True)


def enter(e, *people, key="welcome"):
    with e.store.tx() as c:
        for igsid in people:
            contacts.ensure_contact(c, igsid, action_at=e.clock(), now=e.clock())
            sequences.subscribe(c, key=key, contact_id=igsid, now=e.clock())


def refused(e, code, **kwargs):
    with pytest.raises(SequenceError) as error:
        delete_sequence(e.store, "welcome", now=e.clock(), **kwargs)
    assert error.value.code == code
    if code != "not_found":
        assert _api_error(error.value).status == 409
    return error.value


def action_flow(e, action, flow_id="flow", name="Free guide"):
    spec = graph_spec({"first": {"type": "action", "next": "end", "actions": [action]}}, flow_id=flow_id)
    publish(e, {**spec, "name": name})
    return spec


def test_empty_sequence_is_gone_and_its_key_is_free(env):
    create(env, 0)
    assert delete_sequence(env.store, "welcome", stop=False, now=env.clock())
    assert sequences.list_sequences(env.store, limit=10, offset=0) == []
    refused(env, "not_found", stop=True)
    for call in (lambda: sequences.get_sequence(env.store, "welcome"), lambda: enter(env, ANNA),
                 lambda: sequences.save_sequence(env.store, {"key": "welcome", "name": "X", "steps": [
                     {"delay_s": 0, "message": {"text": "x"}}]}, create=False)):
        with pytest.raises(SequenceError) as error:
            call()
        assert error.value.code == "not_found"


def test_people_inside_protect_it_unless_they_are_stopped(env):
    create(env, 0, 60)
    create(env, 60, key="other")
    enter(env, ANNA, BO)
    enter(env, ANNA, key="other")
    env.drain()
    assert "2" in refused(env, "has_people", stop=False).message
    env.run_for(30, step=30)
    assert delete_sequence(env.store, "welcome", stop=True, now=env.clock())
    env.run_for(300, step=30)
    assert sorted(m["text"] for m in sent(env)) == ["other 0", "welcome 0", "welcome 0"]
    states = env.store.q("SELECT sequence_key, state, reason FROM sequence_subscriptions ORDER BY id")
    assert [tuple(r) for r in states] == [("welcome", "cancelled", None)] * 2 + [("other", "done", None)]


def test_the_same_key_starts_from_scratch_with_new_send_marks(env):
    create(env, 0)
    enter(env, ANNA)
    env.drain()
    delete_sequence(env.store, "welcome", stop=False, now=env.clock())
    assert len(env.store.q("SELECT id FROM sends")) == 1
    assert create(env, 0, 0) == sequences.get_sequence(env.store, "welcome")
    enter(env, ANNA)
    env.drain()
    assert len(sent(env)) == 3


@pytest.mark.parametrize("kind", ["subscribe_sequence", "unsubscribe_sequence"])
def test_published_flow_blocks_and_is_named(env, kind):
    create(env, 0)
    spec = action_flow(env, {"type": kind, "sequence": "welcome"})
    error = refused(env, "used_by_flow", stop=True)
    assert '"Free guide"' in error.message
    assert error.details == [{"path": "/flows/flow", "message": "Free guide"}]
    flow_defs.save_flow(env.store, {**spec, "nodes": {**spec["nodes"], "first": {"type": "end"}}},
                        create=False, now=env.clock())
    refused(env, "used_by_flow", stop=True)                 # the published version still points here
    flow_defs.publish(env.store, "flow", now=env.clock())
    assert delete_sequence(env.store, "welcome", stop=False, now=env.clock())


def test_drafts_deleted_flows_and_other_sequences_do_not_block(env):
    create(env, 0)
    create(env, 0, key="other")
    action_flow(env, {"type": "subscribe_sequence", "sequence": "other"}, "other-flow")
    action_flow(env, {"type": "subscribe_sequence", "sequence": "welcome"}, "gone")
    flow_defs.delete_flow(env.store, "gone", now=env.clock())
    spec = graph_spec({"first": {"type": "action", "next": "end", "actions": [
        {"type": "subscribe_sequence", "sequence": "welcome"}]}}, flow_id="draft")
    flow_defs.save_flow(env.store, spec, create=True, now=env.clock())
    assert delete_sequence(env.store, "welcome", stop=False, now=env.clock())


def test_the_flow_adds_people_again_after_the_sequence_is_recreated(env):
    create(env, 0)
    delete_sequence(env.store, "welcome", stop=False, now=env.clock())
    create(env, 0)
    action_flow(env, {"type": "subscribe_sequence", "sequence": "welcome"})
    say(env, "go", "m1", user=ANNA)
    assert [m["text"] for m in sent(env)] == ["welcome 0"]
