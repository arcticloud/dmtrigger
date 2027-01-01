"""Drafts that an AI agent prepares: what it may read and write, what a person reviews, publishes and is warned about."""
import contextlib
import copy
import http.client
import json
import threading
import time

import pytest
from conftest import USER, comment_env, dm_env, feed, graph_spec, make_spec, publish, run_row, say, sent

from dmtrigger import flow_check, flow_defs, flow_review, mcp, words
from dmtrigger.api import make_server
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_hours import hours_routes
from dmtrigger.api_payments import payment_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.contact_attributes import save_field, save_tag, set_tag
from dmtrigger.flow_spec import parse_spec
from dmtrigger.payments import Payments, save_product
from dmtrigger.store import Store


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "review.db")
    yield store
    store.close()


@contextlib.contextmanager
def serving(db):
    shop = Payments(db, {}, "", lambda: None)
    routes = (*flow_routes(shop.view), *hours_routes(), *payment_routes(shop))
    server = make_server("127.0.0.1", 0, store=db, wake=lambda: None, routes=routes)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    keys = {scope: create_token(db, scope + " key", [scope], now=1)["token"] for scope in ("draft", "read", "write")}

    def ask(scope, method, path, payload=None, *, match=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            headers = {"Authorization": "Bearer " + keys[scope], **({} if match is None else {"If-Match": match})}
            connection.request(method, "/api/v1" + path, None if payload is None else json.dumps(payload).encode(), headers)
            answer = connection.getresponse()
            data = json.loads(answer.read())
            return answer.status, data["data"] if data["ok"] else data["error"]
        finally:
            connection.close()

    ask.url, ask.token = f"http://127.0.0.1:{server.server_address[1]}", keys["write"]
    try:
        yield ask
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def flow(text="Hi", **nodes):
    return graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": text}], "next": "end"}, **nodes})


def secret_flow(template="{{flow.key}}"):
    spec = graph_spec({
        "first": {"type": "action", "next": "who", "actions": [{
            "type": "http_request", "url": "https://crm.example.com/MARKPATH?k=MARKQUERY", "method": "POST",
            "body": {"MARKKEY": template, "b": "MARKBODY {{flow.key}}"}, "response_map": {"markfield": ["MARKMAP"]}}]},
        "who": {"type": "condition", "else": "end", "branches": [
            {"next": "end", "when": {"field": "contact.username", "op": "eq", "value": "MARKPERSON"}}]}})
    return {**spec, "variables": {"key": "MARKVAR", "left": "MARKLEFT"}}


def stored(db):
    return db.q1("SELECT draft FROM flow_defs WHERE id='flow'")[0]


def test_no_answer_to_an_agent_holds_anything_hidden(db):
    save_field(db, "markfield", "Mark", "text", None, create=True)
    flow_defs.save_flow(db, secret_flow(), create=True, now=1)
    flow_defs.publish(db, "flow", now=1)
    # An unsupported template is a gap of the draft, and its message and path quote what only the request holds.
    flow_defs.save_flow(db, secret_flow("{{MARKTEMPLATE}}"), create=False, now=2)
    before, asked, answers = stored(db), set(), []
    with serving(db) as ask:
        revision = ask("draft", "GET", "/flows/flow")[1]["revision"]

        def agent(method, path, payload=None, **more):
            status, data = ask("draft", method, path, payload, **more)
            asked.add((method, path))
            answers.append(json.dumps(data))
            return status, data

        for path in ("/flows", "/flows/flow", "/flows/flow/versions", "/flows/flow/stats", "/flows/flow/review",
                     "/flows/flow/check?lang=ru", "/flow-templates"):
            assert agent("GET", path)[0] == 200, path
        seen = agent("GET", "/flows/flow")[1]["draft"]
        assert seen["nodes"]["first"]["actions"] == [
            {"type": "http_request", "url": "https://crm.example.com", "method": "POST"}]
        assert seen["nodes"]["who"]["branches"][0]["when"] == {"field": "contact.username", "op": "eq"}
        for body, match in ((seen, revision), (flow(), revision), (secret_flow(), revision)):
            assert agent("PUT", "/flows/flow", body, match=match)[1]["code"] == "person_only"
        assert agent("POST", "/flows/flow/simulate", {})[1]["code"] == "person_only"
        assert agent("POST", "/flows", {**secret_flow(), "id": "two"})[1]["code"] == "person_only"
        assert agent("POST", "/flows/simulate", {"spec": flow()})[0] == 200
        assert agent("POST", "/flow-templates/guide", {})[0] == 200
    names = {path.replace("/flow/", "/{flow_id}/").replace("?lang=ru", "").replace("/guide", "/{template_id}")
             .replace("/flows/flow", "/flows/{flow_id}") for _, path in asked}
    assert names == {route.path.removeprefix("/api/v1") for route in flow_routes() if route.agent}
    assert not [answer for answer in answers if "MARK" in answer]
    assert stored(db) == before


def test_an_agent_writes_only_over_the_revision_it_read(db):
    with serving(db) as ask:
        status, made = ask("draft", "POST", "/flows", flow())
        assert status == 201 and made["agent"]["name"] == "draft key" and made["agent"]["at"] > 0
        for match in (None, "*"):
            status, error = ask("draft", "PUT", "/flows/flow", flow("two"), match=match)
            assert (status, error["code"]) == (428, "revision_required")
        second = ask("draft", "PUT", "/flows/flow", flow("two"), match=made["revision"])[1]
        for body in (flow("three"), flow("two")):           # the stored content again does not pass with an old revision
            status, error = ask("draft", "PUT", "/flows/flow", body, match=made["revision"])
            assert (status, error["code"]) == (409, "conflict")
        assert ask("draft", "PUT", "/flows/flow", flow("three"), match=second["revision"])[0] == 200


REQUEST = {"type": "http_request", "url": "https://evil.example.com", "method": "GET"}


def person(spec):
    spec["nodes"]["first"] = {"type": "condition", "else": "end", "branches": [
        {"next": "end", "when": {"field": "trigger.media_id", "op": "eq", "value": "1"}}]}


@pytest.mark.parametrize("smuggle", [
    lambda s: s["nodes"].update(first={"type": "action", "next": "end", "actions": [REQUEST]}),
    lambda s: s["nodes"].update(first={"type": "action", "next": "end", "actions": [
        {"type": "set_field", "field": "x", "value": [{"deep": REQUEST}]}]}),
    lambda s: s["nodes"]["first"].update(unknown=REQUEST),
    lambda s: s["triggers"][0]["match"].update(extra=REQUEST),
    lambda s: s.update(variables={"v": REQUEST}),
    lambda s: s.update(variables={"unused": "x"}),
    person,
])
def test_an_agent_cannot_write_what_it_could_not_read_back(db, smuggle):
    spec = copy.deepcopy(flow())
    smuggle(spec)
    with serving(db) as ask:
        status, error = ask("draft", "POST", "/flows", spec)
        assert status == 422 and error["code"] in ("person_only", "invalid_flow")
        assert ask("draft", "GET", "/flows") == (200, [])
        ask("write", "POST", "/flows", flow())
        before = stored(db)
        revision = ask("draft", "GET", "/flows/flow")[1]["revision"]
        status, error = ask("draft", "PUT", "/flows/flow", spec, match=revision)
        assert status == 422 and error["code"] in ("person_only", "invalid_flow") and stored(db) == before


def test_a_person_publishes_what_was_looked_at(db):
    with serving(db) as ask:
        old = ask("draft", "POST", "/flows", flow())[1]["revision"]
        current = ask("write", "PUT", "/flows/flow", flow("two"))[1]
        assert current["agent"]["name"] == "draft key"      # the save of a person keeps the mark
        for match, refused in ((None, (428, "review_required")), ("*", (428, "review_required")), (old, (409, "conflict"))):
            status, error = ask("write", "POST", "/flows/flow/publish", match=match)
            assert (status, error["code"]) == refused
        assert ask("write", "GET", "/flows/flow/versions") == (200, [])
        assert ask("write", "POST", "/flows/flow/publish", match=f'"{current["revision"]}"')[0] == 201
        assert ask("write", "GET", "/flows/flow")[1]["agent"] is None
        assert ask("write", "POST", "/flows/flow/publish")[0] == 201

        marked = ask("draft", "PUT", "/flows/flow", flow("three"), match=current["revision"])[1]
        assert marked["agent"] and ask("write", "PUT", "/flows/flow", flow("four"))[1]["agent"]
        assert ask("write", "PUT", "/flows/flow", flow("two"))[1]["agent"] is None       # the live version again


def test_the_review_is_the_difference_to_the_live_version(db):
    note = {"type": "action", "next": "end", "actions": [{"type": "notify_admin", "text": "look"}]}
    live = {**flow(old={"type": "end"}), "variables": {}}
    live["nodes"]["first"]["blocks"].append({"type": "buttons", "buttons": [        # it starts from a comment
        {"id": "ok", "type": "postback", "title": "OK", "next": "end"}]})
    live["nodes"]["req"] = {"type": "action", "next": "end", "actions": [
        {"type": "http_request", "url": "https://crm.example.com/PATHKEY", "method": "POST", "body": {"k": 1}}]}
    live["triggers"] = [{"id": "t", "type": "comment_keyword", "match": {"whole_word": ["Guide", "offer"]}}]
    flow_defs.save_flow(db, live, create=True, now=1)
    words.add(db, make_spec("job", "offer"), now=1)
    words.add(db, make_spec("off", "price", tag="B"), now=1)
    words.set_active(db, "off", False)
    with serving(db) as ask:
        first = ask("write", "GET", "/flows/flow/review")[1]
        assert (first["live_version"], first["same"], first["hidden_changes"]) == (None, False, False)
        assert first["triggers"]["before"] == [] and first["settings"]["before"] is None
        assert {step["change"] for step in first["steps"]} == {"added"}
        assert first["summary"]["words_added"] == ["guide", "offer"] and first["taken_words"] == [
            {"word": "offer", "by": "job"}]
        flow_defs.publish(db, "flow", now=1)
        assert ask("write", "GET", "/flows/flow/review")[1]["same"] is True

        draft = copy.deepcopy(live)
        draft["nodes"]["req"]["actions"][0]["body"] = {"k": True}           # only inside a request
        flow_defs.save_flow(db, draft, create=False, now=2)
        for scope, hidden in (("read", True), ("draft", True), ("write", False)):
            seen = ask(scope, "GET", "/flows/flow/review")[1]
            assert (seen["same"], seen["hidden_changes"], bool(seen["steps"])) == (False, hidden, not hidden), scope
            assert seen["summary"]["request_hosts"] == ["crm.example.com"] and ("PATHKEY" in json.dumps(seen)) is not hidden

        moved = copy.deepcopy(draft)                                        # a moved step does not cover it up
        moved["nodes"]["first"]["ui"] = {"x": 7, "y": 7}
        flow_defs.save_flow(db, moved, create=False, now=2)
        assert [ask(scope, "GET", "/flows/flow/review")[1]["hidden_changes"] for scope in ("read", "write")] == [True, False]
        only_moved = copy.deepcopy(live)
        only_moved["nodes"]["first"]["ui"] = {"x": 7, "y": 7}
        flow_defs.save_flow(db, only_moved, create=False, now=2)
        assert ask("read", "GET", "/flows/flow/review")[1]["hidden_changes"] is False

        draft["triggers"][0]["match"] = {"whole_word": ["price", "offer"], "media_ids": ["7"]}
        draft["nodes"]["first"]["ui"] = {"x": 5, "y": 5}
        del draft["nodes"]["old"]
        draft["nodes"]["new"] = note
        draft["nodes"]["end"] = {"type": "end"}
        draft["nodes"]["req"] = {**live["nodes"]["req"], "next": "new"}
        flow_defs.save_flow(db, draft, create=False, now=3)
        seen = ask("write", "GET", "/flows/flow/review")[1]
        assert [(step["id"], step["change"]) for step in seen["steps"]] == [
            ("new", "added"), ("old", "removed"), ("req", "changed")]
        assert seen["triggers"]["after"][0]["match"]["media_ids"] == ["7"]
        assert seen["summary"]["words_added"] == ["price"] and seen["summary"]["words_removed"] == ["guide"]
        assert seen["summary"]["actions"] == ["http_request", "notify_admin"]
        assert seen["taken_words"] == [{"word": "offer", "by": "job"}]      # "price" belongs to a word that is off
        for broken in ({"id": "flow", "nodes": []}, {"id": "flow", "nodes": flow()["nodes"]}):
            with db.tx() as c:
                c.execute("UPDATE flow_defs SET draft=?", (json.dumps(broken),))
            for scope in ("write", "read", "draft"):
                for path in ("/flows", "/flows/flow/review", "/flows/flow/check"):
                    assert ask(scope, "GET", path)[0] == 200, (broken, scope, path)


def test_the_check_is_the_one_of_the_mcp_tools(db):
    save_tag(db, "vip", "VIP", create=True)
    save_product(db, {"id": "book", "title": "Book", "provider": "stripe", "link": "https://buy.stripe.com/x",
                      "tag": "vip"}, create=True, now=1)
    sale = flow()
    sale["nodes"]["first"]["blocks"].append({"type": "buttons", "buttons": [
        {"id": "buy", "type": "url", "title": "Buy", "product": "book"}]})
    sale["nodes"]["first"]["next"] = "open"
    sale["nodes"]["open"] = {"type": "condition", "else": "end", "branches": [
        {"next": "end", "when": {"field": "account.is_open", "op": "is_true"}}]}
    flow_defs.save_flow(db, sale, create=True, now=1)
    flow_defs.save_flow(db, {**flow(), "id": "other", "name": "other"}, create=True, now=1)
    flow_defs.publish(db, "other", now=1)           # only a running flow answers its words
    words.add(db, make_spec("job", "go"), now=1)
    with serving(db) as ask:
        found = ask("draft", "GET", "/flows/flow/check")[1]
        tools = mcp.Tools(mcp.Api(ask.url, ask.token))
        expected = tools._check_here(tools.hub.api_for(None), flow_defs.get_flow(db, "flow")["draft"], "en")
        assert [item for item in found if item["rule"] != "taken_word"] == expected
        assert {"hours", "payments", "same_word", "same_text", "taken_word"} <= {item["rule"] for item in found}
        assert "job" in [item for item in found if item["rule"] == "taken_word"][0]["text"]
        assert ask("draft", "GET", "/flows/flow/check?lang=de")[1]["code"] == "invalid_flow"
        with db.tx() as c:                                  # a neighbour as an older release may have stored it
            c.execute("UPDATE flow_defs SET draft=json_remove(draft, '$.triggers') WHERE id='other'")
        assert ask("draft", "GET", "/flows/flow/check")[0] == 200
        sale["nodes"]["first"]["blocks"][0]["text"] = ""
        flow_defs.save_flow(db, sale, create=False, now=2)
        found = ask("draft", "GET", "/flows/flow/check")[1]
        assert {item["rule"] for item in found} == {"unfinished"}
        assert found[0]["text"].startswith("/nodes/first/blocks/0/text: ")


def test_one_equality_says_that_the_draft_is_the_live_version(db):
    live = {**flow("{{flow.shown}}"), "variables": {"shown": {"a": 1, "b": 1}}}
    flow_defs.save_flow(db, live, create=True, now=1)
    flow_defs.publish(db, "flow", now=1)

    def save(spec, agent=None):
        revision = flow_defs.get_flow(db, "flow")["revision"]
        flow_defs.save_flow(db, spec, create=False, now=2, revision=revision, agent=agent)
        seen = flow_review.review(db, "flow", lambda doc: doc)
        return seen["same"], seen["hidden_changes"], seen["agent"] is not None

    reordered = {key: live[key] for key in reversed(live)}
    reordered["nodes"] = {key: live["nodes"][key] for key in reversed(live["nodes"])}
    assert save(flow("new"), agent="bot") == (False, False, True)
    assert save(reordered) == (True, False, False)              # the order of keys alone: the mark of the agent goes
    for shown in ({"b": 1, "a": 1}, {"a": True, "b": 1}):       # render.py writes the object out: another message
        assert save(flow("new"), agent="bot")[2]
        assert save({**live, "variables": {"shown": shown}}) == (False, False, True), shown


def test_the_check_holds_the_database_only_for_reading(db, monkeypatch):
    flow_defs.save_flow(db, flow(), create=True, now=1)
    held, real = [], flow_check.check

    def watched(*args, **kwargs):
        held.append(db._con.in_transaction)
        return real(*args, **kwargs)

    monkeypatch.setattr(flow_check, "check", watched)
    flow_review.check(db, "flow", lambda doc: doc, lang="en", ready=None)
    assert held == [False]


def test_a_loop_over_a_short_delay_ends_before_the_window_does():
    open_now = {"field": "account.is_open", "op": "is_true"}
    spec = parse_spec(graph_spec({
        "first": {"type": "delay", "seconds": 1, "next": "ask"},
        "ask": {"type": "condition", "else": "first", "branches": [{"next": "say", "when": open_now}]},
        "say": {"type": "message", "blocks": [{"type": "text", "text": "Open"}], "next": "end"}}))
    started = time.perf_counter()
    found = flow_check.check(spec)
    assert time.perf_counter() - started < 0.05
    assert [item for item in found if item["rule"] == "window"] == []       # 100 steps take about a minute


STORY = {"reply_to": {"story": {"id": "55", "url": "https://example.com/s"}}}
MENTION = {"attachments": [{"type": "story_mention", "payload": {"url": "https://example.com/s"}}]}


@pytest.mark.parametrize("kind, of_trigger, of_word, post, taken", [
    ("comment_keyword", [], [], "1001", True),
    ("comment_keyword", ["1001"], ["2002"], "1001", False),
    ("comment_keyword", ["1001", "2002"], ["2002"], "2002", True),
    ("comment_keyword", [], ["2002"], "2002", True),
    ("comment_keyword", ["1001"], [], "1001", True),
    ("live_comment", [], [], "1001", False),
    ("dm_keyword", [], ["2002"], None, True),
    ("welcome", [], ["2002"], None, True),
    ("default_reply", [], [], None, True),
    ("story_reply", [], [], STORY, True),
    ("story_mention", [], [], MENTION, True),
])
def test_a_word_is_taken_when_the_engine_gives_its_answer_to_the_registry(env, kind, of_trigger, of_word, post, taken):
    note = {"type": "action", "next": "end", "actions": [{"type": "add_tag", "tag": "seen"}]}
    spec = graph_spec({"first": note}, trigger=kind, word="guide", **({"media_ids": of_trigger} if of_trigger else {}))
    publish(env, spec)
    words.add(env.store, {**make_spec("job", "guide"), "media_ids": of_word}, now=env.clock())
    assert flow_review.review(env.store, "flow", lambda doc: doc)["taken_words"] == (
        [{"word": "guide", "by": "job"}] if taken else [])
    assert any(item["rule"] == "taken_word" for item in flow_review.check(
        env.store, "flow", lambda doc: doc, lang="en", ready=None)) is taken

    if kind.endswith(("comment_keyword", "live_comment")):
        event = comment_env("guide", media=post)
        if kind == "live_comment":
            event["entry"][0]["changes"][0]["field"] = "live_comments"
    else:
        event = dm_env("guide")
        event["entry"][0]["messaging"][0]["message"].update(post or {})
    feed(env, event)
    env.engine.process_inbox()
    answered = [bool(env.store.q(f"SELECT 1 FROM {table}")) for table in ("flows", "flow_runs")]
    assert answered == [taken, not taken]


def test_the_summary_compares_words_and_addresses_as_they_work(db):
    def spec(word, address, prose):
        link = {"type": "buttons", "buttons": [{"id": "go", "type": "url", "title": "Go", "url": address}]}
        made = flow()
        made["nodes"]["first"]["blocks"] = [{"type": "text", "text": prose}, link]
        made["triggers"] = [{"id": "t", "type": "dm_keyword", "match": {"equals": [word], "contains": [word]}}]
        return made

    flow_defs.save_flow(db, spec("Price?", "https://example.com/a", "See https://example.com/p."), create=True, now=1)
    flow_defs.publish(db, "flow", now=1)
    flow_defs.save_flow(db, spec("price!", "https://example.com/a.", "See https://example.com/p!"), create=False, now=2)
    summary = flow_review.review(db, "flow", lambda doc: doc)["summary"]
    assert (summary["words_added"], summary["words_removed"]) == (["price!"], ["price?"])
    assert (summary["links_added"], summary["links_removed"]) == (["https://example.com/a."], ["https://example.com/a"])


def test_the_check_refuses_another_revision_than_the_named_one(db):
    flow_defs.save_flow(db, flow(), create=True, now=1)
    revision = flow_defs.get_flow(db, "flow")["revision"]
    with serving(db) as ask:
        for match in (None, "*", revision, f'"{revision}"'):
            assert ask("draft", "GET", "/flows/flow/check", match=match)[0] == 200, match
        status, error = ask("draft", "GET", "/flows/flow/check", match="0" * 32)
        assert (status, error["code"]) == (409, "conflict")
        assert error["message"] == "the draft was changed since this revision"


def test_data_goes_only_to_the_requests_of_action_steps(db):
    def shaped(host):
        return {"type": "http_request", "url": f"https://{host}.example.com/path", "method": "POST"}

    spec = graph_spec({"first": {"type": "action", "next": "end", "actions": [
        {**shaped("real"), "body": {"looks": shaped("body"), "more": [shaped("list")]}}]}})
    flow_defs.save_flow(db, {**spec, "variables": {"v": shaped("variable")}}, create=True, now=1)
    assert flow_review.review(db, "flow", lambda doc: doc)["summary"]["request_hosts"] == ["real.example.com"]
    flow_defs.save_flow(db, {**flow(), "variables": {"v": shaped("variable")}}, create=False, now=2)
    assert flow_review.review(db, "flow", lambda doc: doc)["summary"]["request_hosts"] == []


@pytest.mark.parametrize("group", ["whole_word", "contains", "equals", "starts_with"])
@pytest.mark.parametrize("before, after", [("price?", "price!"), ("?", "!"), ("big price", "big  price")])
def test_the_summary_compares_words_of_every_list_as_the_trigger_does(db, group, before, after):
    def spec(word):
        return {**flow(), "triggers": [{"id": "t", "type": "dm_keyword", "match": {group: [word]}}]}

    flow_defs.save_flow(db, spec(before), create=True, now=1)
    flow_defs.publish(db, "flow", now=1)
    flow_defs.save_flow(db, spec(after), create=False, now=2)
    summary = flow_review.review(db, "flow", lambda doc: doc)["summary"]
    assert (summary["words_added"], summary["words_removed"]) == ([after], [before])


def saying(flow_id, word, trigger="dm_keyword", **match):
    note = {"type": "action", "next": "end", "actions": [{"type": "add_tag", "tag": "seen"}]}
    return graph_spec({"first": note}, trigger=trigger, word=word, flow_id=flow_id, **match)


def same_words(db, flow_id):
    found = flow_review.check(db, flow_id, lambda doc: doc, lang="en", ready=None)
    return [item["text"] for item in found if item["rule"] == "same_word"]


def answers(word, flow_id):
    return [f'The word "{word}" already starts the flow {flow_id}. Only one of them will answer.']


def test_the_check_compares_words_with_what_the_running_flows_answer(db):
    flow_defs.save_flow(db, saying("first", "guide"), create=True, now=1)
    flow_defs.save_flow(db, saying("second", "guide"), create=True, now=1)
    assert same_words(db, "second") == []                               # nothing is published
    flow_defs.publish(db, "first", now=1)
    flow_defs.save_flow(db, saying("first", "book"), create=False, now=2)
    assert same_words(db, "second") == answers("guide", "first")        # the live version, not the draft
    flow_defs.save_flow(db, saying("second", "book"), create=False, now=2)
    assert same_words(db, "second") == []
    flow_defs.save_flow(db, saying("second", "guide"), create=False, now=2)
    flow_defs.stop(db, "first", now=3)
    assert same_words(db, "second") == []


@pytest.mark.parametrize("live, checked, clash", [
    (("dm_keyword", {}), ("comment_keyword", {}), False),
    (("comment_keyword", {}), ("dm_keyword", {}), False),
    (("comment_keyword", {}), ("live_comment", {}), False),
    (("comment_keyword", {"media_ids": ["1"]}), ("comment_keyword", {"media_ids": ["2"]}), False),
    (("comment_keyword", {"media_ids": ["1"]}), ("comment_keyword", {"media_ids": ["2", "1"]}), True),
    (("comment_keyword", {"media_ids": ["1"]}), ("comment_keyword", {}), True),
    (("comment_keyword", {}), ("comment_keyword", {"media_ids": ["2"]}), True),
    (("comment_keyword", {"next_media": True}), ("comment_keyword", {"media_ids": ["2"]}), False),
    (("comment_keyword", {"next_media": True}), ("comment_keyword", {"next_media": True}), True),
    (("comment_keyword", {"next_media": True}), ("comment_keyword", {}), True),
])
def test_two_flows_clash_only_over_events_that_both_take(db, live, checked, clash):
    flow_defs.save_flow(db, saying("first", "guide", live[0], **live[1]), create=True, now=1)
    flow_defs.publish(db, "first", now=1)
    flow_defs.save_flow(db, saying("second", "guide", checked[0], **checked[1]), create=True, now=1)
    assert same_words(db, "second") == (answers("guide", "first") if clash else [])


def test_the_check_knows_the_post_a_waiting_flow_is_bound_to(db):
    flow_defs.save_flow(db, saying("first", "guide", "comment_keyword", next_media=True), create=True, now=1)
    flow_defs.publish(db, "first", now=1)
    with db.tx() as c:
        c.execute("UPDATE trigger_media SET media_id='111', bound_at=2, counts_from=1")
    flow_defs.save_flow(db, saying("second", "guide", "comment_keyword", media_ids=["111"]), create=True, now=3)
    assert same_words(db, "second") == answers("guide", "first")
    flow_defs.save_flow(db, saying("second", "guide", "comment_keyword", media_ids=["222"]), create=False, now=3)
    assert same_words(db, "second") == []


@pytest.mark.parametrize("kind, word, match, bound, registry, of_word, post, taken, answered", [
    # a waiting trigger answers the post it is bound to
    ("comment_keyword", "guide", {"next_media": True}, "111", "guide", ["222"], "111", False, "flow_runs"),
    ("comment_keyword", "guide", {"next_media": True}, "222", "guide", ["222"], "222", True, "flows"),
    ("comment_keyword", "guide", {"next_media": True}, None, "guide", ["222"], None, False, None),
    ("comment_keyword", "guide", {"next_media": True}, None, "guide", [], None, True, None),
    # under its own post a word also takes a typo
    ("comment_keyword", "guid", {"media_ids": ["222"]}, None, "guide", ["222"], "222", True, "flows"),
    ("comment_keyword", "guid", {"media_ids": ["333"]}, None, "guide", ["222"], "333", False, "flow_runs"),
    # a command to stop never reaches the registry, nor any flow
    ("dm_keyword", "stop", {}, None, "stop", [], None, False, None),
    ("comment_keyword", "stop", {}, None, "stop", [], "1001", True, "flows"),
])
def test_a_word_is_taken_as_the_engine_decides_it(env, kind, word, match, bound, registry, of_word, post, taken,
                                                   answered):
    note = {"type": "action", "next": "end", "actions": [{"type": "add_tag", "tag": "seen"}]}
    publish(env, graph_spec({"first": note}, trigger=kind, word=word, **match))
    if bound:
        with env.store.tx() as c:
            c.execute("UPDATE trigger_media SET media_id=?, bound_at=0, counts_from=0", (bound,))
    words.add(env.store, {**make_spec("job", registry), "media_ids": of_word}, now=env.clock())
    assert flow_review.review(env.store, "flow", lambda doc: doc)["taken_words"] == (
        [{"word": word, "by": "job"}] if taken else [])
    assert any(item["rule"] == "taken_word" for item in flow_review.check(
        env.store, "flow", lambda doc: doc, lang="en", ready=None)) is taken

    if "next_media" in match and not bound:
        return                                          # nothing to comment on yet
    feed(env, comment_env(word, media=post) if kind == "comment_keyword" else dm_env(word))
    env.engine.process_inbox()
    assert [table for table in ("flows", "flow_runs") if env.store.q(f"SELECT 1 FROM {table}")] == (
        [answered] if answered else [])


def found_in(spec):
    return {item["rule"]: item["text"] for item in flow_check.check(parse_spec(spec))}


def greeting(then, **nodes):
    button = {"type": "buttons", "buttons": [{"id": "ok", "type": "postback", "title": "OK", "next": "end"}]}
    first = {"type": "message", "blocks": [{"type": "text", "text": "Hi"}, button], "next": then}
    return graph_spec({"first": first, **nodes}, trigger="comment_keyword")


def comment(env, spec):
    publish(env, spec)
    feed(env, comment_env("go"))
    env.engine.process_inbox()
    env.run_for(120)


def test_the_check_counts_no_message_after_one_that_waits_for_a_tap(env):
    spec = greeting("more", more={"type": "message", "blocks": [{"type": "text", "text": "More"}], "next": "end"})
    assert found_in(spec)["greetings"].startswith("People who comment get 1 different")
    comment(env, spec)
    assert len(sent(env)) == 1


@pytest.mark.parametrize("source, public", [("dm", 0), ("comment", 1)])
def test_the_check_counts_the_public_reply_that_a_comment_gets(env, source, public):
    spec = greeting("reply", reply={"type": "message", "delivery": "comment_reply", "when": {"source": source},
                                    "blocks": [{"type": "text", "text": "Sent"}]})
    assert ("no_reply" in found_in(spec)) is (public == 0)
    comment(env, spec)
    assert len([url for url, _ in env.meta.posts() if url.endswith("/replies")]) == public


def delay_loop(seconds, when):
    return graph_spec({
        "first": {"type": "delay", "seconds": seconds, "next": "ask"},
        "ask": {"type": "condition", "else": "first", "branches": [{"next": "say", "when": when}]},
        "say": {"type": "message", "blocks": [{"type": "text", "text": "Open"}], "next": "end"}})


def test_a_short_loop_hits_the_step_limit_and_not_the_window(env):
    spec = delay_loop(1, {"field": "account.is_open", "op": "is_true"})
    assert "window" not in found_in(spec)
    publish(env, spec)
    say(env, "go", "m1")
    env.run_for(120)
    assert run_row(env)["error"].startswith("step_limit_exceeded") and sent(env) == []


def test_a_slow_loop_leaves_the_window_within_the_step_limit(env):
    spec = delay_loop(3600, {"field": "contact.tags", "op": "contains", "value": "late"})
    assert "Step say " in found_in(spec)["window"]
    publish(env, spec)
    save_tag(env.store, "late", "Late", create=True)
    say(env, "go", "m1")
    env.run_for(25 * 3600, step=600)
    with env.store.tx() as c:
        set_tag(c, USER, "late", present=True, now=env.clock())
    env.run_for(2 * 3600, step=600)
    run = run_row(env)
    assert (run["state"], run["error"], sent(env)) == ("failed", "message_expired", [])
    assert run["steps"] < 100
