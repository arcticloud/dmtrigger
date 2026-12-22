"""Comments while the account changes, Meta answers badly or our own code fails (flow.on_comment, flow.release_held)."""
import json
import random
from email.utils import formatdate

import pytest
from conftest import IG, comment_env, dm_env, feed, make_spec, postback_env, publish
from test_next_media import bound, comment, held, meta, spec, started, wait  # noqa: F401

from dmtrigger import admin, contacts, erasure
from dmtrigger.flow import Engine, _last_page

DAY = 86400


def wrap(env, change):
    """Let `change(url, answer)` replace what Meta answers to a read; None keeps the answer."""
    inner = env.engine.graph.transport

    def transport(method, url, headers, body):
        answer = inner(method, url, headers, body)
        return method == "GET" and change(url, answer) or answer
    env.engine.graph.transport = transport


def write(env, cid, user, media="new", word="guide", at=None):
    feed(env, comment_env(word, cid=cid, user=user, media=media, at=int(at or env.clock()), username="u" + user))


def nothing_about_people(env):
    return not any(env.store.q(f"SELECT 1 FROM {table}") for table in (
        "contacts", "flow_runs", "flows", "comment_claims", "held_comments", "hidden_comments", "messages"))


def restart(env):
    env.engine = env.worker.e = Engine(env.acc, env.store, env.engine.graph, rng=random.Random(1), clock=env.clock)


# ------------------------------------------------------------------ the account changes during a read
def change_account(env, how):
    if how == "erased":
        erasure.erase_account(env.store, now=env.clock())
    else:
        token, ig = ("other", "178400") if how == "switched" else ("", "")
        env.engine.use_account(ig, "")
        env.engine.graph.use(token, ig)


@pytest.mark.parametrize("how", ["erased", "switched", "disconnected"])
@pytest.mark.parametrize("word, read", [("guide", "/media?"), ("guide", "fields=caption"),
                                        ("guide", "fields=timestamp"), ("legacy", "/media?")])
def test_a_comment_of_the_previous_account_is_dropped(env, meta, how, word, read):
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    reads = []

    def during(url, answer):
        if read in url and not reads:
            reads.append(url)
            change_account(env, how)
    wrap(env, during)
    write(env, "one", "901", media="theirs", word=word)
    env.drain()
    assert reads and nothing_about_people(env) and bound(env, "b") == [None]


def test_the_other_comments_of_the_same_delivery_are_dropped_too(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.during = lambda: change_account(env, "erased")
    envelope = comment_env("guide", cid="one", user="901", media="theirs", at=int(env.clock()))
    envelope["entry"] += comment_env("guide", cid="two", user="902", media="theirs", at=int(env.clock()))["entry"]
    feed(env, envelope)
    env.drain()
    assert nothing_about_people(env)


def test_the_queue_of_the_previous_account_is_dropped(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    new = json.dumps(dm_env("a question to the new account", mid="new", user="903")).encode()

    def during():
        meta.during = lambda: None
        change_account(env, "erased")
        assert env.engine.ingest(new)                        # it gets the number of the comment
    meta.during = during
    write(env, "one", "901", media="theirs")
    feed(env, dm_env("a question to the old one", mid="old", user="902"))
    env.engine.process_inbox()
    assert nothing_about_people(env)
    assert [tuple(r) for r in env.store.q("SELECT id, processed_at FROM inbox")] == [(1, None)]
    env.engine.process_inbox()
    assert [r["igsid"] for r in env.store.q("SELECT igsid FROM contacts")] == ["903"]


def referral_env(user):
    """An opened ig.me link; Meta gives this event no id."""
    envelope = postback_env("x", user=user)
    del envelope["entry"][0]["messaging"][0]["postback"]
    envelope["entry"][0]["messaging"][0]["referral"] = {"ref": "sale", "source": "SHORTLINK", "type": "OPEN_THREAD"}
    return envelope


def story_env(user):
    envelope = dm_env("guide", user=user, mid="story")
    envelope["entry"][0]["messaging"][0]["message"]["reply_to"] = {"story": {"id": "s1", "url": "https://x.example/1"}}
    return envelope


@pytest.mark.parametrize("how", ["erased", "switched", "disconnected"])
@pytest.mark.parametrize("other", [dm_env("hello", user="902"), postback_env("dmtrigger:1:get:1", user="902"),
                                   referral_env("902"), story_env("902")], ids=["message", "press", "link", "story"])
@pytest.mark.parametrize("late", [False, True], ids=["after a comment", "inside the handler"])
def test_no_event_of_the_previous_account_is_handled(env, meta, monkeypatch, how, other, late):
    link = {**spec("opened"), "triggers": [{"id": "t", "type": "ref_link", "match": {"ref": ["sale"]}}]}
    publish(env, link)
    publish(env, spec("b"))
    env.clock.advance(60)
    if late:                                # between the look at the row and the transaction of the handler
        plain, looks = env.engine._moved, []

        def moved(account):
            answer = plain(account)
            if len(looks) == 0:
                change_account(env, how)
            looks.append(answer)
            return answer
        monkeypatch.setattr(env.engine, "_moved", moved)
        monkeypatch.setattr(env.engine, "_forget_posts", lambda: None)
        feed(env, other)
    else:
        meta.during = lambda: change_account(env, how)
        envelope = comment_env("guide", cid="one", user="901", media="theirs", at=int(env.clock()))
        envelope["entry"] += other["entry"]
        feed(env, envelope)
    env.engine.process_inbox()
    assert nothing_about_people(env) and not env.store.q("SELECT 1 FROM seen_events")


def test_the_first_event_of_the_new_account_is_not_lost(env, meta, monkeypatch):
    """The account changes and the event arrives between two reads of process_inbox."""
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    plain = env.store.q

    def q(sql, *args):
        if "FROM inbox" in sql:
            monkeypatch.setattr(env.store, "q", plain)
            change_account(env, "erased")
            change_account(env, "switched")
            envelope = comment_env("legacy", cid="one", user="901", at=int(env.clock()))
            envelope["entry"][0]["id"] = "178400"
            assert env.engine.ingest(json.dumps(envelope).encode())
        return plain(sql, *args)
    monkeypatch.setattr(env.store, "q", q)
    env.engine.process_inbox()
    assert [r["processed_at"] for r in env.store.q("SELECT processed_at FROM inbox")] == [None]
    env.engine.process_inbox()
    assert [r["comment_id"] for r in env.store.q("SELECT comment_id FROM comment_claims")] == ["one"]


def test_the_new_account_does_not_wait_for_the_posts_of_the_old_one(env, meta):
    publish(env, spec("b"))
    env.clock.advance(60)
    write(env, "one", "901", media="old")
    env.drain()
    asked = len(meta.asked)
    assert asked and env.engine._old_posts
    change_account(env, "erased")
    change_account(env, "switched")
    assert not env.engine._old_posts and env.engine._newest_posts == (None, None)
    env.engine.reconcile()
    assert len(meta.asked) == asked + 1


def test_the_caption_of_the_previous_account_is_not_kept(env, meta):
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    wrap(env, lambda url, answer: "fields=caption" in url and change_account(env, "erased"))
    write(env, "one", "901", media="theirs", word="hello")
    env.drain()
    assert not env.store.q("SELECT 1 FROM media_home")


@pytest.mark.parametrize("old", [True, False])
def test_a_refusal_of_the_old_token_does_not_stop_the_new_one(env, meta, old):
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())

    def refuse(url, answer):
        if "fields=caption" in url:
            if old:
                env.engine.graph.use("renewed", IG)
            return 400, {}, b'{"error": {"code": 190}}'
    wrap(env, refuse)
    write(env, "one", "901", media="theirs", word="hello")
    env.drain()
    assert bool(env.store.get_state("token_blocked")) is not old


def test_a_refused_send_of_the_old_token(env):
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    inner = env.engine.graph.transport

    def transport(method, url, headers, body):
        if method != "POST":
            return inner(method, url, headers, body)
        env.engine.graph.use("renewed", IG)
        return 400, {}, b'{"error": {"code": 190}}'
    env.engine.graph.transport = transport
    write(env, "one", "901", word="legacy")
    env.drain()
    assert env.store.q("SELECT 1 FROM sends WHERE error_code=190") and not env.store.get_state("token_blocked")


def test_a_crash_leaves_no_reply_for_a_person_who_said_stop(env):
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    write(env, "one", "901", word="legacy")
    env.engine.process_inbox()
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending' WHERE kind='greet_comment'")
        contacts.set_consent(c, "901", "out", now=env.clock())
    env.worker.recover()
    assert not env.store.q("SELECT 1 FROM jobs WHERE kind='comment_reply'")


@pytest.mark.parametrize("paging, ends", [(None, True), ({}, True), ({"cursors": {}}, True), ({"next": "x"}, False),
                                          ([], False), ("", False), (0, False), (False, False), ("x", False)])
def test_only_a_well_formed_answer_ends_the_list(paging, ends):
    assert _last_page({"data": [], "paging": paging}) is ends
    assert _last_page({"data": []}) and not _last_page({"paging": {}})


def test_polling_stops_when_the_account_changes(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    env.clock.advance(3600)
    for post in ("p1", "p2"):
        meta.post(post, env.clock() - 1000)
        meta.comments[post] = [(f"{post}-{n}", f"9{post[1]}{n}", env.clock() - 600) for n in range(3)]
    reads = []

    def during(url, answer):
        if "/comments?" in url:
            reads.append(url)
            change_account(env, "erased")
    wrap(env, during)
    assert env.engine.reconcile() == 0 and len(reads) == 1 and nothing_about_people(env)


def test_a_comment_put_aside_is_dropped_with_its_account(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.down = True
    write(env, "one", "901")
    env.drain()
    meta.down, meta.during = False, lambda: change_account(env, "erased")
    assert held(env) == 1
    wait(env, 90)
    assert nothing_about_people(env)


def test_a_person_who_sent_stop_comments_while_the_account_changes(env, meta):
    publish(env, spec())
    feed(env, dm_env("STOP", user="901", mid="stop", ts=int(env.clock() * 1000)))
    env.drain()
    env.clock.advance(60)
    meta.during = lambda: change_account(env, "erased")
    write(env, "one", "901", media="theirs")
    env.drain()
    assert nothing_about_people(env)


def test_a_renewed_token_is_still_the_same_account(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    meta.post("new")
    meta.during = lambda: env.engine.graph.use("EAArenewed", IG)
    assert comment(env, "new") == "flow"


# ------------------------------------------------------------------ pages of the list
@pytest.mark.parametrize("fault, reads", [("bad cursor", 1), ("no cursor", 1), ("no paging", 1), ("same page", 2),
                                          ("empty body", 2)])
def test_a_broken_page_binds_nothing(env, meta, fault, reads):
    env.clock.advance(60)
    publish(env, spec())
    for n in range(250):
        env.clock.advance(60)
        meta.post(f"p{n}")
    broken = [True]

    def change(url, answer):
        if "/media?" not in url or not broken[0]:
            return None
        page = json.loads(answer[2])
        if fault == "bad cursor":
            page["paging"]["cursors"]["after"] = "bad cursor"
        elif fault == "no cursor":
            del page["paging"]["cursors"]
        elif fault == "no paging":
            page["paging"] = "oops"
        elif fault == "same page":
            page["paging"]["cursors"]["after"] = "100"
        elif "after=" in url:
            return 200, {}, b"<html>"
        return 200, {}, json.dumps(page).encode()
    wrap(env, change)
    comment(env, "p249")
    assert bound(env) == [None] and len(meta.asked) == reads
    broken[0] = False
    env.clock.advance(60)
    comment(env, "p249")
    assert bound(env) == ["p0"]


# ------------------------------------------------------------------ the clock is not compared yet
def test_a_wrong_clock_and_no_answer_from_meta(env, meta):
    """Our clock is 400 seconds ahead, so the comment looks older than the publication."""
    publish(env, spec("z", whole_word=["guide", "price"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.post("new", env.clock() - 400)
    env.clock.advance(10)
    meta.down = True
    write(env, "first", "900", at=env.clock() - 400)
    env.drain()
    assert started(env, "first") is None and held(env) == 1
    assert comment(env, "new", word="price") == "z", "nobody waits for this word"
    meta.down, meta.headers = False, {"Date": formatdate(env.clock() - 400, usegmt=True)}
    meta.during = lambda: meta.headers.update(Date=formatdate(env.clock() - 400, usegmt=True))
    wait(env, 90)
    assert started(env, "first") == "b" and held(env) == 0


def test_an_unknown_clock_ends_with_the_usual_half_an_hour(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.down = True
    write(env, "first", "900", at=env.clock() - 400)
    env.drain()
    wait(env, 29 * 60)
    assert started(env, "first") is None and held(env) == 1
    wait(env, 120)
    assert started(env, "first") == "z" and held(env) == 0


# ------------------------------------------------------------------ the wait of a comment
@pytest.fixture
def expired(env, meta):
    """The comment waited for half an hour, and no other flow wanted it."""
    publish(env, spec("b"))
    env.clock.advance(600)
    meta.down = True
    write(env, "first", "900")
    env.drain()
    assert held(env) == 1
    wait(env, 31 * 60)
    assert held(env) == 0 and started(env, "first") is None
    return meta


def test_a_comment_waits_only_once(env, expired):
    restart(env)
    publish(env, spec("z", whole_word=["guide"]))
    write(env, "first", "900", at=env.clock() - 1900)           # delivered or polled again
    env.drain()
    assert held(env) == 0 and started(env, "first") == "z"


def test_what_is_kept_about_it(env, expired):
    row = env.store.q1("SELECT * FROM held_comments")
    assert row["comment_id"] == "first" and row["event"] == "{}"
    env.clock.advance(3 * DAY - 3600)
    env.engine.housekeeping()
    assert env.store.q("SELECT 1 FROM held_comments")
    env.clock.advance(2 * DAY)
    env.engine.housekeeping()
    assert not env.store.q("SELECT 1 FROM held_comments")


@pytest.mark.parametrize("who", ["person", "account"])
def test_erasure_takes_the_mark_too(env, expired, who):
    if who == "person":
        assert erasure.erase_contact(env.store, "900", now=env.clock())
    else:
        erasure.erase_account(env.store, now=env.clock())
    assert not env.store.q("SELECT 1 FROM held_comments")


# ------------------------------------------------------------------ our own code fails
@pytest.fixture
def failing(env, meta, monkeypatch):
    """Two comments wait; answering the first one fails as often as the list says."""
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.post("new")
    meta.down = True
    write(env, "first", "900")
    write(env, "second", "901")
    env.drain()
    assert held(env) == 2
    meta.down = False
    plain, left = Engine._start_comment_graph, []

    def start(self, c, e, at, *, now):
        done = plain(self, c, e, at, now=now)
        if e.comment_id == "first" and left:
            left.pop()
            raise RuntimeError
        return done
    monkeypatch.setattr(Engine, "_start_comment_graph", start)
    return left


def test_a_failed_answer_is_tried_again(env, failing):
    failing += [1, 1]
    wait(env, 60)
    assert started(env, "second") == "b" and started(env, "first") is None and held(env) == 1
    wait(env, 300)
    assert started(env, "first") == "b" and held(env) == 0 and not failing


def test_a_comment_that_always_fails_is_given_up(env, meta, failing):
    failing += [1] * 50
    wait(env, 2 * 3600)
    assert held(env) == 0 and started(env, "first") is None and started(env, "second") == "b"
    assert len(failing) == 45
    meta.comments["new"] = [("first", "900", env.clock() - 7200), ("third", "902", env.clock() - 600)]
    env.engine.reconcile()
    assert started(env, "third") == "b", "polling goes on after it"
    failing.clear()
    env.clock.advance(60)
    env.engine.reconcile()
    assert started(env, "first") == "b", "and repairs it later"


def test_a_row_that_cannot_be_read_does_not_stop_the_others(env, failing):
    env.store.q("UPDATE held_comments SET event='{}' WHERE comment_id='first'")
    wait(env, 60)
    assert started(env, "second") == "b"


# ------------------------------------------------------------------ one list a minute, whoever asks
def test_polling_uses_the_list_that_a_comment_has_just_read(env, meta):
    publish(env, spec())
    env.clock.advance(600)
    meta.post("new", env.clock() - 300)
    meta.comments["new"] = [("lost", "900", env.clock() - 200)]
    assert comment(env, "new", word="hello") is None and meta.asked == [100]
    env.engine.reconcile()
    assert meta.asked == [100] and started(env, "lost") == "flow"
    env.clock.advance(60)
    env.engine.reconcile()
    assert meta.asked == [100, 10]


def test_polling_respects_the_rest_after_a_long_list(env, meta):
    env.clock.advance(60)
    publish(env, spec())
    for n in range(1200):
        env.clock.advance(60)
        meta.post(f"p{n}")
    publish(env, spec("z", whole_word=["price", "lost"]))
    comment(env, "p1199")
    env.clock.advance(10 * 60)
    meta.comments["p1199"] = [("lost", "900", env.clock() - 300)]
    env.engine.reconcile()
    assert len(meta.asked) == 10 and bound(env) == [None]
    assert env.store.q("SELECT 1 FROM held_comments WHERE comment_id='lost'"), "the comment itself was found"


def test_polling_comes_back_when_the_list_was_not_answered(env, meta):
    publish(env, spec())
    env.clock.advance(600)
    meta.post("new", env.clock() - 300)
    meta.comments["new"] = [("lost", "900", env.clock() - 200)]
    lists = []
    wrap(env, lambda url, answer: lists.append(url) if "/media?" in url else None)
    meta.down = True
    comment(env, "new", word="hello")
    meta.down = False
    assert env.engine.reconcile() == 0 and len(lists) == 1
    env.clock.advance(60)
    env.engine.reconcile()
    assert len(lists) == 2 and started(env, "lost") == "flow"


def test_the_list_of_the_previous_account_is_not_used(env, meta):
    publish(env, spec())
    env.clock.advance(600)
    meta.post("theirs", env.clock() - 300)
    comment(env, "theirs", word="hello")
    change_account(env, "erased")
    reads = []
    wrap(env, lambda url, answer: reads.append(url))
    env.engine.reconcile()
    assert not any("/comments?" in url for url in reads)


# ------------------------------------------------------------------ a dead token
@pytest.mark.parametrize("read", ["fields=caption", "/comments?"])
def test_a_rejected_token_stops_the_account(env, meta, read):
    env.clock.advance(600)
    meta.post("new", env.clock() - 300)
    wrap(env, lambda url, answer: (400, {}, b'{"error": {"code": 190}}') if read in url else None)
    if read == "fields=caption":
        comment(env, "new")
    else:
        env.engine.reconcile()
    assert env.store.get_state("token_blocked") is True
    assert env.store.q1("SELECT COUNT(*) n FROM events WHERE type='owner_alert'")["n"] == 1
