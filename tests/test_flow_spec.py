"""FlowSpec v1 parser: validation, round-trips, limits, cycles and the legacy compiler."""
import copy
import json
import random
from pathlib import Path

import pytest

from dmtrigger.demo import demo_flows
from dmtrigger.flow_spec import (ValidationError, compile_word, dump_spec, load_spec, parse_draft, parse_spec,
                            MAX_NODES, MAX_TRIGGERS)
from dmtrigger.texts import Button, WordSpec


def spec(**over):
    doc = {
        "schema": 1, "id": "gaid", "name": "Гайд", "entry": "start", "variables": {},
        "triggers": [{"id": "comment", "type": "comment_keyword",
                      "match": {"whole_word": ["гайд"]}}],
        "nodes": {
            "start": {"type": "start", "next": "greet"},
            "greet": {"type": "message", "next": "end", "blocks": [
                {"type": "text", "text": "Привет, {{contact.username}}!"},
                {"type": "buttons", "buttons": [{"id": "ok", "type": "postback", "title": "OK", "next": "end"}]}]},
            "end": {"type": "end"}}}
    doc.update(over)
    return doc


def errors_of(doc):
    try:
        parse_spec(doc)
    except ValidationError as e:
        return {(x["path"], x["message"]) for x in e.errors}
    return set()


def paths_of(doc):
    return {p for p, _ in errors_of(doc)}


# ------------------------------------------------------------------ happy paths

def test_minimal_document_and_defaults():
    doc = spec()
    doc.pop("triggers")
    doc.pop("variables")
    out = parse_spec(doc)
    assert out["triggers"] == [] and out["variables"] == {}
    assert out["nodes"]["greet"]["blocks"][0]["text"].startswith("Привет")


def test_full_feature_document():
    doc = spec(
        variables={"src": "reel"},
        triggers=[
            {"id": "c", "type": "comment_keyword",
             "match": {"whole_word": ["гайд", "гайды"], "exclude": ["спам"],
                       "media_ids": ["m1"], "first_comment_per_user_per_post": True,
                       "cooldown_s": 60}},
            {"id": "d", "type": "dm_keyword", "match": {"contains": ["гайд"]}},
            {"id": "s", "type": "story_reply", "match": {"starts_with": ["привет"]}},
            {"id": "w", "type": "welcome"},
            {"id": "df", "type": "default_reply", "match": {"cooldown_s": 0}},
            {"id": "pb", "type": "postback", "match": {"payload": "menu"}},
            {"id": "ex", "type": "external_event", "match": {"name": "payment"}},
            {"id": "tg", "type": "tag_added", "match": {"tag": "vip"}},
            {"id": "fc", "type": "field_changed", "match": {"field": "level"}},
        ],
        nodes={
            "start": {"type": "start", "next": "branch", "ui": {"x": 1.5, "y": -2}},
            "branch": {"type": "condition", "branches": [
                {"when": {"field": "contact.username", "op": "eq", "value": "ada"}, "next": "rnd"},
                {"when": {"field": "field.score", "op": "gte", "value": 5}, "next": "wait"},
                {"when": {"field": "flow.src", "op": "exists"}, "next": "act"},
                {"when": {"field": "message.text", "op": "contains", "value": "гайд"}, "next": "go"},
                {"when": {"field": "trigger.media_id", "op": "in", "value": ["m1"]}, "next": "tm"},
            ], "else": "greet"},
            "rnd": {"type": "randomizer", "variants": [{"weight": 2, "next": "greet"},
                                                       {"weight": 1, "next": "go"}]},
            "wait": {"type": "delay", "seconds": 30, "next": "greet"},
            "tm": {"type": "delay", "until": "2026-12-24T12:00:00Z", "next": "greet"},
            "act": {"type": "action", "actions": [
                {"type": "add_tag", "tag": "vip"},
                {"type": "set_field", "field": "level", "value": 2},
                {"type": "set_field", "field": "note", "value": None},
                {"type": "set_optin"},
                {"type": "start_flow", "flow_id": "other"},
                {"type": "subscribe_sequence", "sequence": "tips"},
                {"type": "http_request", "url": "https://api.example.com/hook", "method": "POST",
                 "body": {"k": 1}, "response_map": {"level": ["data", "level"]}},
                {"type": "notify_admin", "text": "готово: {{now}}"},
                {"type": "pause_automation", "seconds": 60},
                {"type": "resume_automation"},
                {"type": "assign_thread", "assignee": None},
                {"type": "set_thread_status", "status": "open"},
            ], "next": "greet"},
            "go": {"type": "goto", "target": "greet"},
            "greet": {"type": "message", "delivery": "auto", "channel": "instagram",
                      "when": {"source": "dm"}, "next": "end", "blocks": [
                {"type": "text", "text": "Привет! {{field.level}}"},
                {"type": "buttons", "buttons": [
                    {"id": "b1", "type": "postback", "title": "Ещё", "next": "end"},
                    {"id": "b2", "type": "url", "title": "Сайт", "url": "https://example.com"}]}]},
            "end": {"type": "end"}})
    assert parse_spec(doc)["id"] == "gaid"


# ------------------------------------------------------------------ invalid docs

def test_bad_schema_id_name_entry():
    assert "/schema" in paths_of(spec(schema=2))
    assert "/schema" in paths_of(spec(schema=True))
    assert "/id" in paths_of(spec(id="плохой id с пробелами!"))
    assert "/id" in paths_of(spec(id="x" * 41))
    assert "/name" in paths_of(spec(name="   "))
    assert "/name" in paths_of(spec(name="ы" * 121))
    assert "/entry" in paths_of(spec(entry="nope"))
    assert "/entry" in paths_of(spec(entry="end"))          # entry must be the start node
    assert any(p == "/nodes" and "start" in m for p, m in errors_of(
        spec(nodes={"start": {"type": "start", "next": "start"},
                    "s2": {"type": "start", "next": "s2"}, "end": {"type": "end"},
                    "greet": {"type": "message", "next": "end",
                              "blocks": [{"type": "text", "text": "x"}]},
                    "greet2": {"type": "message", "next": "end",
                               "blocks": [{"type": "text", "text": "x"}]},
                    "greet3": {"type": "message", "next": "end",
                               "blocks": [{"type": "text", "text": "x"}]}})))


def test_unknown_fields_and_types():
    assert "/nodes/greet/bogus" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "blocks": [{"type": "text", "text": "x"}],
                                     "bogus": 1}}))
    assert "/nodes/greet/type" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "ai", "next": "end"}}))
    # a non-string type discriminator (JSON array or object) is a validation
    # error, not a TypeError from membership tests on unhashable values
    assert "/nodes/greet/type" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": ["ai"], "next": "end"}}))
    assert "/nodes/greet/type" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": {"name": "ai"}, "next": "end"}}))
    assert "/nodes/greet/blocks/0/extra" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "blocks": [{"type": "text", "text": "x", "extra": 1}]}}))
    assert "/nodes/greet/when2" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "blocks": [{"type": "text", "text": "x"}],
                                     "when2": {}}}))
    assert "/surprise" in paths_of(spec(surprise=1))          # top-level unknown field


def test_nonfinite_numbers_everywhere():
    bad = spec()
    bad["nodes"]["greet"]["ui"] = {"x": float("nan"), "y": 0.0}
    assert "/nodes/greet/ui/x" in paths_of(bad)
    bad2 = spec(variables={"a": float("inf")})
    assert "/variables/a" in paths_of(bad2)


def test_missing_required_fields():
    assert any(p == "/nodes/greet/blocks" and "at least one block" in m
              for p, m in errors_of(spec(nodes={
                  **spec()["nodes"], "greet": {"type": "message", "next": "end", "blocks": []}})))
    assert any(p == "/nodes/greet/blocks" for p in paths_of(spec(nodes={
        **spec()["nodes"],
        "greet": {"type": "message", "next": "end",
                  "blocks": [{"type": "text", "text": "x"}, {"type": "text", "text": "y"}]}})))


def test_dangling_references_report_pointer_paths():
    d = spec()
    d["nodes"]["greet"]["next"] = "ghost"
    assert ("/nodes/greet/next", "unknown node 'ghost'") in errors_of(d)
    d = spec()
    d["nodes"]["greet"]["blocks"] = [
        {"type": "text", "text": "x"},
        {"type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "Три", "next": "ghost"}]}]
    assert "/nodes/greet/blocks/1/buttons/0/next" in paths_of(d)


def test_button_rules():
    base = {"type": "text", "text": "x"}

    def greet_with(buttons):
        return spec(nodes={
            **spec()["nodes"],
            "greet": {"type": "message", "next": "end",
                      "blocks": [base, {"type": "buttons", "buttons": buttons}]}})

    four = [{"id": "b", "type": "postback", "title": "Один", "next": "end"},
             {"id": "b", "type": "url", "title": "Два", "url": "https://e.com"},
             {"id": "c", "type": "url", "title": "Три", "url": "https://e.com"},
             {"id": "d", "type": "url", "title": "Четыре", "url": "https://e.com"}]
    assert "/nodes/greet/blocks/1/buttons" in paths_of(greet_with(four))
    errs = errors_of(greet_with([{"id": "b", "type": "postback",
                                  "title": "Слишком длинная кнопка!", "next": "end"}]))
    assert any(p.endswith("/title") and "20" in m for p, m in errs)
    assert "/nodes/greet/blocks/1/buttons/0/id" in paths_of(
        greet_with([{"id": "b b", "type": "postback", "title": "Ок", "next": "end"}]))
    assert any(p.endswith("/type") for p in paths_of(
        greet_with([{"id": "b", "type": "web_url", "title": "Ок", "url": "https://e.com"}])))
    for url in ("http://example.com", "https://user:pw@example.com", "example.com",
                "https://example.com/{{contact.username}}"):
        assert any("/url" in p for p in paths_of(
            greet_with([{"id": "b", "type": "url", "title": "Ок", "url": url}]))), url


def test_duplicate_button_ids_and_trigger_ids():
    assert any("duplicate" in m for p, m in errors_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end", "blocks": [
            {"type": "text", "text": "x"},
            {"type": "buttons", "buttons": [
                {"id": "b", "type": "postback", "title": "Один", "next": "end"},
                {"id": "b", "type": "url", "title": "Два", "url": "https://e.com"}]}]}})))
    assert any("duplicate" in m for p, m in errors_of(spec(triggers=[
        {"id": "t", "type": "dm_keyword"}, {"id": "t", "type": "dm_keyword"}])))


def test_delay_rules():
    for bad_nodes in ({"type": "delay", "next": "end"},                       # neither
                      {"type": "delay", "seconds": 5, "until": "2026-01-01T00:00:00Z", "next": "end"},
                      {"type": "delay", "seconds": -1, "next": "end"},
                      {"type": "delay", "seconds": 604801, "next": "end"},
                      {"type": "delay", "seconds": 1.5, "next": "end"},
                      {"type": "delay", "until": "2026-13-01T00:00:00Z", "next": "end"},
                      {"type": "delay", "until": "2026-01-01T00:00:00+02:00", "next": "end"},
                      {"type": "delay", "until": "2026-01-01 00:00:00Z", "next": "end"}):
        assert errors_of(spec(nodes={**spec()["nodes"], "wait": bad_nodes,
                                    "start": {"type": "start", "next": "wait"}})), bad_nodes


def test_randomizer_weights():
    for variants in ([{"weight": 0, "next": "end"}], [{"weight": -1, "next": "end"}],
                     [{"weight": 1.5, "next": "end"}], [{"next": "end"}], []):
        assert errors_of(spec(nodes={**spec()["nodes"], "start": {"type": "start", "next": "rnd"},
                                     "rnd": {"type": "randomizer", "variants": variants}}))
    assert errors_of(spec(nodes={**spec()["nodes"], "start": {"type": "start", "next": "rnd"},
                                "rnd": {"type": "randomizer", "variants": [
                                    {"weight": 600000, "next": "greet"},
                                    {"weight": 500000, "next": "end"}]}}))


def test_action_rules():
    for actions in ({"type": "add_tag"}, {"type": "add_tag", "tag": ""},
                    {"type": "set_field", "field": "x", "value": float("inf")},
                    {"type": "http_request", "url": "http://e.com", "method": "GET"},
                    {"type": "http_request", "url": "https://e.com", "method": "PUT"},
                    {"type": "http_request", "url": "https://user@e.com", "method": "POST"},
                    {"type": "set_thread_status", "status": "bogus"},
                    {"type": "notify_admin", "text": "{{contact.bogus}}"},
                    {"type": "pause_automation", "seconds": 0},
                    {"type": "unknown_action"}):
        assert errors_of(spec(nodes={**spec()["nodes"],
                                     "act": {"type": "action", "actions": [actions], "next": "end"},
                                     "start": {"type": "start", "next": "act"}})), actions


def test_trigger_rules():
    for trig in ({"id": "x", "type": "bogus"},
                 {"id": "x", "type": "postback", "match": {"payload": "dmtrigger2:1:n:nonce"}},
                 {"id": "x", "type": "postback", "match": {"payload": "dmtrigger:5:g:abc"}},
                 {"id": "x", "type": "postback", "match": {}},
                 {"id": "x", "type": "external_event", "match": {}},
                 {"id": "x", "type": "tag_added", "match": {}},
                 {"id": "x", "type": "field_changed", "match": {}},
                 {"id": "x", "type": "dm_keyword", "match": {"bogus": 1}},
                 {"id": "x", "type": "dm_keyword", "match": {"cooldown_s": 604801}},
                 {"id": "x", "type": "dm_keyword", "match": {"cooldown_s": -1}},
                 {"id": "x", "type": "dm_keyword", "match": {"media_ids": ["m"]}},  # comment-only
                 {"id": "x", "type": "dm_keyword", "match": {"whole_word": [1]}},
                 {"id": "x", "type": "comment_keyword", "match": {"whole_word": "гайд"}}):
        assert errors_of(spec(triggers=[trig])), trig


def test_text_limits():
    # plain DM over 1000 UTF-8 bytes
    assert errors_of(spec(nodes={**spec()["nodes"], "greet": {
        "type": "message", "next": "end",
        "blocks": [{"type": "text", "text": "ы" * 501}]}}))
    # with buttons the cap is 640 characters
    assert errors_of(spec(nodes={**spec()["nodes"], "greet": {
        "type": "message", "next": "end", "blocks": [
            {"type": "text", "text": "ы" * 641},
            {"type": "buttons", "buttons": [
                {"id": "b", "type": "url", "title": "Ок", "url": "https://e.com"}]}]}}))
    # a comment reply is capped at 2200
    assert not errors_of(spec(nodes={**spec()["nodes"], "greet": {
        "type": "message", "next": "end", "delivery": "comment_reply",
        "blocks": [{"type": "text", "text": "ы" * 1100}]}}))
    assert errors_of(spec(nodes={**spec()["nodes"], "greet": {
        "type": "message", "next": "end", "delivery": "comment_reply",
        "blocks": [{"type": "text", "text": "ы" * 2201}]}}))
    # buttons on a public reply
    assert errors_of(spec(nodes={**spec()["nodes"], "greet": {
        "type": "message", "next": "end", "delivery": "comment_reply", "blocks": [
            {"type": "text", "text": "x"},
            {"type": "buttons", "buttons": [
                {"id": "b", "type": "url", "title": "Ок", "url": "https://e.com"}]}]}}))


def test_template_paths():
    for good in ("{{contact.username}}", "{{field.x}}", "{{flow.k-1}}", "{{now}}",
                 "{{message.text}}", "{{trigger.media_id}}", "{{contact.ig_id}}"):
        assert not errors_of(spec(triggers=[], nodes={**spec()["nodes"], "greet": {
            "type": "message", "next": "end", "blocks": [{"type": "text", "text": good}]}})), good
    for bad in ("{{contact.bogus}}", "{{bogus}}", "{{ field }}", "{{field.}}", "{{flow}}",
                "{{eval('x')}}", "{{field.a.b}}"):
        assert errors_of(spec(triggers=[], nodes={**spec()["nodes"], "greet": {
            "type": "message", "next": "end", "blocks": [{"type": "text", "text": bad}]}})), bad


def test_max_nodes_and_triggers():
    nodes = {"n0": {"type": "end"}}
    for i in range(1, MAX_NODES - 1):          # 248 messages + end + start = 250
        nodes[f"n{i}"] = {"type": "message", "next": "n0",
                          "blocks": [{"type": "text", "text": "x"}]}
    nodes["start"] = {"type": "start", "next": "n1"}
    assert not errors_of(spec(nodes=nodes, triggers=[]))
    nodes["extra"] = {"type": "end"}
    assert any("250" in m for _, m in errors_of(spec(nodes=nodes)))
    trigs = [{"id": f"t{i}", "type": "dm_keyword"} for i in range(MAX_TRIGGERS)]
    assert not errors_of(spec(triggers=trigs))
    trigs.append({"id": "tz", "type": "dm_keyword"})
    assert any("50" in m for _, m in errors_of(spec(triggers=trigs)))


# ------------------------------------------------------------------ cycles

def _cycle_doc(deferred_via):
    greet = {"type": "message", "blocks": [{"type": "text", "text": "x"}]}
    if deferred_via == "delay":
        greet["next"] = "reply"
    elif deferred_via == "postback":
        greet["blocks"].append({"type": "buttons", "buttons": [
            {"id": "b", "type": "postback", "title": "Ещё", "next": "b"}]})
    else:
        greet["next"] = "b"
    return spec(triggers=[], nodes={
        "start": {"type": "start", "next": "a"},
        "a": greet,
        "b": {"type": "goto", "target": "a"},
        "reply": {"type": "delay", "seconds": 5, "next": "b"},
        "end": {"type": "end"}})


def test_immediate_cycle_rejected():
    errs = errors_of(_cycle_doc(None))
    assert any("cycle of immediate edges" in m for _, m in errs)


def test_cycle_through_delay_accepted():
    assert not errors_of(_cycle_doc("delay"))


def test_cycle_through_postback_accepted():
    assert not errors_of(_cycle_doc("postback"))


def test_cycle_report_has_path_and_chain():
    (p, m), = errors_of(_cycle_doc(None))
    assert p.startswith("/nodes/") and "a" in p and "->" in m


# ------------------------------------------------------------------ load/dump

def test_load_rejects_duplicate_json_names():
    text = json.dumps(spec(), ensure_ascii=False)
    doctored = text.replace('{"schema": 1,', '{"schema": 1, "schema": 1,', 1)
    with pytest.raises(ValidationError, match="duplicate JSON name"):
        load_spec(doctored)


def test_load_rejects_bad_json():
    with pytest.raises(ValidationError):
        load_spec("{not json")


def test_unicode_roundtrip_with_canvas():
    doc = spec(name="Гайд «по кнопке» ёлки 🎄")
    doc["nodes"]["start"]["ui"] = {"x": -12.5, "y": 260.75}
    doc["nodes"]["greet"]["ui"] = {"x": 1e308, "y": 0}
    out = load_spec(dump_spec(parse_spec(doc)))
    assert out == parse_spec(doc)
    assert "🎄" in dump_spec(out)
    assert out["nodes"]["start"]["ui"] == {"x": -12.5, "y": 260.75}


def test_dump_is_utf8_text():
    text = dump_spec(parse_spec(spec()))
    assert text.encode("utf-8").decode("utf-8") == text


def test_parse_rejects_non_object():
    with pytest.raises(ValidationError):
        parse_spec([1])
    with pytest.raises(ValidationError):
        parse_spec("nope")


# ------------------------------------------------------------------ example file

def test_gaid_example_is_valid(tmp_path):
    example = Path(__file__).parent.parent / "examples" / "flows" / "gaid.json"
    doc = load_spec(example.read_text(encoding="utf-8"))
    assert doc["id"] == "gaid" and doc["entry"] == "start"
    assert doc["nodes"]["start"]["ui"]["x"] == 0


# ------------------------------------------------------------------ legacy compile

def word():
    return WordSpec(
        key="gaid",
        aliases=("гайд", "гайды"),
        greetings=tuple(f"Привет, {{name}}! Вариант {i}: держи гайд по кнопке" for i in range(20)),
        greeting_button="Проверить подписку",
        not_subscribed="Пока не вижу подписки. Подпишись и нажми ещё раз",
        recheck_button="Проверить ещё раз",
        material="Держи гайд, всё по ссылке",
        material_buttons=(Button("Забрать", "https://example.com/gaid"),),
        comment_replies=tuple(f"Отправил в директ {i}. Не пришло, напиши «гайд»" for i in range(12)))


def test_compile_word_shape():
    doc = compile_word(word())
    assert doc["schema"] == 1 and doc["id"] == "gaid"
    kinds = {n["type"] for n in doc["nodes"].values()}
    assert kinds == {"start", "end", "randomizer", "message", "delay"}
    greet = doc["nodes"]["greet_0"]
    assert greet["blocks"][0]["text"] == "Привет, {{contact.username}}! Вариант 0: держи гайд по кнопке"
    btn = greet["blocks"][1]["buttons"][0]
    assert btn["type"] == "postback" and btn["title"] == "Проверить подписку"
    assert btn["next"].startswith("press_")
    # public reply: text only, comment source only
    reply = doc["nodes"]["reply_comment"]
    assert reply["delivery"] == "comment_reply" and reply["when"] == {"source": "comment"}
    assert [b["type"] for b in reply["blocks"]] == ["text"]
    # one greeting -> one press delay: 5/10/15 s spread by variant
    secs = sorted(doc["nodes"][f"press_{i}"]["seconds"] for i in range(20))
    assert secs[0] == 5 and secs[-1] == 15
    assert doc["nodes"]["pick"]["variants"] == [{"weight": 1, "next": f"greet_{i}"} for i in range(20)]


def test_compile_word_follow_gate():
    doc = compile_word(word(), follow_gate=True)
    check = doc["nodes"]["check"]
    assert check["type"] == "condition"
    assert check["branches"][0]["when"] == {"field": "field.is_follower", "op": "is_true"}
    assert check["branches"][0]["next"] == "material"
    assert check["else"] == "not_subscribed"
    ns = doc["nodes"]["not_subscribed"]
    assert ns["blocks"][1]["buttons"][0]["next"] == "recheck_press"
    # the recheck loop goes through a delay, so it must validate
    assert doc["nodes"]["recheck_press"]["type"] == "delay"
    assert compile_word(word())["nodes"]["press_0"]["next"] == "material"


def test_compile_word_valid_and_roundtrips():
    for gate in (False, True):
        doc = compile_word(word(), follow_gate=gate)
        assert load_spec(dump_spec(doc)) == doc


def test_compile_word_import_does_not_change_word():
    w = word()
    before = w.to_json()
    compile_word(w, follow_gate=True)
    assert w.to_json() == before


def test_postback_payload_namespace_rejected():
    for payload in ("dmtrigger:5:g:nonce", "dmtrigger2:1:n:abc"):
        assert any("namespace" in m or "internal" in m for _, m in errors_of(
            spec(triggers=[{"id": "p", "type": "postback", "match": {"payload": payload}}])))


# ------------------------------------------------------------------ malformed input

def test_malformed_actions_and_when_guard():
    # a non-string action type or when.source must not crash the validator
    assert any(p.endswith("/type") for p in paths_of(spec(nodes={
        **spec()["nodes"], "act": {"type": "action", "actions": [{"type": ["x"]}], "next": "end"},
        "start": {"type": "start", "next": "act"}})))
    assert any(p.endswith("/type") for p in paths_of(spec(nodes={
        **spec()["nodes"], "act": {"type": "action", "actions": [{"type": {"a": 1}}], "next": "end"},
        "start": {"type": "start", "next": "act"}})))
    assert any(p.endswith("/source") for p in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "when": {"source": ["comment"]},
                                     "blocks": [{"type": "text", "text": "x"}]}})))


def test_malformed_nested_lists_do_not_crash():
    # every nested list is guarded before iteration
    for node in ({"type": "condition", "branches": "nope", "else": "end"},
                 {"type": "condition", "branches": [{"when": "x", "next": "end"}], "else": "end"},
                 {"type": "condition", "branches": [{"when": {"field": "contact.ig_id", "op": "eq"}, "next": "end"}], "else": "end"},
                 {"type": "randomizer", "variants": "nope"},
                 {"type": "randomizer", "variants": [{"weight": 1}]},
                 {"type": "message", "blocks": "nope", "next": "end"},
                 {"type": "message", "blocks": [{"type": "text", "text": "x"},
                                                {"type": "buttons", "buttons": "nope"}], "next": "end"},
                 {"type": "message", "blocks": [{"type": "text", "text": "x"},
                                                {"type": "buttons", "buttons": [{"id": "b", "type": "postback",
                                                                                 "title": "Ок", "next": "end"}]}],
                                  "next": {"bad": 1}},
                 {"type": "message", "blocks": [{"type": "text", "text": "x"},
                                                {"type": "buttons", "buttons": [{"id": "b", "type": "postback",
                                                                                 "title": "Ок", "next": {"bad": 1}}]}]}):
        assert errors_of(spec(nodes={**spec()["nodes"], "n": node,
                                    "start": {"type": "start", "next": "n"}})), node


def test_malformed_nulls_rejected():
    # null is not a valid node reference anywhere
    assert paths_of(spec(nodes={**spec()["nodes"],
                              "start": {"type": "start", "next": None}})) & {"/nodes/start/next"}
    d = spec()
    d["nodes"]["greet"]["next"] = None
    assert "/nodes/greet/next" in paths_of(d)
    d = spec()
    d["nodes"]["greet"]["ui"] = None
    assert "/nodes/greet/ui" in paths_of(d)
    d = spec()
    d["nodes"]["greet"]["when"] = None
    assert "/nodes/greet/when" in paths_of(d)


def test_block_order_text_then_buttons():
    # buttons before text is rejected
    assert errors_of(spec(nodes={
        **spec()["nodes"],
        "greet": {"type": "message", "next": "end", "blocks": [
            {"type": "buttons", "buttons": [{"id": "b", "type": "url", "title": "Ок", "url": "https://e.com"}]},
            {"type": "text", "text": "x"}]}}))


def test_id_anchoring_rejects_suffixes():
    # match() would accept "gaid\n" and node ids with trailing junk; fullmatch must not
    assert "/nodes/gaid2!" in paths_of(spec(nodes={
        **spec()["nodes"], "gaid2!": {"type": "end"}}))
    assert "/id" in paths_of(spec(id="gaid\n"))


def test_schema_must_be_integer():
    assert "/schema" in paths_of(spec(schema=1.0))
    assert "/schema" in paths_of(spec(schema="1"))


def test_variable_keys_must_be_identifiers():
    assert "/variables/bad key" in paths_of(spec(variables={"bad key": 1}))
    assert "/variables/-abc" in paths_of(spec(variables={"-abc": 1}))
    assert not errors_of(spec(variables={"ok_key": {"nested": [1, 2]}}))


def test_huge_integers_rejected():
    assert errors_of(spec(variables={"n": 10**400}))
    assert not errors_of(spec(variables={"n": 2**53 - 1}))


def test_canvas_coordinates_finite_js():
    assert "/nodes/greet/ui/x" in paths_of(spec(nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "ui": {"x": 2**53, "y": 0},
                                     "blocks": [{"type": "text", "text": "x"}]}}))
    assert not errors_of(spec(triggers=[], nodes={
        **spec()["nodes"], "greet": {"type": "message", "next": "end",
                                     "ui": {"x": 1e308, "y": -(2**53 - 1)},
                                     "blocks": [{"type": "text", "text": "x"}]}}))


def test_decoder_rejects_nan_inf_constants():
    for lit in ("NaN", "Infinity", "-Infinity"):
        text = json.dumps(spec(), ensure_ascii=False)
        doctored = text.replace('{"schema": 1,', '{"schema": 1, "variables": {"v": ' + lit + '},', 1)
        with pytest.raises(ValidationError):
            load_spec(doctored)
        with pytest.raises(ValidationError):
            load_spec('{"schema": 1, "variables": {"v": ' + lit + '}}')


def test_decoder_deep_nesting_is_validation_error():
    deep = "[" * 600 + "]" * 600
    with pytest.raises(ValidationError):
        load_spec('{"schema": 1, "variables": {"v": ' + deep + '}}')
    v: list = []
    for _ in range(600):
        v = [v]
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"v": v}})
    ok: list = []
    for _ in range(90):
        ok = [ok]
    assert not errors_of(spec(variables={"v": ok}))


def test_parse_rejects_lone_surrogates_and_non_json_values():
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"s": "bad \ud800"}})
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"v": {1, 2}}})
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"v": (1, 2)}})
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"v": b"bytes"}})
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"v": float("nan")}})
    assert not errors_of(spec(variables={"s": "ok \U0001F384"}))


def test_lone_surrogate_keys_rejected():
    # a lone surrogate in an object key cannot survive SQLite/JSON encoding
    with pytest.raises(ValidationError):
        parse_spec({"schema": 1, "variables": {"\ud800": 1}})
    assert any(p == "/variables" and "surrogate" in m for p, m in
               errors_of(dict(spec(), variables={"\ud800": 1})))
    # a valid JSON escape producing a lone surrogate is rejected too
    with pytest.raises(ValidationError):
        load_spec('{"schema": 1, "id": "gaid", "name": "x", "entry": "start", '
                  '"variables": {"\\ud800": 1}, '
                  '"nodes": {"start": {"type": "start", "next": "end"}, "end": {"type": "end"}}}')
    # but a surrogate pair (a real emoji) passes and round-trips
    doc = spec(name="ёлки \U0001F384")
    assert load_spec(dump_spec(parse_spec(doc)))["name"] == doc["name"]


def test_huge_int_body_values_and_deep_templates():
    # huge ints inside an http body are caught, and nested string templates are checked
    assert any("exceeds" in m for p, m in errors_of(spec(nodes={
        **spec()["nodes"],
        "act": {"type": "action", "actions": [
            {"type": "http_request", "url": "https://e.com", "method": "POST",
             "body": {"n": 10**400}}], "next": "end"},
        "start": {"type": "start", "next": "act"}})))
    assert any("template" in m for p, m in errors_of(spec(nodes={
        **spec()["nodes"],
        "act": {"type": "action", "actions": [
            {"type": "http_request", "url": "https://e.com", "method": "POST",
             "body": {"k": {"deep": ["{{bogus}}"]}}}], "next": "end"},
        "start": {"type": "start", "next": "act"}})))


def test_http_body_rules():
    # POST accepts any JSON body; GET takes none
    assert not errors_of(spec(nodes={
        **spec()["nodes"],
        "act": {"type": "action", "actions": [
            {"type": "http_request", "url": "https://e.com", "method": "POST",
             "body": [1, "a", None]}], "next": "end"},
        "start": {"type": "start", "next": "act"}}))
    assert "/nodes/act/actions/0/body" in paths_of(spec(nodes={
        **spec()["nodes"],
        "act": {"type": "action", "actions": [
            {"type": "http_request", "url": "https://e.com", "method": "GET", "body": "x"}], "next": "end"},
        "start": {"type": "start", "next": "act"}}))


def test_set_field_value_required():
    errs = errors_of(spec(nodes={
        **spec()["nodes"],
        "act": {"type": "action", "actions": [{"type": "set_field", "field": "x"}], "next": "end"},
        "start": {"type": "start", "next": "act"}}))
    assert any(p == "/nodes/act/actions/0" and "value" in m for p, m in errs)


def test_cooldown_on_all_trigger_types():
    for trig in ({"id": "w", "type": "welcome", "match": {"cooldown_s": 60}},
                 {"id": "df", "type": "default_reply", "match": {"cooldown_s": 60}},
                 {"id": "pb", "type": "postback", "match": {"payload": "menu", "cooldown_s": 60}},
                 {"id": "ex", "type": "external_event", "match": {"name": "pay", "cooldown_s": 60}},
                 {"id": "tg", "type": "tag_added", "match": {"tag": "vip", "cooldown_s": 60}},
                 {"id": "fc", "type": "field_changed", "match": {"field": "lvl", "cooldown_s": 60}},
                 {"id": "sr", "type": "story_reply", "match": {"starts_with": ["hi"], "cooldown_s": 60}},
                 {"id": "sm", "type": "story_mention", "match": {"cooldown_s": 60}}):
        assert not errors_of(spec(triggers=[trig])), trig
    for trig in ({"id": "x", "type": "welcome", "match": {"cooldown_s": 604801}},
                 {"id": "x", "type": "postback", "match": {"payload": "m", "cooldown_s": -1}},
                 {"id": "x", "type": "tag_added", "match": {"tag": "t", "cooldown_s": "60"}}):
        assert errors_of(spec(triggers=[trig])), trig


def test_public_fallback_after_postback_must_end():
    def doc(reply_next):
        greet = {"type": "message", "next": "reply", "blocks": [
            {"type": "text", "text": "x"},
            {"type": "buttons", "buttons": [
                {"id": "b", "type": "postback", "title": "Ок", "next": "end"}]}]}
        reply = {"type": "message", "delivery": "comment_reply",
                 "when": {"source": "comment"}, "blocks": [{"type": "text", "text": "y"}]}
        if reply_next is not ...:
            reply["next"] = reply_next
        return spec(nodes={
            "start": {"type": "start", "next": "greet"},
            "greet": greet, "reply": reply,
            "mid": {"type": "message", "next": "end", "blocks": [{"type": "text", "text": "z"}]},
            "end": {"type": "end"}})

    assert not errors_of(doc(...))                      # absent next
    assert not errors_of(doc("end"))                    # pointing to end
    assert errors_of(doc("mid"))                        # must not continue the graph


def test_compile_word_uses_all_aliases_and_media():
    d = word().to_json()
    d.update(aliases=["гайд", "гайды", "guide"], media_ids=["123", "456"])
    w = WordSpec(
        key=d["key"], aliases=tuple(d["aliases"]), greetings=tuple(d["greetings"]),
        greeting_button=d["greeting_button"], not_subscribed=d["not_subscribed"],
        recheck_button=d["recheck_button"], material=d["material"],
        material_buttons=tuple(Button(b["title"], b["url"]) for b in d["material_buttons"]),
        comment_replies=tuple(d["comment_replies"]), media_ids=tuple(d["media_ids"]))
    doc = compile_word(w)
    words = set(doc["triggers"][0]["match"]["whole_word"])
    assert {"гайд", "гайды", "guide"} <= words
    assert doc["triggers"][0]["match"]["media_ids"] == ["123", "456"]
    assert load_spec(dump_spec(doc)) == doc


def test_compile_word_rejects_oversized_legacy():
    # a legacy text that does not fit FlowSpec limits is an explicit refusal, not a silent trim
    d = word().to_json()
    d.update(material="ы" * 1000)
    w = WordSpec(
        key=d["key"], aliases=tuple(d["aliases"]), greetings=tuple(d["greetings"]),
        greeting_button=d["greeting_button"], not_subscribed=d["not_subscribed"],
        recheck_button=d["recheck_button"], material=d["material"],
        material_buttons=tuple(Button(b["title"], b["url"]) for b in d["material_buttons"]),
        comment_replies=tuple(d["comment_replies"]), media_ids=tuple(d.get("media_ids", ())))
    with pytest.raises(ValidationError):
        compile_word(w)


# ------------------------------------------------------------------ drafts

def with_node(name, node, **over):
    doc = spec(**over)
    doc["nodes"][name] = node
    doc["nodes"]["start"]["next"] = name
    return doc


def text(value, *more):
    return {"type": "message", "blocks": [{"type": "text", "text": value}, *more]}


BLANK_BUTTON = {"type": "buttons", "buttons": [{"id": "b", "type": "postback", "title": "", "next": ""}]}


@pytest.mark.parametrize("doc, path", [
    (spec(name=" "), "/name"),
    (with_node("m", text(""), triggers=[]), "/nodes/m/blocks/0/text"),
    (with_node("m", text("x" * 1001), triggers=[]), "/nodes/m/blocks"),
    (with_node("m", text("{{na}}"), triggers=[]), "/nodes/m/blocks/0/text"),
    (with_node("m", {"type": "message", "blocks": []}, triggers=[]), "/nodes/m/blocks"),
    (with_node("m", {**text("x"), "next": None}, triggers=[]), "/nodes/m/next"),
    (with_node("m", text("x", BLANK_BUTTON)), "/nodes/m/blocks/1/buttons/0/title"),
    (with_node("m", text("x", BLANK_BUTTON)), "/nodes/m/blocks/1/buttons/0/next"),
    (with_node("m", text("x", {"type": "image", "url": "http"}), triggers=[]), "/nodes/m/blocks/1/url"),
    (with_node("m", {"type": "message", "blocks": [{"type": "cards", "cards": [{"title": ""}]}]}, triggers=[]),
     "/nodes/m/blocks/0/cards/0/title"),
    (with_node("q", {"type": "question", "text": "", "save_to": "field.", "format": "text", "next": ""}, triggers=[]),
     "/nodes/q/save_to"),
    (with_node("q", {"type": "question", "text": "x", "save_to": "contact.email", "format": "email", "next": "end"}),
     "/nodes/q"),
    (with_node("a", {"type": "action", "actions": [], "next": "end"}), "/nodes/a/actions"),
    (with_node("a", {"type": "action", "actions": [{"type": "add_tag", "tag": ""}], "next": "end"}),
     "/nodes/a/actions/0/tag"),
    (with_node("c", {"type": "condition", "branches": [{"when": {"field": "", "op": "eq"}, "next": ""}]}),
     "/nodes/c/branches/0/when/field"),
    (with_node("c", {"type": "condition", "branches": []}), "/nodes/c/else"),
    (with_node("r", {"type": "randomizer", "variants": []}), "/nodes/r/variants"),
    (with_node("d", {"type": "delay", "until": "", "next": "end"}), "/nodes/d/until"),
    (with_node("d", {"type": "delay", "seconds": 604_801, "next": "end"}), "/nodes/d/seconds"),
    (with_node("g", {"type": "goto", "target": ""}), "/nodes/g/target"),
    (with_node("g", {"type": "goto", "target": "g"}), "/nodes/g"),
    (spec(triggers=[{"id": "t", "type": "tag_added", "match": {"tag": ""}}]), "/triggers/0/match/tag"),
    (spec(triggers=[{"id": "t", "type": "postback", "match": {"payload": "dmtrigger:"}}]), "/triggers/0/match/payload"),
])
def test_an_unfinished_draft_is_kept_with_the_same_problems_publishing_reports(doc, path):
    draft, issues = parse_draft(doc)
    assert draft["nodes"] == doc["nodes"]
    blocking = [(i["path"], i["message"]) for i in issues if i["blocking"]]
    assert path in {p for p, _ in blocking}
    assert set(blocking) == errors_of(doc)


@pytest.mark.parametrize("doc", [
    [], None, {},
    spec(schema=2), spec(id="bad id"), spec(name=None), spec(name="x" * 121), spec(extra=1), spec(entry="gone"),
    spec(nodes={}), spec(triggers={}), spec(variables=[]),
    spec(nodes={**spec()["nodes"], **{f"n{i}": {"type": "end"} for i in range(MAX_NODES)}}),
    spec(triggers=[{"id": f"t{i}", "type": "welcome"} for i in range(MAX_TRIGGERS + 1)]),
    spec(triggers=[{"id": "t", "type": "nope"}]),
    spec(triggers=[{"id": "t", "type": "tag_added", "match": {"tag": 5}}]),
    with_node("bad id", {"type": "end"}),
    with_node("m", {"type": "nope"}),
    with_node("m", {**text("x"), "next": "gone"}),
    with_node("m", {**text("x"), "next": 5}),
    with_node("m", {**text("x"), "surprise": 1}),
    with_node("m", text(None)),
    with_node("m", {"type": "message"}),
    with_node("m", text("x", {"type": "image", "url": 5})),
    with_node("m", text("x", {"type": "buttons", "buttons": [{"id": "", "type": "url", "title": "x", "url": ""}]})),
    with_node("m", text("x", {"type": "buttons", "buttons": [
        {"id": f"b{i}", "type": "postback", "title": "x", "next": "end"} for i in range(4)]})),
    with_node("d", {"type": "delay", "seconds": "5", "next": "end"}),
    with_node("a", {"type": "action", "actions": [{"type": "resume_automation"}] * 21, "next": "end"}),
    with_node("a", {"type": "action", "actions": [{"type": "nope"}], "next": "end"}),
    with_node("r", {"type": "randomizer", "variants": [{"weight": 0, "next": "end"}]}),
])
def test_a_broken_draft_is_refused_with_the_full_list(doc):
    with pytest.raises(ValidationError) as strict:
        parse_spec(doc)
    with pytest.raises(ValidationError) as draft:
        parse_draft(doc)
    assert draft.value.errors == strict.value.errors


def test_a_flow_nothing_starts_is_only_a_remark():
    doc = spec(triggers=[])
    assert parse_draft(doc) == (parse_spec(doc), [
        {"path": "/triggers", "message": "nothing starts this flow", "blocking": False}])


def test_drafts_and_published_documents_never_disagree():
    """Damage a rich document at random: a draft is either refused exactly like a publication or lists its problems."""
    rng = random.Random(5)
    whole = json.loads((Path(__file__).parent.parent / "examples" / "flows" / "gaid.json").read_text(encoding="utf-8"))
    documents = [whole, *(flow for lang in ("en", "ru") for flow in demo_flows(lang))]
    values = (None, "", " ", 0, -1, 5, True, [], {}, "gone", "field.", "x" * 1100, "start", "end", [""], [None], [{}])

    def places(node):
        for key in (node if isinstance(node, dict) else range(len(node)) if isinstance(node, list) else ()):
            yield node, key
            yield from places(node[key])

    stored = refused = 0
    for _ in range(6000):
        doc = json.loads(json.dumps(rng.choice(documents)))
        for _ in range(rng.randint(1, 3)):
            holder, key = rng.choice(list(places(doc)))
            if rng.random() < 0.3:
                del holder[key]
            else:
                holder[key] = copy.deepcopy(rng.choice(values))     # the next change may land inside it
        try:
            errors = [] if parse_spec(doc) else None
        except ValidationError as exc:
            errors = exc.errors
        try:
            issues = parse_draft(doc)[1]
        except ValidationError as exc:
            refused += 1
            assert exc.errors == errors
        else:
            stored += bool(errors)
            found = [{"path": i["path"], "message": i["message"]} for i in issues if i["blocking"]]
            assert found[:len(errors)] == errors and bool(found) == bool(errors)
    assert stored > 100 and refused > 100


@pytest.mark.parametrize("more", [{}, {"match": None}])
def test_a_link_trigger_without_a_match_is_normalized_to_an_empty_one(more):
    """An older release reads `trigger["match"].get` of every stored draft."""
    doc = spec(triggers=[{"id": "link", "type": "ref_link", **more}])
    expected = [{"id": "link", "type": "ref_link", "match": {}}]
    assert parse_spec(doc)["triggers"] == expected
    assert parse_draft(doc)[0]["triggers"] == expected
    assert doc["triggers"] == [{"id": "link", "type": "ref_link", **more}]
