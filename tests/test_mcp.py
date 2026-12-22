"""The agent's server: the protocol over pipes and the tools against a real API."""
import io
import json
import threading

import pytest

from dmtrigger import mcp
from dmtrigger.api import make_server
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_registries import registry_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.store import Store


@pytest.fixture
def server(tmp_path):
    store = Store(tmp_path / "mcp.db")
    http = make_server("127.0.0.1", 0, store=store, wake=lambda: None, routes=(*flow_routes(), *registry_routes()))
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
    return text if answer["isError"] else json.loads(text)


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
    assert call(agent, "publish_flow", id="salon")["version"] == 1
    assert call(agent, "list_flows")[0]["published"] is True
    assert call(agent, "flow_stats", id="salon")
    assert call(agent, "delete_flow", id="salon") == {"deleted": True}
    assert "not_found" in call(agent, "get_flow", id="salon")


def test_example_links_are_never_published(server):
    agent = tools(server, "write")
    call(agent, "create_flow", template="guide")
    assert "Not published" in call(agent, "publish_flow", id="guide")
    assert "already exists" in call(agent, "create_flow", template="guide")
    call(agent, "create_flow", template="guide", params={"link": "https://shop.test/a"}, replace=True)
    assert call(agent, "publish_flow", id="guide")["status"] == "live"


def test_own_graph_keeps_its_errors_readable(server):
    agent = tools(server, "write")
    call(agent, "create_flow", template="welcome")
    spec = call(agent, "get_flow", id="welcome")["draft"]
    spec["nodes"]["alert"]["actions"][0]["tag"] = "new-tag"
    assert "already exists" in call(agent, "save_flow", spec=spec)
    assert call(agent, "save_flow", spec=spec, replace=True)["id"] == "welcome"
    assert server[0].q1("SELECT 1 FROM tags WHERE key='new-tag'")
    spec["nodes"]["alert"]["next"] = "nowhere"
    assert "/nodes/alert" in call(agent, "save_flow", spec=spec, replace=True)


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
