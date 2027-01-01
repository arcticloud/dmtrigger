"""Spam under posts: what is found, when it is hidden, and that it happens once."""
import json
import logging
import sqlite3
from dataclasses import replace

import pytest
from channel_env import channel_env
from conftest import IG, USER, comment_env, dm_env, feed, graph_spec, make_spec, publish, say
from test_next_media import Feed
from test_next_media import spec as next_spec
from test_reconcile_pagination import _iso

from dmtrigger import alerts, flow_defs, moderation
from dmtrigger.admin import word_add
from dmtrigger.contacts import delete_contact, ensure_contact, set_consent
from dmtrigger.erasure import erase_account, erase_contact, forget_older
from dmtrigger.store import Store

OTHER = "555000111"
WORD = "казино"
SPAM = "Лучшее КАЗИНО, заходи!"


def switch(e, mode="on", words=(WORD,), links=False):
    moderation.save(e.store, {"mode": mode, "words": list(words), "links": links}, now=e.clock())


def comment(e, text=SPAM, cid="s1", user=USER, *, drain=True, **kw):
    feed(e, comment_env(text, cid=cid, user=user, at=e.clock(), **kw))
    if drain:
        e.drain()
    else:
        e.engine.process_inbox()


def hides(e):
    return [url.rpartition("/")[2] for url, _ in e.meta.posts() if "hide=" in url]


def state(e, cid="s1"):
    row = e.store.q1("SELECT state FROM hidden_comments WHERE comment_id=?", (cid,))
    return row and row["state"]


def jobs(e):
    return e.store.q("SELECT * FROM jobs WHERE kind='hide_comment' ORDER BY id")


def hit(text, words=(WORD,), links=False, own=""):
    return moderation.match(text, {"words": list(words), "links": links}, own=own)


# ---- matching ----
@pytest.mark.parametrize("text", ["казино", "Лучшее КАЗИНО!!!", "вот,казино.", "заходи: «Казино»"])
def test_whole_words_match(text):
    assert hit(text) == "word:казино"


@pytest.mark.parametrize("text", ["казинович", "онлайнказино", "казина", "", "казин о"])
def test_parts_of_words_and_typos_do_not(text):
    assert hit(text) is None


def test_phrases_and_yo():
    assert hit("Зарабатывай  лёгкие деньги", ("Легкие деньги",)) == "word:Легкие деньги"
    assert hit("легкие и деньги", ("лёгкие деньги",)) is None


@pytest.mark.parametrize("text", ["https://a.b", "http://spam", "см www.spam.top", "t.me/shop", "вот t.me/+abc",
                                  "wa.me/7900",
                                  "best-shop.ru", "Shop.com!", "телеграм: @shop_1", "пиши в тг @shop",
                                  "WhatsApp @shop"])
def test_links(text):
    assert hit(text, links=True) == "link" and hit(text) is None


@pytest.mark.parametrize("text", ["@anna посмотри", "@anna.com гляди", "Круто.Спасибо", "ok.thanks", "a@mail.ru",
                                  "3.5 / 4",
                                  "и т.д. и т.п.", "есть телеграм?", "@anna у него есть телеграм",
                                  "ваш телеграм @studio.ai?"])
def test_not_links(text):
    assert hit(text, links=True, own="studio.ai") is None


# ---- the modes ----
def test_off_by_default(env):
    comment(env)
    assert env.store.q("SELECT 1 FROM hidden_comments") == [] and env.meta.posts() == []


def test_dry_mode_only_writes_down(env):
    switch(env, "dry")
    comment(env)
    comment(env, "Спасибо!", "s2")
    assert env.meta.posts() == [] and jobs(env) == []
    rows, total = moderation.list_comments(env.store)
    assert total == 1 and rows[0]["comment_id"] == "s1" and rows[0]["text"] == SPAM and rows[0]["word"] == WORD
    assert rows[0]["contact"] == {"id": USER, "username": "vera.paints", "first_name": None}
    switch(env, "on")                                    # what was found before still waits for the owner
    env.drain()
    assert state(env) == "would_hide" and env.meta.posts() == []


def test_on_hides_once(env, caplog):
    caplog.set_level(logging.DEBUG)
    switch(env)
    comment(env)
    assert state(env) == "hidden" and hides(env) == ["s1?hide=true"]
    changed = comment_env(SPAM, cid="s1", at=env.clock())
    changed["entry"][0]["time"] += 1                     # the same comment in another delivery
    feed(env, changed)
    env.drain()
    env.worker.recover()
    env.run_for(120, step=30)
    assert len(hides(env)) == 1 and len(jobs(env)) == 1
    assert "КАЗИНО" not in caplog.text and WORD not in caplog.text


def test_webhook_and_polling_hide_once(env):
    switch(env)
    comment(env, cid="s1")
    route = env.meta.__call__

    def answer(method, url, headers, body):
        if method == "GET" and f"{IG}/media" in url:
            return 200, {}, json.dumps({"data": [{"id": "m1", "timestamp": _iso(env.clock())}]}).encode()
        if method == "GET" and "/comments" in url:
            rows = [{"id": cid, "text": SPAM, "timestamp": _iso(env.clock() - 600), "from": sender} for cid, sender in (
                ("s1", {"id": USER}), ("s2", {"id": OTHER}), ("own", {"id": "999", "username": "studio.ai"}))]
            return 200, {}, json.dumps({"data": rows}).encode()
        return route(method, url, headers, body)

    env.engine.graph.transport = answer
    for _ in range(3):
        env.engine.reconcile()
        env.drain()
    assert sorted(hides(env)) == ["s1?hide=true", "s2?hide=true"]


# ---- what is never touched ----
def test_code_word_is_answered_and_not_hidden(env):
    word_add(env.store, make_spec())
    switch(env)
    comment(env, "гайд про казино")
    assert hides(env) == [] and state(env) is None
    assert env.store.q1("SELECT state FROM flows")["state"] == "greeted"


def test_code_word_bound_to_another_post_is_not_spam(env):
    word_add(env.store, {**make_spec(), "media_ids": ["777"]})
    switch(env)
    comment(env, "гайд про казино")
    assert hides(env) == [] and state(env) is None and env.store.q("SELECT 1 FROM flows") == []


NODES = {"first": {"type": "message", "next": "end", "blocks": [{"type": "text", "text": "Hi"}, {"type": "buttons", "buttons": [
    {"id": "ok", "type": "postback", "title": "OK", "next": "end"}]}]}}


def test_flow_trigger_is_answered_and_not_hidden(env):
    publish(env, graph_spec(NODES, trigger="comment_keyword", word="бонус", first_comment_per_user_per_post=True))
    switch(env)
    comment(env, "бонус казино", "s1")
    comment(env, "бонус казино", "s2")                   # starts nothing the second time, and is still no spam
    assert len(env.store.q("SELECT 1 FROM flow_runs")) == 1 and hides(env) == []
    comment(env, SPAM, "s3")
    assert hides(env) == ["s3?hide=true"]


def test_answered_comment_stays_after_the_flow_is_gone(env):
    publish(env, graph_spec(NODES, trigger="comment_keyword", word="бонус"))
    switch(env)
    comment(env, "бонус казино")
    with env.store.tx() as c:
        c.execute("UPDATE flow_defs SET active_version=NULL")
    env.clock.advance(60)
    comment(env, "бонус казино")
    assert hides(env) == [] and state(env) is None


def test_live_and_old_comments_are_left_alone(env):
    switch(env)
    live = comment_env(SPAM, cid="live", at=env.clock())
    live["entry"][0]["changes"][0]["field"] = "live_comments"
    feed(env, live)
    feed(env, comment_env(SPAM, cid="old", at=env.clock() - 8 * 86400))
    env.drain()
    assert env.store.q("SELECT 1 FROM hidden_comments") == [] and hides(env) == []


# ---- while a flow waits for the next post ----
@pytest.fixture
def posts(env):
    made = Feed(env)
    made.post("old", env.clock() - 86400)
    return made


def test_spam_is_found_while_a_flow_waits_for_the_next_post(env, posts):
    publish(env, next_spec(word="bonus"))
    switch(env, words=("guide",))
    env.clock.advance(60)
    comment(env, "guide", "hook", media="old")
    assert hides(env) == ["hook?hide=true"]
    env.clock.advance(60)
    posts.post("new")
    posts.comments = {"new": [("p1", "801", env.clock()), ("p2", "802", env.clock())],
                      "old": [("p3", "803", env.clock())]}
    env.clock.advance(600)
    env.engine.reconcile()
    env.drain()
    assert sorted(hides(env)) == ["hook?hide=true", "p1?hide=true", "p2?hide=true", "p3?hide=true"]


def test_the_word_of_the_next_post_is_not_spam_under_it(env, posts):
    made = next_spec(first_comment_per_user_per_post=True, next_media=True)
    publish(env, made)
    switch(env, words=("guide",))
    env.clock.advance(60)
    posts.post("new")
    comment(env, "guide", "s1", media="new")
    comment(env, "guide", "s2", media="new")             # starts nothing the second time
    assert len(env.store.q("SELECT 1 FROM flow_runs")) == 1 and hides(env) == []
    comment(env, "guide", "s3", media="old")
    assert hides(env) == ["s3?hide=true"]


# ---- while nobody knows yet whether the comment gets an answer ----
@pytest.mark.parametrize("caption,answered", [('Comment "BAKTOOL"', True), ("A nice day", False)])
def test_unread_caption_puts_the_decision_off(env, posts, caption, answered):
    word_add(env.store, make_spec("baktool", "baktool"))
    switch(env, words=("casino",))
    posts.post("m1")
    plain, down = env.engine.graph.transport, [True]

    def answer(method, url, headers, body):
        if "fields=caption" in url:
            return (500, {}, b"{}") if down[0] else (200, {}, json.dumps({"caption": caption}).encode())
        if method == "GET" and "m1/comments" in url:
            row = {"id": "s1", "text": "backtol casino", "timestamp": _iso(written), "from": {"id": USER}}
            return 200, {}, json.dumps({"data": [row]}).encode()
        return plain(method, url, headers, body)

    env.engine.graph.transport = answer
    written = env.clock()
    comment(env, "backtol casino", media="m1")
    comment(env, "the best casino", "s2", OTHER, media="m1")
    assert state(env) is None and hides(env) == ["s2?hide=true"]     # nothing like a code word: no reason to wait
    env.clock.advance(600)
    env.engine.reconcile()
    env.drain()
    assert state(env) is None
    down[0] = False
    env.clock.advance(600)
    env.engine.reconcile()
    env.drain()
    assert ("s1?hide=true" in hides(env)) is not answered
    assert len(env.store.q("SELECT 1 FROM flows")) == answered


@pytest.mark.parametrize("full", [True, False])
def test_unknown_next_post_puts_the_decision_off(env, posts, monkeypatch, full):
    if full:
        monkeypatch.setattr("dmtrigger.flow.HOLD_MAX_ROWS", 0)
    publish(env, next_spec())
    switch(env, words=("guide",))
    env.clock.advance(600)
    posts.post("new")
    posts.down = True
    posts.comments = {"new": [("s1", USER, env.clock())]}
    comment(env, "guide", media="new")
    env.run_for(32 * 60, step=30)                        # the comment is not held any longer
    assert env.store.q("SELECT 1 FROM held_comments WHERE state IS NULL") == []
    assert state(env) is None and hides(env) == []
    posts.down = False
    env.engine.reconcile()
    env.drain()
    assert len(env.store.q("SELECT 1 FROM flow_runs")) == 1 and state(env) is None and hides(env) == []


def test_spam_that_was_held_is_hidden_once_the_post_is_known(env, posts):
    publish(env, next_spec())
    switch(env, words=("guide",))
    env.clock.advance(60)
    posts.down = True
    comment(env, "guide", media="old")
    assert len(env.store.q("SELECT 1 FROM held_comments")) == 1 and state(env) is None
    posts.down = False
    env.run_for(180, step=30)
    assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"


def claim(e, table):
    with e.store.tx() as c:
        if table == "held_comments":
            c.execute("INSERT INTO held_comments (comment_id, contact_id, event, next_at, created_at) "
                      "VALUES ('s1', ?, '{}', ?, ?)", (USER, e.clock() + 60, e.clock()))
        else:
            c.execute("INSERT INTO comment_claims (comment_id, igsid, media_id, created_at) "
                      "VALUES ('s1', ?, 'm100', ?)",
                      (USER, e.clock()))


LATER = {
    "word": (lambda e: word_add(e.store, make_spec()), "ignored"),
    "flow": (lambda e: publish(e, graph_spec(NODES, trigger="comment_keyword", word="гайд")), "ignored"),
    "claim": (lambda e: claim(e, "comment_claims"), "ignored"),
    "held": (lambda e: claim(e, "held_comments"), "would_hide"),
    "next": (lambda e: publish(e, next_spec(word="гайд")), "would_hide"),
}


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("change", LATER)
def test_everything_is_checked_again_before_the_call(env, change, by_hand):
    happens, left = LATER[change]
    switch(env, "dry" if by_hand else "on")
    comment(env, "гайд про казино", drain=False)
    if by_hand:
        moderation.decide(env.store, "s1", "hide", now=env.clock())
    assert state(env) == "queued"
    happens(env)
    job = env.worker.next_job()
    assert job["kind"] == "hide_comment"
    env.engine.run_job(job)
    if by_hand:                                          # the owner has seen the comment and decided
        assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"
    else:
        assert hides(env) == [] and state(env) == left and jobs(env)[0]["status"] == "cancelled"


def test_the_check_before_the_call_uses_the_time_of_the_comment(env):
    env.engine._skew = 0                                 # Meta has told its time already
    switch(env)
    feed(env, comment_env("гайд про казино", cid="s1", at=int(env.clock()) - 3600))
    env.engine.process_inbox()
    env.clock.advance(60)
    publish(env, next_spec(word="гайд"))                 # its post is still to come, the comment is an hour old
    env.drain()
    assert hides(env) == ["s1?hide=true"]


def test_a_flow_stopped_before_the_call_protects_nothing(env):
    switch(env)
    comment(env, "гайд про казино", drain=False)
    publish(env, graph_spec(NODES, trigger="comment_keyword", word="гайд"))
    flow_defs.stop(env.store, "flow", now=env.clock())
    env.drain()
    assert hides(env) == ["s1?hide=true"]


# ---- the person ----
@pytest.mark.parametrize("known", ["stop", "deleted", "paused"])
def test_spam_is_hidden_whatever_the_person_is(env, known):
    switch(env)
    say(env, "привет", "m1")
    if known == "deleted":
        delete_contact(env.store, USER, now=env.clock())
    with env.store.tx() as c:
        if known == "stop":
            set_consent(c, USER, "out", now=env.clock())
        if known == "paused":
            c.execute("UPDATE threads SET automation_paused_forever=1")
    comment(env)
    assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"


def test_stop_does_not_cancel_a_waiting_hide(env):
    switch(env)
    comment(env, drain=False)
    feed(env, dm_env("стоп", ts=int(env.clock() * 1000)))
    env.drain()
    assert hides(env) == ["s1?hide=true"]


# ---- switching off while a job waits ----
@pytest.mark.parametrize("change,left", [({"mode": "off"}, "would_hide"), ({"mode": "dry"}, "would_hide"),
                                         ({"words": ["ставки"]}, "ignored")])
def test_waiting_job_is_cancelled(env, change, left):
    switch(env)
    comment(env, drain=False)
    assert state(env) == "queued"
    switch(env, **change)
    assert state(env) == left and [j["status"] for j in jobs(env)] == ["cancelled"]
    env.drain()
    assert env.meta.posts() == []


@pytest.mark.parametrize("claimed", [False, True])
def test_our_own_handle_is_no_link_later_either(env, claimed):
    switch(env, links=True)
    comment(env, "казино, telegram: @studio.ai", drain=False)
    assert state(env) == "queued"
    if claimed:                                          # the settings change between the claim and the call
        with env.store.tx() as c:
            c.execute("UPDATE jobs SET status='sending', attempts=1")
    switch(env, words=(), links=True)
    if claimed:
        env.engine.run_job(jobs(env)[0])
    env.drain()
    assert hides(env) == [] and state(env) == "ignored" and jobs(env)[0]["status"] == "cancelled"


def test_a_comment_that_has_waited_before_can_be_hidden(env):
    switch(env)
    comment(env, drain=False)
    claim(env, "held_comments")
    with env.store.tx() as c:
        c.execute("UPDATE held_comments SET state='ended', event='{}'")
    env.drain()
    assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"


def test_switched_off_between_claim_and_call(env):
    switch(env)
    comment(env, drain=False)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1")
    switch(env, "off")
    env.engine.run_job(jobs(env)[0])
    assert env.meta.posts() == [] and state(env) == "would_hide" and jobs(env)[0]["status"] == "cancelled"


def test_approved_by_hand_survives_the_switch(env):
    switch(env, "dry")
    comment(env)
    moderation.decide(env.store, "s1", "hide", now=env.clock())
    switch(env, "off", words=())
    env.drain()
    assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"


# ---- failures ----
def test_crash_while_sending_repeats_the_call(env):
    switch(env)
    comment(env, drain=False)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1")
    env.worker.recover()
    env.drain()
    assert hides(env) == ["s1?hide=true"] and state(env) == "hidden"


@pytest.mark.parametrize("end", ["crash", "exception"])
def test_an_interrupted_call_counts_towards_the_hourly_cap(env, monkeypatch, end):
    env.worker.lim = replace(env.worker.lim, hide_comments_per_hour=2)
    switch(env)
    comment(env, drain=False)
    comment(env, cid="s2", user=OTHER, drain=False)
    real = env.engine.graph.transport

    def hidden_and_gone(*args):
        real(*args)
        raise KeyboardInterrupt if end == "crash" else RuntimeError

    env.engine.graph.transport = hidden_and_gone
    if end == "crash":
        with pytest.raises(KeyboardInterrupt):
            env.worker.tick()
        env.worker.recover()
    else:
        env.worker.tick()
    env.engine.graph.transport = real
    assert len(hides(env)) == 1 and [j["status"] for j in jobs(env)] == ["pending", "pending"]
    env.run_for(120, step=30)
    assert len(hides(env)) == 2
    env.run_for(3700, step=300)
    assert len(hides(env)) == 3 and state(env, "s1") == state(env, "s2") == "hidden"


def test_lost_answer_is_repeated_and_then_given_up(env):
    switch(env)
    env.meta.next_send = [(500, {})]
    comment(env)
    assert state(env) == "queued"
    env.run_for(60, step=10)
    assert len(hides(env)) == 2 and state(env) == "hidden"
    env.meta.next_send = [(500, {})] * 9
    comment(env, cid="s2")
    env.run_for(1200, step=30)
    assert len(hides(env)) == 2 + 5 and state(env, "s2") == "failed"


def test_refusal_says_nothing_about_messages(env):
    switch(env)
    env.meta.next_send = [(400, {"error": {"code": 10, "error_subcode": 2534001}})] * 6
    for n in range(6):
        comment(env, cid=f"s{n}", user=str(1000 + n))
    assert {state(env, f"s{n}") for n in range(6)} == {"failed"}
    assert not env.store.get_state("pause_private_until") and not env.store.get_state("refusals")
    with env.store.tx() as c:
        alerts.check_queue(c, now=env.clock())
    assert env.store.q("SELECT 1 FROM events WHERE type='owner_alert'") == []


def test_rejected_token_stops_and_a_new_one_goes_on(env):
    switch(env)
    env.meta.next_send = [(401, {"error": {"code": 190}})]
    comment(env, cid="s1")
    assert env.store.get_state("token_blocked") and state(env) == "queued"
    comment(env, cid="s2")
    env.run_for(60, step=20)
    assert len(hides(env)) == 1 and state(env, "s2") == "queued"
    with env.store.tx() as c:
        env.store.set_state(c, "token_blocked", False)
    env.drain()
    assert state(env, "s1") == state(env, "s2") == "hidden"


def test_account_pause_holds_the_call(env):
    switch(env)
    with env.store.tx() as c:
        env.store.set_state(c, "pause_all_until", env.clock() + 600)
    comment(env)
    assert hides(env) == [] and state(env) == "queued"
    env.run_for(660, step=60)
    assert len(hides(env)) == 1


def test_hourly_cap_is_its_own(env):
    word_add(env.store, make_spec())
    switch(env)
    cap = env.acc.limits.hide_comments_per_hour
    for n in range(cap + 3):
        comment(env, cid=f"s{n}", user=str(1000 + n), drain=False)
    env.drain(max_steps=500)
    assert len(hides(env)) == cap
    comment(env, "гайд", "word", OTHER)                  # answers go on
    assert env.store.q1("SELECT state FROM flows")["state"] == "greeted"
    env.run_for(3700, step=300)
    assert len(hides(env)) == cap + 3


def test_answers_go_first(env):
    word_add(env.store, make_spec())
    switch(env)
    comment(env, drain=False)
    env.clock.advance(5)
    comment(env, "гайд", "word", OTHER, drain=False)
    env.drain()
    assert [("hide=" in url) for url, _ in env.meta.posts()] == [False, True]


# ---- the owner decides ----
def test_restore_and_ignore(env):
    switch(env)
    comment(env)
    row = moderation.decide(env.store, "s1", "restore", now=env.clock())
    assert row["state"] == "queued" and row["waiting_for"] == "restore"
    env.meta.next_send = [(400, {"error": {"code": 100}})]
    env.drain()
    row = moderation.list_comments(env.store)[0][0]
    assert row["state"] == "hidden" and row["restore_failed"]
    moderation.decide(env.store, "s1", "restore", now=env.clock())
    env.drain()
    assert hides(env) == ["s1?hide=true", "s1?hide=false", "s1?hide=false"] and state(env) == "restored"
    env.clock.advance(60)
    comment(env)                                         # brought back for good
    assert len(hides(env)) == 3
    with pytest.raises(moderation.ModerationError) as refused:
        moderation.decide(env.store, "s1", "ignore", now=env.clock())
    assert refused.value.status == 409
    comment(env, cid="s2", drain=False)
    assert moderation.decide(env.store, "s2", "ignore", now=env.clock())["state"] == "ignored"
    env.drain()
    assert len(hides(env)) == 3


# ---- personal data ----
def dump(store):
    return repr([tuple(row) for name in store.q("SELECT name FROM sqlite_master WHERE type='table'")
                 for row in store.q(f"SELECT * FROM {name[0]}")])


def test_erasing_a_person(env):
    switch(env)
    comment(env, "казино SECRET", "s1")
    comment(env, "казино SECRET", "s2", drain=False)
    comment(env, "казино", "s3", OTHER, drain=False)
    late = comment_env("казино SECRET", cid="s4", at=env.clock() - 1)
    assert erase_contact(env.store, USER, now=env.clock())
    left = dump(env.store)
    assert "SECRET" not in left and "s1" not in left and "s2" not in left and state(env, "s3") == "queued"
    feed(env, late)
    env.drain()
    assert hides(env) == ["s1?hide=true", "s3?hide=true"] and "SECRET" not in dump(env.store)


def test_erased_while_the_call_is_under_way(env):
    switch(env)
    comment(env, drain=False)
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1")
    job = jobs(env)[0]
    real = env.engine.graph.transport

    def erased_meanwhile(*args):
        erase_contact(env.store, USER, now=env.clock())
        real(*args)
        return 500, {}, b"{}"

    env.engine.graph.transport = erased_meanwhile
    env.engine.run_job(job)
    assert jobs(env)[0]["status"] == "cancelled" and state(env) is None and USER not in dump(env.store)


def test_another_account_starts_empty(env):
    switch(env)
    comment(env, drain=False)
    erase_account(env.store, now=env.clock())
    assert env.store.q("SELECT 1 FROM hidden_comments") == [] and jobs(env) == []
    assert moderation.view(env.store)["words"] == [WORD]


def test_texts_go_with_the_other_messages(env):
    switch(env)
    comment(env)
    comment(env, cid="s2", drain=False)
    env.clock.advance(3600)
    forget_older(env.store, env.clock())
    rows = {r["comment_id"]: r for r in env.store.q("SELECT * FROM hidden_comments")}
    assert (rows["s1"]["text"], rows["s1"]["contact_id"]) == ("", None) and rows["s2"]["text"] == SPAM
    assert [r["comment_id"] for r in moderation.list_comments(env.store)[0]] == ["s2"]
    comment(env)                                         # still known, so not hidden again
    assert hides(env).count("s1?hide=true") == 1
    env.clock.advance(10 * 86400)
    env.engine.housekeeping()
    assert state(env) is None


def test_existing_database_gets_the_table(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    with store.tx() as c:
        ensure_contact(c, USER, now=1.0)
    store.close()
    con = sqlite3.connect(path)
    con.execute("DROP TABLE hidden_comments")
    con.commit()
    con.close()
    store = Store(path)
    assert moderation.view(store) == {"mode": "off", "words": [], "links": False,
                                      "counts": dict.fromkeys(moderation.STATES, 0)}
    assert store.q1("SELECT COUNT(*) n FROM contacts")["n"] == 1 and moderation.list_comments(store) == ([], 0)
    store.close()


# ---- other messengers ----
def page_comment(e, cid="100_1", text=SPAM, sender="42", **value):
    return {"object": "page", "entry": [{"id": "100200", "time": int(e.clock()), "changes": [{
        "field": "feed", "value": {
        "item": "comment", "verb": "add", "comment_id": cid, "post_id": "100200_9", "message": text,
        "created_time": int(e.clock()), "from": {"id": sender, "name": "Anna Smith"}, **value}}]}]}


def test_facebook_page(tmp_path):
    e = channel_env(tmp_path, "messenger", account_id="100200")
    switch(e)
    for body in (page_comment(e), page_comment(e, parent_id="x"), page_comment(e, "100_2", sender="100200")):
        e.feed(body)
    e.drain()
    calls = [(url, body) for _, url, body in e.net.calls if body and "is_hidden" in body]
    assert calls == [("https://graph.facebook.com/v24.0/100_1", {"is_hidden": True})]
    assert moderation.list_comments(e.store)[0][0]["contact"]["first_name"] == "Anna"
    moderation.decide(e.store, "100_1", "restore", now=e.clock())
    e.drain()
    assert e.net.calls[-1][2] == {"is_hidden": False} and state(e, "100_1") == "restored"
    e.store.close()


def test_who_can_hide():
    from dmtrigger.channels import channel_class
    from dmtrigger.config import CHANNELS
    from dmtrigger.meta import Graph

    assert Graph.can_hide_comments
    assert [n for n in CHANNELS if n != "instagram" and channel_class(n).can_hide_comments] == ["messenger"]
