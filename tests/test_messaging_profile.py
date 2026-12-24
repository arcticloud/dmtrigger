"""Conversation starters and the menu: REST, sending them to Meta, retries, new logins, old databases."""
import json
import logging
import sqlite3
import urllib.parse
from dataclasses import replace
from types import SimpleNamespace

import pytest

from conftest import IG, graph_spec, publish
from test_api_flows import api_ok, assert_error, json_request, running, token
from test_connection import OAuthMeta, connect, make  # noqa: F401  (make is a fixture)
from dmtrigger import cli, flow_defs, messaging_profile
from dmtrigger.api_messaging_profile import MESSAGING_PROFILE_PATH, messaging_profile_routes
from dmtrigger.erasure import erase_account
from dmtrigger.messaging_profile import save, view
from dmtrigger.meta import Graph
from dmtrigger.migrations import TARGET_VERSION, migrate, read_version
from dmtrigger.store import Store

NODES = {"first": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}}
BODY = {"starters": [{"question": "What do you sell?", "flow_id": "sell"}],
        "menu": [{"type": "flow", "title": "Shop", "flow_id": "sell"},
                 {"type": "url", "title": "Site", "url": "https://example.com/"}]}
EMPTY = {"starters": [], "menu": []}


def flow(env, flow_id="sell"):
    publish(env, graph_spec(NODES, flow_id=flow_id, word=flow_id))


def calls(env):
    """The messenger_profile calls so far: (method, url, body)."""
    return [call for call in env.meta.calls if "messenger_profile" in call[1]]


def sync(env):
    return view(env.store)["sync"]


# ------------------------------------------------------------------------------------------------ REST
@pytest.fixture
def api_env(tmp_path):
    store = Store(tmp_path / "t.db")
    env = SimpleNamespace(store=store, clock=lambda: 1000.0)
    flow(env)
    writer, reader = token(store, "w", ("write",)), token(store, "r")
    with running(store, routes=messaging_profile_routes()) as (port, _):
        env.put = lambda body, tok=writer: json_request(port, "PUT", MESSAGING_PROFILE_PATH, tok=tok, payload=body)
        env.get = lambda query="", tok=reader: json_request(port, "GET", MESSAGING_PROFILE_PATH + query, tok=tok)
        env.reader = reader
        yield env
    store.close()


def test_rest_round_trip(api_env):
    assert api_ok(*api_env.get()) == {"starters": [], "menu": [], "sync": {
        "status": "not_set", "error": None, "meta_code": None, "attempts": 0, "applied_at": None,
        "next_attempt_at": None, "dry_run": False}}
    saved = api_ok(*api_env.put(BODY))
    assert saved == api_ok(*api_env.get()) and saved["sync"]["status"] == "pending"
    ids = [item["id"] for item in saved["starters"] + saved["menu"]]
    assert len(set(ids)) == 3 and all(len(i) == 32 for i in ids)
    assert saved["starters"][0] == {"id": ids[0], "question": "What do you sell?", "flow_id": "sell",
                                    "flow_status": "active"}
    assert saved["menu"][1] == {"id": ids[2], "type": "url", "title": "Site", "url": "https://example.com/"}

    # known ids survive renaming and reordering, a missing id makes a new item
    changed = api_ok(*api_env.put({"starters": [], "menu": [
        {"id": ids[2], "type": "url", "title": "New", "url": "https://example.com/new"},
        {"type": "flow", "title": "Shop", "flow_id": "sell"}]}))
    assert changed["menu"][0]["id"] == ids[2] and changed["menu"][1]["id"] not in ids and changed["starters"] == []
    assert_error(*api_env.put(BODY, api_env.reader), 403, "forbidden")
    assert_error(*api_env.get("?x=1"), 422, "invalid_query")


@pytest.mark.parametrize("change,path", [
    ({"starters": [{"question": "Q", "flow_id": "sell"}] * 5}, "/starters"),
    ({"menu": [{"type": "flow", "title": "T", "flow_id": "sell"}] * 6}, "/menu"),
    ({"menu": None}, "/menu"), ({"extra": 1}, "/extra"),
    ({"starters": ["Q"]}, "/starters/0"),
    ({"starters": [{"question": " ", "flow_id": "sell"}]}, "/starters/0/question"),
    ({"starters": [{"question": "a\nb", "flow_id": "sell"}]}, "/starters/0/question"),
    ({"starters": [{"question": "x" * 81, "flow_id": "sell"}]}, "/starters/0/question"),
    ({"starters": [{"question": "Hi {{contact.username}}", "flow_id": "sell"}]}, "/starters/0/question"),
    ({"starters": [{"question": "Q", "flow_id": "nope"}]}, "/starters/0/flow_id"),
    ({"starters": [{"question": "Q", "flow_id": ["sell"]}]}, "/starters/0/flow_id"),
    ({"starters": [{"question": "Q"}]}, "/starters/0"),
    ({"starters": [{"question": "Q", "flow_id": "sell", "payload": "x"}]}, "/starters/0/payload"),
    ({"starters": [{"id": "a" * 32, "question": "Q", "flow_id": "sell"}]}, "/starters/0/id"),
    ({"menu": [{"type": "call", "title": "T"}]}, "/menu/0/type"),
    ({"menu": [{"type": "flow", "title": "x" * 31, "flow_id": "sell"}]}, "/menu/0/title"),
    ({"menu": [{"type": "url", "title": "T", "url": "http://example.com"}]}, "/menu/0/url"),
    ({"menu": [{"type": "url", "title": "T", "url": "https://a.b", "flow_id": "sell"}]}, "/menu/0/flow_id"),
])
def test_validation_names_the_place(api_env, change, path):
    api_ok(*api_env.put(BODY))
    before = api_ok(*api_env.get())
    error = assert_error(*api_env.put({**EMPTY, **change}), 422, "invalid_messaging_profile", details=None)
    assert [d["path"] for d in error["details"]] == [path]
    assert api_ok(*api_env.get()) == before


def test_both_lists_are_required_and_an_id_is_used_once(api_env):
    error = assert_error(*api_env.put({"menu": []}), 422, "invalid_messaging_profile", details=None)
    assert error["details"][0]["message"] == "missing field 'starters'"
    starter = api_ok(*api_env.put(BODY))["starters"][0]
    del starter["flow_status"]
    for body in ({"starters": [starter, starter], "menu": []},
                 {"starters": [], "menu": [{"id": starter["id"], "type": "flow", "title": "T", "flow_id": "sell"}]}):
        assert_error(*api_env.put(body), 422, "invalid_messaging_profile", details=None)
    assert_error(*api_env.put([]), 422, "invalid_messaging_profile", details=None)


def test_the_routes_are_served():
    assert {(r.method, r.path) for r in messaging_profile_routes()} <= {(r.method, r.path) for r in cli._control_routes()}


# ------------------------------------------------------------------------------------------------ sending to Meta
@pytest.mark.parametrize("login", ["facebook", "unified", "instagram"])
def test_what_is_sent_for_each_login(env, login):
    host = f"https://graph.{'instagram' if login == 'instagram' else 'facebook'}.com"
    env.engine.graph = Graph(replace(env.acc, login=login, graph_host=host), SimpleNamespace(access_token="EAAtoken"),
                             transport=env.meta)
    query = "?platform=instagram" if login != "instagram" else ""
    flow(env)
    env.drain()
    assert calls(env) == []                             # nothing was ever saved, so nothing is touched
    save(env.store, BODY)
    env.drain()
    items = view(env.store)
    url = f"{host}/{env.acc.graph_version}/{IG}/messenger_profile{query}"
    assert calls(env) == [
        ("POST", url, {"platform": "instagram", "ice_breakers": [{"locale": "default", "call_to_actions": [
            {"question": "What do you sell?", "payload": "dmtrigger3:" + items["starters"][0]["id"]}]}]}),
        ("POST", url, {"platform": "instagram", "persistent_menu": [{"locale": "default", "call_to_actions": [
            {"type": "postback", "title": "Shop", "payload": "dmtrigger3:" + items["menu"][0]["id"]},
            {"type": "web_url", "title": "Site", "url": "https://example.com/"}]}]})]
    assert items["sync"]["status"] == "applied" and items["sync"]["applied_at"] == env.clock()
    env.meta.calls.clear()
    save(env.store, {**BODY, "starters": []})
    env.drain()
    assert calls(env)[0] == ("DELETE", url, {"fields": ["ice_breakers"]})
    env.run_for(5)
    assert len(calls(env)) == 2


def test_an_empty_list_keeps_what_another_tool_has_set(env):
    flow(env)
    save(env.store, {**BODY, "menu": []})
    env.drain()
    save(env.store, EMPTY)
    env.drain()
    assert [(m, list(b)) for m, _, b in calls(env)] == [
        ("POST", ["platform", "ice_breakers"]), ("DELETE", ["fields"])]
    assert sync(env)["status"] == "applied"


@pytest.mark.parametrize("answer,code,meta_code", [
    ((400, {"error": {"code": 100, "message": "SECRET TEXT"}}), "rejected_by_meta", 100),
    ((403, {"error": {"code": 10, "message": "SECRET TEXT"}}), "missing_permission", 10),
    ((403, {"error": {"code": 200, "message": "SECRET TEXT"}}), "missing_permission", 200),
])
def test_a_refusal_is_final_until_the_next_save(env, caplog, answer, code, meta_code):
    caplog.set_level(logging.DEBUG)
    flow(env)
    env.meta.next_send = [answer]
    save(env.store, BODY)
    env.run_for(3 * 86400, step=3600)
    status = sync(env)
    assert (status["status"], status["error"]["code"], status["meta_code"]) == ("failed", code, meta_code)
    assert status["next_attempt_at"] is None and len(calls(env)) == 2           # the menu was still tried
    assert "SECRET" not in caplog.text + json.dumps(status) and "EAAtoken" not in caplog.text
    save(env.store, BODY)
    env.drain()
    assert sync(env)["status"] == "applied" and len(calls(env)) == 4


def test_a_silent_meta_is_retried_later_and_only_for_the_missing_part(env):
    flow(env)
    env.meta.next_send = [(200, {}), (500, {}), (500, {})]
    save(env.store, BODY)
    env.drain()
    status = sync(env)
    assert (status["status"], status["error"]["code"], status["attempts"]) == ("pending", "meta_unavailable", 1)
    assert status["next_attempt_at"] == env.clock() + 60
    env.clock.advance(59)
    env.drain()
    assert len(calls(env)) == 2
    env.clock.advance(1)
    env.drain()
    assert len(calls(env)) == 3 and sync(env)["next_attempt_at"] == env.clock() + 120
    env.clock.advance(120)
    env.drain()
    assert ["persistent_menu" in body for _, _, body in calls(env)] == [False, True, True, True]
    assert sync(env)["status"] == "applied" and sync(env)["error"] is None


def test_retries_end(env):
    flow(env)
    env.meta.next_send = [(500, {})] * 50
    save(env.store, BODY)
    env.run_for(5 * 86400, step=1800)
    assert sync(env)["status"] == "failed" and len(calls(env)) == messaging_profile.ATTEMPTS_MAX


def test_a_crash_between_the_calls_is_repeated_after_a_pause(env, monkeypatch):
    flow(env)
    monkeypatch.setattr(env.engine.graph, "set_messenger_profile", lambda *a: 1 / 0)
    save(env.store, BODY)
    env.drain()
    assert sync(env)["status"] == "pending" and sync(env)["attempts"] == 1
    monkeypatch.undo()
    env.clock.advance(60)
    env.drain()
    assert sync(env)["status"] == "applied"


def test_a_dead_token_stops_everything_and_a_rate_limit_waits(env):
    flow(env)
    env.meta.next_send = [(400, {"error": {"code": 613}})]
    save(env.store, BODY)
    env.drain()
    assert sync(env)["error"]["code"] == "rate_limited" and len(calls(env)) == 1
    assert env.store.get_state("pause_all_until") > env.clock()
    env.run_for(3 * 3600, step=300)
    assert sync(env)["status"] == "applied"
    env.meta.next_send = [(400, {"error": {"code": 190}})]
    save(env.store, BODY)
    env.drain()
    n = len(calls(env))
    env.run_for(3600, step=300)
    assert sync(env)["status"] == "pending" and sync(env)["error"]["code"] == "token_rejected"
    assert env.store.get_state("token_blocked") and len(calls(env)) == n


def test_frequent_saves_stay_below_metas_limit(env):
    flow(env)
    for _ in range(20):
        save(env.store, BODY)
        env.drain()
    assert len(calls(env)) == 8 and sync(env)["status"] == "pending"
    env.clock.advance(601)
    env.drain()
    assert len(calls(env)) == 10 and sync(env)["status"] == "applied"


def test_a_save_during_the_calls_is_sent_too(env, monkeypatch):
    flow(env)
    original, done = env.engine.graph.set_messenger_profile, []

    def slow(part, value):
        if not done:
            done.append(save(env.store, EMPTY))
        return original(part, value)
    monkeypatch.setattr(env.engine.graph, "set_messenger_profile", slow)
    save(env.store, BODY)
    env.drain()
    assert [m for m, _, _ in calls(env)] == ["POST", "POST", "DELETE", "DELETE"]
    assert sync(env)["status"] == "applied"


@pytest.mark.parametrize("graph", ["dry", "demo"])
def test_dry_run_and_demo_never_call_meta(env, graph):
    from dmtrigger import demo

    env.engine.acc = replace(env.acc, dry_run=True)
    cls = cli.DryGraph if graph == "dry" else demo.DemoGraph
    env.engine.graph = cls(env.acc, SimpleNamespace(access_token="EAAtoken"), transport=env.meta)
    flow(env)
    save(env.store, BODY)
    env.drain()
    assert env.meta.calls == [] and sync(env)["status"] == "applied" and sync(env)["dry_run"] is True


# ------------------------------------------------------------------------------------------------ logins
def test_items_wait_for_an_account_and_follow_a_new_one(make):  # noqa: F811
    env = make(meta=OAuthMeta())
    graph_calls = env.meta.graph.calls
    flow(env)
    save(env.store, BODY)
    env.drain()
    assert sync(env)["error"]["code"] == "not_connected" and graph_calls == []
    connect(env)
    env.drain()
    assert sync(env)["status"] == "applied" and len(graph_calls) == 2
    env.clock.advance(601)
    env.drain()
    assert len(graph_calls) == 2

    env.c.disconnect()
    env.drain()
    assert (sync(env)["status"], sync(env)["error"]["code"]) == ("pending", "not_connected")
    save(env.store, {**BODY, "starters": []})
    connect(env)                                        # the same account: its old starters are removed
    env.drain()
    assert [c[0] for c in graph_calls] == ["POST", "POST", "DELETE", "POST"] and sync(env)["status"] == "applied"

    env.c.disconnect()
    env.clock.advance(601)
    env.meta.user_id = "17841499999999999"
    save(env.store, EMPTY)
    env.drain()
    connect(env)                                        # another account: whatever it has is not ours to remove
    env.drain()
    assert env.c.grant.ig_user_id == "17841499999999999"
    assert len(graph_calls) == 4 and sync(env)["status"] == "applied"


def test_changing_the_account_keeps_the_items(env):
    flow(env)
    save(env.store, BODY)
    erase_account(env.store, now=env.clock())
    assert len(view(env.store)["menu"]) == 2


def subscribed(env):
    return [params["subscribed_fields"].split(",") for _, path, params, _ in env.meta.calls if "subscribed_apps" in path]


def test_an_account_without_the_new_field_keeps_working(make):  # noqa: F811
    env = make(meta=OAuthMeta())
    answer = env.meta.__class__.__call__

    class Old(OAuthMeta):
        def __call__(self, method, url, headers, body):
            self.fail = {"/subscribed_apps": (400, {"error": {"code": 100}})} if "messaging_referral" in \
                urllib.parse.unquote(url) else {}
            return answer(self, method, url, headers, body)
    env.meta.__class__ = Old
    connect(env)
    status = env.c.status()
    assert status["connected"] and status["webhook"]["fields"] == [
        "comments", "live_comments", "messages", "messaging_postbacks"]
    assert "webhook_not_subscribed" not in [p["code"] for p in status["problems"]]
    env.clock.advance(7200)
    env.drain()
    assert len(subscribed(env)) == 2                    # both lists once, no hourly repeats


def test_an_account_connected_before_the_update_gets_the_field(make):  # noqa: F811
    env = make(meta=OAuthMeta())
    connect(env)
    with env.store.tx() as c:                           # what an older version leaves behind
        c.execute("DELETE FROM account_state WHERE key='connection_webhook_fields'")
    env.meta.calls.clear()
    env.meta.fail = {"/subscribed_apps": (500, {})}
    env.clock.advance(61)
    env.drain()
    status = env.c.status()
    assert status["connected"] and status["problems"] == [
        p for p in status["problems"] if p["code"] != "webhook_not_subscribed"]
    env.meta.fail = {}
    env.clock.advance(3700)
    env.drain()
    assert env.c.status()["webhook"]["fields"][-1] == "messaging_referral"
    n = len(subscribed(env))
    env.clock.advance(7200)
    env.drain()
    assert len(subscribed(env)) == n


# ------------------------------------------------------------------------------------------------ old database
def test_a_database_of_the_previous_version_gets_the_table(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    flow_defs.save_flow(store, graph_spec(NODES), create=True, now=1.0)
    store.close()
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("DROP TABLE messaging_profile_items")
    con.execute("UPDATE meta SET value='4' WHERE key='schema'")
    con.close()
    store = Store(path)
    try:
        assert read_version(store._con) == TARGET_VERSION and view(store)["starters"] == []
        save(store, {"starters": [{"question": "Q", "flow_id": "flow"}], "menu": []})
        migrate(store._con)
        assert len(view(store)["starters"]) == 1 and view(store)["starters"][0]["flow_status"] == "stopped"
    finally:
        store.close()
