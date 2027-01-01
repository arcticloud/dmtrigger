"""The journal of changes: which routes write it, what a row says and what never gets into it."""
import http.client
import json
import logging
import threading

import pytest
from conftest import USER, dm_env, feed, graph_spec, make_spec
from test_migrations import create_v1_file
from test_roles import mounted, serving

from dmtrigger import audit
from dmtrigger.admin import AdminError, dispatch
from dmtrigger.api import make_server
from dmtrigger.api_contacts import contact_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import forget_older
from dmtrigger.store import Store

LABELS = {"accounts", "flow.save", "flow.publish", "flow.stop", "flow.delete", "flow.import", "word.save", "word.publish", "word.switch",
          "word.discard", "key.create", "key.close", "connection", "broadcast", "sequence", "settings", "contacts"}
# Changing routes that write nothing. A new route is labelled in its module or added here on purpose.
EXEMPT = {
    # the inbox, its replies, notes, assignments and saved answers: everyday work with people
    *(("POST", "/api/v1/inbox/threads" + path) for path in (
        "", "/{thread_id}/messages", "/{thread_id}/pause", "/{thread_id}/resume", "/{thread_id}/notes")),
    ("PATCH", "/api/v1/inbox/threads/{thread_id}"), ("POST", "/api/v1/saved-replies"),
    ("PATCH", "/api/v1/saved-replies/{id}"), ("DELETE", "/api/v1/saved-replies/{id}"),
    # one person: profile, tags, fields, sequences, a manual send, an event about them
    ("PATCH", "/api/v1/contacts/{contact_id}"), ("POST", "/api/v1/contacts/{contact_id}/tags"),
    ("DELETE", "/api/v1/contacts/{contact_id}/tags/{tag_key}"), ("PUT", "/api/v1/contacts/{contact_id}/fields/{field_key}"),
    ("DELETE", "/api/v1/contacts/{contact_id}/fields/{field_key}"),
    ("POST", "/api/v1/contacts/{contact_id}/sequences/{sequence_key}"),
    ("DELETE", "/api/v1/contacts/{contact_id}/sequences/{sequence_key}"), ("POST", "/api/v1/contacts/{contact_id}/send"),
    ("POST", "/api/v1/events"),
    # bookings, moderation of one comment and draws are work with people too
    ("POST", "/api/v1/bookings"), ("POST", "/api/v1/bookings/{booking_id}/confirm"),
    ("POST", "/api/v1/bookings/{booking_id}/cancel"), ("POST", "/api/v1/moderation/comments/{comment_id}"),
    ("POST", "/api/v1/draws"),
    # these change nothing: simulations, dry runs, tests, a template that is only built, a ticket
    ("POST", "/api/v1/flows/simulate"), ("POST", "/api/v1/flows/{flow_id}/simulate"),
    ("POST", "/api/v1/flow-templates/{template_id}"), ("POST", "/api/v1/broadcasts/{broadcast_id}/dry-run"),
    ("POST", "/api/v1/sequences/{sequence_key}/dry-run"), ("POST", "/api/v1/ai/test"),
    ("POST", "/api/v1/event-hooks/{id}/test"), ("POST", "/api/v1/accounts/ticket"),
    # what an MCP tool changes is written by the route it calls
    ("POST", "/api/v1/mcp"),
    # no key makes these calls, so there is nobody to name
    ("POST", "/api/v1/accounts/enter"), ("POST", "/api/v1/accounts/closed"), ("POST", "/api/v1/accounts/face"),
    ("POST", "/api/v1/accounts/key"),
}


def rows(env):
    return [dict(row) for row in env.store.q("SELECT * FROM audit ORDER BY id")]


def written(env):
    return [(row["name"], row["role"], row["action"], row["object"], row["times"]) for row in rows(env)]


def flow(flow_id="flow"):
    return graph_spec({"first": {"type": "end"}}, flow_id=flow_id)


def send_csv(env, data, key):
    server = make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, clock=env.clock, routes=contact_routes())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        connection.request("POST", "/api/v1/contacts/import", data,
                           {"Authorization": f"Bearer {key}", "Content-Type": "text/csv"})
        return connection.getresponse().status
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_every_changing_route_is_labelled_or_exempt(env):
    changing = {(r.method, r.path): r.log for r in mounted(env) if r.method in ("POST", "PUT", "PATCH", "DELETE")}
    assert EXEMPT <= set(changing)
    assert {key for key, label in changing.items() if not label} == EXEMPT
    assert {label for label in changing.values() if label} == LABELS
    assert not [r.path for r in mounted(env) if r.method == "GET" and r.log]


def test_saves_and_publishing_say_who_did_them(env):
    with serving(env) as ask:
        bot = create_token(env.store, "bot", ["draft"], now=1)
        agent = bot["token"]
        status, saved = ask(None, "POST", "/flows", flow(), key=agent)
        assert status == 201, saved
        revision = saved["data"]["revision"]

        def save(name):
            status, body = ask(None, "PUT", "/flows/flow", {**flow(), "name": name}, key=agent,
                               headers={"If-Match": revision})
            assert status == 200, body
            return body["data"]["revision"]

        first = env.clock()
        env.clock.advance(100)
        revision = save("one")
        env.clock.advance(100)
        revision = save("two")
        assert written(env) == [("bot", "agent", "flow.save", "flow", 3)]
        assert (rows(env)[0]["first_at"], rows(env)[0]["at"]) == (first, first + 200)
        assert rows(env)[0]["key_id"] == bot["record"]["id"] and rows(env)[0]["issuer"] is None

        env.clock.advance(601)
        revision = save("three")
        assert ask("admin", "POST", "/flows/flow/publish", headers={"If-Match": revision})[0] == 201
        assert written(env)[1:] == [("bot", "agent", "flow.save", "flow", 1),
                                    ("key of admin", "owner", "flow.publish", "flow", 1)]

        status, answer = ask("admin", "GET", "/audit?limit=2")
        assert status == 200 and answer["data"]["more"] is True
        newest = answer["data"]["items"]
        assert [item["action"] for item in newest] == ["flow.publish", "flow.save"]
        assert set(newest[0]) == {"id", "at", "first_at", "times", "name", "role", "issuer", "action", "object"}
        status, answer = ask("admin", "GET", f"/audit?limit=2&before={newest[-1]['id']}")
        assert [(item["times"], item["action"]) for item in answer["data"]["items"]] == [(3, "flow.save")]
        assert answer["data"]["more"] is False
        assert len(ask("admin", "GET", "/audit")[1]["data"]["items"]) == 3

        for query in ("limit=0", "limit=201", "limit=x", "before=0", "before=-1", "offset=1"):
            status, body = ask("admin", "GET", "/audit?" + query)
            assert (status, body["error"]["code"]) == (422, "invalid_query"), query
        for scope, key in (("write", None), ("operator", None), (None, agent)):
            assert ask(scope, "GET", "/audit", key=key)[0] == 403, scope


def test_the_object_of_a_creation_comes_from_the_answer(env):
    with serving(env) as ask:
        status, body = ask("admin", "POST", "/tokens", {"name": "new", "scopes": ["read"]})
        token_id = body["data"]["record"]["id"]
        assert ask("admin", "DELETE", f"/tokens/{token_id}")[0] == 200
        status, body = ask("write", "POST", "/flows", flow("src"))
        status, document = ask("write", "GET", "/flows/src/export")
        status, body = ask("write", "POST", "/flows/import", document["data"])
        assert status == 201, body
        imported = body["data"]["flow"]["id"]
        spec = make_spec("job", "job")
        assert ask("write", "PUT", "/words/job/draft", {"spec": spec, "revision": None, "live": None})[0] == 200
        assert ask("write", "POST", "/tags", {"key": "vip", "name": "VIP"})[0] == 201
        assert [(row["action"], row["object"]) for row in rows(env)] == [
            ("key.create", str(token_id)), ("key.close", str(token_id)), ("flow.save", "src"), ("flow.import", imported),
            ("word.save", "job"), ("settings", None)]


def test_a_repeated_change_stands_where_its_last_time_puts_it(env):
    db = env.store

    def saved(flow, now):
        audit.record(db, key_id=1, name="Ann", role="owner", issuer=None, action="flow.save", object=flow, now=now)

    for flow, now in (("a", 10), ("b", 20), ("c", 20), ("a", 30)):
        saved(flow, now)
    seen, before = [], None
    for _ in range(3):
        [row], more = audit.entries(db, limit=1, before=before)
        seen.append((row["object"], row["times"], more))
        before = row["id"]
    assert seen == [("a", 2, True), ("c", 1, True), ("b", 1, False)]
    assert audit.entries(db, limit=1, before=before) == ([], False)
    assert [row["object"] for row in audit.entries(db, limit=9, before=99)[0]] == ["a", "c", "b"]      # that row is gone


def test_a_key_is_named_by_its_number():
    assert audit.subject("key.close", {"token_id": "0007"}, b"") == "7"


def test_only_flows_words_and_keys_are_named():
    assert audit.subject("settings", {"tag_key": "vip", "contact_id": "17"}, b'{"data":{"id":"17"}}') is None
    assert audit.subject("settings", {"key": "anna"}, b"") is None
    assert audit.subject("contacts", {"contact_id": "17"}, b'{"data":{"id":"17"}}') is None
    assert audit.subject("flow.save", {}, b'{"data":{"id":"' + b"a" * 200 + b'"}}') == "a" * 100
    for body in (b"", b"no", b"[]", b'{"data":null}', b'{"data":{"id":["x"]}}', b'{"data":{}}', b"[" * 100_000):
        assert audit.subject("flow.save", {}, body) is None, body[:20]


def test_a_refused_call_leaves_nothing(env):
    with serving(env) as ask:
        assert ask("write", "POST", "/flows", flow())[0] == 201
        env.clock.advance(1000)
        for scope, method, path, payload, status in (
                ("write", "POST", "/flows", flow(), 409), ("write", "PUT", "/flows/flow", {"id": "other"}, 422),
                ("read", "DELETE", "/flows/flow", None, 403), (None, "DELETE", "/flows/flow", None, 401),
                ("write", "POST", "/flows/none/publish", None, 404)):
            assert ask(scope, method, path, payload)[0] == status, (method, path)
        assert written(env) == [("key of write", "editor", "flow.save", "flow", 1)]


def test_a_journal_that_fails_does_not_change_the_answer(env, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("SECRETPATH")

    monkeypatch.setattr(audit, "record", broken)
    with caplog.at_level(logging.WARNING), serving(env) as ask:
        assert ask("write", "POST", "/tags", {"key": "vip", "name": "VIP"}) == (
            201, {"ok": True, "data": {"key": "vip", "name": "VIP"}})
    assert dispatch(env.store, {"cmd": "token.revoke", "token_id": 99}, now=1.0) == {"deleted": False}
    assert "RuntimeError" in caplog.text and "SECRETPATH" not in caplog.text
    assert rows(env) == []


def test_nothing_about_a_person_gets_in(env):
    feed(env, dm_env("MARKERTEXT", ts=int(env.clock() * 1000)))
    env.drain()
    csv = (b'id,username,first_name,email,optin,tags,fields\n'
           b'778899,MARKERUSER,MARKERNAME,marker@example.com,,"[""markertag""]",{}\n')
    with serving(env) as ask:
        assert ask("write", "POST", "/tags", {"key": "markertag", "name": "MARKERTAG"})[0] == 201
        key = create_token(env.store, "importer", ["write"], now=1)["token"]
        status, body = ask(None, "POST", "/contacts", {"id": "665544", "username": "MARKERHANDLE"}, key=key)
        assert status == 201, body
        assert send_csv(env, csv, key) == 200                             # ask() sends JSON only
        thread = ask("read", "GET", "/inbox/threads")[1]["data"][0]["id"]
        assert ask("operator", "POST", f"/inbox/threads/{thread}/messages", {"text": "MARKERREPLY"},
                   headers={"Idempotency-Key": "one"})[0] == 202
        assert ask("operator", "POST", f"/inbox/threads/{thread}/notes", {"body": "MARKERNOTE"})[0] == 201
        assert ask("operator", "POST", f"/contacts/{USER}/tags", {"tag": "markertag"})[0] == 200
        assert ask("write", "DELETE", "/contacts/778899?erase=true")[0] == 200
    assert {(row["action"], row["object"]) for row in rows(env)} == {("settings", None), ("contacts", None)}
    dump = json.dumps(rows(env)).lower()
    assert not [mark for mark in ("marker", "665544", "778899", USER) if mark in dump]


def test_the_admin_socket_writes_as_the_server(env):
    db = env.store
    dispatch(db, {"cmd": "status"}, now=10.0)
    added = dispatch(db, {"cmd": "word.add", "spec": make_spec()}, now=10.0)
    assert set(added) == {"word_id", "key", "aliases", "replaced"}
    assert dispatch(db, {"cmd": "word.set_active", "key": "gaid", "active": False}, now=11.0) == {"key": "gaid",
                                                                                              "active": False}
    dispatch(db, {"cmd": "flow.save", "spec": flow(), "replace": False}, now=12.0)
    dispatch(db, {"cmd": "flow.publish", "id": "flow"}, now=13.0)
    token_id = dispatch(db, {"cmd": "token.create", "name": "n", "scopes": ["read"]}, now=14.0)["record"]["id"]
    assert dispatch(db, {"cmd": "token.revoke", "token_id": "00" + str(token_id)}, now=15.0) == {"deleted": True}
    dispatch(db, {"cmd": "token.list"}, now=16.0)
    with pytest.raises(AdminError):
        dispatch(db, {"cmd": "word.set_active", "key": "none", "active": True}, now=17.0)
    assert [(row["name"], row["role"], row["key_id"], row["action"], row["object"]) for row in rows(env)] == [
        ("server", "server", None, action, object) for action, object in (
            ("word.publish", "gaid"), ("word.switch", "gaid"), ("flow.save", "flow"), ("flow.publish", "flow"),
            ("key.create", str(token_id)), ("key.close", str(token_id)))]
    dispatch(db, {"cmd": "word.set_active", "key": "gaid", "active": True}, now=20.0)
    assert [row["times"] for row in rows(env) if row["action"] == "word.switch"] == [2]


def test_the_retention_takes_old_rows_and_one_person_takes_none(env):
    for at in (100.0, 2000.0):
        audit.record(env.store, key_id=1, name="n", role="owner", issuer=None, action="settings", object=None, now=at)
    forget_older(env.store, 1000.0, igsid=USER)
    assert len(rows(env)) == 2
    forget_older(env.store, 1000.0)
    assert [row["at"] for row in rows(env)] == [2000.0]


def test_an_old_database_gets_the_table(tmp_path):
    path = tmp_path / "old.db"
    create_v1_file(path)
    store = Store(path)
    try:
        audit.record(store, key_id=None, name="server", role="server", issuer=None, action="flow.save", object="a", now=1.0)
        assert audit.entries(store, limit=10)[0][0]["object"] == "a"
    finally:
        store.close()
