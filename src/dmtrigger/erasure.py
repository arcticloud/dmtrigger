"""Real erasure of one person (``DELETE /contacts/{id}?erase=true``, Meta data deletion).

Profile, consent, tags, fields, thread, messages, notes, runs and subscriptions are
deleted. Rows that carry aggregate numbers (events, jobs, sends, legacy flows, arrivals)
stay without anything that points at the person. Deleting them would also let SQLite give
their ids to new rows while a send in flight or an event stream still holds the old id.

``erased_contacts`` keeps a hash of the numeric id with the time of erasure: webhook
deliveries and polled comments from before it are ignored, and an earlier STOP is restored
if the person writes again.

Freed space is zeroed (``secure_delete``) and the WAL is truncated. Fragments of old rows may
still sit in the unused part of a database page until SQLite reuses it or runs VACUUM.
"""
from __future__ import annotations

import json
from typing import Any

from . import analytics
from .contacts import _NONTERMINAL_FLOW_STATES, _check_id, contact_hash, derived_id, erased_since
from .store import Store

# What an event keeps without its person. A group is random and stands for one run of a flow: opened links and the
# branches of a random split are counted in runs. The column run_group stays as it is.
_FORGET_EVENT = (
    "UPDATE events SET contact_id = NULL, event_key = NULL, meta = CASE WHEN type = 'link_clicked' THEN "
    "json_object('group', json_extract(meta, '$.group'), 'started_at', json_extract(meta, '$.started_at')) "
    "WHEN type = 'split_tag' THEN json_object('tag', json_extract(meta, '$.tag')) "
    "WHEN type = 'node_visited' AND json_extract(meta, '$.variant') IS NOT NULL THEN "
    "json_object('variant', json_extract(meta, '$.variant'), 'version', json_extract(meta, '$.version')) "
    "ELSE '{}' END")


def erase_contact(db: Store, igsid: str, *, now: float) -> bool:
    """Erase everything stored about the person; False when nothing was stored."""
    igsid = _check_id(igsid)
    with db.tx() as c:
        erased = _erase(c, igsid, now)
    if erased:
        db.q("PRAGMA wal_checkpoint(TRUNCATE)")
    return erased


def has_account_data(db: Store) -> bool:
    return db.q1("SELECT 1 FROM contacts UNION ALL SELECT 1 FROM events "
                 "WHERE type NOT IN ('owner_alert', 'account_changed') LIMIT 1") is not None


def erase_account(db: Store, *, now: float) -> None:
    """Another Instagram account takes over: drop the people, conversations and numbers of the previous one.

    Ids of people are valid for one account only. Words, flows, tags, fields, segments, sequences, the working
    hours, the services people book and the texts of broadcasts stay. A STOP stays as a hash, in case the previous
    account comes back.
    """
    with db.tx() as c:
        stopped = c.execute("SELECT contact_id FROM contact_optins WHERE optin = 'out'").fetchall()
        c.executemany(
            "INSERT INTO erased_contacts (id_hash, erased_at, opted_out) VALUES (?, ?, 1) "
            "ON CONFLICT(id_hash) DO UPDATE SET erased_at = excluded.erased_at, opted_out = 1",
            [(contact_hash(igsid), now) for (igsid,) in stopped],
        )
        # the newest event keeps the ids growing, so that an open event stream does not miss the next ones
        marker = analytics.record(c, "account_changed", at=now)
        c.execute("DELETE FROM events WHERE id <> ?", (marker,))
        # a send in flight keeps a bare row with the mark that stops retries and successors (see _scrub_jobs)
        c.execute("UPDATE jobs SET contact_id = NULL, run_id = NULL, flow_id = NULL, params = '{}', "
                  "dedupe_key = 'erased:' || id, result = 'contact opted out' "
                  "WHERE status = 'sending' AND kind <> 'meta_request'")
        c.execute("DELETE FROM jobs WHERE status <> 'sending' AND kind <> 'meta_request'")
        for table in ("run_buttons", "flow_runs", "sequence_subscriptions", "messages", "thread_notes", "threads",
                      "contact_tags", "contact_fields", "contact_optins", "contact_arrivals", "contacts", "sends",
                      "comment_claims", "held_comments", "flows", "seen_events", "inbox", "media_home",
                      "channel_contacts", "channel_aliases", "channel_payloads", "draw_entries", "draws",
                      "tracked_links", "hidden_comments", "payments", "event_hook_deliveries", "web_sessions",
                      "web_messages", "bookings"):
            c.execute(f"DELETE FROM {table}")
        # the flows stay published, and the next post is now one of the new account
        c.execute("UPDATE trigger_media SET since = ?, media_id = NULL, bound_at = NULL, counts_from = NULL", (now,))
        c.execute("UPDATE broadcasts SET status = 'cancelled', finished_at = ? "
                  "WHERE status IN ('scheduled', 'running', 'paused')", (now,))
        c.execute("DELETE FROM account_state WHERE key IN "
                  "('refusals', 'pause_private_until', 'pause_messages_until', 'private_ramp', 'catchup_next_due', "
                  "'connection_former_ids', 'data_account', "
                  "'payment_notifications', 'booking_feed')")
    db.q("PRAGMA wal_checkpoint(TRUNCATE)")


def forget_older(db: Store, before: float, *, igsid: str | None = None) -> None:
    """Remove what people wrote and did before that moment; for one person with ``igsid``.

    Rows behind the statistics stay without the person, like in an erasure. Unfinished runs and queued messages stay.
    A conversation that is still active keeps its last message, except when one person is cleaned completely.
    """
    person = "" if igsid is None else " AND contact_id = :igsid"
    threads = "" if igsid is None else " AND thread_id IN (SELECT id FROM threads WHERE contact_id = :igsid)"
    active = "thread_id IN (SELECT id FROM threads WHERE updated_at >= :before)"
    last = f" AND NOT ({active} AND id = (SELECT MAX(id) FROM messages n WHERE n.thread_id = messages.thread_id))"
    notes = f" AND NOT {active}"
    # the post is what "once per person and post" compares with
    run_data = ("json_object('event', json_object('media_id', "
                "CASE WHEN json_valid(data) THEN json_extract(data, '$.event.media_id') END))")
    changed = False
    for table, where, change in (
        ("messages", "created_at < :before AND status <> 'queued'" + (threads or last), "DELETE FROM messages"),
        ("thread_notes", "created_at < :before" + (threads or notes), "DELETE FROM thread_notes"),
        ("events", "at < :before AND contact_id IS NOT NULL" + person, _FORGET_EVENT),
        # the bare row stays a little longer (Engine.housekeeping), so that polling does not find the comment again
        ("bookings", "CASE state WHEN 'cancelled' THEN COALESCE(cancelled_at, ends_at) ELSE ends_at END < :before "
         "AND (contact_id IS NOT NULL OR note IS NOT NULL)" + person,
         "UPDATE bookings SET contact_id = NULL, run_id = NULL, note = NULL"),
        ("hidden_comments", "created_at < :before AND text <> '' AND state <> 'queued'" + person,
         "UPDATE hidden_comments SET text = '', contact_id = NULL"),
        ("web_messages", "created_at < :before" + person.replace("contact_id", "visitor"), "DELETE FROM web_messages"),
        ("jobs", "updated_at < :before AND status NOT IN ('pending', 'sending') AND params <> '{}' "
         "AND kind NOT IN ('broadcast_fanout', 'meta_request')" + (
             person and " AND (contact_id = :igsid OR flow_id IN (SELECT id FROM flows WHERE igsid = :igsid))"),
         "UPDATE jobs SET params = '{}'"),
        ("flow_runs", "updated_at < :before AND state IN ('done', 'failed', 'cancelled') "
         f"AND (data <> {run_data} OR run_group IS NOT NULL)" + person,
         f"UPDATE flow_runs SET data = {run_data}, run_group = NULL"),
        # nobody pressed the button for so long: without the group the old events do not lead back to the person
        ("flow_runs", "updated_at < :before AND state = 'waiting' AND run_group IS NOT NULL" + person,
         "UPDATE flow_runs SET run_group = NULL"),
        ("event_hook_deliveries", "created_at < :before" + person, "DELETE FROM event_hook_deliveries"),
        # the journal names no contacts, so cleaning one person leaves it alone
        ("audit", "at < :before AND :igsid IS NULL", "DELETE FROM audit"),
    ):
        done = 0
        while True:                                  # short transactions: webhooks are stored in between
            with db.tx() as c:
                ids = c.execute(f"SELECT id FROM {table} WHERE id > :done AND {where} ORDER BY id LIMIT 500",
                                {"done": done, "before": before, "igsid": igsid}).fetchall()
                c.executemany(f"{change} WHERE id = ?", [(row[0],) for row in ids])
            if not ids:
                break
            done, changed = ids[-1][0], True
    with db.tx() as c:                               # the address in a message that was sent keeps working
        changed |= c.execute("UPDATE tracked_links SET contact_id = NULL, run_id = NULL "
                             "WHERE created_at < :before AND contact_id IS NOT NULL" + person,
                             {"before": before, "igsid": igsid}).rowcount > 0
        # the owner needs the sums for the books; payment_hash still tells a repeated notification. A payment that came
        # later brings a new number and no person
        changed |= c.execute("UPDATE payments SET contact_id = NULL, run_id = NULL, payment_id = NULL "
                             "WHERE COALESCE(paid_at, created_at) < :before "
                             "AND COALESCE(contact_id, run_id, payment_id) IS NOT NULL" + person,
                             {"before": before, "igsid": igsid}).rowcount > 0
        changed |= c.execute("DELETE FROM web_sessions WHERE last_at < :before" + person.replace("contact_id", "visitor"),
                             {"before": before, "igsid": igsid}).rowcount > 0
    if changed:
        db.q("PRAGMA wal_checkpoint(TRUNCATE)")


def _erase(c: Any, igsid: str, now: float) -> bool:
    opted_out = c.execute(
        "SELECT 1 FROM contact_optins WHERE contact_id = ? AND optin = 'out'", (igsid,)
    ).fetchone() is not None
    names = _channel_names(c, igsid)
    aliases = [row[0] for row in c.execute("SELECT alias FROM channel_aliases WHERE contact_id = ?", (igsid,))]
    touched = _scrub_jobs(c, igsid, now)             # first: it finds jobs through runs, flows and events
    touched += _scrub_events(c, igsid)
    touched += _delete_profile(c, igsid)
    touched += _scrub_legacy(c, igsid, now)
    for name in names:
        touched += _scrub_inbox(c, name)
    if not touched:
        return False
    # under any of these ids a late webhook could bring the person back
    others = {derived_id(alias) for alias in aliases} - {igsid}
    c.executemany(
        "INSERT INTO erased_contacts (id_hash, erased_at, opted_out) VALUES (?, ?, ?) "
        "ON CONFLICT(id_hash) DO UPDATE SET erased_at = excluded.erased_at, "
        "opted_out = MAX(erased_contacts.opted_out, excluded.opted_out)",
        [(contact_hash(name), now, int(opted_out)) for name in {igsid, *others}],
    )
    for other in others:                             # wrote as two people before the channel told they are one
        if c.execute("SELECT 1 FROM contacts WHERE igsid = ?", (other,)).fetchone():
            _erase(c, other, now)
    return True


def _channel_names(c: Any, igsid: str) -> set[str]:
    """Every id under which raw webhooks may know the person."""
    rows = c.execute("SELECT stable_id, address FROM channel_contacts WHERE contact_id = ? "
                     "UNION SELECT alias, alias FROM channel_aliases WHERE contact_id = ?", (igsid, igsid)).fetchall()
    return {igsid, *(name for row in rows for name in row)}


def _scrub_jobs(c: Any, igsid: str, now: float) -> int:
    """Cancel pending work and leave every job as a bare status.

    A job already being sent keeps the marker that stops retries and successors.
    """
    rows = c.execute(
        "SELECT id, dedupe_key, status FROM jobs WHERE contact_id = ? "
        "OR flow_id IN (SELECT id FROM flows WHERE igsid = ?) "
        "OR dedupe_key IN (SELECT 'owner_alert:' || id FROM events "
        "                  WHERE contact_id = ? AND type = 'owner_alert')",
        (igsid, igsid, igsid),
    ).fetchall()
    for job_id, dedupe_key, status in rows:
        key = f"erased:{job_id}"
        if dedupe_key.startswith("broadcast:"):
            # the prefix is how broadcast stats find their recipients
            key = dedupe_key.rpartition(":")[0] + f":erased-{job_id}"
        c.execute(
            "UPDATE jobs SET contact_id = NULL, run_id = NULL, params = '{}', dedupe_key = ?, "
            "status = ?, result = ?, updated_at = ? WHERE id = ?",
            (key, "cancelled" if status == "pending" else status,
             "contact opted out" if status == "sending" else None, now, job_id),
        )
    return len(rows) + _scrub_fanout_cursors(c, igsid)


def _scrub_fanout_cursors(c: Any, igsid: str) -> int:
    """A fan-out page may continue after this person: continue after their predecessor."""
    rows = c.execute(
        "SELECT j.id, j.params, b.id FROM broadcasts b "
        "JOIN jobs j ON j.dedupe_key = 'broadcast:' || b.id || ':fanout:' || ?",
        (igsid,),
    ).fetchall()
    if not rows:
        return 0
    previous = c.execute("SELECT MAX(igsid) FROM contacts WHERE igsid < ?", (igsid,)).fetchone()[0]
    for job_id, params, broadcast_id in rows:
        c.execute(
            "UPDATE jobs SET params = ?, dedupe_key = ? WHERE id = ?",
            (json.dumps({**json.loads(params), "cursor": previous}, sort_keys=True, separators=(",", ":")),
             f"broadcast:{broadcast_id}:fanout:erased-{job_id}", job_id),
        )
    return len(rows)


def _scrub_events(c: Any, igsid: str) -> int:
    return c.execute(f"{_FORGET_EVENT} WHERE contact_id = ?", (igsid,)).rowcount


def _delete_profile(c: Any, igsid: str) -> int:
    runs = "(SELECT id FROM flow_runs WHERE contact_id = ?)"
    thread = "(SELECT id FROM threads WHERE contact_id = ?)"
    deleted = 0
    for statement in (
        f"DELETE FROM run_buttons WHERE run_id IN {runs}",
        "DELETE FROM channel_payloads WHERE EXISTS (SELECT 1 FROM flow_runs r WHERE r.contact_id = ? "
        "AND payload GLOB 'dmtrigger2:' || r.id || ':*')",
        "DELETE FROM tracked_links WHERE contact_id = ?",
        "DELETE FROM flow_runs WHERE contact_id = ?",
        "DELETE FROM sequence_subscriptions WHERE contact_id = ?",
        f"DELETE FROM messages WHERE thread_id IN {thread}",
        f"DELETE FROM thread_notes WHERE thread_id IN {thread}",
        "DELETE FROM threads WHERE contact_id = ?",
        "DELETE FROM contact_tags WHERE contact_id = ?",
        "DELETE FROM contact_fields WHERE contact_id = ?",
        "DELETE FROM contact_optins WHERE contact_id = ?",
        "DELETE FROM event_hook_deliveries WHERE contact_id = ?",
        "DELETE FROM contacts WHERE igsid = ?",
        "DELETE FROM held_comments WHERE contact_id = ?",
        "DELETE FROM channel_contacts WHERE contact_id = ?",
        "DELETE FROM channel_aliases WHERE contact_id = ?",
        "DELETE FROM channel_payloads WHERE token = 'contact:' || ?",      # what a channel noted about the person
        "DELETE FROM hidden_comments WHERE contact_id = ?",
        "DELETE FROM payments WHERE contact_id = ?",                       # a later notification finds no order
        "DELETE FROM web_sessions WHERE visitor = ?",                      # the key in the browser stops working
        "DELETE FROM web_messages WHERE visitor = ?",
        "UPDATE contact_arrivals SET contact_id = NULL WHERE contact_id = ?",
        "UPDATE draw_entries SET contact_id = NULL WHERE contact_id = ?",   # numbers and places of a draw stay
        # the time stays taken
        "UPDATE bookings SET contact_id = NULL, run_id = NULL, note = NULL WHERE contact_id = ?",
    ):
        deleted += c.execute(statement, (igsid,)).rowcount
    return deleted


def _scrub_legacy(c: Any, igsid: str, now: float) -> int:
    live = _NONTERMINAL_FLOW_STATES
    touched = c.execute(
        "UPDATE flows SET igsid = '', username = NULL, comment_id = NULL, nonce = '', updated_at = ?, "
        f"state = CASE WHEN state IN ({','.join('?' * len(live))}) THEN 'cancelled' ELSE state END "
        "WHERE igsid = ?",
        (now, *live, igsid),
    ).rowcount
    touched += c.execute("UPDATE sends SET igsid = NULL WHERE igsid = ?", (igsid,)).rowcount
    touched += c.execute("DELETE FROM comment_claims WHERE igsid = ?", (igsid,)).rowcount
    # a press without a message id is remembered as pb:<id>:<payload>:<time>, a Telegram message as mid:<id>:<number>
    for kind in ("pb", "mid"):
        touched += c.execute(
            "DELETE FROM seen_events WHERE key >= ? AND key < ?", (f"{kind}:{igsid}:", f"{kind}:{igsid};")
        ).rowcount
    row = c.execute("SELECT value FROM account_state WHERE key = 'refusals'").fetchone()
    refusals = json.loads(row[0]) if row else []
    if any(item[1] == igsid for item in refusals):
        # still one distinct person for the block detector
        Store.set_state(c, "refusals", [[at, "erased" if who == igsid else who] for at, who in refusals])
        touched += 1
    return touched


def _mentions(value: Any, igsid: str) -> bool:
    if isinstance(value, dict):
        return any(_mentions(item, igsid) for item in value.values())
    if isinstance(value, list):
        return any(_mentions(item, igsid) for item in value)
    return type(value) in (str, int) and str(value) == igsid


def _shared_change(item: Any, igsid: str) -> Any:
    """WhatsApp puts messages of several people into one change: take out only this person's."""
    value = item.get("value") if isinstance(item, dict) else None
    if not isinstance(value, dict) or value.get("messaging_product") != "whatsapp":
        return item
    return {**item, "value": {key: [part for part in parts if not _mentions(part, igsid)]
                              if key in ("contacts", "messages", "statuses") and isinstance(parts, list) else parts
                              for key, parts in value.items()}}


def _without_person(body: bytes, igsid: str) -> bytes | None:
    """Drop the person's items from a webhook body that may carry other people's too.

    None when the id only looked present, for example inside a longer number.
    """
    try:
        envelope = json.loads(body)
        if isinstance(envelope, dict) and "user_openid" in envelope and isinstance(envelope.get("content"), str):
            envelope["content"] = json.loads(envelope["content"])       # TikTok: the event of one person as a string
    except (ValueError, RecursionError):
        return b"{}"
    if not _mentions(envelope, igsid):
        return None
    entries = envelope.get("entry") if isinstance(envelope, dict) else None
    if not isinstance(entries, list):
        return b"{}"
    kept = []
    for entry in entries:
        if isinstance(entry, dict):
            entry = {
                key: [item for item in (_shared_change(item, igsid) for item in value) if not _mentions(item, igsid)]
                if isinstance(value, list) else value
                for key, value in entry.items()
            }
        if not _mentions(entry, igsid):
            kept.append(entry)
    cleaned = {**envelope, "entry": kept}
    if _mentions(cleaned, igsid):
        return b"{}"
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")


def forget_strangers(c: Any, row_id: int, people: list[tuple[str, float]]) -> None:
    """After a webhook was handled: whatever it brought about people we do not keep goes away again.

    That is a person erased after the event happened, and the channel ids of somebody who did not become a contact.
    """
    for igsid, at in set(people):
        if at and erased_since(c, igsid, at):
            for name in _channel_names(c, igsid):
                row = c.execute("SELECT body FROM inbox WHERE id = ?", (row_id,)).fetchone()
                if row is None:
                    break                        # it went with the previous account while it was handled
                cleaned = _without_person(bytes(row[0]), name)
                if cleaned is not None:
                    c.execute("UPDATE inbox SET body = ? WHERE id = ?", (cleaned, row_id))
        for table in ("channel_contacts", "channel_aliases"):
            c.execute(f"DELETE FROM {table} WHERE contact_id = ? "
                      "AND NOT EXISTS (SELECT 1 FROM contacts WHERE igsid = contact_id)", (igsid,))
        c.execute("DELETE FROM channel_payloads WHERE token = 'contact:' || ? "
                  "AND NOT EXISTS (SELECT 1 FROM contacts WHERE igsid = ?)", (igsid, igsid))


def forget_message(c: Any, igsid: str, mid: str) -> None:
    """The person took this message back in the messenger: its text leaves the conversation, the runs it started,
    the questions to the AI and the stored webhooks. That there was a message stays visible."""
    ids = [prefix + mid for prefix in ("dm:", "story_reply:", "story_mention:", "postback:")]
    marks = ",".join("?" * len(ids))
    c.execute("UPDATE jobs SET params = json_set(params, '$.question', '') WHERE contact_id = ? "
              "AND json_extract(params, '$.question') IS NOT NULL AND json_extract(params, '$.message_id') IN "
              f"(SELECT id FROM messages WHERE external_id IN ({marks}))", (igsid, *ids))
    c.execute("UPDATE messages SET text = '', media = NULL, payload = json_set(payload, '$.type', 'unsent') "
              f"WHERE external_id IN ({marks}) AND direction = 'in' "
              "AND thread_id IN (SELECT id FROM threads WHERE contact_id = ?)", (*ids, igsid))
    c.execute("UPDATE flow_runs SET data = json_set(data, '$.event.text', '') WHERE contact_id = ? "
              f"AND source_event_id IN ({marks}) AND json_extract(data, '$.event.text') IS NOT NULL", (igsid, *ids))
    for row_id, body in c.execute("SELECT id, body FROM inbox WHERE instr(body, CAST(? AS BLOB))", (mid,)).fetchall():
        cleaned = _without_message(bytes(body), igsid, mid)
        if cleaned is not None:
            c.execute("UPDATE inbox SET body = ? WHERE id = ?", (cleaned, row_id))


def _without_message(body: bytes, igsid: str, mid: str) -> bytes | None:
    """The webhook body without this person's message; None when it is not in there."""
    try:
        envelope = json.loads(body)
    except (ValueError, RecursionError):
        return None
    found = False
    entries = envelope.get("entry") if isinstance(envelope, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        items = entry.get("messaging") if isinstance(entry, dict) else None
        if not isinstance(items, list):
            continue
        kept = [item for item in items if not (
            isinstance(item, dict) and isinstance(item.get("message"), dict) and item["message"].get("mid") == mid
            and _mentions(item.get("sender"), igsid))]
        found = found or len(kept) < len(items)
        entry["messaging"] = kept
    return json.dumps(envelope, ensure_ascii=False).encode("utf-8", "surrogatepass") if found else None


def _scrub_inbox(c: Any, igsid: str) -> int:
    """Rewrite bodies in place: the digest still recognises a repeated delivery."""
    # TikTok's ids end with "=", which JSON may write in another way
    rows = c.execute("SELECT id, body FROM inbox WHERE instr(body, CAST(? AS BLOB)) "
                     "OR instr(body, CAST('\"user_openid\"' AS BLOB))", (igsid,)).fetchall()
    changed = 0
    for row_id, body in rows:
        cleaned = _without_person(bytes(body), igsid)
        if cleaned is not None:
            c.execute("UPDATE inbox SET body = ? WHERE id = ?", (cleaned, row_id))
            changed += 1
    return changed
