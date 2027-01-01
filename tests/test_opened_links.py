"""The condition link.<node>.<button>: a live run and the simulator give one answer; the validator, the advice, the agent."""
import copy
import threading

import pytest
from conftest import USER, feed, graph_spec, postback_env, publish, run_row, say, sent
from test_links import BASE, GUIDE, button, restart, rows, whatsapp

from dmtrigger import links, mcp
from dmtrigger.api import Route, json_ok, make_server
from dmtrigger.api_channel import CONNECTION_PATH
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import forget_older
from dmtrigger.flow_check import check
from dmtrigger.flow_spec import ValidationError, parse_draft, parse_spec
from dmtrigger.links import Links
from dmtrigger.runtime import simulate

HOUR = 3600


def text_node(text, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], **kw}


def asks(field="link.first.b1", op="is_false", yes="branch", no="else"):
    return {"type": "condition", "branches": [{"when": {"field": field, "op": op}, "next": yes}], "else": no}


def flow(op="is_false", *, url=GUIDE, pause=HOUR, **nodes):
    return graph_spec({
        "first": {**text_node("Here it is", next="wait"), "blocks": [
            {"type": "text", "text": "Here it is"}, {"type": "buttons", "buttons": [button(1, url)]}]},
        "wait": {"type": "delay", "seconds": pause, "next": "check"},
        "check": asks(op=op), "branch": text_node("branch"), "else": text_node("else"), **nodes})


def cards_flow(op):
    cards = [{"title": "Tea", "buttons": [button(1, GUIDE)]}, {"title": "Cup", "buttons": [button(2, GUIDE)]}]
    return flow(op, first={"type": "message", "next": "wait", "blocks": [{"type": "cards", "cards": cards}]},
                check=asks("link.first.b2", op))


def loop_flow(op="is_true"):
    """Sends the same button again and again, and asks after every time."""
    return flow(op, **{"else": {"type": "message", "blocks": [{"type": "text", "text": "else"}, {"type": "buttons", "buttons": [
        {"id": "again", "type": "postback", "title": "Again", "next": "first"}]}]}})


def said(messages):
    return [m.get("text") or m["attachment"]["payload"].get("text", "cards") for m in messages]


def click(e, link):
    Links(e.store, BASE).clicked(link["token"])


def simulated(e, spec, **inputs):
    return [m["text"] for m in simulate(spec, inputs, tracking=e.store.get_state(links.STATE_KEY))["messages"]]


@pytest.fixture
def tracked(env):
    restart(env)
    return env


# ------------------------------------------------------------------------------------------------ live and simulated
@pytest.mark.parametrize("build", [flow, cards_flow])
@pytest.mark.parametrize("op", ["is_true", "is_false"])
@pytest.mark.parametrize("opened", [True, False, None])
def test_the_live_run_and_the_simulator_agree(env, build, op, opened):
    """None: nothing is counted, so both predicates are false."""
    restart(env, track_links=opened is not None)
    publish(env, build(op))
    say(env, "go", "m1")
    if opened:
        click(env, rows(env)[-1])
    env.run_for(HOUR + 60, step=60)
    expected = "branch" if opened is not None and opened is (op == "is_true") else "else"
    key = "link.first.b1" if build is flow else "link.first.b2"
    listed = {"links": {key[5:]: True}} if opened else {}
    assert said(sent(env))[-1] == simulated(env, build(op), **listed)[-1] == expected
    assert run_row(env)["state"] == "done"


def test_the_other_link_of_the_message_does_not_count(tracked):
    publish(tracked, cards_flow("is_true"))
    say(tracked, "go", "m1")
    click(tracked, rows(tracked)[0])
    tracked.run_for(HOUR + 60, step=60)
    assert said(sent(tracked))[-1] == "else" == simulated(tracked, cards_flow("is_true"), links={"first.b1": True})[-1]


def test_an_opening_in_another_run_does_not_count(tracked):
    publish(tracked, flow("is_true"))
    say(tracked, "go", "m1")
    say(tracked, "go", "m2", user="20000000000000003")
    click(tracked, next(link for link in rows(tracked) if link["contact_id"] == USER))
    tracked.run_for(HOUR + 60, step=60)
    assert sorted(said(sent(tracked))[-2:]) == ["branch", "else"]


def test_a_link_opened_after_the_condition_changes_nothing(tracked):
    publish(tracked, flow())
    say(tracked, "go", "m1")
    tracked.run_for(HOUR + 60, step=60)
    before = said(sent(tracked))
    click(tracked, rows(tracked)[0])
    tracked.run_for(HOUR, step=60)
    assert said(sent(tracked)) == before and before[-1] == "branch" and rows(tracked)[0]["clicks"] == 1


@pytest.mark.parametrize("which", [0, 1])
def test_a_loop_that_sends_the_button_twice(tracked, which):
    e = tracked
    publish(e, loop_flow())
    say(e, "go", "m1")
    e.run_for(HOUR + 60, step=60)
    assert said(sent(e))[-1] == "else"
    payload = sent(e)[-1]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(e, postback_env(payload, ts=int(e.clock() * 1000)))
    e.drain()
    assert len(rows(e)) == 2 and rows(e)[0]["run_id"] == rows(e)[1]["run_id"]
    click(e, rows(e)[which])                                                # either message has the link
    e.run_for(HOUR + 60, step=60)
    assert said(sent(e))[-1] == "branch"
    assert simulated(e, loop_flow(), presses=["again"])[-1] == "else"
    assert simulated(e, loop_flow(), links={"first.b1": True})[-1] == "branch"


@pytest.mark.parametrize("op", ["is_true", "is_false"])
def test_a_message_that_was_not_sent(tracked, op):
    spec = flow(op)
    spec["nodes"]["start"]["next"] = "check"
    publish(tracked, spec)
    say(tracked, "go", "m1")
    assert said(sent(tracked)) == simulated(tracked, spec, links={"first.b1": True}) == ["else"]


def test_a_skipped_message_did_not_send_its_link(tracked):
    spec = flow()
    spec["nodes"]["first"]["when"] = {"source": "comment"}
    publish(tracked, spec)
    say(tracked, "go", "m1")
    tracked.run_for(HOUR + 60, step=60)
    assert said(sent(tracked)) == simulated(tracked, spec) == ["else"]


def test_a_link_that_stays_direct(tracked):
    spec = flow(url="https://stra\u00dfe.de/")                               # an address links.location refuses
    publish(tracked, spec)
    say(tracked, "go", "m1")
    tracked.run_for(HOUR + 60, step=60)
    assert rows(tracked) == [] and said(sent(tracked))[-1] == simulated(tracked, spec)[-1] == "else"


def test_a_link_our_address_does_not_fit_into(tmp_path):
    spec = flow(url="https://e.co/a", pause=0)
    spec["nodes"]["first"]["blocks"][0]["text"] = "\U0001f600" * 497        # the text of WhatsApp holds 1024 units
    bodies, found = whatsapp(tmp_path, spec)
    tracking = links.setting("https://bot.example.com/wa", 1024)
    assert found == [] and bodies[-1]["text"]["body"] == "else"
    assert simulate(spec, {}, tracking=tracking)["messages"][-1]["text"] == "else"
    assert simulate(spec, {})["messages"][-1]["text"] == "branch"


def test_the_setting_was_switched_off_while_the_person_waits(tracked):
    publish(tracked, flow("is_true"))
    say(tracked, "go", "m1")
    restart(tracked, track_links=False)
    click(tracked, rows(tracked)[0])                                        # links sent before are still counted
    tracked.run_for(HOUR + 60, step=60)
    assert said(sent(tracked))[-1] == "branch"


def test_links_that_were_forgotten_are_unknown(tracked):
    spec = flow(branch={"type": "end"}, **{"else": {"type": "action", "actions": [{"type": "set_optin"}], "next": "end"}})
    publish(tracked, spec)
    say(tracked, "go", "m1")
    forget_older(tracked.store, tracked.clock() + 1)
    assert rows(tracked)[0]["run_id"] is None
    tracked.run_for(HOUR + 60, step=60)
    visited = {row["node_id"] for row in tracked.store.q("SELECT node_id FROM events WHERE type='node_visited'")}
    assert "else" in visited and "branch" not in visited


# ------------------------------------------------------------------------------------------------ inputs of the simulator
def test_inputs_of_the_simulator():
    assert simulate(flow(), {"links": {"first.b1": False}})["messages"][-1]["text"] == "branch"
    for given, expected in (({}, "else"), ({"first.b1": False}, "branch"), ({"first.b1": True}, "else")):
        assert simulate(flow(), {"links": given}, tracking=None)["messages"][-1]["text"] == expected
    for bad in (None, [], {"first.b1": 1}, {"first.b1": None}, {"b1": True}, {"wait.b1": True}, {"first.b9": True}):
        with pytest.raises(ValidationError) as error:
            simulate(flow(), {"links": bad})
        assert [item["path"] for item in error.value.errors] == ["/links"]


# ------------------------------------------------------------------------------------------------ the validator
@pytest.mark.parametrize("field", ["link.", "link.first", "link.first.", "link.b1", "link.first.b9", "link.gone.b1",
                                   "link.first.b1.x", "link.first.b1\n", "link.first.more", "link.wait.b1"])
def test_the_button_has_to_exist(field):
    spec = flow(check=asks(field))
    spec["nodes"]["first"]["blocks"][1]["buttons"].append({"id": "more", "type": "postback", "title": "More", "next": "end"})
    with pytest.raises(ValidationError, match="no such link button"):
        parse_spec(spec)
    _, issues = parse_draft(spec)
    assert [(item["path"], item["blocking"]) for item in issues] == [("/nodes/check/branches/0/when/field", True)]


def test_buttons_with_one_id_in_two_messages():
    spec = flow(other={**copy.deepcopy(flow()["nodes"]["first"]), "next": "end"}, check=asks("link.other.b1"))
    parse_spec(spec)
    assert simulate(spec, {"links": {"first.b1": True}})["messages"][-1]["text"] == "else"      # `other` was not sent


def test_conditions_only_and_two_operators():
    parse_spec(flow()), parse_spec(cards_flow("is_true"))
    spec = flow()
    spec["nodes"]["else"]["blocks"][0]["text"] = "{{link.first.b1}}"
    with pytest.raises(ValidationError, match="unsupported template path"):
        parse_spec(spec)
    for when in ({"op": "exists"}, {"op": "eq", "value": True}):
        spec = flow()
        spec["nodes"]["check"]["branches"][0]["when"] = {"field": "link.first.b1", **when}
        with pytest.raises(ValidationError, match="takes only"):
            parse_draft(spec)


@pytest.mark.parametrize("broken", [None, [], {"type": "message"}, {"type": "message", "blocks": None},
                                    {"type": "message", "blocks": [None, {"type": "cards", "cards": [None, {"buttons": [3]}]}]}])
def test_a_malformed_message_is_an_error_and_no_crash(broken):
    with pytest.raises(ValidationError):
        parse_draft(flow(first=broken))


# ------------------------------------------------------------------------------------------------ the advice
def rules(spec, **kw):
    return {item["rule"]: item for item in check(spec, **kw)}


def test_advice_about_links_that_are_not_counted():
    spec = parse_spec(flow())
    assert rules(spec, links_counted=False)["links"]["level"] == "warn" and "links" not in rules(spec)
    assert rules(spec, links_counted=False)["links"]["text"] != rules(spec, links_counted=False, lang="ru")["links"]["text"]
    assert "links" not in rules(parse_spec(graph_spec({"first": text_node("hi")})), links_counted=False)


def test_advice_about_a_missing_pause():
    assert "at_once" not in rules(parse_spec(flow()))
    assert "check" in rules(parse_spec(flow(pause=0)))["at_once"]["text"]
    direct = flow()
    direct["nodes"]["first"]["next"] = "note"
    direct["nodes"]["note"] = {"type": "action", "actions": [{"type": "set_optin"}], "next": "check"}
    assert "at_once" in rules(parse_spec(direct))
    until = flow(wait={"type": "delay", "until": "2030-01-01T00:00:00Z", "next": "check"})
    assert "at_once" not in rules(parse_spec(until))
    assert "at_once" not in rules(parse_spec(loop_flow()))
    tapped = flow()
    tapped["nodes"]["first"]["blocks"][1]["buttons"].append({"id": "done", "type": "postback", "title": "Done", "next": "check"})
    tapped["nodes"]["first"].pop("next")
    assert "at_once" not in rules(parse_spec(tapped))
    draft, _ = parse_draft(flow(check=asks("link."), pause=0))
    assert "at_once" not in rules(draft)


# ------------------------------------------------------------------------------------------------ the API and the agent
def test_the_api_and_the_agent(tracked):
    def connection(req):
        return json_ok({"track_links": tracked.acc.counts_links})
    srv = make_server("127.0.0.1", 0, store=tracked.store, wake=lambda: None, clock=tracked.clock,
                      routes=(*flow_routes(), Route("GET", CONNECTION_PATH, "read", connection)))
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        token = create_token(tracked.store, "agent", ["read"], now=1.0)["token"]
        api = mcp.Api(f"http://127.0.0.1:{srv.server_address[1]}", token)
        agent = mcp.Tools(api)
        publish(tracked, flow())
        assert agent.simulate_flow("flow", event="dm")["result"]["last_step"] == "branch"
        assert agent.simulate_flow("flow", event="dm", opened=["first.b1"])["result"]["last_step"] == "else"
        answer = mcp.handle(agent, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "simulate_flow", "arguments": {"id": "flow", "opened": ["nope"]}}})["result"]
        assert answer["isError"] and "/links" in answer["content"][0]["text"]
        for counted, expected in ((True, "branch"), (False, "else")):
            restart(tracked, track_links=counted)
            assert ("links" in {item["rule"] for item in agent.check_flow("flow")["result"]}) is not counted
            for path, body in (("/api/v1/flows/flow/simulate", {}), ("/api/v1/flows/simulate", {"spec": flow(), "inputs": {}})):
                assert api("POST", path, body)["messages"][-1]["text"] == expected
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)
