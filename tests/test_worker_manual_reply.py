"""Worker delivery of queued manual replies (product send_dm jobs)."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from dmtrigger import admin
from dmtrigger.contacts import create_contact, ensure_contact, set_consent
from dmtrigger.delivery import enqueue
from dmtrigger.flow import DM_WINDOW
from dmtrigger.inbox import create_thread, manual_reply, set_pause
from dmtrigger.meta import NotSent

from conftest import dm_env, feed, make_spec


def set_limits(e, **kw):
    lim = replace(e.engine.lim, **kw)
    e.engine.lim = lim
    e.worker.lim = lim


def add_word(e, **kw):
    return admin.word_add(e.store, make_spec(**kw), now=e.clock())


def queue_reply(e, igsid="1001", text="Hello from a human", request_id="req-1",
                *, action_at=None, now=None, optin="in"):
    now = e.clock() if now is None else now
    action_at = now if action_at is None else action_at
    create_contact(e.store, igsid, {"optin": optin}, now=now)
    with e.store.tx() as c:
        ensure_contact(c, igsid, action_at=action_at)
    tid = create_thread(e.store, igsid, now=now)["id"]
    message = manual_reply(e.store, tid, text, request_id=request_id, now=now)
    job = e.store.q1("SELECT * FROM jobs WHERE dedupe_key=?", (f"manual_reply:{tid}:{request_id}",))
    assert job is not None and job["kind"] == "send_dm"
    return tid, message, job


def job_row(e, job_id):
    return e.store.q1("SELECT * FROM jobs WHERE id=?", (job_id,))


def message_row(e, message_id):
    return e.store.q1("SELECT * FROM messages WHERE id=?", (message_id,))


def test_manual_reply_delivers_plain_dm_and_updates_job_message_and_audit(env):
    text = "Hello from a human\nsecond line"
    tid, message, job = queue_reply(env, text=text)

    assert env.worker.tick() is True
    posts = env.meta.posts()
    assert len(posts) == 1
    url, body = posts[0]
    assert url.endswith(f"/{env.acc.ig_user_id}/messages")
    assert body == {"recipient": {"id": "1001"}, "message": {"text": text}}
    assert "attachment" not in body["message"]

    done = job_row(env, job["id"])
    assert done["status"] == "done" and done["attempts"] == 1
    assert json.loads(done["result"])["outcome"] == "ok"
    stored = message_row(env, message["id"])
    assert stored["status"] == "delivered"
    assert stored["external_id"] is None
    sends = env.store.q("SELECT job_id, kind, ok, igsid FROM sends WHERE job_id=?", (job["id"],))
    assert [(s["kind"], s["ok"], s["igsid"]) for s in sends] == [("send_dm", 1, "1001")]
    thread = env.store.q1("SELECT * FROM threads WHERE id=?", (tid,))
    assert thread["automation_paused_forever"] == 1
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0


def test_manual_reply_expires_at_persisted_deadline_boundary_without_network(env):
    now = env.clock()
    action_at = now - (DM_WINDOW - 1.0)
    _, message, job = queue_reply(env, action_at=action_at, now=now)
    assert job["deadline_at"] == now + 1.0

    env.clock.t = now + 1.0        # now == persisted deadline: product expiry is inclusive
    assert env.worker.tick() is True
    assert env.meta.calls == []
    expired = job_row(env, job["id"])
    assert expired["status"] == "expired" and expired["result"] == "deadline"
    assert expired["attempts"] == 1
    assert message_row(env, message["id"])["status"] == "expired"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0


def test_manual_reply_rechecks_current_messaging_window_before_delivery(env):
    _, message, job = queue_reply(env)
    now = env.clock()
    with env.store.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=? WHERE igsid='1001'",
                  (now - DM_WINDOW,))

    assert env.worker.tick() is True
    assert env.meta.calls == []
    expired = job_row(env, job["id"])
    assert expired["status"] == "expired" and expired["result"] == "24h window closed"
    assert message_row(env, message["id"])["status"] == "expired"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0


def test_manual_reply_opt_out_during_pacing_cancels_without_send(env):
    _, message, job = queue_reply(env)
    set_limits(env, sends_min_gap_s=5)
    env.worker._last_send = env.clock()
    slept = []

    def pausing_sleep(seconds):
        slept.append(seconds)
        env.clock.advance(seconds)
        feed(env, dm_env("STOP", user="1001", mid="stop-pacing",
                         ts=int(env.clock() * 1000)))
        assert env.engine.process_inbox() == 1

    env.worker._sleep = pausing_sleep
    assert env.worker.tick() is True
    assert slept == [5]
    assert env.meta.posts() == []
    cancelled = job_row(env, job["id"])
    assert cancelled["status"] == "cancelled" and cancelled["attempts"] == 0
    assert message_row(env, message["id"])["status"] == "cancelled"
    assert env.store.q1("SELECT optin FROM contact_optins WHERE contact_id='1001'")["optin"] == "out"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0


def test_manual_reply_rate_limit_requeues_message_queued_then_delivers_after_pause(env):
    _, message, job = queue_reply(env)
    env.meta.next_send = [(429, {"error": {"code": 4}})]

    assert env.worker.tick() is True
    assert len(env.meta.posts()) == 1
    held = job_row(env, job["id"])
    assert held["status"] == "pending" and held["attempts"] == 1
    assert held["due_at"] > env.clock()
    assert message_row(env, message["id"])["status"] == "queued"
    pause_until = env.store.get_state("pause_all_until")
    assert pause_until > env.clock()
    sends = env.store.q("SELECT ok FROM sends WHERE job_id=?", (job["id"],))
    assert [s["ok"] for s in sends] == [0]

    env.clock.t = max(pause_until, held["due_at"]) + 0.001
    assert env.worker.tick() is True
    assert len(env.meta.posts()) == 2
    done = job_row(env, job["id"])
    assert done["status"] == "done" and done["attempts"] == 2
    assert message_row(env, message["id"])["status"] == "delivered"
    sends = env.store.q("SELECT ok FROM sends WHERE job_id=? ORDER BY rowid", (job["id"],))
    assert [s["ok"] for s in sends] == [0, 1]


def test_manual_reply_not_sent_retry_keeps_message_queued_until_next_attempt(env):
    _, message, job = queue_reply(env)
    real_transport = env.engine.graph.transport
    attempts = {"n": 0}

    def transport(method, url, headers, body):
        attempts["n"] += 1
        raise NotSent("connection refused")

    env.engine.graph.transport = transport
    assert env.worker.tick() is True
    held = job_row(env, job["id"])
    assert held["status"] == "pending" and held["attempts"] == 1
    assert held["due_at"] == env.clock() + 30
    assert message_row(env, message["id"])["status"] == "queued"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0

    env.engine.graph.transport = real_transport
    env.clock.t = held["due_at"]
    assert env.worker.tick() is True
    assert attempts["n"] == 1
    assert job_row(env, job["id"])["status"] == "done"
    assert message_row(env, message["id"])["status"] == "delivered"
    assert len(env.meta.posts()) == 1


def test_manual_reply_unconfirmed_result_stays_unconfirmed_and_is_never_resent(env):
    _, message, job = queue_reply(env)
    env.meta.next_send = [(500, {"error": {"code": 1}})]

    assert env.worker.tick() is True
    assert len(env.meta.posts()) == 1
    lost = job_row(env, job["id"])
    assert lost["status"] == "unconfirmed"
    assert json.loads(lost["result"])["outcome"] == "unconfirmed"
    assert message_row(env, message["id"])["status"] == "unconfirmed"
    assert env.store.q1("SELECT COUNT(*) n FROM sends WHERE job_id=?", (job["id"],))["n"] == 1

    env.drain()
    assert len(env.meta.posts()) == 1
    assert job_row(env, job["id"])["status"] == "unconfirmed"
    assert message_row(env, message["id"])["status"] == "unconfirmed"


@pytest.mark.parametrize("via_stop", [True, False])
def test_manual_reply_inflight_rate_limit_after_opt_out_keeps_audit_but_cancels(env, via_stop):
    tid, message, job = queue_reply(env)
    real_transport = env.engine.graph.transport
    fired = {"n": 0}

    def transport(method, url, headers, body):
        if method == "POST" and fired["n"] == 0:
            fired["n"] += 1
            if via_stop:
                feed(env, dm_env("STOP", user="1001", mid="stop-inflight",
                                 ts=int(env.clock() * 1000)))
                assert env.engine.process_inbox() == 1
            else:
                with env.store.tx() as c:
                    set_consent(c, "1001", "out", now=env.clock())
            with env.store.tx() as c:
                set_consent(c, "1001", "in", now=env.clock())
            return 429, {}, b'{"error":{"code":4}}'
        return real_transport(method, url, headers, body)

    env.engine.graph.transport = transport
    assert env.worker.tick() is True
    assert fired["n"] == 1
    cancelled = job_row(env, job["id"])
    assert cancelled["status"] == "cancelled"
    assert json.loads(cancelled["result"])["suppressed"] is True
    assert message_row(env, message["id"])["status"] == "cancelled"
    sends = env.store.q("SELECT kind, ok FROM sends WHERE job_id=?", (job["id"],))
    assert [(s["kind"], s["ok"]) for s in sends] == [("send_dm", 0)]
    assert env.store.get_state("pause_all_until") > env.clock()
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0


def test_manual_reply_inflight_ambiguous_send_keeps_result_and_audit_after_stop(env):
    _, message, job = queue_reply(env)
    real_transport = env.engine.graph.transport
    fired = {"n": 0}

    def transport(method, url, headers, body):
        if method == "POST" and fired["n"] == 0:
            fired["n"] += 1
            feed(env, dm_env("STOP", user="1001", mid="stop-unconf",
                             ts=int(env.clock() * 1000)))
            assert env.engine.process_inbox() == 1
            return 500, {}, b'{"error":{"code":1}}'
        return real_transport(method, url, headers, body)

    env.engine.graph.transport = transport
    assert env.worker.tick() is True
    assert fired["n"] == 1
    lost = job_row(env, job["id"])
    assert lost["status"] == "unconfirmed"
    assert message_row(env, message["id"])["status"] == "unconfirmed"
    assert env.store.q1("SELECT COUNT(*) n FROM sends WHERE job_id=?", (job["id"],))["n"] == 1
    env.drain()
    assert fired["n"] == 1


@pytest.mark.parametrize("where,status", [("transport", "unconfirmed"), ("commit", "unconfirmed"), ("before", "failed")])
def test_a_failure_after_the_request_has_left_is_unconfirmed(env, monkeypatch, where, status):
    _, message, job = queue_reply(env)

    def fail(*args, **kwargs):
        raise RuntimeError
    with monkeypatch.context() as m:
        if where == "transport":
            m.setattr(env.engine.graph, "transport", fail)
        elif where == "commit":
            m.setattr(env.engine, "_commit", fail)
        else:
            m.setattr(env.engine.graph, "dm_text", fail)
        assert env.worker.tick() is True
    env.drain()
    assert job_row(env, job["id"])["status"] == status == message_row(env, message["id"])["status"]
    assert len(env.meta.posts()) == (where == "commit")


def test_manual_reply_crash_recovery_marks_unconfirmed_without_resend(env):
    _, message, job = queue_reply(env)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1 WHERE id=?", (job["id"],))

    assert env.worker.recover() == 1
    assert env.meta.posts() == []
    lost = job_row(env, job["id"])
    assert lost["status"] == "unconfirmed" and lost["result"] == "crash during send"
    assert message_row(env, message["id"])["status"] == "unconfirmed"
    sends = env.store.q("SELECT kind, ok FROM sends WHERE job_id=?", (job["id"],))
    assert [(s["kind"], s["ok"]) for s in sends] == [("send_dm", 0)]

    env.drain()
    assert env.meta.posts() == []
    assert job_row(env, job["id"])["status"] == "unconfirmed"


def test_manual_reply_delivers_under_finite_and_indefinite_human_takeover_pauses(env):
    # manual_reply itself sets an indefinite pause; the reply must still be sent.
    tid_indef, msg_indef, job_indef = queue_reply(
        env, igsid="1101", request_id="indef", text="indefinite pause reply")
    assert env.store.q1("SELECT automation_paused_forever FROM threads WHERE id=?",
                        (tid_indef,))["automation_paused_forever"] == 1

    # A finite pause replaced manually is equally an exception for manual replies.
    tid_finite, msg_finite, job_finite = queue_reply(
        env, igsid="1102", request_id="finite", text="finite pause reply")
    with env.store.tx() as c:
        set_pause(c, "1102", paused=True, until=env.clock() + 600, now=env.clock())

    assert env.worker.tick() is True
    assert env.worker.tick() is True
    posts = env.meta.posts()
    assert len(posts) == 2
    assert {body["recipient"]["id"] for _, body in posts} == {"1101", "1102"}
    assert job_row(env, job_indef["id"])["status"] == "done"
    assert job_row(env, job_finite["id"])["status"] == "done"
    assert message_row(env, msg_indef["id"])["status"] == "delivered"
    assert message_row(env, msg_finite["id"])["status"] == "delivered"
    assert env.store.q1("SELECT automation_paused_forever FROM threads WHERE id=?",
                        (tid_indef,))["automation_paused_forever"] == 1
    assert env.store.q1("SELECT automation_paused_until FROM threads WHERE id=?",
                        (tid_finite,))["automation_paused_until"] == env.clock() + 600


def test_manual_reply_sends_while_legacy_automation_stays_paused(env):
    add_word(env)
    feed(env, dm_env("гайд", user="1201", mid="dm-paused", ts=int(env.clock() * 1000)))
    assert env.engine.process_inbox() == 1
    legacy = env.store.q1("SELECT * FROM jobs WHERE kind='greet_dm'")
    assert legacy["status"] == "pending"

    now = env.clock()
    tid = env.store.q1("SELECT id FROM threads WHERE contact_id = ?", ("1201",))["id"]
    message = manual_reply(env.store, tid, "manual first", request_id="men", now=now)
    job = env.store.q1("SELECT * FROM jobs WHERE dedupe_key=?", (f"manual_reply:{tid}:men",))
    assert env.store.q1("SELECT automation_paused_forever FROM threads WHERE id=?",
                        (tid,))["automation_paused_forever"] == 1

    assert env.worker.tick() is True
    posts = env.meta.posts()
    assert len(posts) == 1
    assert posts[0][1] == {"recipient": {"id": "1201"}, "message": {"text": "manual first"}}
    assert job_row(env, job["id"])["status"] == "done"
    assert message_row(env, message["id"])["status"] == "delivered"
    held = job_row(env, legacy["id"])
    assert held["status"] == "pending" and held["attempts"] == 0
    assert env.store.q1("SELECT COUNT(*) n FROM flows WHERE igsid='1201'")["n"] == 1


def test_manual_reply_respects_account_pause_and_token_block(env):
    _, message, job = queue_reply(env)
    now = env.clock()
    with env.store.tx() as c:
        env.store.set_state(c, "pause_all_until", now + 100)

    assert env.worker.tick() is False
    assert env.meta.posts() == []
    assert job_row(env, job["id"])["status"] == "pending"
    assert job_row(env, job["id"])["attempts"] == 0
    assert message_row(env, message["id"])["status"] == "queued"

    env.clock.t = now + 101
    with env.store.tx() as c:
        env.store.set_state(c, "token_blocked", True)
    assert env.worker.tick() is False
    assert env.meta.posts() == []

    with env.store.tx() as c:
        env.store.set_state(c, "token_blocked", False)
    assert env.worker.tick() is True
    assert len(env.meta.posts()) == 1
    assert job_row(env, job["id"])["status"] == "done"
    assert message_row(env, message["id"])["status"] == "delivered"


def test_non_agent_product_jobs_are_not_claimed_before_integration(env):
    now = env.clock()
    create_contact(env.store, "1301", {"optin": "in"}, now=now)
    with env.store.tx() as c:
        ensure_contact(c, "1301", action_at=now)
        auto_job = enqueue(
            c, "send_dm", contact_id="1301", dedupe_key="auto:1",
            due_at=now, now=now,
            params={"text": "automation", "buttons": [], "author_type": "automation"},
        )
        run_job = enqueue(
            c, "run_step", contact_id="1301", dedupe_key="auto:run",
            due_at=now, now=now, params={},
        )
        private_job = enqueue(
            c, "send_private", contact_id="1301", dedupe_key="auto:private",
            due_at=now, now=now,
            params={"text": "comment", "buttons": [], "author_type": "automation"},
        )
    before = {jid: tuple(job_row(env, jid)) for jid in (auto_job, run_job, private_job)}
    env.drain()
    assert env.meta.calls == []
    for jid, row in before.items():
        assert tuple(job_row(env, jid)) == row


def test_manual_reply_exception_marks_job_and_message_failed_without_retry(env):
    _, message, job = queue_reply(env)

    def explode(method, path, *, params=None, body=None):
        raise RuntimeError("transport exploded")

    real_call = env.engine.graph._call
    env.engine.graph._call = explode
    assert env.worker.tick() is True
    env.engine.graph._call = real_call

    failed = job_row(env, job["id"])
    assert failed["status"] == "failed" and failed["result"] == "exception"
    assert message_row(env, message["id"])["status"] == "failed"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0

    env.drain()
    assert env.meta.posts() == []
    assert job_row(env, job["id"])["status"] == "failed"
