"""Legacy worker queue respects human takeover pauses."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from dmtrigger import admin
from dmtrigger.contacts import create_contact
from dmtrigger.flow import DM_WINDOW
from dmtrigger.inbox import set_pause

from conftest import dm_env, feed, make_spec
from test_flow_run_advance import CONTACT, add_contact, seed_flow, start_run


def add_word(e, **kw):
    return admin.word_add(e.store, make_spec(**kw), now=e.clock())


def set_limits(e, **kw):
    lim = replace(e.engine.lim, **kw)
    e.engine.lim = lim
    e.worker.lim = lim


def pending_dm_flow(e, user="801", mid="dm1"):
    feed(e, dm_env("гайд", user=user, mid=mid, ts=int(e.clock() * 1000)))
    assert e.engine.process_inbox() == 1
    flow = e.store.q1("SELECT * FROM flows WHERE igsid=? ORDER BY id DESC", (user,))
    job = e.store.q1("SELECT * FROM jobs WHERE flow_id=? ORDER BY id", (flow["id"],))
    assert job["kind"] == "greet_dm" and job["status"] == "pending"
    assert job["attempts"] == 0
    return flow, job


def pause_contact(e, user, *, until=None, now=None):
    at = e.clock() if now is None else now
    with e.store.tx() as c:
        set_pause(c, user, paused=True, until=until, now=at)


def resume_contact(e, user):
    with e.store.tx() as c:
        set_pause(c, user, paused=False, until=None, now=e.clock())


def job_row(e, job_id):
    return e.store.q1("SELECT * FROM jobs WHERE id=?", (job_id,))


def flow_row(e, flow_id):
    return e.store.q1("SELECT * FROM flows WHERE id=?", (flow_id,))


def posts(e):
    return e.meta.posts()


def test_worker_advances_published_local_nodes_after_takeover(env):
    seed_flow(env.store)
    add_contact(env.store)
    run_id = start_run(env.store, now=env.clock())
    pause_contact(env, CONTACT)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='done' WHERE run_id=?", (run_id,))
    env.worker.tick()
    assert env.store.q1("SELECT state FROM flow_runs WHERE id=?", (run_id,))[0] == "paused"

    resume_contact(env, CONTACT)
    env.worker.tick()
    env.worker.tick()
    assert tuple(env.store.q1("SELECT state, steps FROM flow_runs WHERE id=?", (run_id,))) == ("done", 2)
    assert len(env.store.q("SELECT id FROM jobs WHERE run_id=? AND status='done'", (run_id,))) == 3
    assert env.meta.calls == []


def test_finite_pause_holds_job_untouched_then_resumes_delivery(env):
    add_word(env)
    flow, job = pending_dm_flow(env, user="801", mid="dm8001")
    pause_contact(env, "801", until=env.clock() + 60)

    env.worker.tick()
    assert posts(env) == []
    held = job_row(env, job["id"])
    assert held["status"] == "pending" and held["attempts"] == 0
    assert held["created_at"] == job["created_at"]
    assert held["updated_at"] == job["updated_at"]
    assert flow_row(env, flow["id"])["state"] == "new"

    env.clock.advance(59)
    env.worker.tick()
    assert posts(env) == []
    assert job_row(env, job["id"])["status"] == "pending"

    env.clock.advance(1)                     # pause deadline is exclusive: now == until resumes
    env.worker.tick()
    sent = posts(env)
    assert len(sent) == 1 and sent[0][1]["recipient"] == {"id": "801"}
    done = job_row(env, job["id"])
    assert done["status"] == "done" and done["attempts"] == 1
    assert flow_row(env, flow["id"])["state"] == "greeted"
    thread = env.store.q1("SELECT * FROM threads WHERE contact_id='801'")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0


def test_indefinite_pause_holds_job_without_advancing_or_changing_timestamps(env):
    add_word(env)
    flow, job = pending_dm_flow(env, user="802", mid="dm8002")
    pause_contact(env, "802", until=None)

    env.clock.advance(1000)
    env.worker.tick()
    env.worker.tick()
    assert posts(env) == []
    held = job_row(env, job["id"])
    assert held["status"] == "pending" and held["attempts"] == 0
    assert held["created_at"] == job["created_at"]
    assert held["updated_at"] == job["updated_at"]
    assert flow_row(env, flow["id"])["state"] == "new"
    assert env.store.q1("SELECT automation_paused_forever FROM threads WHERE contact_id='802'")[0] == 1


def test_paused_expired_deadline_books_expiry_without_meta_call(env):
    add_word(env)
    flow, job = pending_dm_flow(env, user="803", mid="dm8003")
    pause_contact(env, "803", until=None)

    env.clock.advance(DM_WINDOW + 10)
    env.worker.tick()
    assert env.meta.calls == []
    expired = job_row(env, job["id"])
    assert expired["status"] == "expired" and expired["result"] == "deadline"
    assert expired["attempts"] == 0
    assert flow_row(env, flow["id"])["state"] == "expired"
    assert env.store.q1("SELECT automation_paused_forever FROM threads WHERE contact_id='803'")[0] == 1


def test_paused_contact_does_not_hide_other_contacts_jobs(env):
    add_word(env)
    flow_a, job_a = pending_dm_flow(env, user="811", mid="dm8011")
    flow_b, job_b = pending_dm_flow(env, user="812", mid="dm8012")
    pause_contact(env, "811", until=env.clock() + 3600)

    env.worker.tick()
    sent = posts(env)
    assert len(sent) == 1 and sent[0][1]["recipient"] == {"id": "812"}
    assert job_row(env, job_b["id"])["status"] == "done"
    assert flow_row(env, flow_b["id"])["state"] == "greeted"
    held = job_row(env, job_a["id"])
    assert held["status"] == "pending" and held["attempts"] == 0
    assert held["created_at"] == job_a["created_at"]
    assert held["updated_at"] == job_a["updated_at"]
    assert flow_row(env, flow_a["id"])["state"] == "new"


def test_pause_during_pacing_sleep_holds_without_consuming_attempt_then_resumes(env):
    add_word(env)
    flow, job = pending_dm_flow(env, user="821", mid="dm8021")
    set_limits(env, sends_min_gap_s=5)
    env.worker._last_send = env.clock()
    slept = []
    real_sleep = env.worker._sleep

    def pausing_sleep(seconds):
        slept.append(seconds)
        env.clock.advance(seconds)
        pause_contact(env, "821", until=None)

    env.worker._sleep = pausing_sleep
    assert env.worker.tick() is True
    assert slept == [5]
    assert posts(env) == []
    held = job_row(env, job["id"])
    assert held["status"] == "pending" and held["attempts"] == 0
    assert held["created_at"] == job["created_at"]
    assert held["updated_at"] == job["updated_at"]
    assert flow_row(env, flow["id"])["state"] == "new"

    env.worker._sleep = real_sleep
    resume_contact(env, "821")
    env.drain()
    sent = posts(env)
    assert len(sent) == 1 and sent[0][1]["recipient"] == {"id": "821"}
    done = job_row(env, job["id"])
    assert done["status"] == "done" and done["attempts"] == 1
    assert flow_row(env, flow["id"])["state"] == "greeted"


def seed_graph_flow(e):
    with e.store.tx() as c:
        c.execute(
            "INSERT INTO flow_defs (id, name, draft, active_version, created_at, updated_at)"
            " VALUES ('flow1', 'Flow', '{}', NULL, 1.0, 1.0)"
        )
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
            " VALUES ('flow1', 1, '{}', 1.0)"
        )
        c.execute("UPDATE flow_defs SET active_version=1 WHERE id='flow1'")


def add_graph_run(e, run_id, igsid, state="running", data='{"a":1}', next_due_at=None):
    with e.store.tx() as c:
        c.execute(
            "INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, trigger_id,"
            " source_event_id, source, current_node, state, data, seed, steps, depth,"
            " next_due_at, error, created_at, updated_at)"
            " VALUES (?, 'flow1', 1, ?, NULL, ?, 'test', NULL, ?, ?, ?, 0, 0, ?, NULL, 1.0, 1.0)",
            (run_id, igsid, f"evt:{run_id}", state, data, run_id, next_due_at),
        )


def test_worker_tick_restores_elapsed_finite_graph_pause(env):
    seed_graph_flow(env)
    now = env.clock()
    create_contact(env.store, "831", {}, now=now)
    add_graph_run(env, 1, "831", state="running", data='{"a":1}', next_due_at=now + 5)
    pause_contact(env, "831", until=now + 30, now=now)
    with env.store.tx() as c:
        env.store.set_state(c, "pause_all_until", now + 60)

    env.clock.t = now + 30
    env.worker.tick()
    run = env.store.q1("SELECT * FROM flow_runs WHERE id=1")
    assert run["state"] == "running"
    assert json.loads(run["data"]) == {"a": 1}
    assert run["next_due_at"] == now + 5
    assert run["updated_at"] == now + 30
    thread = env.store.q1("SELECT * FROM threads WHERE contact_id='831'")
    assert thread["automation_paused_until"] is None
    assert thread["automation_paused_forever"] == 0
    queued = env.store.q("SELECT * FROM jobs WHERE run_id=1 ORDER BY id")
    assert len(queued) == 1
    assert queued[0]["kind"] == "run_step" and queued[0]["contact_id"] == "831"
    assert queued[0]["status"] == "pending"
    assert queued[0]["due_at"] == now + 30
    assert env.meta.calls == []


def test_worker_tick_resumes_elapsed_pauses_in_bounded_batches(env):
    seed_graph_flow(env)
    now = env.clock()
    total = 105
    for i in range(total):
        create_contact(env.store, str(9000 + i), {}, now=now)
    for i in range(total):
        add_graph_run(env, i + 1, str(9000 + i), state="running", data="{}")
    with env.store.tx() as c:
        env.store.set_state(c, "pause_all_until", now + 60)
        for i in range(total):
            set_pause(c, str(9000 + i), paused=True, until=now + 30, now=now)

    env.clock.t = now + 30
    assert env.worker.tick() is True
    assert env.store.q1(
        "SELECT COUNT(*) n FROM threads WHERE automation_paused_until IS NOT NULL "
        "OR automation_paused_forever<>0")["n"] == total - 100
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs WHERE state='running'")["n"] == 100
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE kind='run_step'")["n"] == 100
    assert env.meta.calls == []

    assert env.worker.tick() is True
    assert env.store.q1(
        "SELECT COUNT(*) n FROM threads WHERE automation_paused_until IS NOT NULL "
        "OR automation_paused_forever<>0")["n"] == 0
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs WHERE state='running'")["n"] == total
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE kind='run_step'")["n"] == total
    assert env.meta.calls == []


def test_pause_does_not_mask_permanent_cancellation(env):
    add_word(env)
    flow, job = pending_dm_flow(env, user="841", mid="dm8041")
    pause_contact(env, "841", until=None)
    feed(env, dm_env("STOP", user="841", mid="stop8401", ts=int(env.clock() * 1000)))
    assert env.engine.process_inbox() == 1

    env.worker.tick()
    assert posts(env) == []
    assert job_row(env, job["id"])["status"] == "cancelled"
    assert flow_row(env, flow["id"])["state"] == "cancelled"
    assert env.store.q1("SELECT optin FROM contact_optins WHERE contact_id='841'")["optin"] == "out"
