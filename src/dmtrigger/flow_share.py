"""A flow as a file that somebody else can open.

The file is built field by field from the tables below. A table names every field the validator knows and what happens
to it: copied, emptied or left out (`None`). A field that is in no table never reaches the file, and
`tests/test_flow_share.py` fails until somebody decides about it.

What belongs to the account is emptied the way the constructor marks an unfinished step, so the copy opens as a draft
that shows what to fill in. The same tables clean a file on the way in: nobody can hand over a flow that quietly sends
people's data to an address of its author.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Collection, Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

from .config import CHANNELS
from .flow_spec import (_TEMPLATE, AI_EXITS, BINARY_OPS, FOLLOWER_PATH, PAYMENT_PREFIX, ValidationError, _scan_doc,
                        parse_draft, product_buttons)

FORMAT = "dmtrigger-flow"
VERSION = 1

Rule = Callable[[Any], Any] | None
Table = Mapping[str, Rule]


def _keep(value: Any) -> Any:
    return value


def _blank(_value: Any) -> str:
    return ""


def _nothing(_value: Any) -> list:
    return []


def _pick(item: dict, table: Table) -> dict:
    return {key: rule(value) for key, value in item.items() if (rule := table.get(key)) is not None}


def _each(table: Table) -> Rule:
    return lambda items: [_pick(item, table) for item in items]


def _typed(item: dict, tables: Mapping[str, Table]) -> dict:
    return {"type": item["type"], **_pick(item, tables[item["type"]])}


def _each_typed(tables: Mapping[str, Table]) -> Rule:
    return lambda items: [_typed(item, tables) for item in items]


# What a condition compares with is the author's own text, except when it names a person, a post, an ad or a link.
PRIVATE_FIELDS = frozenset(("contact.ig_id", "contact.username", "trigger.media_id", "trigger.ad_id", "trigger.ref"))


def _is_private(field: str, value: Any) -> bool:
    if field == "contact.email":                    # "@" and "@mail.example" are rules, "ann@mail.example" is a person
        return any(isinstance(item, str) and item.strip().find("@") > 0
                   for item in (value if isinstance(value, list) else [value]))
    return field in PRIVATE_FIELDS


def _predicate(when: dict) -> dict:
    out = _pick(when, PREDICATE)
    if _is_private(when["field"], when.get("value")):
        out.pop("value", None)
    if when["field"].startswith(PAYMENT_PREFIX):
        out["field"] = PAYMENT_PREFIX
    return out


PREDICATE: Table = {"field": _keep, "op": _keep, "value": _keep}
BRANCH: Table = {"when": _predicate, "next": _keep}
VARIANT: Table = {"weight": _keep, "next": _keep}
BUTTONS: Mapping[str, Table] = {
    "url": {"id": _keep, "title": _keep, "url": _keep, "product": _blank},
    "postback": {"id": _keep, "title": _keep, "next": _keep},
}
REPLY: Table = {"id": _keep, "title": _keep, "next": _keep}
CARD: Table = {"title": _keep, "subtitle": _keep, "image_url": _keep, "buttons": _each_typed(BUTTONS)}
BLOCKS: Mapping[str, Table] = {
    "text": {"text": _keep, "variants": _keep},
    "image": {"url": _keep},
    "buttons": {"buttons": _each_typed(BUTTONS)},
    "quick_replies": {"replies": _each(REPLY)},
    "cards": {"cards": _each(CARD)},
}
ACTIONS: Mapping[str, Table] = {
    "add_tag": {"tag": _keep},
    "remove_tag": {"tag": _keep},
    "set_field": {"field": _keep, "value": _keep},
    "unset_field": {"field": _keep},
    "set_optin": {},
    "set_optout": {},
    "start_flow": {"flow_id": _blank},
    "subscribe_sequence": {"sequence": _blank},
    "unsubscribe_sequence": {"sequence": _blank},
    "http_request": {"url": _blank, "method": _keep, "body": None, "response_map": None},
    "notify_admin": {"text": _keep},
    "pause_automation": {"seconds": _keep},
    "resume_automation": {},
    # null is "assign to nobody", which is a choice of the author; an empty name is "it was somebody".
    "assign_thread": {"assignee": lambda name: None if name is None else ""},
    "set_thread_status": {"status": _keep},
}
UI: Table = {"x": _keep, "y": _keep}
WHEN: Table = {"source": _keep}
_NODE: Table = {"ui": lambda ui: _pick(ui, UI)}
NODES: Mapping[str, Table] = {kind: {**_NODE, **table} for kind, table in {
    "start": {"next": _keep},
    "end": {},
    "message": {"blocks": _each_typed(BLOCKS), "channel": None, "delivery": _keep, "next": _keep,
                "when": lambda when: _pick(when, WHEN)},
    "condition": {"branches": _each(BRANCH), "else": _keep},
    "randomizer": {"variants": _each(VARIANT)},
    "delay": {"next": _keep, "seconds": _keep, "seconds_max": _keep, "until": _keep},
    "action": {"actions": _each_typed(ACTIONS), "next": _keep},
    "goto": {"target": _keep},
    "question": {"text": _keep, "save_to": _keep, "format": _keep, "next": _keep, "retry_text": _keep,
                 "max_retries": _keep, "timeout_s": _keep, "else": _keep},
    "ai_answer": {"instructions": _keep, "save_question_from": _keep, **dict.fromkeys(AI_EXITS, _keep)},
    "booking": {"service": _blank, "manage": _keep, "day_text": _keep, "time_text": _keep, "confirmed_text": _keep,
                "pending_text": _keep, "manage_text": _keep, "cancelled_text": _keep, "none_text": _keep,
                "timeout_s": _keep, "booked": _keep, "none": _keep, "timeout": _keep},
}.items()}
_TEXT: Table = {**dict.fromkeys(("whole_word", "contains", "equals", "starts_with", "exclude", "not_contains"), _keep),
                "cooldown_s": _keep}
_COMMENT: Table = {**_TEXT, "media_ids": _nothing, "first_comment_per_user_per_post": _keep}
MATCHES: Mapping[str, Table] = {
    "comment_keyword": {**_COMMENT, "next_media": _keep},
    "live_comment": _COMMENT,
    "dm_keyword": _TEXT,
    "story_reply": _TEXT,
    "story_mention": _TEXT,
    "welcome": _TEXT,
    "default_reply": _TEXT,
    "postback": {"payload": _blank, "cooldown_s": _keep},
    "external_event": {"name": _keep, "cooldown_s": _keep},
    "tag_added": {"tag": _keep, "cooldown_s": _keep},
    "field_changed": {"field": _keep, "cooldown_s": _keep},
    "ref_link": {"ref": _nothing, "cooldown_s": _keep},
    "ad_click": {"ref": _nothing, "ad_ids": _nothing, "cooldown_s": _keep},
}


def _trigger(trigger: dict) -> dict:
    out = {"type": trigger["type"], **_pick(trigger, TRIGGER)}
    if trigger.get("match") is not None:
        out["match"] = _pick(trigger["match"], MATCHES[trigger["type"]])
    return out


TRIGGER: Table = {"id": _keep, "match": None}       # `match` depends on the type, see `_trigger`
FLOW: Table = {
    "schema": _keep, "id": None, "name": None,      # the name is the title of the file, the id is new on every account
    "entry": _keep, "variables": _keep, "triggers": lambda items: [_trigger(item) for item in items],
    "nodes": lambda nodes: {node_id: _typed(node, NODES) for node_id, node in nodes.items()},
}


def _clean(spec: dict) -> dict:
    flow = _pick(spec, FLOW)
    # A variable nobody reads any more was there for a request that is not in the file, and may be its key.
    read = {path[5:] for path in _paths(flow["nodes"]) if path.startswith("flow.")}
    flow["variables"] = {key: value for key, value in flow["variables"].items() if key in read}
    return flow


# ---------- for people who only look ----------

_HOST = re.compile(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?")


def _origin(url: object) -> str:
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
    except ValueError:
        return ""
    host = parts.netloc.rpartition("@")[2] if parts else ""
    return f"https://{host}" if parts and parts.scheme == "https" and _HOST.fullmatch(host) else ""


def _hide_requests(value: Any) -> Any:
    if isinstance(value, list):
        return [_hide_requests(item) for item in value]
    if not isinstance(value, dict):
        return value
    if value.get("type") == "http_request":
        return {"type": "http_request", "url": _origin(value.get("url")),
                **({"method": value["method"]} if value.get("method") in ("GET", "POST") else {})}
    return {key: _hide_requests(item) for key, item in value.items()}


def without_requests(spec: dict) -> dict:
    """The flow as it is drawn, for a key that may not change it. An address, a body and the variables that go into them
    can hold the key of another service, so only the host of a request stays. Takes any stored draft as it is."""
    seen = _hide_requests({key: value for key, value in spec.items() if key != "variables"})
    variables = spec.get("variables")
    if variables is not None:
        read = {path[5:] for path in _paths(seen) if isinstance(path, str) and path.startswith("flow.")}
        seen["variables"] = {key: value for key, value in variables.items() if key in read} \
            if isinstance(variables, dict) else {}
    return seen


# ---------- for an AI agent ----------

def _hide_values(value: Any) -> Any:
    if isinstance(value, list):
        return [_hide_values(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: _hide_values(item) for key, item in value.items()}
    if "field" in out and "op" in out and "value" in out:
        field = value["field"]
        if not isinstance(field, str) or _is_private(field, value["value"]):     # a broken draft: hide
            del out["value"]
    return out


def for_agent(spec: dict) -> dict:
    """The flow as the key of an AI agent sees it: without requests and without the people, posts and ads that a
    condition names. Takes any stored draft as it is."""
    if not isinstance(spec, dict):
        return {}
    # Requests once more: without_requests keeps the values of variables as they are.
    return _hide_values(_hide_requests(without_requests(spec)))


def _holds_request(value: Any) -> bool:
    if isinstance(value, dict):
        return value.get("type") == "http_request" or any(map(_holds_request, value.values()))
    return isinstance(value, list) and any(map(_holds_request, value))


def agent_may_change(spec: dict) -> bool:
    """Whether nothing of the document is hidden from an agent: only then may it write it or write over it."""
    try:
        return not _holds_request(spec) and for_agent(spec) == spec
    except Exception:
        return False


# ---------- what a flow uses ----------

def _paths(value: Any) -> Iterator[str]:
    """Everything the steps read or write by its path: templates, conditions and the place an answer is saved to."""
    if isinstance(value, str):
        yield from (found[1] for found in _TEMPLATE.finditer(value))
    elif isinstance(value, list):
        for item in value:
            yield from _paths(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "save_to" or (key == "field" and "op" in value):
                yield item
            else:
                yield from _paths(item)


def _actions(flow: dict) -> Iterator[tuple[str, dict]]:
    for node_id, node in flow["nodes"].items():
        for index, action in enumerate(node.get("actions", ())):
            yield f"/nodes/{node_id}/actions/{index}", action


def _predicates(flow: dict) -> Iterator[tuple[str, dict]]:
    for node_id, node in flow["nodes"].items():
        for index, branch in enumerate(node.get("branches", ())):
            yield f"/nodes/{node_id}/branches/{index}/when", branch["when"]


def _tags(flow: dict) -> list[str]:
    found = [trigger["match"]["tag"] for trigger in flow["triggers"] if trigger["type"] == "tag_added"]
    found += [action["tag"] for _, action in _actions(flow) if "tag" in action]
    for _, when in _predicates(flow):
        value = when.get("value")
        if when["field"] == "contact.tags":
            found += [item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str)]
    return sorted({tag for tag in found if tag.strip()})


def field_types(flow: dict) -> dict[str, str]:
    """Custom fields by key with the type they need: what is written there decides, then what it is compared with."""
    types: dict[str, str] = {}
    texts: set[str] = set()                         # a text is written there: a comparison must not retype it

    def of(value: Any) -> str:
        return "bool" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "text"

    def found(key: str, kind: str) -> None:
        if key.strip() and key not in texts and types.get(key, "text") == "text":
            types[key] = kind

    for _, action in _actions(flow):
        if "field" in action:
            found(action["field"], of(action.get("value")))
            if isinstance(action.get("value"), str):
                texts.add(action["field"])
    for node in flow["nodes"].values():
        if node["type"] == "question" and node["save_to"].startswith("field."):
            found(node["save_to"][6:], "number" if node["format"] == "number" else "text")
            if node["format"] != "number":
                texts.add(node["save_to"][6:])
    for _, when in _predicates(flow):
        if when["field"].startswith("field."):
            found(when["field"][6:], "bool" if when["op"] in ("is_true", "is_false") else of(when.get("value")))
    for trigger in flow["triggers"]:
        if trigger["type"] == "field_changed":
            found(trigger["match"]["field"], "text")
    for path in _paths(flow["nodes"]):
        if path.startswith("field."):
            found(path[6:], "text")
    return dict(sorted(types.items()))


# ---------- the file ----------

def export_flow(spec: dict, *, channel: str = "instagram") -> dict:
    """The file for a stored draft or a published version. `channel` is the messenger the flow was written for."""
    spec, _ = parse_draft(spec)
    flow = _clean(spec)
    return {"format": FORMAT, "version": VERSION, "title": spec["name"], "channel": channel,
            "uses": {"tags": _tags(flow), "fields": list(field_types(flow))}, "flow": flow}


def import_flow(document: object, *, tags: Collection[str] = (), fields: Collection[str] = (),
                messenger: Mapping[str, Any] | None = None) -> tuple[dict, list[dict]]:
    """A new draft from a file and what is left to do before it works here: `[{kind, path?, ...}]`.

    `tags` and `fields` are the keys this account has, `messenger` is the answer of `GET /channel`. Raises
    ValidationError; nothing is stored here."""
    raw = _scan_doc(document)
    if raw.get("format") != FORMAT:
        raise ValidationError([("/format", "this is not a file with a flow")])
    version = raw.get("version")
    if type(version) is not int or version < 1:
        raise ValidationError([("/version", "version must be a positive integer")])
    if version > VERSION:
        raise ValidationError([("/version", f"this file was made by a newer version of the program: it has the format "
                                            f"{version}, this one reads {VERSION}")])
    known = ("format", "version", "title", "channel", "uses", "flow")
    errors = [(f"/{key}", f"unknown field {key!r}") for key in raw if key not in known]
    errors += [("", f"missing field {key!r}") for key in ("title", "channel", "flow") if key not in raw]
    if "title" in raw and not isinstance(raw["title"], str):
        errors.append(("/title", "title must be a string"))
    if "channel" in raw and raw["channel"] not in CHANNELS:
        errors.append(("/channel", f"channel must be one of {', '.join(CHANNELS)}"))
    uses = raw.get("uses", {})
    if not isinstance(uses, dict) or uses.keys() - {"tags", "fields"} or not all(
            isinstance(keys, list) and all(isinstance(key, str) for key in keys) for keys in uses.values()):
        errors.append(("/uses", "uses has the lists tags and fields"))
    flow = raw.get("flow", {})
    if not isinstance(flow, dict) or flow.keys() & {"id", "name"}:
        errors.append(("/flow", "flow is a flow document without id and name"))
    if errors:
        raise ValidationError(errors)
    own = {"id": f"flow_{secrets.token_hex(5)}", "name": raw["title"]}
    try:
        spec, _ = parse_draft({**flow, **own})
    except ValidationError as exc:
        raise ValidationError([("/title" if error["path"] == "/name" else "/flow" + error["path"], error["message"])
                               for error in exc.errors]) from None
    spec = {**own, **_clean(spec)}
    needs = _needs(spec, messenger or {})
    needs += [{"kind": "tag", "key": key} for key in _tags(spec) if key not in tags]
    needs += [{"kind": "field", "key": key, "type": kind}
              for key, kind in field_types(spec).items() if key not in fields]
    for _, action in _actions(spec):
        if action["type"] == "assign_thread" and not action["assignee"]:
            action["assignee"] = None           # an empty name would fail a run
    return spec, needs


def _needs(spec: dict, messenger: Mapping[str, Any]) -> list[dict]:
    needs: list[dict] = []

    def add(kind: str, path: str, **more: str) -> None:
        needs.append({"kind": kind, "path": path, **more})

    for index, trigger in enumerate(spec["triggers"]):
        path, kind, match = f"/triggers/{index}", trigger["type"], trigger.get("match", {})
        if kind in messenger.get("missing_triggers", ()):
            add("trigger", path, type=kind)
        elif match.get("media_ids") == []:
            add("posts", f"{path}/match/media_ids", type=kind)
        elif kind == "ref_link" and match.get("ref") == []:
            add("link", f"{path}/match/ref")
        elif kind == "ad_click" and match.keys() & {"ref", "ad_ids"} and not (match.get("ref") or match.get("ad_ids")):
            add("ad", f"{path}/match")
        elif kind == "postback" and not match["payload"].strip():
            add("menu_button", f"{path}/match/payload")
        elif kind == "external_event" and match["name"].strip():
            add("event", f"{path}/match/name", key=match["name"])
    if not messenger.get("has_comments", True):
        for node_id, node in spec["nodes"].items():
            if node.get("delivery") == "comment_reply":
                add("public_reply", f"/nodes/{node_id}")
    for node_id, node in spec["nodes"].items():
        for path, _ in product_buttons(node):
            add("product", f"/nodes/{node_id}{path}/product")
        if node["type"] == "booking" and not node.get("manage") and not node.get("service"):
            add("service", f"/nodes/{node_id}/service")
    for path, when in _predicates(spec):
        if when["field"] == FOLLOWER_PATH and not messenger.get("knows_followers", True):
            add("follower", path)
        elif when["field"] == PAYMENT_PREFIX:
            add("product", f"{path}/field")
        elif when["op"] in BINARY_OPS and "value" not in when:
            add("value", path)
    for path, action in _actions(spec):
        kind = action["type"]
        if kind == "http_request" and not action["url"].strip():
            add("request", f"{path}/url")
        elif kind == "start_flow" and not action["flow_id"].strip():
            add("flow", f"{path}/flow_id")
        elif kind in ("subscribe_sequence", "unsubscribe_sequence") and not action["sequence"].strip():
            add("sequence", f"{path}/sequence")
        elif kind == "assign_thread" and action["assignee"] == "":
            add("assignee", f"{path}/assignee")
    return needs
