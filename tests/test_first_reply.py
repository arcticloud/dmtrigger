"""The first answer to a comment must stay text + one postback button."""
import pytest

from conftest import graph_spec
from dmtrigger.flow_spec import ValidationError, parse_draft, parse_spec

TEXT = {"type": "text", "text": "x"}
RICH = {
    "image": [TEXT, {"type": "image", "url": "https://e.com/a.png"}],
    "quick_replies": [TEXT, {"type": "quick_replies", "replies": [{"id": "a", "title": "A", "next": "end"}]}],
    "cards": [{"type": "cards", "cards": [{"title": "t", "subtitle": "s"}]}],
}
GREET = {"type": "message", "blocks": [TEXT, {"type": "buttons", "buttons": [
    {"id": "b", "type": "postback", "title": "B", "next": "rich"}]}]}


def rich(kind="image", **kw):
    return {"type": "message", "blocks": RICH[kind], **kw}


def first_reply_paths(nodes, trigger="comment_keyword"):
    try:
        parse_spec(graph_spec(nodes, trigger=trigger))
    except ValidationError as exc:
        assert all(e["message"].startswith("first_reply: ") for e in exc.errors), exc.errors
        return [e["path"] for e in exc.errors]
    return []


@pytest.mark.parametrize("kind", RICH)
def test_rejected_directly_after_a_comment(kind):
    assert first_reply_paths({"first": rich(kind)}) == ["/nodes/first/blocks"]
    assert first_reply_paths({"first": rich(kind)}, trigger="dm_keyword") == []


@pytest.mark.parametrize("first", [
    {"type": "delay", "seconds": 5, "next": "rich"},
    {"type": "goto", "target": "rich"},
    {"type": "action", "actions": [{"type": "set_optin"}], "next": "rich"},
    {"type": "randomizer", "variants": [{"weight": 1, "next": "end"}, {"weight": 1, "next": "rich"}]},
    {"type": "condition", "branches": [{"when": {"field": "contact.email", "op": "exists"}, "next": "end"}],
     "else": "rich"},
    {"type": "message", "delivery": "comment_reply", "blocks": [TEXT], "next": "rich"},
    {"type": "message", "when": {"source": "dm"}, "blocks": [TEXT], "next": "rich"}])
def test_rejected_through_every_node_that_sends_no_private_reply(first):
    assert first_reply_paths({"first": first, "rich": rich()}) == ["/nodes/rich/blocks"]


def test_allowed_after_a_press_or_only_for_dms():
    assert first_reply_paths({"first": GREET, "rich": rich()}) == []
    assert first_reply_paths({"first": rich(when={"source": "dm"})}) == []
    assert first_reply_paths({"first": {**GREET, "next": "rich"}, "rich": rich()}) == []


POST = {"id": "p", "type": "postback", "title": "P", "next": "end"}
LINK = {"id": "u", "type": "url", "title": "U", "url": "https://e.com"}


@pytest.mark.parametrize("buttons, refused", [
    ([], True), ([LINK], True), ([POST, {**POST, "id": "q"}], True), ([LINK, POST], True), ([POST], False)])
def test_the_private_reply_has_exactly_one_postback_button(buttons, refused):
    blocks = [TEXT, {"type": "buttons", "buttons": buttons}] if buttons else [TEXT]
    spec = graph_spec({"first": {"type": "message", "blocks": blocks, "next": "end"}}, trigger="comment_keyword")
    found = [(i["path"], i["message"]) for i in parse_draft(spec)[1] if i["blocking"]]
    expected = ("/nodes/first/blocks", "first_reply: the first answer to a comment must be text with one postback button")
    assert found == ([expected] if refused else [])
    assert bool(errors := first_reply_paths({"first": spec["nodes"]["first"]})) is refused, errors
