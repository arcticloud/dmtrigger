"""Select and start a published flow in the caller's event transaction."""
from __future__ import annotations

import json
from uuid import uuid4

from . import analytics, mailings, next_media
from .entrypoints import ENTRY_EVENTS, REFERRAL_TRIGGERS, Referral, specificity
from .flow_runs import start
from .triggers import matches_trigger


def dispatch(c, event: dict, *, now: float, allow_default: bool = True, depth: int = 0,
             outside: bool = False, inherited: bool = False) -> int:
    """Start at most one flow, preferring primary triggers in stable order.

    `outside`: the person did not cause the event. Raises mailings.Refused, before anything is written, when a flow
    waits for it and may not start. `inherited`: a flow that was started like this caused the event.
    """
    contact_id, event_id = event["contact_id"], event["id"]
    if c.execute(
        "SELECT 1 FROM flow_runs WHERE contact_id=? AND source_event_id=? LIMIT 1",
        (contact_id, event_id),
    ).fetchone():
        return 0

    first_dm = event["type"] == "dm" and not c.execute(
        "SELECT 1 FROM messages m JOIN threads t ON t.id=m.thread_id "
        "WHERE t.contact_id=? AND m.direction='in' AND m.external_id GLOB 'dm:*' "
        "AND m.external_id<>? AND (m.text<>'' OR m.media IS NULL) UNION ALL "    # a file alone is not a first DM
        # whoever came through a link, an ad, a starter or the menu has already been greeted by that flow
        f"SELECT 1 FROM flow_runs WHERE contact_id=? AND source IN ({','.join('?' * len(ENTRY_EVENTS))}) LIMIT 1",
        (contact_id, event_id, contact_id, *ENTRY_EVENTS),
    ).fetchone()
    rows = c.execute(
        "SELECT d.id, v.spec FROM flow_defs d JOIN flow_versions v "
        "ON v.flow_id=d.id AND v.version=d.active_version "
        "WHERE d.deleted_at IS NULL ORDER BY d.id"
    )
    primary = []
    fallback = []
    for flow_id, raw_spec in rows:
        for trigger in json.loads(raw_spec).get("triggers", []):
            is_default = trigger["type"] == "default_reply"
            if is_default and not allow_default:
                continue
            post = (next_media.bound(c, flow_id, trigger["id"], event["at"])
                    if event["type"] == "comment" and (trigger.get("match") or {}).get("next_media") else None)
            if matches_trigger(trigger, event, first_dm=first_dm, next_media=post):
                (fallback if is_default else primary).append((flow_id, trigger))

    if event["type"] in REFERRAL_TRIGGERS:           # a trigger for this very ref or ad goes before "any link"
        primary.sort(key=lambda found: -specificity(found[1].get("match") or {}))
    else:                                            # what the person asked for goes before the greeting
        primary.sort(key=lambda found: found[1]["type"] == "welcome")
    for flow_id, trigger in primary + fallback:
        trigger_id = trigger["id"]
        match = trigger.get("match") or {}
        scope = (flow_id, trigger_id, contact_id)
        cooldown = match.get("cooldown_s", 0)
        if cooldown and c.execute(
            "SELECT 1 FROM flow_runs WHERE flow_id=? AND trigger_id=? AND contact_id=? "
            "AND created_at>? LIMIT 1", (*scope, now - cooldown),
        ).fetchone():
            continue
        if match.get("first_comment_per_user_per_post") and c.execute(
            "SELECT 1 FROM flow_runs WHERE flow_id=? AND trigger_id=? AND contact_id=? "
            "AND json_extract(data, '$.event.media_id')=? LIMIT 1",
            (*scope, event.get("media_id")),
        ).fetchone():
            continue
        if outside:
            mailings.check_start(c, contact_id, now=now)
        run_id = start(c, flow_id=flow_id, contact_id=contact_id,
                       event={**event, "trigger_id": trigger_id}, now=now, depth=depth,
                       outside=outside or inherited)
        if run_id is not None:
            _record_start(c, run_id, flow_id, event, now, {"trigger_id": trigger_id})
            return 1
    return 0


def _record_start(c, run_id: int, flow_id: str, event: dict, now: float, meta: dict) -> None:
    origin = {key: event[key] for key in ("ref", "ad_id") if key in event}
    analytics.record(c, analytics.RUN_STARTED, at=now, contact_id=event["contact_id"], flow_id=flow_id,
                     meta={"run_id": run_id, **meta, **origin}, event_key=f"run:{run_id}:started")


def dispatch_referral(c, event: dict, referral: Referral, *, now: float) -> bool:
    """Offer the link or ad behind an event to its own triggers, before anything else looks at the event."""
    return bool(dispatch(c, {**event, **referral.fields(), "type": referral.kind}, now=now))


def start_item(c, flow_id: str, event: dict, *, now: float) -> bool:
    """Start the flow of a tapped starter or menu item. False when it is stopped, deleted or not allowed to run."""
    run_id = start(c, flow_id=flow_id, contact_id=event["contact_id"], event=event, now=now)
    if run_id is not None:
        _record_start(c, run_id, flow_id, event, now, {})
    return run_id is not None


def attribute_changed(c, contact_id: str, kind: str, key: str, *, now: float, depth: int = 0,
                      outside: bool = False, inherited: bool = False) -> int:
    return dispatch(c, {"id": f"{kind}:{uuid4().hex}", "type": kind, "at": now,
                        "contact_id": contact_id, "tag" if kind == "tag_added" else "field": key},
                    now=now, depth=depth, outside=outside, inherited=inherited)
