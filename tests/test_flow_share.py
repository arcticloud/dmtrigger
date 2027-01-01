"""A flow as a file: what leaves the account, what comes back as a draft, and what is refused."""
import ast
import contextlib
import copy
import http.client
import inspect
import json
import threading

import pytest

from dmtrigger import cli, flow_defs, flow_library, flow_share, flow_spec
from dmtrigger.api import MAX_BODY_BYTES, make_server
from dmtrigger.api_flow_share import flow_share_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.contact_attributes import save_field, save_tag
from dmtrigger.flow_share import export_flow, field_types, import_flow
from dmtrigger.flow_spec import ValidationError, parse_draft, parse_spec
from dmtrigger.store import Store

# Everything here belongs to the account and must never be found in a file.
PRIVATE = {
    "post": "17900000000000001", "live": "17918195224117852", "ref": "ann-private-label", "ad": "120210000000000001",
    "adref": "ad-private-label", "payload": "MENU_PRIVATE", "igsid": "900000000000000123", "handle": "private.person",
    "email": "ann@private.example", "host": "crm.private.example", "key": "sk-private-key", "answer": "private_answer",
    "flow": "other-private-flow", "sequence": "private-sequence", "member": "Private Manager", "id": "private-flow-id",
    "product": "private-product",
    "service": "private-service",
}
P = PRIVATE


def _text(text, **more):
    return {"type": "text", "text": text, **more}


def everything() -> dict:
    """A publishable flow with every node, block, button, trigger and action, and with every optional field."""
    words = {key: [f"{key} word"] for key in (
        "whole_word", "contains", "equals", "starts_with", "exclude", "not_contains")}
    texts = {**words, "cooldown_s": 60}
    comment = {**texts, "first_comment_per_user_per_post": True}
    ui = {"x": 10, "y": -20.5}
    url = {"id": "site", "type": "url", "title": "Site", "url": "https://author.example/page"}
    checks = [
        {"field": "contact.ig_id", "op": "eq", "value": P["igsid"]},
        {"field": "contact.username", "op": "in", "value": [P["handle"]]},
        {"field": "contact.email", "op": "eq", "value": P["email"]},
        {"field": "trigger.media_id", "op": "eq", "value": P["post"]},
        {"field": "trigger.ad_id", "op": "eq", "value": P["ad"]},
        {"field": "trigger.ref", "op": "eq", "value": P["ref"]},
        {"field": "contact.email", "op": "contains", "value": "@"},
        {"field": "contact.tags", "op": "contains", "value": "vip"},
        {"field": "field.paid", "op": "is_true"}, {"field": "field.score", "op": "gte", "value": 5},
        {"field": "contact.is_follower", "op": "is_true"}, {"field": "flow.limit", "op": "exists"},
        {"field": f"payment.{P['product']}", "op": "is_true"},
    ]
    return {
        "schema": 1, "id": P["id"], "name": "Everything", "entry": "start",
        "variables": {"price": "10", "limit": 3, "api_key": P["key"], "unused": P["key"]},
        "triggers": [
            {"id": "comment", "type": "comment_keyword", "match": {**comment, "media_ids": [P["post"]]}},
            {"id": "live", "type": "live_comment", "match": {**comment, "media_ids": [P["live"]]}},
            *({"id": kind, "type": kind, "match": texts} for kind in
              ("dm_keyword", "story_reply", "story_mention", "welcome", "default_reply")),
            {"id": "menu", "type": "postback", "match": {"payload": P["payload"], "cooldown_s": 1}},
            {"id": "paid", "type": "external_event", "match": {"name": "order_paid", "cooldown_s": 1}},
            {"id": "tagged", "type": "tag_added", "match": {"tag": "lead", "cooldown_s": 1}},
            {"id": "changed", "type": "field_changed", "match": {"field": "stage", "cooldown_s": 1}},
            {"id": "link", "type": "ref_link", "match": {"ref": [P["ref"]], "cooldown_s": 1}},
            {"id": "ad", "type": "ad_click", "match": {"ref": [P["adref"]], "ad_ids": [P["ad"]], "cooldown_s": 1}},
        ],
        "nodes": {
            "start": {"type": "start", "next": "hello", "ui": ui},
            "hello": {"type": "message", "channel": "instagram", "delivery": "auto", "ui": ui, "next": "public",
                      "blocks": [
                _text("Hi {{contact.username}}", variants=["Hello, it is {{flow.price}}"]),
                {"type": "buttons", "buttons": [{"id": "go", "type": "postback", "title": "Go", "next": "ask"}]}]},
            "public": {"type": "message", "delivery": "comment_reply", "when": {"source": "comment"}, "next": "end",
                       "blocks": [_text("Look in your messages")]},
            "ask": {"type": "question", "text": "How many, {{field.city}}?", "save_to": "field.amount",
                    "format": "number", "next": "wait", "retry_text": "A number, please", "max_retries": 1,
                    "timeout_s": 600, "else": "until"},
            "wait": {"type": "delay", "seconds": 5, "seconds_max": 15, "next": "photo"},
            "visit": {"type": "booking", "service": P["service"], "day_text": "Which day?", "time_text": "What time?",
                      "confirmed_text": "Done", "pending_text": "Soon", "none_text": "Nothing", "timeout_s": 600,
                      "booked": "mine", "none": "wait", "timeout": "end"},
            "mine": {"type": "booking", "manage": True, "manage_text": "Yours", "cancelled_text": "Gone",
                     "none_text": "Nothing", "booked": "end", "none": "end"},
            "until": {"type": "delay", "until": "2030-01-01T00:00:00Z", "next": "cards"},
            "photo": {"type": "message", "blocks": [
                _text("Look"), {"type": "image", "url": "https://author.example/a.png"},
                {"type": "quick_replies", "replies": [{"id": "yes", "title": "Yes", "next": "split"}]}]},
            "cards": {"type": "message", "blocks": [{"type": "cards", "cards": [
                {"title": "One", "subtitle": "Two", "image_url": "https://author.example/b.png",
                 "buttons": [url, {"id": "more", "type": "postback", "title": "More", "next": "jump"},
                             {"id": "buy", "type": "url", "title": "Buy", "product": P["product"]}]}]}]},
            "split": {"type": "randomizer", "variants": [{"weight": 1, "next": "check"}, {"weight": 2, "next": "do"}]},
            "check": {"type": "condition", "else": "end",
                      "branches": [{"when": when, "next": "do"} for when in checks]},
            "do": {"type": "action", "next": "end", "actions": [
                {"type": "add_tag", "tag": "vip"}, {"type": "remove_tag", "tag": "cold"},
                {"type": "set_field", "field": "paid", "value": True}, {"type": "unset_field", "field": "note"},
                {"type": "set_optin"}, {"type": "set_optout"}, {"type": "start_flow", "flow_id": P["flow"]},
                {"type": "subscribe_sequence", "sequence": P["sequence"]},
                {"type": "unsubscribe_sequence", "sequence": P["sequence"]},
                {"type": "http_request", "url": f"https://{P['host']}/hook", "method": "POST",
                 "body": {"key": "{{flow.api_key}}", "secret": P["key"], "who": "{{field.hidden}}"},
                 "response_map": {"hidden": [P["answer"]]}},
                {"type": "notify_admin", "text": "New lead"}, {"type": "pause_automation", "seconds": 60},
                {"type": "resume_automation"}, {"type": "assign_thread", "assignee": P["member"]},
                {"type": "assign_thread", "assignee": None}, {"type": "set_thread_status", "status": "closed"}]},
            "jump": {"type": "goto", "target": "wait"},
            "ai": {"type": "ai_answer", "instructions": "Be short", "save_question_from": "last_message",
                   "answered": "end", "unsure": "end", "failed": "end"},
            "end": {"type": "end"},
        },
    }


def travelled(spec: dict, **account) -> tuple[dict, list[dict]]:
    """Through a real file: text with everything a JSON encoder does to it."""
    return import_flow(json.loads(json.dumps(export_flow(spec), ensure_ascii=False)), **account)


def body(spec: dict) -> dict:
    return {key: value for key, value in spec.items() if key != "id"}


# ---------- every field is decided about ----------

def _rules(path: str, item: dict) -> set[str]:
    """What the tables of the exporter say about the object the validator looks at."""
    parts = path.split("/")[1:]
    if not parts:
        return set(flow_share.FLOW)
    if parts[0] == "triggers":
        return set(flow_share.TRIGGER) | {"type"} if len(parts) == 2 else set(flow_share.MATCHES[KINDS[int(parts[1])]])
    if len(parts) == 2:
        return set(flow_share.NODES[item["type"]]) | {"type"}
    last, group = parts[-1], parts[-2]
    if last == "ui":
        return set(flow_share.UI)
    if last == "when":
        return set(flow_share.WHEN if len(parts) == 3 else flow_share.PREDICATE)
    typed = {"blocks": flow_share.BLOCKS, "buttons": flow_share.BUTTONS}
    if group in typed:
        return set(typed[group][item["type"]]) | {"type"}
    return set({"branches": flow_share.BRANCH, "variants": flow_share.VARIANT, "replies": flow_share.REPLY,
                "cards": flow_share.CARD}[group])


KINDS = [trigger["type"] for trigger in everything()["triggers"]]


def test_every_field_the_validator_knows_has_a_rule(monkeypatch):
    """A new field, block or nested object in flow_spec breaks this test: add it to the tables in flow_share.py.

    `None` leaves it out of the file. Ids, keys, addresses and names of the account must not be copied."""
    original, lines = flow_spec._exact_fields, set()

    def spy(errs, path, obj, required, optional=()):
        lines.add(inspect.currentframe().f_back.f_lineno)
        assert _rules(path, obj) == set(required) | set(optional) | ({"type"} & _rules(path, obj)), path
        original(errs, path, obj, required, optional)

    monkeypatch.setattr(flow_spec, "_exact_fields", spy)
    parse_spec(everything())
    calls = {node.lineno for node in ast.walk(ast.parse(inspect.getsource(flow_spec)))
             if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_exact_fields"}
    assert lines == calls, "the validator checks an object that everything() does not have"


def test_every_kind_the_validator_knows_has_a_table():
    spec = everything()
    assert set(flow_share.NODES) == set(flow_spec.NODE_TYPES) == {node["type"] for node in spec["nodes"].values()}
    assert set(flow_share.MATCHES) == set(flow_spec.TRIGGER_TYPES) == set(KINDS)
    kinds = {action["type"] for action in spec["nodes"]["do"]["actions"]}
    assert set(flow_share.ACTIONS) == set(flow_spec._ACTION_FIELDS) == kinds
    for kind, (required, optional) in flow_spec._ACTION_FIELDS.items():
        assert set(flow_share.ACTIONS[kind]) == required | optional, kind
    assert flow_share.PRIVATE_FIELDS <= set(flow_spec.TEMPLATE_ROOTS)


def test_an_undecided_field_does_not_reach_the_file(monkeypatch):
    monkeypatch.setitem(flow_spec._ACTION_FIELDS, "notify_admin", ({"text"}, {"chat"}))
    spec = everything()
    spec["nodes"]["do"]["actions"][10]["chat"] = "@private"
    assert "@private" not in json.dumps(export_flow(spec))


# ---------- the file ----------

def test_file_has_nothing_of_the_account():
    text = json.dumps(export_flow(everything()), ensure_ascii=False)
    assert [name for name, value in PRIVATE.items() if value in text] == []
    assert "api_key" not in text and "hidden" not in text and "unused" not in text


def test_file_keeps_the_work_of_the_author():
    document = export_flow(everything(), channel="telegram")
    assert {key: document[key] for key in ("format", "version", "title", "channel")} == {
        "format": "dmtrigger-flow", "version": 1, "title": "Everything", "channel": "telegram"}
    assert document["uses"] == {"tags": ["cold", "lead", "vip"],
                                "fields": ["amount", "city", "note", "paid", "score", "stage"]}
    text = json.dumps(document)
    for kept in ("https://author.example/page", "https://author.example/a.png", "https://author.example/b.png",
                 "whole_word word", "order_paid", "New lead", "2030-01-01T00:00:00Z", "{{flow.price}}"):
        assert kept in text, kept
    assert document["flow"]["variables"] == {"price": "10", "limit": 3}
    checks = [branch["when"] for branch in document["flow"]["nodes"]["check"]["branches"]]
    assert [("value" in when) for when in checks] == [False] * 6 + [True, True, False, True, False, False, False]


def test_what_was_taken_out_shows_as_a_gap():
    spec, needs = travelled(everything(), tags={"cold", "lead", "vip"},
                            fields={"amount", "city", "note", "paid", "score", "stage"})
    matches = {trigger["type"]: trigger["match"] for trigger in spec["triggers"]}
    # An empty list next to its key is how the constructor marks "only the ones I choose" with nothing chosen yet.
    assert matches["comment_keyword"]["media_ids"] == matches["live_comment"]["media_ids"] == []
    assert matches["ref_link"]["ref"] == matches["ad_click"]["ref"] == matches["ad_click"]["ad_ids"] == []
    paths = {issue["path"] for issue in parse_draft(spec)[1] if issue["blocking"]}
    assert paths == {"/triggers/7/match/payload", *(f"/nodes/check/branches/{i}/when" for i in range(6)),
                     "/nodes/cards/blocks/0/cards/0/buttons/2/product", "/nodes/check/branches/12/when/field",
                     "/nodes/do/actions/6/flow_id", "/nodes/do/actions/7/sequence", "/nodes/do/actions/8/sequence", "/nodes/do/actions/9/url",
                     "/nodes/visit/service"}
    assert [need["kind"] for need in needs] == ["posts", "posts", "menu_button", "event", "link", "ad", "service",
                                                "product", *["value"] * 6, "product",
                                                "flow", "sequence", "sequence", "request", "assignee"]
    # An empty name would fail a run, "nobody" does not.
    assert [a["assignee"] for a in spec["nodes"]["do"]["actions"] if a["type"] == "assign_thread"] == [None, None]


@pytest.mark.parametrize("lang", flow_library.LANGS)
@pytest.mark.parametrize("template", flow_library.ids())
def test_templates_come_back_the_same(template, lang):
    made = flow_library.build(template, lang=lang)
    spec, needs = travelled(made["spec"])
    assert body(spec) == body(made["spec"])
    assert parse_spec(spec) and spec["id"] != made["spec"]["id"]
    listed = {kind: {need["key"] for need in needs if need["kind"] == kind} for kind in ("tag", "field")}
    assert listed == {"tag": {tag["key"] for tag in made["tags"]}, "field": {field["key"] for field in made["fields"]}}
    assert all(need["type"] in ("text", "number", "bool") for need in needs if need["kind"] == "field")
    assert not [need for need in needs if need["kind"] not in ("tag", "field", "event")]


def test_second_trip_changes_nothing():
    once, _ = travelled(everything())
    twice, _ = travelled(once)
    assert body(once) == body(twice)


def test_unfinished_draft_travels_too():
    draft = {"schema": 1, "id": "d", "name": "", "entry": "start",
             "triggers": [{"id": "t", "type": "welcome", "match": None}],
             "nodes": {"start": {"type": "start"}, "m": {"type": "message", "blocks": [_text("")]},
                       "c": {"type": "condition", "else": None,
                             "branches": [{"when": {"field": "field.", "op": "eq", "value": ""}}]}}}
    spec, needs = travelled(draft)
    assert spec["nodes"] == draft["nodes"] and spec["name"] == "" and needs == []


def test_field_types_follow_what_the_flow_does_with_them():
    _, needs = travelled(everything())
    types = {need["key"]: need["type"] for need in needs if need["kind"] == "field"}
    assert types == {"amount": "number", "city": "text", "note": "text", "paid": "bool", "score": "number",
                     "stage": "text"}


def test_a_written_text_is_not_retyped_by_a_comparison():
    spec = {"nodes": {
        "do": {"type": "action", "actions": [{"type": "set_field", "field": "age", "value": "young"},
                                             {"type": "unset_field", "field": "seen"}]},
        "c": {"type": "condition", "branches": [{"when": {"field": "field.age", "op": "gt", "value": 5}},
                                                {"when": {"field": "field.seen", "op": "is_true"}}]}},
        "triggers": []}
    assert field_types(spec) == {"age": "text", "seen": "bool"}


def test_messenger_without_comments():
    telegram = {"channel": "telegram", "has_comments": False, "knows_followers": False,
                "missing_triggers": ["comment_keyword", "live_comment", "story_reply", "story_mention"]}
    spec, needs = travelled(everything(), messenger=telegram)
    assert [need["type"] for need in needs if need["kind"] == "trigger"] == telegram["missing_triggers"]
    assert {"kind": "public_reply", "path": "/nodes/public"} in needs
    assert {"kind": "follower", "path": "/nodes/check/branches/10/when"} in needs
    assert not [need for need in needs if need["kind"] == "posts"]
    assert len(spec["triggers"]) == len(everything()["triggers"])


# ---------- hostile and broken files ----------

def _spoiled(change) -> dict:
    document = export_flow(everything())
    change(document)
    return document


@pytest.mark.parametrize("change,path", [
    (lambda d: d.update(format="other"), "/format"), (lambda d: d.pop("format"), "/format"),
    (lambda d: d.update(version=2), "/version"), (lambda d: d.update(version="1"), "/version"),
    (lambda d: d.update(version=True), "/version"), (lambda d: d.update(version=0), "/version"),
    (lambda d: d.update(extra=1), "/extra"), (lambda d: d.pop("flow"), ""), (lambda d: d.pop("title"), ""),
    (lambda d: d.update(title=5), "/title"), (lambda d: d.update(title="x" * 121), "/title"),
    (lambda d: d.update(channel="icq"), "/channel"), (lambda d: d.update(channel=["telegram"]), "/channel"),
    (lambda d: d.update(uses=[]), "/uses"), (lambda d: d.update(uses={"tags": [1]}), "/uses"),
    (lambda d: d.update(uses={"tokens": []}), "/uses"), (lambda d: d.update(flow=[]), "/flow"),
    (lambda d: d["flow"].update(id="guide"), "/flow"), (lambda d: d["flow"].update(extra=1), "/flow/extra"),
    (lambda d: d["flow"].update(entry="nowhere"), "/flow/entry"),
    (lambda d: d["flow"]["nodes"]["do"]["actions"].append({"type": "run_shell"}), "/flow/nodes/do/actions/16/type"),
    (lambda d: d["flow"]["nodes"].update({"../x": {"type": "end"}}), "/flow/nodes/..~1x"),
    (lambda d: d["flow"]["nodes"].update({f"n{i}": {"type": "end"} for i in range(250)}), "/flow/nodes"),
    (lambda d: d["flow"]["variables"].update(price=float("nan")), "/flow/variables/price"),
    (lambda d: d.update(title="\ud800"), "/title"),
])
def test_broken_files_are_refused_with_the_place(change, path):
    with pytest.raises(ValidationError) as caught:
        import_flow(_spoiled(change))
    assert path in {error["path"] for error in caught.value.errors}


@pytest.mark.parametrize("document", [None, [], "flow", 5, {}])
def test_other_json_is_not_a_flow(document):
    with pytest.raises(ValidationError):
        import_flow(document)


def test_too_deep_file_is_refused():
    deep = []
    for _ in range(300):
        deep = [deep]
    with pytest.raises(ValidationError, match="deeper"):
        import_flow(_spoiled(lambda d: d["flow"]["variables"].update(price=deep)))


def test_file_cannot_bring_an_address_or_foreign_ids():
    """Somebody can write a file by hand: a request to their own server would take people's data away."""
    document = export_flow(everything())
    raw = everything()
    document["flow"] = {key: value for key, value in raw.items() if key not in ("id", "name")}
    spec, needs = import_flow(document)
    text = json.dumps(spec, ensure_ascii=False)
    assert [name for name, value in PRIVATE.items() if value in text] == []
    assert "request" in {need["kind"] for need in needs}


# ---------- REST ----------

@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "share.db")
    yield store
    store.close()


@contextlib.contextmanager
def serving(db, messenger=None):
    server = make_server("127.0.0.1", 0, store=db, wake=lambda: None, clock=lambda: 1000.0,
                         routes=cli._control_routes(messenger=messenger))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    keys = {scope: create_token(db, scope, [scope], now=1)["token"] for scope in ("read", "write")}

    def ask(method, path, payload=None, *, scope="write", raw=None):
        data = raw if raw is not None else None if payload is None else json.dumps(payload).encode()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        headers = {"Authorization": f"Bearer {keys[scope]}"} if scope else {}
        connection.request(method, "/api/v1" + path, data, {**headers, "Content-Type": "application/json"})
        answer = connection.getresponse()
        out = answer.status, json.loads(answer.read())
        connection.close()
        return out

    try:
        yield ask
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_export_and_import_over_rest(db):
    flow_defs.save_flow(db, everything(), create=True, now=1)
    save_tag(db, "vip", "VIP", create=True)
    save_field(db, "paid", "Paid", "bool", create=True)
    with serving(db) as ask:
        status, answer = ask("GET", f"/flows/{P['id']}/export", scope="read")
        assert status == 200 and answer["data"] == export_flow(everything())
        file = answer["data"]
        for _ in range(2):              # the same file twice makes two drafts
            status, answer = ask("POST", "/flows/import", file)
            assert status == 201
    made, needs = answer["data"]["flow"], answer["data"]["needs"]
    assert made["status"] == "draft" and made["active_version"] is None and made["name"] == "Everything"
    assert [need["key"] for need in needs if need["kind"] == "tag"] == ["cold", "lead"]
    assert "paid" not in [need.get("key") for need in needs]
    flows = flow_defs.list_flows(db, limit=10, offset=0)
    assert len({flow["id"] for flow in flows}) == 3 and {flow["status"] for flow in flows} == {"draft"}
    assert flow_defs.get_flow(db, P["id"])["draft"] == parse_spec(everything())
    # Nothing is created behind the person's back.
    assert db.q1("SELECT COUNT(*) n FROM tags")["n"] == db.q1("SELECT COUNT(*) n FROM custom_fields")["n"] == 1
    assert db.q1("SELECT COUNT(*) n FROM flow_versions")["n"] == 0


def test_published_version_can_be_exported(db):
    spec = flow_library.build("guide" if "guide" in flow_library.ids() else flow_library.ids()[0])["spec"]
    flow_defs.save_flow(db, spec, create=True, now=1)
    flow_defs.publish(db, spec["id"], now=1)
    flow_defs.save_flow(db, {**copy.deepcopy(spec), "name": "Later"}, create=False, now=2)
    with serving(db) as ask:
        path = f"/flows/{spec['id']}/export"
        assert ask("GET", path)[1]["data"]["title"] == "Later"
        assert ask("GET", path + "?version=1")[1]["data"]["title"] == spec["name"]
        assert ask("GET", path + "?version=2")[0] == 404
        assert ask("GET", path + "?version=x")[0] == ask("GET", path + "?draft=1")[0] == 422
        assert ask("GET", "/flows/nothing/export")[0] == 404


def test_messenger_of_the_server_is_used(db):
    about = {"channel": "telegram", "has_comments": False, "knows_followers": False,
             "missing_triggers": ["comment_keyword"]}
    flow_defs.save_flow(db, everything(), create=True, now=1)
    with serving(db, lambda: about) as ask:
        assert ask("GET", f"/flows/{P['id']}/export")[1]["data"]["channel"] == "telegram"
        status, answer = ask("POST", "/flows/import", export_flow(everything()))
    assert status == 201
    assert {"trigger", "public_reply", "follower"} <= {need["kind"] for need in answer["data"]["needs"]}


def test_scopes(db):
    flow_defs.save_flow(db, everything(), create=True, now=1)
    with serving(db) as ask:
        assert ask("POST", "/flows/import", export_flow(everything()), scope="read")[0] == 403
        assert ask("POST", "/flows/import", export_flow(everything()), scope=None)[0] == 401
        assert ask("GET", f"/flows/{P['id']}/export", scope=None)[0] == 401
    assert len(flow_defs.list_flows(db, limit=10, offset=0)) == 1
    assert {(route.method, route.scope) for route in flow_share_routes()} == {("GET", "read"), ("POST", "write")}


def test_hostile_bodies_store_nothing(db):
    good = json.dumps(export_flow(everything()))
    with serving(db) as ask:
        for raw in (b"", b"{", good.replace('"version": 1', '"version": 1, "version": 1').encode(),
                    good.replace('"price": "10"', '"price": NaN').encode(),
                    good.replace('"price": "10"', '"price": 1e999').encode(),
                    good.replace('"price": "10"', '"price": ' + "[" * 3000 + "]" * 3000).encode(),
                    good.encode("utf-16")):
            assert ask("POST", "/flows/import", raw=raw)[0] == 400
        status, answer = ask("POST", "/flows/import", {**export_flow(everything()), "version": 9})
        assert status == 422 and answer["error"]["details"][0]["path"] == "/version"
        assert ask("POST", "/flows/import", everything())[0] == 422
        assert ask("POST", "/flows/import?publish=1", export_flow(everything()))[0] == 422
        with contextlib.suppress(ConnectionError):         # refused unread, so Windows may cut the connection before the answer
            assert ask("POST", "/flows/import", raw=b" " * (MAX_BODY_BYTES + 1))[0] == 413
    assert flow_defs.list_flows(db, limit=10, offset=0) == []


def test_for_agent_takes_requests_and_named_people_out_of_any_draft():
    spec = everything()
    kept = copy.deepcopy(spec)
    seen = flow_share.for_agent(spec)
    text = json.dumps(seen)
    assert spec == kept and not [P[key] for key in ("igsid", "handle", "email", "key", "answer") if P[key] in text]
    assert not flow_share.agent_may_change(spec)
    plain = flow_library.build("guide", lang="en")["spec"]
    assert flow_share.for_agent(plain) == plain and flow_share.agent_may_change(plain)
    person = {"field": "contact.username", "op": "eq", "value": "ann"}
    for broken in ({"nodes": [{"when": person}]}, {"nodes": {"a": {"when": {**person, "field": ["contact.username"]}}}},
                   {"variables": {"v": person}, "nodes": {"a": {"text": "{{flow.v}}"}}}, {"variables": [person]},
                   {"nodes": {"a": {"when": {**person, "field": None}}}}):
        assert "ann" not in json.dumps(flow_share.for_agent(broken))
        assert not flow_share.agent_may_change(broken)
    for odd in (None, [], "x", 5):
        assert flow_share.for_agent(odd) == {} and not flow_share.agent_may_change(odd)
    # Already reduced to its host, and still a request that only a person writes.
    assert not flow_share.agent_may_change({"nodes": {"a": {"type": "http_request", "url": "", "method": "GET"}}})
