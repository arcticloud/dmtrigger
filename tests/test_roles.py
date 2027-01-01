"""Roles of one account: what a key for answering people opens, and what it leaves closed."""
import contextlib
import http.client
import json
import re
import threading
from types import SimpleNamespace

import pytest
import test_moderation as spam
from conftest import USER, dm_env, feed, graph_spec, publish

from dmtrigger import cli, contacts, moderation, sequences
from dmtrigger.api import make_server
from dmtrigger.api_faces import Faces
from dmtrigger.api_accounts import account_routes
from dmtrigger.api_channel import channel_routes
from dmtrigger.api_events import _hidden_type
from dmtrigger.api_tokens import SCOPES, authenticate, create_token, identify, revoke_token
from dmtrigger.contact_attributes import save_field, save_tag
from dmtrigger.flow_share import without_requests
from dmtrigger.payments import Payments

PERSON = "/contacts/" + USER

# Everything a person who only answers people may change. A route is added here on purpose or not at all.
OPERATOR = {
    ("GET", "/api/v1/payments/recent"),                            # changes nothing, but names people and sums
    ("PATCH", "/api/v1/contacts/{contact_id}"),
    ("POST", "/api/v1/contacts/{contact_id}/tags"),
    ("DELETE", "/api/v1/contacts/{contact_id}/tags/{tag_key}"),
    ("PUT", "/api/v1/contacts/{contact_id}/fields/{field_key}"),
    ("DELETE", "/api/v1/contacts/{contact_id}/fields/{field_key}"),
    ("POST", "/api/v1/contacts/{contact_id}/sequences/{sequence_key}"),
    ("DELETE", "/api/v1/contacts/{contact_id}/sequences/{sequence_key}"),
    ("POST", "/api/v1/inbox/threads"),
    ("PATCH", "/api/v1/inbox/threads/{thread_id}"),
    ("POST", "/api/v1/inbox/threads/{thread_id}/messages"),
    ("POST", "/api/v1/inbox/threads/{thread_id}/pause"),
    ("POST", "/api/v1/inbox/threads/{thread_id}/resume"),
    ("POST", "/api/v1/inbox/threads/{thread_id}/notes"),
    ("POST", "/api/v1/moderation/comments/{comment_id}"),
    ("POST", "/api/v1/saved-replies"),
    ("PATCH", "/api/v1/saved-replies/{id}"),
    ("DELETE", "/api/v1/saved-replies/{id}"),
    ("POST", "/api/v1/bookings"),
    ("POST", "/api/v1/bookings/{booking_id}/confirm"),
    ("POST", "/api/v1/bookings/{booking_id}/cancel"),
}
# These answer a question and store nothing, so a key that only looks may ask.
ASKS = {
    ("POST", "/api/v1/broadcasts/{broadcast_id}/dry-run"),
    ("POST", "/api/v1/flows/{flow_id}/simulate"),
    ("POST", "/api/v1/flows/simulate"),
    ("POST", "/api/v1/flow-templates/{template_id}"),
    ("POST", "/api/v1/sequences/{sequence_key}/dry-run"),
    ("POST", "/api/v1/accounts/ticket"),
    ("POST", "/api/v1/mcp"),                                     # its tools go through the other routes
}
# Everything the key of an AI agent may call. A route is added here on purpose or not at all.
AGENT_ROUTES = {
    *(("GET", "/api/v1" + path) for path in (
        "/me", "/accounts", "/channel", "/flows", "/flows/{flow_id}", "/flows/{flow_id}/versions",
        "/flows/{flow_id}/stats", "/flows/{flow_id}/review", "/flows/{flow_id}/check", "/flow-templates", "/tags", "/fields",
        "/words", "/words/{key}")),
    *(("POST", "/api/v1" + path) for path in (
        "/flow-templates/{template_id}", "/flows/simulate", "/flows/{flow_id}/simulate", "/accounts/ticket", "/flows",
        "/tags", "/fields", "/mcp")),
    ("PUT", "/api/v1/flows/{flow_id}"), ("PUT", "/api/v1/words/{key}/draft"),
    # the same routes under the two reserved ids, for flows an earlier version made (api_flows.reserved_id_routes)
    *((method, "/api/v1/flows/" + flow_id) for method in ("GET", "PUT") for flow_id in ("import", "simulate")),
}
ADMIN = {
    ("POST", "/api/v1/accounts/wanted"), ("POST", "/api/v1/accounts/wanted/cancel"),
    ("GET", "/api/v1/tokens"), ("POST", "/api/v1/tokens"), ("DELETE", "/api/v1/tokens/{token_id}"),
    ("POST", "/api/v1/connection/start"), ("POST", "/api/v1/connection/refresh"), ("DELETE", "/api/v1/connection"),
    ("POST", "/api/v1/event-hooks"), ("PATCH", "/api/v1/event-hooks/{id}"), ("DELETE", "/api/v1/event-hooks/{id}"),
    ("POST", "/api/v1/event-hooks/{id}/rotate-secret"), ("GET", "/api/v1/audit"),
}


def mounted(env):
    graph, shop = env.engine.graph, Payments(env.store, {}, "", lambda: None)
    return cli._control_routes(object(), object(), channel_routes(env.acc, graph, connection=False),
                               payments=shop, accounts=account_routes(lambda: env.acc, graph, ""),
                               control=("127.0.0.1", 9), faces=Faces(graph, env.store))


@contextlib.contextmanager
def serving(env):
    server = make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, clock=env.clock, routes=mounted(env))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    keys = {scope: create_token(env.store, "key of " + scope, [scope], now=1)["token"] for scope in SCOPES}

    def ask(scope, method, path, payload=None, *, key=None, headers=()):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            token = key or keys.get(scope)
            target = path if path == "/metrics" else "/api/v1" + path          # one route is mounted outside the API
            connection.request(method, target, None if payload is None else json.dumps(payload).encode(), {
                **({"Authorization": f"Bearer {token}"} if token else {}), "Content-Type": "application/json",
                **dict(headers)})
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    try:
        yield ask
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.fixture
def account(env):
    """One person who has just written, a tag, a field, a sequence and a comment that looks like spam."""
    feed(env, dm_env("hello", ts=int(env.clock() * 1000)))
    env.drain()
    contacts.update_contact(env.store, USER, {"first_name": "Ann"}, now=env.clock())
    save_tag(env.store, "vip", "VIP", create=True)
    save_field(env.store, "city", "City", "text", None, create=True)
    sequences.save_sequence(env.store, {"key": "lessons", "name": "Lessons", "active": True, "steps": [
        {"delay_s": 3600, "message": {"text": "Lesson"}}]}, create=True)
    moderation.save(env.store, {"mode": "dry", "words": ["казино"], "links": False}, now=env.clock())
    spam.comment(env, "казино тут", cid="s1", user="1001")
    return env


def test_every_mounted_route_has_the_expected_scope(env):
    scopes = {}
    for route in mounted(env):
        assert (route.method, route.path) not in scopes
        scopes[route.method, route.path] = route.scope
    assert {key for key, scope in scopes.items() if scope == "operator"} == OPERATOR
    assert {key for key, scope in scopes.items() if scope == "admin"} == ADMIN
    assert {key for key, scope in scopes.items() if scope == "read" and key[0] != "GET"} == ASKS
    assert {key for key, scope in scopes.items() if scope == "none"} == {
        ("GET", "/api/v1/accounts/door"), ("POST", "/api/v1/accounts/enter"), ("POST", "/api/v1/accounts/closed"), ("POST", "/api/v1/accounts/face"),
        ("POST", "/api/v1/accounts/key")}
    assert set(scopes.values()) == {*SCOPES, "none"}


def test_the_routes_open_to_agents_are_the_expected_ones(env):
    assert {(route.method, route.path) for route in mounted(env) if route.agent} == AGENT_ROUTES


def test_an_agent_key_opens_its_routes_and_nothing_else(account):
    publish(account, graph_spec({"first": {"type": "end"}}))
    key = create_token(account.store, "bot", ["draft"], now=1, shared=True)["token"]
    values = {"flow_id": "flow", "contact_id": USER}
    with serving(account) as ask:
        for route in mounted(account):
            if route.scope == "none":                                  # these read no key at all
                continue
            path = re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], "1"), route.path.removeprefix("/api/v1"))
            status, body = ask(None, route.method, path, key=key)
            if (route.method, route.path) in AGENT_ROUTES:
                assert status not in (401, 403), (route.method, path, body)
            else:
                assert (status, body["error"]["code"]) == (403, "forbidden"), (route.method, path, body)


def test_an_agent_sees_no_addresses_and_keys_of_requests(account):
    save_field(account.store, "answer_field", "Answer", "text", None, create=True)
    publish(account, asking_flow())
    key = create_token(account.store, "bot", ["draft"], now=1)["token"]
    with serving(account) as ask:
        for path in ("/flows", "/flows/flow", "/flows/flow/versions"):
            status, body = ask(None, "GET", path, key=key)
            assert status == 200 and not [secret for secret in KEYS if secret in json.dumps(body)], path


def test_payments_are_hidden_from_agents_as_from_viewers():
    for role, hidden in (("agent", True), ("viewer", True), ("operator", False), ("owner", False)):
        assert bool(_hidden_type(SimpleNamespace(caller={"role": role}))) is hidden, role


def test_operator_answers_people_and_a_viewer_does_not(account):
    with serving(account) as ask:
        thread = ask("read", "GET", "/inbox/threads")[1]["data"][0]["id"]
        chat = f"/inbox/threads/{thread}"
        once = {"Idempotency-Key": "answer-1"}
        steps = [
            ("POST", chat + "/messages", {"text": "Hi, Ann"}, once, 202),
            ("POST", chat + "/notes", {"body": "Called"}, {}, 201),
            ("POST", chat + "/pause", {}, {}, 200),
            ("POST", chat + "/resume", None, {}, 200),
            ("PATCH", chat, {"status": "closed"}, {}, 200),
            ("PATCH", PERSON, {"first_name": "Anna"}, {}, 200),
            ("POST", PERSON + "/tags", {"tag": "vip"}, {}, 200),
            ("DELETE", PERSON + "/tags/vip", None, {}, 200),
            ("PUT", PERSON + "/fields/city", {"value": "Riga"}, {}, 200),
            ("DELETE", PERSON + "/fields/city", None, {}, 200),
            ("POST", PERSON + "/sequences/lessons", None, {}, 200),
            ("DELETE", PERSON + "/sequences/lessons", None, {}, 200),
            ("POST", "/moderation/comments/s1", {"action": "ignore"}, {}, 200),
            ("POST", "/saved-replies", {"title": "Price", "body": "It is free"}, {}, 201),
            ("PATCH", "/saved-replies/1", {"title": "Price", "body": "Still free"}, {}, 200),
            ("DELETE", "/saved-replies/1", None, {}, 200),
        ]
        for method, path, payload, headers, expected in steps:
            assert ask("read", method, path, payload, headers=headers)[0] == 403, (method, path)
            status, body = ask("operator", method, path, payload, headers=headers)
            assert status == expected, (method, path, body)
        # The thread of a known person exists already: the key was let in, the request itself is a conflict.
        assert ask("read", "POST", "/inbox/threads", {"contact_id": USER})[0] == 403
        assert ask("operator", "POST", "/inbox/threads", {"contact_id": USER})[0] == 409
        account.drain()
        assert account.meta.posts()[-1][1]["message"] == {"text": "Hi, Ann"}


def test_operator_changes_nothing_bigger(account):
    publish(account, graph_spec({"first": {"type": "end"}}))
    with serving(account) as ask:
        for method, path, payload in [
            ("POST", "/flows/flow/publish", None), ("POST", "/flows", {}), ("DELETE", "/flows/flow", None),
            ("POST", PERSON + "/send", {"flow_id": "flow"}), ("POST", PERSON + "/send", {"text": "Hi"}),
            ("POST", "/broadcasts", {}), ("POST", "/broadcasts/1/schedule", {}), ("POST", "/draws", {}),
            ("POST", "/sequences", {}), ("DELETE", "/sequences/lessons", None),
            ("DELETE", PERSON, None), ("DELETE", PERSON + "?erase=true", None), ("POST", "/contacts", {"id": "7"}),
            ("POST", "/contacts/import", None), ("POST", "/tags", {"key": "x", "name": "X"}),
            ("DELETE", "/tags/vip", None), ("POST", "/fields", {}), ("POST", "/segments", {}),
            ("PUT", "/moderation", {}), ("PUT", "/hours", {}), ("PUT", "/messaging-profile", {}),
            ("GET", "/tokens", None), ("POST", "/tokens", {"name": "x", "scopes": ["admin"]}),
            ("DELETE", "/tokens/1", None), ("DELETE", "/connection", None), ("POST", "/connection/start", {}),
        ]:
            status, body = ask("operator", method, path, payload)
            assert (status, body.get("error", {}).get("code")) == (403, "forbidden"), (method, path)
        assert contacts.get_contact(account.store, USER)["first_name"] == "Ann"
        assert ask("operator", "GET", "/flows/flow")[0] == 200


def test_me_names_the_key_and_its_role(env):
    with serving(env) as ask:
        for scope, role in {"read": "viewer", "operator": "operator", "write": "editor", "admin": "owner"}.items():
            assert ask(scope, "GET", "/me") == (200, {"ok": True, "data": {"name": "key of " + scope, "role": role}})
        both = create_token(env.store, "both", ["read", "write"], now=1)["token"]
        assert ask(None, "GET", "/me", key=both)[1]["data"] == {"name": "both", "role": "editor"}
        assert ask("read", "GET", "/me?x=1")[0] == 422

        closed = create_token(env.store, "closed", ["admin"], now=1)
        revoke_token(env.store, closed["record"]["id"], now=2)
        answers = [ask(None, "GET", "/me", key=key) for key in (closed["token"], "unknown", None)]
        assert answers[0][0] == 401 and answers.count(answers[0]) == 3


def test_a_program_that_does_not_know_a_scope_gives_the_key_nothing(env):
    """This is what an older version does with a key for answering people."""
    token = create_token(env.store, "later", ["read"], now=1)["token"]
    for stored in ('["supervisor"]', '["read","supervisor"]'):
        with env.store.tx() as c:
            c.execute("UPDATE api_tokens SET scopes=?", (stored,))
        assert identify(env.store, "Bearer " + token, "read", now=2) is None
        with serving(env) as ask:
            assert ask(None, "GET", "/me", key=token)[0] == 401


def test_scopes_imply_the_ones_below(env):
    for at, granted in enumerate(SCOPES):
        token = "Bearer " + create_token(env.store, granted, [granted], now=1)["token"]
        assert [authenticate(env.store, token, needed, now=2) for needed in SCOPES] == [n <= at for n in range(4)]


def test_cli_offers_the_scope(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(cli.admin, "call", lambda path, req, *a, **kw: asked.append(req) or {"ok": True})
    cli.main(["--socket", "x.sock", "token", "create", "Ann", "--scope", "operator"])
    assert asked == [{"cmd": "token.create", "name": "Ann", "scopes": ["operator"]}]
    cli.main(["--socket", "x.sock", "token", "create", "bot", "--scope", "draft"])
    assert asked[-1] == {"cmd": "token.create", "name": "bot", "scopes": ["draft"]}


KEYS = ("PATHKEY", "QUERYKEY", "BODYKEY", "VARKEY", "OLDKEY", "answer_field", "USERINFO")


def asking_flow(url="https://crm.example.com:8443/in/PATHKEY?key=QUERYKEY"):
    spec = graph_spec({
        "first": {"type": "action", "next": "text", "actions": [
            {"type": "http_request", "url": url, "method": "POST", "body": {"key": "{{flow.key}}", "b": "BODYKEY"},
             "response_map": {"answer_field": ["a"]}},
            {"type": "add_tag", "tag": "vip"}]},
        "text": {"type": "message", "blocks": [{"type": "text", "text": "Hi {{flow.city}}"}],
                 "next": "end"}})
    return {**spec, "variables": {"key": "VARKEY", "city": "Riga", "left": "OLDKEY"}}


def test_the_addresses_and_keys_of_requests_are_only_for_those_who_change_flows(account):
    env, spec = account, asking_flow()
    save_field(env.store, "answer_field", "Answer", "text", None, create=True)
    publish(env, spec)
    with serving(env) as ask:
        for scope in ("read", "operator"):
            for path in ("/flows", "/flows/flow", "/flows/flow/versions"):
                status, body = ask(scope, "GET", path)
                assert status == 200 and not [key for key in KEYS if key in json.dumps(body)], path
                found = body["data"] if path == "/flows/flow" else body["data"][0]
                seen = found.get("draft") or found["spec"]
                assert seen["nodes"]["first"]["actions"] == [
                    {"type": "http_request", "url": "https://crm.example.com:8443", "method": "POST"},
                    {"type": "add_tag", "tag": "vip"}]
                assert seen["variables"] == {"city": "Riga"} and seen["nodes"]["text"] == spec["nodes"]["text"]
            assert ask(scope, "POST", "/flows/flow/simulate", {})[0] == 200
        for scope in ("write", "admin"):
            assert ask(scope, "GET", "/flows/flow")[1]["data"]["draft"] == spec
            assert ask(scope, "GET", "/flows/flow/versions")[1]["data"][0]["spec"] == spec
            assert ask(scope, "GET", "/flows")[1]["data"][0]["draft"] == spec


@pytest.mark.parametrize("url, shown", [
    ("https://USERINFO:x@crm.example.com/PATHKEY", "https://crm.example.com"), ("https://[::1", ""), ("PATHKEY", ""),
    ("https://{{flow.key}}.example.com/", ""), ("https://PATHKEY QUERYKEY/", ""), ("https://a.example:PATHKEY/", ""),
    ("", ""), (None, ""), (["PATHKEY"], "")])
def test_an_address_that_cannot_be_read_is_not_shown(url, shown):
    spec = asking_flow(url)
    seen = without_requests(spec)
    assert seen["nodes"]["first"]["actions"][0]["url"] == shown
    assert not [key for key in KEYS if key in json.dumps(seen)] and spec == asking_flow(url)
    # An older release may have stored something else entirely.
    assert without_requests({"nodes": [{"x": {"type": "http_request", "url": url, "save_to": 5}}], "variables": [url]}) == {
        "nodes": [{"x": {"type": "http_request", "url": shown}}], "variables": {}}
