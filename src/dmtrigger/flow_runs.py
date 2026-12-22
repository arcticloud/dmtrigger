"""Transactional creation, advancement and postback resume of FlowSpec runs.

``start``, ``advance`` and ``postback`` participate in the caller's write
transaction. They load the pinned immutable version, check consent, pauses and
current state, record the run's events, and queue at most one successor
``run_step`` job. They never start or commit a transaction and never touch the
network.

Wait metadata contract (written by the message-node worker in ``flow_runs.data``)
-------------------------------------------------------------------------------
When a message node renders postback buttons, quick replies or cards with postback buttons, the worker increments ``steps``
for that node visit, sets ``state='waiting'`` and ``current_node`` to the
message node id, and writes ``data["_wait"]`` alongside the existing
``source``/``event`` keys::

    {
      "node_id": "<message node id>",
      "generation": <int flow_runs.steps after visiting that message node>,
      "created_at": <finite Unix seconds when waiting began>,
      "expires_at": <optional finite Unix seconds; rejected at now >= expires_at>,
      "buttons": [
        {"button_id": "<id>", "nonce": "<32 lowercase hex>", "target": "<next node id>"}
      ]
    }

For every entry in ``buttons`` the worker inserts one ``run_buttons`` row
``(nonce, run_id, node_id, button_id, target, consumed_at=NULL)`` and renders
that button's payload as ``dmtrigger2:<run_id>:<node_id>:<nonce>``. ``buttons`` holds
exactly the postback buttons emitted by that message generation. No successor
``run_step`` job is enqueued while the run is waiting.

A ``question`` node waits the same way with empty ``buttons`` and an extra
``question`` object; see ``dmtrigger.questions``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import unicodedata
from typing import Any

from . import analytics, booking, hours, links, mailings, payments, variants
from .contacts import REPEATABLE_ERRORS, ContactError, _check_id, _load_from_conn, opted_out
from .delivery import enqueue
from .entrypoints import run_source, trigger_context
from .flow_spec import asked_links, asked_products, asks_follower, asks_hours, message_postbacks
from .inbox import (
    _TAKEOVER_KEY,
    _check_finite_time,
    _dump_run_data,
    _load_run_data,
    is_paused,
    set_pause,
)
from .runtime import contact_context

OUTSIDE_KEY = "_outside"
WRITING_NODES = ("message", "question", "ai_answer", "booking")
MAX_DEPTH = 8
MAX_STEPS = 100
MAX_RUNS_PER_HOUR = 30      # automatic runs per contact: stops bot-to-bot replies and flows starting each other
_SEED_MASK = (1 << 63) - 1
_FLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_INT64_MAX = (1 << 63) - 1
_STEP_LIMIT_ERROR = "step_limit_exceeded: lifetime cap of 100 steps exceeded"
_NODE_ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"
_POSTBACK_PAYLOAD = re.compile(
    r"dmtrigger2:([1-9][0-9]{0,18}):(" + _NODE_ID_PATTERN + r"):([0-9a-f]{32})"
)
_NONCE = re.compile(r"[0-9a-f]{32}")


class UnsupportedNodeError(ContactError, NotImplementedError):
    """A node needs effect handling that this storage step does not provide yet."""

    def __init__(self, node_type: str, node_id: str):
        self.node_type = node_type
        self.node_id = node_id
        ContactError.__init__(
            self,
            "unsupported_node",
            f"flow node type {node_type!r} at {node_id!r} is not supported yet",
        )


def _check_flow_id(flow_id: object) -> str:
    if not isinstance(flow_id, str) or _FLOW_ID.fullmatch(flow_id) is None:
        raise ContactError("invalid_contact", "invalid flow id")
    return flow_id


def _check_depth(depth: object) -> int:
    if type(depth) is not int or depth < 0:
        raise ContactError("invalid_contact", "depth must be a nonnegative integer")
    return depth


def _check_run_id(run_id: object) -> int:
    if type(run_id) is not int or run_id <= 0 or run_id > _INT64_MAX:
        raise ContactError("invalid_contact", "run_id must be a positive integer")
    return run_id


def _check_event_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContactError("invalid_contact", f"event {field} must be a nonempty string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ContactError(
            "invalid_contact", f"event {field} contains invalid Unicode"
        ) from None
    if field in ("id", "type", "trigger_id") and any(
        unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        for ch in value
    ):
        raise ContactError(
            "invalid_contact", f"event {field} contains control characters"
        )
    return value


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _check_json_value(value: object, seen: set[int]) -> None:
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ContactError("invalid_contact", "event must contain only finite JSON values")
        return
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ContactError("invalid_contact", "event contains invalid Unicode") from None
        return
    if isinstance(value, dict):
        ident = id(value)
        if ident in seen:
            raise ContactError("invalid_contact", "event must not be circular")
        seen.add(ident)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ContactError("invalid_contact", "event object keys must be strings")
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    raise ContactError(
                        "invalid_contact", "event contains invalid Unicode"
                    ) from None
                _check_json_value(item, seen)
        finally:
            seen.remove(ident)
        return
    if isinstance(value, list):
        ident = id(value)
        if ident in seen:
            raise ContactError("invalid_contact", "event must not be circular")
        seen.add(ident)
        try:
            for item in value:
                _check_json_value(item, seen)
        finally:
            seen.remove(ident)
        return
    raise ContactError("invalid_contact", "event must contain only JSON values")


def _canonical_json(value: object) -> str:
    try:
        _check_json_value(value, set())
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        encoded.encode("utf-8")
    except ContactError:
        raise
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeEncodeError):
        raise ContactError("invalid_contact", "event must be valid canonical JSON") from None
    return encoded


def _seed_for(flow_id: str, source_event_id: str) -> int:
    """Derive a stable, non-negative 63-bit seed from flow and event identity."""
    material = json.dumps(
        {"flow_id": flow_id, "source_event_id": source_event_id},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    return int.from_bytes(digest[:8], "big") & _SEED_MASK


def _load_published_version(c: Any, flow_id: str) -> tuple[int, str] | None:
    row = c.execute(
        "SELECT v.version, v.spec FROM flow_defs AS d "
        "JOIN flow_versions AS v ON v.flow_id = d.id AND v.version = d.active_version "
        "WHERE d.id = ? AND d.deleted_at IS NULL AND d.active_version IS NOT NULL",
        (flow_id,),
    ).fetchone()
    if row is None:
        return None
    version, raw_spec = row[0], row[1]
    if type(version) is not int or version < 1 or not isinstance(raw_spec, str):
        raise ContactError("conflict", "published flow spec is invalid")
    return version, raw_spec


def _published_entry(raw_spec: str) -> str:
    try:
        spec = json.loads(raw_spec, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, RecursionError):
        raise ContactError("conflict", "published flow spec is invalid") from None
    if not isinstance(spec, dict):
        raise ContactError("conflict", "published flow spec is invalid")
    entry = spec.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise ContactError("conflict", "published flow spec is invalid")
    return entry


def _pinned_spec(raw_spec: object) -> dict[str, Any]:
    if not isinstance(raw_spec, str):
        raise ContactError("conflict", "pinned flow spec is invalid")
    try:
        spec = json.loads(raw_spec, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, RecursionError):
        raise ContactError("conflict", "pinned flow spec is invalid") from None
    if not isinstance(spec, dict):
        raise ContactError("conflict", "pinned flow spec is invalid")
    nodes = spec.get("nodes")
    if not isinstance(nodes, dict):
        raise ContactError("conflict", "pinned flow spec is invalid")
    variables = spec.get("variables")
    if variables is not None and not isinstance(variables, dict):
        raise ContactError("conflict", "pinned flow spec is invalid")
    return spec


def _runtime_context(
    spec: dict[str, Any],
    data: dict[str, Any],
    row_source: str,
    contact: dict[str, Any],
    contact_id: str,
) -> dict[str, Any]:
    event = data.get("event")
    if event is None:
        event = {}
    elif not isinstance(event, dict):
        raise ContactError("invalid_contact", "run data event must be an object")
    source = data.get("source")
    if not isinstance(source, str) or not source.strip():
        source = row_source
    live = source == "live_comment"
    if live:
        source = "comment"                     # the same answer rules, plus no public reply
    source = run_source(source)
    variables = spec.get("variables")
    flow = copy.deepcopy(variables) if isinstance(variables, dict) else {}
    return {
        **contact_context(contact, contact_id),
        "flow": flow,
        "message": {"text": event.get("text") or ""},
        "trigger": trigger_context(event),
        "source": source,
        "private_reply_pending": source == "comment" and not data.get("_private_queued"),
        **({"live": True} if live else {}),
    }


def start(
    c: Any,
    *,
    flow_id: str,
    contact_id: str,
    event: dict,
    now: float,
    depth: int = 0,
    outside: bool = False,
) -> int | None:
    """Start one run for the live published flow or return None when skipped.

    ``outside``: not the person caused it, see mailings.may_write(). Flows started by this one inherit it.
    """
    flow_id = _check_flow_id(flow_id)
    contact_id = _check_id(contact_id)
    now_value = _check_finite_time(now, "now")
    depth_value = _check_depth(depth)
    if not isinstance(event, dict):
        raise ContactError("invalid_contact", "event must be an object")
    source_event_id = _check_event_string(event.get("id"), "id")
    source = _check_event_string(event.get("type"), "type")
    if "contact_id" in event:
        event_contact = event["contact_id"]
        if not isinstance(event_contact, str) or event_contact != contact_id:
            raise ContactError(
                "invalid_contact", "event contact_id must match contact_id"
            )
    trigger_id = event.get("trigger_id")
    if trigger_id is not None:
        trigger_id = _check_event_string(trigger_id, "trigger_id")
    data = _canonical_json({"source": source, "event": event, **({OUTSIDE_KEY: True} if outside else {})})

    if depth_value > MAX_DEPTH:
        return None

    published = _load_published_version(c, flow_id)
    if published is None:
        return None
    flow_version, raw_spec = published

    if opted_out(c, contact_id):
        return None
    if is_paused(c, contact_id, now=now_value):
        return None
    if source not in ("api", "external_event") and c.execute(
        "SELECT COUNT(*) FROM flow_runs WHERE contact_id=? AND created_at>? "
        "AND source NOT IN ('api', 'external_event')", (contact_id, now_value - 3600),
    ).fetchone()[0] >= MAX_RUNS_PER_HOUR:
        return None

    entry = _published_entry(raw_spec)
    seed = _seed_for(flow_id, source_event_id)
    cur = c.execute(
        "INSERT INTO flow_runs ("
        "flow_id, flow_version, contact_id, trigger_id, source_event_id, source, "
        "current_node, state, data, seed, steps, depth, created_at, updated_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, 0, ?, ?, ?) "
        "ON CONFLICT(flow_id, source_event_id) DO NOTHING",
        (
            flow_id,
            flow_version,
            contact_id,
            trigger_id,
            source_event_id,
            source,
            entry,
            data,
            seed,
            depth_value,
            now_value,
            now_value,
        ),
    )
    if cur.rowcount != 1:
        return None
    run_id = int(cur.lastrowid)
    try:
        enqueue(
            c,
            "run_step",
            contact_id=contact_id,
            dedupe_key=f"run:{run_id}:step:0",
            due_at=now_value,
            now=now_value,
            params={"run_id": run_id},
            run_id=run_id,
        )
    except BaseException:
        # Compensate in the caller's transaction so a suppressed enqueue error
        # cannot leave an orphan run without its initial step job.
        c.execute("DELETE FROM flow_runs WHERE id = ?", (run_id,))
        raise
    return run_id


def _fail(c: Any, run_id: int, flow_id: str, contact_id: str, node_id: str, state: str, steps: int, error: str, *,
          now: float) -> None:
    """End the run before its present step."""
    failure_key = f"run:{run_id}:step:{steps}:run_failed"
    prior_failure = c.execute("SELECT 1 FROM events WHERE event_key = ?", (failure_key,)).fetchone() is not None
    try:
        analytics.record(c, analytics.RUN_FAILED, at=now, contact_id=contact_id, flow_id=flow_id, node_id=node_id,
                         meta={"run_id": run_id, "step": steps, "error": error}, event_key=failure_key)
        if c.execute("UPDATE flow_runs SET state = 'failed', error = ?, next_due_at = NULL, updated_at = ? "
                     "WHERE id = ? AND state = ? AND steps = ?", (error, now, run_id, state, steps)).rowcount != 1:
            raise ContactError("conflict", "run state changed during advance")
    except BaseException:
        if not prior_failure:
            c.execute("DELETE FROM events WHERE event_key = ?", (failure_key,))
        raise


def advance(c: Any, run_id: int, *, now: float) -> None:
    """Advance one live run by one local node inside the caller's transaction."""
    run_id = _check_run_id(run_id)
    now_value = _check_finite_time(now, "now")
    row = c.execute(
        "SELECT r.flow_id, r.contact_id, r.source, r.current_node, r.state, r.data, "
        "r.seed, r.steps, r.next_due_at, r.error, r.updated_at, v.spec, r.flow_version, r.run_group "
        "FROM flow_runs AS r LEFT JOIN flow_versions AS v "
        "ON v.flow_id = r.flow_id AND v.version = r.flow_version "
        "WHERE r.id = ?",
        (run_id,),
    ).fetchone()
    if row is None:
        return
    (
        flow_id,
        contact_id,
        row_source,
        current_node,
        state,
        raw_data,
        seed,
        steps,
        next_due_at,
        old_error,
        old_updated,
        raw_spec,
        flow_version,
        run_group,
    ) = row

    if state == "delayed":
        if next_due_at is None:
            return
        due = _check_finite_time(next_due_at, "next_due_at")
        if due > now_value:
            return
    elif state == "waiting":
        from .questions import time_out

        time_out(c, run_id, now=now_value)
        booking.time_out(c, run_id, now=now_value)
        return
    elif state != "running":
        return

    if opted_out(c, contact_id):
        return
    if is_paused(c, contact_id, now=now_value):
        return
    contact = _load_from_conn(c, contact_id)
    if contact is None:
        return
    data = _load_run_data(raw_data)
    if _TAKEOVER_KEY in data:
        return

    if type(steps) is not int or steps < 0:
        raise ContactError("conflict", "stored run steps are invalid")

    if steps >= MAX_STEPS:
        return _fail(c, run_id, flow_id, contact_id, current_node, state, steps, _STEP_LIMIT_ERROR, now=now_value)

    if raw_spec is None:
        raise ContactError("conflict", "pinned flow spec is invalid")
    spec = _pinned_spec(raw_spec)
    nodes = spec["nodes"]
    node = nodes.get(current_node) if isinstance(current_node, str) else None
    node_type = node.get("type") if isinstance(node, dict) else None
    if node_type in WRITING_NODES and data.get(OUTSIDE_KEY) and not mailings.may_write(c, contact_id, now=now_value):
        return _fail(c, run_id, flow_id, contact_id, current_node, state, steps, mailings.CODE, now=now_value)
    context = _runtime_context(spec, data, row_source, contact, contact_id)
    from .runtime import evaluate

    if node_type == "condition" and asks_follower(node):
        from .actions import follower_status

        known, following = follower_status(c, run_id, contact_id, steps, data, now=now_value)
        if not known:
            return
        if following is not None:              # an unknown status leaves the path missing: every predicate is false
            context["contact"]["is_follower"] = following
    if node_type == "condition" and asks_hours(node):
        context["account"] = hours.account_context(hours.open_at(hours.load(c), now_value))
    if node_type == "condition" and asked_links(node):
        context["link"] = links.opened(c, run_id)
    if node_type == "condition" and asked_products(node):
        context["payment"] = payments.paid(c, contact_id, asked_products(node))
    if node_type == "ai_answer" and not context["private_reply_pending"]:
        from .ai_answers import visit

        context["ai"] = visit(c, run_id, contact_id, node, steps, data, now=now_value)
        if context["ai"] is None:
            return
    if booking.mentioned(node):
        context["booking"] = booking.context(c, contact_id, now=now_value, text=node, run_id=run_id)
    if node_type == "booking":
        out = booking.live(c, node, current_node, data, context, contact_id, run_id, now=now_value)
    else:
        out = evaluate(spec, current_node, context, seed=seed, step=steps, now=now_value)
    if not isinstance(out, dict):
        raise ContactError("conflict", "runtime evaluate returned an invalid result")
    next_node = out.get("next")
    if next_node is not None and (
        not isinstance(next_node, str) or not next_node.strip()
    ):
        raise ContactError("conflict", "runtime evaluate returned an invalid successor")
    effects = out.get("effects", [])
    if not isinstance(effects, list):
        raise ContactError("conflict", "runtime evaluate returned invalid effects")
    if node_type in WRITING_NODES and effects:
        from .flow_messages import queue_message

        question = None
        if node_type == "question":
            from .questions import supersede

            question = effects[1]
            supersede(c, contact_id, run_id, now=now_value)
        queue_message(c, run_id, flow_id, contact_id, current_node, steps, data,
                      spec, context, effects[0], next_node, seed=seed, now=now_value, question=question,
                      timeout_s=booking.timeout_s(node) if node_type == "booking" and "quick_replies" in effects[0]
                      else None)
        return

    delay_due: float | None = None
    pause = None
    if node_type == "delay":
        if len(effects) != 1 or not isinstance(effects[0], dict):
            raise ContactError("conflict", "delay node returned an invalid effect")
        effect = effects[0]
        if effect.get("type") != "delay":
            raise ContactError("conflict", "delay node returned an invalid effect")
        delay_due = _check_finite_time(effect.get("due_at"), "due_at")
    elif node_type == "action":
        from .actions import apply

        suspended, pause = apply(c, run_id, current_node, steps, data, context,
                                 effects[0]["actions"], now=now_value)
        if suspended:
            return
    elif effects:
        raise ContactError("conflict", "local node returned unexpected effects")

    visit_step = steps
    new_steps = steps + 1
    job_key: str | None = None
    job_due: float | None = None
    new_error: str | None = None
    if next_node is None:
        new_state = "done"
        new_current: str | None = None
        new_due: float | None = None
    elif new_steps >= MAX_STEPS:
        new_state = "failed"
        new_current = next_node
        new_due = None
        new_error = _STEP_LIMIT_ERROR
    elif delay_due is not None and delay_due > now_value:
        new_state = "delayed"
        new_current = next_node
        new_due = delay_due
        job_key = f"run:{run_id}:step:{new_steps}"
        job_due = delay_due
    else:
        new_state = "running"
        new_current = next_node
        new_due = None
        job_key = f"run:{run_id}:step:{new_steps}"
        job_due = now_value

    prior_job_id: int | None = None
    if job_key is not None:
        existing = c.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?", (job_key,)
        ).fetchone()
        prior_job_id = int(existing[0]) if existing is not None else None
    visit_event_key = f"run:{run_id}:step:{visit_step}:node_visited"
    failure_event_key = (
        f"run:{run_id}:step:{new_steps}:run_failed"
        if new_state == "failed"
        else None
    )
    prior_visit_event = c.execute(
        "SELECT 1 FROM events WHERE event_key = ?", (visit_event_key,)
    ).fetchone() is not None
    prior_failure_event = (
        c.execute(
            "SELECT 1 FROM events WHERE event_key = ?", (failure_event_key,)
        ).fetchone()
        is not None
        if failure_event_key is not None
        else False
    )

    visit_meta = {"run_id": run_id, "step": visit_step}
    if "variant" in out:
        variants.join_group(c, run_id)
        visit_meta.update(variant=out["variant"], version=flow_version)

    updated = False
    enqueue_attempted = False
    try:
        analytics.record(
            c,
            analytics.NODE_VISITED,
            at=now_value,
            contact_id=contact_id,
            flow_id=flow_id,
            node_id=current_node,
            meta=visit_meta,
            event_key=visit_event_key,
        )
        if new_state == "done" and run_group is not None:
            variants.record_finish(c, run_id, flow_id, contact_id, now=now_value)
        if new_state == "failed":
            analytics.record(
                c,
                analytics.RUN_FAILED,
                at=now_value,
                contact_id=contact_id,
                flow_id=flow_id,
                node_id=next_node,
                meta={"run_id": run_id, "step": new_steps, "error": _STEP_LIMIT_ERROR},
                event_key=failure_event_key,
            )
        cur = c.execute(
            "UPDATE flow_runs SET current_node = ?, state = ?, steps = ?, next_due_at = ?, "
            "error = ?, updated_at = ?, data = ? WHERE id = ? AND state = ? AND steps = ?",
            (
                new_current,
                new_state,
                new_steps,
                new_due,
                new_error,
                now_value,
                _dump_run_data(data),
                run_id,
                state,
                steps,
            ),
        )
        if cur.rowcount != 1:
            raise ContactError("conflict", "run state changed during advance")
        updated = True
        if job_key is not None:
            enqueue_attempted = True
            enqueue(
                c,
                "run_step",
                contact_id=contact_id,
                dedupe_key=job_key,
                due_at=job_due,
                now=now_value,
                params={"run_id": run_id},
                run_id=run_id,
            )
        if new_state == "done":
            analytics.record(c, analytics.FLOW_COMPLETED, at=now_value, contact_id=contact_id, flow_id=flow_id,
                             node_id=current_node, meta={"run_id": run_id}, event_key=f"run:{run_id}:completed")
        if pause is not None:
            set_pause(c, contact_id, paused=True, until=pause["until"], now=now_value)
    except BaseException:
        if updated:
            c.execute(
                "UPDATE flow_runs SET current_node = ?, state = ?, steps = ?, "
                "next_due_at = ?, error = ?, updated_at = ?, data = ? WHERE id = ?",
                (
                    current_node,
                    state,
                    steps,
                    next_due_at,
                    old_error,
                    old_updated,
                    raw_data,
                    run_id,
                ),
            )
        if not prior_visit_event:
            c.execute("DELETE FROM events WHERE event_key = ?", (visit_event_key,))
        if failure_event_key is not None and not prior_failure_event:
            c.execute("DELETE FROM events WHERE event_key = ?", (failure_event_key,))
        if new_state == "done":
            c.execute("DELETE FROM events WHERE event_key = ?", (f"run:{run_id}:completed",))
        if enqueue_attempted and job_key is not None and prior_job_id is None:
            leaked = c.execute(
                "SELECT id FROM jobs WHERE dedupe_key = ?", (job_key,)
            ).fetchone()
            if leaked is not None:
                c.execute("DELETE FROM jobs WHERE id = ?", (leaked[0],))
        raise


def _parse_postback_payload(payload: str) -> tuple[int, str, str] | None:
    match = _POSTBACK_PAYLOAD.fullmatch(payload)
    if match is None:
        return None
    run_id = int(match.group(1))
    if run_id > _INT64_MAX:
        return None
    return run_id, match.group(2), match.group(3)


def button_owner(c: Any, payload: str) -> str | None:
    """The contact who was sent the button with this payload; None for a payload we never issued."""
    parsed = _parse_postback_payload(payload)
    row = parsed and c.execute(
        "SELECT r.contact_id FROM run_buttons b JOIN flow_runs r ON r.id=b.run_id "
        "WHERE b.run_id=? AND b.node_id=? AND b.nonce=?", parsed).fetchone()
    return row[0] if row else None


def _finite_stored_time(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _pinned_postback_button(
    spec: dict[str, Any], node_id: str, button_id: str, target: str
) -> bool:
    nodes = spec["nodes"]
    node = nodes.get(node_id)
    if isinstance(node, dict) and node.get("type") == "booking":
        return target == node_id
    if not isinstance(node, dict) or node.get("type") != "message":
        return False
    if not isinstance(nodes.get(target), dict):
        return False
    return any(entry.get("id") == button_id and entry.get("next") == target
               for _, entry in message_postbacks(node))


def _ask_again(c: Any, run_id: int, contact_id: str, nonce: str, consumed_at: float, *, now: float) -> bool:
    """The last pressed button once more after its answer was refused or expired: the run repeats that very step.

    Nothing between the button and the refused message runs again. An unconfirmed message is not repeated: it may
    have arrived.
    """
    run = c.execute("SELECT contact_id, state, error, steps FROM flow_runs WHERE id = ?", (run_id,)).fetchone()
    if (run is None or run["contact_id"] != contact_id or run["state"] != "failed"
            or run["error"] not in REPEATABLE_ERRORS or run["steps"] >= MAX_STEPS
            or opted_out(c, contact_id) or is_paused(c, contact_id, now=now)):
        return False
    pressed = c.execute("SELECT 1 FROM events WHERE event_key = ?", (f"run:{run_id}:button:{nonce}:clicked",)).fetchone()
    later = c.execute("SELECT 1 FROM run_buttons WHERE run_id = ? AND consumed_at > ? LIMIT 1",
                      (run_id, consumed_at)).fetchone()
    if pressed is None or later is not None:
        return False
    c.execute("UPDATE flow_runs SET state = 'running', error = NULL, updated_at = ? WHERE id = ?", (now, run_id))
    enqueue(c, "run_step", contact_id=contact_id, run_id=run_id, params={"run_id": run_id}, due_at=now, now=now,
            dedupe_key=f"run:{run_id}:step:{run['steps']}")
    return True


def postback(c: Any, *, contact_id: str, payload: str, now: float) -> bool:
    """Resume one waiting run from a valid stored button inside the caller's tx."""
    contact_id = _check_id(contact_id)
    now_value = _check_finite_time(now, "now")
    if not isinstance(payload, str):
        raise ContactError("invalid_contact", "payload must be a string")
    parsed = _parse_postback_payload(payload)
    if parsed is None:
        return False
    run_id, node_id, nonce = parsed

    button = c.execute(
        "SELECT run_id, node_id, button_id, target, consumed_at "
        "FROM run_buttons WHERE nonce = ?",
        (nonce,),
    ).fetchone()
    if button is None:
        return False
    row_run_id, row_node_id, button_id, row_target, consumed_at = button
    if consumed_at is not None and row_run_id == run_id and row_node_id == node_id:
        return _ask_again(c, run_id, contact_id, nonce, consumed_at, now=now_value)
    if (
        type(row_run_id) is not int
        or row_run_id != run_id
        or row_node_id != node_id
        or not isinstance(button_id, str)
        or not isinstance(row_target, str)
    ):
        return False

    row = c.execute(
        "SELECT r.flow_id, r.contact_id, r.current_node, r.state, r.data, "
        "r.steps, r.next_due_at, r.error, r.updated_at, v.spec "
        "FROM flow_runs AS r LEFT JOIN flow_versions AS v "
        "ON v.flow_id = r.flow_id AND v.version = r.flow_version "
        "WHERE r.id = ?",
        (run_id,),
    ).fetchone()
    if row is None:
        return False
    (
        flow_id,
        owner_id,
        current_node,
        state,
        raw_data,
        steps,
        old_due,
        old_error,
        old_updated,
        raw_spec,
    ) = row
    if owner_id != contact_id or state != "waiting" or current_node != node_id:
        return False
    if type(steps) is not int or steps < 0:
        return False
    if opted_out(c, contact_id):
        return False
    if is_paused(c, contact_id, now=now_value):
        return False
    try:
        data = _load_run_data(raw_data)
    except ContactError:
        return False
    if _TAKEOVER_KEY in data:
        return False

    wait = data.get("_wait")
    if not isinstance(wait, dict):
        return False
    if wait.get("node_id") != node_id:
        return False
    if "job_id" in wait:
        job = c.execute("SELECT status FROM jobs WHERE id=? AND run_id=?",
                        (wait["job_id"], run_id)).fetchone()
        if job is None or job["status"] not in ("done", "unconfirmed"):
            return False
    generation = wait.get("generation")
    if type(generation) is not int or generation != steps:
        return False
    created_at = _finite_stored_time(wait.get("created_at"))
    if created_at is None or now_value < created_at:
        return False
    if "expires_at" in wait and wait["expires_at"] is not None:
        expires_at = _finite_stored_time(wait["expires_at"])
        if expires_at is None or now_value >= expires_at:
            return False

    buttons = wait.get("buttons")
    if not isinstance(buttons, list) or not buttons:
        return False
    seen_nonces: set[str] = set()
    clicked = None
    for entry in buttons:
        if not isinstance(entry, dict):
            return False
        entry_button = entry.get("button_id")
        entry_nonce = entry.get("nonce")
        entry_target = entry.get("target")
        if (
            not isinstance(entry_button, str)
            or not isinstance(entry_target, str)
            or not isinstance(entry_nonce, str)
            or _NONCE.fullmatch(entry_nonce) is None
            or entry_nonce in seen_nonces
        ):
            return False
        seen_nonces.add(entry_nonce)
        if entry_nonce == nonce:
            clicked = entry
    if clicked is None:
        return False
    if clicked.get("button_id") != button_id or clicked.get("target") != row_target:
        return False

    if not isinstance(raw_spec, str):
        return False
    try:
        spec = _pinned_spec(raw_spec)
    except ContactError:
        return False
    if not _pinned_postback_button(spec, node_id, button_id, row_target):
        return False

    new_data = dict(data)
    new_data.pop("_wait", None)
    choice = spec["nodes"][node_id]["type"] == "booking"
    if choice:
        new_data["_booking"] = {**new_data.get("_booking", {}), "pick": button_id}
    try:
        encoded_data = _dump_run_data(new_data)
    except ContactError:
        return False

    unconsumed: list[str] = []
    stored_entries: set[tuple[str, str, str]] = set()
    for item in c.execute(
        "SELECT nonce, button_id, target, consumed_at FROM run_buttons "
        "WHERE run_id = ? AND node_id = ?",
        (run_id, node_id),
    ).fetchall():
        item_nonce, item_button, item_target, item_consumed = item
        if (
            not isinstance(item_nonce, str)
            or not isinstance(item_button, str)
            or not isinstance(item_target, str)
        ):
            return False
        if item_consumed is None:
            unconsumed.append(item_nonce)
            stored_entries.add((item_nonce, item_button, item_target))
    expected_entries = {
        (entry["nonce"], entry["button_id"], entry["target"]) for entry in buttons
    }
    if stored_entries != expected_entries or nonce not in unconsumed:
        return False

    job_key = f"run:{run_id}:step:{steps}"
    event_key = f"run:{run_id}:button:{nonce}:clicked"
    prior_job = c.execute(
        "SELECT id FROM jobs WHERE dedupe_key = ?", (job_key,)
    ).fetchone()
    prior_job_id = int(prior_job[0]) if prior_job is not None else None
    prior_event = (
        c.execute("SELECT 1 FROM events WHERE event_key = ?", (event_key,)).fetchone()
        is not None
    )

    updated_run = False
    updated_buttons = False
    enqueue_attempted = False
    try:
        analytics.record(
            c,
            analytics.BUTTON_CLICKED,
            at=now_value,
            contact_id=contact_id,
            flow_id=flow_id,
            node_id=node_id,
            button_id=button_id.partition(":")[0] if choice else button_id,      # "time", not every single time
            meta={"run_id": run_id, "step": steps, "target": row_target},
            event_key=event_key,
        )
        cur = c.execute(
            "UPDATE flow_runs SET current_node = ?, state = 'running', data = ?, "
            "next_due_at = NULL, error = NULL, updated_at = ? "
            "WHERE id = ? AND state = 'waiting' AND current_node = ? AND steps = ?",
            (row_target, encoded_data, now_value, run_id, node_id, steps),
        )
        updated_run = True
        if cur.rowcount != 1:
            raise ContactError("conflict", "run state changed during postback")
        cur = c.execute(
            "UPDATE run_buttons SET consumed_at = ? "
            "WHERE run_id = ? AND node_id = ? AND consumed_at IS NULL",
            (now_value, run_id, node_id),
        )
        updated_buttons = True
        if cur.rowcount != len(unconsumed):
            raise ContactError("conflict", "button state changed during postback")
        if choice:
            from .questions import _drop_pending

            _drop_pending(c, run_id, now=now_value)              # the timeout of the message with the choices
        enqueue_attempted = True
        enqueue(
            c,
            "run_step",
            contact_id=contact_id,
            dedupe_key=job_key,
            due_at=now_value,
            now=now_value,
            params={"run_id": run_id},
            run_id=run_id,
        )
    except BaseException:
        if updated_run:
            c.execute(
                "UPDATE flow_runs SET current_node = ?, state = 'waiting', data = ?, "
                "next_due_at = ?, error = ?, updated_at = ? WHERE id = ?",
                (current_node, raw_data, old_due, old_error, old_updated, run_id),
            )
        if updated_buttons:
            for sibling_nonce in unconsumed:
                c.execute(
                    "UPDATE run_buttons SET consumed_at = NULL "
                    "WHERE nonce = ? AND consumed_at = ?",
                    (sibling_nonce, now_value),
                )
        if not prior_event:
            c.execute("DELETE FROM events WHERE event_key = ?", (event_key,))
        if enqueue_attempted and prior_job_id is None:
            leaked = c.execute(
                "SELECT id FROM jobs WHERE dedupe_key = ?", (job_key,)
            ).fetchone()
            if leaked is not None:
                c.execute("DELETE FROM jobs WHERE id = ?", (leaked[0],))
        raise
    return True


__all__ = ["UnsupportedNodeError", "advance", "postback", "start"]
