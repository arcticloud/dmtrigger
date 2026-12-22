"""Link buttons that lead through our own address: the queue, the public listener, the statistics and erasure."""
from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace

import pytest
from channel_env import channel_env
from conftest import USER, dm_env, feed, graph_spec, postback_env, publish, run_row, say, sent

from dmtrigger import analytics, links
from dmtrigger.config import load_account
from dmtrigger.contacts import set_consent
from dmtrigger.erasure import erase_account, erase_contact, forget_older
from dmtrigger.flow import Engine
from dmtrigger.http_limits import BoundedHTTPServer
from dmtrigger.inbox import list_messages, set_pause
from dmtrigger.links import Links, is_robot, location
from dmtrigger.runtime import simulate
from dmtrigger.webhook import MAX_LINKS, make_server

BASE = "https://bot.example.com/hooks/ig"
GUIDE = "https://example.com/guide?utm_source=ig#top"
PHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/22B83 "
         "Instagram 355.0.0.28.107 (iPhone14,5; iOS 18_1; en_US)")


def button(number, url):
    return {"id": f"b{number}", "type": "url", "title": f"Open {number}", "url": url}


def link_flow(*urls, **kw):
    return graph_spec({"first": {"type": "message", "next": "end", "blocks": [
        {"type": "text", "text": "Here it is"},
        {"type": "buttons", "buttons": [button(n, url) for n, url in enumerate(urls or (GUIDE,), 1)]}]}}, **kw)


def restart(env, **account):
    """The settings are read at start."""
    env.acc = replace(env.acc, **{"public_url": BASE, "track_links": True, **account})
    env.engine = Engine(env.acc, env.store, env.engine.graph, rng=env.engine.rng, clock=env.clock)
    env.worker.e = env.engine
    env.store.clock = env.clock


@pytest.fixture
def tracked(env):
    restart(env)
    return env


@contextmanager
def served(e, public_url=None, **kw):
    srv = make_server("127.0.0.1", 0, app_secret="s3cret", verify_token="vt", ingest=e.engine.ingest, wake=lambda: None,
                      links=Links(e.store, e.acc.public_url if public_url is None else public_url), **kw)
    srv.daemon_threads = False
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def go(path, method="GET", agent=PHONE, body=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
        try:
            con.request(method, path, body, {"User-Agent": agent, **{name.replace("_", "-"): v for name, v in headers.items()}})
            answer = con.getresponse()
            return answer.status, answer.getheader("Location"), answer
        finally:
            con.close()
    try:
        yield go
    finally:
        srv.shutdown()
        srv.server_close()                       # joins the handlers: every click is written by now


def give_link(e, **kw):
    """One person got a flow with one link: its token."""
    publish(e, link_flow(**kw))
    say(e, "go", "m1")
    return row(e)["token"]


def visit(e, *requests, **kw):
    """The answers to (path, method, agent) requests, when everything is written."""
    with served(e, **kw) as go:
        return [go(*request)[:2] for request in requests]


def row(e):
    return e.store.q1("SELECT * FROM tracked_links ORDER BY rowid DESC LIMIT 1")


def rows(e):
    return e.store.q("SELECT * FROM tracked_links ORDER BY rowid")


def stats(e):
    return analytics.flow_stats(e.store, "flow", since=0, until=e.clock() + 1)


def button_urls(message):
    return [b["url"] for b in message["attachment"]["payload"]["buttons"] if "url" in b]


# ------------------------------------------------------------------------------------------------ the whole way
def test_two_clicks_of_one_person_are_two_presses_and_one_person(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    link = row(e)
    assert button_urls(sent(e)[0]) == [f"{BASE}/r/{link['token']}"]
    assert (link["url"], link["contact_id"], link["run_id"]) == (GUIDE, USER, run_row(e)["id"])
    assert (link["node_id"], link["button_id"], link["clicks"], link["first_click_at"]) == ("first", "b1", 0, None)
    first = e.clock.t = e.clock.t + 60
    path = f"/r/{link['token']}"
    assert visit(e, (path,)) == [(302, GUIDE)]
    e.clock.advance(60)
    assert visit(e, (path,)) == [(302, GUIDE)]
    link = row(e)
    assert (link["clicks"], link["first_click_at"]) == (2, first)
    (event,) = e.store.q("SELECT * FROM events WHERE type='link_clicked'")
    assert (event["contact_id"], event["flow_id"], event["node_id"], event["at"]) == (USER, "flow", "first", first)
    assert json.loads(event["meta"]) == {"button_id": "b1", "run_id": link["run_id"], "group": link["run_group"],
                                         "started_at": run_row(e)["created_at"]}
    assert stats(e)["opened"] == stats(e)["nodes"]["first"]["opened"] == 1
    assert stats(e)["nodes"]["first"]["links"] == {"b1": 1} and stats(e)["clicks"] == 0


def test_statistics_count_a_person_with_two_links_once(tracked):
    e = tracked
    publish(e, link_flow(GUIDE, "https://example.com/b"))
    say(e, "go", "m1")
    say(e, "go", "m2", user="20000000000000003")
    paths = [f"/r/{link['token']}" for link in rows(e)]
    assert len(set(paths)) == 4
    visit(e, *[(path,) for path in paths[:3]])
    node = stats(e)["nodes"]["first"]
    assert (node["opened"], node["links"], stats(e)["opened"]) == (2, {"b1": 2, "b2": 1}, 2)


def test_the_answer_is_not_kept_and_does_not_tell_where_it_came_from(tracked):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    with served(tracked) as go:
        answer = go(f"/r/{row(tracked)['token']}")[2]
    assert answer.getheader("Cache-Control") == "no-store" and answer.getheader("Referrer-Policy") == "no-referrer"


def test_the_address_comes_from_the_database_only(tracked):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    token = row(tracked)["token"]
    evil = "https%3A%2F%2Fevil.example%2F"
    answers = visit(tracked, (f"/r/{token}?url={evil}&u={evil}",), (f"/r/{token}/https://evil.example",),
                    ("/r/https://evil.example",), (f"/r/?url={evil}",), ("/r/" + "A" * 22,), ("/r/" + token[:-1],))
    assert answers == [(302, GUIDE)] + [(404, None)] * 5


@pytest.mark.parametrize("prefix", ["", "/hooks/ig"], ids=["stripped", "kept"])
def test_the_proxy_may_strip_the_prefix_or_not(tracked, prefix):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    path = f"{prefix}/r/{row(tracked)['token']}"
    assert visit(tracked, (path,), ("/other" + path,), (prefix + "/health",)) == [(302, GUIDE), (403, None), (200, None)]


def test_a_prefix_that_is_called_r(tracked):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    token = row(tracked)["token"]
    assert visit(tracked, (f"/r/{token}",), (f"/r/r/{token}",), public_url="https://x.example/r") == [(302, GUIDE)] * 2


def test_a_prefix_that_begins_with_r(tracked):
    """Below the prefix only /r/ is ours, whatever the prefix looks like."""
    token, here = give_link(tracked), "https://x.example/r/account"
    check = "hub.mode=subscribe&hub.verify_token=vt&hub.challenge=77"
    with served(tracked, here) as go:
        assert go(f"/r/account/r/{token}")[:2] == go(f"/r/{token}")[:2] == (302, GUIDE)
        assert go(f"/r/account/r/{token[:-1]}")[0] == 404
        for path in ("/r/account", "/r/account/webhook"):
            status, _, answer = go(f"{path}?{check}")
            assert (status, answer.read()) == (200, b"77")
        assert go("/r/account/health")[0] == 200
    ours = Links(tracked.store, here)
    for path in ("/r/account", "/r/account/", "/r/account/connect/callback", "/r/account/meta/deletion-status"):
        assert ours.token(path) is None
    assert Links(tracked.store, "https://x.example/r/" + "a" * 22).token("/r/" + "a" * 22) is None


# ------------------------------------------------------------------------------------------------ who counts
ROBOTS = (
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)", "Facebot", "Instagram 10.26.0 Android",
    "Mozilla/5.0 (iPhone) AppleWebKit/601 Version/9.0 Safari/601 facebookexternalhit/1.1 Facebot Twitterbot/1.0",
    "meta-externalagent/1.1", "meta-externalfetcher/1.1", "WhatsApp/2.23.20.0 A", "TelegramBot (like TwitterBot)",
    "Twitterbot/1.0", "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)", "Mozilla/5.0 (compatible; Bytespider)",
    "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)", "Mozilla/5.0 (compatible; TikTokSpider)",
    "Mozilla/5.0 (compatible; Googlebot/2.1)", "SomeCrawler/1", "Mozilla/5.0 BingPreview/1.0b")
PEOPLE = (
    PHONE, "", "Mozilla/5.0 (Linux; Android 10; CUBOT X30) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SM-S911B; wv) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36 Instagram 355.0 Android",
    "Mozilla/5.0 (Linux; Android 14; wv) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36 Telegram-Android/11.2",
    "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Mobile/22B83 musical_ly_36.5.0 BytedanceWebview/d8a21c6",
    "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Mobile/22B83 [FBAN/FBIOS;FBAV/488.0]")


def test_robots_and_people():
    assert [agent for agent in ROBOTS if not is_robot(agent)] == [] == [agent for agent in PEOPLE if is_robot(agent)]


def test_head_and_previews_are_answered_but_not_counted(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    path = f"/r/{row(e)['token']}"
    assert visit(e, (path, "HEAD"), (path, "GET", ROBOTS[0]), ("/r/" + "A" * 22, "HEAD"), ("/webhook", "HEAD")) == [
        (302, GUIDE), (302, GUIDE), (404, None), (501, None)]
    assert (row(e)["clicks"], row(e)["first_click_at"]) == (0, None)
    assert not e.store.q("SELECT 1 FROM events WHERE type='link_clicked'")


@pytest.mark.parametrize("own", [True, False], ids=["our own long write", "another process"])
def test_a_locked_database_does_not_hold_the_person(tracked, own, caplog):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    token = row(e)["token"]
    held, done = threading.Event(), threading.Event()

    def hold():
        if own:
            with e.store.tx():
                held.set()
                done.wait(20)
            return
        other = sqlite3.connect(e.store.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        held.set()
        done.wait(20)
        other.close()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(5)
        with served(e) as go:
            begun = time.monotonic()
            assert go(f"/r/{token}")[:2] == (302, GUIDE)
            assert time.monotonic() - begun < 0.9 * links.WAIT_S
        assert time.monotonic() - begun < 5
    finally:
        done.set()
        thread.join()
    assert row(e)["clicks"] == 0 and "a click was not counted: OperationalError" in caplog.text
    assert token not in caplog.text and GUIDE not in caplog.text
    assert e.store.q1("PRAGMA busy_timeout")[0] == 30000
    visit(e, (f"/r/{token}",))
    assert row(e)["clicks"] == 1


@pytest.mark.parametrize("name,value,counts", [
    ("Sec-Purpose", "prefetch;prerender", 0), ("Purpose", "Prefetch", 0), ("X-Moz", "prefetch", 0), ("Purpose", "prerender", 0),
    ("Sec-Purpose", "", 1), ("Sec-Fetch-Mode", "navigate", 1)])
def test_a_page_that_is_loaded_in_advance_is_not_opened(tracked, name, value, counts):
    token = give_link(tracked)
    with served(tracked) as go:
        assert go(f"/r/{token}", **{name: value})[:2] == (302, GUIDE)
    assert row(tracked)["clicks"] == counts


def test_links_never_push_out_a_webhook(tracked, monkeypatch):
    e, token = tracked, give_link(tracked)
    busy, go_on = threading.Semaphore(0), threading.Event()

    def slow(self, token):
        busy.release()
        go_on.wait(20)

    monkeypatch.setattr(Links, "address", slow)
    with served(e) as go:
        people = [threading.Thread(target=go, args=(f"/r/{token}",)) for _ in range(MAX_LINKS)]
        for person in people:
            person.start()
        try:
            assert all(busy.acquire(timeout=5) for _ in people)
            begun = time.monotonic()
            for _ in range(40):                     # more than the server has connections
                status, _, answer = go(f"/r/{token}")
                assert (status, answer.getheader("Retry-After")) == (503, "1")
            assert go("/webhook", "POST", body=b"{}")[0] == 401 and go("/health")[0] == 200
            assert time.monotonic() - begun < 5 and MAX_LINKS * 3 < BoundedHTTPServer.max_connections
        finally:
            go_on.set()
            for person in people:
                person.join()


def test_one_link_cannot_keep_the_database_busy(tracked):
    now = [100.0]
    ours = Links(tracked.store, BASE, clock=lambda: now[0])
    token = give_link(tracked)
    for at, clicks in ((100.0, 1), (100.1, 1), (102.9, 1), (103.0, 2), (105.0, 2), (106.5, 3)):
        now[0] = at
        ours.clicked(token)
        assert row(tracked)["clicks"] == clicks, at


def test_the_whole_account_has_a_limit_and_the_memory_too(tracked, monkeypatch):
    now, written = [100.0], []
    ours = Links(tracked.store, BASE, clock=lambda: now[0])
    monkeypatch.setattr(ours, "_count", written.append)
    for number in range(500):                       # 50 a second for ten seconds
        now[0] = 100.0 + number / 50
        ours.clicked(f"t{number}")
        assert len(ours._counted) <= links.MAX_COUNTED_PER_S * (links.REPEAT_S + 1)
    assert links.MAX_COUNTED_PER_S * 9 <= len(written) <= links.MAX_COUNTED_PER_S * 10


def test_only_a_few_wait_for_a_locked_database(tracked):
    token = give_link(tracked)
    ours = Links(tracked.store, BASE)
    for _ in range(links.MAX_WRITERS):
        assert ours._writers.acquire(blocking=False)
    ours.clicked(token)
    assert row(tracked)["clicks"] == 0
    ours._writers.release()
    ours.clicked(token)
    assert row(tracked)["clicks"] == 1


# ------------------------------------------------------------------------------------------------ the setting
@pytest.mark.parametrize("account", [{"track_links": False}, {"public_url": ""}], ids=["off", "no public address"])
def test_without_the_setting_the_link_is_direct(env, account):
    restart(env)
    restart(env, **account)
    publish(env, link_flow())
    say(env, "go", "m1")
    assert button_urls(sent(env)[0]) == [GUIDE] and rows(env) == [] and not env.acc.counts_links


def test_a_link_that_was_sent_works_after_the_setting_is_off(tracked):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    restart(tracked, track_links=False)
    assert visit(tracked, (f"/hooks/ig/r/{row(tracked)['token']}",)) == [(302, GUIDE)] and row(tracked)["clicks"] == 1


def test_the_setting_is_off_by_default(tmp_path):
    path = tmp_path / "account.toml"
    text = 'name = "a"\nusername = "a"\napp_id = "12345"\nig_user_id = "12345"\n'
    path.write_text(text, encoding="utf-8")
    assert load_account(path).track_links is False
    path.write_text(text + 'track_links = true\npublic_url = "https://bot.example.com/"\n', encoding="utf-8")
    assert load_account(path).counts_links


def test_the_simulator_and_the_conversation_show_the_original_address(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    (shown,) = [m for m in list_messages(e.store, 1) if m["direction"] == "out"]
    assert shown["buttons"] == [{"title": "Open 1", "url": GUIDE}]
    (tried,) = simulate(link_flow(), {})["messages"]
    assert tried["buttons"][0]["url"] == GUIDE and len(rows(e)) == 1


def test_cards(tracked):
    e = tracked
    publish(e, graph_spec({"first": {"type": "message", "next": "end", "blocks": [{"type": "cards", "cards": [
        {"title": "Tea", "buttons": [button(1, GUIDE)]}, {"title": "Cup", "buttons": [button(2, "https://example.com/c")]}]}]}}))
    say(e, "go", "m1")
    elements = sent(e)[0]["attachment"]["payload"]["elements"]
    assert [el["buttons"][0]["url"] for el in elements] == [f"{BASE}/r/{link['token']}" for link in rows(e)]
    (shown,) = [m for m in list_messages(e.store, 1) if m["direction"] == "out"]
    assert [card["buttons"][0]["url"] for card in shown["cards"]] == [GUIDE, "https://example.com/c"]


# ------------------------------------------------------------------------------------------------ one message, one address
def test_a_retry_sends_the_same_address(tracked):
    e = tracked
    e.meta.next_send = [(400, {"error": {"code": 613}})]
    publish(e, link_flow())
    say(e, "go", "m1")
    e.run_for(1200, step=60)
    first, second = (button_urls(message) for message in sent(e))
    assert first == second == [f"{BASE}/r/{row(e)['token']}"] and len(rows(e)) == 1


def test_a_run_that_was_paused_keeps_its_address(tracked):
    e = tracked
    spec = link_flow()
    spec["nodes"]["first"]["blocks"].insert(1, {"type": "image", "url": "https://example.com/a.png"})
    publish(e, spec)
    feed(e, dm_env("go", mid="m1", ts=int(e.clock() * 1000)))
    for _ in range(20):
        if rows(e):
            break
        assert e.worker.tick()
    with e.store.tx() as c:
        set_pause(c, USER, paused=True, until=e.clock() + 60, now=e.clock())
    e.drain()
    e.run_for(120, step=10)
    assert len(rows(e)) == 1 and run_row(e)["state"] == "done"
    assert [button_urls(m) for m in sent(e) if m["attachment"]["type"] == "template"] == [[f"{BASE}/r/{row(e)['token']}"]]


# ------------------------------------------------------------------------------------------------ forgetting
def test_erased_people_leave_no_link(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    say(e, "go", "m2", user="20000000000000003")
    mine, other = (f"/r/{link['token']}" for link in rows(e))
    visit(e, (mine,))
    erase_contact(e.store, USER, now=e.clock())
    assert visit(e, (mine,), (other,)) == [(404, None), (302, GUIDE)]
    assert stats(e)["nodes"]["first"]["opened"] == 2                        # the number stays, without the person
    assert [link["contact_id"] for link in rows(e)] == ["20000000000000003"]
    erase_account(e.store, now=e.clock())
    assert rows(e) == [] and visit(e, (other,)) == [(404, None)]


def test_age(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    path = f"/r/{row(e)['token']}"
    e.clock.advance(40 * 86400)
    forget_older(e.store, e.clock() - 30 * 86400)
    assert (row(e)["contact_id"], row(e)["run_id"]) == (None, None)
    assert visit(e, (path,)) == [(302, GUIDE)] and row(e)["clicks"] == 1
    e.clock.advance(324 * 86400)
    e.engine.housekeeping()
    assert len(rows(e)) == 1
    e.clock.advance(2 * 86400)
    e.engine.housekeeping()
    assert rows(e) == [] and visit(e, (path,)) == [(404, None)]


def test_an_opening_after_retention_counts_without_the_person(tracked):
    e = tracked
    publish(e, link_flow(GUIDE, "https://example.com/b"))
    say(e, "go", "m1")
    first, second = (f"/r/{link['token']}" for link in rows(e))
    visit(e, (first,))
    e.clock.advance(40 * 86400)
    forget_older(e.store, e.clock() - 30 * 86400)
    visit(e, (second,))
    late = e.store.q("SELECT contact_id, event_key, flow_id, node_id, meta FROM events WHERE type='link_clicked' ORDER BY id")
    assert [event["contact_id"] for event in late] == [None, None]
    assert (late[1]["flow_id"], late[1]["node_id"]) == ("flow", "first") and "run_id" not in late[1]["meta"]
    assert (stats(e)["opened"], stats(e)["nodes"]["first"]["links"]) == (1, {"b1": 1, "b2": 1})


def test_an_erased_person_with_three_links_stays_one(tracked):
    e = tracked
    publish(e, link_flow(GUIDE, "https://example.com/b", "https://example.com/c"))
    say(e, "go", "m1")
    say(e, "go", "m2", user="20000000000000003")
    mine = [link for link in rows(e) if link["contact_id"] == USER]
    visit(e, *[(f"/r/{link['token']}",) for link in rows(e)])
    before = stats(e)
    assert before["opened"] == before["nodes"]["first"]["opened"] == 2
    erase_contact(e.store, USER, now=e.clock())
    assert stats(e) == before
    kept = [json.loads(event["meta"]) for event in
            e.store.q("SELECT meta FROM events WHERE type='link_clicked' AND contact_id IS NULL")]
    assert len(kept) == 3 and all(set(meta) == {"group", "started_at"} for meta in kept)
    assert not e.store.q("SELECT 1 FROM tracked_links WHERE run_group=?", (mine[0]["run_group"],))
    assert mine[0]["token"] not in json.dumps([dict(event) for event in e.store.q("SELECT * FROM events")])


def test_a_loop_that_sends_a_button_twice_is_one_person(tracked):
    e = tracked
    spec = link_flow()
    spec["nodes"]["first"]["blocks"][1]["buttons"].append({"id": "again", "type": "postback", "title": "Again", "next": "first"})
    publish(e, spec)
    say(e, "go", "m1")
    payload = next(b["payload"] for b in sent(e)[0]["attachment"]["payload"]["buttons"] if "payload" in b)
    feed(e, postback_env(payload, ts=int(e.clock() * 1000)))
    e.drain()
    assert len(rows(e)) == 2 and len({link["run_group"] for link in rows(e)}) == 1
    visit(e, *[(f"/r/{link['token']}",) for link in rows(e)])
    assert [link["clicks"] for link in rows(e)] == [1, 1]
    node = stats(e)["nodes"]["first"]
    assert (node["opened"], node["links"], stats(e)["opened"]) == (1, {"b1": 1}, 1)


def test_the_overview_tells_openings_of_todays_starts_from_the_others(tracked):
    e = tracked
    publish(e, link_flow())
    say(e, "go", "m1")
    e.clock.advance(86400)
    today = e.clock()
    say(e, "go", "m2", user="20000000000000003")
    old, new = (f"/r/{link['token']}" for link in rows(e))
    e.clock.advance(60)

    def seen(since):
        out = analytics.overview(e.store, since=since, until=e.clock() + 1)
        return out["runs"], out["opened"]

    visit(e, (old,))
    assert seen(today) == (1, {"flow": {"people": 1, "of_started": 0}})
    assert seen(today + 30) == (0, {"flow": {"people": 1, "of_started": 0}})
    visit(e, (new,))
    assert seen(today) == (1, {"flow": {"people": 2, "of_started": 1}})
    erase_contact(e.store, "20000000000000003", now=e.clock())
    assert seen(today)[1] == {"flow": {"people": 2, "of_started": 1}}
    assert seen(0)[1] == {"flow": {"people": 2, "of_started": 2}}


def test_a_stop_keeps_the_link(tracked):
    publish(tracked, link_flow())
    say(tracked, "go", "m1")
    with tracked.store.tx() as c:
        set_consent(c, USER, "out", now=tracked.clock())
    assert visit(tracked, (f"/r/{row(tracked)['token']}",)) == [(302, GUIDE)]


# ------------------------------------------------------------------------------------------------ odd addresses
@pytest.mark.parametrize("url,expected", [
    (GUIDE, GUIDE), ("http://example.com", "http://example.com"),
    ("https://example.com/\u043f?q=\u044f%20z&a=[1]", "https://example.com/%D0%BF?q=%D1%8F%20z&a=[1]"),
    ("https://\u043f\u0440\u0438\u043c\u0435\u0440.\u0440\u0444:8443/a", "https://xn--e1afmkfd.xn--p1ai:8443/a"),
    ("https://example.com/a b", "https://example.com/a%20b"), ("https://example.com/\r\nSet-Cookie: a=b", "https://example.com/Set-Cookie:%20a=b"),
    ("https://stra\u00dfe.example/", None), ("javascript:alert(1)", None), ("https://", None), ("https://[x/", None),
    ("https://" + "\u044f" * 80 + ".example/", None)])
def test_location(url, expected):
    assert location(url) == expected


def test_an_address_outside_ascii_reaches_the_browser(tracked):
    publish(tracked, link_flow("https://example.com/\u0433\u0430\u0439\u0434"))
    say(tracked, "go", "m1")
    assert visit(tracked, (f"/r/{row(tracked)['token']}",)) == [(302, "https://example.com/%D0%B3%D0%B0%D0%B9%D0%B4")]


# ------------------------------------------------------------------------------------------------ other messengers
def test_telegram(tmp_path):
    e = channel_env(tmp_path, "telegram", account_id="7000001", token="7000001:AA", app_secret="",
                    public_url="https://bot.example.com/tg", track_links=True)
    try:
        publish(e, link_flow())
        e.feed({"update_id": 1, "message": {"message_id": 1, "date": int(e.clock()), "text": "go", "chat": {"id": 555, "type": "private"},
                                            "from": {"id": 555, "is_bot": False, "first_name": "Ann"}}})
        e.drain()
        (body,) = [body for _, url, body in e.net.calls if url.endswith("/sendMessage")]
        token = row(e)["token"]
        assert body["reply_markup"]["inline_keyboard"][0][0]["url"] == f"https://bot.example.com/tg/r/{token}"
        assert visit(e, (f"/tg/r/{token}",), channel=e.channel) == [(302, GUIDE)]
        assert visit(e, (f"/r/{token}", "GET", ROBOTS[7]), (f"/r/{token}",), channel=e.channel) == [(302, GUIDE)] * 2
        assert row(e)["clicks"] == 2 and stats(e)["nodes"]["first"]["opened"] == 1
        erase_contact(e.store, "555", now=e.clock())
        assert visit(e, (f"/tg/r/{token}",), channel=e.channel) == [(404, None)]
    finally:
        e.store.close()


def whatsapp(tmp_path, spec, **account):
    e = channel_env(tmp_path, "whatsapp", account_id="106540352242922", public_url="https://bot.example.com/wa", track_links=True, **account)
    try:
        publish(e, spec)
        e.feed({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp", "metadata": {"phone_number_id": "106540352242922"},
            "contacts": [{"profile": {"name": "Ann"}, "wa_id": "16505550123"}],
            "messages": [{"from": "16505550123", "id": "wamid.1", "timestamp": str(int(e.clock())), "type": "text", "text": {"body": "go"}}]}}]}]})
        e.drain()
        return [body for _, url, body in e.net.calls if url.endswith("/messages") and "status" not in body], [dict(r) for r in rows(e)]
    finally:
        e.store.close()


def test_whatsapp_writes_the_short_address_into_the_text(tmp_path):
    ((body,), found) = whatsapp(tmp_path, link_flow(GUIDE, "https://example.com/b"))
    assert [f"https://bot.example.com/wa/r/{link['token']}" in body["text"]["body"] for link in found] == [True, True]


def test_a_message_that_would_become_too_long_keeps_its_short_links(tmp_path):
    long_url = "https://example.com/" + "x" * 100
    spec = link_flow("https://e.co/a", long_url)
    text = "\U0001f600" * 420                                               # two units each: 840 of the 1024
    spec["nodes"]["first"]["blocks"][0]["text"] = text
    spec["nodes"]["first"]["blocks"][1]["buttons"].append({"id": "more", "type": "postback", "title": "More", "next": "end"})
    ((body,), found) = whatsapp(tmp_path, spec)
    written = body["interactive"]["body"]["text"]
    assert [link["url"] for link in found] == [long_url]
    assert "https://e.co/a" in written and f"/wa/r/{found[0]['token']}" in written and long_url not in written
