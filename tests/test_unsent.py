"""A person takes a message back in Instagram: Meta wants its content gone from everything we keep."""
import json

from conftest import USER, dm_env, feed, graph_spec, publish, quick_reply_env, run_row, say, sent
from dmtrigger import inbox
from dmtrigger.events import Unsent, parse
from dmtrigger.erasure import _without_message

SECRET = "my secret is 4711"


def unsend(e, mid, user=USER):
    envelope = dm_env("", user=user, mid=mid, ts=int(e.clock() * 1000))
    message = envelope["entry"][0]["messaging"][0]["message"]
    del message["text"]
    message["is_deleted"] = True
    feed(e, envelope)
    e.drain()


def everything(e) -> str:
    """All the text in the database, webhook bodies included."""
    found = []
    for (table,) in e.store.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        for row in e.store.q(f'SELECT * FROM "{table}"'):
            found += [bytes(v).decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in tuple(row)]
    return "\n".join(found)


def last(e):
    return inbox.list_threads(e.store)[0]["last_message"]


def test_parse_only_the_persons_own(env):
    account = env.acc.ig_user_id
    envelope = dm_env("x", mid="m1")
    message = envelope["entry"][0]["messaging"][0]["message"]
    message["is_deleted"] = True
    assert parse(envelope, account) == [Unsent("m1", USER, 1_800_000_000.0)]
    message["is_echo"] = True
    assert parse(envelope, account) == []
    del message["is_echo"], message["mid"]
    assert parse(envelope, account) == []


def test_the_text_is_gone_everywhere(env):
    say(env, SECRET, "m1")
    say(env, "hello", "m2")
    assert SECRET in everything(env)
    unsend(env, "m1")
    assert SECRET not in everything(env)
    texts = [(m["type"], m["text"]) for m in inbox.list_messages(env.store, inbox.list_threads(env.store)[0]["id"])]
    assert sorted(texts) == [("text", "hello"), ("unsent", "")]
    assert "hello" in everything(env)


def test_no_file_of_the_database_has_the_text_any_more(env):
    say(env, SECRET, "m1")
    files = [env.acc.state_dir / name for name in ("t.db", "t.db-wal")]
    assert any(SECRET.encode() in file.read_bytes() for file in files)
    unsend(env, "m1")
    assert not any(SECRET.encode() in file.read_bytes() for file in files)


def test_nobody_has_to_answer_it(env):
    say(env, SECRET, "m1")
    assert len(inbox.list_threads(env.store, needs_reply=True)) == 1
    unsend(env, "m1")
    assert inbox.list_threads(env.store, needs_reply=True) == []
    assert last(env)["type"] == "unsent"


def test_a_flow_forgets_the_text_and_starts_nothing_new(env):
    publish(env, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "wait"},
                             "wait": {"type": "delay", "seconds": 60, "next": "end"}}))
    say(env, "go " + SECRET, "m1")
    assert len(sent(env)) == 1 and SECRET in run_row(env)["data"]
    unsend(env, "m1")
    unsend(env, "m1")
    assert SECRET not in everything(env) and len(sent(env)) == 1
    env.clock.advance(61)
    env.drain()
    assert run_row(env)["state"] == "done"


def test_unsent_before_the_message_arrives(env):
    publish(env, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}))
    unsend(env, "m1")
    say(env, "go", "m1")
    assert sent(env) == [] and inbox.list_threads(env.store) == []


def test_somebody_else_cannot_remove_it(env):
    say(env, SECRET, "m1")
    unsend(env, "m1", user="99887766")
    assert last(env)["text"] == SECRET


def test_a_quick_reply(env):
    feed(env, quick_reply_env("unknown", title=SECRET, mid="q1", ts=int(env.clock() * 1000)))
    env.drain()
    assert last(env)["type"] == "press"
    unsend(env, "q1")
    assert last(env)["type"] == "unsent" and SECRET not in everything(env)


def test_a_photo(env):
    envelope = dm_env("", mid="p1", ts=int(env.clock() * 1000))
    message = envelope["entry"][0]["messaging"][0]["message"]
    del message["text"]
    message["attachments"] = [{"type": "image", "payload": {"url": "https://cdn.example/private.jpg"}}]
    feed(env, envelope)
    env.drain()
    assert last(env)["media"] == ["image"] and "private.jpg" not in everything(env)
    unsend(env, "p1")
    assert last(env)["type"] == "unsent" and "media" not in last(env)


def test_neighbours_in_the_same_webhook_stay():
    envelope = dm_env("one", mid="m1")
    envelope["entry"][0]["messaging"] += dm_env("two", mid="m2")["entry"][0]["messaging"]
    cleaned = json.loads(_without_message(json.dumps(envelope).encode(), USER, "m1"))
    assert [m["message"]["mid"] for m in cleaned["entry"][0]["messaging"]] == ["m2"]
    assert _without_message(json.dumps(envelope).encode(), USER, "m3") is None
    assert _without_message(b"not json", USER, "m1") is None
