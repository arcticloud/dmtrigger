import json
from dataclasses import replace

import pytest

from dmtrigger.channels.base import Result
from dmtrigger import admin
from dmtrigger.admin import AdminError
from dmtrigger.config import Limits

from conftest import IG, USER, comment_env, dm_env, feed, make_spec, postback_env


def add_word(e, **kw):
    return admin.word_add(e.store, make_spec(**kw), now=e.clock())


def greet_payload(e):
    url, body = e.meta.posts()[0]
    return body["message"]["attachment"]["payload"]["buttons"][0]["payload"]


def test_comment_gets_exactly_one_greeting_then_public_reply(env):
    add_word(env)
    feed(env, comment_env("хочу ГАЙД 🔥"))
    env.drain()
    posts = env.meta.posts()
    assert len(posts) == 1, "only the greeting before the comment reply pause"
    url, body = posts[0]
    assert url.endswith(f"/{IG}/messages")
    assert body["recipient"] == {"comment_id": "c1"}
    tpl = body["message"]["attachment"]["payload"]
    assert tpl["buttons"][0]["type"] == "postback"
    assert "http" not in tpl["text"] and "vera.paints" in tpl["text"]
    env.run_for(10)
    posts = env.meta.posts()
    assert len(posts) == 2
    assert posts[1][0].endswith("/c1/replies") and "гайд" in posts[1][1]["message"]


def test_duplicate_webhook_and_same_person_same_post(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    feed(env, comment_env("гайд"))                       # exact retry by Meta
    feed(env, comment_env("гайд!", cid="c2"))            # same person, same reel, new comment
    env.run_for(10)
    greets = [p for p in env.meta.posts() if p[0].endswith("/messages")]
    assert len(greets) == 1
    feed(env, comment_env("гайд", cid="c3", media="m200"))   # another reel: allowed
    env.run_for(10)
    assert len([p for p in env.meta.posts() if p[0].endswith("/messages")]) == 2


def test_no_word_no_message(env):
    add_word(env)
    feed(env, comment_env("классный ролик"))
    env.run_for(5)
    assert env.meta.posts() == []                 # nothing sent; the caption lookup is a read, cached per media
    assert all(c[0] == "GET" for c in env.meta.calls)


def test_press_follower_gets_material_after_pause(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    n = len(env.meta.calls)
    feed(env, postback_env(payload))
    env.drain()
    assert len(env.meta.calls) == n, "pause 5/10/15 s before the check"
    env.run_for(16)
    gets = [c for c in env.meta.calls if c[0] == "GET"]
    assert len(gets) == 1 and "is_user_follow_business" in gets[0][1]
    url, body = env.meta.posts()[-1]
    assert body["recipient"] == {"id": USER}
    btn = body["message"]["attachment"]["payload"]["buttons"][0]
    assert btn["type"] == "web_url" and btn["url"].startswith("https://")
    # one-time greeting button: a second press does nothing
    feed(env, postback_env(payload, mid="pb2"))
    env.run_for(30)
    assert len([c for c in env.meta.calls if c[0] == "GET"]) == 1


def test_not_follower_then_check_again(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    last = env.meta.posts()[-1][1]
    tpl = last["message"]["attachment"]["payload"]
    assert tpl["buttons"][0]["type"] == "postback" and ":r0:" in tpl["buttons"][0]["payload"]
    assert len([c for c in env.meta.calls if c[0] == "GET"]) == 2     # first check + one re-check
    recheck = tpl["buttons"][0]["payload"]
    env.meta.follow = True
    feed(env, postback_env(recheck, mid="pb2"))
    feed(env, postback_env(recheck, mid="pb3"))                      # impatient double press: coalesced
    env.run_for(10)
    last = env.meta.posts()[-1][1]
    assert last["message"]["attachment"]["payload"]["buttons"][0]["type"] == "web_url"
    flows = admin.recent_flows(env.store)
    assert flows[0]["state"] == "delivered"


def test_recheck_waits_for_late_follow(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    recheck = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    n_get = len([c for c in env.meta.calls if c[0] == "GET"])
    feed(env, postback_env(recheck, mid="pb2"))
    env.run_for(10)
    env.meta.follow = True                       # Meta catches up between re-checks
    env.run_for(40)
    assert len([c for c in env.meta.calls if c[0] == "GET"]) == n_get + 2
    assert env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["type"] == "web_url"


def test_foreign_postback_ignored(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    feed(env, postback_env(payload, user="555"))
    feed(env, postback_env(payload.rsplit(":", 1)[0] + ":0000000000000000", mid="pb9"))
    env.run_for(30)
    assert not [c for c in env.meta.calls if c[0] == "GET"]


def test_dm_keyword_starts_same_flow(env):
    add_word(env)
    feed(env, dm_env("гайд пожалуйста"))
    env.drain()
    url, body = env.meta.posts()[0]
    assert body["recipient"] == {"id": USER}
    assert body["message"]["attachment"]["payload"]["buttons"][0]["type"] == "postback"
    feed(env, dm_env("гайд", mid="dm2"))         # cooldown
    env.run_for(10)
    assert len(env.meta.posts()) == 1


def test_rate_limit_pauses_and_requeues(env):
    add_word(env)
    env.meta.next_send = [(400, {"error": {"code": 613, "error_subcode": 2534040}})]
    feed(env, comment_env("гайд"))
    env.drain()
    assert len(env.meta.posts()) == 1
    env.run_for(600, step=30)
    assert len(env.meta.posts()) == 1, "paused for 15 min"
    env.run_for(1200, step=30)
    greets = [p for p in env.meta.posts() if p[0].endswith("/messages")]
    assert len(greets) == 2


def test_block_burst_pauses_private_replies(env):
    add_word(env)
    refuse = (400, {"error": {"code": 100, "error_subcode": 2534001}})
    env.meta.next_send = [refuse, refuse, refuse]
    for i in range(4):
        feed(env, comment_env("гайд", cid=f"c{i}", user=f"10{i}", media="m1"))
    env.run_for(60, step=5)
    greets = [p for p in env.meta.posts() if p[0].endswith("/messages")]
    assert len(greets) == 3, "4th private reply waits for the 30 min pause"
    replies = [p for p in env.meta.posts() if p[0].endswith("/replies")]
    assert len(replies) == 3, "refused people still get the public reply with the DM fallback"
    env.run_for(1900, step=60)
    sent = [p[1]["recipient"]["comment_id"] for p in env.meta.posts() if p[0].endswith("/messages")]
    assert sorted(sent) == ["c0", "c0", "c1", "c1", "c2", "c2", "c3"], "4th after the pause + one catch-up per refusal"
    env.run_for(7200, step=300)
    assert len([p for p in env.meta.posts() if p[0].endswith("/messages")]) == 7, "catch-up happens only once"


def test_unconfirmed_is_never_resent_and_crash_recovery(env):
    add_word(env)
    env.meta.next_send = [(500, {"error": {"code": 1}})]
    feed(env, comment_env("гайд"))
    env.run_for(60)
    assert len([p for p in env.meta.posts() if p[0].endswith("/messages")]) == 1
    # crash between mark and send
    feed(env, comment_env("гайд", cid="c9", media="m9"))
    env.engine.process_inbox()
    with env.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending' WHERE status='pending'")
    assert env.worker.recover() == 1
    env.run_for(60)
    assert len([p for p in env.meta.posts() if p[0].endswith("/messages")]) == 1


def test_seven_day_window(env):
    add_word(env)
    feed(env, comment_env("гайд", at=env.clock() - 8 * 86400))
    env.run_for(5)
    assert env.meta.calls == []


def test_admin_uniqueness_and_alias_conflicts(env):
    add_word(env)
    with pytest.raises(AdminError, match="exists"):
        add_word(env)
    with pytest.raises(AdminError, match="alias"):
        add_word(env, key="other", tag="B")                     # same alias гайд
    copycat = make_spec(key="promt", word="промпт", tag="B")
    copycat["material"] = make_spec()["material"]
    with pytest.raises(AdminError, match="repeats"):
        admin.word_add(env.store, copycat)
    admin.word_add(env.store, make_spec(key="promt", word="промпт", tag="B"))
    words = admin.word_list(env.store)
    assert [w["key"] for w in words] == ["gaid", "promt"]
    admin.word_set_active(env.store, "gaid", False)
    feed(env, comment_env("гайд"))
    env.run_for(5)
    assert env.meta.posts() == []                 # the deactivated word stays silent


def greets(e):
    return [p for p in e.meta.posts() if p[0].endswith("/messages")]


def test_5xx_with_rate_code_is_not_resent(env):
    add_word(env)
    env.meta.next_send = [(503, {"error": {"code": 613}})]
    feed(env, comment_env("гайд"))
    env.run_for(3600, step=60)
    assert len(greets(env)) == 1
    assert env.store.get_state("pause_all_until") > 0, "still pauses the account"


def test_follow_check_network_retry_does_not_fork(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    real = env.meta.__call__
    fails = {"n": 2}

    def flaky(method, url, headers, body):
        if method == "GET" and fails["n"]:
            fails["n"] -= 1
            from dmtrigger.meta import NotSent
            raise NotSent("down")
        return real(method, url, headers, body)
    env.engine.graph.transport = flaky
    feed(env, postback_env(payload))
    env.run_for(200)
    materials = [p for p in greets(env)
                 if p[1]["message"]["attachment"]["payload"]["buttons"][0]["type"] == "web_url"]
    assert len(materials) == 1
    assert admin.recent_flows(env.store)[0]["state"] == "delivered"


def test_unknown_follow_does_not_release_material(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    env.meta.follow = None
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    last = env.meta.posts()[-1][1]
    assert last["message"]["attachment"]["payload"]["buttons"][0]["type"] == "postback"


def test_old_recheck_button_is_dead_after_new_prompt(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    r0 = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(r0, mid="pb2"))
    env.run_for(60)
    r1 = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    assert ":r1:" in r1
    n = len(env.meta.calls)
    feed(env, postback_env(r0, mid="pb3"))          # stale button from the first prompt
    env.run_for(60)
    assert len(env.meta.calls) == n


def test_stale_postback_does_not_consume_button(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    feed(env, postback_env(payload, ts=int((env.clock() - 2 * 86400) * 1000)))
    env.run_for(30)
    assert not [c for c in env.meta.calls if c[0] == "GET"]
    feed(env, postback_env(payload, mid="pb-new", ts=int(env.clock() * 1000)))
    env.run_for(30)
    assert [c for c in env.meta.calls if c[0] == "GET"]


def test_token_error_blocks_until_new_token(env):
    add_word(env)
    env.meta.next_send = [(400, {"error": {"code": 190}})]
    feed(env, comment_env("гайд"))
    feed(env, comment_env("гайд", cid="c2", user="200", media="m2"))
    env.run_for(7200, step=120)
    assert len(greets(env)) == 1
    env.worker.recover()                             # restart with the same token: still blocked
    env.run_for(600, step=60)
    assert len(greets(env)) == 1
    env.engine.graph.token_fp = "new"
    env.worker.recover()                             # restart with a replaced token
    env.run_for(60)
    assert len(greets(env)) == 2


def test_private_pause_does_not_hide_other_jobs(env):
    add_word(env)
    for i in range(60):
        feed(env, comment_env("гайд", cid=f"c{i}", user=f"9{i}", media="m1"))
    env.engine.process_inbox()
    with env.store.tx() as c:
        env.store.set_state(c, "pause_private_until", env.clock() + 3600)
    feed(env, dm_env("гайд", user="777", mid="dmx"))
    env.drain()
    assert len(greets(env)) == 1 and greets(env)[0][1]["recipient"] == {"id": "777"}


def test_dotted_username_rendered_as_mention(env):
    from dmtrigger.texts import render_greeting
    assert render_greeting("Привет, {name}!", "site.com") == "Привет, @site.com!"
    assert render_greeting("Привет, {name}!", "verapain") == "Привет, verapain!"


def test_press_after_stale_chain_restarts(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    feed(env, postback_env(payload))
    env.engine.process_inbox()
    with env.store.tx() as c:                       # the 24 h window closes before the check runs
        c.execute("UPDATE contacts SET last_user_action_at=?", (env.clock() - 2 * 86400,))
    env.run_for(30)
    assert admin.recent_flows(env.store)[0]["state"] == "stale"
    feed(env, postback_env(payload, mid="pb-again", ts=int(env.clock() * 1000)))
    env.run_for(30)
    assert admin.recent_flows(env.store)[0]["state"] == "delivered"


def test_malformed_signed_envelope_does_not_block(env):
    add_word(env)
    env.engine.ingest(b'{"object":"instagram","entry":1}')
    env.engine.ingest(b'not json')
    feed(env, comment_env("гайд"))
    env.run_for(10)
    assert len(greets(env)) == 1


def test_expired_material_can_be_sent_on_next_chain(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    env.meta.next_send = []
    feed(env, postback_env(payload))
    env.engine.process_inbox()
    env.run_for(6)                                   # first check runs, material queued
    with env.store.tx() as c:
        c.execute("UPDATE contacts SET last_user_action_at=?", (env.clock() - 2 * 86400,))
    env.run_for(30)
    feed(env, postback_env(payload, mid="pb-2", ts=int(env.clock() * 1000)))
    env.run_for(30)
    assert admin.recent_flows(env.store)[0]["state"] == "delivered"


def test_mixed_5xx_token_error_still_blocks(env):
    add_word(env)
    env.meta.next_send = [(500, {"error": {"code": 190}})]
    feed(env, comment_env("гайд"))
    feed(env, comment_env("гайд", cid="c2", user="200", media="m2"))
    env.run_for(600, step=30)
    assert len(greets(env)) == 1
    assert env.store.get_state("token_blocked")
    alerts = env.store.q("SELECT json_extract(meta, '$.code') FROM events WHERE type='owner_alert'")
    assert [row[0] for row in alerts] == ["meta_token_rejected"]


def test_catchup_spacing_and_limits(env):
    add_word(env)
    refuse = (400, {"error": {"code": 100, "error_subcode": 2534001}})
    env.meta.next_send = [refuse] * 2
    feed(env, comment_env("гайд", cid="a", user="1", media="m1"))
    feed(env, comment_env("гайд", cid="b", user="2", media="m1"))
    env.run_for(60, step=5)
    assert admin.recent_flows(env.store)[0]["state"] == "refused"
    env.run_for(13 * 60, step=30)
    assert len(greets(env)) == 2, "no catch-up before 15 minutes"
    env.run_for(6 * 60, step=1)
    times = [s["at"] for s in env.store.q("SELECT at FROM sends WHERE kind='greet_catchup' ORDER BY at")]
    assert len(times) == 2 and 20 <= times[1] - times[0] <= 41
    assert {f["state"] for f in admin.recent_flows(env.store)} == {"greeted"}


def test_reconcile_picks_up_lost_comment(env):
    from datetime import datetime, timezone
    add_word(env)

    def iso(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    now = env.clock()
    media = {"data": [{"id": "m1", "timestamp": iso(now - 3600)}]}
    comments = {"data": [
        {"id": "lost1", "text": "гайд пожалуйста", "timestamp": iso(now - 600), "from": {"id": "42", "username": "a"}},
        {"id": "fresh", "text": "гайд", "timestamp": iso(now - 10), "from": {"id": "43", "username": "b"}},
        {"id": "old", "text": "гайд", "timestamp": iso(now - 4 * 86400), "from": {"id": "44", "username": "c"}},
        {"id": "mine", "text": "гайд", "timestamp": iso(now - 600), "from": {"id": IG, "username": "studio.ai"}},
        {"id": "nope", "text": "огонь", "timestamp": iso(now - 600), "from": {"id": "45", "username": "d"}}]}
    real = env.meta.__call__

    def route(method, url, headers, body):
        if method == "GET" and "/media?" in url:
            return 200, {}, json.dumps(media).encode()
        if method == "GET" and "/comments?" in url:
            return 200, {}, json.dumps(comments).encode()
        return real(method, url, headers, body)
    env.engine.graph.transport = route
    feed(env, comment_env("гайд", cid="lost-but-webhook-came", user="46", media="m1"))
    env.drain()
    assert env.engine.reconcile() == 1
    env.engine.reconcile()                          # second poll: nothing new
    env.drain()
    targets = sorted(p[1]["recipient"]["comment_id"] for p in greets(env))
    assert targets == ["lost-but-webhook-came", "lost1"]


def test_no_catchup_for_people_who_came_by_dm(env):
    add_word(env)
    env.meta.next_send = [(400, {"error": {"code": 100, "error_subcode": 2534001}})]
    feed(env, comment_env("гайд"))
    env.run_for(30)
    feed(env, dm_env("гайд", mid="dm-later", ts=int(env.clock() * 1000)))
    env.run_for(30 * 60, step=30)
    assert not env.store.q("SELECT 1 FROM jobs WHERE kind='greet_catchup'")


def test_reconcile_stops_on_quota(env):
    add_word(env)
    calls = []

    def route(method, url, headers, body):
        calls.append(url)
        return 200, {"X-App-Usage": '{"call_count":95,"total_cputime":1,"total_time":1}'}, b'{"data":[]}'
    env.engine.graph.transport = route
    assert env.engine.reconcile() == 0
    assert len(calls) == 1 and env.store.get_state("pause_all_until") > env.clock()


@pytest.mark.parametrize("env", [False], indirect=True)
def test_no_gate_material_right_after_press(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    env.drain()
    assert not [c for c in env.meta.calls if c[0] == "GET"], "no follow check"
    btn = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]
    assert btn["type"] == "web_url"
    feed(env, postback_env(greet_payload(env), mid="pb2"))   # one-time button
    env.run_for(10)
    assert len([p for p in greets(env) if p[1]["recipient"] == {"id": USER}]) == 1


def home_route(e, captions, fails=False):
    """Caption API double: GET {media_id}?fields=caption answers from `captions`; returns the media ids asked."""
    real = e.meta.__call__
    asked = []

    def route(method, url, headers, body):
        if method == "GET" and "fields=caption" in url:
            mid = url.split("?")[0].rsplit("/", 1)[-1]
            asked.append(mid)
            if fails:
                return 500, {}, json.dumps({"error": {"code": 1}}).encode()
            return 200, {}, json.dumps({"caption": captions.get(mid, "")}).encode()
        return real(method, url, headers, body)
    e.engine.graph.transport = route
    return asked


def test_home_caption_gives_generous_match(env):
    add_word(env, key="baktool", word="baktool", tag="M")
    asked = home_route(env, {"M1": 'Comment "BAKTOOL" and I\'ll DM you the skill'})
    feed(env, comment_env("Backtol", media="M1"))          # 2 typos, but the reel advertises the word
    env.run_for(10)
    flows = admin.recent_flows(env.store)
    assert len(flows) == 1 and flows[0]["key"] == "baktool"
    feed(env, comment_env("Backtol", cid="c2", media="M2"))        # caption without a code word
    env.run_for(10)
    assert len(admin.recent_flows(env.store)) == 1
    feed(env, comment_env("Backtol", cid="c3", user="200", media="M1"))   # another viewer, same reel
    env.run_for(10)
    assert len(admin.recent_flows(env.store)) == 2
    assert asked == ["M1", "M2"], "the caption lookup is cached per media"


def test_home_caption_api_failure(env):
    add_word(env, key="baktool", word="baktool", tag="M")
    home_route(env, {}, fails=True)
    feed(env, comment_env("Backtol", media="M1"))
    env.run_for(10)
    assert admin.recent_flows(env.store) == []
    assert env.store.q("SELECT * FROM media_home") == [], "a failed lookup is not cached"


REFUSALS = {
    "refused": (400, {"error": {"code": 10, "error_subcode": 2534001}}),
    "permanent": (400, {"error": {"code": 551}}),
    "unconfirmed": (500, {"error": {"code": 1}}),
}


def _state(env):
    return admin.recent_flows(env.store)[0]["state"]


@pytest.mark.parametrize("refusal", REFUSALS)
def test_refused_follow_prompt_leaves_the_greeting_button_alive(env, refusal):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    env.meta.next_send = [REFUSALS[refusal]]
    feed(env, postback_env(payload))
    env.run_for(60)
    assert _state(env) == "stale" and not env.meta.next_send
    env.meta.follow = True
    feed(env, postback_env(payload, mid="pb-again", ts=int(env.clock() * 1000)))
    env.run_for(60)
    assert _state(env) == "delivered"


def test_button_of_a_prompt_that_came_after_all_works(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    env.meta.next_send = [REFUSALS["unconfirmed"]]
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    prompt = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    assert ":r0:" in prompt
    env.meta.follow = True
    feed(env, postback_env(prompt, mid="pb-again", ts=int(env.clock() * 1000)))
    env.run_for(60)
    assert _state(env) == "delivered"


@pytest.mark.parametrize("refusal", ["refused", "permanent"])
def test_refused_material_comes_with_the_next_press(env, refusal):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    env.meta.next_send = [REFUSALS[refusal]]
    feed(env, postback_env(payload))
    env.run_for(60)
    assert _state(env) == "stale"
    feed(env, postback_env(payload, mid="pb-again", ts=int(env.clock() * 1000)))
    env.run_for(60)
    assert _state(env) == "delivered"


@pytest.mark.parametrize("kind, state", [("not_subscribed", "stale"), ("material", "unconfirmed")])
def test_crash_while_answering_a_press(env, kind, state):
    add_word(env)
    env.meta.follow = kind == "material"
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    for _ in range(600):
        if env.store.q1("SELECT 1 FROM jobs WHERE kind=? AND status='pending'", (kind,)):
            break
        env.worker.tick()
        env.clock.advance(.2)
    with env.store.tx() as c:
        assert c.execute("UPDATE jobs SET status='sending' WHERE kind=? AND status='pending'", (kind,)).rowcount == 1
    env.worker.recover()
    assert _state(env) == state


def test_check_again_works_after_several_refused_prompts(env):
    add_word(env)
    env.meta.follow = False
    feed(env, comment_env("гайд"))
    env.run_for(10)
    feed(env, postback_env(greet_payload(env)))
    env.run_for(60)
    prompt = env.meta.posts()[-1][1]["message"]["attachment"]["payload"]["buttons"][0]["payload"]
    for n in range(3):
        env.meta.next_send = [REFUSALS["refused"]]
        feed(env, postback_env(prompt, mid=f"pb-{n}", ts=int(env.clock() * 1000)))
        env.run_for(60)
        assert _state(env) == "stale" and not env.meta.next_send
    env.meta.follow = True
    feed(env, postback_env(prompt.replace(":r0:", ":r9:"), mid="pb-forged", ts=int(env.clock() * 1000)))
    env.run_for(60)
    assert _state(env) == "stale"
    feed(env, postback_env(prompt, mid="pb-last", ts=int(env.clock() * 1000)))
    env.run_for(60)
    assert _state(env) == "delivered"


def test_crash_during_the_greeting_still_replies_under_the_comment(env):
    add_word(env)
    feed(env, comment_env("гайд"))
    env.engine.process_inbox()
    with env.store.tx() as c:
        assert c.execute("UPDATE jobs SET status='sending' WHERE kind='greet_comment'").rowcount == 1
    env.worker.recover()
    assert _state(env) == "greet_unconfirmed"
    env.worker.recover()
    env.run_for(60)
    assert [p[0].rsplit("/", 1)[1] for p in env.meta.posts()] == ["replies"]


@pytest.mark.parametrize("meta, paused", [(True, True), (False, False)])
def test_codes_of_meta_pause_only_the_channels_of_meta(env, meta, paused):
    env.engine.graph.meta_codes = meta
    with env.store.tx() as c:
        for code in (4, 32, 190):                                # in other messengers they mean something else
            env.engine._account_effects(c, {"id": 1, "kind": "send_dm"}, Result("permanent", 400, code), env.clock(), False)
    assert bool(env.store.get_state("pause_all_until")) is bool(env.store.get_state("token_blocked")) is paused


TITLES = ("I follow you now", "Give it to me")


def soft_env(env):
    env.engine.lim = env.worker.lim = replace(env.engine.lim, soft_ask=TITLES)
    add_word(env)
    feed(env, comment_env("гайд"))
    env.run_for(10)
    payload = greet_payload(env)
    env.meta.calls.clear()
    return payload


def dms(env):
    return [d["message"]["attachment"]["payload"] for _, d in env.meta.posts() if d.get("recipient") == {"id": USER}]


@pytest.mark.parametrize("env", [False], indirect=True)
@pytest.mark.parametrize("n", [0, 1])
def test_soft_ask_waits_for_a_press_then_gives_the_material(env, n):
    payload = soft_env(env)
    env.meta.follow = False
    feed(env, postback_env(payload))
    env.run_for(120)
    assert len(dms(env)) == 1, "the ask, and nothing more until the person presses"
    ask = dms(env)[0]
    assert ask["text"] == make_spec()["not_subscribed"]
    assert [(b["type"], b["title"]) for b in ask["buttons"]] == [("postback", t) for t in TITLES]
    for mid in ("pb2", "pb3"):                               # still not following; the second press gives nothing new
        feed(env, postback_env(ask["buttons"][n]["payload"], mid=mid))
        env.run_for(60)
    feed(env, postback_env(payload, mid="pb4"))
    env.run_for(60)
    assert len(dms(env)) == 2 and dms(env)[1]["buttons"][0]["type"] == "web_url"
    assert _state(env) == "delivered"


@pytest.mark.parametrize("env", [False], indirect=True)
def test_soft_ask_skips_a_follower(env):
    payload = soft_env(env)
    env.meta.follow = True
    feed(env, postback_env(payload))
    env.run_for(30)
    assert [d["buttons"][0]["type"] for d in dms(env)] == ["web_url"]


@pytest.mark.parametrize("env", [False], indirect=True)
def test_refused_soft_ask_comes_with_the_next_press(env):
    payload = soft_env(env)
    env.meta.follow = False
    env.meta.next_send = [REFUSALS["refused"]]
    feed(env, postback_env(payload))
    env.run_for(30)
    assert _state(env) == "stale"
    feed(env, postback_env(payload, mid="pb2", ts=int(env.clock() * 1000)))
    env.run_for(30)
    feed(env, postback_env(dms(env)[-1]["buttons"][1]["payload"], mid="pb3", ts=int(env.clock() * 1000)))
    env.run_for(30)
    assert _state(env) == "delivered"


@pytest.mark.parametrize("bad", [True, "Send it", ["x" * 21], [""], ["a", "b", "c", "d"]])
def test_soft_ask_titles_are_checked(bad):
    with pytest.raises(ValueError, match="soft_ask"):
        Limits(soft_ask=bad)
