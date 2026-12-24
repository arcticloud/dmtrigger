"""What the conversation shows: comments, presses, pictures, cards, and paging back."""
from __future__ import annotations

import pytest
from conftest import (
    USER, comment_env, feed, graph_spec, make_spec, postback_env, publish, quick_reply_env, run_row, say, sent,
)

from dmtrigger.admin import word_add
from dmtrigger.contacts import ContactError, set_consent
from dmtrigger.erasure import erase_contact
from dmtrigger.events import DirectText
from dmtrigger.inbox import list_messages, list_threads, set_pause

WORD = "\u0433\u0430\u0439\u0434"
BUTTONS = {"type": "buttons", "buttons": [
    {"id": "get", "type": "postback", "title": "Send it", "next": "end"},
    {"id": "site", "type": "url", "title": "Site", "url": "https://example.com/a"}]}


def messages(env, **kwargs):
    return [{k: v for k, v in m.items() if k not in ("id", "thread_id", "created_at", "status")}
            for m in list_messages(env.store, 1, **kwargs)]


def thread(env):
    (item,) = list_threads(env.store)
    return item


def last_payload(env):
    """The payload of the first button of the last message sent to Meta."""
    body = sent(env)[-1]
    if "quick_replies" in body:
        return body["quick_replies"][0]["payload"]
    return next(b for b in body["attachment"]["payload"]["buttons"] if "payload" in b)["payload"]


def comment_flow():
    return graph_spec({
        "first": {"type": "message", "next": "public", "blocks": [
            {"type": "text", "text": "Hi!"}, {"type": "buttons", "buttons": BUTTONS["buttons"][:1]}]},
        "public": {"type": "message", "delivery": "comment_reply", "blocks": [{"type": "text", "text": "Check your DM"}]}},
        trigger="comment_keyword")


def test_comment_that_starts_a_flow_and_the_press_after_it(env):
    publish(env, comment_flow())
    feed(env, comment_env("go please", at=int(env.clock.t)))
    env.engine.process_inbox()
    item = thread(env)
    assert messages(env) == [{"direction": "in", "author_type": "contact", "text": "go please",
                              "type": "comment", "media_id": "m100"}]
    assert item["last_message"]["type"] == "comment"
    assert item["needs_reply"] is False and item["window_closes_at"] is None      # a comment opens no window
    env.drain()
    env.clock.advance(5)
    feed(env, postback_env(last_payload(env), mid="p1", ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()
    item = thread(env)
    assert item["last_message"]["type"] == "press" and item["last_message"]["text"] == "x"
    assert item["needs_reply"] is False and item["window_closes_at"] == env.clock.t + 86400
    # two private things stay out: the button payload and any count of received messages
    greeting = messages(env)[1]
    assert greeting == {"direction": "out", "author_type": "automation", "text": "Hi!", "type": "text",
                        "buttons": [{"title": "Send it"}]}
    assert env.store.q("SELECT 1 FROM events WHERE type='message_received'") == []


def test_comment_that_starts_nothing_is_not_recorded(env):
    publish(env, comment_flow())
    feed(env, comment_env("nice video"))
    env.drain()
    assert list_threads(env.store) == []


def test_public_reply_is_a_comment(env):
    publish(env, graph_spec({"first": {"type": "message", "delivery": "comment_reply", "next": "end",
                                       "blocks": [{"type": "text", "text": "Thanks"}]}}, trigger="comment_keyword"))
    feed(env, comment_env("go"))
    env.drain()
    assert messages(env)[-1] == {"direction": "out", "author_type": "automation", "text": "Thanks", "type": "comment"}


def test_code_word_comment_and_press(env):
    word_add(env.store, make_spec())
    feed(env, comment_env(WORD))
    env.drain()
    payload = env.meta.posts()[0][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock.t * 1000)))
    env.drain()
    assert [(m["type"], m["text"]) for m in messages(env)] == [("comment", WORD), ("press", "x")]
    assert thread(env)["needs_reply"] is False


def test_press_and_comment_do_not_hide_an_unanswered_question(env):
    publish(env, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Pick"}, BUTTONS]}}))
    say(env, "go", "m1")
    payload = last_payload(env)
    say(env, "do you ship to Rome?", "m2")
    with env.store.tx() as c:
        set_pause(c, USER, paused=True, until=None, now=env.clock.t)
    feed(env, postback_env(payload, mid="p1", ts=int(env.clock.t * 1000)))      # a human has the conversation
    env.drain()
    item = thread(env)
    assert item["last_message"]["type"] == "press"
    assert item["needs_reply"] is True


def test_rich_messages_and_quick_reply_press(env):
    publish(env, graph_spec({
        "first": {"type": "message", "blocks": [
            {"type": "text", "text": "Pick one"}, {"type": "image", "url": "https://example.com/a.jpg"},
            {"type": "quick_replies", "replies": [{"id": "yes", "title": "Yes", "next": "cards"},
                                                  {"id": "no", "title": "No", "next": "end"}]}]},
        "cards": {"type": "message", "blocks": [{"type": "cards", "cards": [
            {"title": "One", "subtitle": "Sub", "image_url": "https://example.com/1.jpg", "buttons": BUTTONS["buttons"]}]}]}}))
    say(env, "go", "m1")
    feed(env, quick_reply_env(last_payload(env), title="Yes", ts=int(env.clock.t * 1000)))
    env.drain()
    out = {"direction": "out", "author_type": "automation"}
    assert messages(env) == [
        {"direction": "in", "author_type": "contact", "text": "go", "type": "text"},
        {**out, "text": "https://example.com/a.jpg", "type": "image", "image_url": "https://example.com/a.jpg"},
        {**out, "text": "Pick one", "type": "text", "quick_replies": ["Yes", "No"]},
        {"direction": "in", "author_type": "contact", "text": "Yes", "type": "press"},
        {**out, "text": "One", "type": "cards", "cards": [
            {"title": "One", "subtitle": "Sub", "image_url": "https://example.com/1.jpg",
             "buttons": [{"title": "Send it"}, {"title": "Site", "url": "https://example.com/a"}]}]},
    ]


def test_repeated_press_webhook_is_recorded_once_and_stop_records_none(env):
    publish(env, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Pick"}, BUTTONS]}}))
    say(env, "go", "m1")
    press = postback_env(last_payload(env), mid=None, ts=int(env.clock.t * 1000))
    for spacing in (0, 1):                         # the same press in two different deliveries
        feed(env, {**press, "x": spacing})
        env.drain()
    assert [m["type"] for m in messages(env)].count("press") == 1
    with env.store.tx() as c:
        set_consent(c, USER, "out", now=env.clock.t)
    feed(env, postback_env("menu", mid="p9", ts=int(env.clock.t * 1000)))
    env.drain()
    assert [m["type"] for m in messages(env)].count("press") == 1


def test_pages_back_from_the_newest_message(env):
    for number in range(1, 8):
        say(env, f"t{number}", f"m{number}")
    texts = lambda **kwargs: [m["text"] for m in list_messages(env.store, 1, **kwargs)]
    assert texts(order="desc", limit=3) == ["t7", "t6", "t5"]
    assert texts(order="desc", limit=3, before=5) == ["t4", "t3", "t2"]
    assert texts(before=3) == ["t1", "t2"]
    assert texts(after=2, before=6, order="desc") == ["t5", "t4", "t3"]
    assert texts(order="desc", before=1) == []
    for bad in ({"order": "newest"}, {"before": -1}, {"before": True}):
        with pytest.raises(ContactError):
            list_messages(env.store, 1, **bad)
    plan = " | ".join(r["detail"] for r in env.store.q(
        "EXPLAIN QUERY PLAN SELECT id FROM messages m WHERE m.thread_id=1 AND m.id<5 ORDER BY m.id DESC LIMIT 3"))
    assert "messages_thread (thread_id=? AND rowid<?)" in plan or "messages_thread (thread_id=? AND id<?)" in plan
    assert "TEMP B-TREE" not in plan


def test_comments_and_presses_are_erased_with_the_person(env):
    publish(env, comment_flow())
    feed(env, comment_env("go SECRETCOMMENT", at=int(env.clock.t)))
    env.drain()
    press = postback_env(last_payload(env), mid=None, ts=int(env.clock.t * 1000))
    press["entry"][0]["messaging"][0]["postback"]["title"] = "SECRETPRESS"
    feed(env, press)
    env.drain()
    assert {"comment", "press"} <= {m["type"] for m in messages(env)}
    assert erase_contact(env.store, USER, now=env.clock.t) is True
    tables = [r["name"] for r in env.store.q("SELECT name FROM sqlite_master WHERE type='table'")]
    dump = repr([[bytes(v) if isinstance(v, bytes) else v for v in row]
                 for table in tables for row in env.store.q(f"SELECT * FROM {table}")])
    assert "SECRET" not in dump and USER not in dump
    feed(env, {**press, "late": 1})                # a delivery that was still on its way
    env.drain()
    assert list_threads(env.store) == []


def test_a_number_from_a_phone_book_is_shown_and_counts_as_an_answer(env):
    """Phones put invisible direction marks around a copied number; the message used to be missing in the inbox."""
    env.engine.handle(DirectText("m-phone", USER, "\u202a+7 999 111-22-33\u202c", env.clock.t))
    env.engine.handle(DirectText("m-long", USER, "a" * 5000, env.clock.t))
    assert [m["text"] for m in messages(env)] == ["+7 999 111-22-33", "a" * 4096]


@pytest.mark.parametrize("private_first", [False, True])
def test_a_link_of_the_commenter_is_not_repeated_under_the_post(env, private_first):
    spec = comment_flow()
    spec["nodes"]["public"]["blocks"][0]["text"] = "You said: {{message.text}}"
    if not private_first:
        spec["nodes"]["first"] = spec["nodes"].pop("public")
    publish(env, spec)
    feed(env, comment_env("go https://evil.example/x", cid="bad"))
    env.run_for(30)
    assert env.meta.posts() == []
    assert (run_row(env)["state"], run_row(env)["error"]) == ("failed", "link_in_private_reply")
    feed(env, comment_env("go please", cid="good"))
    env.run_for(30)
    assert [body for url, body in env.meta.posts() if not url.endswith("/messages")] == [{"message": "You said: go please"}]
