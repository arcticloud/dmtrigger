"""Queue graph messages and advance runs using durable delivery outcomes."""
from __future__ import annotations

import re
from uuid import uuid4

from . import analytics, booking, links, payments, variants
from .contacts import ContactError
from .delivery import (
    FOLLOW_UP_DROPPED, FOLLOW_UP_PRIORITY, FOLLOW_UP_WAIT_S, enqueue, is_follow_up)
from .flow_runs import MAX_STEPS, _STEP_LIMIT_ERROR
from .flow_spec import TEXT_BUTTONS_CHARS, TEXT_PLAIN_BYTES
from .inbox import _TAKEOVER_KEY, _dump_run_data, _load_run_data
from .window import dm_window

MAX_UNANSWERED = 20          # flow DMs in a row to a person who does not write or tap anything
MAX_PER_HOUR = 40            # automatic DMs to one person: nobody uses up the hourly budget of the account alone
SIGNATURE_KEY = "signature"  # account_state: the setting of the account, written by the engine at start
_CYRILLIC = re.compile("[\u0400-\u04ff]")


def _sign(c, contact_id: str, params: dict) -> None:
    """Add the line about the program once per person, when it fits. The setting is `signature` in account.toml."""
    if not c.execute("SELECT 1 FROM account_state WHERE key=? AND value='true'", (SIGNATURE_KEY,)).fetchone():
        return
    text = params["text"]
    signed = f"{text}\n\n{'Отвечает' if _CYRILLIC.search(text) else 'Answered by'} DM Trigger"
    if len(signed) > TEXT_BUTTONS_CHARS if params["buttons"] else len(signed.encode("utf-8")) > TEXT_PLAIN_BYTES:
        return
    if c.execute("SELECT 1 FROM jobs WHERE contact_id=? AND kind IN ('send_dm','send_private') AND status NOT IN ('failed','cancelled','expired') "
                 "AND json_extract(params, '$.signed')=1", (contact_id,)).fetchone():
        return
    params.update(text=signed, signed=True)


def queue_send(c, kind, contact_id, run_id, params, deadline, dedupe_key, *, now):
    from .sequence_delivery import _linked_message

    job_id = enqueue(c, kind, contact_id=contact_id, run_id=run_id, params=params,
                     due_at=now, deadline_at=deadline, now=now, dedupe_key=dedupe_key)
    _linked_message(c, contact_id=contact_id, job_id=job_id, text=params["text"], now=now)
    return job_id


def queue_message(c, run_id, flow_id, contact_id, node_id, steps, data,
                  spec, context, effect, successor, *, seed, now, question=None, timeout_s=None):
    from .flow import LIVE_REPLY_WINDOW, PRIVATE_REPLY_WINDOW
    from .runtime import evaluate

    kind = {"dm": "send_dm", "private_reply": "send_private",
            "comment_reply": "send_comment"}[effect["delivery"]]
    event = data["event"]
    params = {"text": effect["text"], "buttons": [], "author_type": "automation",
              "node_id": node_id}
    if effect.get("ai_note"):
        params["ai_note"] = True               # said once per person: see ai_answers._with_notice
    if effect.get("ai"):
        params["ai_asked_at"] = context["ai"]["asked_at"]     # a person's reply after that drops it: ai_answers.stale
    if effect.get("booking"):
        params["booking"] = effect["booking"]  # a visit in another state by then drops it: booking.changed
    if kind == "send_dm":
        last_action = context["contact"].get("last_user_action_at") or 0
        if c.execute("SELECT COUNT(*) FROM jobs WHERE contact_id=? AND kind='send_dm' AND run_id IS NOT NULL "
                     "AND status<>'cancelled' AND created_at>=?",
                     (contact_id, last_action)).fetchone()[0] >= MAX_UNANSWERED:
            raise ContactError("too_many_unanswered_messages")
        needed = 2 if "image" in effect and data.get("_image_sent") != node_id else 1      # an image is its own message
        if c.execute("SELECT COUNT(*) FROM jobs WHERE contact_id=? AND created_at>? AND kind='send_dm' "
                     "AND status<>'cancelled' AND json_extract(params, '$.author_type')<>'agent'",
                     (contact_id, now - 3600)).fetchone()[0] + needed > MAX_PER_HOUR:
            raise ContactError("contact_hourly_cap")
        deadline = last_action + dm_window(c)
        if is_follow_up(c, run_id, contact_id, now):
            deadline = min(deadline, now + FOLLOW_UP_WAIT_S)
    else:
        comment_id, media_id = event.get("comment_id"), event.get("media_id")
        if not comment_id or not media_id or not isinstance(event.get("at"), (int, float)):
            raise ContactError("conflict", "comment delivery requires a source comment")
        deadline = min(event["at"], now) + (
            LIVE_REPLY_WINDOW if event.get("type") == "live_comment" else PRIVATE_REPLY_WINDOW)
        params["comment_id"] = comment_id
        if kind == "send_private":
            if deadline <= now:
                raise ContactError("conflict", "private reply window closed")
            # The table keeps one row per person and post. The next comment takes it over: whether it is answered was
            # decided by the trigger, and the run of the earlier comment remembers that one.
            claimed = c.execute(
                "INSERT INTO comment_claims (comment_id, igsid, media_id, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (igsid, media_id) DO UPDATE SET comment_id=excluded.comment_id, "
                "created_at=excluded.created_at WHERE flow_id IS NULL AND comment_id<>excluded.comment_id "
                "ON CONFLICT DO NOTHING", (comment_id, contact_id, media_id, now),
            )
            if claimed.rowcount != 1:
                raise ContactError("conflict", "source comment already claimed")
            data["_private_queued"] = True

    wait_buttons, link_buttons = [], []

    def payload(entry):
        nonce = uuid4().hex
        c.execute("INSERT INTO run_buttons (nonce, run_id, node_id, button_id, target) VALUES (?, ?, ?, ?, ?)",
                  (nonce, run_id, node_id, entry["id"], entry["next"]))
        wait_buttons.append({"button_id": entry["id"], "nonce": nonce, "target": entry["next"]})
        return f"dmtrigger2:{run_id}:{node_id}:{nonce}"

    def meta_button(button):
        if button["type"] == "url":
            url = button["url"] if "url" in button else payments.button_url(
                c, button["product"], contact_id=contact_id, run_id=run_id, flow_id=flow_id, node_id=node_id,
                button_id=button["id"], now=now)
            out = {"type": "web_url", "title": button["title"], "url": url}
            link_buttons.append((button["id"], out))
            return out
        return {"type": "postback", "title": button["title"], "payload": payload(button)}

    params["buttons"] = [meta_button(button) for button in effect["buttons"]]
    if "quick_replies" in effect:
        params["quick_replies"] = [{"content_type": "text", "title": reply["title"], "payload": payload(reply)}
                                   for reply in effect["quick_replies"]]
    if "cards" in effect:
        params["cards"] = [{**card, **({"buttons": [meta_button(b) for b in card["buttons"]]}
                                       if "buttons" in card else {})} for card in effect["cards"]]

    if kind != "send_comment" and question is None and "cards" not in effect:
        _sign(c, contact_id, params)
    if kind != "send_comment":                  # after the signature: the length of the text decides too
        links.track(c, params, link_buttons, run_id=run_id, flow_id=flow_id, node_id=node_id, contact_id=contact_id,
                    now=now)

    wait = {"node_id": node_id, "generation": steps + 1,
            "created_at": now, "buttons": wait_buttons, "next": successor}
    if question is not None:
        wait["question"] = {key: value for key, value in question.items() if key != "type"}
    if timeout_s is not None:
        wait["timeout_s"] = timeout_s
    dedupe_key = f"run:{run_id}:message:{steps}"
    if data.pop("_image_sent", None) == node_id:
        wait["image_sent"] = True               # a repeat after a refused text
    elif "image" in effect:
        # The image is its own send. The text is queued only by its final outcome, so it cannot overtake it.
        wait["text"] = {"params": params, "deadline": deadline, "dedupe_key": dedupe_key}
        params = {"text": effect["image"], "image": effect["image"], "buttons": [],
                  "author_type": "automation", "node_id": node_id}
        dedupe_key = f"run:{run_id}:image:{steps}"
    wait["job_id"] = queue_send(c, kind, contact_id, run_id, params, deadline, dedupe_key, now=now)
    if (kind == "send_private" and wait_buttons and steps + 1 < MAX_STEPS
            and spec["nodes"].get(successor, {}).get("delivery") == "comment_reply"):
        effects = evaluate(spec, successor, context, seed=seed, step=steps + 1, now=now)["effects"]
        if effects:
            wait["fallback"] = {"text": effects[0]["text"], "buttons": [], "comment_id": comment_id,
                                "author_type": "automation", "node_id": successor, "fallback": True}
            wait["deadline"] = deadline
    data["_wait"] = wait
    c.execute("UPDATE flow_runs SET state='waiting', steps=?, data=?, next_due_at=NULL, updated_at=? WHERE id=?",
              (steps + 1, _dump_run_data(data), now, run_id))
    analytics.record(c, analytics.NODE_VISITED, at=now, contact_id=contact_id, flow_id=flow_id,
                     node_id=node_id, meta={"run_id": run_id, "step": steps},
                     event_key=f"run:{run_id}:step:{steps}:node_visited")


def complete(c, job_id, status):
    if status not in ("done", "unconfirmed", "failed", "expired", "cancelled"):
        return
    from .ai_answers import DROPPED, _cancel

    row = c.execute(
        "SELECT r.*, j.updated_at AS finished, j.result AS job_result, j.params, j.priority, "
        "j.deadline_at>j.created_at AS had_time, "
        "CASE WHEN json_valid(j.result) THEN json_extract(j.result, '$.outcome') END AS outcome FROM jobs j "
        "JOIN flow_runs r ON r.id=j.run_id WHERE j.id=? AND j.kind IN ('send_dm','send_private','send_comment')",
        (job_id,),
    ).fetchone()
    if row is None or row["state"] not in ("waiting", "paused"):
        return
    data = _load_run_data(row["data"])
    wait = data.get("_wait", {})
    if wait.get("job_id") != job_id:
        return
    now, run_id, steps = row["finished"], row["id"], row["steps"]
    text = wait.pop("text", None)
    if text is not None and status != "cancelled":
        # The image is settled, delivered or not: the text of the same message follows it.
        wait["image_sent"] = status in ("done", "unconfirmed")
        wait["job_id"] = queue_send(c, "send_dm", row["contact_id"], run_id, text["params"],
                                     text["deadline"], text["dedupe_key"], now=now)
        c.execute("UPDATE flow_runs SET data=? WHERE id=?", (_dump_run_data(data), run_id))
        return
    fallback = wait.pop("fallback", None)
    # not_allowed: only the reply under the comment can still ask the person to write first
    if fallback and (status in ("done", "unconfirmed") or row["outcome"] == "not_allowed"):
        enqueue(c, "send_comment", contact_id=row["contact_id"], run_id=run_id, params=fallback,
                due_at=now, deadline_at=wait["deadline"], now=now,
                dedupe_key=f"run:{run_id}:comment:{steps}")
        analytics.record(c, analytics.NODE_VISITED, at=now, contact_id=row["contact_id"], flow_id=row["flow_id"],
                         node_id=fallback["node_id"], meta={"run_id": run_id, "step": steps},
                         event_key=f"run:{run_id}:comment:{steps}:node_visited")
    if status == "cancelled" and row["job_result"] == DROPPED:
        data.pop("_wait")
        return _cancel(c, run_id, data, DROPPED, now=now)
    # Not a failure: fresher answers took its turn. One that came after the window had closed is a mistake of the flow.
    if status == "expired" and row["priority"] == FOLLOW_UP_PRIORITY and row["had_time"]:
        c.executemany("DELETE FROM run_buttons WHERE nonce=?", [(button["nonce"],) for button in wait["buttons"]])
        data.pop("_wait")
        return _cancel(c, run_id, data, FOLLOW_UP_DROPPED, now=now)
    now_is = booking.changed(c, row) if status == "cancelled" else None
    if now_is == "confirmed":                       # the owner was faster: the step says so instead
        wait["next"], status = row["current_node"], "done"
    elif now_is:
        del data["_wait"]
        data.pop("_booking", None)
        return _cancel(c, run_id, data, booking.CHANGED, now=now)
    target, error = wait["next"], None
    question = wait.get("question")
    if (wait["buttons"] or question) and status in ("done", "unconfirmed"):
        if question:
            # Asked: from now on the contact's next DM is the answer, until the timeout.
            wait.setdefault("asked_at", now)
        timeout_s = (question or wait).get("timeout_s")
        if timeout_s is not None:
            wait["expires_at"] = now + timeout_s
            enqueue(c, "run_step", contact_id=row["contact_id"], run_id=run_id, params={"run_id": run_id},
                    due_at=wait["expires_at"], now=now, dedupe_key=f"run:{run_id}:question:{job_id}:timeout")
        c.execute("UPDATE flow_runs SET data=? WHERE id=?", (_dump_run_data(data), run_id))
        return
    data.pop("_wait")
    if status != "done":
        error = f"message_{status}"
        # Nobody has these buttons: a repeat of this step (flow_runs._ask_again) issues its own.
        c.executemany("DELETE FROM run_buttons WHERE nonce=?", [(button["nonce"],) for button in wait["buttons"]])
        if wait.get("image_sent"):
            data["_image_sent"] = row["current_node"]
    elif target is not None and steps >= MAX_STEPS:
        error = _STEP_LIMIT_ERROR
    if status == "done" and not now_is:
        data.pop("_booking", None)                  # the step is over; a refused answer keeps it for the next press
    state = "failed" if error else ("running" if target is not None else "done")
    if state == "running" and row["state"] == "paused":
        data[_TAKEOVER_KEY]["state"] = "running"
        state = "paused"
    else:
        data.pop(_TAKEOVER_KEY, None)
    c.execute("UPDATE flow_runs SET state=?, current_node=?, error=?, data=?, updated_at=? WHERE id=?",
              (state, row["current_node"] if error else target, error, _dump_run_data(data), now, run_id))
    if error:
        analytics.record(c, analytics.RUN_FAILED, at=now, contact_id=row["contact_id"],
                         flow_id=row["flow_id"], node_id=row["current_node"],
                         meta={"run_id": run_id, "error": error}, event_key=f"job:{job_id}:run_failed")
    elif target is None and row["run_group"] is not None:
        variants.record_finish(c, run_id, row["flow_id"], row["contact_id"], now=now)
    if state == "done":
        analytics.record(c, analytics.FLOW_COMPLETED, at=now, contact_id=row["contact_id"], flow_id=row["flow_id"],
                         node_id=row["current_node"], meta={"run_id": run_id}, event_key=f"run:{run_id}:completed")
    if state == "running":
        enqueue(c, "run_step", contact_id=row["contact_id"], run_id=run_id, params={"run_id": run_id},
                due_at=now, now=now, dedupe_key=f"run:{run_id}:step:{steps}")
