"""docs/openapi.yaml against the routes that are mounted. PyYAML is not a dependency, so the operations are read by the
fixed indentation of the file. Where it is installed, the document is also parsed and real answers are held against
its schemas."""
import json
import re
from pathlib import Path

import pytest
from conftest import graph_spec, make_spec
from test_roles import mounted

from dmtrigger.api import APIError, Request
from dmtrigger.api_bookings import booking_routes
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_hours import hours_routes
from dmtrigger.api_words import DRAFT_PATH, word_routes

DOC = (Path(__file__).resolve().parents[1] / "docs" / "openapi.yaml").read_text("utf-8")
# Answered by the transport itself, without a route.
NOT_ROUTES = {("GET", "/health")}
# Mounted routes that the file leaves out. A new route does not belong here: describe it.
UNDOCUMENTED: set = set()


def documented() -> dict:
    """(method, path) -> (x-required-scope or None, x-agent)."""
    found, section, path, current = {}, "", "", None
    for line in DOC.splitlines():
        if re.match(r"\S", line):
            section, current = line, None
        elif section != "paths:":
            continue
        elif match := re.fullmatch(r"  (/\S*):", line):
            path, current = match[1], None
        elif match := re.fullmatch(r"    (\S+):", line):
            current = None
            if match[1] in ("get", "put", "post", "patch", "delete"):
                key = match[1].upper(), path
                assert key not in found, key
                current = found[key] = [None, False]
        elif current and (match := re.fullmatch(r"      x-required-scope: (\S+)", line)):
            current[0] = match[1]
        elif current and line == "      x-agent: true":
            current[1] = True
    return {key: tuple(value) for key, value in found.items()}


def routes(env) -> dict:
    return {(r.method, r.path): (None if r.scope == "none" else r.scope, r.agent) for r in mounted(env)}


def test_every_documented_operation_exists(env):
    assert documented().keys() - routes(env).keys() - NOT_ROUTES == set()


def test_scope_and_agent_flag_are_those_of_the_route(env):
    said, real = documented(), routes(env)
    assert {key: said[key] for key in said.keys() & real.keys()} == {key: real[key] for key in said.keys() & real.keys()}
    assert said["POST", "/api/v1/mcp"] == ("read", True)


def test_every_mounted_route_is_documented(env):
    said, real = documented(), routes(env)
    assert real.keys() - said.keys() == UNDOCUMENTED
    assert {key for key, (_, agent) in real.items() if agent} <= said.keys()


def test_every_ref_resolves():
    defined, section, group = set(), "", ""
    for line in DOC.splitlines():
        if re.match(r"\S", line):
            section = line
        elif section != "components:":
            continue
        elif match := re.fullmatch(r"  (\w+):", line):
            group = match[1]
        elif match := re.fullmatch(r"    (\w+):", line):
            defined.add(f"#/components/{group}/{match[1]}")
    used = {ref.strip("'\"") for ref in re.findall(r"\$ref: *(.*)", DOC)}
    assert used and used - defined == set()


def parsed() -> dict:
    return pytest.importorskip("yaml").safe_load(DOC)


def unquoted_colons(text: str) -> list:
    """Numbers of the lines where an unquoted value holds `: `, which a YAML parser refuses. It reads the block style
    this file is written in: keys, list items, block, quoted and one-line flow values."""
    bad, quote, block, plain = [], "", None, None
    for number, line in enumerate(text.splitlines(), 1):
        content = line.lstrip()
        if quote:
            if len(re.findall(quote, content.replace("\\" + quote, ""))) % 2:
                quote = ""
            continue
        if not content:
            continue
        indent = len(line) - len(content)
        if block is not None and indent > block:
            continue
        block = None
        if plain is not None and indent > plain:
            if ": " in content or content.endswith(":"):
                bad.append(number)
            continue
        plain = None
        if content.startswith("#"):
            continue
        while content.startswith("- "):
            content, indent = content[2:], indent + 2
        key = re.match(r"""('[^']*'|"[^"]*"|[^'"\[{].*?):(?: +|$)""", content)
        value = content[key.end():] if key else content
        if not key:
            indent -= 2             # a list item goes on under its dash
        if not value:
            continue
        if value[0] in "|>":
            block = indent
        elif value[0] in "'\"":
            if value.count(value[0]) % 2:
                quote = value[0]
        elif value[0] not in "[{":
            if ": " in value or value.endswith(":"):
                bad.append(number)
            plain = indent
    return bad


def test_the_colon_check_sees_what_a_parser_refuses():
    assert unquoted_colons("a: one: two\n") == [1]
    assert unquoted_colons("a:\n  b: starts here\n    only: 409 `x`\n") == [3]
    assert unquoted_colons("- one: 1\n  and: two\n") == []       # a second key of the item
    assert unquoted_colons("- one: two: three\n") == [1]
    assert unquoted_colons("a: 'x: y'\nb: >\n  c: d: e\nc: \"first\n  second: third\"\n/p:{id}: {x: 1}\n") == []


def test_no_unquoted_value_holds_a_colon():
    assert unquoted_colons(DOC) == []


def test_the_document_is_yaml():
    assert parsed()["openapi"] == "3.0.3"


KINDS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) in (int, float),
}


def mismatches(doc: dict, schema: dict, value: object, at: str = "$") -> list:
    """Where `value` does not fit an OpenAPI 3.0 schema, by type, nullable, required, properties, items, allOf, oneOf,
    enum and $ref. As in 3.0, `nullable` widens only the `type` beside it."""
    if "$ref" in schema:
        target = doc
        for name in schema["$ref"].split("/")[1:]:
            target = target[name]
        return mismatches(doc, target, value, at)
    found = []
    kind = schema.get("type")
    if kind and not (value is None and schema.get("nullable")) and not KINDS[kind](value):
        found.append(f"{at}: not {kind}")
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{at}: not in the enum")
    if isinstance(value, dict):
        found += [f"{at}: no {name}" for name in schema.get("required", ()) if name not in value]
        for name, part in schema.get("properties", {}).items():
            if name in value:
                found += mismatches(doc, part, value[name], f"{at}.{name}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            found += mismatches(doc, schema["items"], item, f"{at}[{index}]")
    for part in schema.get("allOf", ()):
        found += mismatches(doc, part, value, at)
    if "oneOf" in schema:
        answers = [mismatches(doc, part, value, at) for part in schema["oneOf"]]
        if (fit := answers.count([])) != 1:
            found.append(f"{at}: fits {fit} of oneOf, the closest: {min(answers, key=len)}")
    return found


def test_the_schema_check_is_as_strict_as_openapi_3_0():
    closed = {"nullable": True, "allOf": [{"type": "object"}]}
    assert mismatches({}, closed, None)
    opened = {"oneOf": [{"type": "object"}, {"type": "object", "nullable": True, "enum": [None]}]}
    assert not mismatches({}, opened, None) and not mismatches({}, opened, {})
    assert mismatches({}, opened, 1)


def test_nullable_stands_only_next_to_type():
    def walk(node, at):
        if isinstance(node, dict):
            if node.get("nullable") is True and "type" not in node:
                yield at
            for name, part in node.items():
                yield from walk(part, f"{at}/{name}")
        elif isinstance(node, list):
            for index, part in enumerate(node):
                yield from walk(part, f"{at}/{index}")

    assert list(walk(parsed(), "")) == []


def call(env, routes, method, path, *, body=None, headers=None, caller=None, **params):
    """The status and the whole answer of a handler."""
    route = next(r for r in routes if (r.method, r.path) == (method, path))
    try:
        response = route.handler(Request(env.store, lambda: None, env.clock(), params, {}, headers or {},
                                         b"" if body is None else json.dumps(body).encode(), caller=caller))
    except APIError as exc:
        return exc.status, None
    return response.status, json.loads(response.body)


def answered(doc, env, routes, method, path, **request) -> object:
    """The data of a real answer, which has to fit what the document says about it."""
    status, payload = call(env, routes, method, path, **request)
    schema = doc["paths"][path][method.lower()]["responses"][str(status)]["content"]["application/json"]["schema"]
    assert mismatches(doc, schema, payload) == [], (method, path, request)
    return payload["data"]


AGENT = {"role": "agent", "name": "helper"}
OWNER = {"role": "owner", "name": "me"}


def test_answers_about_words_fit_the_document(env):
    doc, routes = parsed(), word_routes()
    word, base = "/api/v1/words/{key}", {"revision": None, "live": None}

    draft_only = answered(doc, env, routes, "PUT", DRAFT_PATH, key="gaid", body={"spec": make_spec(), **base})
    assert draft_only["spec"] is None and draft_only["draft"]["agent"] is None
    answered(doc, env, routes, "GET", word, key="gaid")
    live = answered(doc, env, routes, "POST", word + "/publish", key="gaid",
                    body={"revision": draft_only["draft"]["revision"]})
    assert live["spec"] and live["draft"] is None
    assert answered(doc, env, routes, "GET", word, key="gaid")["draft"] is None

    human = answered(doc, env, routes, "PUT", DRAFT_PATH, key="gaid",
                     body={"spec": make_spec(), "revision": None, "live": live["revision"]})
    assert human["spec"] and human["draft"]["agent"] is None
    by_agent = answered(doc, env, routes, "PUT", DRAFT_PATH, key="job", caller=AGENT,
                        body={"spec": {"key": "job"}, **base})
    assert by_agent["draft"]["agent"]["name"] == "helper" and by_agent["draft"]["issues"]
    answered(doc, env, routes, "GET", word, key="job")

    listed = answered(doc, env, routes, "GET", "/api/v1/words")
    assert [(w["key"], w["draft"]["agent"] is None) for w in listed] == [("gaid", True), ("job", False)]
    call(env, routes, "DELETE", DRAFT_PATH, key="gaid", headers={"If-Match": human["draft"]["revision"]})
    assert answered(doc, env, routes, "GET", "/api/v1/words")[0]["draft"] is None


def test_answers_about_flows_fit_the_document(env):
    doc, table = parsed(), flow_routes()
    one, review = "/api/v1/flows/{flow_id}", "/api/v1/flows/{flow_id}/review"
    message = {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"}

    made = answered(doc, env, table, "POST", "/api/v1/flows", caller=OWNER,
                    body=graph_spec({"first": message, "old": {"type": "end"}}))
    assert made["agent"] is None
    assert answered(doc, env, table, "GET", review, flow_id="flow", caller=OWNER)["agent"] is None
    call(env, table, "POST", one + "/publish", flow_id="flow", caller=OWNER)
    changed = answered(doc, env, table, "PUT", one, flow_id="flow", caller=AGENT,
                       headers={"If-Match": made["revision"]},
                       body=graph_spec({"first": message, "new": {"type": "end"}}))
    assert changed["agent"]["name"] == "helper"
    answered(doc, env, table, "GET", one, flow_id="flow", caller=OWNER)
    seen = answered(doc, env, table, "GET", review, flow_id="flow", caller=OWNER)
    assert seen["agent"] and {(s["change"], s["before"] is None, s["after"] is None) for s in seen["steps"]} == {
        ("added", True, False), ("removed", False, True)}


def test_nulls_of_working_hours_and_bookings_fit_the_document(env):
    doc = parsed()
    routes = (*hours_routes(), *booking_routes())

    def asked(method, path, body):
        schema = doc["paths"][path][method.lower()]["requestBody"]["content"]["application/json"]["schema"]
        assert mismatches(doc, schema, body) == [], (method, path)
        return answered(doc, env, routes, method, path, body=body)

    assert answered(doc, env, routes, "GET", "/api/v1/hours") is None
    service = asked("POST", "/api/v1/booking-services", {"title": "Visit", "hours": None})
    assert service["hours"] is None
    starts_at = int(env.clock()) + 86400
    asked("POST", "/api/v1/bookings", {"service": service["id"], "starts_at": starts_at, "ends_at": None})


def test_discarding_a_word_draft_is_documented_as_it_answers(env):
    operation = parsed()["paths"][DRAFT_PATH]["delete"]
    header = {p["name"]: p for p in operation["parameters"] if p["in"] == "header" and p["required"]}
    assert set(header) == {"If-Match"} and "`*`" in header["If-Match"]["description"]

    routes = word_routes()
    saved = call(env, routes, "PUT", DRAFT_PATH, key="gaid",
                 body={"spec": make_spec(), "revision": None, "live": None})[1]["data"]
    revision = saved["draft"]["revision"]
    for headers, expected in (({}, 428), ({"If-Match": "*"}, 428), ({"If-Match": "0" * 32}, 409),
                              ({"If-Match": revision}, 200)):
        status = call(env, routes, "DELETE", DRAFT_PATH, key="gaid", headers=headers)[0]
        assert status == expected and str(status) in operation["responses"], headers
