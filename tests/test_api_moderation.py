"""REST routes of spam under posts."""
import contextlib
import http.client
import json
import threading

import pytest
import test_moderation as spam

from dmtrigger import cli
from dmtrigger.api import make_server
from dmtrigger.api_moderation import moderation_routes
from dmtrigger.api_tokens import create_token

PATH = "/api/v1/moderation"


@contextlib.contextmanager
def running(env):
    woken = []
    srv = make_server("127.0.0.1", 0, store=env.store, wake=lambda: woken.append(1), origins=(), clock=env.clock,
                      routes=moderation_routes())
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    tokens = {scope: create_token(env.store, scope, [scope], now=1.0)["token"] for scope in ("read", "write")}

    def call(method, target="", payload=None, scope="write"):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, PATH + target, body=None if payload is None else json.dumps(payload).encode(),
                         headers={"Authorization": "Bearer " + tokens[scope], "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    call.woken = woken
    try:
        yield call
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def settings(**change):
    return {"mode": "dry", "words": ["казино"], "links": False, **change}


def test_settings_comments_and_decisions(env):
    with running(env) as call:
        status, body = call("GET", scope="read")
        assert status == 200 and body["data"]["mode"] == "off" and body["data"]["words"] == []
        status, body = call("PUT", payload=settings(words=[" Казино ", "КАЗИНО!", "лёгкие  деньги"]))
        assert status == 200 and body["data"]["words"] == ["Казино", "лёгкие деньги"]
        for n in range(3):
            spam.comment(env, cid=f"s{n}", user=str(1000 + n))
        assert call("GET", scope="read")[1]["data"]["counts"]["would_hide"] == 3
        status, body = call("GET", "/comments?state=would_hide&limit=2&offset=1", scope="read")
        assert [row["comment_id"] for row in body["data"]] == ["s1", "s0"] and body["meta"] == {"total": 3}
        row = body["data"][0]
        assert (row["reason"], row["word"], row["waiting_for"], row["restore_failed"]) == \
            ("word", "Казино", None, False)
        status, body = call("POST", "/comments/s1", {"action": "hide"})
        assert status == 200 and body["data"]["state"] == "queued" and call.woken
        assert call("POST", "/comments/s1", {"action": "hide"})[1]["data"]["state"] == "queued"
        env.drain()
        assert spam.hides(env) == ["s1?hide=true"]
        assert call("POST", "/comments/s1", {"action": "restore"})[1]["data"]["waiting_for"] == "restore"
        assert call("POST", "/comments/s0", {"action": "ignore"})[1]["data"]["state"] == "ignored"
        assert call("POST", "/comments/s2", {"action": "restore"})[0] == 409


@pytest.mark.parametrize("payload", [
    None, [], {}, settings(mode="auto"), settings(mode=None), settings(links=1), settings(words="казино"),
    settings(extra=1),
    settings(words=["а"]), settings(words=["!!!"]), settings(words=["а!"]), settings(words=["x" * 61]),
    settings(words=[5]),
    settings(words=["a\nb"]), settings(words=[f"word{n}" for n in range(201)]), settings(mode=["on"]),
])
def test_invalid_settings_change_nothing(env, payload):
    with running(env) as call:
        call("PUT", payload=settings())
        status, body = call("PUT", payload=payload)
        assert status in (400, 422) and body["ok"] is False
        assert call("GET")[1]["data"]["words"] == ["казино"]


def test_scopes_and_bad_requests(env):
    with running(env) as call:
        assert call("PUT", payload=settings(), scope="read")[0] == 403
        assert call("POST", "/comments/s1", {"action": "hide"}, scope="read")[0] == 403
        assert call("POST", "/comments/s1", {"action": "hide"})[0] == 404
        for body in ({"action": "delete"}, {"action": ["hide"]}, {}, {"action": "hide", "x": 1}):
            assert call("POST", "/comments/s1", body)[0] == 422
        for query in ("?state=gone", "?limit=0", "?limit=x", "?offset=-1", "?q=1"):
            assert call("GET", "/comments" + query)[0] == 422, query


def test_mounted():
    assert {r.path for r in moderation_routes()} <= {r.path for r in cli._control_routes()}
