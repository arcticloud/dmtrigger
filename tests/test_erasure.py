"""DELETE /contacts/{id}?erase=true: nothing personal stays, numbers do."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import IG, USER, comment_env, dm_env, feed, make_spec, postback_env
from test_api_contacts import auth, request, running, token
from test_inbox_list import GRAPH

from dmtrigger import analytics
from dmtrigger.admin import word_add
from dmtrigger.broadcasts import get_broadcast, save_broadcast, schedule_broadcast
from dmtrigger.contact_attributes import save_field, save_tag, set_field, set_tag
from dmtrigger.contacts import contact_hash, create_contact, delete_contact, get_contact, set_consent
from dmtrigger.erasure import erase_contact
from dmtrigger.flow_defs import publish, save_flow
from dmtrigger.inbox import add_note, list_threads, manual_reply
from dmtrigger.sequences import save_sequence, subscribe

OTHER = "555000111"
SECRETS = (USER, "secret.user", "SecretName", "secret@example.com", "SECRET")


def everything(store) -> str:
    tables = [r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type='table'")]
    rows = [tuple(bytes(v).decode() if isinstance(v, bytes) else v for v in row)
            for table in tables for row in store.q(f"SELECT * FROM {table}")]
    return repr(rows)


def now_ms(env) -> int:
    return int(env.clock.t * 1000)


def dm(env, text, mid, user=USER):
    feed(env, dm_env(text, mid=mid, user=user, ts=now_ms(env)))
    env.drain()


def publish_graph(env):
    save_flow(env.store, GRAPH, create=True, now=1.0)
    publish(env.store, "price", now=2.0)


def numbers(env):
    now = env.clock.t
    stats = analytics.overview(env.store, since=0, until=now + 1)
    buckets = analytics.timeseries(env.store, since=now - 86400, until=now + 1)
    jobs = env.store.q1("SELECT COUNT(*) n FROM jobs")["n"]
    sends = env.store.q1("SELECT COUNT(*) n FROM sends")["n"]
    words = env.store.q1("SELECT COUNT(*) n FROM flows")["n"]
    return stats, buckets, jobs, sends, words


def fill(env):
    """One person with data in every place that stores some."""
    store = env.store
    word_add(store, make_spec())
    publish_graph(env)
    save_tag(store, "vip", "VIP", create=True)
    save_field(store, "city", "City", "text", create=True)
    save_sequence(store, {"key": "news", "name": "News", "steps": [
        {"delay_s": 3600, "message": {"text": "step"}}]}, create=True)
    for user in (USER, OTHER):
        feed(env, comment_env("гайд", cid="c" + user[-1], user=user, username="secret.user" if user == USER else "other"))
        env.drain()
        dm(env, "price SECRET" if user == USER else "price", "m" + user[-1], user)
        feed(env, postback_env("dmtrigger:1:x:SECRET" if user == USER else "menu", user=user, mid=None, ts=now_ms(env)))
        env.drain()
        with store.tx() as c:
            set_consent(c, user, "in", now=env.clock.t)
            set_tag(c, user, "vip", present=True, now=env.clock.t)
            set_field(c, user, "city", "SECRET" if user == USER else "Paris", now=env.clock.t)
            subscribe(c, key="news", contact_id=user, now=env.clock.t)
    broadcast = save_broadcast(store, {"name": "All", "message": {"text": "Sale"}}, now=env.clock.t)["id"]
    schedule_broadcast(store, broadcast, at=env.clock.t, now=env.clock.t)
    env.drain()
    with store.tx() as c:
        c.execute("UPDATE contacts SET first_name='SecretName', email='secret@example.com' WHERE igsid=?", (USER,))
        analytics.record(c, "owner_alert", at=env.clock.t, contact_id=USER, event_key="alert",
                         meta={"code": "flow_notification", "text": "SECRET wrote"})
        alert = c.execute("SELECT id FROM events WHERE event_key='alert'").fetchone()[0]
        c.execute("INSERT INTO jobs (kind, due_at, dedupe_key, params, created_at, updated_at) "
                  "VALUES ('owner_alert', 1, ?, '{\"text\":\"SECRET wrote\"}', 1, 1)", (f"owner_alert:{alert}",))
        store.set_state(c, "refusals", [[env.clock.t, USER], [env.clock.t, OTHER]])
    thread = next(t["id"] for t in list_threads(store) if t["contact_id"] == USER)
    add_note(store, thread, "SECRET note", now=env.clock.t)
    manual_reply(store, thread, "SECRET answer", request_id="r1", now=env.clock.t)
    return broadcast


def test_erasure_leaves_nothing_personal_and_keeps_numbers(env):
    broadcast = fill(env)
    before, stats = numbers(env), get_broadcast(env.store, broadcast)["stats"]
    assert stats["recipients"] == 2
    assert before[0]["runs"] == 2 and before[0]["delivered"] >= 4
    assert before[1][-1]["new_contacts"] == 2
    dump = everything(env.store)
    assert all(secret in dump for secret in SECRETS)
    other_before = get_contact(env.store, OTHER)

    assert erase_contact(env.store, USER, now=env.clock.t) is True

    dump = everything(env.store)
    assert [secret for secret in SECRETS if secret in dump] == []
    for path in Path(env.store.path).parent.glob("t.db*"):
        raw = path.read_bytes()
        assert [secret for secret in SECRETS if secret.encode() in raw] == [], path.name
    assert numbers(env) == before
    assert get_broadcast(env.store, broadcast)["stats"] == stats
    assert env.store.q("PRAGMA foreign_key_check") == []
    assert env.store.q("SELECT 1 FROM jobs WHERE status='pending' AND contact_id IS NULL AND flow_id IS NULL "
                       "AND kind<>'broadcast_fanout'") == []
    assert get_contact(env.store, USER) is None
    assert get_contact(env.store, OTHER) == other_before
    assert [t["contact_id"] for t in list_threads(env.store)] == [OTHER]
    assert env.store.get_state("refusals") == [[env.clock.t, "erased"], [env.clock.t, OTHER]]
    sent = len(env.meta.posts())
    env.run_for(7200, step=600)
    assert all(USER not in json.dumps(post) for post in env.meta.posts()[sent:])
    assert erase_contact(env.store, USER, now=env.clock.t) is False


def test_erased_person_starts_from_zero(env):
    publish_graph(env)
    dm(env, "price", "m1")
    erase_contact(env.store, USER, now=env.clock.t)
    env.clock.advance(60)
    dm(env, "price", "m2")
    (thread,) = list_threads(env.store)
    assert thread["last_message"]["text"] == "It costs 10"
    assert get_contact(env.store, USER)["optin"] == "unknown"
    assert env.store.q1("SELECT COUNT(*) n FROM messages")["n"] == 2
    assert analytics.overview(env.store, since=0, until=env.clock.t + 1)["runs"] == 2


@pytest.mark.parametrize("deleted_first", [False, True])
def test_stop_survives_erasure_as_a_hash(env, deleted_first):
    publish_graph(env)
    dm(env, "STOP", "m1")
    if deleted_first:
        delete_contact(env.store, USER, now=env.clock.t)
    for _ in range(2):                       # erased, came back, erased again
        erase_contact(env.store, USER, now=env.clock.t)
        assert USER not in everything(env.store)
        assert [tuple(r) for r in env.store.q("SELECT * FROM erased_contacts")] == [
            (contact_hash(USER), env.clock.t, 1)]
        env.clock.advance(60)
        dm(env, "price", f"m{env.clock.t}")
        assert get_contact(env.store, USER)["optin"] == "out"
        assert env.meta.posts() == []
    # an explicit opt-in ends the STOP for good
    with env.store.tx() as c:
        set_consent(c, USER, "in", now=env.clock.t)
    erase_contact(env.store, USER, now=env.clock.t)
    env.clock.advance(60)
    dm(env, "price", "last")
    assert len(env.meta.posts()) == 1


def test_events_from_before_the_erasure_are_ignored(env):
    word_add(env.store, make_spec())
    publish_graph(env)
    feed(env, comment_env("гайд", at=int(env.clock.t)))
    env.drain()
    old = env.clock.t
    env.clock.advance(10)
    erase_contact(env.store, USER, now=env.clock.t)
    sent = len(env.meta.posts())
    # the same comment polled again, another old one, a late DM and a late press
    feed(env, {**comment_env("гайд", at=int(old)), "again": 1})
    feed(env, comment_env("nothing special", cid="c2", at=int(old)))
    feed(env, dm_env("price", ts=int(old * 1000)))
    feed(env, postback_env("menu", mid=None, ts=int(old * 1000)))
    env.drain()
    assert len(env.meta.posts()) == sent
    assert get_contact(env.store, USER) is None
    assert env.store.q("SELECT 1 FROM seen_events WHERE key LIKE 'pb:%'") == []
    # a late STOP still counts
    feed(env, dm_env("стоп", mid="late", ts=int(old * 1000)))
    env.drain()
    assert env.store.q1("SELECT opted_out FROM erased_contacts")["opted_out"] == 1


def test_new_comment_after_erasure_works(env):
    word_add(env.store, make_spec())
    feed(env, comment_env("гайд", at=int(env.clock.t)))
    env.drain()
    erase_contact(env.store, USER, now=env.clock.t)
    env.clock.advance(60)
    sent = len(env.meta.posts())
    feed(env, comment_env("гайд", cid="c2", at=int(env.clock.t)))
    env.drain()
    assert len(env.meta.posts()) == sent + 1


@pytest.mark.parametrize("legacy", [False, True])
def test_erasure_during_a_send_does_not_bring_the_person_back(env, legacy):
    word_add(env.store, make_spec()) if legacy else publish_graph(env)
    original = type(env.meta).__call__

    class Erasing(type(env.meta)):
        def __call__(self, method, *args):
            if method == "POST":
                erase_contact(env.store, USER, now=env.clock.t)
            return original(self, method, *args)

    env.meta.__class__ = Erasing
    dm(env, "гайд" if legacy else "price", "m1")
    env.run_for(5)
    assert len(env.meta.posts()) == 1
    assert USER not in everything(env.store)
    assert [r["status"] for r in env.store.q("SELECT status FROM jobs WHERE kind IN ('greet_dm','send_dm')")] == ["done"]
    assert env.store.q("SELECT 1 FROM jobs WHERE status IN ('pending','sending')") == []


def test_an_id_inside_the_text_of_somebody_else_is_only_text():
    from dmtrigger.erasure import _without_person

    body = json.dumps({"object": "instagram", "entry": [{"id": "1", "messaging": [
        {"sender": {"id": "456"}, "message": {"mid": "m", "text": '{"id":"123"}'}}]}]}).encode()
    assert _without_person(body, "123") is None


def test_shared_webhook_body_keeps_other_people(env):
    body = dm_env("SECRET", mid="a", ts=now_ms(env))
    body["entry"][0]["messaging"] += dm_env("hello", mid="b", user=OTHER, ts=now_ms(env))["entry"][0]["messaging"]
    feed(env, body)                                                  # not processed yet
    feed(env, dm_env("1" + USER, mid="c", user=OTHER, ts=now_ms(env)))   # the id inside another number
    env.engine.ingest(b"broken " + USER.encode())
    untouched = bytes(env.store.q1("SELECT body FROM inbox WHERE id=2")["body"])
    assert erase_contact(env.store, USER, now=env.clock.t) is True
    first, second, third = (bytes(r["body"]) for r in env.store.q("SELECT body FROM inbox ORDER BY id"))
    items = json.loads(first)["entry"][0]["messaging"]
    assert [item["message"]["text"] for item in items] == ["hello"]
    assert (second, third) == (untouched, b"{}")
    assert env.engine.ingest(json.dumps(body, ensure_ascii=False).encode()) is False     # still a duplicate
    env.drain()
    assert [t["contact_id"] for t in list_threads(env.store)] == [OTHER]


def test_broadcast_page_boundary_survives_erasure(env):
    for number in range(1000, 1150):
        create_contact(env.store, str(number), {"optin": "in"}, now=1.0)
    with env.store.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=?", (env.clock.t,))
    broadcast = save_broadcast(env.store, {"name": "All", "message": {"text": "Sale"}}, now=1.0)["id"]
    schedule_broadcast(env.store, broadcast, at=env.clock.t, now=env.clock.t)
    while not env.store.q("SELECT 1 FROM jobs WHERE dedupe_key LIKE '%:fanout:1099'"):
        env.worker.tick()
    erase_contact(env.store, "1099", now=env.clock.t)
    env.drain(1000)
    assert "1099" not in [r["dedupe_key"].rpartition(":")[2] for r in env.store.q("SELECT dedupe_key FROM jobs")]
    result = get_broadcast(env.store, broadcast)
    assert result["status"] == "done"
    assert result["stats"]["recipients"] == 150
    assert result["stats"]["delivered"] >= 149


def test_housekeeping_forgets_erasures_without_a_stop(env):
    for number, stopped in (("71", False), ("72", True)):
        create_contact(env.store, number, {"optin": "out" if stopped else "in"}, now=1.0)
        erase_contact(env.store, number, now=env.clock.t)
    env.clock.advance(8 * 86400)
    env.engine.housekeeping()
    assert env.store.q1("SELECT COUNT(*) n FROM erased_contacts")["n"] == 2
    env.clock.advance(2 * 86400)
    env.engine.housekeeping()
    assert [r["id_hash"] for r in env.store.q("SELECT id_hash FROM erased_contacts")] == [contact_hash("72")]


def test_erase_route(env):
    db = env.store
    writer, reader = token(db, "w", ("write",)), token(db, "r", ("read",))
    for igsid in ("81", "82"):
        create_contact(db, igsid, {"username": "someone"}, now=1.0)
    with running(db) as server:
        port = server[0]

        def delete(path, tok=writer):
            status, _, data = request(port, "DELETE", "/api/v1/contacts/" + path, headers=auth(tok))
            return status, json.loads(data)

        for bad in ("81?erase=1", "81?erase=", "81?erase=TRUE", "81?force=true", "81?erase=true&x=1", "x?erase=true"):
            status, body = delete(bad)
            assert (status, body["error"]["code"]) == (422, "invalid_contact"), bad
        assert delete("81?erase=true", reader)[0] == 403
        assert db.q1("SELECT COUNT(*) n FROM contacts WHERE deleted_at IS NULL")["n"] == 2

        assert delete("81?erase=false") == (200, {"ok": True, "data": {"deleted": True}})
        assert db.q1("SELECT deleted_at FROM contacts WHERE igsid='81'")["deleted_at"] is not None
        for igsid in ("81", "82"):
            assert delete(igsid + "?erase=true") == (200, {"ok": True, "data": {"deleted": True}})
            assert delete(igsid + "?erase=true") == (200, {"ok": True, "data": {"deleted": False}})
        assert db.q("SELECT 1 FROM contacts") == []
    assert IG not in everything(db)
