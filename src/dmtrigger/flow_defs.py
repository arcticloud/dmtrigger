"""Flow definitions: drafts and immutable published versions.

Each public write owns one Store transaction. A draft may be unfinished: saving
checks its structure through ``flow_spec.parse_draft`` and every read returns it
with its ``issues``. A stored draft is therefore never safe to run: publishing
puts it through the full ``flow_spec.parse_spec`` and the engine reads only
published versions. Reads decode fresh copies so callers can never mutate stored
state through a returned document. Publishing allocates the next version and
moves ``active_version`` in the same transaction; stopping clears that pointer,
so nothing new can start while runs stay pinned to the version they began with.
Deleting a flow is a soft delete that keeps versions and runs intact while
hiding the definition from reads and preventing future publications/updates.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import Any

from . import links, mailings, next_media
from .contact_attributes import _check_key, _decode_options, _validate_field_value
from .contacts import ContactError
from .entrypoints import REF_TOO_LONG, ref_max, run_source, trigger_context
from .flow_share import agent_may_change
from .flow_spec import (_TEMPLATE, AI_EXITS, PAYMENT_PREFIX, ValidationError, _esc, dump_spec, fill_link_matches,
                        message_postbacks, parse_draft, parse_spec, product_buttons)
from .render import matches
from .runtime import RuntimeValidationError, _reject_links, parse_answer
from .store import Store
from .triggers import _COMMENT_TRIGGER_EVENTS, _TEXT_TRIGGER_EVENTS

_FLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_MAX_OFFSET = (1 << 63) - 1
_MAX_LIMIT = 200
# Static routes under /api/v1/flows/ win over the id, so a flow of such a name could not be read, changed or deleted.
RESERVED_IDS = frozenset(("import", "simulate"))

# Before POST /stop existed, the panel stopped a flow by publishing a version without triggers and putting the draft back.
_TRIGGERS = "SELECT json_array_length(v.spec, '$.triggers') FROM flow_versions v WHERE v.flow_id = flow_defs.id"
_STATUS = f"""CASE
 WHEN active_version IS NULL THEN
  CASE WHEN EXISTS (SELECT 1 FROM flow_versions v WHERE v.flow_id = flow_defs.id) THEN 'stopped' ELSE 'draft' END
 WHEN ({_TRIGGERS} AND v.version = active_version) = 0 AND json_array_length(draft, '$.triggers') > 0
  AND ({_TRIGGERS} AND v.version < active_version ORDER BY v.version DESC LIMIT 1) > 0 THEN 'stopped'
 ELSE 'live' END"""
_FLOW_COLUMNS = f"id, name, draft, active_version, created_at, updated_at, {_STATUS} AS status, agent_name, agent_at"
Targets = tuple[set[str], set[str], bool, bool, set[str], dict, int, set[str], dict[str, tuple[str, list[str]]]]
_GONE = {"sequence": "this sequence does not exist", "flow_id": "this flow does not exist",
         "product": "this product does not exist",
         "model": "no AI model is set up: add the table [ai] to account.toml and restart the program",
         "links": "the links do not fit into one message", "service": "this service does not exist",
         "field": "this field does not exist",
         "answer": "the answers of this question do not fit the type of this field"}
_BAD_TAG = "a tag key is at most 40 latin letters, digits, '_' and '-', the first one a letter or digit"
_NO_LINK = ("a link cannot be sent in the first answer to a comment or in a reply under it: "
            "send the link after the tap")
_NO_COMMENT = ('a reply under a comment needs a comment, and a run can get here without one: '
               'set "when": {"source": "comment"}')
_VERSION_COLUMNS = "flow_id, version, spec, created_at"


class FlowError(ValueError):
    """Typed flow-definition error with a stable API-safe code and details."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: list[dict[str, str]] | None = None,
    ):
        self.code = str(code)
        self.message = str(message) if message is not None else self.code
        self.details = [dict(item) for item in details] if details else []
        # Parser errors use ``errors``; keep the same attribute for validation failures.
        self.errors = self.details
        super().__init__(self.message)


def _check_id(flow_id: object) -> str:
    if not isinstance(flow_id, str) or _FLOW_ID.fullmatch(flow_id) is None:
        raise FlowError("invalid_flow", "invalid flow id")
    return flow_id


def _check_time(now: object) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp")
    try:
        value = float(now)
    except (OverflowError, ValueError):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp") from None
    if not math.isfinite(value):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp")
    return value


def _check_page(limit: object, offset: object) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
        raise FlowError("invalid_flow", "limit must be between 1 and 200")
    if type(offset) is not int or not 0 <= offset <= _MAX_OFFSET:
        raise FlowError("invalid_flow", "offset must be between 0 and 2**63-1")
    return limit, offset


def _checked(parse: Callable[[object], Any], raw: object) -> Any:
    try:
        return parse(raw)
    except ValidationError as exc:
        raise FlowError("invalid_flow", str(exc), exc.errors) from None


def _issues(draft: object, targets: Targets) -> list[dict[str, Any]]:
    """What is missing in a stored draft. One written by an older release may even be broken: reading it must work."""
    try:
        issues = parse_draft(draft)[1]
    except ValidationError as exc:
        return [{**error, "blocking": True} for error in exc.errors]
    return issues + [{**error, "blocking": True} for error in _dead_ends(draft, targets)]


def _targets(c: sqlite3.Connection) -> Targets:
    """Sequences and flows an action can point to, whether it may add people to a sequence, whether there is a model
    for AI answers, the payment products, how many links a message can hold, the longest ref, the services
    people can book, and the type and options of every contact field."""
    return ({row[0] for row in c.execute("SELECT key FROM sequences WHERE deleted_at IS NULL")},
            {row[0] for row in c.execute("SELECT id FROM flow_defs WHERE deleted_at IS NULL")},
            mailings.allowed(c),
            c.execute("SELECT 1 FROM account_state WHERE key='ai_ready' AND value='true'").fetchone() is not None,
            {row[0] for row in c.execute("SELECT id FROM payment_products")},
            links.limits(c), ref_max(c),
            {row[0] for row in c.execute("SELECT id FROM booking_services WHERE deleted_at IS NULL")},
            {row[0]: (row[1], _decode_options(row[2], strict=False))
             for row in c.execute("SELECT key, type, options FROM custom_fields")})


def _refusal(check: Callable[..., Any], *args: Any) -> str | None:
    """Why the contact registry would refuse this at run time, None when it takes it."""
    try:
        check(*args)
    except ContactError as exc:
        return str(exc)
    return None


def _booked_services(path: str, value: Any) -> Iterator[tuple[str, str]]:
    """The services whose booking the texts name, each with the place of the text."""
    if isinstance(value, str):
        for found in _TEMPLATE.finditer(value):
            root, _, rest = found[1].partition(".")
            service, dot, _ = rest.partition(".")
            if root == "booking" and service and dot:
                yield path, service
    elif isinstance(value, (dict, list)):
        for key, item in value.items() if isinstance(value, dict) else enumerate(value):
            yield from _booked_services(f"{path}/{_esc(str(key))}", item)


def _never_fits(fmt: str, field_type: str, options: list[str]) -> bool:
    """Whether the field refuses every answer the question can take. As questions._save writes it: a number format gives
    a number field a number, everything else is a string. So a number field takes no other format and a bool field
    takes nothing. A date has inner hyphens, which an email (no "@" in a date), a phone (digits only) and a number never
    give. An enum needs one option which the format can store exactly as it is written."""
    if field_type == "number":
        return fmt != "number"
    if field_type == "date":
        return fmt != "text"
    if field_type == "enum":
        for option in options:
            value = parse_answer(fmt, option)
            if value is not None and (value if isinstance(value, str) else option.strip()) == option:
                return False
        return True
    return field_type == "bool"


def _dead_ends(spec: Any, targets: Targets) -> list[dict[str, str]]:
    """What can never work in a well-formed document: a sequence or a flow which does not exist, a product or a service
    which is gone, a mailing which is not allowed, a step that needs a model while none is set up, more links than a
    message holds, a link whose ref the messenger drops, a tag key or a field value the contact registry refuses, a
    write to a field which does not exist, a question whose answers its field never takes. Empty names are gaps already,
    except those of the fields an action writes or clears: they are reported here."""
    sequences, flows, mailings_allowed, model, products, limits, longest, services, fields = targets
    out = [{"path": f"/triggers/{i}/match/ref/{n}", "message": REF_TOO_LONG.format(longest)}
           for i, trigger in enumerate(spec.get("triggers", ())) if trigger["type"] == "ref_link"
           for n, ref in enumerate((trigger.get("match") or {}).get("ref") or ()) if len(ref) > longest]
    for node_id, node in spec["nodes"].items():
        if node["type"] == "ai_answer" and not model:
            out.append({"path": f"/nodes/{node_id}", "message": _GONE["model"]})
        if node["type"] == "message" and links.never_fit(node, limits):
            out.append({"path": f"/nodes/{node_id}/blocks", "message": _GONE["links"]})
        if (node["type"] == "booking" and not node.get("manage") and node.get("service")
                and node["service"] not in services):
            out.append({"path": f"/nodes/{node_id}/service", "message": _GONE["service"]})
        if node["type"] == "question":
            root, _, key = node["save_to"].partition(".")
            if root == "field" and key:
                problem = ("field" if key not in fields
                           else "answer" if _never_fits(node["format"], *fields[key]) else None)
                if problem:
                    out.append({"path": f"/nodes/{node_id}/save_to", "message": _GONE[problem]})
        out += [{"path": path, "message": _GONE["service"]}
                for path, service in _booked_services(f"/nodes/{node_id}", node) if service not in services]
        for index, branch in enumerate(node["branches"] if node["type"] == "condition" else ()):
            path = branch["when"]["field"].split(".")
            if path[0] == "booking" and len(path) > 1 and path[1] and path[1] not in services:
                out.append({"path": f"/nodes/{node_id}/branches/{index}/when/field", "message": _GONE["service"]})
        for index, action in enumerate(node["actions"] if node["type"] == "action" else ()):
            path = f"/nodes/{node_id}/actions/{index}"
            if action["type"] == "subscribe_sequence" and not mailings_allowed:
                out.append({"path": path, "message": mailings.MESSAGE})
            elif action["type"] in ("subscribe_sequence", "unsubscribe_sequence"):
                if action["sequence"] and action["sequence"] not in sequences:
                    out.append({"path": f"{path}/sequence", "message": _GONE["sequence"]})
            elif action["type"] == "start_flow" and action["flow_id"] and action["flow_id"] not in flows:
                out.append({"path": f"{path}/flow_id", "message": _GONE["flow_id"]})
            elif action["type"] in ("add_tag", "remove_tag"):
                if action["tag"].strip() and _refusal(_check_key, action["tag"]):
                    out.append({"path": f"{path}/tag", "message": _BAD_TAG})
            elif action["type"] == "set_field":
                if action["field"] not in fields:
                    out.append({"path": f"{path}/field", "message": _GONE["field"]})
                else:                                   # the run writes the value as it stands, templates and all
                    problem = _refusal(_validate_field_value, *fields[action["field"]], action["value"])
                    if problem:
                        out.append({"path": f"{path}/value", "message": problem})
            elif action["type"] == "unset_field" and action["field"] not in fields:
                out.append({"path": f"{path}/field", "message": _GONE["field"]})
            elif action["type"] == "http_request":
                out += [{"path": f"{path}/response_map/{_esc(key)}", "message": _GONE["field"]}
                        for key in action.get("response_map", ()) if key not in fields]
        named = [(f"{path}/product", btn["product"]) for path, btn in product_buttons(node)]
        named += [(f"/branches/{index}/when/field", branch["when"]["field"][len(PAYMENT_PREFIX):])
                  for index, branch in enumerate(node.get("branches", ()))
                  if branch["when"]["field"].startswith(PAYMENT_PREFIX)]
        out += [{"path": f"/nodes/{node_id}{path}", "message": _GONE["product"]}
                for path, product in named if product and product not in products]
    return out + _refused_sends(spec)


def _run_kind(trigger_type: str) -> tuple[str, bool]:
    """What `when.source` is compared with in a run that such a trigger started, and whether it answers a live video."""
    event = {**_TEXT_TRIGGER_EVENTS, **_COMMENT_TRIGGER_EVENTS, "welcome": "dm"}.get(trigger_type, trigger_type)
    return ("comment", True) if event == "live_comment" else (run_source(event), False)


def _has_link(node: dict) -> bool:
    """Whether a text of the message, as the author wrote it, holds what the runtime refuses to send as a link. What a
    template puts there is known only then."""
    try:
        for block in node["blocks"]:
            if block["type"] == "text":
                for text in (block["text"], *block.get("variants", ())):
                    _reject_links(_TEMPLATE.sub(" ", text), "")
    except RuntimeValidationError:
        return True
    return False


# Runs of these kinds never have a post. A story may come with an id, so nothing is decided about its runs.
_NO_POST = frozenset(("dm", "postback", "external_event", "tag_added", "field_changed"))


def _without_comment(node: dict, source: str) -> list:
    """Where a run that no comment started may go from a condition which asks about the post. A branch on the post is
    decided as the runtime does where the run surely has none, the other branches may go either way."""
    if source not in _NO_POST:
        return []                                             # it may let only those with a comment through
    context, ways = {"trigger": trigger_context({})}, []
    for branch in node["branches"]:
        if branch["when"]["field"] != "trigger.media_id":
            ways.append(branch.get("next"))
        elif matches(branch["when"], context):
            return ways + [branch.get("next")]                # the first true branch wins
    return ways + [node.get("else")]


def _reached_messages(spec: dict) -> Iterator[tuple[str, str, bool, bool]]:
    """Walks from each kind of trigger the way a run goes and yields every message step it can send: its id, what
    started the run, whether that was a live video and whether the first answer is still to be sent."""
    nodes = spec["nodes"]
    for source, live in sorted({_run_kind(trigger["type"]) for trigger in spec.get("triggers", ())}):
        comment = source == "comment"
        seen, todo = set(), [(spec["entry"], comment)]       # a step and whether the first answer is still to be sent
        while todo:
            node_id, first = todo.pop()
            if (node_id, first) in seen or node_id not in nodes:    # a draft may have lines that lead nowhere yet
                continue
            seen.add((node_id, first))
            node = nodes[node_id]
            if node["type"] == "message" and (node.get("when") or {}).get("source") in (None, source):
                yield node_id, source, live, first
                if node.get("delivery") != "comment_reply":
                    presses = [entry.get("next") for _, entry in message_postbacks(node)]
                    if presses:
                        # The message waits for a press. Its `next` is only the reply under the comment which follows
                        # the first answer at once.
                        reply = node.get("next")
                        if first and nodes.get(reply, {}).get("delivery") == "comment_reply":
                            todo.append((reply, first))
                        todo += [(target, False) for target in presses]
                        continue
                    if first:
                        continue                              # the first answer has one button: a gap already
            elif first and node["type"] in ("question", "ai_answer", "booking"):
                continue                                      # none of them can be the first answer: a gap already
            elif not comment and any(branch["when"]["field"] == "trigger.media_id"
                                     for branch in node.get("branches", ())):
                todo += [(target, first) for target in _without_comment(node, source)]
                continue
            targets = [node.get(key) for key in ("next", "else", "target", "booked", "none", "timeout", *AI_EXITS)]
            targets += [item.get("next") for item in (*node.get("branches", ()), *node.get("variants", ()))]
            todo += [(target, first) for target in targets]


def _refused_sends(spec: dict) -> list[dict[str, str]]:
    """Messages which the runtime is bound to refuse: a link in the first answer to a comment or in a reply under it,
    and a reply under a comment in a run which no comment started."""
    found = {}
    for node_id, source, live, first in _reached_messages(spec):
        node = spec["nodes"][node_id]
        if node.get("delivery") == "comment_reply":
            if source != "comment":
                found[node_id] = _NO_COMMENT
            elif not live and _has_link(node):
                found[node_id] = _NO_LINK
        elif first and _has_link(node):
            found[node_id] = _NO_LINK
    return [{"path": f"/nodes/{node_id}/blocks", "message": message} for node_id, message in found.items()]


def _decode(raw: object) -> dict[str, Any]:
    return json.loads(raw)  # type: ignore[arg-type]


def _flow_shape(c: sqlite3.Connection, row: Any, targets: Targets) -> dict[str, Any]:
    draft = _decode(row[2])
    return {
        "id": row[0],
        "name": row[1],
        "draft": draft,
        "revision": _revision(row[2]),
        "issues": _issues(draft, targets),
        "status": row[6],
        "active_version": row[3],
        "created_at": row[4],
        "updated_at": row[5],
        "next_media": next_media.states(c, row[0]),
        "agent": _agent_mark(row[7], row[8]),
    }


def _agent_mark(name: Any, at: Any) -> dict[str, Any] | None:
    """Who prepared the draft, while it waits for a person to publish it."""
    return None if at is None else {"name": name, "at": at}


def _version_shape(row: Any) -> dict[str, Any]:
    return {
        "flow_id": row[0],
        "version": row[1],
        "spec": _decode(row[2]),
        "created_at": row[3],
    }


def _revision(stored: str) -> str:
    """Names the content of a draft: it changes with every real edit and survives publishing and stopping."""
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:32]


def _live_row(c: sqlite3.Connection, flow_id: str) -> sqlite3.Row | None:
    return c.execute(
        f"SELECT {_FLOW_COLUMNS} FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
        (flow_id,),
    ).fetchone()


def list_flows(db: Store, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Return live flows ordered by id, bounded by validated pagination. `live_triggers` are those of the published
    version, none when nothing is published."""
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        rows = c.execute(
            f"SELECT {_FLOW_COLUMNS}, (SELECT json_extract(v.spec, '$.triggers') FROM flow_versions v "
            "WHERE v.flow_id = flow_defs.id AND v.version = active_version) AS live_triggers FROM flow_defs "
            "WHERE deleted_at IS NULL ORDER BY id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        targets = _targets(c)
        return [{**_flow_shape(c, row, targets), "live_triggers": json.loads(row["live_triggers"] or "[]")}
                for row in rows]


def get_flow(db: Store, flow_id: str) -> dict[str, Any]:
    """Return one live flow with its current draft and active version pointer."""
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        row = _live_row(c, flow_id)
        if row is None:
            raise FlowError("not_found", "flow not found")
        return _flow_shape(c, row, _targets(c))


def same_content(a: dict, b: dict) -> bool:
    """Whether two documents are the same flow. The order of keys does not count, except in `variables`: render.py
    writes their objects out as they are. Unlike ==, it tells true from 1."""
    def canon(doc: dict) -> tuple[str, str]:
        doc = fill_link_matches(deepcopy(doc))          # an earlier build stored link triggers without a match
        return json.dumps(doc, sort_keys=True), json.dumps(doc.get("variables"))

    return canon(a) == canon(b)


def _is_live_content(c: sqlite3.Connection, flow_id: str, draft: dict) -> bool:
    row = c.execute("SELECT v.spec FROM flow_defs d JOIN flow_versions v ON v.flow_id = d.id "
                    "AND v.version = d.active_version WHERE d.id = ?", (flow_id,)).fetchone()
    return row is not None and same_content(draft, _decode(row[0]))


def save_flow(
    db: Store, spec: dict, *, create: bool, now: float, revision: str | None = None, agent: str | None = None
) -> dict[str, Any]:
    """Create a flow or update a live flow's draft and name. The draft may be unfinished but not broken.

    With `revision` an update succeeds only over that very draft, or when the same content is already stored, which
    makes a repeated request harmless.

    `agent` is the name of the key of an AI agent. Only the exact revision passes then, neither the stored draft nor the
    new one may hold anything that is hidden from agents, and the draft is marked as waiting for a person."""
    if type(create) is not bool:
        raise FlowError("invalid_flow", "create must be a boolean")
    timestamp = _check_time(now)
    normalized, _ = _checked(parse_draft, spec)
    flow_id = _check_id(normalized["id"])
    if create and flow_id in RESERVED_IDS:
        raise FlowError("invalid_flow", f"the id {flow_id!r} is reserved by the server, choose another id")
    name = normalized["name"]
    encoded = dump_spec(normalized)

    with db.tx() as c:
        documents = [spec, normalized]
        if not create:
            row = c.execute(
                "SELECT deleted_at, draft FROM flow_defs WHERE id = ?", (flow_id,)
            ).fetchone()
            if row is None or row[0] is not None:
                raise FlowError("not_found", "flow not found")
            if _revision(row[1]) != revision and (
                    agent is not None
                    or revision is not None and dump_spec(fill_link_matches(_decode(row[1]))) != encoded):
                raise FlowError("conflict", "the draft was changed since this revision")
            documents.append(_decode(row[1]))
        if agent is not None and not all(map(agent_may_change, documents)):
            raise FlowError("person_only", "only a person can change this flow: it holds a request or other data "
                                           "that is hidden from agents")
        if create:
            existing = c.execute(
                "SELECT id FROM flow_defs WHERE id = ?", (flow_id,)
            ).fetchone()
            if existing is not None:
                raise FlowError("already_exists", "flow already exists")
            try:
                c.execute(
                    "INSERT INTO flow_defs "
                    "(id, name, draft, active_version, created_at, updated_at, deleted_at) "
                    "VALUES (?, ?, ?, NULL, ?, ?, NULL)",
                    (flow_id, name, encoded, timestamp, timestamp),
                )
            except sqlite3.IntegrityError:
                raise FlowError("already_exists", "flow already exists") from None
        else:
            cur = c.execute(
                "UPDATE flow_defs SET name = ?, draft = ?, updated_at = ? "
                "WHERE id = ? AND deleted_at IS NULL",
                (name, encoded, timestamp, flow_id),
            )
            if cur.rowcount != 1:
                raise FlowError("not_found", "flow not found")
        if agent is not None:
            c.execute("UPDATE flow_defs SET agent_name = ?, agent_at = ? WHERE id = ?", (agent, timestamp, flow_id))
        elif not create and _is_live_content(c, flow_id, normalized):
            c.execute("UPDATE flow_defs SET agent_name = NULL, agent_at = NULL WHERE id = ?", (flow_id,))
        row = _live_row(c, flow_id)
        assert row is not None
        return _flow_shape(c, row, _targets(c))


def delete_flow(db: Store, flow_id: str, *, now: float) -> None:
    """Soft-delete a live flow without cascading to versions or runs."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        cur = c.execute(
            "UPDATE flow_defs SET deleted_at = ?, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL",
            (timestamp, timestamp, flow_id),
        )
        if cur.rowcount != 1:
            raise FlowError("not_found", "flow not found")


def versions(db: Store, flow_id: str) -> list[dict[str, Any]]:
    """Return immutable published versions of a live flow in ascending order."""
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        exists = c.execute(
            "SELECT 1 FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
            (flow_id,),
        ).fetchone()
        if exists is None:
            raise FlowError("not_found", "flow not found")
        rows = c.execute(
            f"SELECT {_VERSION_COLUMNS} FROM flow_versions "
            "WHERE flow_id = ? ORDER BY version ASC",
            (flow_id,),
        ).fetchall()
        return [_version_shape(row) for row in rows]


def publish(db: Store, flow_id: str, *, now: float, revision: str | None = None,
            unseen_ok: bool = True) -> dict[str, Any]:
    """Atomically snapshot the draft as the next immutable version and activate it.

    This is the gate between a draft and the engine: an unfinished draft, or one that leads to a sequence or a flow
    which does not exist, to a mailing which is not allowed, or has links that cannot work,
    is refused with everything that is wrong. A tag nobody has created yet is created: without it a run would stop
    at the step that puts it on a person.

    `revision` names the draft that was looked at: another one is refused. Without it and without `unseen_ok` a draft
    of an agent is refused."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        flow = c.execute(
            "SELECT draft, active_version, agent_at FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
            (flow_id,),
        ).fetchone()
        if flow is None:
            raise FlowError("not_found", "flow not found")
        if revision is not None and _revision(flow[0]) != revision:
            raise FlowError("conflict", "the draft was changed since this revision")
        if revision is None and not unseen_ok and flow[2] is not None:
            raise FlowError("review_required", "an agent prepared this draft: review it and send its revision in If-Match")
        draft = _decode(flow[0])
        targets = _targets(c)
        errors = [(issue["path"], issue["message"]) for issue in _issues(draft, targets) if issue["blocking"]]
        try:
            spec = dump_spec(parse_spec(draft))
        except ValidationError as exc:              # the last gate: it may name what the issues did not
            errors += [(error["path"], error["message"]) for error in exc.errors]
        if errors:
            refusal = ValidationError(list(dict.fromkeys(errors)))
            raise FlowError("invalid_flow", str(refusal), refusal.errors)
        row = c.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM flow_versions WHERE flow_id = ?",
            (flow_id,),
        ).fetchone()
        assert row is not None
        version = int(row[0])
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at) "
            "VALUES (?, ?, ?, ?)",
            (flow_id, version, spec, timestamp),
        )
        parsed = json.loads(spec)
        c.executemany("INSERT INTO tags (key, name) VALUES (?1, ?1) ON CONFLICT(key) DO NOTHING", sorted(
            {(action["tag"],) for node in parsed["nodes"].values() for action in node.get("actions", [])
             if action["type"] in ("add_tag", "remove_tag")}))
        next_media.on_publish(c, flow_id, parsed, live=flow[1] is not None, now=timestamp)
        cur = c.execute(
            "UPDATE flow_defs SET active_version = ?, updated_at = ?, agent_name = NULL, agent_at = NULL "
            "WHERE id = ? AND deleted_at IS NULL",
            (version, timestamp, flow_id),
        )
        if cur.rowcount != 1:
            raise FlowError("not_found", "flow not found")
        version_row = c.execute(
            f"SELECT {_VERSION_COLUMNS} FROM flow_versions "
            "WHERE flow_id = ? AND version = ?",
            (flow_id, version),
        ).fetchone()
        assert version_row is not None
        return _version_shape(version_row)


def stop(db: Store, flow_id: str, *, now: float) -> dict[str, Any]:
    """Start no new runs until the next publication. Repeating it changes nothing.

    Runs already going keep their pinned version to the end: messages after a pause, buttons and answers still work."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        c.execute(
            "UPDATE flow_defs SET active_version = NULL, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL AND active_version IS NOT NULL",
            (timestamp, flow_id),
        )
        row = _live_row(c, flow_id)
        if row is None:
            raise FlowError("not_found", "flow not found")
        return _flow_shape(c, row, _targets(c))
