"""MAX forbids mass messages without a contract: every way to a broadcast or a sequence is closed there, flows go on."""
import copy
import json
import threading
import urllib.error
import urllib.request

import pytest
from channel_env import channel_env
from conftest import graph_spec, publish

from dmtrigger import mailings, mcp
from dmtrigger.api import make_server
from dmtrigger.api_tokens import create_token
from dmtrigger.cli import _control_routes
from dmtrigger.contacts import ensure_contact, set_consent
from dmtrigger.flow_defs import get_flow
from dmtrigger.inbox import manual_reply
from dmtrigger.sequences import SequenceError, subscribe

ANN, BOB = 123456789, 987654321
MAX = {"account_id": "229229229", "token": "AAHdq-made_up", "app_secret": "", "verify_token": "made-up-secret-of-the-webhook"}
CONTRACT = {**MAX, "options": {"mailings_allowed": True}}
CAST = {"name": "Sale", "message": {"text": "Sale"}}
STEPS = {"key": "course", "name": "Course", "steps": [{"delay_s": delay, "message": {"text": f"Lesson {n}"}}
                                                    for n, delay in enumerate((60, 3600), 1)]}
SUBSCRIBE = {"type": "action", "next": "last", "actions": [{"type": "subscribe_sequence", "sequence": "course"}]}


def text(value, next="end"):
    return {"type": "message", "blocks": [{"type": "text", "text": value}], "next": next}


@pytest.fixture
def start(tmp_path):
    """Instances over the same database, one after the other; ``api`` speaks HTTP with the control server."""
    opened = []

    def close():
        e = opened.pop()
        e.http.shutdown()
        e.thread.join(timeout=10)
        e.http.server_close()
        e.store.close()

    def build(channel="max", **kw):
        now = opened[-1].clock() if opened else None
        while opened:
            close()
        e = channel_env(tmp_path, channel, **(kw or MAX))
        if now:
            e.clock.t = now
        e.worker.recover()
        e.http = make_server("127.0.0.1", 0, store=e.store, wake=lambda: None, clock=e.clock, routes=_control_routes())
        e.thread = threading.Thread(target=e.http.serve_forever, daemon=True)
        e.thread.start()
        token = create_token(e.store, f"t{e.clock()}{len(kw)}", ["write"], now=e.clock())["token"]
        e.api = mcp.Api(f"http://127.0.0.1:{e.http.server_address[1]}", token)
        opened.append(e)
        return e
    yield build
    while opened:
        close()


def writes(e, words, who=ANN):
    e.feed({"message": {
        "recipient": {"chat_id": who, "chat_type": "dialog", "user_id": 229229229}, "timestamp": int(e.clock() * 1000),
        "body": {"mid": f"mid.{who}.{words}", "seq": 1, "text": words},
        "sender": {"user_id": who, "first_name": "Ann", "is_bot": False}},
        "timestamp": int(e.clock() * 1000), "update_type": "message_created"})
    e.drain()


def agrees(e, who=ANN):
    writes(e, "hi", who)
    with e.store.tx() as c:
        set_consent(c, str(who), "in", now=e.clock())


def texts(e):
    return [body["text"] for method, url, body in e.net.calls if method == "POST" and "/messages" in url]


def refused(call, *args):
    with pytest.raises(mcp.ApiError) as caught:
        call(*args)
    assert (caught.value.status, caught.value.code) == (409, mailings.CODE)
    assert "without a contract" in str(caught.value)


def subscription(e):
    return dict(e.store.q1("SELECT state, reason, next_due_at FROM sequence_subscriptions"))


def later(e, seconds):
    e.clock.advance(seconds)
    e.drain()


def test_a_broadcast_cannot_be_started_or_continued(start):
    e = start(**CONTRACT)
    agrees(e)
    paused = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    e.api("POST", f"/api/v1/broadcasts/{paused}/schedule", {"at": e.clock() + 60})
    e.api("POST", f"/api/v1/broadcasts/{paused}/pause")

    e = start()
    draft = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    refused(e.api, "POST", f"/api/v1/broadcasts/{draft}/schedule", {"at": e.clock()})
    refused(e.api, "POST", f"/api/v1/broadcasts/{paused}/schedule", {"at": e.clock()})
    refused(e.api, "POST", f"/api/v1/broadcasts/{paused}/resume")
    assert e.api("POST", f"/api/v1/broadcasts/{draft}/dry-run") == {"matched": 1, "eligible": 0, "excluded": 1}
    later(e, 120)
    assert texts(e) == [] and e.api("GET", f"/api/v1/broadcasts/{draft}")["status"] == "draft"
    assert e.api("POST", f"/api/v1/broadcasts/{paused}/cancel")["status"] == "cancelled"


def test_a_sequence_cannot_be_turned_on_or_joined(start):
    e = start()
    agrees(e)
    refused(e.api, "POST", "/api/v1/sequences", STEPS)
    e.api("POST", "/api/v1/sequences", {**STEPS, "active": False})
    refused(e.api, "PUT", "/api/v1/sequences/course", {**STEPS, "active": True})
    refused(e.api, "POST", f"/api/v1/contacts/{ANN}/sequences/course")
    assert e.api("POST", "/api/v1/sequences/course/dry-run", {"contact_id": str(ANN)})["eligible"] is False
    with pytest.raises(SequenceError) as caught, e.store.tx() as c:
        subscribe(c, key="course", contact_id=str(ANN), now=e.clock())
    assert caught.value.code == mailings.CODE
    assert not e.store.q("SELECT 1 FROM sequence_subscriptions")


def test_a_flow_that_adds_to_a_sequence_is_not_published(start):
    e = start()
    e.api("POST", "/api/v1/sequences", {**STEPS, "active": False})
    spec = graph_spec({"first": copy.deepcopy(SUBSCRIBE), "last": text("Done")})
    e.api("POST", "/api/v1/flows", spec)
    with pytest.raises(mcp.ApiError) as caught:
        e.api("POST", "/api/v1/flows/flow/publish")
    assert caught.value.status == 422 and mailings.MESSAGE in str(caught.value)
    assert get_flow(e.store, "flow")["issues"] == [
        {"path": "/nodes/first/actions/0", "message": mailings.MESSAGE, "blocking": True}]
    seen = {"id": "flow", "revision": e.api("GET", "/api/v1/flows/flow")["revision"]}
    answer = mcp.handle(mcp.Tools(e.api), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "publish_flow", "arguments": seen}})["result"]
    assert answer["isError"] and mailings.MESSAGE in answer["content"][0]["text"]
    spec["nodes"]["first"]["actions"][0]["type"] = "unsubscribe_sequence"           # taking somebody out is no mailing
    e.api("PUT", "/api/v1/flows/flow", spec)
    assert e.api("POST", "/api/v1/flows/flow/publish")["version"] == 1


def test_a_flow_published_under_the_contract_stops_at_the_action(start):
    e = start(**CONTRACT)
    e.api("POST", "/api/v1/sequences", STEPS)
    publish(e, graph_spec({"first": SUBSCRIBE, "last": text("Done")}))
    e = start()
    writes(e, "go")
    assert texts(e) == [] and not e.store.q("SELECT 1 FROM sequence_subscriptions")
    run = e.store.q1("SELECT state, error FROM flow_runs")
    assert (run["state"], run["error"]) == ("failed", mailings.CODE)


def test_a_planned_broadcast_is_closed_when_it_is_due(start):
    e = start(**CONTRACT)
    agrees(e)
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock() + 600})
    e = start()
    later(e, 700)
    after = e.api("GET", f"/api/v1/broadcasts/{cast}")
    assert texts(e) == [] and (after["status"], after["reason"]) == ("cancelled", mailings.CODE)
    assert after["finished_at"] == e.clock()


def test_the_rest_of_a_running_broadcast_does_not_go_out(start):
    e = start(**CONTRACT)
    agrees(e)
    agrees(e, BOB)
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock()})
    while not texts(e):
        e.worker.tick()
    e = start()
    e.drain()
    after = e.api("GET", f"/api/v1/broadcasts/{cast}")
    assert texts(e) == [] and (after["status"], after["reason"]) == ("cancelled", mailings.CODE)
    assert after["stats"] == {"recipients": 2, "delivered": 1, "failed": 0, "unconfirmed": 0, "pending": 0}
    assert [row["status"] for row in e.store.q("SELECT status FROM messages WHERE text='Sale' ORDER BY id")] == [
        "delivered", "cancelled"]


@pytest.mark.parametrize("queued", [False, True])
def test_a_person_inside_a_sequence_gets_nothing_more(start, queued):
    e = start(**CONTRACT)
    agrees(e)
    e.api("POST", "/api/v1/sequences", STEPS)
    e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")
    if queued:                                      # the step is done, its message still waits
        e.clock.advance(60)
        while not e.store.q("SELECT 1 FROM jobs WHERE kind='send_dm' AND dedupe_key GLOB 'sequence:*'"):
            e.worker.tick()
        assert texts(e) == []
    e = start()
    later(e, 7200)
    assert texts(e) == [] and subscription(e) == {"state": "failed", "reason": mailings.CODE, "next_due_at": None}
    assert not e.store.q("SELECT 1 FROM jobs WHERE status IN ('pending', 'sending')")


@pytest.mark.parametrize("held", ["account", "token", "person"])
def test_a_pause_does_not_keep_a_forbidden_mailing_alive(start, held):
    """Otherwise it would go out by itself months later, when the contract is there and the pause is over."""
    e = start(**CONTRACT)
    agrees(e)
    e.api("POST", "/api/v1/sequences", STEPS)
    e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock() + (0 if held == "person" else 30)})
    if held == "person":                            # the message to this person is queued already
        while not e.store.q("SELECT 1 FROM jobs WHERE kind='send_dm' AND dedupe_key GLOB 'broadcast:*'"):
            e.worker.tick()
    e = start()
    with e.store.tx() as c:
        if held == "account":
            e.store.set_state(c, "pause_all_until", e.clock() + 10 ** 6)
        elif held == "token":
            e.store.set_state(c, "token_blocked", True)
        else:
            c.execute("UPDATE threads SET automation_paused_forever=1 WHERE contact_id=?", (str(ANN),))
            assert c.execute("SELECT changes()").fetchone()[0] == 1
    later(e, 20)
    assert subscription(e)["state"] == "active"                                 # not due yet
    later(e, 60)
    assert not e.store.q("SELECT 1 FROM jobs WHERE status IN ('pending', 'sending')")
    after = e.api("GET", f"/api/v1/broadcasts/{cast}")
    assert (after["status"], after["reason"]) == ("cancelled", mailings.CODE)
    assert subscription(e) == {"state": "failed", "reason": mailings.CODE, "next_due_at": None}
    assert texts(e) == []


def test_the_check_stands_right_before_the_request(start):
    """The engine asks again even for a job the worker has already taken."""
    e = start(**CONTRACT)
    agrees(e)
    e.api("POST", "/api/v1/sequences", STEPS)
    e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")
    e.clock.advance(60)
    while not (job := e.store.q1("SELECT * FROM jobs WHERE kind='send_dm' AND dedupe_key GLOB 'sequence:*'")):
        e.worker.tick()
    with e.store.tx() as c:
        c.execute("UPDATE jobs SET status='sending', attempts=1 WHERE id=?", (job["id"],))
        e.store.set_state(c, mailings.STATE_KEY, True)
    e.engine.run_job(e.store.q1("SELECT * FROM jobs WHERE id=?", (job["id"],)))
    assert texts(e) == [] and subscription(e)["reason"] == mailings.CODE


def test_flows_with_a_pause_go_on(start):
    e = start()
    publish(e, graph_spec({"first": text("One", "wait"), "wait": {"type": "delay", "seconds": 86400, "next": "last"},
                           "last": text("Two")}))
    writes(e, "go")
    later(e, 86401)
    assert texts(e) == ["One", "Two"]


def test_with_a_contract_everything_works(start):
    e = start(**CONTRACT)
    assert e.channel.allows_mailings
    agrees(e)
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock()})
    e.drain()
    after = e.api("GET", f"/api/v1/broadcasts/{cast}")
    assert texts(e) == ["Sale"] and (after["status"], after["reason"]) == ("done", None)
    e.api("POST", "/api/v1/sequences", STEPS)
    publish(e, graph_spec({"first": SUBSCRIBE, "last": text("Done")}))
    writes(e, "go")
    later(e, 60)
    later(e, 3600)
    assert texts(e) == ["Sale", "Done", "Lesson 1", "Lesson 2"] and subscription(e)["state"] == "done"


def test_a_sequence_needs_the_consent_of_the_person(start):
    e = start(**CONTRACT)
    writes(e, "hi")                                                                 # known, but never asked
    e.api("POST", "/api/v1/sequences", STEPS)
    publish(e, graph_spec({"first": SUBSCRIBE, "last": text("Done")}))
    dry_run = ("POST", "/api/v1/sequences/course/dry-run", {"contact_id": str(ANN)})
    with pytest.raises(mcp.ApiError) as caught:
        e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")
    assert caught.value.status == 409 and "has not agreed" in str(caught.value)
    writes(e, "go")
    assert not e.store.q("SELECT 1 FROM sequence_subscriptions") and e.api(*dry_run)["eligible"] is False

    agrees(e)
    assert e.api(*dry_run)["eligible"] is True
    e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")
    with e.store.tx() as c:                                                         # somebody from an older version
        c.execute("DELETE FROM contact_optins")
    later(e, 60)
    assert "Lesson 1" not in texts(e) and subscription(e)["state"] == "failed"


def test_other_messengers_go_on_without_a_recorded_consent(start):
    e = start(channel="telegram", account_id="123456789", token="123456789:made-up-token")
    with e.store.tx() as c:
        ensure_contact(c, str(ANN), action_at=e.clock(), now=e.clock())
    e.api("POST", "/api/v1/sequences", STEPS)
    assert e.api("POST", f"/api/v1/contacts/{ANN}/sequences/course")["state"] == "active"
    later(e, 60)
    assert subscription(e)["state"] == "active" and e.store.q1("SELECT status FROM messages")["status"] == "delivered"


def test_who_stopped_the_bot_is_no_recipient(start):
    e = start(**CONTRACT)
    agrees(e)
    agrees(e, BOB)
    e.clock.advance(5)
    e.feed({"update_type": "bot_stopped", "timestamp": int(e.clock() * 1000), "chat_id": 1,
            "user": {"user_id": BOB, "first_name": "Bob", "is_bot": False}})
    e.drain()
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    assert e.api("POST", f"/api/v1/broadcasts/{cast}/dry-run") == {"matched": 2, "eligible": 1, "excluded": 1}
    e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock()})
    e.drain()
    assert texts(e) == ["Sale"]
    after = e.api("GET", f"/api/v1/broadcasts/{cast}")
    assert after["status"] == "done" and after["stats"]["failed"] == 0


# ------------------------------------------------------------------------------ flows the person did not start
SITE = {"channel": "web", "account_id": "shop-site", "limits": {"follow_gate": False}}


def outside_flows(e):
    """Flows that wait for a tag, a field and an event, and one without a trigger; Ann wrote just now."""
    for key in ("vip", "quiet"):
        e.api("POST", "/api/v1/tags", {"key": key, "name": key})
    e.api("POST", "/api/v1/fields", {"key": "city", "name": "City", "type": "text"})
    for flow_id, kind, match in (("tag", "tag_added", {"tag": "vip"}), ("field", "field_changed", {"field": "city"}),
                                 ("event", "external_event", {"name": "paid"}), ("direct", None, None)):
        spec = graph_spec({"first": text(flow_id)}, flow_id=flow_id)
        spec["triggers"] = [{"id": "t", "type": kind, "match": match}] if kind else []
        publish(e, spec)
    with e.store.tx() as c:
        ensure_contact(c, str(ANN), action_at=e.clock(), now=e.clock())


def send(e, body, key):
    """POST /send needs a header, which the client of the tools does not send."""
    request = urllib.request.Request(f"{e.api.base}/api/v1/contacts/{ANN}/send", json.dumps(body).encode(), {
        "Authorization": f"Bearer {e.api.token}", "Content-Type": "application/json", "Idempotency-Key": key})
    try:
        with urllib.request.urlopen(request) as answer:
            return answer.status, None
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)["error"]


def runs(e):
    return [row["flow_id"] for row in e.store.q("SELECT flow_id FROM flow_runs ORDER BY id")]


TAG, FIELD = f"/api/v1/contacts/{ANN}/tags", f"/api/v1/contacts/{ANN}/fields/city"
PAID = {"id": "order-1", "name": "paid", "contact_id": str(ANN)}


def test_a_flow_for_a_visitor_of_the_site_waits_in_the_chat(start):
    """No rules of a messenger there: an order paid two days later must not be refused."""
    e = start(**SITE)
    outside_flows(e)
    e.clock.advance(2 * 86400)
    assert e.api("POST", "/api/v1/events", PAID)["runs_started"] == 1
    assert send(e, {"flow_id": "direct"}, "k")[0] == 202
    assert "flow_refused" not in e.api("POST", TAG, {"tag": "vip"})
    assert runs(e) == ["event", "direct", "tag"]


def test_a_flow_from_outside_needs_a_message_of_the_last_day(start):
    e = start(**MAX)
    outside_flows(e)
    e.clock.advance(86400)
    for body in ({"flow_id": "direct"}, {"text": "Sale"}):
        status, error = send(e, body, "k")
        assert (status, error["code"]) == (409, mailings.CODE) and "24 hours" in error["message"]
    with pytest.raises(mcp.ApiError) as caught:
        e.api("POST", "/api/v1/events", PAID)
    assert (caught.value.status, caught.value.code) == (409, mailings.CODE)
    tagged = e.api("POST", TAG, {"tag": "vip"})
    assert tagged["tags"] == ["vip"] and tagged["flow_refused"] == mailings.CODE     # the tag is no message
    assert e.api("PUT", FIELD, {"value": "Riga"})["flow_refused"] == mailings.CODE
    assert e.api("DELETE", FIELD)["flow_refused"] == mailings.CODE
    assert "flow_refused" not in e.api("POST", TAG, {"tag": "quiet"})                # no flow waits for it
    assert runs(e) == [] and not e.store.q("SELECT 1 FROM jobs")

    with e.store.tx() as c:                                                         # the person writes again
        ensure_contact(c, str(ANN), action_at=e.clock(), now=e.clock())
    e.clock.advance(86399)
    assert e.api("POST", "/api/v1/events", PAID)["runs_started"] == 1               # the refused one was not used up
    assert send(e, {"flow_id": "direct"}, "k")[0] == 202
    e.api("DELETE", TAG + "/vip")
    assert "flow_refused" not in e.api("POST", TAG, {"tag": "vip"})
    assert "flow_refused" not in e.api("PUT", FIELD, {"value": "Riga"})
    assert runs(e) == ["event", "direct", "tag", "field"]


def test_with_a_contract_flows_from_outside_start_at_any_time(start):
    e = start(**CONTRACT)
    outside_flows(e)
    e.clock.advance(30 * 86400)
    e.api("POST", "/api/v1/events", PAID)
    assert send(e, {"flow_id": "direct"}, "k")[0] == 202
    assert "flow_refused" not in e.api("POST", TAG, {"tag": "vip"})
    assert runs(e) == ["event", "direct", "tag"]


def test_what_the_person_started_goes_on_after_days(start):
    e = start()
    outside_flows(e)
    publish(e, graph_spec({
        "first": {"type": "delay", "seconds": 5 * 86400, "next": "act"},
        "act": {"type": "action", "next": "end", "actions": [{"type": "add_tag", "tag": "vip"},
                                                             {"type": "start_flow", "flow_id": "direct"}]}}))
    writes(e, "go")
    later(e, 5 * 86400 + 1)
    assert sorted(texts(e)) == ["direct", "tag"]


def test_a_human_may_always_answer(start):
    e = start()
    writes(e, "hi")
    e.clock.advance(30 * 86400)
    manual_reply(e.store, e.store.q1("SELECT id FROM threads")["id"], "Hello", request_id="r", now=e.clock())
    e.drain()
    assert texts(e) == ["Hello"]


@pytest.mark.parametrize("value", ["true", 1, None])
def test_the_setting_must_be_true_or_false(tmp_path, value):
    with pytest.raises(ValueError, match="mailings_allowed"):
        channel_env(tmp_path, "max", **{**MAX, "options": {"mailings_allowed": value}})


@pytest.mark.parametrize("channel, account", [
    ("telegram", {"account_id": "7000001", "token": "7000001:abc", "app_secret": ""}),
    ("messenger", {"account_id": "100200", "limits": {"follow_gate": False}}),
    ("whatsapp", {"account_id": "100200"}), ("tiktok", {"account_id": "_abc"})])
def test_other_messengers_keep_their_mailings(start, channel, account):
    e = start(channel, **account)
    with e.store.tx() as c:
        assert mailings.allowed(c)
    e.api("POST", "/api/v1/sequences", STEPS)
    cast = e.api("POST", "/api/v1/broadcasts", CAST)["id"]
    assert e.api("POST", f"/api/v1/broadcasts/{cast}/schedule", {"at": e.clock() + 60})["status"] == "scheduled"
    publish(e, graph_spec({"first": SUBSCRIBE, "last": text("Done")}))


def test_instagram_keeps_its_mailings(env):
    with env.store.tx() as c:
        assert mailings.allowed(c)
    assert env.engine.graph.allows_mailings


@pytest.mark.parametrize("child", [None, "start", "tag"])
def test_a_flow_from_outside_may_not_write_days_later(start, child):
    """It started within the day, waited, and perhaps handed over to another flow."""
    e = start(**MAX)
    outside_flows(e)
    act = {"start": {"type": "start_flow", "flow_id": "direct"}, "tag": {"type": "add_tag", "tag": "vip"}}.get(child)
    nodes = {"first": {"type": "delay", "seconds": 2 * 86400, "next": "then"},
             "then": {"type": "action", "actions": [act], "next": "end"} if act else text("Sale")}
    spec = graph_spec(nodes, flow_id="slow")
    spec["triggers"] = []
    publish(e, spec)
    for key, asks in (("silent", False), ("here", True)):
        with e.store.tx() as c:
            ensure_contact(c, str(ANN), action_at=e.clock(), now=e.clock())
        if act and child == "tag":
            e.api("DELETE", TAG + "/vip")
        assert send(e, {"flow_id": "slow"}, key)[0] == 202
        e.drain()
        e.clock.advance(2 * 86400 + 1)
        if asks:
            with e.store.tx() as c:
                ensure_contact(c, str(ANN), action_at=e.clock(), now=e.clock())
        e.drain()
        last = e.store.q1("SELECT state, error FROM flow_runs ORDER BY id DESC")
        assert (last["error"] is None and len(texts(e)) == 1) if asks else (
            tuple(last) == ("failed", mailings.CODE) and texts(e) == [])
