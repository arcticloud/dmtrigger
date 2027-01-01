"""The routes of the code words over HTTP, and what a key of an agent leaves behind."""
import contextlib
import http.client
import json
import threading

import pytest
from conftest import make_spec

from dmtrigger import cli, words
from dmtrigger.api import Request, make_server
from dmtrigger.api_tokens import create_token
from dmtrigger.api_words import ACTIVE_PATH, DRAFT_PATH, word_routes


@contextlib.contextmanager
def serving(env):
    woken = []
    server = make_server("127.0.0.1", 0, store=env.store, wake=lambda: woken.append(1), clock=env.clock,
                         routes=word_routes())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    keys = {scope: create_token(env.store, scope, [scope], now=1)["token"] for scope in ("read", "write")}

    def ask(method, path, payload=None, *, key="write", match=()):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            body = payload if isinstance(payload, (bytes, type(None))) else json.dumps(payload).encode()
            connection.putrequest(method, "/api/v1/words" + path)
            for name, value in (("Authorization", f"Bearer {keys[key]}"), *(("If-Match", value) for value in match),
                                ("Content-Length", str(len(body or b"")))):
                connection.putheader(name, value)
            connection.endheaders(body)
            answer = connection.getresponse()
            data = json.loads(answer.read())
            return answer.status, data["data"] if data["ok"] else data["error"]
        finally:
            connection.close()

    try:
        yield ask, woken
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def draft_body(spec, revision=None, live=None):
    return {"spec": spec, "revision": revision, "live": live}


def test_a_word_is_written_published_and_switched(env):
    spec = make_spec("job", "job")
    with serving(env) as (ask, woken):
        assert ask("PUT", "/job/draft", draft_body(spec), key="read")[0] == 403
        status, saved = ask("PUT", "/job/draft", draft_body(spec))
        assert status == 200 and saved["draft"]["agent"] is None and not woken
        assert ask("GET", "/job", key="read") == (200, saved)
        assert ask("GET", "", key="read")[1][0]["draft"]["issues"] == 0
        assert ask("PUT", "/job/draft", draft_body(spec))[1]["code"] == "conflict"
        status, live = ask("POST", "/job/publish", {"revision": saved["draft"]["revision"]})
        assert (status, live["live"], live["draft"], len(woken)) == (200, True, None, 1)
        status, off = ask("POST", "/job/active", {"active": False})
        assert (status, off["active"], "spec" in off, len(woken)) == (200, False, False, 2)
        status, error = ask("PUT", "/job/draft", draft_body(spec, live="0" * 32))
        assert (status, error["code"]) == (409, "word_changed")
        status, part = ask("PUT", "/job/draft", draft_body({"key": "job"}, live=live["revision"]))
        status, error = ask("POST", "/job/publish", {"revision": part["draft"]["revision"]})
        assert (status, error["code"], error["details"]) == (422, "invalid_word", part["draft"]["issues"])
        assert ask("DELETE", "/job/draft", match=[part["draft"]["revision"]]) == (200, {"deleted": True})
        assert len(woken) == 2
        status, error = ask("DELETE", "/job/draft", match=[part["draft"]["revision"]])
        assert (status, error["code"]) == (404, "not_found")
        for method, path, payload in [("GET", "/nope", None), ("POST", "/nope/publish", {"revision": "x"}),
                                      ("POST", "/nope/active", {"active": True})]:
            status, error = ask(method, path, payload)
            assert (status, error["code"]) == (404, "not_found"), path


def test_discarding_names_the_draft_that_was_read(env):
    spec = make_spec()
    with serving(env) as (ask, _):
        first = ask("PUT", "/gaid/draft", draft_body(spec))[1]["draft"]["revision"]
        save = next(r for r in word_routes() if (r.method, r.path) == ("PUT", DRAFT_PATH))
        newer = draft_body({**spec, "material": "By the agent"}, first)
        save.handler(Request(env.store, lambda: None, 50.0, {"key": "gaid"}, {}, {}, json.dumps(newer).encode(),
                             caller={"role": "agent", "name": "helper"}))
        status, error = ask("DELETE", "/gaid/draft", match=[first])
        assert (status, error["code"]) == (409, "conflict")
        kept = ask("GET", "/gaid")[1]["draft"]
        assert (kept["spec"]["material"], kept["agent"]["name"]) == ("By the agent", "helper")
        for match, status, code in ((), 428, "revision_required"), (("*",), 428, "revision_required"), (
                (kept["revision"], kept["revision"]), 422, "invalid_word"):
            answer = ask("DELETE", "/gaid/draft", match=match)
            assert (answer[0], answer[1]["code"]) == (status, code), match
        assert ask("DELETE", "/gaid/draft", match=[f'"{kept["revision"]}"']) == (200, {"deleted": True})


def test_the_answer_to_a_switch_is_what_that_switch_left(env):
    words.add(env.store, make_spec())
    route = next(r for r in word_routes() if (r.method, r.path) == ("POST", ACTIVE_PATH))
    back = lambda: words.set_active(env.store, "gaid", True)        # as if somebody switched it on right after
    answer = route.handler(Request(env.store, back, 50.0, {"key": "gaid"}, {}, {}, b'{"active": false}'))
    assert json.loads(answer.body)["data"]["active"] is False and words.get(env.store, "gaid")["active"] is True


def test_wrong_requests_are_refused_and_never_break(env):
    spec = make_spec()
    with serving(env) as (ask, woken):
        wrong = [("GET", "?x=1", None), ("GET", "/gaid?x=1", None), ("DELETE", "/gaid/draft", {}),
                 ("PUT", "/gaid/draft", []), ("PUT", "/gaid/draft", {"spec": spec, "revision": None}),
                 ("PUT", "/gaid/draft", {**draft_body(spec), "more": 1}), ("PUT", "/gaid/draft", draft_body(spec, 1)),
                 ("PUT", "/gaid/draft", draft_body(spec, live=[])), ("PUT", "/other/draft", draft_body(spec)),
                 ("PUT", "/gaid/draft", draft_body({"key": "gaid", "material": "\ud800"})),
                 ("POST", "/gaid/publish", {}), ("POST", "/gaid/publish", {"revision": None}),
                 ("POST", "/gaid/active", {"active": 1}), ("POST", "/gaid/active", "x")]
        for method, path, payload in wrong:
            status, error = ask(method, path, payload)
            assert (status, error["code"]) == (422, "invalid_word"), (method, path, payload)
        for body in (b'{"spec": {"key": "gaid", "aliases": NaN}, "revision": null, "live": null}',
                     b'{"spec": {"key": "gaid", "aliases": 1e999}, "revision": null, "live": null}'):
            assert ask("PUT", "/gaid/draft", body)[0] == 400
        assert ask("GET", "") == (200, []) and not woken


def test_a_save_by_an_agent_is_marked_with_its_name(env):
    """The role comes with the agent keys; here the caller is made by hand."""
    save = next(r for r in word_routes() if (r.method, r.path) == ("PUT", DRAFT_PATH))
    answer = save.handler(Request(env.store, lambda: None, 50.0, {"key": "gaid"}, {}, {},
                                  json.dumps(draft_body(make_spec())).encode(), caller={"role": "agent", "name": "helper"}))
    assert json.loads(answer.body)["data"]["draft"]["agent"] == {"name": "helper", "at": 50.0}
    assert words.get(env.store, "gaid")["draft"]["agent"]["name"] == "helper"


def test_the_routes_and_what_an_agent_may_call():
    assert {(r.method, r.path.removeprefix("/api/v1/words"), r.scope, r.agent, r.log) for r in word_routes()} == {
        ("GET", "", "read", True, ""), ("GET", "/{key}", "read", True, ""),
        ("PUT", "/{key}/draft", "write", True, "word.save"), ("DELETE", "/{key}/draft", "write", False, "word.discard"),
        ("POST", "/{key}/publish", "write", False, "word.publish"),
        ("POST", "/{key}/active", "write", False, "word.switch")}


@pytest.mark.parametrize("connection, mounted", [(object(), True), (None, False)])
def test_only_an_instagram_account_has_the_routes(connection, mounted):
    """cli gives a connection to Instagram accounts alone."""
    paths = {r.path for r in cli._control_routes(connection)}
    assert ("/api/v1/words" in paths) is mounted


def test_a_word_stored_with_a_newline_in_its_key_is_repaired_over_the_routes(env):
    spec = make_spec("job", "job")
    words.add(env.store, spec, now=1)
    env.store.q("UPDATE words SET key = ?, spec = json_set(spec, '$.key', ?)", ("job\n", "job\n"))
    with serving(env) as (ask, _):
        assert ask("GET", "")[1][0]["key"] == "job"
        status, shape = ask("GET", "/job")
        assert (status, shape["key"], shape["spec"]["key"]) == (200, "job", "job")
        assert ask("GET", "/job%0A")[1]["code"] == "invalid_path"       # the transport stays as strict as it was
        status, off = ask("POST", "/job/active", {"active": False})
        assert (status, off["key"], off["active"]) == (200, "job", False)
        status, saved = ask("PUT", "/job/draft", draft_body(shape["spec"], live=shape["revision"]))
        assert status == 200
        status, live = ask("POST", "/job/publish", {"revision": saved["draft"]["revision"]})
        assert (status, live["key"], live["active"]) == (200, "job", False)
    assert [r["key"] for r in env.store.q("SELECT key FROM words")] == ["job"]
