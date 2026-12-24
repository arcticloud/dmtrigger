"""Legacy STOP/opt-out ingress and delivery guards."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from dmtrigger import admin
from dmtrigger.contacts import create_contact, delete_contact, get_contact, set_consent
from dmtrigger.events import DirectText
from dmtrigger.meta import NotSent, Result

from conftest import IG, USER, comment_env, dm_env, feed, make_spec, postback_env


def add_word(e, **kw):
    return admin.word_add(e.store, make_spec(**kw), now=e.clock())


def set_limits(e, **kw):
    lim = replace(e.engine.lim, **kw)
    e.engine.lim = lim
    e.worker.lim = lim


def stop_dm(text="STOP", user="7001", mid="stop1", ts=None):
    return dm_env(text, user=user, mid=mid,
                  ts=ts if ts is not None else int((1_800_000_000.0 - 3600) * 1000))


def contact_row(e, user):
    return e.store.q1(
        "SELECT c.igsid, c.username, c.first_name, c.email, c.deleted_at, c.last_user_action_at, "
        "o.optin, o.updated_at "
        "FROM contacts c LEFT JOIN contact_optins o ON o.contact_id=c.igsid WHERE c.igsid=?",
        (user,))


def inbound_messages(e, user):
    return e.store.q(
        "SELECT m.external_id, m.direction, m.author_type, m.text, m.status, m.created_at "
        "FROM messages m JOIN threads t ON t.id=m.thread_id WHERE t.contact_id=? ORDER BY m.id",
        (user,))


def flow_rows(e, user=None):
    if user is None:
        return e.store.q("SELECT * FROM flows ORDER BY id")
    return e.store.q("SELECT * FROM flows WHERE igsid=? ORDER BY id", (user,))


def job_rows(e, flow_id=None):
    if flow_id is None:
        return e.store.q("SELECT * FROM jobs ORDER BY id")
    return e.store.q("SELECT * FROM jobs WHERE flow_id=? ORDER BY id", (flow_id,))


def greeting_payload(e, index=0):
    body = e.meta.posts()[index][1]
    return body["message"]["attachment"]["payload"]["buttons"][0]["payload"]


@pytest.mark.parametrize("text", ["STOP", "стоп", "  СТОП \n"])
def test_stop_webhook_records_exact_dm_and_opts_out_atomically(env, text):
    add_word(env, key="stopword", word="стоп")
    env.clock.t = 1_800_000_000.0
    old = env.clock.t - 3600
    envelope = stop_dm(text=text, user="7001", mid="stop1", ts=int(old * 1000))
    feed(env, envelope)
    # A second event with the same Meta mid must be ignored even if the raw body differs.
    feed(env, dm_env("STOP", user="7001", mid="stop1", ts=int(env.clock.t * 1000)))

    env.drain()
    assert env.meta.calls == []
    assert flow_rows(env) == [] and job_rows(env) == []
    row = contact_row(env, "7001")
    assert row["optin"] == "out"
    assert row["updated_at"] == env.clock.t          # consent uses current clock, not the DM time
    assert row["last_user_action_at"] == old         # contact action keeps the original DM time
    msgs = inbound_messages(env, "7001")
    assert len(msgs) == 1
    assert tuple(msgs[0]) == ("dm:stop1", "in", "contact", text.strip(), "received", env.clock.t)
    assert env.store.q1("SELECT COUNT(*) n FROM seen_events WHERE key='mid:stop1'")["n"] == 1
    assert env.store.q1("SELECT COUNT(*) n FROM threads WHERE contact_id='7001'")["n"] == 1


def test_stop_webhook_with_control_whitespace_strips_transcript_and_keeps_raw(env):
    add_word(env, key="stopword", word="стоп")
    env.clock.t = 1_800_000_000.0
    old = env.clock.t - 3600
    raw_text = "\x0bSTOP\x1c"
    raw = json.dumps(stop_dm(text=raw_text, user="7005", mid="stop-ctrl", ts=int(old * 1000)),
                     ensure_ascii=False).encode("utf-8")
    assert json.loads(raw.decode("utf-8"))["entry"][0]["messaging"][0]["message"]["text"] == raw_text
    assert b"\\u000bSTOP\\u001c" in raw
    assert env.engine.ingest(raw) is True
    assert env.engine.ingest(raw) is False                    # exact duplicate webhook body
    raw_other = json.dumps(stop_dm(text="\x1cSTOP\x0b", user="7005", mid="stop-ctrl",
                                   ts=int(env.clock.t * 1000)),
                           ensure_ascii=False).encode("utf-8")
    assert env.engine.ingest(raw_other) is True               # same Meta mid, different padding

    env.drain()
    assert env.meta.calls == []
    assert flow_rows(env) == [] and job_rows(env) == []
    row = contact_row(env, "7005")
    assert row["optin"] == "out" and row["username"] is None
    assert row["updated_at"] == env.clock.t
    assert row["last_user_action_at"] == old
    msgs = inbound_messages(env, "7005")
    assert [(m["external_id"], m["text"], m["created_at"]) for m in msgs] == [
        ("dm:stop-ctrl", "STOP", env.clock.t)]
    inbox = env.store.q("SELECT body, processed_at, error FROM inbox ORDER BY id")
    assert len(inbox) == 2
    assert bytes(inbox[0]["body"]) == raw and bytes(inbox[1]["body"]) == raw_other
    assert all(r["processed_at"] == env.clock.t and r["error"] is None for r in inbox)
    assert env.store.q1("SELECT COUNT(*) n FROM seen_events WHERE key='mid:stop-ctrl'")["n"] == 1


def test_stop_engine_with_oversized_surrounding_whitespace_persists_stripped_command(env):
    add_word(env, key="stopword", word="стоп")
    env.clock.t = 1_800_000_000.0
    old = env.clock.t - 120
    text = (" \t\n" * 1600) + "сТоП" + ("\x0b\x1c " * 800)
    assert len(text) > 4096 and text.strip() == "сТоП"
    env.engine.handle(DirectText("stop-big", "7006", text, old))

    assert env.meta.calls == []
    assert flow_rows(env) == [] and job_rows(env) == []
    row = contact_row(env, "7006")
    assert row["optin"] == "out" and row["updated_at"] == env.clock.t
    assert row["last_user_action_at"] == old
    msgs = inbound_messages(env, "7006")
    assert [(m["external_id"], m["text"]) for m in msgs] == [("dm:stop-big", "сТоП")]
    assert env.store.q1("SELECT COUNT(*) n FROM seen_events WHERE key='mid:stop-big'")["n"] == 1


def test_stop_from_unknown_contact_creates_live_contact_optin_transcript_and_opts_out(env):
    env.clock.t = 1_800_000_000.0
    feed(env, dm_env("STOP", user="7002", mid="stop-unknown", ts=int(env.clock.t * 1000)))
    env.drain()
    row = contact_row(env, "7002")
    assert row is not None and row["deleted_at"] is None
    assert row["optin"] == "out" and row["updated_at"] == env.clock.t
    msgs = inbound_messages(env, "7002")
    assert [(m["external_id"], m["text"]) for m in msgs] == [("dm:stop-unknown", "STOP")]
    assert flow_rows(env) == [] and env.meta.posts() == []


def test_stop_from_already_opted_out_contact_is_recorded_without_backdating_consent(env):
    env.clock.t = 1_800_000_000.0
    create_contact(env.store, "7003", {"username": "out", "optin": "out"}, now=env.clock.t - 500)
    feed(env, dm_env("стоп", user="7003", mid="stop-out",
                     ts=int((env.clock.t - 60) * 1000)))
    env.drain()
    row = contact_row(env, "7003")
    assert row["optin"] == "out" and row["updated_at"] == env.clock.t - 500
    assert row["last_user_action_at"] == env.clock.t - 60
    msgs = inbound_messages(env, "7003")
    assert len(msgs) == 1 and msgs[0]["text"] == "стоп"
    assert flow_rows(env) == [] and env.meta.posts() == []


def test_stop_never_resurrects_or_unredacts_a_tombstone(env):
    env.clock.t = 1_800_000_000.0
    create_contact(env.store, "7004", {"username": "gone", "first_name": "G",
                                       "email": "g@example.com", "optin": "in"},
                   now=env.clock.t - 1000)
    assert delete_contact(env.store, "7004", now=env.clock.t - 200) is True
    dead_at = contact_row(env, "7004")["deleted_at"]

    feed(env, dm_env("STOP", user="7004", mid="stop-dead",
                     ts=int(env.clock.t * 1000)))
    env.drain()

    row = contact_row(env, "7004")
    assert row["deleted_at"] == dead_at
    assert (row["username"], row["first_name"], row["email"]) == (None, None, None)
    assert get_contact(env.store, "7004") is None
    assert inbound_messages(env, "7004") == []
    assert env.store.q1("SELECT COUNT(*) n FROM threads WHERE contact_id='7004'")["n"] == 0
    assert env.store.q1("SELECT optin FROM contact_optins WHERE contact_id='7004'")["optin"] == "in"
    assert flow_rows(env) == [] and env.meta.posts() == []


def test_opt_out_blocks_comment_dm_postback_and_old_buttons_until_new_opt_in(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7010"
    feed(env, comment_env("гайд", cid="c-old", user=user, media="m-old"))
    env.run_for(10)
    assert len(env.meta.posts()) == 2
    payload = greeting_payload(env)
    old_flow = flow_rows(env, user)[0]
    assert old_flow["state"] == "greeted"

    feed(env, dm_env("STOP", user=user, mid="stop-mid", ts=int(env.clock.t * 1000)))
    env.drain()
    assert flow_rows(env, user)[0]["state"] == "cancelled"
    assert env.store.q1("SELECT optin FROM contact_optins WHERE contact_id=?", (user,))["optin"] == "out"
    posts_after_stop = len(env.meta.posts())
    calls_after_stop = len(env.meta.calls)

    feed(env, comment_env("гайд", cid="c-new", user=user, media="m-new"))
    feed(env, dm_env("гайд", user=user, mid="dm-blocked", ts=int(env.clock.t * 1000)))
    feed(env, postback_env(payload, user=user, mid="pb-blocked", ts=int(env.clock.t * 1000)))
    env.run_for(30)
    assert len(flow_rows(env, user)) == 1
    assert len(env.meta.posts()) == posts_after_stop
    assert len(env.meta.calls) == calls_after_stop
    assert all(j["status"] == "done" for j in job_rows(env, old_flow["id"]))

    with env.store.tx() as c:
        set_consent(c, user, "in", now=env.clock.t)
    assert flow_rows(env, user)[0]["state"] == "cancelled"   # cancelled work is never revived
    feed(env, postback_env(payload, user=user, mid="pb-old-after-in", ts=int(env.clock.t * 1000)))
    env.run_for(30)
    assert len(env.meta.posts()) == posts_after_stop

    feed(env, dm_env("гайд", user=user, mid="dm-new", ts=int(env.clock.t * 1000)))
    env.drain()
    flows = flow_rows(env, user)
    assert len(flows) == 2 and flows[0]["state"] == "cancelled"
    assert flows[1]["id"] > flows[0]["id"] and flows[1]["state"] == "greeted"
    assert len(env.meta.posts()) == posts_after_stop + 1


def test_opted_out_comment_skips_caption_lookup_and_reconcile_uses_same_guard(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7020"
    create_contact(env.store, user, {"username": "out", "optin": "out"}, now=env.clock.t)
    # Typo only matchable through the reel caption; an opted-out contact must not trigger the GET.
    feed(env, comment_env("гайдд", cid="c-typo", user=user, media="m-unbound"))
    env.run_for(5)
    assert env.meta.calls == []
    assert flow_rows(env, user) == []

    ts = datetime.fromtimestamp(env.clock.t - 600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    env.engine.graph.recent_media = lambda limit: Result("ok", 200, data={
        "data": [{"id": "m-reconcile", "timestamp": ts}]})
    env.engine.graph.media_comments = lambda media_id, after=None, limit=50: Result("ok", 200, data={
        "data": [{"id": "c-reconcile", "text": "гайд", "timestamp": ts,
                  "from": {"id": user, "username": "out"}}]})
    env.engine.reconcile()
    assert flow_rows(env, user) == []
    assert env.store.q1("SELECT COUNT(*) n FROM comment_claims")["n"] == 0
    assert job_rows(env) == []


def test_schedule_catchups_rechecks_opt_out_inside_transaction(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7030"
    # Build a real refused comment flow, then bypass cancellation to model a candidate that
    # became ineligible while waiting for the catch-up transaction.
    env.meta.next_send = [(400, {"error": {"code": 100, "error_subcode": 2534001}})]
    feed(env, comment_env("гайд", cid="c-refused", user=user, media="m-refused"))
    env.run_for(10)
    flow = flow_rows(env, user)[0]
    assert flow["state"] == "refused" and flow["catchup_at"] is None
    with env.store.tx() as c:
        c.execute("INSERT INTO contact_optins (contact_id, optin, updated_at) VALUES (?, 'out', ?)",
                  (user, env.clock.t))
    env.clock.advance(16 * 60)
    assert env.engine.schedule_catchups() == 0
    flow = flow_rows(env, user)[0]
    assert flow["catchup_at"] is None
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE kind='greet_catchup'")["n"] == 0
    assert env.store.get_state("catchup_next_due") is None


def test_stop_during_pacing_sleep_cancels_pending_job_before_claim(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    set_limits(env, sends_min_gap_s=100, reconcile_every_s=0)
    user = "7040"
    feed(env, dm_env("гайд", user=user, mid="dm-sleep", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    env.worker._last_send = env.clock.t

    def sleep(_gap):
        feed(env, dm_env("STOP", user=user, mid="stop-sleep", ts=int(env.clock.t * 1000)))
        env.engine.process_inbox()
        env.clock.advance(100)

    env.worker._sleep = sleep
    assert env.worker.tick() is True
    assert env.meta.calls == []
    flow = flow_rows(env, user)[0]
    jobs = job_rows(env, flow["id"])
    assert flow["state"] == "cancelled"
    assert len(jobs) == 1 and jobs[0]["kind"] == "greet_dm" and jobs[0]["status"] == "cancelled"
    assert [m["external_id"] for m in inbound_messages(env, user)] == ["dm:dm-sleep", "dm:stop-sleep"]
    assert contact_row(env, user)["optin"] == "out"


def test_inflight_send_keeps_audit_but_opt_out_then_reopt_in_suppresses_continuation(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7050"
    feed(env, comment_env("гайд", cid="c-inflight", user=user, media="m-inflight"))
    env.engine.process_inbox()
    real = env.meta.__call__
    fired = {"n": 0}

    def transport(method, url, headers, body):
        if method == "POST" and fired["n"] == 0:
            fired["n"] += 1
            feed(env, dm_env("STOP", user=user, mid="stop-inflight", ts=int(env.clock.t * 1000)))
            env.engine.process_inbox()
            with env.store.tx() as c:
                set_consent(c, user, "in", now=env.clock.t)
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.run_for(60)
    assert fired["n"] == 1
    assert len(env.meta.posts()) == 1                       # in-flight send cannot be recalled
    flow = flow_rows(env, user)[0]
    assert flow["state"] == "cancelled"
    jobs = job_rows(env, flow["id"])
    assert [(j["kind"], j["status"]) for j in jobs] == [("greet_comment", "done")]
    sends = env.store.q("SELECT job_id, kind, ok FROM sends WHERE job_id=?", (jobs[0]["id"],))
    assert [(s["kind"], s["ok"]) for s in sends] == [("greet_comment", 1)]
    assert contact_row(env, user)["optin"] == "in"
    assert [m["text"] for m in inbound_messages(env, user)] == ["\u0433\u0430\u0439\u0434", "STOP"]

    # A later eligible event may create new work, but the cancelled flow stays cancelled.
    feed(env, dm_env("гайд", user=user, mid="dm-after-in", ts=int(env.clock.t * 1000)))
    env.drain()
    flows = flow_rows(env, user)
    assert len(flows) == 2 and flows[0]["state"] == "cancelled" and flows[1]["state"] == "greeted"
    assert len(env.meta.posts()) == 2


def test_inflight_send_rate_limit_after_opt_out_keeps_audit_and_pause_but_not_requeue(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7051"
    feed(env, dm_env("гайд", user=user, mid="dm-rl", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    real = env.meta.__call__

    def transport(method, url, headers, body):
        if method == "POST":
            feed(env, dm_env("STOP", user=user, mid="stop-rl", ts=int(env.clock.t * 1000)))
            env.engine.process_inbox()
            with env.store.tx() as c:
                set_consent(c, user, "in", now=env.clock.t)
            return 429, {}, b'{"error":{"code":4}}'
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.drain()
    flow = flow_rows(env, user)[0]
    jobs = job_rows(env, flow["id"])
    assert flow["state"] == "cancelled"
    assert len(jobs) == 1 and jobs[0]["status"] == "cancelled"
    assert "suppressed" in jobs[0]["result"]
    assert env.store.q1("SELECT COUNT(*) n FROM sends WHERE job_id=?", (jobs[0]["id"],))["n"] == 1
    assert env.store.get_state("pause_all_until") > env.clock.t
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0


def test_inflight_ambiguous_send_stays_unconfirmed_with_audit_when_flow_cancelled(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7052"
    feed(env, dm_env("гайд", user=user, mid="dm-unconf", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    real = env.meta.__call__

    def transport(method, url, headers, body):
        if method == "POST":
            feed(env, dm_env("STOP", user=user, mid="stop-unconf", ts=int(env.clock.t * 1000)))
            env.engine.process_inbox()
            return 500, {}, b'{"error":{"code":1}}'
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.run_for(60)
    flow = flow_rows(env, user)[0]
    jobs = job_rows(env, flow["id"])
    assert flow["state"] == "cancelled"
    assert len(jobs) == 1 and jobs[0]["status"] == "unconfirmed"
    assert env.store.q1("SELECT COUNT(*) n FROM sends WHERE job_id=?", (jobs[0]["id"],))["n"] == 1
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0


def _prepare_follow_check(env, user):
    set_limits(env, follow_gate=True)
    add_word(env)
    env.clock.t = 1_800_000_000.0
    feed(env, dm_env("гайд", user=user, mid="dm-check", ts=int(env.clock.t * 1000)))
    env.run_for(10)
    assert len(env.meta.posts()) == 1
    payload = greeting_payload(env)
    feed(env, postback_env(payload, user=user, mid="pb-check", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    job = env.store.q1("SELECT * FROM jobs WHERE kind='check' ORDER BY id DESC LIMIT 1")
    assert job is not None and job["status"] == "pending"
    env.clock.t = max(env.clock.t, job["due_at"])
    return flow_rows(env, user)[0]


def test_inflight_retryable_check_result_is_not_requeued_after_opt_out_and_reopt_in(env):
    user = "7060"
    flow = _prepare_follow_check(env, user)
    real = env.meta.__call__
    fired = {"n": 0}

    def transport(method, url, headers, body):
        if method == "GET" and "is_user_follow_business" in url:
            fired["n"] += 1
            feed(env, dm_env("STOP", user=user, mid="stop-check", ts=int(env.clock.t * 1000)))
            env.engine.process_inbox()
            with env.store.tx() as c:
                set_consent(c, user, "in", now=env.clock.t)
            raise NotSent("down")
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.worker.tick()
    job = env.store.q1("SELECT * FROM jobs WHERE flow_id=? AND kind='check' ORDER BY id DESC LIMIT 1",
                       (flow["id"],))
    assert fired["n"] == 1
    assert flow_rows(env, user)[0]["state"] == "cancelled"
    assert job["status"] == "cancelled"
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE flow_id=? AND status='pending'",
                        (flow["id"],))["n"] == 0
    env.run_for(120)
    assert fired["n"] == 1 and len(env.meta.posts()) == 1


def test_inflight_check_exception_is_cancelled_not_requeued_after_opt_out_and_reopt_in(env):
    user = "7061"
    flow = _prepare_follow_check(env, user)
    real = env.meta.__call__
    fired = {"n": 0}

    def transport(method, url, headers, body):
        if method == "GET" and "is_user_follow_business" in url:
            fired["n"] += 1
            feed(env, dm_env("STOP", user=user, mid="stop-check-exc", ts=int(env.clock.t * 1000)))
            env.engine.process_inbox()
            with env.store.tx() as c:
                set_consent(c, user, "in", now=env.clock.t)
            raise RuntimeError("transport exploded")
        return real(method, url, headers, body)

    env.engine.graph.transport = transport
    env.worker.tick()
    job = env.store.q1("SELECT * FROM jobs WHERE flow_id=? AND kind='check' ORDER BY id DESC LIMIT 1",
                       (flow["id"],))
    assert fired["n"] == 1
    assert flow_rows(env, user)[0]["state"] == "cancelled"
    assert job["status"] == "cancelled" and job["result"] == "exception"
    env.run_for(120)
    assert fired["n"] == 1 and len(env.meta.posts()) == 1


def test_recover_cancels_suppressed_sending_read_and_keeps_inflight_send_unconfirmed_with_audit(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    feed(env, dm_env("гайд", user="7070", mid="dm-rec-read", ts=int(env.clock.t * 1000)))
    feed(env, dm_env("гайд", user="7071", mid="dm-rec-send", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    read_job = env.store.q1("SELECT id FROM jobs WHERE flow_id IN (SELECT id FROM flows WHERE igsid='7070')")
    send_job = env.store.q1("SELECT id FROM jobs WHERE flow_id IN (SELECT id FROM flows WHERE igsid='7071')")
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET kind='check', status='sending', attempts=1 WHERE id=?", (read_job["id"],))
        c.execute("UPDATE jobs SET status='sending', attempts=1 WHERE id=?", (send_job["id"],))
        set_consent(c, "7070", "out", now=env.clock.t)
        set_consent(c, "7070", "in", now=env.clock.t)
        set_consent(c, "7071", "out", now=env.clock.t)
        set_consent(c, "7071", "in", now=env.clock.t)

    assert env.worker.recover() == 1
    rj = env.store.q1("SELECT status, result FROM jobs WHERE id=?", (read_job["id"],))
    sj = env.store.q1("SELECT status, result FROM jobs WHERE id=?", (send_job["id"],))
    assert rj["status"] == "cancelled"
    assert sj["status"] == "unconfirmed" and sj["result"] == "crash during send"
    assert env.store.q1("SELECT COUNT(*) n FROM sends WHERE job_id=?", (send_job["id"],))["n"] == 1
    assert flow_rows(env, "7070")[0]["state"] == "cancelled"
    assert flow_rows(env, "7071")[0]["state"] == "cancelled"
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0


def test_direct_run_job_preflight_blocks_cancelled_flow_without_network(env):
    add_word(env)
    env.clock.t = 1_800_000_000.0
    user = "7080"
    feed(env, dm_env("гайд", user=user, mid="dm-direct", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    flow = flow_rows(env, user)[0]
    job_id = job_rows(env, flow["id"])[0]["id"]
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1 WHERE id=?", (job_id,))
        set_consent(c, user, "out", now=env.clock.t)
        set_consent(c, user, "in", now=env.clock.t)
    job = env.store.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    assert env.meta.calls == []
    assert env.engine.run_job(job) is None
    assert env.meta.calls == []
    assert env.store.q1("SELECT status FROM jobs WHERE id=?", (job_id,))["status"] == "cancelled"
    assert env.store.q1("SELECT COUNT(*) n FROM sends")["n"] == 0
    assert flow_rows(env, user)[0]["state"] == "cancelled"


@pytest.mark.parametrize("text", ["START", "start!", "Подписаться"])
def test_only_the_person_comes_back_after_stop(env, text):
    add_word(env)
    feed(env, stop_dm("stop", user=USER))
    env.drain()
    assert get_contact(env.store, USER)["optin"] == "out"
    feed(env, dm_env("please start it now", user=USER, mid="no", ts=int(env.clock() * 1000)))
    env.drain()
    assert get_contact(env.store, USER)["optin"] == "out"
    feed(env, dm_env(text, user=USER, mid="back", ts=int(env.clock() * 1000)))
    env.drain()
    assert get_contact(env.store, USER)["optin"] == "in"
