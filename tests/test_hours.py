"""Working hours: the schedule itself, the condition account.is_open in a live run and in the simulator, the API."""
import contextlib
import http.client
import json
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import feed, graph_spec, postback_env, publish, run_row, say, sent
from dmtrigger import cli, hours, mcp
from dmtrigger.api import make_server
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_hours import hours_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import erase_account
from dmtrigger.flow_check import check
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate

PATH = "/api/v1/hours"
BERLIN = "Europe/Berlin"


def at(text, zone=BERLIN, fold=0):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone), fold=fold).timestamp()


def schedule(zone=BERLIN, **days):
    return hours.parse({"timezone": zone, "days": days})


def is_open(plan, text, **kw):
    return hours.is_open(plan, at(text, plan["timezone"], **kw))


# ------------------------------------------------------------------------------------------------ the schedule
def test_edges_of_an_interval():
    plan = schedule(mon=[["10:00", "14:00"], ["15:00", "20:00"]])           # 2026-12-21 is a Monday
    for time, expected in (("09:59:59", False), ("10:00", True), ("13:59:59", True), ("14:00", False),
                           ("15:00", True), ("19:59:59", True), ("20:00", False)):
        assert is_open(plan, f"2026-12-21T{time}") is expected, time
    assert not is_open(plan, "2026-12-22T12:00")


def test_the_end_of_the_day():
    plan = schedule(mon=[["00:00", "24:00"]], wed=[["18:00", "00:00"]])
    assert not is_open(plan, "2026-12-20T23:59:59")
    assert is_open(plan, "2026-12-21T00:00") and is_open(plan, "2026-12-21T23:59:59")
    assert not is_open(plan, "2026-12-22T00:00")
    assert is_open(plan, "2026-12-23T23:59:59") and not is_open(plan, "2026-12-24T00:00")


def test_a_night_shift_belongs_to_the_day_it_starts_on():
    plan = schedule(fri=[["22:00", "06:00"]], sun=[["22:00", "02:00"]])
    for moment, expected in (("2026-12-25T05:00", False), ("2026-12-25T21:59", False), ("2026-12-25T22:00", True),
                             ("2026-12-26T05:59", True), ("2026-12-26T06:00", False), ("2026-12-26T22:30", False),
                             ("2026-12-27T01:00", False), ("2026-12-27T23:00", True),
                             ("2026-12-28T01:59", True), ("2026-12-28T02:00", False)):
        assert is_open(plan, moment) is expected, moment


def test_the_zone_decides_the_day():
    plan = schedule("Asia/Tokyo", mon=[["08:00", "09:00"]])
    assert hours.is_open(plan, at("2026-12-20T23:30", "UTC"))
    assert not hours.is_open(plan, at("2026-12-21T08:30", "UTC"))


def test_summer_time_begins():
    plan = schedule(sat=[["22:00", "03:30"]], sun=[["10:00", "12:00"]])     # 2027-03-28: 02:00 becomes 03:00
    jump = at("2027-03-28T03:00")
    assert jump - at("2027-03-28T01:59") == 60
    assert hours.is_open(plan, jump - 60) and hours.is_open(plan, jump) and hours.is_open(plan, jump + 29 * 60)
    assert not hours.is_open(plan, jump + 30 * 60)
    assert not is_open(plan, "2027-03-28T09:59") and is_open(plan, "2027-03-28T10:00")
    assert not is_open(plan, "2027-03-28T12:00")


def test_summer_time_ends():
    plan = schedule(sun=[["02:00", "03:00"], ["10:00", "12:00"]])           # 2026-10-25: 03:00 becomes 02:00
    first, again = at("2026-10-25T02:30"), at("2026-10-25T02:30", fold=1)
    assert again - first == 3600 and hours.is_open(plan, first) and hours.is_open(plan, again)
    assert not is_open(plan, "2026-10-25T01:59") and not is_open(plan, "2026-10-25T03:00")
    assert is_open(plan, "2026-10-25T10:00") and not is_open(plan, "2026-10-25T12:00")


@pytest.mark.parametrize("zone", ["Mars/Base", "", "../x", "/etc/passwd", "Europe", "Europe/", "C:\\x", "a\0b", "UTC\n",
                                  "tzdata.zi", "\ud800", "x" * 500, None, 3, ["UTC"]])
def test_bad_zones_are_refused(zone):
    with pytest.raises(ValidationError) as error:
        hours.parse({"timezone": zone, "days": {}})
    assert [item["path"] for item in error.value.errors] == ["/timezone"]


@pytest.mark.parametrize("day,path", [
    ([["10:00", "10:00"]], "/0"), ([["24:00", "10:00"]], "/0/0"), ([["10:00", "24:01"]], "/0/1"),
    ([["9:00", "10:00"]], "/0/0"), ([["10:60", "11:00"]], "/0/0"), ([["10:00", "11:00\n"]], "/0/1"),
    ([["10:00"]], "/0"), ([[600, 700]], "/0"), (["10:00"], "/0"), ("10:00", ""), (None, ""),
    ([["\u0661\u0660:00", "11:00"]], "/0/0"),
    ([["10:00", "12:00"], ["11:59", "13:00"]], "/1"), ([["11:59", "13:00"], ["10:00", "12:00"]], "/0"),
    ([["22:00", "02:00"], ["23:00", "23:30"]], "/1"), ([["00:00", "24:00"], ["10:00", "11:00"]], "/1"),
    ([["01:00", "02:00"], ["03:00", "04:00"], ["05:00", "06:00"], ["07:00", "08:00"]], "")])
def test_bad_intervals_are_refused(day, path):
    with pytest.raises(ValidationError) as error:
        hours.parse({"timezone": "UTC", "days": {"mon": day}})
    assert [item["path"] for item in error.value.errors] == ["/days/mon" + path]


def test_a_schedule_is_stored_complete_and_in_order():
    plan = schedule("UTC", mon=[["12:00", "14:00"], ["10:00", "12:00"], ["22:00", "10:00"]])
    assert list(plan["days"]) == list(hours.DAYS) and plan["days"]["sun"] == []
    assert plan["days"]["mon"] == [["10:00", "12:00"], ["12:00", "14:00"], ["22:00", "10:00"]]
    assert hours.parse(plan) == plan
    for body in (None, [], {"timezone": "UTC"}, {"days": {}}, {"timezone": "UTC", "days": []},
                 {"timezone": "UTC", "days": {"monday": []}}, {**plan, "open_now": True}):
        with pytest.raises(ValidationError):
            hours.parse(body)


def test_unknown_answers_do_not_crash():
    plan = schedule(mon=[["10:00", "20:00"]])
    assert hours.open_at(None, 0) is None
    assert hours.open_at({**plan, "timezone": "Gone/Zone"}, 0) is None
    assert hours.open_at(plan, 253402300799) is None                       # the last second of the year 9999


# ------------------------------------------------------------------------------------------------ the condition
def text_node(text, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], **kw}


def flow(op="is_true"):
    return graph_spec({
        "first": {"type": "condition", "branches": [
            {"when": {"field": "account.is_open", "op": op}, "next": "yes"}], "else": "no"},
        "yes": text_node("branch"),
        "no": {"type": "message", "blocks": [{"type": "text", "text": "else"}, {"type": "buttons", "buttons": [
            {"id": "again", "type": "postback", "title": "Ask again", "next": "first"}]}]}})


def label(message):
    return message["text"] if "text" in message else message["attachment"]["payload"]["text"]


def set_clock(env, text):
    env.clock.t = at(text)


def test_predicate_only_and_two_operators():
    parse_spec(flow()), parse_spec(flow("is_false"))
    spec = flow()
    spec["nodes"]["yes"]["blocks"][0]["text"] = "{{account.is_open}}"
    with pytest.raises(ValidationError, match="unsupported template path"):
        parse_spec(spec)
    for when in ({"op": "exists"}, {"op": "eq", "value": True}):
        spec = flow()
        spec["nodes"]["first"]["branches"][0]["when"] = {"field": "account.is_open", **when}
        with pytest.raises(ValidationError, match="takes only"):
            parse_spec(spec)
    spec = flow()
    spec["nodes"]["first"]["branches"][0]["when"]["field"] = "account.name"
    with pytest.raises(ValidationError, match="unsupported field path"):
        parse_spec(spec)


# 2027-01-18 is a Monday
@pytest.mark.parametrize("op", ["is_true", "is_false"])
@pytest.mark.parametrize("moment", ["2027-01-18T09:59", "2027-01-18T10:00", "2027-01-18T19:59", "2027-01-18T20:00", None])
def test_the_live_run_and_the_simulator_agree(env, op, moment):
    if moment is None:                                                      # no schedule: both predicates are false
        expected = "else"
    else:
        hours.save(env.store, {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}})
        set_clock(env, moment)
        opened = "10:00" <= moment[-5:] < "20:00"
        expected = "branch" if opened is (op == "is_true") else "else"
    saved = env.store.get_state(hours.STATE_KEY)
    simulated = simulate(flow(op), {"now": env.clock()}, schedule=saved)
    publish(env, flow(op))
    say(env, "go", "m1")
    assert [label(m) for m in sent(env)] == [m["text"] for m in simulated["messages"]] == [expected]


def test_a_zone_the_server_has_lost_is_unknown(env):
    with env.store.tx() as c:
        env.store.set_state(c, hours.STATE_KEY, {**schedule(), "timezone": "Gone/Zone"})
    publish(env, flow("is_false"))
    say(env, "go", "m1")
    assert [label(m) for m in sent(env)] == ["else"] and run_row(env)["state"] == "waiting"


def test_every_visit_looks_at_the_clock_again(env):
    hours.save(env.store, {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}})
    set_clock(env, "2027-01-18T09:59")
    publish(env, flow())
    say(env, "go", "m1")
    env.clock.advance(60)
    payload = sent(env)[0]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, ts=int(env.clock() * 1000)))
    env.drain()
    assert [label(m) for m in sent(env)] == ["else", "branch"]


def test_a_delay_moves_the_clock_in_both(env):
    hours.save(env.store, {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}})
    set_clock(env, "2027-01-18T09:00")
    spec = flow()
    spec["nodes"]["start"]["next"] = "wait"
    spec["nodes"]["wait"] = {"type": "delay", "seconds": 3600, "next": "first"}
    simulated = simulate(spec, {"now": env.clock()}, schedule=env.store.get_state(hours.STATE_KEY))
    publish(env, spec)
    say(env, "go", "m1")
    env.run_for(3700, step=60)
    assert [label(m) for m in sent(env)] == [m["text"] for m in simulated["messages"]] == ["branch"]


def test_the_simulator_can_be_told_either_answer():
    plan = schedule(mon=[["10:00", "20:00"]])
    for opened, expected in ((True, "branch"), (False, "else")):
        for saved in (None, plan):
            result = simulate(flow(), {"now": at("2027-01-18T12:00"), "account": {"is_open": opened}}, schedule=saved)
            assert result["messages"][0]["text"] == expected
    assert simulate(flow("is_false"), {"account": {"is_open": False}})["messages"][0]["text"] == "branch"
    for bad in (None, [], {"is_open": 1}, {"is_open": None}, {"open": True}):
        with pytest.raises(ValidationError):
            simulate(flow(), {"account": bad})


def test_the_check_warns_about_hours_that_are_not_set():
    def found(spec, **kw):
        return [item for item in check(parse_spec(spec), **kw) if item["rule"] == "hours"]
    assert found(flow(), hours_set=False)[0]["level"] == "warn"
    assert found(flow(), hours_set=False, lang="ru")[0]["text"] != found(flow(), hours_set=False)[0]["text"]
    assert found(flow(), hours_set=True) == []
    other = graph_spec({"first": text_node("hi")})
    assert found(other, hours_set=False) == []


# ------------------------------------------------------------------------------------------------ the API
@contextlib.contextmanager
def running(env, scope="write"):
    srv = make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, origins=(), clock=env.clock,
                      routes=(*hours_routes(), *flow_routes()))
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    token = create_token(env.store, "test-" + scope, [scope], now=10.0)["token"]

    def call(method, target=PATH, payload=None, raw=None):
        body = raw if raw is not None else None if payload is None else json.dumps(payload).encode()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, target, body=body,
                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    call.url, call.token = f"http://127.0.0.1:{srv.server_address[1]}", token
    try:
        yield call
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_api_reads_saves_and_deletes(env):
    set_clock(env, "2027-01-18T12:00")
    body = {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}}
    with running(env) as call:
        assert call("GET") == (200, {"ok": True, "data": None})
        saved = {**hours.parse(body), "open_now": True}
        assert call("PUT", payload=body) == (200, {"ok": True, "data": saved})
        env.clock.t = at("2027-01-18T20:00")
        assert call("GET")[1]["data"] == {**saved, "open_now": False}
        assert call("DELETE") == (200, {"ok": True, "data": {"deleted": True}})
        assert call("DELETE")[1]["data"] == {"deleted": False}
        assert call("GET")[1]["data"] is None


def test_api_refuses_what_is_not_a_schedule(env):
    with running(env) as call:
        status, answer = call("PUT", payload={"timezone": "../x", "days": {"mon": [["10:00", "10:00"]], "x/y": []}})
        assert (status, answer["error"]["code"]) == (422, "invalid_hours")
        assert {item["path"] for item in answer["error"]["details"]} == {"/timezone", "/days/mon/0", "/days/x~1y"}
        for payload in ([], {}, "x"):
            assert call("PUT", payload=payload)[0] == 422
        assert call("PUT", raw=b"{")[0] == 400
        assert call("GET", PATH + "?day=mon")[0] == 422
        assert call("GET")[1]["data"] is None


def test_api_scopes(env):
    with running(env, "read") as call:
        assert call("GET")[0] == 200
        assert call("PUT", payload={"timezone": "UTC", "days": {}})[0] == 403
        assert call("DELETE")[0] == 403


def test_routes_of_the_real_server_include_the_hours():
    assert {(route.method, route.scope) for route in cli._control_routes() if route.path == PATH} == {
        ("GET", "read"), ("PUT", "write"), ("DELETE", "write")}


def test_api_simulation_uses_the_saved_hours(env):
    hours.save(env.store, {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}})
    publish(env, flow())
    with running(env) as call:
        for moment, expected in (("2027-01-18T12:00", "branch"), ("2027-01-18T21:00", "else")):
            inputs = {"now": at(moment)}
            for target, payload in (("/api/v1/flows/flow/simulate", inputs),
                                    ("/api/v1/flows/simulate", {"spec": flow(), "inputs": inputs})):
                assert call("POST", target, payload)[1]["data"]["messages"][0]["text"] == expected


def test_the_agent_walks_both_ways_and_hears_the_warning(env):
    publish(env, flow())
    with running(env) as call:
        agent = mcp.Tools(mcp.Api(call.url, call.token))
        assert "hours" in {item["rule"] for item in agent.check_flow("flow")["result"]}
        call("PUT", payload={"timezone": "UTC", "days": {}})
        assert "hours" not in {item["rule"] for item in agent.check_flow("flow")["result"]}
        assert agent.simulate_flow("flow", event="dm")["result"]["last_step"] == "yes"
        assert agent.simulate_flow("flow", event="dm", is_open=False)["result"]["last_step"] == "no"


def test_the_hours_stay_when_another_account_is_connected(env):
    hours.save(env.store, {"timezone": BERLIN, "days": {"mon": [["10:00", "20:00"]]}})
    erase_account(env.store, now=env.clock())
    assert env.store.get_state(hours.STATE_KEY)["timezone"] == BERLIN
