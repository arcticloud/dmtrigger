"""One key, several accounts: real panels over HTTP, linked like the accounts of one owner."""
import dataclasses
import http.client
import io
import json
import threading
import urllib.error
from types import SimpleNamespace

import pytest
from conftest import Clock, graph_spec, make_spec

from dmtrigger import contact_attributes, flow_defs, flow_library, flow_review, mcp, words
from dmtrigger.api import make_server
from dmtrigger.api_accounts import account_routes, known_panels
from dmtrigger.api_flows import CHECK_PATH, REVIEW_PATH, flow_routes
from dmtrigger.api_registries import registry_routes
from dmtrigger.api_token_routes import token_routes
from dmtrigger.api_tokens import SESSION_S, create_token, revoke_token
from dmtrigger.api_words import word_routes
from dmtrigger.config import Account, PanelAccount
from dmtrigger.flow_share import for_agent
from dmtrigger.store import Store

SECRET = "5b" * 32
LINK = {"link": "https://shop.test/a"}


class Panel:
    def __init__(self, folder, name, clock, *, old=False):
        self.name, self.clock = name, clock
        self.store = Store(folder / f"{name}.db", clock=clock)
        self.acc = Account(name=name, username=name + ".store", ig_user_id="1", app_id="1")
        graph = SimpleNamespace(name="instagram", title="Instagram")
        flows, words = flow_routes(), word_routes()
        if old:                                 # a release without review, check and code words
            flows, words = [route for route in flows if route.path not in (REVIEW_PATH, CHECK_PATH)], ()
        self.server = make_server("127.0.0.1", 0, store=self.store, wake=lambda: None, clock=clock, routes=(
            *account_routes(lambda: self.acc, graph, SECRET), *token_routes(panels=known_panels(lambda: self.acc)),
            *flows, *registry_routes(), *words))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.up = True

    def key(self, scope="draft", **how):
        return create_token(self.store, "bot", [scope], now=self.clock(), **{"shared": True, **how})["token"]

    def count(self, table):
        return self.store.q1(f"SELECT COUNT(*) FROM {table}")[0]

    def stop(self):
        if self.up:
            self.up = False
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)


@pytest.fixture
def panels(tmp_path):
    clock, made = Clock(), []

    def panel(name, **how):
        made.append(Panel(tmp_path, name, clock, **how))
        return made[-1]

    def link(*linked, names=None):
        listed = tuple(PanelAccount(name, each.url) for name, each in zip(names or [p.name for p in linked], linked))
        for each in linked:
            each.acc = dataclasses.replace(each.acc, panel_url=each.url, panel_accounts=listed)
        return linked

    yield SimpleNamespace(clock=clock, make=panel, link=link)
    for each in made:
        each.stop()
        each.store.close()


@pytest.fixture
def two(panels):
    return panels.link(panels.make("shop"), panels.make("second"))


class Agent:
    """The MCP server as an agent talks to it, with every request it sends and every text it gets back."""

    def __init__(self, panel, key, *, api=None):
        self.sent, self.heard = [], []
        seen = self.sent

        class Spy(api or mcp.Api):
            def _send(self, method, path, body, headers):
                seen.append((self.base, method, path, headers.get("Authorization", "")))
                return super()._send(method, path, body, headers)

        self.tools = mcp.Tools(Spy(panel.url, key), make=Spy)

    def rpc(self, method, **params):
        answer = mcp.handle(self.tools, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        self.heard.append(json.dumps(answer))
        return answer

    def call(self, tool, **arguments):
        answer = self.rpc("tools/call", name=tool, arguments=arguments)["result"]
        text = answer["content"][0]["text"]
        return text if answer["isError"] else json.loads(text)

    def names(self):
        return {tool["name"] for tool in self.rpc("tools/list")["result"]["tools"]}

    def paths(self, part=""):
        return [(base, method, path) for base, method, path, _ in self.sent if part in path]

    def writes(self):
        return [item for item in self.paths() if item[1] != "GET"]


def _id(panel):
    return panel.url.split("://")[1]


def test_one_key_two_accounts_the_draft_lands_in_the_named_one(two):
    shop, second = two
    key = shop.key()
    agent = Agent(shop, key)
    assert agent.call("list_accounts") == [
        {"id": _id(shop), "name": "shop", "url": shop.url, "channel": "instagram", "current": True},
        {"id": _id(second), "name": "second", "url": second.url, "current": False}]
    made = agent.call("create_flow", template="guide", params=LINK, account=_id(second))
    assert made["account"] == _id(second)
    result = made["result"]
    assert result["review_at"] == f"{second.url}/#/flows/guide" and len(result["revision"]) == 32
    assert "live" not in result["status"] and result["check"] == []
    assert second.store.q1("SELECT agent_name FROM flow_defs WHERE id='guide'")[0] == "bot"
    assert shop.count("flow_defs") == shop.count("tags") == 0 and second.count("tags") > 0
    # a display name leads to the same place, and the sign-in there is used again
    got = agent.call("get_flow", id="guide", account="  SECOND ")
    assert (got["account"], got["result"]["revision"]) == (_id(second), result["revision"])
    walk = agent.call("simulate_flow", id="guide", account="second")["result"]
    assert walk["conversation"] and (second.url, "POST", "/api/v1/flows/guide/simulate") in agent.paths()
    assert len(agent.paths("/accounts/ticket")) == 1
    # the key of the home panel never leaves it
    assert {base for base, _, _, header in agent.sent if header == f"Bearer {key}"} == {shop.url}
    assert [header for _, _, path, header in agent.sent if path.endswith("/enter")] == [""]


def test_the_account_is_settled_before_anything_is_written(panels):
    one, other = panels.link(panels.make("one"), panels.make("other"), names=["Twin", "TWIN"])
    agent = Agent(one, one.key())
    for arguments in ({}, {"account": "twin"}, {"account": "nobody"}, {"account": ""}, {"account": other.url}):
        text = agent.call("create_flow", template="guide", **arguments)
        assert _id(one) in text and _id(other) in text, arguments
    assert "pass account" in agent.call("list_flows")
    assert not agent.writes() and one.count("flow_defs") == other.count("flow_defs") == 0
    assert agent.call("list_flows", account=_id(other))["result"] == []

    agent = Agent(one, one.key("write"))      # an agent has no publish_flow to try
    spec, flow = make_spec(), flow_library.build("guide", params=LINK)["spec"]
    assert "needs revision" in agent.call("save_flow", spec=flow, replace=True, account=_id(other))
    assert not agent.sent
    for tool, arguments in (("create_flow", {"template": "guide", "replace": True}),
                            ("save_flow", {"spec": {}, "replace": True, "revision": "*"}),
                            ("publish_flow", {"id": "x", "revision": "*"}),
                            ("get_word", {"key": "../tokens"}),
                            ("save_word", {"spec": {**spec, "key": "a/../b"}, "revision": None, "live": None}),
                            ("save_word", {"spec": spec, "revision": "*", "live": None}),
                            ("save_word", {"spec": spec, "live": None})):
        assert isinstance(agent.call(tool, account=_id(other), **arguments), str), (tool, arguments)
    assert not agent.writes()


def test_one_account_needs_no_name(panels, two):
    alone = panels.make("alone")
    made = Agent(alone, alone.key()).call("create_flow", template="guide")
    assert (made["account"], made["result"]["review_at"]) == ("local", None)
    # a key that is not shared has one account, whatever the panel lists
    shop, _ = two
    own = Agent(shop, shop.key(shared=False))
    assert [item["id"] for item in own.call("list_accounts")] == [_id(shop)]
    assert own.call("list_flows")["account"] == _id(shop)


def test_an_expired_session_gets_one_new_ticket(panels, two):
    shop, second = two
    answered = []

    class Heard(mcp.Api):
        def _send(self, method, path, body, headers):
            status = 200
            try:
                return super()._send(method, path, body, headers)
            except mcp.ApiError as exc:
                status = exc.status
                raise
            finally:
                answered.append((self.base, path, status))

    agent = Agent(shop, shop.key(), api=Heard)
    assert agent.call("list_flows", account="second")["result"] == []
    old = agent.sent[-1][3]
    panels.clock.t += SESSION_S + 1
    agent.sent.clear()
    answered.clear()
    assert agent.call("list_flows", account="second")["result"] == []
    listed = "/api/v1/flows?limit=200&offset=0"
    assert answered == [(shop.url, "/api/v1/accounts", 200), (second.url, listed, 401),
                        (shop.url, "/api/v1/accounts/ticket", 200), (second.url, "/api/v1/accounts/enter", 200),
                        (second.url, listed, 200)]
    assert agent.sent[1][3] == old != agent.sent[-1][3]


def test_a_session_that_is_refused_again_is_given_up(two):
    shop, second = two

    class Dead(mcp.Api):
        def enter(self, ticket):
            token = super().enter(ticket)
            second.store.q("UPDATE api_tokens SET revoked_at=0 WHERE issuer IS NOT NULL")
            return token

    agent = Agent(shop, shop.key(), api=Dead)
    assert "unauthorized" in agent.call("list_flows", account="second")
    assert len(agent.paths("/accounts/ticket")) == 2 and len(agent.paths("/api/v1/flows?")) == 2


def test_a_closed_key_opens_nothing(panels, two):
    shop, second = two
    agent = Agent(shop, shop.key())
    agent.call("list_flows", account="second")
    revoke_token(shop.store, shop.store.q1("SELECT id FROM api_tokens")[0], now=panels.clock())
    agent.sent.clear()
    for tool in ("list_accounts", "list_flows"):
        assert "unauthorized" in agent.call(tool, **({} if tool == "list_accounts" else {"account": "second"}))
    assert {base for base, *_ in agent.sent} == {shop.url}


def test_a_key_limited_to_one_other_account(panels):
    shop, second, third = panels.link(panels.make("shop"), panels.make("second"), panels.make("third"))
    agent = Agent(shop, shop.key(accounts=[shop.url, second.url]))
    assert [item["name"] for item in agent.call("list_accounts")] == ["shop", "second"]
    assert "No single account" in agent.call("create_flow", template="guide", account=_id(third))
    assert "No single account" in agent.call("create_flow", template="guide", account="third")
    assert agent.call("create_flow", template="guide", account="second")["account"] == _id(second)
    assert third.url not in {base for base, *_ in agent.sent} and third.count("flow_defs") == 0


@pytest.mark.parametrize("tool", sorted(mcp._NOT_FOR_AGENTS))
def test_an_agent_has_no_such_tool(two, tool):
    shop, _ = two
    agent = Agent(shop, shop.key())
    refused = agent.rpc("tools/call", name=tool, arguments={"id": "guide", "account": "second"})
    assert refused == agent.rpc("tools/call", name="nope", arguments={})
    assert refused["error"]["code"] == -32602
    assert agent.names() == set(mcp._SCHEMAS) - {"publish_flow", "delete_flow", "publish_word", "switch_word", "status"}
    assert agent.paths() == [(shop.url, "GET", "/api/v1/me")]          # asked once, and nothing else was sent
    assert "Never ask for another key" in agent.rpc("initialize")["result"]["instructions"]


def test_people_get_every_tool_and_an_unknown_role_does_not(two):
    shop, _ = two
    editor = Agent(shop, shop.key("write"))
    assert editor.names() == set(mcp._SCHEMAS)
    assert "publish_flow" in editor.rpc("initialize")["result"]["instructions"]

    def silent(method, path, *rest):
        raise mcp.ApiError(404, "not_found", "Not found")

    silent.token = "t"
    assert mcp.Tools(silent).hidden() == {"publish_flow", "delete_flow", "publish_word", "switch_word", "status"}


def test_an_unreachable_server_hides_and_runs_nothing_and_is_asked_again():
    answers = [mcp.Unreachable("dmtrigger does not answer"), {"role": "owner"}]

    def api(method, path, *rest):
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    api.token = "t"
    tools = mcp.Tools(api)
    refused = mcp.handle(tools, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "delete_flow", "arguments": {"id": "a"}}})
    assert refused["result"]["isError"] and len(answers) == 1
    assert tools.hidden() == frozenset() and not answers


def test_publish_takes_only_the_seen_revision(two):
    shop, second = two
    agent = Agent(shop, shop.key("write"))
    seen = agent.call("create_flow", template="guide", params=LINK, account="second")["result"]["revision"]
    spec = agent.call("get_flow", id="guide", account="second")["result"]["draft"]
    spec["name"] = "Changed"
    now = agent.call("save_flow", spec=spec, replace=True, revision=seen, account="second")["result"]["revision"]
    assert now != seen
    assert "conflict" in agent.call("save_flow", spec={**spec, "name": "Again"}, replace=True, revision=seen,
                                    account="second")
    agent.sent.clear()
    assert "changed since" in agent.call("publish_flow", id="guide", revision=seen, account="second")
    assert not agent.paths("/publish")
    live = agent.call("publish_flow", id="guide", revision=now, account="second")
    assert (live["account"], live["result"]["status"]) == (_id(second), "live")
    assert shop.count("flow_versions") == 0 and second.count("flow_versions") == 1


def test_publish_sends_the_revision_the_server_compares(two):
    shop, second = two

    class Moved(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            if path.endswith("/publish"):           # somebody saved between the review and the publish
                second.store.q("UPDATE flow_defs SET draft = draft || ' '")
            return super().__call__(method, path, body, headers)

    agent = Agent(shop, shop.key("write"), api=Moved)
    seen = agent.call("create_flow", template="guide", params=LINK, account="second")["result"]["revision"]
    assert "conflict" in agent.call("publish_flow", id="guide", revision=seen, account="second")
    assert second.count("flow_versions") == 0


def test_an_older_server(panels):
    old = panels.make("old", old=True)
    panels.link(old)
    agent = Agent(old, old.key("write"))
    made = agent.call("create_flow", template="guide")["result"]
    assert [item["level"] for item in made["check"]] == ["error"]           # found the old way
    assert agent.call("check_flow", id="guide")["result"] == made["check"]
    text = agent.call("publish_flow", id="guide", revision=made["revision"])
    assert "Not published" in text and f"{old.url}/#/flows/guide" in text and not agent.paths("/publish")
    assert "No code words here" in agent.call("list_words")
    assert "not_found" in agent.call("check_flow", id="nothing")


UNFINISHED = {      # a blank message, a question that leads nowhere, and both: what the check cannot walk
    "blank": {"first": {"type": "message", "blocks": [{"type": "text", "text": ""}], "next": "end"}},
    "asks": {"first": {"type": "question", "text": "E-mail?", "save_to": "field.mail", "format": "email", "next": ""}},
    "both": {"first": {"type": "message", "blocks": [{"type": "text", "text": ""}], "next": "ask"},
             "ask": {"type": "question", "text": "E-mail?", "save_to": "field.mail", "format": "email", "next": ""}}}


@pytest.mark.parametrize("remote", [False, True], ids=["home", "remote"])
def test_an_older_server_names_what_a_draft_lacks(panels, remote):
    old = panels.make("old", old=True)
    home = panels.make("home") if remote else old
    panels.link(*dict.fromkeys((home, old)))
    contact_attributes.save_field(old.store, "mail", "Mail", "text", create=True)
    for flow_id, nodes in UNFINISHED.items():
        flow_defs.save_flow(old.store, graph_spec(nodes, flow_id=flow_id), create=True, now=1)
    agent = Agent(home, home.key())
    paths = {"blank": ["/nodes/first/blocks/0/text"], "asks": ["/nodes/first/next"],
             "both": ["/nodes/first/blocks/0/text", "/nodes/ask/next"]}
    for flow_id, expected in paths.items():
        found = agent.call("check_flow", id=flow_id, account="old")["result"]       # a crash here would be -32603
        assert [item["text"].split(": ")[0] for item in found] == expected
        assert found == flow_review.check(old.store, flow_id, for_agent, lang="en", ready=None)
        assert (old.url, "GET", f"/api/v1/flows/{flow_id}/check?lang=en") in agent.paths()


def test_a_failed_check_leaves_the_save_standing(two, monkeypatch):
    shop, second = two

    def broken(*args, **kwargs):
        raise RuntimeError("the check broke")

    monkeypatch.setattr(flow_review, "check", broken)
    agent = Agent(shop, shop.key())
    made = agent.call("create_flow", template="guide", params=LINK, account="second")["result"]
    assert [(item["level"], item["rule"]) for item in made["check"]] == [("warn", "unavailable")]
    assert "internal_error" in made["check"][0]["text"]
    stored = flow_defs.get_flow(second.store, "guide")
    assert made["revision"] == stored["revision"] and stored["draft"]["id"] == "guide"


def test_a_check_this_key_may_not_make(two):
    def api(method, path, body=None, headers=None):
        if "/check" in path:
            raise mcp.ApiError(404, "not_found", "Not found")
        raise mcp.ApiError(403, "forbidden", "Insufficient scope")

    at = mcp.At("local", None, api)
    tools = mcp.Tools(api)
    with pytest.raises(mcp.ToolError, match="check is not available"):
        tools._check(at, "guide", "en")
    assert tools._advice(at, "guide", "0" * 32, "en")[0]["rule"] == "unavailable"     # a save still counts as saved


def test_an_account_that_is_down_breaks_only_itself(panels):
    shop, second, third = panels.link(panels.make("shop"), panels.make("second"), panels.make("third"))
    agent = Agent(shop, shop.key())
    agent.call("list_flows", account="second")
    second.stop()
    third.stop()
    assert len(agent.call("list_accounts")) == 3
    assert "does not answer" in agent.call("list_flows", account="second")
    assert "Could not sign in" in agent.call("list_flows", account="third")
    assert agent.call("list_flows", account="shop")["result"] == []


def test_a_word_is_saved_as_a_draft_in_the_named_account(two):
    shop, second = two
    agent = Agent(shop, shop.key())
    saved = agent.call("save_word", spec=make_spec(), revision=None, live=None, account="second")
    assert saved["account"] == _id(second)
    assert saved["result"]["review_at"] == f"{second.url}/#/words/gaid" and saved["result"]["issues"] == []
    assert "until it is published" in saved["result"]["status"]
    word = agent.call("get_word", key="gaid", account="second")["result"]
    assert word["live"] is False and word["revision"] is None
    assert word["draft"]["revision"] == saved["result"]["revision"]
    assert [item["key"] for item in agent.call("list_words", account="second")["result"]] == ["gaid"]
    assert agent.call("list_words", account="shop")["result"] == []
    assert "conflict" in agent.call("save_word", spec=make_spec(), revision=None, live=None, account="second")
    assert second.count("words") == shop.count("word_drafts") == 0


def test_a_full_key_publishes_a_word_and_switches_it_off_without_a_person(two):
    shop, second = two
    agent = Agent(shop, shop.key("admin"))
    saved = agent.call("save_word", spec=make_spec(), revision=None, live=None, account="second")["result"]
    assert "conflict" in agent.call("publish_word", key="gaid", revision="0" * 32, account="second")
    assert second.count("words") == 0
    live = agent.call("publish_word", key="gaid", revision=saved["revision"], account="second")["result"]
    assert live["status"] == "live" and live["live"] is True and live["draft"] is None
    for active in (False, True):
        agent.call("switch_word", key="gaid", active=active, account="second")
        assert agent.call("get_word", key="gaid", account="second")["result"]["active"] is active
    assert shop.count("words") == 0


def test_a_draft_older_than_the_live_word_is_said_to_be_so(two):
    shop, second = two
    words.add(second.store, make_spec(), now=1)
    agent = Agent(shop, shop.key())
    live = agent.call("get_word", key="gaid", account="second")["result"]["revision"]
    first = agent.call("save_word", spec=make_spec(tag="B"), revision=None, live=live, account="second")["result"]
    assert "outdated" not in first and "until it is published" in first["status"]
    words.add(second.store, make_spec(tag="C"), replace=True, now=2)       # a person publishes between two saves
    again = agent.call("save_word", spec=make_spec(tag="D"), revision=first["revision"], live=live,
                       account="second")["result"]
    assert again["outdated"] is True
    for said in ("word_changed", "get_word", "discard"):
        assert said in again["status"]


def test_no_key_is_ever_in_an_answer(two):
    shop, second = two
    key = shop.key()
    agent = Agent(shop, key)
    agent.call("list_accounts")
    agent.call("create_flow", template="guide", account="second")
    agent.call("create_flow", template="guide", account="second")
    second.stop()
    agent.call("list_flows", account="second")
    used = {header.removeprefix("Bearer ") for *_, header in agent.sent if header}
    assert len(used) == 2 and not any(token in text for token in used for text in agent.heard)

    broken = Agent(shop, key + "\n" + key)          # http.client would quote such a header in its error
    text = broken.call("list_flows")
    assert "No request can be made" in text and key not in text


def _tagged(flow_id="tagged", tag="new-tag", field="city"):
    """A flow of one action step: it needs a tag and a field."""
    return {"schema": 1, "id": flow_id, "name": "Tagged", "entry": "start", "variables": {},
            "triggers": [{"id": "word", "type": "dm_keyword", "match": {"whole_word": ["hi"]}}],
            "nodes": {"start": {"type": "start", "next": "do"},
                      "do": {"type": "action", "next": "end", "actions": [
                          {"type": "add_tag", "tag": tag}, {"type": "set_field", "field": field, "value": "x"}]},
                      "end": {"type": "end"}}}


@pytest.mark.parametrize("kind, key", [("tag", "my tag"), ("field", "_city"), ("tag", "a" * 41)])
def test_a_key_the_registry_would_refuse_stops_the_save(two, kind, key):
    shop, _ = two
    agent = Agent(shop, shop.key())
    text = agent.call("save_flow", spec=_tagged(**{kind: key}), account="second")
    assert repr(key) in text and kind in text and "Nothing was saved" in text
    assert not agent.sent


@pytest.mark.parametrize("replace", [False, True])
def test_a_tag_that_fails_after_the_save_leaves_the_draft_and_is_named(two, replace):
    shop, second = two

    class NoTags(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            if method == "POST" and path == "/api/v1/tags":
                raise mcp.ApiError(403, "forbidden", "Insufficient scope")
            return super().__call__(method, path, body, headers)

    over = {}
    if replace:
        first = Agent(shop, shop.key()).call("save_flow", spec=_tagged(tag="old"), account="shop")["result"]
        over = {"replace": True, "revision": first["revision"]}
    agent = Agent(shop, shop.key(), api=NoTags)
    saved = agent.call("save_flow", spec=_tagged(), account="shop", **over)["result"]
    assert saved["revision"] == agent.call("get_flow", id="tagged", account="shop")["result"]["revision"]
    found = [item for item in saved["check"] if item["rule"] == "not_created"]
    assert [item["level"] for item in found] == ["warn"]
    assert "The draft is saved, but the tag 'new-tag' was not created" in found[0]["text"]
    assert "forbidden" in found[0]["text"]
    assert shop.store.q1("SELECT 1 FROM custom_fields WHERE key='city'")    # the others are still created


def test_a_server_that_goes_away_is_waited_for_once(two):
    shop, _ = two
    asked = []

    class Gone(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            if method == "POST" and path in ("/api/v1/tags", "/api/v1/fields"):
                asked.append(path)
                raise mcp.Unreachable("dmtrigger does not answer")
            return super().__call__(method, path, body, headers)

    saved = Agent(shop, shop.key(), api=Gone).call("create_flow", template="booking", account="shop")["result"]
    texts = [item["text"] for item in saved["check"] if item["rule"] == "not_confirmed"]
    assert asked == ["/api/v1/tags"] and len(saved["revision"]) == 32
    assert not [item for item in saved["check"] if item["rule"] == "not_created"]
    assert "it is not known whether the tag 'booking' was created: dmtrigger does not answer" in texts[0]
    assert any("the field 'phone' was not tried" in text for text in texts[1:])


def test_a_reply_lost_after_the_write_is_not_a_refusal(two):
    shop, _ = two

    class Lost(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            answer = super().__call__(method, path, body, headers)
            if method == "POST" and path == "/api/v1/fields":
                raise mcp.Unreachable("the answer was lost")
            return answer

    saved = Agent(shop, shop.key(), api=Lost).call("save_flow", spec=_tagged(), account="shop")["result"]
    assert shop.store.q1("SELECT 1 FROM custom_fields WHERE key='city'")
    assert [(item["rule"], item["text"]) for item in saved["check"] if "city" in item["text"]] == [
        ("not_confirmed", "The draft is saved, but it is not known whether the field 'city' was created: "
         "the answer was lost")]
    assert saved["revision"] == flow_defs.get_flow(shop.store, "tagged")["revision"]


def test_an_unread_field_list_leaves_the_save_standing(two):
    shop, _ = two
    Agent(shop, shop.key()).call("save_flow", spec=_tagged("first"), account="shop")

    class Deaf(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            if method == "GET" and path.startswith("/api/v1/fields"):
                raise mcp.Unreachable("dmtrigger does not answer")
            return super().__call__(method, path, body, headers)

    saved = Agent(shop, shop.key(), api=Deaf).call("save_flow", spec=_tagged(), account="shop")["result"]
    assert saved["revision"] == flow_defs.get_flow(shop.store, "tagged")["revision"]
    assert [item["text"] for item in saved["check"] if item["rule"] == "field_type"] == [
        "The draft is saved, but the type of the field 'city' could not be read: dmtrigger does not answer"]


def test_old_neighbours_break_neither_the_list_nor_a_save(panels):
    old = panels.make("old", old=True)
    panels.link(old)
    for flow_id in ("bare", "bent"):
        flow_defs.save_flow(old.store, _tagged(flow_id), create=True, now=1)
    with old.store.tx() as c:                   # as older releases may have stored them
        c.execute("UPDATE flow_defs SET draft=json_remove(draft, '$.triggers') WHERE id='bare'")
        c.execute("UPDATE flow_defs SET draft=json_set(draft, '$.nodes.do', json('{}')) WHERE id='bent'")
    agent = Agent(old, old.key("write"))
    made = agent.call("create_flow", template="guide", params=LINK)["result"]
    assert made["revision"] == flow_defs.get_flow(old.store, "guide")["revision"]
    assert not [item for item in made["check"] if item["rule"] == "unavailable"]
    listed = {flow["id"]: flow["starts_on"] for flow in agent.call("list_flows")["result"]}
    assert listed["bare"] == [] and set(listed) == {"bare", "bent", "guide"}


def test_any_failure_of_the_check_leaves_the_save_standing(panels, monkeypatch):
    old = panels.make("old", old=True)
    panels.link(old)

    def broken(*args, **kwargs):
        raise KeyError("a private detail")

    monkeypatch.setattr(mcp, "check", broken)
    made = Agent(old, old.key()).call("create_flow", template="guide", params=LINK)["result"]
    assert made["revision"] == flow_defs.get_flow(old.store, "guide")["revision"]
    assert [(item["level"], item["rule"]) for item in made["check"]] == [("warn", "unavailable")]
    assert "private detail" not in made["check"][0]["text"]


def test_a_draft_changed_before_the_check_is_not_checked_for_the_old_revision(two):
    shop, _ = two

    class Late(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            if "/check" in path:            # somebody else saves between our save and the check
                other = Agent(shop, shop.key("write"))
                flow = other.call("get_flow", id="guide", account="shop")["result"]
                other.tools.hub.api("PUT", "/api/v1/flows/guide", {**flow["draft"], "name": "Theirs"})
            return super().__call__(method, path, body, headers)

    made = Agent(shop, shop.key(), api=Late).call("create_flow", template="guide", account="shop")["result"]
    assert made["check"] == [{"level": "warn", "rule": "changed", "text": "Somebody changed this draft after the save, "
                              "so it was not checked. Call get_flow to see it"}]
def test_an_id_that_is_another_accounts_name_chooses_neither(panels):
    shop, second = panels.make("shop"), panels.make("second")
    panels.link(shop, second, names=["Shop", _id(shop)])            # the second one is named like the id of the first
    agent = Agent(shop, shop.key("write"))
    for account in ("Shop", _id(second)):
        assert agent.call("create_flow", template="guide", account=account)["result"]["revision"]
    agent.sent.clear()
    for account in (_id(shop), f" {_id(shop)} "):
        text = agent.call("delete_flow", id="guide", account=account)
        assert f"{_id(shop)} (Shop), {_id(second)} ({_id(shop)})" in text, account
        assert "name or id that only one" in text and "pass its id" not in text
    assert {(base, path) for base, _, path in agent.paths()} <= {(shop.url, "/api/v1/me"), (shop.url, "/api/v1/accounts")}
    assert not agent.writes() and shop.count("flow_defs") == second.count("flow_defs") == 1


def test_an_account_named_like_its_own_id_is_one_match(panels):
    shop, second = panels.make("shop"), panels.make("second")
    panels.link(shop, second, names=["shop", _id(second)])
    assert Agent(shop, shop.key()).call("list_flows", account=_id(second))["account"] == _id(second)


def _hub(*entries):
    """A hub whose home panel lists these (address, name) pairs, the first one being itself; None leaves the name out."""
    found = [{"url": url, **({} if name is None else {"name": name})} for url, name in entries]
    return mcp.Hub(lambda *request: {"current": found[0], "accounts": found[1:]})


def test_an_account_without_a_name_goes_by_its_id_only():
    hub = _hub(("https://a.test", None), ("https://b.test", "  "), ("https://c.test", "A.TEST"))
    assert [item["name"] for item in hub.accounts()] == ["a.test", "b.test", "A.TEST"]
    assert hub.api_for("b.test").url == "https://b.test"
    assert hub.api_for("A.TEST").url == "https://c.test"            # the id shown as a name is not a second match
    for account in ("", "  ", "B.TEST"):                            # no blank selector finds a blank name
        with pytest.raises(mcp.ToolError, match=r"pass its id\. Accounts: a\.test \(one\), b\.test \(b\.test\)"):
            _hub(("https://a.test", "one"), ("https://b.test", " ")).api_for(account)


def test_two_accounts_with_one_id_are_reached_by_name():
    hub = _hub(("https://localhost", "one"), ("http://localhost", "two"))
    assert [hub.api_for(name).url for name in ("one", " TWO ")] == ["https://localhost", "http://localhost"]
    for account in (None, "localhost"):
        with pytest.raises(mcp.ToolError) as refused:
            hub.api_for(account)
        assert "name or id that only one" in str(refused.value) and "pass its id" not in str(refused.value)
        assert "Accounts: localhost (one), localhost (two)" in str(refused.value)
    hub = _hub(("https://localhost", "same"), ("http://localhost", "Same"))
    for account in (None, "localhost", "same"):
        with pytest.raises(mcp.ToolError, match="only one of them"):
            hub.api_for(account)


class _Body(io.BytesIO):
    """An answer of the fake opener: the bytes, or the failure that reading them ends in."""

    def __init__(self, found):
        self.failure = found if isinstance(found, Exception) else None
        super().__init__(b"" if self.failure else found)

    def read(self, *args):
        if self.failure:
            raise self.failure
        return super().read(*args)


class _Wire:
    """Another account behind a fake opener: sessions s1, s2, ... and the given answers to what is asked with them."""

    def __init__(self, *answers):
        self.answers, self.seen, self.sessions = list(answers), [], 0

    def open(self, request, timeout):
        if request.full_url.endswith("/enter"):
            self.sessions += 1
            status, body = 200, json.dumps({"ok": True, "data": {"token": f"s{self.sessions}"}}).encode()
        else:
            self.seen.append((request.method, request.data, request.get_header("If-match"),
                              request.get_header("Authorization")))
            status, body = self.answers.pop(0)
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "refused", {}, _Body(body))
        answer = _Body(body)
        answer.status = status
        return answer

    def hub(self):
        def home(method, path, body=None, headers=None):
            if path.endswith("/ticket"):
                return {"ticket": "t"}
            return {"current": {"url": "https://a.test", "name": "a"},
                    "accounts": [{"url": "https://b.test", "name": "b"}]}

        def make(url, token):
            api = mcp.Api(url, token)
            api.opener = self
            return api

        return mcp.Hub(home, make)


_DONE = (200, b'{"ok": true, "data": "done"}')
_BROKEN = {"empty": b"", "truncated": b'{"ok": false, "err', "html": b"<html>", "not an object": b"[]",
           "late": TimeoutError("timed out"), "cut off": http.client.IncompleteRead(b"{")}


@pytest.mark.parametrize("body", _BROKEN.values(), ids=_BROKEN)
def test_a_401_without_a_readable_body_renews_the_session_once(body):
    wire = _Wire((401, body), _DONE)
    api = wire.hub().api_for("b").api
    assert api("PUT", "/api/v1/flows/x", {"spec": 1}, {"If-Match": "seen"}) == "done"
    first, second = wire.seen
    assert first[:3] == second[:3] == ("PUT", b'{"spec": 1}', "seen")
    assert (first[3], second[3], wire.sessions) == ("Bearer s1", "Bearer s2", 2)

    wire = _Wire((401, body), (401, body))
    with pytest.raises(mcp.ApiError) as refused:
        wire.hub().api_for("b").api("GET", "/api/v1/flows")
    assert (refused.value.status, refused.value.code, wire.sessions) == (401, "unauthorized", 2)


def test_a_body_that_cannot_be_read_after_another_status_is_no_answer():
    wire = _Wire((403, TimeoutError("timed out")))
    with pytest.raises(mcp.Unreachable, match="does not answer at https://b.test: timed out"):
        wire.hub().api_for("b").api("GET", "/api/v1/flows")
    assert wire.sessions == 1


def test_a_session_refused_twice_is_not_used_again():
    wire = _Wire((401, b""), (401, b""), _DONE)
    api = wire.hub().api_for("b").api
    with pytest.raises(mcp.ApiError):
        api("GET", "/api/v1/flows")
    assert api("GET", "/api/v1/flows") == "done"
    assert [sent[3] for sent in wire.seen] == ["Bearer s1", "Bearer s2", "Bearer s3"]


def _other_draft_during(panel, path_part, other, *, after=""):
    """An Api around which another editor saves `other` for one request and then takes it back (A -> B -> A). The request
    is the first to hold `path_part`, or with `after` the first one after a request that holds `after`."""
    armed = [not after]

    class Swap(mcp.Api):
        def _send(self, method, path, body, headers):
            if after and after in path:
                armed[0] = True
                return super()._send(method, path, body, headers)
            if not (armed[0] and method == "GET" and path_part in path):
                return super()._send(method, path, body, headers)
            armed[0] = False
            mine = flow_defs.get_flow(panel.store, "guide")["draft"]
            flow_defs.save_flow(panel.store, other, create=False, now=2)
            try:
                return super()._send(method, path, body, headers)
            finally:
                flow_defs.save_flow(panel.store, mine, create=False, now=3)

    return Swap


def test_a_draft_swapped_around_the_check_is_not_published(panels):
    shop, = panels.link(panels.make("shop"))
    made = Agent(shop, shop.key("write")).call("create_flow", template="guide")["result"]       # the example link
    good = flow_library.build("guide", params=LINK)["spec"]
    agent = Agent(shop, shop.key("write"), api=_other_draft_during(shop, "/check", good))
    text = agent.call("publish_flow", id="guide", revision=made["revision"])
    assert "Not published: the draft was changed since this revision" in text
    assert not agent.paths("/publish") and shop.count("flow_versions") == 0
    assert flow_defs.get_flow(shop.store, "guide")["revision"] == made["revision"]


@pytest.mark.parametrize("old", [False, True], ids=["server", "older server"])
def test_the_advice_of_a_save_is_never_about_another_draft(panels, old):
    shop, = panels.link(panels.make("shop", old=old))
    good = flow_library.build("guide", params=LINK)["spec"]
    how = {"after": "/check"} if old else {}        # an older server: the draft is read after /check says 404
    api = _other_draft_during(shop, "/flows/guide" if old else "/check", good, **how)
    made = Agent(shop, shop.key("write"), api=api).call("create_flow", template="guide")["result"]
    assert [item["rule"] for item in made["check"]] == ["changed"]
