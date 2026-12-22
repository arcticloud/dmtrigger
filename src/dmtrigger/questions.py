"""A run waiting at a `question` node: the next DM of the contact is its answer.

Every function works in the caller's transaction. `flow_runs.data["_wait"]` carries, besides the keys shared with
button waits, `question: {retry_text, retries_left, timeout_s}`, `asked_at` (the question reached Meta; earlier DMs are
not answers) and `expires_at`. The timeout is an ordinary `run_step` job: `advance` on a waiting run lands in `time_out`.
While a human has the conversation the run is `paused`, so its DMs are not answers and the timeout job is held.
"""
from __future__ import annotations

import json
from typing import Any

from . import analytics
from .contacts import ContactError, _update_contact_conn, _validate_profile, opted_out
from .delivery import enqueue
from .inbox import _TAKEOVER_KEY, _dump_run_data, _load_run_data, is_paused, mark_taken, message_mark
from .window import dm_window

SUPERSEDED = "question_superseded"


def _waiting(c: Any, contact_id: str) -> list[tuple[Any, dict]]:
    """The contact's runs that wait at a question, newest first, with their decoded data."""
    rows = c.execute(
        "SELECT r.*, v.spec FROM flow_runs r JOIN flow_versions v "
        "ON v.flow_id=r.flow_id AND v.version=r.flow_version "
        "WHERE r.contact_id=? AND r.state='waiting' ORDER BY r.id DESC", (contact_id,)).fetchall()
    found = []
    for row in rows:
        data = _load_run_data(row["data"])
        if isinstance(data.get("_wait"), dict) and data["_wait"].get("question") and _TAKEOVER_KEY not in data:
            found.append((row, data))
    return found


def _drop_pending(c: Any, run_id: int, *, now: float) -> None:
    """Cancel the timeout and a retry that has not left yet; a queued public reply of the run stays."""
    pending = "SELECT id FROM jobs WHERE run_id=? AND status='pending' AND kind IN ('run_step','send_dm')"
    c.execute(f"UPDATE messages SET status='cancelled' WHERE status='queued' AND job_id IN ({pending})", (run_id,))
    c.execute(f"UPDATE jobs SET status='cancelled', updated_at=? WHERE id IN ({pending})", (now, run_id))


def _leave(c: Any, row: Any, data: dict, target: str | None, *, now: float,
           state: str | None = None, error: str | None = None) -> None:
    """Close the question. The run continues at `target`, or ends when there is none."""
    run_id = row["id"]
    _drop_pending(c, run_id, now=now)
    data.pop("_wait")
    state = state or ("running" if target is not None else "done")
    c.execute("UPDATE flow_runs SET state=?, current_node=?, error=?, data=?, updated_at=? WHERE id=?",
              (state, target, error, _dump_run_data(data), now, run_id))
    if state == "running":
        enqueue(c, "run_step", contact_id=row["contact_id"], run_id=run_id, params={"run_id": run_id},
                due_at=now, now=now, dedupe_key=f"run:{run_id}:step:{row['steps']}")
    elif state == "failed":
        analytics.record(c, analytics.RUN_FAILED, at=now, contact_id=row["contact_id"], flow_id=row["flow_id"],
                         node_id=target, meta={"run_id": run_id, "error": error},
                         event_key=f"run:{run_id}:step:{row['steps']}:run_failed")
    elif state == "done":
        analytics.record(c, analytics.FLOW_COMPLETED, at=now, contact_id=row["contact_id"], flow_id=row["flow_id"],
                         node_id=row["current_node"], meta={"run_id": run_id}, event_key=f"run:{run_id}:completed")


def supersede(c: Any, contact_id: str, run_id: int, *, now: float) -> None:
    """A newer run is about to ask: an older open question would otherwise swallow the DM after the answer."""
    for row, data in _waiting(c, contact_id):
        if row["id"] != run_id:
            _leave(c, row, data, row["current_node"], now=now, state="cancelled", error=SUPERSEDED)


def time_out(c: Any, run_id: int, *, now: float) -> None:
    owner = c.execute("SELECT contact_id FROM flow_runs WHERE id=?", (run_id,)).fetchone()
    if opted_out(c, owner["contact_id"]) or is_paused(c, owner["contact_id"], now=now):
        return
    for row, data in _waiting(c, owner["contact_id"]):
        if row["id"] == run_id and now >= data["_wait"].get("expires_at", float("inf")):
            node = json.loads(row["spec"])["nodes"][row["current_node"]]
            _leave(c, row, data, node.get("else"), now=now)


def _save(c: Any, row: Any, node: dict, text: str, *, now: float) -> bool:
    """Store a fitting answer through the contact and field validators; False when it does not fit."""
    from .runtime import parse_answer

    value = parse_answer(node["format"], text)
    if value is None:
        return False
    root, _, key = node["save_to"].partition(".")
    if not isinstance(value, str):
        field = c.execute("SELECT type FROM custom_fields WHERE key=?", (key,)).fetchone()
        if root == "contact" or (field is not None and field["type"] != "number"):
            value = text.strip()                     # a number kept in a text property stays as it was typed
    try:
        if root == "contact":
            _update_contact_conn(c, row["contact_id"], _validate_profile({key: value}), now=now)
        else:
            from .actions import _set_field

            _set_field(c, row["contact_id"], key, value, now=now, depth=row["depth"] + 1)
    except ContactError as exc:
        if exc.code != "invalid_contact":
            raise                                    # the field is gone: the flow is broken, not the answer
        return False
    return True


def answer(c: Any, contact_id: str, text: str, *, external_id: str, at: float, now: float) -> bool:
    """Give a typed DM to the question the contact was asked last. True when a run consumed it."""
    waiting = _waiting(c, contact_id)
    if not waiting or opted_out(c, contact_id) or is_paused(c, contact_id, now=now):
        return False
    row, data = waiting[0]
    wait, run_id = data["_wait"], row["id"]
    if "asked_at" not in wait or at < wait["asked_at"] or at >= wait.get("expires_at", float("inf")):
        return False
    mark_taken(c, external_id, run_id=run_id)
    node, question = json.loads(row["spec"])["nodes"][row["current_node"]], wait["question"]
    try:
        fits = _save(c, row, node, text, now=now)
    except ContactError as exc:
        _leave(c, row, data, row["current_node"], now=now, state="failed", error=exc.code)
        return True
    if fits:
        message = c.execute("SELECT id FROM messages WHERE external_id=?", (external_id,)).fetchone()
        analytics.record(c, analytics.ANSWER_RECEIVED, at=now, contact_id=contact_id, flow_id=row["flow_id"],
                         node_id=row["current_node"], event_key=f"run:{run_id}:answer:{row['steps']}",
                         meta={"run_id": run_id, "format": node["format"], "save_to": node["save_to"],
                               "message_id": message["id"] if message else None,
                               "message_mark": message_mark(external_id)})
        _leave(c, row, data, node["next"], now=now)
        return True
    retry = c.execute("SELECT status FROM jobs WHERE id=?", (wait["job_id"],)).fetchone()
    if retry["status"] == "pending":
        return True                                  # the person writes in parts; the retry is already on its way
    if question["retries_left"] <= 0:
        _leave(c, row, data, node.get("else"), now=now)
        return True
    from .flow_messages import queue_send

    question["retries_left"] -= 1
    _drop_pending(c, run_id, now=now)                # the timeout starts again when the retry is delivered
    wait.pop("expires_at", None)
    params = {"text": question["retry_text"], "buttons": [], "author_type": "automation",
              "node_id": row["current_node"]}
    wait["job_id"] = queue_send(c, "send_dm", contact_id, run_id, params, at + dm_window(c),
                                 f"run:{run_id}:retry:{row['steps']}:{question['retries_left']}", now=now)
    c.execute("UPDATE flow_runs SET data=?, updated_at=? WHERE id=?", (_dump_run_data(data), now, run_id))
    return True
