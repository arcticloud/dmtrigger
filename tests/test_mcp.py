"""The agent's server: the protocol over pipes and the tools against a real API."""
import io
import json
import re
import threading
import time
from pathlib import Path

import pytest
from conftest import graph_spec, run_row, say

from dmtrigger import flow_defs, mcp
from dmtrigger.api import make_server
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_registries import registry_routes
from dmtrigger.api_token_routes import token_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.store import Store


@pytest.fixture
def server(tmp_path):
    store = Store(tmp_path / "mcp.db")
    http = make_server("127.0.0.1", 0, store=store, wake=lambda: None,
                       routes=(*flow_routes(), *registry_routes(), *token_routes()))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield store, f"http://127.0.0.1:{http.server_address[1]}"
    finally:
        http.shutdown()
        thread.join(timeout=10)
        http.server_close()
        store.close()


def tools(server, *scopes):
    store, url = server
    return mcp.Tools(mcp.Api(url, create_token(store, "agent", list(scopes), now=1.0)["token"]))


def call(target, tool, **arguments):
    answer = mcp.handle(target, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": arguments}})["result"]
    text = answer["content"][0]["text"]
    if answer["isError"]:
        return text
    data = json.loads(text)
    return data["result"] if isinstance(data, dict) and "account" in data else data


def test_protocol_over_pipes():
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": "two", "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_templates", "arguments": {"lang": "ru"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope"}},
        {"jsonrpc": "2.0", "id": 5, "method": "resources/list"}, [], 7]
    source = b"\n".join([*(json.dumps(line).encode() for line in lines), b"{broken", b""]) + b"\n"
    sink = io.BytesIO()
    mcp.serve(mcp.Tools(mcp.Api("http://127.0.0.1:1", None)), io.BytesIO(source), sink)
    out = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert [item["id"] for item in out] == [1, "two", 3, 4, 5, None, None, None]
    assert out[0]["result"]["protocolVersion"] == "2025-06-18"
    assert {tool["name"] for tool in out[1]["result"]["tools"]} == set(mcp._SCHEMAS)
    assert len(json.loads(out[2]["result"]["content"][0]["text"])) == 16
    assert [item["error"]["code"] for item in out[3:]] == [-32602, -32601, -32600, -32600, -32700]


def test_every_tool_has_a_method_with_the_same_arguments():
    for tool in mcp.TOOLS:
        method = getattr(mcp.Tools, tool["name"])
        names = method.__code__.co_varnames[1:method.__code__.co_argcount]
        assert set(names) == set(tool["inputSchema"]["properties"]), tool["name"]


def test_from_template_to_live(server):
    agent = tools(server, "write")
    made = call(agent, "create_flow", template="booking", lang="ru", id="salon")
    assert made["conversation"][0]["where"] == "direct message" and made["conversation"][0]["buttons"][0]["id"] == "go"
    assert made["check"] == []
    store = server[0]
    assert {row["key"]: row["name"] for row in store.q("SELECT key, name FROM custom_fields")}["phone"] == "Телефон"
    assert store.q1("SELECT 1 FROM tags WHERE key='booking'")
    assert call(agent, "list_flows")[0]["published"] is False
    walk = call(agent, "simulate_flow", id="salon", presses=["go", "one", "week"], answers=["nope", "+7 900 123-45-67"])
    assert walk["state"] == "done"
    assert call(agent, "publish_flow", id="salon", revision=made["revision"])["version"] == 1
    assert call(agent, "list_flows")[0]["published"] is True
    assert call(agent, "flow_stats", id="salon")
    assert call(agent, "delete_flow", id="salon") == {"deleted": True}
    assert "not_found" in call(agent, "get_flow", id="salon")


def test_example_links_are_never_published(server):
    agent = tools(server, "write")
    made = call(agent, "create_flow", template="guide")
    assert "Not published" in call(agent, "publish_flow", id="guide", revision=made["revision"])
    assert "already exists" in call(agent, "create_flow", template="guide")
    made = call(agent, "create_flow", template="guide", params={"link": "https://shop.test/a"}, replace=True,
                revision=made["revision"])
    assert call(agent, "publish_flow", id="guide", revision=made["revision"])["status"] == "live"


def test_own_graph_keeps_its_errors_readable(server):
    agent = tools(server, "write")
    call(agent, "create_flow", template="welcome")
    flow = call(agent, "get_flow", id="welcome")
    spec = flow["draft"]
    spec["nodes"]["alert"]["actions"][0]["tag"] = "new-tag"
    assert "already exists" in call(agent, "save_flow", spec=spec)
    saved = call(agent, "save_flow", spec=spec, replace=True, revision=flow["revision"])
    assert saved["id"] == "welcome"
    assert server[0].q1("SELECT 1 FROM tags WHERE key='new-tag'")
    spec["nodes"]["alert"]["next"] = "nowhere"
    assert "/nodes/alert" in call(agent, "save_flow", spec=spec, replace=True, revision=saved["revision"])


def test_token_decides(server):
    reader = tools(server, "read")
    assert call(reader, "list_flows") == []
    assert "forbidden" in call(reader, "create_flow", template="guide")
    assert not server[0].q("SELECT 1 FROM tags")
    nobody = mcp.Tools(mcp.Api(server[1], None))
    assert "DMTRIGGER_TOKEN" in call(nobody, "list_flows")
    assert call(nobody, "list_templates")


@pytest.mark.parametrize("arguments", [{}, {"id": 5}, {"id": "a", "x": 1}, {"id": "../tokens"}, {"id": "a", "seed": True},
                                        {"id": "a", "event": "tag_added"}])
def test_bad_arguments_never_reach_the_api(arguments):
    def api(*args):
        raise AssertionError("no request expected")
    assert isinstance(call(mcp.Tools(api), "simulate_flow", **arguments), str)


@pytest.mark.parametrize("url", ["http://bot.example.com", "ftp://127.0.0.1", "http://127.0.0.1.evil.test:1", "https://u:p@a.test",
                                  "http://127.0.0.1:99999", "bot.example.com"])
def test_token_is_not_sent_in_the_open(url):
    with pytest.raises(mcp.ToolError):
        mcp.Api(url, "secret")


def test_unreachable_server_is_explained():
    assert "does not answer" in call(mcp.Tools(mcp.Api("http://127.0.0.1:9", "t")), "status")


@pytest.mark.parametrize("flow_id", ["import", "simulate"])
def test_reserved_ids_are_refused_by_both_tools(server, flow_id):
    agent = tools(server, "write")
    spec = call(agent, "create_flow", template="welcome")
    spec = {**call(agent, "get_flow", id=spec["id"])["draft"], "id": flow_id}
    for text in (call(agent, "create_flow", template="guide", id=flow_id), call(agent, "save_flow", spec=spec)):
        assert "reserved" in text and "choose another id" in text and "invalid_flow" in text
    assert not server[0].q1("SELECT 1 FROM flow_defs WHERE id=?", (flow_id,))


def test_the_id_of_a_deleted_flow_stays_taken(server):
    agent = tools(server, "write")
    call(agent, "create_flow", template="guide")
    call(agent, "delete_flow", id="guide")
    text = call(agent, "create_flow", template="guide")
    assert "The id 'guide' is taken" in text and "the flow was deleted and its id stays taken: choose another id" in text


def _writes(*actions, flow_id="flow"):
    return graph_spec({"first": {"type": "action", "next": "end", "actions": list(actions)}}, flow_id=flow_id)


def _set(field, value):
    return {"type": "set_field", "field": field, "value": value}


def test_a_field_gets_the_type_the_flow_writes(env):
    http = make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, clock=env.clock,
                       routes=(*flow_routes(), *registry_routes(), *token_routes()))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        token = create_token(env.store, "agent", ["write"], now=env.clock())["token"]
        agent = mcp.Tools(mcp.Api(f"http://127.0.0.1:{http.server_address[1]}", token))
        made = call(agent, "save_flow", spec=_writes(_set("score", 5), _set("vip", True), _set("city", "Rome")))
        assert not [item for item in made["check"] if item["rule"] in ("field_type", "not_created")]
        assert call(agent, "publish_flow", id="flow", revision=made["revision"])["status"] == "live"
    finally:
        http.shutdown()
        thread.join(timeout=10)
        http.server_close()
    say(env, "go", "m1")
    assert (run_row(env)["state"], run_row(env)["error"]) == ("done", None)
    stored = {row["field_key"]: json.loads(row["value"]) for row in env.store.q("SELECT * FROM contact_fields")}
    assert stored == {"score": 5, "vip": True, "city": "Rome"} and stored["vip"] is True


def test_a_field_of_another_type_is_named(server):
    agent = tools(server, "write")
    call(agent, "save_flow", spec=_writes(_set("score", "low"), _set("seen", "x"), _set("old", "x")))
    spec = _writes(_set("score", 5), {"type": "unset_field", "field": "old"}, {"type": "add_tag", "tag": "t"},
                   {"type": "notify_admin", "text": "{{field.seen}}"}, flow_id="second")
    found = [item for item in call(agent, "save_flow", spec=spec)["check"] if item["rule"] == "field_type"]
    assert found == [{"level": "warn", "rule": "field_type", "text": "The draft is saved, but the field 'score' "
                      "already exists with the type text, and the flow writes number to it"}]


def test_simulation_is_always_at_the_present(server):
    sent = []

    class Spy(mcp.Api):
        def __call__(self, method, path, body=None, headers=None):
            sent.append((method, path, body))
            return super().__call__(method, path, body, headers)

    agent = mcp.Tools(Spy(server[1], create_token(server[0], "agent", ["write"], now=1.0)["token"]))
    call(agent, "create_flow", template="guide")
    sent.clear()
    before = int(time.time())
    walk = call(agent, "simulate_flow", id="guide")
    assert [method for method, path, _ in sent if path != "/api/v1/accounts"] == ["POST"]     # nothing read before it
    assert before <= sent[-1][2]["now"] <= int(time.time())
    assert 0 <= walk["conversation"][0]["after_seconds"] < 3600
    assert "not_found" in call(agent, "simulate_flow", id="nothing")


def _answering(word, flow_id="answers"):
    return {"schema": 1, "id": flow_id, "name": "Answers", "entry": "start", "variables": {},
            "triggers": [{"id": "word", "type": "dm_keyword", "match": {"whole_word": [word]}}],
            "nodes": {"start": {"type": "start", "next": "end"}, "end": {"type": "end"}}}


class _OlderList(mcp.Api):
    """A server whose flow list has neither `status` nor `live_triggers`."""

    def _send(self, method, path, body, headers):
        data = super()._send(method, path, body, headers)
        if path.startswith("/api/v1/flows?"):
            data = [{key: value for key, value in flow.items() if key not in ("status", "live_triggers")}
                    for flow in data]
        return data


def _listing(server, old):
    store, url = server
    api = _OlderList if old else mcp.Api
    return mcp.Tools(api(url, create_token(store, "agent", ["write"], now=1.0)["token"]))


@pytest.mark.parametrize("old", [False, True], ids=["server", "older list"])
def test_list_flows_tells_the_live_triggers_from_the_draft(server, old):
    agent = _listing(server, old)
    live, draft = _answering("GUIDE"), _answering("LIST")
    made = call(agent, "save_flow", spec=live)
    row = call(agent, "list_flows")[0]
    assert (row["published"], row["starts_on"], row["draft_starts_on"]) == (False, [], live["triggers"])

    call(agent, "publish_flow", id="answers", revision=made["revision"])
    call(agent, "save_flow", spec=draft, replace=True, revision=made["revision"])
    row = call(agent, "list_flows")[0]
    assert (row["published"], row["starts_on"], row["draft_starts_on"]) == (True, live["triggers"], draft["triggers"])

    flow_defs.stop(server[0], "answers", now=2)
    row = call(agent, "list_flows")[0]
    assert (row["published"], row["starts_on"], row["draft_starts_on"]) == (False, [], draft["triggers"])


def test_a_flow_stopped_by_an_older_panel_is_not_listed_as_published(server):
    store, agent = server[0], tools(server, "write")
    doc = _answering("GUIDE")
    for step in (doc, {**doc, "triggers": []}):         # how such a panel stopped: publish without triggers
        flow_defs.save_flow(store, step, create=step is doc, now=1)
        flow_defs.publish(store, "answers", now=1)
    flow_defs.save_flow(store, doc, create=False, now=1)
    row = call(agent, "list_flows")[0]
    assert (row["published"], row["starts_on"], row["draft_starts_on"]) == (False, [], doc["triggers"])


def test_one_old_draft_does_not_break_the_listing(server):
    store, agent = server[0], tools(server, "write")
    call(agent, "save_flow", spec=_answering("GUIDE"))
    with store.tx() as c:                               # as an older release may have stored it
        c.execute("UPDATE flow_defs SET draft=json_remove(draft, '$.triggers')")
    assert call(agent, "list_flows")[0]["draft_starts_on"] == []


def _doc(path):
    return (Path(__file__).resolve().parents[1] / path).read_text(encoding="utf-8")


def test_the_skill_says_what_the_tools_do():
    skill = _doc("skills/dm-funnels/SKILL.md")
    told = skill.split("as `account` in")[1].split(".")[0]
    without = {name for name, schema in mcp._SCHEMAS.items() if "account" not in schema["properties"]}
    assert set(re.findall(r"`(\w+)`", told)) == without
    assert "`outdated` is not true" in skill


def test_the_example_prompt_asks_for_the_owners_own_link():
    prompt = _doc("docs/agents.md").split("## 3. Ask for something")[1].split("The agent answers")[0]
    assert "<your link>" in prompt and "example.com" not in prompt
