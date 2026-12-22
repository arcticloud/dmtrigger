"""Editing a broadcast until it starts, and deleting it without losing the send marks."""
from __future__ import annotations

import pytest
from conftest import sent

from dmtrigger import broadcasts, contact_attributes, contacts, segments
from dmtrigger.broadcasts import BroadcastError

ANNA, BO = "17841400000000001", "17841400000000002"


def person(e, igsid, *tags):
    with e.store.tx() as c:
        contacts.ensure_contact(c, igsid, action_at=e.clock(), now=e.clock())
        contacts.set_consent(c, igsid, "in", now=e.clock())
        for tag in tags:
            contact_attributes.set_tag(c, igsid, tag, present=True, now=e.clock())


def save(e, text="Hi", *, id=None, **extra):
    return broadcasts.save_broadcast(
        e.store, {"name": "News", "message": {"text": text}, **extra}, broadcast_id=id, now=e.clock())


def schedule(e, id, delay=60):
    return broadcasts.schedule_broadcast(e.store, id, at=e.clock() + delay, now=e.clock())


def conflict(fn, *args, **kwargs):
    with pytest.raises(BroadcastError) as error:
        fn(*args, **kwargs)
    assert error.value.code == "conflict"


def texts(e):
    return [m["text"] for m in sent(e)]


def test_edited_text_and_people_are_what_goes_out(env):
    contact_attributes.save_tag(env.store, "vip", "VIP", create=True)
    segments.save_segment(env.store, "vips", "VIPs", {"tags": ["vip"]}, create=True)
    person(env, ANNA, "vip")
    person(env, BO)
    row = save(env, "old")
    planned = schedule(env, row["id"])
    edited = save(env, "new", id=row["id"], segment="vips")
    assert (edited["status"], edited["scheduled_at"]) == ("scheduled", planned["scheduled_at"])
    segments.save_segment(env.store, "vips", "VIPs", {"tags": []}, create=False)      # frozen when saved
    env.run_for(90, step=30)
    assert texts(env) == ["new"]
    assert env.store.q1("SELECT contact_id FROM jobs WHERE kind='send_dm'")["contact_id"] == ANNA


def test_paused_before_the_start_can_be_edited(env):
    person(env, ANNA)
    row = save(env, "old")
    schedule(env, row["id"])
    broadcasts.pause_broadcast(env.store, row["id"], now=env.clock())
    assert save(env, "new", id=row["id"])["status"] == "paused"
    assert schedule(env, row["id"], 30)["status"] == "paused"
    env.run_for(60, step=30)
    assert texts(env) == []
    broadcasts.resume_broadcast(env.store, row["id"], now=env.clock())
    env.run_for(90, step=30)
    assert texts(env) == ["new"]


def test_no_edit_after_the_start(env):
    person(env, ANNA)
    row = save(env, "old")
    schedule(env, row["id"], 0)
    env.worker.tick()                                        # the fan-out only: nothing is sent yet
    assert texts(env) == []
    conflict(save, env, "new", id=row["id"])
    conflict(schedule, env, row["id"], 600)
    broadcasts.pause_broadcast(env.store, row["id"], now=env.clock())
    conflict(save, env, "new", id=row["id"])
    broadcasts.resume_broadcast(env.store, row["id"], now=env.clock())
    env.drain()
    assert texts(env) == ["old"]


def test_edit_between_the_choice_and_the_start_of_the_job(env):
    """The worker picks the job, then the owner saves, then the worker takes it."""
    person(env, ANNA)
    row = save(env, "old")
    schedule(env, row["id"], 0)
    choose = env.worker.next_job

    def edit_after_choosing():
        job = choose()
        env.worker.next_job = choose
        save(env, "new", id=row["id"])
        schedule(env, row["id"], 3600)
        return job

    env.worker.next_job = edit_after_choosing
    env.drain()
    assert texts(env) == []
    assert broadcasts.get_broadcast(env.store, row["id"])["status"] == "scheduled"
    env.run_for(3700, step=600)
    assert texts(env) == ["new"]


def test_time_can_be_moved_both_ways(env):
    person(env, ANNA)
    row = save(env)
    schedule(env, row["id"], 60)
    schedule(env, row["id"], 7200)
    env.run_for(600, step=60)
    assert texts(env) == []
    assert schedule(env, row["id"], 0)["scheduled_at"] == env.clock()
    env.drain()
    assert texts(env) == ["Hi"]
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE kind='broadcast_fanout'")["n"] == 1


@pytest.mark.parametrize("state", ["scheduled", "running", "paused"])
def test_a_broadcast_with_work_left_cannot_be_deleted(env, state):
    person(env, ANNA)
    row = save(env)
    schedule(env, row["id"], 0 if state == "running" else 60)
    if state == "running":
        env.worker.tick()
    if state == "paused":
        broadcasts.pause_broadcast(env.store, row["id"], now=env.clock())
    assert broadcasts.get_broadcast(env.store, row["id"])["status"] == state
    conflict(broadcasts.delete_broadcast, env.store, row["id"], now=env.clock())
    broadcasts.cancel_broadcast(env.store, row["id"], now=env.clock())
    assert broadcasts.delete_broadcast(env.store, row["id"], now=env.clock())
    env.run_for(120, step=30)
    assert texts(env) == []


def test_deleting_keeps_the_send_log_and_never_reuses_the_marks(env):
    person(env, ANNA)
    first = save(env, "one")["id"]
    schedule(env, first, 0)
    env.drain()
    log = env.store.q("SELECT * FROM sends"), env.store.q("SELECT id, dedupe_key, status FROM jobs")
    broadcasts.delete_broadcast(env.store, first, now=env.clock())
    assert log == (env.store.q("SELECT * FROM sends"), env.store.q("SELECT id, dedupe_key, status FROM jobs"))
    assert env.store.q1("SELECT text FROM messages")["text"] == "one"
    assert broadcasts.list_broadcasts(env.store) == []
    for call in (broadcasts.delete_broadcast, broadcasts.pause_broadcast, broadcasts.cancel_broadcast,
                 broadcasts.dry_run_broadcast):
        with pytest.raises(BroadcastError) as error:
            call(env.store, first, now=env.clock())
        assert error.value.code == "not_found"
    second = save(env, "two")["id"]
    assert second != first
    schedule(env, second, 0)
    env.drain()
    assert texts(env) == ["one", "two"]


def test_text_with_an_unknown_name_saved_earlier_is_not_scheduled(env):
    row = save(env)
    with env.store.tx() as c:
        c.execute("UPDATE broadcasts SET spec=replace(spec, 'Hi', 'Hi {{name}}')")
    with pytest.raises(BroadcastError) as error:
        schedule(env, row["id"])
    assert error.value.code == "invalid_broadcast"
