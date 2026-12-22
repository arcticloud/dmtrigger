"""`match.next_media`: a flow published before the post it is for."""
import json
import random
import time
import urllib.parse
from email.utils import formatdate

import pytest
from channel_env import channel_env
from conftest import comment_env, feed, graph_spec, publish

from dmtrigger import erasure, flow_defs, next_media
from dmtrigger.flow import Engine
from dmtrigger.flow_spec import ValidationError, parse_draft, parse_spec
from dmtrigger.runtime import simulate

FIRST = {"type": "message", "blocks": [{"type": "text", "text": "Press"}, {"type": "buttons", "buttons": [
    {"id": "b", "type": "postback", "title": "Get", "next": "end"}]}]}


def spec(flow_id="flow", word="guide", trigger_id="t", **match):
    made = graph_spec({"first": FIRST}, trigger="comment_keyword", word=word, flow_id=flow_id,
                      **(match or {"next_media": True}))
    made["triggers"][0]["id"] = trigger_id
    return made


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(at))


class Feed:
    """Meta's list of posts and their comments; counts how often the list is read."""

    def __init__(self, env):
        self.env, self.posts, self.comments, self.asked, self.down, self.headers = env, [], {}, [], False, {}
        self.unlisted, self.single = {}, []         # posts Meta tells about only by themselves
        self.during = lambda: None                  # happens while the list is being read
        self.plain = env.engine.graph.transport
        env.engine.graph.transport = self

    def post(self, media_id, at=None):
        self.posts.insert(0, (media_id, self.env.clock() if at is None else at))

    def __call__(self, method, url, headers, body):
        path, _, query = url.partition("?")
        if query == "fields=timestamp":
            media_id = path.rsplit("/", 1)[1]
            self.single.append(media_id)
            if self.down or media_id not in self.unlisted:
                return 400, {}, b'{"error": {"code": 100}}'
            return 200, self.headers, json.dumps({"timestamp": iso(self.unlisted[media_id])}).encode()
        if method != "GET" or not path.endswith(("/media", "/comments")):
            return self.plain(method, url, headers, body)
        if self.down:
            return 500, {}, b'{"error": {"code": 2}}'
        if path.endswith("/comments"):
            rows = [{"id": cid, "text": "guide", "timestamp": iso(at), "from": {"id": user, "username": "u" + user}}
                    for cid, user, at in self.comments.get(path.split("/")[-2], ())]
            return 200, self.headers, json.dumps({"data": rows}).encode()
        asked = urllib.parse.parse_qs(query)
        limit, start = int(asked["limit"][0]), int(asked.get("after", ["0"])[0])
        self.asked.append(limit)
        page = {"data": [{"id": i, "timestamp": iso(at)} for i, at in self.posts[start:start + limit]]}
        if len(self.posts) > start + limit:
            page["paging"] = {"cursors": {"after": str(start + limit)}, "next": "https://graph.instagram.com/next"}
        self.during()
        return 200, self.headers, json.dumps(page).encode()


@pytest.fixture
def meta(env):
    env.clock.advance(0.5)
    made = Feed(env)
    made.post("old", env.clock() - 86400)
    return made


numbers = iter(range(10_000, 99_999))


def comment(env, media, word="guide"):
    """One comment of a new person. Returns the flow that it started."""
    n = str(next(numbers))
    feed(env, comment_env(word, cid="c" + n, user=n, media=media, at=int(env.clock()), username="u" + n))
    env.drain()
    return started(env, "c" + n)


def started(env, cid):
    row = env.store.q1("SELECT flow_id FROM flow_runs WHERE source_event_id=?", ("comment:" + cid,))
    return row and row["flow_id"]


def bound(env, flow_id="flow"):
    return [row["media_id"] for row in flow_defs.get_flow(env.store, flow_id)["next_media"]]


def republish(env, document):
    flow_defs.save_flow(env.store, document, create=False, now=env.clock())
    flow_defs.publish(env.store, document["id"], now=env.clock())


# ------------------------------------------------------------------ what it answers under
def test_only_the_first_post_after_the_publication_starts_the_flow(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    assert comment(env, "old") is None and bound(env) == [None]
    env.clock.advance(3600)
    meta.post("new")
    env.clock.advance(30)
    assert comment(env, "new", word="hello") is None
    assert comment(env, "new") == "flow" and bound(env) == ["new"]
    env.clock.advance(3600)
    meta.post("newer")
    env.clock.advance(30)
    assert comment(env, "newer") is None and comment(env, "old") is None and comment(env, "new") == "flow"


def test_the_earliest_of_several_new_posts_wins_whatever_gets_the_first_comment(env, meta):
    publish(env, spec())
    for media_id in ("new", "newer"):
        env.clock.advance(600)
        meta.post(media_id)
    assert comment(env, "newer") is None and bound(env) == ["new"]
    assert comment(env, "new") == "flow"


def test_posts_of_one_second(env, meta):
    publish(env, spec())                            # half a second before, but Meta cuts the fraction off
    meta.post("same")
    meta.post("same-too")
    assert comment(env, "same-too") is None and comment(env, "same") == "flow"


def test_a_post_behind_many_newer_ones_is_found(env, meta):
    env.clock.advance(60)
    publish(env, spec())
    for n in range(40):
        env.clock.advance(600)
        meta.post(f"p{n}")
    env.engine.reconcile()                          # its own list has only the 10 newest
    assert bound(env) == ["p0"] and meta.asked == [10, 100]


@pytest.mark.parametrize("skew", [-400, 400])
def test_the_clock_of_the_server_is_wrong(env, meta, skew):
    """`skew`: how far Meta's clock is ahead of ours."""
    meta.post("before", env.clock() + skew - 60)
    publish(env, spec())
    env.clock.advance(100)
    meta.post("new", env.clock() + skew)
    env.clock.advance(10)
    meta.headers = {"Date": formatdate(env.clock() + skew, usegmt=True)}
    assert comment(env, "before") is None and comment(env, "new") == "flow"


def test_more_new_posts_than_one_page(env, meta):
    env.clock.advance(60)
    publish(env, spec())
    for n in range(250):
        env.clock.advance(60)
        meta.post(f"p{n}")
    assert comment(env, "p249") is None and bound(env) == ["p0"] and meta.asked == [100, 100, 100]


def test_a_list_that_does_not_reach_the_publication_binds_nothing(env, meta):
    env.clock.advance(60)
    publish(env, spec())
    for n in range(1200):
        env.clock.advance(60)
        meta.post(f"p{n}")
    env.clock.advance(30)
    publish(env, spec("late", word="late"))
    meta.post("p1200", env.clock() + 1)
    env.engine.reconcile()
    assert bound(env) == [None] and bound(env, "late") == ["p1200"] and len(meta.asked) == 10


def test_a_slow_answer_is_not_a_wrong_clock(env, meta):
    meta.post("before", env.clock() - 4)
    publish(env, spec())
    env.clock.advance(60)

    def slow():
        meta.headers = {"Date": formatdate(env.clock(), usegmt=True)}
        env.clock.advance(8)
    meta.during = slow
    assert comment(env, "before") is None and bound(env) == [None]


def test_a_comment_from_before_the_publication(env, meta):
    env.clock.advance(100)
    publish(env, spec())
    written = int(env.clock()) - 30
    env.clock.advance(60)
    meta.post("new")
    assert comment(env, "new") == "flow"
    feed(env, comment_env("guide", cid="early", user="77", media="new", at=written))
    env.drain()
    assert started(env, "early") is None


def test_messenger(tmp_path):
    e = channel_env(tmp_path, "messenger", account_id="500100")
    now, posts = e.clock(), []

    def answer(method, url, body):
        if "/published_posts" in url:
            return 200, {"data": [{"id": i, "created_time": iso(at)} for i, at in posts]}
        if "fields=created_time" in url:
            return 200, {"created_time": iso(now - 9e6), "id": "x"}
        return 200, {"recipient_id": "7001", "message_id": "m"} if method == "POST" else {"id": "x"}
    e.net.answer = answer

    def write(cid, user, post):
        value = {"item": "comment", "verb": "add", "comment_id": cid, "post_id": post, "message": "guide",
                 "created_time": int(e.clock()), "from": {"id": user, "name": "Ann Example"}}
        e.feed({"object": "page", "entry": [{"id": "500100", "changes": [{"field": "feed", "value": value}]}]})
        e.drain()
        return started(e, cid)
    posts.append(("500100_1", now - 3600))
    publish(e, spec())
    e.clock.advance(60)
    posts.insert(0, ("500100_2", e.clock()))
    assert write("0_1", "7003", "500100_0") is None and not e.store.q("SELECT 1 FROM held_comments")
    e.clock.advance(60)
    assert write("2_1", "7001", "500100_1") is None and write("2_2", "7002", "500100_2") == "flow"
    e.store.close()


# ------------------------------------------------------------------ Graph calls and failures
def test_many_comments_under_one_unknown_post_ask_once(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    for media in ("ancient", "ancient", "old", "ancient", "old"):
        assert comment(env, media) is None
    assert meta.asked == [100]
    env.clock.advance(60)
    meta.post("new")
    assert [comment(env, "new") for _ in range(5)] == ["flow"] * 5
    assert meta.asked == [100, 100]
    env.clock.advance(60)
    assert comment(env, "unheard-of") is None and meta.asked == [100, 100], "nothing waits any more"


def test_comments_under_an_old_catalogue_share_one_read_a_minute(env, meta):
    for n in range(300):
        meta.posts.append((f"o{n}", env.clock() - 90000 - n * 60))
    publish(env, spec())
    for _ in range(3):
        for n in range(0, 300, 20):
            assert comment(env, f"o{n}", word="hello") is None
        env.clock.advance(30)
    assert meta.asked == [100, 100]


def test_a_post_that_the_list_does_not_show_yet_is_asked_about_again(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    assert comment(env, "new", word="hello") is None
    meta.post("new")
    env.clock.advance(60)
    assert comment(env, "new") == "flow" and meta.asked == [100, 100]


def test_a_code_word_under_the_new_post_binds_it_too(env, meta):
    from dmtrigger import admin
    from conftest import make_spec
    assert admin.word_add(env.store, make_spec(word="legacy"), now=env.clock())
    publish(env, spec())
    env.clock.advance(60)
    meta.post("new")
    assert comment(env, "new", word="legacy") is None and bound(env) == ["new"]
    assert env.store.q1("SELECT source, media_id FROM flows")["media_id"] == "new"


def test_polling_stops_when_a_comment_led_to_a_pause(env, meta):
    env.clock.advance(3600)
    for n in range(3):
        meta.post(f"p{n}", env.clock() - 1000 + n)
        meta.comments[f"p{n}"] = [(f"c{n}", f"80{n}", env.clock() - 600)]
    read = []

    def limited(method, url, headers, body):
        read.append(url.partition("?")[0].rsplit("/", 1)[1])
        if "fields=caption" in url:
            return 400, {}, b'{"error": {"code": 4}}'
        return meta(method, url, headers, body)
    env.engine.graph.transport = limited
    env.engine.reconcile()
    assert read == ["media", "comments", "p2"]


def test_no_reading_without_such_a_trigger(env, meta):
    publish(env, spec(media_ids=["m1"]))
    assert comment(env, "m2") is None and comment(env, "m1") == "flow" and meta.asked == []


def test_a_failing_read_loses_no_comment(env, meta):
    publish(env, spec())
    env.clock.advance(600)
    meta.post("new")
    meta.down = True
    calls = []
    meta.plain, plain = lambda *a: (calls.append(a[1]), plain(*a))[1], meta.plain
    people = [str(n) for n in range(4)]
    for n in people:
        feed(env, comment_env("guide", cid="lost" + n, user="90" + n, media="new", at=int(env.clock())))
    env.drain()
    meta.comments["new"] = [("lost" + n, "90" + n, env.clock()) for n in people]
    assert not any(started(env, "lost" + n) for n in people) and bound(env) == [None]
    env.clock.advance(600)
    env.engine.reconcile()
    assert bound(env) == [None]
    meta.down = False
    env.clock.advance(60)                           # the list is read once a minute, also after a failure
    env.engine.reconcile()
    env.engine.reconcile()
    env.drain()
    assert bound(env) == ["new"] and [started(env, "lost" + n) for n in people] == ["flow"] * 4
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs")["n"] == 4


def test_failing_reads_back_off(env, meta):
    publish(env, spec())
    asked = []

    def broken(method, url, headers, body):
        asked.append(url)
        return 500, {}, b'{"error": {"code": 2}}'
    env.engine.graph.transport = broken
    for media in ("a", "b", "c"):
        comment(env, media)
    assert sum("/media?" in url for url in asked) == 1
    env.clock.advance(61)
    comment(env, "a")
    assert sum("/media?" in url for url in asked) == 2


def test_a_pause_of_the_account_stops_the_reading(env, meta):
    publish(env, spec())
    with env.store.tx() as c:
        env.store.set_state(c, "pause_all_until", env.clock() + 600)
    assert comment(env, "new") is None and meta.asked == []


# ------------------------------------------------------------------ comments that are put aside
def held(env):
    return env.store.q1("SELECT COUNT(*) n FROM held_comments WHERE state IS NULL")["n"]


def wait(env, seconds):
    for _ in range(0, seconds, 30):
        env.clock.advance(30)
        env.drain()


@pytest.fixture
def outage(env, meta):
    """`z` answers under any post, `b` only under the next one and goes first.
    Meta does not answer when the first comment arrives."""
    publish(env, spec("z", whole_word=["guide", "price"]))
    publish(env, spec("b"))
    env.clock.advance(600)
    meta.post("new")
    meta.down = True
    feed(env, comment_env("guide", cid="first", user="900", media="new", at=int(env.clock()), username="ann"))
    env.drain()
    return meta


def test_a_comment_waits_for_meta_and_reaches_the_right_flow(env, outage):
    assert started(env, "first") is None and held(env) == 1
    env.engine = env.worker.e = Engine(env.acc, env.store, env.engine.graph, rng=random.Random(1), clock=env.clock)
    wait(env, 300)
    assert started(env, "first") is None and held(env) == 1
    outage.down = False
    wait(env, 120)
    assert started(env, "first") == "b" and held(env) == 0
    feed(env, comment_env("guide", cid="first", user="900", media="new", at=int(env.clock()) + 1, username="ann"))
    env.drain()
    assert env.store.q1("SELECT COUNT(*) n FROM flow_runs")["n"] == 1 and held(env) == 0


def test_nobody_else_takes_it_for_half_an_hour(env, outage):
    wait(env, 29 * 60)
    assert started(env, "first") is None and held(env) == 1
    wait(env, 120)
    assert started(env, "first") == "z" and held(env) == 0


def test_a_comment_that_no_waiting_trigger_wants_is_not_delayed(env, outage):
    assert comment(env, "new", word="price") == "z" and comment(env, "new", word="hello") is None and held(env) == 1


def test_too_many_comments(env, outage, monkeypatch):
    monkeypatch.setattr("dmtrigger.flow.HOLD_MAX_ROWS", 2)
    assert comment(env, "new") is None and comment(env, "new") == "z" and held(env) == 2


@pytest.mark.parametrize("end", [flow_defs.stop, flow_defs.delete_flow])
def test_the_end_of_the_flow_releases_its_comments(env, outage, end):
    end(env.store, "b", now=env.clock())
    wait(env, 60)
    assert started(env, "first") == "z" and held(env) == 0


def test_erasure_of_a_person(env, outage):
    assert erasure.erase_contact(env.store, "900", now=env.clock()) and not env.store.q("SELECT 1 FROM held_comments")
    outage.down = False
    feed(env, comment_env("guide", cid="first", user="900", media="new", at=int(env.clock()) - 1, username="ann"))
    env.drain()
    assert started(env, "first") is None and env.store.q("SELECT 1 FROM contacts") == []


def test_the_account_changes_while_comments_wait(env, outage):
    erasure.erase_account(env.store, now=env.clock())
    assert not env.store.q("SELECT 1 FROM held_comments")


def test_an_erasure_during_the_question(env, outage):
    outage.down = False
    outage.during = lambda: erasure.erase_contact(env.store, "900", now=env.clock())
    wait(env, 120)
    assert started(env, "first") is None and env.store.q("SELECT 1 FROM contacts") == []


def test_an_old_post_beyond_the_list_is_asked_about_once(env, meta):
    for n in range(150):
        meta.posts.append((f"o{n}", env.clock() - 90000 - n))
    meta.unlisted["ancient"] = env.clock() - 9e6
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    assert [comment(env, "ancient") for _ in range(4)] == ["z"] * 4
    assert meta.single == ["ancient"] and meta.asked == [100] and held(env) == 0


def test_a_new_post_missing_in_the_list_holds_the_comment(env, meta):
    publish(env, spec("z", whole_word=["guide"]))
    publish(env, spec("b"))
    env.clock.advance(60)
    published = meta.unlisted["new"] = env.clock()
    feed(env, comment_env("guide", cid="first", user="900", media="new", at=int(env.clock()), username="ann"))
    env.drain()
    assert started(env, "first") is None and held(env) == 1
    meta.post("new", published)
    wait(env, 90)
    assert started(env, "first") == "b" and held(env) == 0


# ------------------------------------------------------------------ the binding stays
def test_a_restart_changes_nothing(env, meta):
    publish(env, spec())
    publish(env, spec("other", word="price"))
    env.clock.advance(60)
    meta.post("new")
    assert comment(env, "new") == "flow"
    env.clock.advance(60)
    meta.post("newer")
    env.engine = Engine(env.acc, env.store, env.engine.graph, rng=random.Random(1), clock=env.clock)
    env.worker.e = env.engine
    assert comment(env, "newer") is None and comment(env, "new") == "flow"
    assert bound(env) == bound(env, "other") == ["new"]


def test_several_flows_wait_for_one_post(env, meta):
    publish(env, spec("a", word="price"))
    env.clock.advance(60)
    publish(env, spec("b"))
    env.clock.advance(60)
    meta.post("new")
    env.clock.advance(60)
    publish(env, spec("c", word="late"))
    assert comment(env, "new") == "b" and comment(env, "new", "price") == "a" and comment(env, "new", "late") is None
    assert bound(env, "c") == [None]


def test_publishing_again_keeps_the_post_and_a_new_trigger_waits_anew(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    meta.post("new")                                # out, but nobody has commented yet
    env.clock.advance(60)
    republish(env, spec(word="lesson"))
    assert comment(env, "new", "lesson") == "flow" and bound(env) == ["new"]
    republish(env, spec())
    meta.posts.clear()                              # the post was deleted
    env.clock.advance(60)
    meta.post("newer")
    assert comment(env, "newer") is None and bound(env) == ["new"]
    env.clock.advance(60)
    republish(env, spec(trigger_id="t2"))
    assert comment(env, "newer") is None and bound(env) == [None]
    env.clock.advance(60)
    meta.post("newest")
    assert comment(env, "newest") == "flow" and comment(env, "new") is None and bound(env) == ["newest"]
    republish(env, spec(media_ids=["new"]))
    assert bound(env) == [] and comment(env, "new") == "flow"


def test_stopped_and_started_again(env, meta):
    publish(env, spec())
    flow_defs.stop(env.store, "flow", now=env.clock())
    env.clock.advance(60)
    meta.post("meanwhile")
    env.engine.reconcile()
    assert comment(env, "meanwhile") is None and bound(env) == [None]
    env.clock.advance(60)
    flow_defs.publish(env.store, "flow", now=env.clock())
    assert comment(env, "meanwhile") is None
    env.clock.advance(60)
    meta.post("new")
    assert comment(env, "new") == "flow"
    flow_defs.stop(env.store, "flow", now=env.clock())
    assert comment(env, "new") is None
    env.clock.advance(60)
    flow_defs.publish(env.store, "flow", now=env.clock())
    assert comment(env, "new") == "flow" and bound(env) == ["new"]


def test_a_publication_during_the_read_is_not_bound_to_the_old_answer(env, meta):
    publish(env, spec())
    rows = next_media.waiting(env.store)
    flow_defs.stop(env.store, "flow", now=env.clock())
    env.clock.advance(60)
    flow_defs.publish(env.store, "flow", now=env.clock())
    next_media.bind(env.store, rows, [("m", env.clock() - 30)], now=env.clock())
    assert bound(env) == [None]
    rows = next_media.waiting(env.store)
    for media_id in ("m", "n"):
        next_media.bind(env.store, rows, [(media_id, env.clock())], now=env.clock())
    assert bound(env) == ["m"]


@pytest.mark.parametrize("change", ["erased", "switched", "disconnected"])
def test_an_answer_for_the_previous_account_binds_nothing(env, meta, change):
    publish(env, spec())
    env.clock.advance(60)
    meta.post("theirs")

    def during():
        if change == "erased":
            erasure.erase_account(env.store, now=env.clock() - 60)      # `since` stays the same
        else:
            token, ig = ("other", "178400") if change == "switched" else ("", "")
            env.engine.use_account(ig, "")
            env.engine.graph.use(token, ig)
    meta.during = during
    assert comment(env, "theirs") is None and bound(env) == [None]


@pytest.mark.parametrize("end", [flow_defs.stop, flow_defs.delete_flow])
def test_a_flow_that_ends_during_the_read(env, meta, end):
    publish(env, spec())
    env.clock.advance(60)
    meta.post("new")
    meta.during = lambda: end(env.store, "flow", now=env.clock())
    assert comment(env, "new") is None
    assert env.store.q1("SELECT media_id FROM trigger_media")["media_id"] is None


def test_another_account_waits_for_its_own_next_post(env, meta):
    publish(env, spec())
    env.clock.advance(60)
    meta.post("new")
    assert comment(env, "new") == "flow"
    env.clock.advance(60)
    erasure.erase_account(env.store, now=env.clock())
    assert bound(env) == [None] and comment(env, "new") is None
    env.clock.advance(60)
    meta.post("theirs")
    assert comment(env, "theirs") == "flow"


# ------------------------------------------------------------------ the document
@pytest.mark.parametrize("trigger, match, path", [
    ("comment_keyword", {"next_media": True, "media_ids": ["1"]}, "next_media"),
    ("comment_keyword", {"next_media": "yes"}, "next_media"),
    ("live_comment", {"next_media": True}, "next_media"),
    ("dm_keyword", {"next_media": True}, "next_media")])
def test_what_is_refused(trigger, match, path):
    document = {**spec(), "triggers": [{"id": "t", "type": trigger, "match": match}]}
    for parse in (parse_spec, parse_draft):
        with pytest.raises(ValidationError) as refused:
            parse(document)
        assert any(path in error["path"] or path in error["message"] for error in refused.value.errors)


def test_the_simulator_comments_under_the_bound_post():
    result = simulate(spec(), {"event": {"type": "comment", "text": "guide", "media_id": "post"}, "presses": ["b"]})
    assert result["state"] == "done" and result["messages"][0]["text"] == "Press"
