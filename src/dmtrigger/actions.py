"""Apply local FlowSpec actions and queue outbound HTTP effects."""
from __future__ import annotations

import json

from . import alerts, analytics, contact_attributes, flow_dispatch, inbox, sequences
from .contacts import _load_from_conn, opted_out, set_consent
from .delivery import enqueue
from .flow_runs import OUTSIDE_KEY, start
from .render import render

FOLLOWER_TTL_S = 60                 # an older answer is read again before it decides a branch


def _render_body(value, context):
    if isinstance(value, str):
        return render(value, context)
    if isinstance(value, list):
        return [_render_body(item, context) for item in value]
    if isinstance(value, dict):
        return {key: _render_body(item, context) for key, item in value.items()}
    return value


def _set_field(c, contact, field, value, *, now, depth, outside=False):
    if contact_attributes.set_field(c, contact, field, value, now=now):
        flow_dispatch.attribute_changed(c, contact, "field_changed", field, now=now, depth=depth, inherited=outside)


def apply(c, run_id, node_id, steps, data, context, actions, *, now):
    """Return whether this node is suspended, plus any deferred contact pause."""
    row = c.execute("SELECT flow_id, contact_id, depth, run_group FROM flow_runs WHERE id=?", (run_id,)).fetchone()
    contact, depth, outside = row["contact_id"], row["depth"] + 1, OUTSIDE_KEY in data
    position = data.pop("_action_position", 0)
    pause = data.pop("_action_pause", None)
    for index, action in enumerate(actions[position:], position):
        kind = action["type"]
        key = f"run:{run_id}:action:{steps}:{index}"
        if kind in ("add_tag", "remove_tag"):
            present = kind == "add_tag"
            changed = contact_attributes.set_tag(c, contact, action["tag"], present=present, now=now)
            if present and row["run_group"] is not None:       # also a tag the person had: both branches count alike
                analytics.record(c, analytics.SPLIT_TAG, at=now, contact_id=contact, flow_id=row["flow_id"],
                                 node_id=node_id, meta={"run_id": run_id, "tag": action["tag"]}, event_key=f"{key}:tag")
            if changed and present:
                flow_dispatch.attribute_changed(c, contact, "tag_added", action["tag"], now=now, depth=depth,
                                                inherited=outside)
        elif kind == "set_field":
            _set_field(c, contact, action["field"], action["value"], now=now, depth=depth, outside=outside)
        elif kind == "unset_field":
            if contact_attributes.unset_field(c, contact, action["field"]):
                flow_dispatch.attribute_changed(c, contact, "field_changed", action["field"], now=now, depth=depth,
                                                inherited=outside)
        elif kind in ("set_optin", "set_optout"):
            set_consent(c, contact, "in" if kind == "set_optin" else "out", now=now)
            if opted_out(c, contact):
                return True, None
        elif kind == "start_flow":
            target = action["flow_id"]
            child = start(c, flow_id=target, contact_id=contact, now=now, depth=depth, outside=outside,
                          event={"id": key, "type": "action", "contact_id": contact})
            if child is not None:
                analytics.record(c, analytics.RUN_STARTED, at=now, contact_id=contact, flow_id=target,
                                 meta={"run_id": child}, event_key=f"run:{child}:started")
        elif kind in ("subscribe_sequence", "unsubscribe_sequence"):
            method = sequences.subscribe if kind == "subscribe_sequence" else sequences.unsubscribe
            method(c, key=action["sequence"], contact_id=contact, now=now)
        elif kind == "pause_automation":
            pause = {"until": now + action["seconds"] if "seconds" in action else None}
        elif kind == "resume_automation":
            pause = None
            inbox.set_pause(c, contact, paused=False, until=None, now=now)
        elif kind in ("assign_thread", "set_thread_status"):
            thread = inbox.ensure_thread(c, contact, now=now)
            patch = ({"assignee": action["assignee"]} if kind == "assign_thread" else {"status": action["status"]})
            for column, value in inbox._validate_patch(patch).items():
                c.execute(f"UPDATE threads SET {column}=?, updated_at=? WHERE id=?", (value, now, thread))
        else:
            context = {**context, "field": _load_from_conn(c, contact)["fields"]}
            if kind == "notify_admin":
                analytics.record(c, alerts.ALERT_TYPE, at=now, contact_id=contact, flow_id=row["flow_id"],
                                 node_id=node_id, event_key=key,
                                 meta={"code": alerts.FLOW_NOTIFICATION, "text": render(action["text"], context)[:4096]})
            elif kind == "http_request":
                params = {**action, "body": _render_body(action.get("body"), context)}
                job_id = enqueue(c, "action_http", contact_id=contact, run_id=run_id, params=params,
                                 due_at=now, now=now, dedupe_key=key)
                data.update(_action_position=index + 1, _action_job=job_id, _action_pause=pause)
                _suspend(c, run_id, data, now=now)
                return True, None
    return False, pause


def _suspend(c, run_id, data, *, now):
    """Park the run until the job in `data["_action_job"]` completes."""
    c.execute("UPDATE flow_runs SET state='waiting', data=?, next_due_at=NULL, updated_at=? WHERE id=?",
              (inbox._dump_run_data(data), now, run_id))


def _resume(c, job, row, data, *, now):
    """Continue a parked run after its job; during a human takeover only the saved state changes."""
    if row["state"] == "paused":
        data[inbox._TAKEOVER_KEY]["state"] = "running"
        return "paused"
    enqueue(c, "run_step", contact_id=row["contact_id"], run_id=job["run_id"], params={"run_id": job["run_id"]},
            dedupe_key=f"{job['dedupe_key']}:continue", due_at=now, now=now)
    return "running"


def follower_status(c, run_id, contact_id, steps, data, *, now):
    """`(known, following)` for this node visit. An unknown status queues a live read and parks the run."""
    read = data.pop("_follower", None)
    if read and read["step"] == steps and now - read["at"] <= FOLLOWER_TTL_S:
        return True, read["following"]
    attempt = read["job_id"] if read else 0
    data["_action_job"] = enqueue(c, "read_follower", contact_id=contact_id, run_id=run_id, params={}, due_at=now,
                                  now=now, dedupe_key=f"run:{run_id}:follower:{steps}:{attempt}")
    _suspend(c, run_id, data, now=now)
    return False, None


def complete_follower(c, job, following, *, now):
    """Store the answer (None when the read failed) for the waiting condition and continue the run."""
    row = c.execute("SELECT * FROM flow_runs WHERE id=?", (job["run_id"],)).fetchone()
    if row is None or row["state"] not in ("waiting", "paused"):
        return
    data = inbox._load_run_data(row["data"])
    if data.get("_action_job") != job["id"]:
        return
    del data["_action_job"]
    data["_follower"] = {"step": row["steps"], "following": following, "at": now, "job_id": job["id"]}
    state = _resume(c, job, row, data, now=now)
    c.execute("UPDATE flow_runs SET state=?, data=?, updated_at=? WHERE id=?",
              (state, inbox._dump_run_data(data), now, row["id"]))


def complete_http(c, job, status, *, now, response=None):
    from .flow import job_suppressed

    run_id = job["run_id"]
    row = c.execute("SELECT * FROM flow_runs WHERE id=?", (run_id,)).fetchone()
    reason = job_suppressed(c, job)
    if row is None or row["state"] not in ("waiting", "paused") or reason:
        status = "cancelled" if status != "unconfirmed" else status
    else:
        data = inbox._load_run_data(row["data"])
        if data.pop("_action_job", None) == job["id"]:
            error = None
            if status == "done":
                for field, path in json.loads(job["params"]).get("response_map", {}).items():
                    value = response
                    for component in path:
                        if not isinstance(value, dict) or component not in value:
                            break
                        value = value[component]
                    else:
                        _set_field(c, row["contact_id"], field, value, now=now, depth=row["depth"] + 1,
                                   outside=OUTSIDE_KEY in data)
                state = _resume(c, job, row, data, now=now)
            else:
                state, error = "failed", f"http_{status}"
                analytics.record(c, analytics.RUN_FAILED, at=now, contact_id=row["contact_id"],
                                 flow_id=row["flow_id"], node_id=row["current_node"],
                                 meta={"run_id": run_id, "error": error}, event_key=f"job:{job['id']}:run_failed")
            c.execute("UPDATE flow_runs SET state=?, data=?, error=?, updated_at=? WHERE id=?",
                      (state, inbox._dump_run_data(data), error, now, run_id))
    c.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=? AND status='sending'", (status, now, job["id"]))


def fetch_http(client, job, *, dry_run):
    params = json.loads(job["params"])
    if dry_run:
        return {}
    return client.request(params["url"], params["method"], params["body"],
                          read_json=bool(params.get("response_map")))
