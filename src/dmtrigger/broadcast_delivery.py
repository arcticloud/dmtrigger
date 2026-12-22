"""Bounded broadcast fan-out into the common Meta queue."""
from __future__ import annotations

import json

from . import mailings
from .broadcasts import BroadcastError, _audience_groups, _cancel_pending_broadcast_jobs
from .contacts import ContactError
from .delivery import enqueue
from .inbox import is_paused
from .segments import _query_page


def _campaign(c, job):
    params = json.loads(job["params"])
    broadcast_id = params["broadcast_id"]
    if type(broadcast_id) is not int or not job["dedupe_key"].startswith(f"broadcast:{broadcast_id}:"):
        raise BroadcastError("conflict", "Job does not match broadcast")
    row = c.execute("SELECT status, spec FROM broadcasts WHERE id=?", (broadcast_id,)).fetchone()
    if row is None:
        raise BroadcastError("not_found", "Broadcast not found")
    return broadcast_id, row, params


def _deadline(c, contact_id: str, now: float) -> float:
    from .sequence_delivery import _window_deadline

    row = c.execute(
        "SELECT 1 FROM contact_optins o JOIN contacts c ON c.igsid=o.contact_id "
        "WHERE o.contact_id=? AND o.optin='in' AND c.deleted_at IS NULL AND c.bot_stopped_at IS NULL", (contact_id,),
    ).fetchone()
    if row is None:
        raise BroadcastError("conflict", "Contact has not opted in")
    return _window_deadline(c, contact_id, now)


def is_broadcast_send(job) -> bool:
    return job["kind"] == "send_dm" and (job["dedupe_key"] or "").startswith("broadcast:")


def is_cancelled(c, job) -> bool:
    try:
        _, campaign, _ = _campaign(c, job)
    except (BroadcastError, KeyError, TypeError, ValueError):
        return True
    return campaign["status"] in ("cancelled", "failed", "done")


def refuse(c, job, *, now: float) -> None:
    """End the broadcast of a job that was queued while mailings were still allowed. Sequence jobs are left alone."""
    kind, campaign_id, *_ = job["dedupe_key"].split(":")
    if kind != "broadcast" or not campaign_id.isdigit():
        return
    c.execute("UPDATE broadcasts SET status='cancelled', reason=?, finished_at=? "
              "WHERE id=? AND status IN ('scheduled', 'running', 'paused')", (mailings.CODE, now, int(campaign_id)))
    _cancel_pending_broadcast_jobs(c, int(campaign_id), now)


def preflight(c, job, *, now: float) -> tuple[str | None, str | None]:
    from .sequence_delivery import SequenceError

    try:
        broadcast_id, row, _ = _campaign(c, job)
        if job["dedupe_key"] != f"broadcast:{broadcast_id}:send:{job['contact_id']}":
            raise BroadcastError("conflict", "Job does not match broadcast recipient")
        if row["status"] == "paused":
            return "pending", "broadcast paused"
        if row["status"] != "running":
            return "cancelled", "broadcast is not running"
        _deadline(c, job["contact_id"], now)
        groups = _audience_groups(c, json.loads(row["spec"]))
        if not _query_page(c, groups, after=None, limit=1, offset=0, contact_id=job["contact_id"]):
            return "cancelled", "broadcast recipient no longer matches audience"
        if is_paused(c, job["contact_id"], now=now):
            return "pending", "automation paused"
    except SequenceError:
        return "expired", "24h window closed"
    except (BroadcastError, ContactError, KeyError, TypeError, ValueError):
        return "cancelled", "broadcast recipient no longer eligible"
    return None, None


def fanout(c, job, *, now: float) -> None:
    from .sequence_delivery import SequenceError, _linked_message, render_text

    broadcast_id, row, params = _campaign(c, job)
    if row["status"] not in ("scheduled", "running"):
        raise BroadcastError("conflict", "Broadcast cannot fan out")
    spec = json.loads(row["spec"])
    audience = _query_page(c, _audience_groups(c, spec), after=params.get("cursor"), limit=100, offset=0)
    message = spec["message"]
    buttons = [{**button, "type": "web_url"} for button in message.get("buttons", [])]
    c.execute(
        "UPDATE broadcasts SET status='running', started_at=COALESCE(started_at,?) WHERE id=?",
        (now, broadcast_id),
    )
    for contact_id in audience:
        try:
            deadline = _deadline(c, contact_id, now)
        except (BroadcastError, SequenceError):
            continue
        if is_paused(c, contact_id, now=now):
            continue
        text = render_text(c, contact_id, message["text"], now=now)
        job_id = enqueue(
            c, "send_dm", contact_id=contact_id, due_at=now, deadline_at=deadline, now=now,
            dedupe_key=f"broadcast:{broadcast_id}:send:{contact_id}",
            params={"broadcast_id": broadcast_id, "author_type": "automation",
                    "text": text, "buttons": buttons},
        )
        _linked_message(c, contact_id=contact_id, job_id=job_id, text=text, now=now)
    if len(audience) == 100:
        cursor = audience[-1]
        enqueue(c, "broadcast_fanout", contact_id=None, due_at=now, now=now,
                dedupe_key=f"broadcast:{broadcast_id}:fanout:{cursor}",
                params={"broadcast_id": broadcast_id, "cursor": cursor})


def finish(c, *, now: float) -> None:
    c.execute(
        "UPDATE broadcasts AS b SET status=CASE WHEN EXISTS (SELECT 1 FROM jobs j "
        "WHERE j.dedupe_key GLOB ('broadcast:' || b.id || ':fanout:*') AND j.status='failed') "
        "THEN 'failed' ELSE 'done' END, finished_at=? WHERE b.status IN ('running', 'scheduled') "
        "AND EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key GLOB ('broadcast:' || b.id || ':fanout:*')) "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key GLOB ('broadcast:' || b.id || ':*') "
        "AND j.status IN ('pending', 'sending'))",
        (now,),
    )
