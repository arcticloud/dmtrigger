"""Durable operator alerts consumed through the events API and SSE."""
from __future__ import annotations

import logging

from .analytics import record
from .delivery import enqueue

log = logging.getLogger("dmtrigger.alerts")
ALERT_TYPE = "owner_alert"
SYSTEM_CODES = frozenset({
    "rate_limit", "account_blocked", "meta_token_rejected", "private_replies_blocked", "no_deliveries", "queue_backlog",
    "token_refresh_failed", "token_expiring", "meta_deauthorized", "meta_request_failed",
    "payment_review",
    "deletion_unmatched",       # Unified login: a deletion request that may be the owner's, see connection.py
    "event_hook_changed",       # an address that receives events was added, or its address or personal data changed
    "ai_needs_person", "ai_daily_limit",
})
FLOW_NOTIFICATION = "flow_notification"
TEXTS = {                       # sent along with the code
    "account_blocked": "Meta refused to send messages for this account, so sending is paused for one hour. The messages "
                       "that were waiting are kept and will be tried again. Please open Account Status in the settings "
                       "of the Instagram app or the quality page of your Facebook Page, and check in the Meta "
                       "dashboard that your app still has its permissions.",
    "deletion_unmatched": "Meta sent a request to delete data, and its id belongs to nobody we know. The access to this "
                          "account has ended, so the request may be from its owner. If the owner has asked for it, open "
                          "Settings and choose Disconnect and delete all data.",
}


def emit(c, code: str, *, now: float, cooldown: float = 3600, contact_id: str | None = None) -> None:
    """With `contact_id` the alert is about this person, and so is the cooldown."""
    recent = c.execute(
        "SELECT 1 FROM events WHERE type=? AND at>? AND json_extract(meta, '$.code')=? "
        "AND (? IS NULL OR contact_id=?) LIMIT 1",
        (ALERT_TYPE, now - cooldown, code, contact_id, contact_id),
    ).fetchone()
    if recent is None:
        record(c, ALERT_TYPE, at=now, contact_id=contact_id, meta={"code": code})
        log.warning("operator alert: %s", code)


def check_queue(c, *, now: float) -> None:
    failed = c.execute(
        "SELECT count(*) AS attempts, coalesce(sum(ok), 0) AS successes FROM sends WHERE at>? "
        "AND kind<>'hide_comment'",                     # hiding spam delivers nothing to anybody
        (now - 3600,),
    ).fetchone()
    if failed["attempts"] >= 5 and not failed["successes"]:
        emit(c, "no_deliveries", now=now)
    overdue = c.execute(
        "SELECT count(*) FROM (SELECT 1 FROM jobs WHERE status='pending' AND due_at<=? AND kind<>'hide_comment' "
        "AND NOT (kind='send_dm' "
        "AND (dedupe_key GLOB 'broadcast:*' OR dedupe_key GLOB 'sequence:*')) LIMIT 100)",   # campaigns wait for their cap
        (now - 900,),
    ).fetchone()[0]
    if overdue >= 100:
        emit(c, "queue_backlog", now=now)


def queue_notifications(c, *, now: float) -> None:
    rows = c.execute(
        "SELECT e.id, e.at, json_extract(e.meta, '$.code') AS code, "
        "json_extract(e.meta, '$.text') AS text FROM events e "
        "WHERE e.type=? AND e.at>=? AND NOT EXISTS (SELECT 1 FROM jobs j "
        "WHERE j.dedupe_key='owner_alert:' || e.id) ORDER BY e.id LIMIT 20",
        (ALERT_TYPE, now - 3600),
    ).fetchall()
    for row in rows:
        if row["code"] in SYSTEM_CODES or row["code"] == FLOW_NOTIFICATION:
            params = {"code": row["code"], "at": row["at"]}
            if row["code"] == FLOW_NOTIFICATION:
                params["text"] = row["text"]
            elif row["code"] in TEXTS:
                params["text"] = TEXTS[row["code"]]
            enqueue(c, "owner_alert", contact_id=None, due_at=now, now=now,
                    dedupe_key=f"owner_alert:{row['id']}",
                    params=params)
