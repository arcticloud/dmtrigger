"""The demo replays real webhooks, so it doubles as a smoke test of the whole product."""
import json
import queue
import threading
import time
import urllib.request

import pytest

from dmtrigger import analytics, audit, broadcasts, demo, flow_defs, inbox, messaging_profile, variants, words
from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.flow import Engine
from dmtrigger.flow_spec import parse_spec
from dmtrigger.render import matches
from dmtrigger.store import Store
from dmtrigger.worker import Worker


@pytest.mark.parametrize("lang", ["en", "ru"])
def test_demo_seeds_a_working_week(tmp_path, lang):
    clock = demo._Clock(time.time() - 7 * demo.DAY)
    acc = Account(name="demo", username="demo", ig_user_id=demo.IG_USER_ID, app_id="1", state_dir=tmp_path,
                  runtime_dir=tmp_path, dry_run=True, limits=Limits(sends_min_gap_s=0, reconcile_every_s=0))
    store = Store(tmp_path / "demo.db", clock=clock)
    try:
        engine = Engine(acc, store, demo.DemoGraph(acc, Secrets("demo", "demo", "demo")), clock=clock)
        demo.seed(store, engine, Worker(engine, clock=clock, sleep=clock.sleep), clock, lang=lang)
        overview = analytics.overview(store, since=clock() - 8 * demo.DAY, until=clock() + 1)
        assert overview["runs"] > 20 and overview["clicks"] > 5 and overview["delivered"] > 20
        assert overview["errors"] == 0
        threads = inbox.list_threads(store, limit=50, offset=0)
        assert len(threads) > 10
        asked = [t for t in threads if t["last_message"]["direction"] == "in"
                 and t["last_message"]["text"] in demo.TEXT[lang]["talk"]]
        assert asked and all(t["needs_reply"] for t in asked)
        assert broadcasts.list_broadcasts(store, limit=10, offset=0)
        assert not store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")
        assert store.q("SELECT 1 FROM contact_tags WHERE tag_key='lead'")
        audits = store.q("SELECT state, error FROM flow_runs WHERE flow_id='audit'")
        assert len(audits) == 8 and not any(run["error"] for run in audits)
        visited = {row["node_id"] for row in store.q("SELECT node_id FROM events WHERE flow_id='audit'")}
        assert {"topic", "offers", "email", "lead", "thanks", "invite", "later"} <= visited
        assert store.q1("SELECT COUNT(*) n FROM contacts WHERE email LIKE '%@example.com'")["n"] >= 5
        # Everyone who commented also got the public reply, and the statistics count each one once.
        guide = analytics.flow_stats(store, "guide", since=clock() - 8 * demo.DAY, until=clock() + 1)
        public = guide["nodes"]["public"]
        assert public["visits"] == public["delivered"] == guide["runs"] and public["errors"] == 0
        greetings = variants.compare(store, flow_defs.get_flow(store, "guide"), "pick",
                                     "button:hello_1/get,hello_2/get,hello_3/get", since=clock() - 8 * demo.DAY, until=clock() + 1)
        (greeting,) = greetings["results"]
        assert greeting["people"] == guide["runs"] and greeting["reached"] == guide["clicks"] > 5
        assert all(way["people"] for way in greeting["variants"])
        sources = {row["source"] for row in store.q("SELECT source FROM flow_runs WHERE flow_id='price'")}
        assert {"ref_link", "starter", "menu"} <= sources
        # One change of an agent waits for a person, and it is not what people get.
        price = flow_defs.get_flow(store, "price")
        assert price["agent"]["name"] == "Claude Code" and price["status"] == "live" and not price["issues"]
        assert [flow["id"] for flow in flow_defs.list_flows(store, limit=50, offset=0) if flow["agent"]] == ["price"]
        assert price["draft"] != flow_defs.versions(store, "price")[-1]["spec"]
        profile = messaging_profile.view(store)
        assert len(profile["starters"]) == 2 and len(profile["menu"]) == 3
        assert profile["sync"]["status"] == "applied" and profile["sync"]["dry_run"]
        journal, _ = audit.entries(store, limit=50)
        assert {row["role"] for row in journal} == {"server", "owner", "editor", "agent"}
        assert {row["object"] for row in journal if row["action"].startswith("flow.")} <= {"guide", "price", "welcome"}
        assert [row["times"] for row in journal if row["action"] == "flow.save"] == [2, 4]
        codes = words.summaries(store)
        live = [word for word in codes if word["live"]]
        assert len(codes) == 4 and len(live) == 3 and [word["active"] for word in live].count(False) == 1
        assert all(word["results"]["started"] > word["results"]["delivered"] > 0 for word in live)
        drafts = [word["draft"] for word in codes if word["draft"]]
        assert [draft["issues"] == 0 for draft in drafts if draft["agent"]] == [True]     # ready to be published
        assert [draft["issues"] > 0 for draft in drafts if not draft["agent"]] == [True]  # not finished yet
    finally:
        store.close()


def test_condition_can_branch_on_contact_tags():
    for spec in demo.demo_flows("en"):
        parse_spec(spec)
    rule = {"field": "contact.tags", "op": "contains", "value": "client"}
    assert matches(rule, {"contact": {"tags": ["client", "lead"]}})
    assert not matches(rule, {"contact": {"tags": ["lead"]}})


def test_demo_serves_accounts_and_has_no_calendar_address(tmp_path):
    from urllib.request import Request, urlopen

    lines, stop = queue.Queue(), threading.Event()
    thread = threading.Thread(target=demo.run, kwargs={"port": 0, "static_dir": tmp_path, "out": lines.put, "stop": stop},
                              daemon=True)
    thread.start()
    try:
        link = next(line for line in iter(lambda: lines.get(timeout=60), None) if line.startswith("Open "))
        base, token = link.removeprefix("Open ").split("/#token=")

        def read(path):
            with urlopen(Request(f"{base}/api/v1{path}", headers={"Authorization": f"Bearer {token}"}), timeout=10) as answer:
                return json.load(answer)["data"]

        with urlopen(f"{base}/health", timeout=10) as answer:
            assert json.load(answer) == {"ok": True, "demo": True}     # the panel takes a key from a link only then
        assert read("/accounts")
        for tool in ("list_accounts", "list_flows"):       # the demo listens on a port of its own choice
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
            with urlopen(Request(f"{base}/api/v1/mcp", json.dumps(body).encode(), {
                    "Authorization": f"Bearer {token}", "Content-Type": "application/json"}), timeout=15) as answer:
                assert json.load(answer)["result"]["isError"] is False, tool
        assert read("/bookings/feed")["available"] is False
    finally:
        stop.set()
        thread.join(20)
