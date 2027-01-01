"""MCP over HTTP: the route as cli.py mounts it, on real panels that call themselves over loopback."""
import dataclasses
import http.client
import json
import logging
import socketserver
import threading
import time
from types import SimpleNamespace

import pytest
from test_control_service import _request, _running_service
from test_mcp_accounts import LINK, SECRET, _id, panels, two  # noqa: F401 (fixtures)

from dmtrigger import api, api_mcp, cli, mcp
from dmtrigger.api_accounts import account_routes
from dmtrigger.api_tokens import revoke_token
from dmtrigger.config import PanelAccount

NOT_FOR_AGENTS = {"publish_flow", "delete_flow", "publish_word", "switch_word", "status"}


def mount(panel):
    """The table of the real server in place of the few routes of the test panel."""
    graph = SimpleNamespace(name="instagram", title="Instagram")
    panel.server.routes = api._prepare_routes(cli._control_routes(
        object(), accounts=account_routes(lambda: panel.acc, graph, SECRET),
        control=lambda: panel.server.server_address, panel_url=panel.acc.panel_url))
    return panel


def before(panel, method, path, run):
    """Do something when a request reaches a route, then answer it as always."""
    def wrapped(route):
        return lambda req: run() or route.handler(req)

    panel.server.routes = tuple(
        dataclasses.replace(route, handler=wrapped(route)) if (route.method, route.path) == (method, path) else route
        for route in panel.server.routes)


@pytest.fixture
def shop(two):  # noqa: F811
    return mount(two[0])


def send(panel, body, key, *, method="POST", headers=()):
    connection = http.client.HTTPConnection("127.0.0.1", panel.server.server_address[1], timeout=20)
    try:
        connection.request(method, "/api/v1/mcp", body, {
            **({"Authorization": f"Bearer {key}"} if key else {}), "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", **dict(headers)})
        answer = connection.getresponse()
        raw = answer.read()
        headers = {name.title(): value for name, value in answer.getheaders()}
        return answer.status, headers, json.loads(raw) if raw else None
    finally:
        connection.close()


def message(method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params})


def rpc(panel, key, method, *, headers=(), **params):
    status, _, body = send(panel, message(method, **params), key, headers=headers)
    assert status == 200 and body["jsonrpc"] == "2.0" and body["id"] == 7 and "ok" not in body, (status, body)
    return body


def call(panel, key, tool, **arguments):
    result = rpc(panel, key, "tools/call", name=tool, arguments=arguments)["result"]
    text = result["content"][0]["text"]
    return text if result["isError"] else json.loads(text)


def create(key, panel, **arguments):
    return call(panel, key, "create_flow", template="guide", params=LINK, **arguments)


CREATE = message("tools/call", name="create_flow", arguments={"template": "guide", "params": LINK, "account": "shop"})


def test_initialize_answers_bare_json_rpc_without_a_session(shop):
    status, headers, body = send(shop, message("initialize", protocolVersion="2025-06-18"), shop.key())
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert "Mcp-Session-Id" not in headers and set(body) == {"jsonrpc", "id", "result"}
    assert body["result"]["protocolVersion"] == "2025-06-18"
    assert body["result"]["instructions"] == mcp.DRAFT_INSTRUCTIONS
    # a session id of another server changes nothing
    assert rpc(shop, shop.key(), "ping", headers={"MCP-Protocol-Version": "2025-06-18", "Mcp-Session-Id": "x"})["result"] == {}


def test_notifications_and_responses_get_202_and_do_nothing(shop):
    key = shop.key()
    note = json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": json.loads(CREATE)["params"]})
    for body in ('{"jsonrpc":"2.0","method":"notifications/initialized"}', note, '{"jsonrpc":"2.0","id":1,"result":{}}'):
        status, headers, answer = send(shop, body, key)
        assert (status, answer, headers["Content-Length"]) == (202, None, "0") and "Mcp-Session-Id" not in headers, body
    assert shop.count("flow_defs") == 0


def test_the_list_of_tools_follows_the_key(shop):
    def names(key):
        return {tool["name"] for tool in rpc(shop, key, "tools/list")["result"]["tools"]}

    assert names(shop.key()) == set(mcp._SCHEMAS) - NOT_FOR_AGENTS
    assert names(shop.key("write")) == set(mcp._SCHEMAS)


@pytest.mark.parametrize("tool", sorted(NOT_FOR_AGENTS))
def test_a_hidden_tool_is_unknown(shop, tool):
    body = rpc(shop, shop.key(), "tools/call", name=tool, arguments={"id": "guide", "account": "shop"})
    assert body["error"] == {"code": -32602, "message": "Unknown tool"}


def test_tools_work_in_two_accounts(two):  # noqa: F811
    shop, second = map(mount, two)
    key = shop.key()
    assert [item["name"] for item in call(shop, key, "list_accounts")] == ["shop", "second"]
    made = create(key, shop, account="second")
    assert made["account"] == _id(second) and made["result"]["review_at"] == f"{second.url}/#/flows/guide"
    assert (shop.count("flow_defs"), second.count("flow_defs")) == (0, 1)
    assert [flow["id"] for flow in call(shop, key, "list_flows", account="second")["result"]] == ["guide"]
    assert call(shop, key, "list_flows", account="shop")["result"] == []


def test_a_key_signs_in_to_another_account_once(two):  # noqa: F811
    shop, second = map(mount, two)
    key, other = shop.key(), shop.key()
    for _ in range(3):
        assert call(shop, key, "list_flows", account="second")["result"] == []
    assert second.count("api_tokens") == 1
    call(shop, other, "list_flows", account="second")
    assert second.count("api_tokens") == 2                              # another key has its own
    revoke_token(second.store, 1, now=second.clock())                   # closed there: one new sign-in, no error
    for _ in range(2):
        assert call(shop, key, "list_flows", account="second")["result"] == []
    assert second.count("api_tokens") == 3


def test_a_remembered_sign_in_opens_nothing_by_itself(two):  # noqa: F811
    shop, second = map(mount, two)
    key = shop.key()
    call(shop, key, "list_flows", account="second")
    linked, shop.acc = shop.acc, dataclasses.replace(shop.acc, panel_accounts=shop.acc.panel_accounts[:1])
    assert "No single account" in call(shop, key, "list_flows", account="second")
    shop.acc = linked
    revoke_token(shop.store, 1, now=shop.clock())
    assert send(shop, CREATE, key)[0] == 401


def test_the_longest_unused_key_is_forgotten_first(monkeypatch):
    monkeypatch.setattr(api_mcp, "KEYS", 2)
    known = api_mcp._SignIns()
    first = known.of("a")
    known.of("b")
    assert known.of("a") is first               # used again, so "b" is now the oldest
    known.of("c")
    assert list(known.known) == ["a", "c"] and known.of("a") is first


@pytest.mark.parametrize("closed", [False, True])
def test_calls_at_once_sign_in_to_an_account_once(two, closed):  # noqa: F811
    shop, second = map(mount, two)
    key, results, together = shop.key(), [], threading.Barrier(4)
    if closed:                                  # they all hold a session that was closed there
        call(shop, key, "list_flows", account="second")
        revoke_token(second.store, 1, now=second.clock())
    before(shop, "GET", "/api/v1/accounts", lambda: together.wait(10) and None)
    threads = [threading.Thread(target=lambda: results.append(call(shop, key, "list_flows", account="second")))
               for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert [item["result"] for item in results] == [[]] * 4
    assert second.count("api_tokens") == 1 + closed


def test_a_call_waits_for_a_sign_in_no_longer_than_its_deadline(two, monkeypatch):  # noqa: F811
    shop, second = map(mount, two)
    key, inside, release, results = shop.key(), threading.Event(), threading.Event(), []
    monkeypatch.setattr(api_mcp, "CALL_S", 1)
    before(second, "POST", "/api/v1/accounts/enter", lambda: (inside.set(), release.wait(15)) and None)
    threads = [threading.Thread(target=lambda: results.append(call(shop, key, "list_flows", account="second")))
               for _ in range(2)]
    try:
        threads[0].start()
        assert inside.wait(5)
        threads[1].start()
        started = time.monotonic()
        for thread in threads:
            thread.join(10)
        assert time.monotonic() - started < 8 and len(results) == 2 and all(isinstance(item, str) for item in results)
    finally:
        release.set()


@pytest.mark.parametrize("request_id", ["false", "{}", "[]", "null", "1.5", '"\\ud800"'])
def test_an_id_that_cannot_be_answered_is_refused_before_anything_happens(shop, request_id):
    body = CREATE.replace('"id": 7', f'"id": {request_id}')
    assert body != CREATE
    status, _, said = send(shop, body, shop.key())
    assert (status, said["id"], said["error"]["code"]) == (400, None, -32600)
    assert shop.count("flow_defs") == 0


def test_only_post_is_taken(shop):
    for method in ("GET", "DELETE"):
        status, headers, body = send(shop, None, shop.key(), method=method)
        assert (status, headers["Allow"], body["error"]["code"]) == (405, "POST", "method_not_allowed")


@pytest.mark.parametrize("body, headers, status, code", [
    (f"[{CREATE}]", {}, 400, "invalid_request"),
    ("[]", {}, 400, "invalid_request"),
    ("{", {}, 400, -32700),
    ("", {}, 400, -32700),
    ('{"jsonrpc":"2.0","jsonrpc":"2.0"}', {}, 400, -32700),
    ("5", {}, 400, -32600),
    ('{"id":1,"method":"ping"}', {}, 400, -32600),
    ('{"id":1,"result":{}}', {}, 400, -32600),
    (CREATE, {"MCP-Protocol-Version": "1999-01-01"}, 400, "invalid_request"),
    (CREATE, {"Accept": "text/event-stream"}, 406, "not_acceptable"),
])
def test_what_is_refused_before_a_tool_runs(shop, body, headers, status, code):
    answered, _, said = send(shop, body, shop.key(), headers=headers)
    assert (answered, said["error"]["code"]) == (status, code)
    assert shop.count("flow_defs") == 0


@pytest.mark.parametrize("origin", ["https://evil.test", "null", "http://127.0.0.1:1", "https://{}", "http://[::1"])
def test_a_foreign_origin_is_refused_before_anything_happens(shop, origin):
    origin = origin.format(shop.url.split("://")[1])        # the panel's host under another scheme
    status, _, body = send(shop, CREATE, shop.key(), headers={"Origin": origin})
    assert (status, body["error"]["code"]) == (403, "forbidden")
    assert shop.count("flow_defs") == 0


def test_the_panel_itself_is_an_allowed_origin(shop):
    assert rpc(shop, shop.key(), "ping", headers={"Origin": shop.url})["result"] == {}


@pytest.mark.parametrize("panel_url, origin, allowed", [
    ("https://Panel.example/shop", "https://panel.example", True),
    ("https://panel.example:443", "https://panel.example", True),
    ("https://panel.example", "https://panel.example.evil.test", False),
    ("", "http://localhost:3000", True),
    ("", "http://[::1]:5173", True),
    ("", "https://panel.example", False),
])
def test_origins_are_compared_as_origins(panel_url, origin, allowed):
    assert api_mcp._own_origin(origin, panel_url) is allowed


@pytest.mark.parametrize("host, url", [
    ("127.0.0.1", "http://127.0.0.1:8702"), ("127.0.0.2", "http://127.0.0.2:8702"), ("::1", "http://[::1]:8702"),
    ("localhost", "http://localhost:8702"), ("0.0.0.0", "http://127.0.0.1:8702"), ("::", "http://[::1]:8702"),
    ("10.0.0.5", "http://10.0.0.5:8702"),
])
def test_the_server_calls_itself_where_it_listens(host, url):
    assert api_mcp._own_url(host, 8702) == url


def test_no_key_and_a_wrong_key_are_401(shop):
    for key in (None, "nobody"):
        status, headers, _ = send(shop, CREATE, key)
        assert (status, headers["Www-Authenticate"]) == (401, "Bearer")
    assert shop.count("flow_defs") == 0


def test_a_key_closed_in_the_middle_of_a_call_writes_nothing(shop):
    key = shop.key()
    row = shop.store.q1("SELECT id FROM api_tokens")[0]
    before(shop, "GET", "/api/v1/accounts", lambda: revoke_token(shop.store, row, now=shop.clock()) and None)
    assert "unauthorized" in create(key, shop, account="shop")
    assert shop.count("flow_defs") == 0 and send(shop, CREATE, key)[0] == 401


def test_the_body_limit_is_that_of_the_transport(shop):
    # only the length is announced: sending a refused megabyte can end in a reset before the answer is read
    connection = http.client.HTTPConnection("127.0.0.1", shop.server.server_address[1], timeout=10)
    connection.putrequest("POST", "/api/v1/mcp")
    connection.putheader("Authorization", f"Bearer {shop.key()}")
    connection.putheader("Content-Length", str(api.MAX_BODY_BYTES + 1))
    connection.endheaders()
    assert connection.getresponse().status == 413
    connection.close()


def test_eight_calls_run_at_once_and_the_ninth_is_turned_away(shop):
    key, inside, release, results = shop.key(), threading.Semaphore(0), threading.Event(), []
    before(shop, "GET", "/api/v1/flows", lambda: (inside.release(), release.wait(15)) and None)
    threads = [threading.Thread(target=lambda: results.append(call(shop, key, "list_flows", account="shop")))
               for _ in range(api_mcp.AT_ONCE)]
    for thread in threads:
        thread.start()
    try:
        assert api_mcp.AT_ONCE == 8 and all(inside.acquire(timeout=5) for _ in threads)
        status, headers, body = send(shop, message("ping"), key)
        assert (status, headers["Retry-After"], body["error"]["code"]) == (503, "1", "service_unavailable")
        connection = http.client.HTTPConnection("127.0.0.1", shop.server.server_address[1], timeout=5)
        connection.request("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key}"})
        assert connection.getresponse().status == 200
        connection.close()
    finally:
        release.set()
        for thread in threads:
            thread.join(15)
    assert [item["result"] for item in results] == [[]] * 8
    assert rpc(shop, key, "ping")["result"] == {}


def test_a_failure_says_nothing_and_gives_its_place_back(shop, monkeypatch, caplog):
    key = shop.key()

    def broken(tools, message):
        raise RuntimeError("PRIVATE " + tools.hub.api.token)

    monkeypatch.setattr(api_mcp.mcp, "handle", broken)
    with caplog.at_level(logging.DEBUG):
        for _ in range(api_mcp.AT_ONCE + 1):
            assert rpc(shop, key, "ping")["error"] == {"code": -32603, "message": "Internal error"}
    assert "RuntimeError" in caplog.text and "PRIVATE" not in caplog.text and key not in caplog.text


def test_one_deadline_covers_all_requests_of_a_call(shop, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(api_mcp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    before(shop, "GET", "/api/v1/accounts", lambda: now.__setitem__(0, now[0] + api_mcp.CALL_S + 1))
    assert "took too long" in create(shop.key(), shop, account="shop")
    assert shop.count("flow_defs") == 0 and api_mcp.CALL_S < api.READ_TIMEOUT


def test_a_request_that_hangs_ends_with_the_deadline(shop, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(api_mcp, "CALL_S", 0.5)
    before(shop, "GET", "/api/v1/accounts", lambda: release.wait(15) and None)
    started = time.monotonic()
    try:
        assert "took too long" in call(shop, shop.key(), "list_flows", account="shop")
        assert time.monotonic() - started < 10
    finally:
        release.set()


@pytest.fixture
def slow(shop):
    """A second account "slow": it answers the requests named in the yielded list a byte at a time, others at once."""
    plan, stop = [], threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            request, length = self.rfile.readline(), 0
            while line := self.rfile.readline().strip():
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
            self.rfile.read(length)
            if not plan:
                data = json.dumps({"ok": True, "data": {"token": "x"} if b"/enter" in request else []}).encode()
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(data), data))
                return
            head, drip = plan.pop(0)
            try:
                self.wfile.write(head)
                for _ in range(60):
                    if stop.wait(0.05):
                        break
                    self.wfile.write(drip)
            except OSError:
                pass                                    # the caller hung up

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    other = PanelAccount("slow", f"http://127.0.0.1:{server.server_address[1]}")
    shop.acc = dataclasses.replace(shop.acc, panel_accounts=(*shop.acc.panel_accounts, other))
    try:
        yield plan
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


_SLOW = {      # without a length the body ends with the connection, so a cut one reads as a whole answer
    "body": (b'HTTP/1.1 200 OK\r\n\r\n{"ok": true, "data": {"token": "x"}}', b" "),
    "headers": (b"HTTP/1.1 200 OK\r\nX-Slow: ", b"a"),
    "error body": (b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 1000\r\n\r\n", b"x"),
}


@pytest.mark.parametrize("answer", _SLOW.values(), ids=_SLOW)
def test_an_answer_that_trickles_ends_with_the_deadline(shop, slow, monkeypatch, answer):
    monkeypatch.setattr(api_mcp, "AT_ONCE", 1)
    mount(shop)                                         # the slots are counted when the route is made
    key, usual = shop.key(), api_mcp.CALL_S
    monkeypatch.setattr(api_mcp, "CALL_S", 0.6)         # less can be spent before the slow request on a busy computer
    slow.append(answer)                                 # the sign-in, made under the lock of this account
    started = time.monotonic()
    assert "took too long" in call(shop, key, "list_flows", account="slow")
    assert time.monotonic() - started < 1.5 and not slow  # the slow answer was asked for
    monkeypatch.setattr(api_mcp, "CALL_S", usual)
    started = time.monotonic()
    assert call(shop, key, "list_flows", account="slow")["result"] == []
    assert time.monotonic() - started < 1


def test_a_late_refusal_keeps_the_session_another_call_renewed():
    dead, signed, paused, renewed = set(), [], threading.Event(), threading.Event()

    class Remote:
        def __init__(self, url, token):
            self.token = token

        def enter(self, ticket):
            signed.append(f"s{len(signed) + 1}")
            return signed[-1]

        def __call__(self, method, path, body=None, headers=None):
            if self.token in dead:
                raise mcp.ApiError(401, "unauthorized", "closed")
            return self.token

    class Home:
        deadline = time.monotonic() + 10

        def __call__(self, method, path, body=None, headers=None):
            return {"ticket": "t"}

    class Paused(dict):
        def pop(self, *args):
            if not paused.is_set():
                paused.set()
                renewed.wait(1)                         # the other call gets its chance to renew in between
            return super().pop(*args)

    def ask(hub):
        return hub._elsewhere("https://b.test", "GET", "/")

    shared = api_mcp._Shared()
    shared.tokens = Paused()
    first, second = (api_mcp._Hub(Home(), Remote, shared) for _ in range(2))
    assert (ask(first), ask(second)) == ("s1", "s1")
    dead.add("s1")
    said = []
    thread = threading.Thread(target=lambda: said.append(ask(first)))
    thread.start()
    assert paused.wait(5)
    said.append(ask(second))
    renewed.set()
    thread.join(5)
    assert said == ["s2", "s2"] and signed == ["s1", "s2"]


def test_serve_mounts_the_route_with_its_own_address(tmp_path, monkeypatch):
    with _running_service(tmp_path, monkeypatch) as service:
        status, _, data = _request(
            service.control_port, "POST", "/api/v1/mcp", body=message("tools/call", name="list_flows", arguments={}),
            headers={"Authorization": f"Bearer {service.read_token}", "Content-Type": "application/json"})
        result = json.loads(data)["result"]
        assert status == 200 and not result["isError"], result
        assert json.loads(result["content"][0]["text"])["result"] == []
