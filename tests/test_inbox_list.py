"""Thread list items: contact, last message, window and the needs_reply rule."""
from __future__ import annotations

import pytest
from conftest import USER, dm_env, feed, graph_spec, make_spec, say, sent
from conftest import publish as publish_spec

from dmtrigger.admin import word_add
from dmtrigger.broadcasts import save_broadcast, schedule_broadcast
from dmtrigger.contact_attributes import save_tag, set_tag
from dmtrigger.contacts import create_contact, delete_contact, ensure_contact, set_consent
from dmtrigger.flow_defs import publish, save_flow
from dmtrigger import contact_attributes, inbox
from dmtrigger.inbox import _THREAD_LIST_SQL, list_threads, manual_reply, record_inbound
from dmtrigger.sequences import save_sequence, subscribe

GRAPH = {
    "schema": 1, "id": "price", "name": "Price", "entry": "start",
    "triggers": [{"id": "word", "type": "dm_keyword", "match": {"contains": ["price"]}}],
    "nodes": {"start": {"type": "start", "next": "hello"},
              "hello": {"type": "message", "blocks": [{"type": "text", "text": "It costs 10"}]}},
}


def only(env):
    (item,) = list_threads(env.store)
    assert [t["id"] for t in list_threads(env.store, needs_reply=item["needs_reply"])] == [item["id"]]
    assert list_threads(env.store, needs_reply=not item["needs_reply"]) == []
    return item


def dm(env, text, mid):
    feed(env, dm_env(text, mid=mid, ts=int(env.clock.t * 1000)))
    env.engine.process_inbox()


def test_item_has_contact_last_message_and_window(env):
    save_tag(env.store, "vip", "VIP", create=True)
    save_tag(env.store, "buyer", "Buyer", create=True)
    dm(env, "how much is it?", "m1")
    with env.store.tx() as c:
        c.execute("UPDATE contacts SET username='ada', first_name='Nik' WHERE igsid=?", (USER,))
        for tag in ("vip", "buyer"):
            set_tag(c, USER, tag, present=True, now=env.clock.t)
    item = only(env)
    assert item["contact"] == {"id": USER, "username": "ada", "first_name": "Nik", "tags": ["buyer", "vip"]}
    assert item["last_message"] == {"type": "text", "direction": "in", "author_type": "contact", "text": "how much is it?",
                                    "created_at": env.clock.t, "status": "received"}
    assert item["window_closes_at"] == env.clock.t + 86400
    assert item["needs_reply"] is True


def test_agent_reply_clears_needs_reply_until_the_next_message(env):
    dm(env, "how much is it?", "m1")
    manual_reply(env.store, only(env)["id"], "10 euro", request_id="r1", now=env.clock.t)
    item = only(env)
    assert item["needs_reply"] is False
    assert item["last_message"]["author_type"] == "agent" and item["last_message"]["status"] == "queued"
    env.clock.advance(5)
    dm(env, "and delivery?", "m2")
    assert only(env)["needs_reply"] is True


def test_message_that_starts_a_run_does_not_need_a_reply(env):
    save_flow(env.store, GRAPH, create=True, now=1.0)
    publish(env.store, "price", now=2.0)
    dm(env, "price please", "m1")
    assert only(env)["needs_reply"] is False       # already before the automation answers
    env.drain()
    item = only(env)
    assert item["needs_reply"] is False and item["last_message"]["author_type"] == "automation"
    env.clock.advance(60)
    dm(env, "thanks, but I have a question", "m2")
    env.drain()
    assert only(env)["needs_reply"] is True


def test_question_asked_in_the_same_second_as_a_run_step_needs_a_reply(env):
    save_flow(env.store, GRAPH, create=True, now=1.0)
    publish(env.store, "price", now=2.0)
    dm(env, "price", "m1")
    env.drain()                                    # the clock does not move: every row has the same time
    dm(env, "can we do Thursday?", "m2")
    assert env.store.q1("SELECT COUNT(DISTINCT created_at) n FROM messages")["n"] == 1
    assert only(env)["needs_reply"] is True


def test_answer_consumed_by_a_question_does_not_need_a_reply(env):
    publish_spec(env, graph_spec({"first": {
        "type": "question", "text": "Your email?", "retry_text": "Again?", "save_to": "contact.email",
        "format": "email", "max_retries": 1, "timeout_s": 600, "next": "end"}}))
    dm(env, "go", "m0")
    env.drain()
    dm(env, "me@example.com", "m1")
    assert only(env)["needs_reply"] is False       # the run ends without another message
    env.drain()
    assert only(env)["needs_reply"] is False
    env.clock.advance(60)
    dm(env, "and one more thing", "m2")
    assert only(env)["needs_reply"] is True


def test_legacy_code_word_does_not_need_a_reply(env):
    word_add(env.store, make_spec())
    dm(env, "\u0433\u0430\u0439\u0434", "m1")
    env.drain()
    assert only(env)["last_message"]["direction"] == "in"      # legacy sends are not in the transcript
    assert only(env)["needs_reply"] is False
    env.clock.advance(60)
    dm(env, "I did not get it", "m2")
    assert only(env)["needs_reply"] is True


@pytest.mark.parametrize("unreachable", ["stop", "deleted"])
def test_unreachable_contact_never_needs_a_reply(env, unreachable):
    dm(env, "hello", "m1")
    if unreachable == "stop":
        with env.store.tx() as c:
            set_consent(c, USER, "out", now=env.clock.t)
    else:
        delete_contact(env.store, USER, now=env.clock.t)
    assert only(env)["needs_reply"] is False


def test_q_matches_username_and_name_in_any_case_and_script(env):
    people = (("1", "Masha.Shop", "\u041c\u0430\u0448\u0430"), ("2", "ivan", "Ivan"), ("3", None, None))
    for igsid, username, first_name in people:
        create_contact(env.store, igsid, {"username": username, "first_name": first_name}, now=1.0)
        with env.store.tx() as c:
            record_inbound(c, igsid, external_id="dm:" + igsid, text="ivan", now=float(igsid))

    def found(q, **kwargs):
        return [t["contact_id"] for t in list_threads(env.store, q=q, **kwargs)]

    assert found("\u043c\u0410\u0448") == ["1"]
    assert found("@masha") == found("SHOP") == ["1"]
    assert found("IVAN") == ["2"]
    assert found("%") == found("_") == found("nobody") == []
    assert found("") == found(" @ ") == ["3", "2", "1"]
    assert found("a", limit=1, offset=1) == ["1"]
    assert found("a", needs_reply=True) == ["2", "1"]


def test_list_is_one_indexed_statement(env):
    with env.store.tx() as c:
        for number in range(1, 40):
            ensure_contact(c, str(number), now=1.0)
            record_inbound(c, str(number), external_id=f"dm:{number}", text="hi", now=float(number))
    statements = []
    env.store._con.set_trace_callback(statements.append)
    try:
        assert len(list_threads(env.store, limit=30)) == 30
    finally:
        env.store._con.set_trace_callback(None)
    assert len([sql for sql in statements if not sql.startswith("--")]) == 1
    plan = " | ".join(row["detail"] for row in env.store.q(
        "EXPLAIN QUERY PLAN " + _THREAD_LIST_SQL + " ORDER BY t.updated_at DESC, t.id DESC LIMIT 50"))
    assert "SCAN t USING INDEX threads_updated" in plan
    assert "TEMP B-TREE" not in plan
    assert "messages_thread (thread_id=?)" in plan
    assert plan.count("SCAN") == 2, plan       # the page itself and the already ordered tag subquery


def test_only_a_manual_reply_or_its_own_flow_closes_the_wait(env):
    save_flow(env.store, GRAPH, create=True, now=1.0)
    publish(env.store, "price", now=2.0)
    dm(env, "do you ship to Rome?", "m1")
    with env.store.tx() as c:
        set_consent(c, USER, "in", now=env.clock.t)
    broadcast = save_broadcast(env.store, {"name": "All", "message": {"text": "Sale"}}, now=env.clock.t)["id"]
    schedule_broadcast(env.store, broadcast, at=env.clock.t, now=env.clock.t)
    env.drain()
    item = only(env)
    assert item["last_message"]["text"] == "Sale" and item["last_message"]["status"] == "delivered"
    assert item["needs_reply"] is True
    save_sequence(env.store, {"key": "news", "name": "News", "steps": [
        {"delay_s": 0, "message": {"text": "step"}}]}, create=True)
    with env.store.tx() as c:
        subscribe(c, key="news", contact_id=USER, now=env.clock.t)
    env.drain()
    assert only(env)["last_message"]["text"] == "step" and only(env)["needs_reply"] is True
    dm(env, "price", "m2")                         # its flow answers this message, not the first one
    env.drain()
    assert only(env)["last_message"]["text"] == "It costs 10" and only(env)["needs_reply"] is True
    manual_reply(env.store, item["id"], "Yes, we do", request_id="r1", now=env.clock.t)
    assert only(env)["needs_reply"] is False


def test_lost_manual_reply_keeps_the_person_waiting(env):
    dm(env, "how much is it?", "m1")
    manual_reply(env.store, only(env)["id"], "10 euro", request_id="r1", now=env.clock.t)
    for status, waiting in (("failed", True), ("expired", True), ("cancelled", True), ("unconfirmed", False)):
        env.store.q("UPDATE messages SET status=? WHERE author_type='agent'", (status,))
        assert only(env)["needs_reply"] is waiting, status


def test_stop_word_does_not_wait_after_a_new_opt_in(env):
    dm(env, "stop", "m1")
    with env.store.tx() as c:
        set_consent(c, USER, "in", now=env.clock.t)
    assert only(env)["needs_reply"] is False


def test_waiting_check_uses_its_indexes(env):
    plan = " | ".join(r["detail"] for r in env.store.q("EXPLAIN QUERY PLAN " + _THREAD_LIST_SQL))
    assert "messages_untaken" in plan and "messages_agent" in plan, plan


# ------------------------------------------------------------------ photos, voice messages, videos and files

FILE_URL = "https://lookaside.example/ig_messaging_cdn/?asset_id=1"


def files(env, *kinds, mid="file1", text=None, **message):
    """A DM with attachments at the current clock, processed to the end."""
    envelope = dm_env(text or "", mid=mid, ts=int(env.clock() * 1000))
    sent_message = envelope["entry"][0]["messaging"][0]["message"]
    if text is None:
        del sent_message["text"]
    sent_message["attachments"] = [{"type": kind, "payload": {"url": FILE_URL}} for kind in kinds]
    sent_message.update(message)
    feed(env, envelope)
    env.drain()


def messages(env):
    return inbox.list_messages(env.store, list_threads(env.store)[0]["id"])


@pytest.mark.parametrize("kind", ["image", "audio", "video", "file"])
def test_a_file_alone_makes_a_contact_that_waits(env, kind):
    files(env, kind)

    item = only(env)
    assert item["needs_reply"] is True
    assert item["window_closes_at"] == env.clock() + 86400
    assert item["last_message"]["media"] == [kind] and item["last_message"]["text"] == ""
    (message,) = messages(env)
    assert message["media"] == [kind] and message["type"] == "text" and message["text"] == ""
    assert env.store.q1("SELECT COUNT(*) n FROM events WHERE type='message_received'")["n"] == 1
    assert env.meta.posts() == []
    assert [bytes(row["body"]) for row in env.store.q("SELECT body FROM inbox")] == [b"{}"]


def test_kinds_keep_their_order_and_other_attachments_are_ignored(env):
    files(env, "video", "share", "image", "image", "template", "like_heart", "ig_reel")
    assert messages(env)[0]["media"] == ["video", "image", "image"]
    files(env, *["image"] * 12, mid="many")
    assert messages(env)[-1]["media"] == ["image"] * 10


@pytest.mark.parametrize("kind", ["share", "reel", "ig_reel", "fallback", "template", "like_heart", "new_thing"])
def test_an_attachment_that_is_no_file_stays_ignored(env, kind):
    files(env, kind)
    assert env.store.q("SELECT 1 FROM contacts") == []


@pytest.mark.parametrize("flag", ["is_echo", "is_deleted", "is_unsupported"])
def test_dropped_messages_stay_dropped_with_a_file(env, flag):
    files(env, "image", **{flag: True})
    assert env.store.q("SELECT 1 FROM contacts") == []


def test_a_text_without_files_has_no_media_field(env):
    dm(env, "hi", "a")
    assert "media" not in messages(env)[0] and "media" not in only(env)["last_message"]


def test_a_text_with_a_file_works_as_a_text_and_shows_the_file(env):
    publish_spec(env, graph_spec({"first": {"type": "message", "next": "end",
                                       "blocks": [{"type": "text", "text": "Here"}]}}))
    files(env, "image", text="go")
    first = messages(env)[0]
    assert first["text"] == "go" and first["media"] == ["image"]
    assert [m["text"] for m in sent(env)] == ["Here"]


@pytest.mark.parametrize("trigger", ["default_reply", "welcome"])
def test_a_file_starts_no_flow_and_the_first_words_after_it_are_still_the_first(env, trigger):
    spec = graph_spec({"first": {"type": "message", "next": "end", "blocks": [{"type": "text", "text": "Hello"}]}})
    spec["triggers"] = [{"id": "t", "type": trigger, "match": {}}]
    publish_spec(env, spec)

    files(env, "audio")
    assert sent(env) == [] and env.store.q("SELECT 1 FROM flow_runs") == []
    env.clock.advance(1)
    say(env, "hi", "a")
    assert [m["text"] for m in sent(env)] == ["Hello"]


def test_a_file_is_not_the_answer_to_a_question(env):
    contact_attributes.save_field(env.store, "phone", "Phone", "text", [], create=True)
    publish_spec(env, graph_spec({"first": {"type": "question", "text": "Phone?", "save_to": "field.phone",
                                       "format": "text", "next": "end"}}))
    say(env, "go", "a")
    env.clock.advance(1)

    files(env, "image")

    assert env.store.q1("SELECT state FROM flow_runs")["state"] == "waiting"
    assert env.store.q("SELECT 1 FROM contact_fields") == []
    assert only(env)["needs_reply"] is True


def test_a_file_from_a_person_who_opted_out_leaves_nothing_new(env):
    say(env, "stop", "a")
    before = env.store.q1("SELECT last_user_action_at t FROM contacts")["t"]
    env.clock.advance(100)

    files(env, "image")

    assert env.store.q1("SELECT last_user_action_at t FROM contacts")["t"] == before
    assert [m["text"] for m in messages(env)] == ["stop"] and only(env)["needs_reply"] is False


def test_a_story_mention_is_not_a_photo(env):
    files(env, "story_mention", "image")
    assert env.store.q("SELECT 1 FROM messages") == []
