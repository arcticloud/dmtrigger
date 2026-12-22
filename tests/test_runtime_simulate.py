"""Tests for the FlowSpec simulator: input handling and the simulation loop."""
import sys

import pytest

from dmtrigger.flow_spec import ValidationError
from dmtrigger.runtime import _STEP_CAP, _simulation_context, simulate

SPEC = {"schema": 1, "id": "t", "name": "t", "entry": "start",
        "variables": {"v": 1}, "nodes": {"start": {"type": "end"}}}


def build(inputs):
    return _simulation_context(SPEC, inputs)


class TestDefaultsAndShapes:
    def test_empty_inputs_defaults(self):
        ctx, seed, now, presses = build({})
        assert ctx == {"contact": {}, "field": {}, "flow": {"v": 1},
                       "message": {"text": ""}, "trigger": {"media_id": ""},
                       "source": "dm", "private_reply_pending": False}
        assert seed == 0
        assert now == 0
        assert presses == []

    def test_full_inputs(self):
        ctx, seed, now, presses = build({
            "contact": {"username": "nick"}, "fields": {"n": 5},
            "event": {"type": "comment", "text": "гайд", "media_id": "m1"},
            "seed": 42, "now": 1766227200.5, "presses": ["get", "open"]})
        assert ctx["contact"] == {"username": "nick"}
        assert ctx["field"] == {"n": 5}
        assert ctx["flow"] == {"v": 1}
        assert ctx["message"] == {"text": "гайд"}
        assert ctx["trigger"] == {"media_id": "m1"}
        assert ctx["source"] == "comment"
        assert ctx["private_reply_pending"] is True
        assert seed == 42
        assert now == 1766227200.5
        assert presses == ["get", "open"]

    def test_canonical_event_types_accepted(self):
        for t in ("comment", "dm", "postback", "story_reply", "story_mention",
                  "external_event", "tag_added", "field_changed",
                  "welcome", "default_reply"):
            _, _, _, _ = build({"event": {"type": t}})
        for t in ("comment", "dm", "postback"):
            ctx = build({"event": {"type": t}})[0]
            assert ctx["source"] == t

    def test_all_event_types_set_pending_only_for_comment(self):
        pending = {t: build({"event": {"type": t}})[0]["private_reply_pending"]
                   for t in ("comment", "dm", "postback", "story_reply",
                             "story_mention", "external_event", "tag_added",
                             "field_changed", "welcome", "default_reply")}
        assert pending == {"comment": True} | {k: False for k in pending if k != "comment"}

    def test_none_containers_are_invalid_when_supplied(self):
        # explicitly supplied null is invalid per schema; absent means empty
        for key in ("contact", "fields", "event"):
            with pytest.raises(ValidationError) as ei:
                build({key: None})
            assert any(e["path"] == f"/{key}" for e in ei.value.errors)
        ctx, _, _, _ = build({})
        assert ctx["contact"] == {}
        assert ctx["field"] == {}
        assert ctx["source"] == "dm"
        assert ctx["private_reply_pending"] is False


class TestValidation:
    def test_unknown_top_level_key_rejected_with_pointer(self):
        with pytest.raises(ValidationError) as ei:
            build({"bogus": 1})
        paths = {e["path"] for e in ei.value.errors}
        assert "/bogus" in paths or "" in paths

    def test_non_object_containers_rejected(self):
        for key in ("contact", "fields", "event"):
            with pytest.raises(ValidationError) as ei:
                build({key: [1]})
            assert any(e["path"] == f"/{key}" for e in ei.value.errors)

    def test_bool_seed_rejected(self):
        with pytest.raises(ValidationError) as ei:
            build({"seed": True})
        assert any(e["path"] == "/seed" for e in ei.value.errors)

    def test_non_integer_seed_rejected(self):
        for bad in (1.5, "7", None):
            with pytest.raises(ValidationError):
                build({"seed": bad})

    def test_nan_and_out_of_range_now_rejected(self):
        for bad in (float("nan"), float("inf"), -float("inf"), 10 ** 400, "t"):
            with pytest.raises(ValidationError) as ei:
                build({"now": bad})
            assert any(e["path"] == "/now" for e in ei.value.errors)

    def test_int_now_within_range_accepted(self):
        _, _, now, _ = build({"now": 1766227200})
        assert now == 1766227200.0

    def test_bad_presses_rejected(self):
        for bad in (["ok", 1], "get", [{"id": "get"}], [True]):
            with pytest.raises(ValidationError) as ei:
                build({"presses": bad})
            assert any(e["path"] == "/presses" for e in ei.value.errors)

    def test_bad_event_type_rejected(self):
        for bad in ("comment_like", "", 7, None):
            with pytest.raises(ValidationError) as ei:
                build({"event": {"type": bad}})
            assert any(e["path"] in ("/event/type", "/event") for e in ei.value.errors)

    def test_non_json_values_inside_containers_rejected(self):
        with pytest.raises(ValidationError):
            build({"fields": {"v": float("nan")}})
        with pytest.raises(ValidationError):
            build({"contact": {"name": b"bytes"}})
        with pytest.raises(ValidationError):
            build({"fields": {"v": {1, 2}}})

    def test_lone_surrogates_rejected(self):
        with pytest.raises(ValidationError):
            build({"fields": {"s": "bad \ud800"}})


class TestPurity:
    def test_inputs_and_spec_not_mutated(self):
        import copy
        inputs = {"contact": {"username": "nick"}, "fields": {"n": 5},
                  "event": {"type": "comment", "text": "гайд", "media_id": "m1"},
                  "seed": 3, "now": 100.0, "presses": ["get"]}
        snap_inputs = copy.deepcopy(inputs)
        snap_spec = copy.deepcopy(SPEC)
        ctx, seed, now, presses = build(inputs)
        assert inputs == snap_inputs
        assert SPEC == snap_spec
        ctx["field"]["n"] = 999
        ctx["contact"]["username"] = "changed"
        ctx["flow"]["v"] = 999
        assert inputs["fields"]["n"] == 5
        assert inputs["contact"]["username"] == "nick"
        assert SPEC["variables"]["v"] == 1


def gaid_spec():
    """The documented example: comment -> wait -> press -> guide."""
    return {
        "schema": 1, "id": "gaid", "name": "Гайд", "entry": "start",
        "variables": {}, "triggers": [],
        "nodes": {
            "start": {"type": "start", "next": "greet"},
            "greet": {"type": "message", "blocks": [
                {"type": "text", "text": "Привет, {{contact.username}}!"},
                {"type": "buttons", "buttons": [
                    {"id": "get", "type": "postback", "title": "Получить",
                     "next": "press"}]}],
                "next": "reply"},
            "reply": {"type": "message", "delivery": "comment_reply",
                      "when": {"source": "comment"},
                      "blocks": [{"type": "text", "text": "Отправил в директ"}],
                      "next": "end"},
            "press": {"type": "delay", "seconds": 5, "next": "material"},
            "material": {"type": "message", "blocks": [
                {"type": "text", "text": "Вот гайд."},
                {"type": "buttons", "buttons": [
                    {"id": "open", "type": "url", "title": "Открыть",
                     "url": "https://example.com/guide"}]}],
                "next": "end"},
            "end": {"type": "end"},
        },
    }


def comment_inputs(presses=None, now=1000.0, seed=5):
    return {"contact": {"username": "nick"},
            "event": {"type": "comment", "text": "гайд", "media_id": "m1"},
            "seed": seed, "now": now, "presses": presses or []}


class TestSimulateLoop:
    def test_gaid_comment_wait_press_guide(self):
        out = simulate(gaid_spec(), comment_inputs(presses=["get"]))
        assert out["state"] == "done"
        deliveries = [m["delivery"] for m in out["messages"]]
        assert deliveries == ["private_reply", "comment_reply", "dm"]
        assert out["messages"][0]["text"].startswith("Привет, nick")
        assert out["messages"][2]["text"] == "Вот гайд."
        # virtual clock: press delay of 5 s advances the material time
        assert out["messages"][0]["at"] == 1000.0
        assert out["messages"][2]["at"] == 1005.0
        # trace: every visited node, postback press included
        ids = [t["node_id"] for t in out["trace"]]
        assert ids == ["start", "greet", "reply", "press", "material", "end"]
        states = [t["state"] for t in out["trace"]]
        assert states[-1] == "done"

    def test_no_press_leaves_waiting(self):
        out = simulate(gaid_spec(), comment_inputs(presses=[]))
        assert out["state"] == "waiting"
        assert [m["delivery"] for m in out["messages"]] == ["private_reply",
                                                            "comment_reply"]
        waiting = [item["node_id"] for item in out["trace"] if item["state"] == "waiting"]
        assert waiting == ["greet"]

    def test_bad_press_fails_deterministically(self):
        out = simulate(gaid_spec(), comment_inputs(presses=["nope"]))
        assert out["state"] == "failed"
        assert [item["node_id"] for item in out["trace"] if item["state"] == "failed"] == ["greet"]

    def test_seed_repeatability(self):
        spec = gaid_spec()
        spec["nodes"]["pick"] = {"type": "randomizer", "variants": [
            {"weight": 1, "next": "greet"}, {"weight": 1, "next": "reply"}]}
        a = simulate(spec, comment_inputs(presses=["get"], seed=11))
        b = simulate(spec, comment_inputs(presses=["get"], seed=11))
        assert a == b

    def test_virtual_delay_and_now(self):
        spec = gaid_spec()
        out = simulate(spec, comment_inputs(presses=["get"], now=1766227200.0))
        assert out["messages"][2]["at"] == 1766227205.0
        delay_trace = [t for t in out["trace"] if t["type"] == "delay"]
        assert delay_trace and delay_trace[0]["at"] == 1766227205.0
        assert delay_trace[0]["state"] == "delayed"

    def test_actions_isolated_local_fields(self):
        spec = gaid_spec()
        spec["nodes"]["act"] = {
            "type": "action", "next": "material",
            "actions": [{"type": "set_field", "field": "score", "value": 7},
                        {"type": "unset_field", "field": "old"},
                        {"type": "http_request", "url": "https://example.com",
                         "method": "GET"},
                        {"type": "notify_admin", "text": "look"}]}
        spec["nodes"]["greet"]["blocks"][1]["buttons"][0]["next"] = "act"
        spec["nodes"]["press"]["next"] = "act"
        inputs = comment_inputs(presses=["get"])
        inputs["fields"] = {"old": 1}
        out = simulate(spec, inputs)
        assert out["state"] == "done"
        act_trace = [t for t in out["trace"] if t["node_id"] == "act"]
        assert len(act_trace) == 1 and act_trace[0]["type"] == "action"
        assert inputs["fields"] == {"old": 1}      # untouched: local map only

    def test_condition_sees_local_field_updates(self):
        spec = gaid_spec()
        spec["nodes"]["act"] = {
            "type": "action", "next": "cond",
            "actions": [{"type": "set_field", "field": "score", "value": 9}]}
        spec["nodes"]["cond"] = {
            "type": "condition", "else": "material",
            "branches": [{"when": {"field": "field.score", "op": "gte", "value": 5},
                          "next": "material"}]}
        spec["nodes"]["press"]["next"] = "act"
        out = simulate(spec, comment_inputs(presses=["get"]))
        ids = [t["node_id"] for t in out["trace"]]
        assert ids == ["start", "greet", "reply", "press", "act", "cond",
                       "material", "end"]

    def test_loop_terminated_by_step_cap(self):
        # a cycle over a postback edge is legal by the schema; the cap bounds it
        spec = gaid_spec()
        spec["nodes"]["material"]["blocks"] = [
            {"type": "text", "text": "снова"},
            {"type": "buttons", "buttons": [
                {"id": "again", "type": "postback", "title": "Ещё",
                 "next": "press"}]}]
        spec["nodes"]["material"]["next"] = "end"
        presses = ["get"] + ["again"] * 200
        out = simulate(spec, comment_inputs(presses=presses))
        assert out["state"] == "failed"
        assert len(out["trace"]) == _STEP_CAP

    def test_delay_past_supported_date_fails_cleanly(self):
        spec = gaid_spec()
        spec["nodes"]["press"]["seconds"] = 604800
        # the last instant the RFC 3339 formatter can represent: year 3001 on Windows, 9999 elsewhere
        last = 32536850399.0 if sys.platform == "win32" else 253402300799.0
        out = simulate(spec, comment_inputs(presses=["get"], now=last))
        assert out["state"] == "failed"
        assert out["trace"][-1]["state"] == "failed"

    def test_dm_flow_skips_public_reply(self):
        out = simulate(gaid_spec(), {
            "contact": {"username": "nick"},
            "event": {"type": "dm", "text": "гайд"},
            "seed": 5, "now": 1000.0, "presses": ["get"]})
        assert out["state"] == "done"
        assert [m["delivery"] for m in out["messages"]] == ["dm", "dm"]
        # the comment-only public reply node produced no message

    def test_private_reply_pending_cleared_after_first(self):
        spec = gaid_spec()
        spec["nodes"]["greet"]["blocks"] = [
            {"type": "text", "text": "первый"},
            {"type": "buttons", "buttons": [
                {"id": "get", "type": "postback", "title": "Получить",
                 "next": "press"}]}]
        out = simulate(spec, comment_inputs(presses=["get"]))
        assert out["messages"][0]["delivery"] == "private_reply"
        assert out["messages"][2]["delivery"] == "dm"   # pending cleared

    def test_spec_and_inputs_not_mutated_by_simulate(self):
        import copy
        spec = gaid_spec()
        inputs = comment_inputs(presses=["get"])
        snap_spec, snap_inputs = copy.deepcopy(spec), copy.deepcopy(inputs)
        simulate(spec, inputs)
        assert spec == snap_spec
        assert inputs == snap_inputs

    def test_malformed_spec_raises_validation(self):
        bad = gaid_spec()
        bad["nodes"]["greet"]["blocks"] = "oops"
        with pytest.raises(ValidationError):
            simulate(bad, comment_inputs())

    def test_trace_fields_exact(self):
        out = simulate(gaid_spec(), comment_inputs(presses=["get"]))
        for item in out["trace"]:
            assert set(item) == {"node_id", "type", "at", "state"}
        for m in out["messages"]:
            assert set(m) == {"node_id", "at", "delivery", "text", "buttons"}
        assert set(out) == {"state", "trace", "messages"}
