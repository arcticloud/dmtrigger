"""A sequence step that fails for good ends the subscription with a reason; nothing is sent twice."""
from __future__ import annotations

import sqlite3

import pytest

from dmtrigger import contacts, sequences
from dmtrigger.inbox import set_pause
from dmtrigger.meta import NotSent
from dmtrigger.migrations import ADDED_COLUMNS, casefold
from dmtrigger.sequence_delivery import REASONS
from dmtrigger.store import Store

DAY = 86400
PERSON = "17841400000000001"


def steps(*delays, text="step"):
    return [{"delay_s": delay, "message": {"text": f"{text} {i}"}} for i, delay in enumerate(delays)]


def save(e, spec_steps, *, create=False, active=True):
    return sequences.save_sequence(
        e.store, {"key": "welcome", "name": "Welcome", "active": active, "steps": spec_steps}, create=create)


def enter(e, spec_steps=None):
    save(e, spec_steps or steps(0, 60), create=True)
    with e.store.tx() as c:
        contacts.ensure_contact(c, PERSON, action_at=e.clock())
        return sequences.subscribe(c, key="welcome", contact_id=PERSON, now=e.clock())["id"]


def ended(e):
    row = e.store.q1("SELECT state, reason, next_due_at FROM sequence_subscriptions ORDER BY id DESC")
    return row["state"], row["reason"], row["next_due_at"]


def refuse(e, status, code, sub=None):
    e.meta.next_send.append((status, {"error": {"code": code, "error_subcode": sub}}))


@pytest.mark.parametrize("status, code, sub, reason", [
    (400, 100, None, "rejected"),
    (403, 10, 2534001, "rejected"),
    (400, 190, None, "not_connected"),
    (500, 1, None, "unconfirmed"),
])
def test_refused_send_ends_the_subscription_and_unlocks_editing(env, status, code, sub, reason):
    enter(env)
    refuse(env, status, code, sub)
    env.drain()
    assert ended(env) == ("failed", reason, None)
    env.run_for(300, step=60)
    assert len(env.meta.posts()) == 1
    assert save(env, steps(0, text="edited"))["steps"][0]["message"]["text"] == "edited 0"


def test_unconfirmed_step_is_never_sent_again(env):
    enter(env)
    refuse(env, 500, 2)
    env.drain()
    env.worker.recover()
    env.worker.recover()
    env.run_for(300, step=60)
    assert len(env.meta.posts()) == 1
    assert ended(env) == ("failed", "unconfirmed", None)
    assert env.store.q1("SELECT status FROM jobs WHERE kind='send_dm'")["status"] == "unconfirmed"


def test_crash_during_the_send_ends_the_subscription_on_the_next_start(env):
    enter(env)
    env.worker.tick()                                       # the step queued its send
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending' WHERE kind='send_dm'")
    env.worker.recover()
    env.drain()
    assert ended(env) == ("failed", "unconfirmed", None)
    assert env.meta.posts() == []


def test_window_closed_before_the_step(env):
    enter(env, steps(0, 2 * DAY))
    env.drain()
    assert ended(env)[0] == "active"
    env.clock.advance(2 * DAY)
    env.drain()
    assert ended(env) == ("failed", "window_closed", None)
    assert len(env.meta.posts()) == 1


def test_window_closed_while_a_person_was_answering(env):
    enter(env)
    env.worker.tick()
    with env.store.tx() as c:
        set_pause(c, PERSON, paused=True, until=None, now=env.clock())
    env.drain()
    assert ended(env)[0] == "active"                        # held, not failed
    env.clock.advance(DAY)
    env.drain()
    assert ended(env) == ("failed", "window_closed", None)
    assert env.meta.posts() == []


def test_temporary_errors_keep_the_subscription_active(env):
    enter(env)
    refuse(env, 429, 4)
    env.drain()
    assert ended(env)[:2] == ("active", None)
    with pytest.raises(sequences.SequenceError):
        save(env, steps(0, text="edited"))
    env.run_for(3 * 3600, step=300)
    assert ended(env)[:2] == ("done", None)
    assert len(env.meta.posts()) == 3                       # the refused one, its repeat and the second step


def test_retries_that_run_out_end_the_subscription(env):
    enter(env)

    def offline(*args):
        raise NotSent("ConnectionRefusedError")

    env.engine.graph.transport = offline
    env.drain()
    assert ended(env)[0] == "active"
    env.run_for(3600, step=60)
    assert ended(env) == ("failed", "not_sent", None)


def test_sequence_turned_off_before_the_step(env):
    enter(env, steps(60))
    save(env, steps(60), active=False)
    env.run_for(120, step=60)
    assert ended(env) == ("failed", "sequence_off", None)
    assert env.meta.posts() == []


def test_sequence_turned_off_while_the_message_was_on_its_way(env):
    enter(env)
    transport = env.engine.graph.transport

    def turn_off(*args):
        save(env, steps(0, 60), active=False)
        return transport(*args)

    env.engine.graph.transport = turn_off
    env.drain()
    assert ended(env) == ("failed", "sequence_off", None)
    assert len(env.meta.posts()) == 1


def test_stop_and_unsubscribe_stay_cancelled(env):
    enter(env)
    env.worker.tick()
    with env.store.tx() as c:
        contacts.set_consent(c, PERSON, "out", now=env.clock())
    env.worker.recover()
    env.drain()
    assert ended(env) == ("cancelled", None, None)
    assert env.meta.posts() == []


def test_the_person_can_be_added_again(env):
    first = enter(env)
    refuse(env, 400, 100)
    env.drain()
    with env.store.tx() as c:
        again = sequences.subscribe(c, key="welcome", contact_id=PERSON, now=env.clock())
    assert again["id"] != first
    env.run_for(120, step=60)
    assert ended(env)[0] == "done"


def test_old_database_with_stuck_subscriptions_recovers_once(env):
    """Rows as the previous version left them: no reason column, a dead job, an active subscription."""
    sub = enter(env)
    refuse(env, 400, 100)
    env.drain()
    path = env.store.path
    env.store.close()
    con = sqlite3.connect(path)
    con.create_function("casefold", 1, casefold)
    con.execute("ALTER TABLE sequence_subscriptions DROP COLUMN reason")
    con.execute("UPDATE sequence_subscriptions SET state='active', next_due_at=1")
    con.executemany(
        "INSERT INTO contacts (igsid, last_user_action_at) VALUES (?, ?)", [("901", env.clock()), ("902", 1.0)])
    con.executemany(
        "INSERT INTO sequence_subscriptions (id, sequence_key, contact_id, state, next_step, created_at) "
        "VALUES (?, 'welcome', ?, ?, 0, 1)",
        [(91, "901", "active"), (92, "902", "active"), (93, "902", "cancelled")])
    con.executemany(
        "INSERT INTO jobs (contact_id, kind, due_at, status, dedupe_key, created_at, updated_at) "
        "VALUES (?, 'sequence_step', 1e12, ?, ?, 1, 1)",
        [("901", "pending", "sequence:91:step:0"), ("902", "failed", "sequence:92:step:0")])
    con.commit()
    con.close()

    env.worker.db = env.engine.db = env.store = Store(path)
    env.worker.recover()
    rows = {r["id"]: (r["state"], r["reason"])
            for r in env.store.q("SELECT id, state, reason FROM sequence_subscriptions")}
    assert rows == {sub: ("failed", "rejected"), 91: ("active", None), 92: ("failed", "window_closed"),
                    93: ("cancelled", None)}
    env.worker.recover()
    assert rows == {r["id"]: (r["state"], r["reason"])
                    for r in env.store.q("SELECT id, state, reason FROM sequence_subscriptions")}
    env.drain()
    assert len(env.meta.posts()) == 1


def test_added_columns_exist_after_reopening(tmp_path):
    for _ in range(2):
        store = Store(tmp_path / "a.db")
        for table, column, _kind in ADDED_COLUMNS:
            assert column in {r["name"] for r in store.q(f"PRAGMA table_info({table})")}
        store.close()


def test_every_reason_is_documented():
    from pathlib import Path

    text = (Path(__file__).parents[1] / "docs" / "openapi.yaml").read_text(encoding="utf-8")
    for reason in REASONS:
        assert f"- {reason}\n" in text
