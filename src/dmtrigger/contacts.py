"""Contact profiles and consent boundary.

Connection-taking helpers (`ensure_contact`, `opted_out`, `set_consent`,
`_create_contact_conn`, `_update_contact_conn`, `_cancel_contact_work`) run on
the caller's connection and never start or commit a transaction. Public writes
own exactly one Store transaction each. Opting out or tombstoning a contact
permanently cancels its pending work and live runs in that same transaction.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Mapping
from typing import Any

from .store import Store

_ID_RE = re.compile(r"[0-9]{1,25}")
_FIELD_CAPS = {"username": 100, "first_name": 120, "email": 254}
_PROFILE_KEYS = frozenset(("username", "first_name", "email", "optin"))
_OPTS = frozenset(("in", "out"))
# one word, or a phrase; a phrase is only needed where its first word alone does not say it
_STOP_WORDS = frozenset((
    "stop", "stop all", "unsubscribe",
    "стоп", "стоп рассылка", "отписаться", "отпишись", "отписка",
    "parar", "pare", "basta",  # Spanish, Portuguese
    "abmelden", "beenden",  # German
))
# these stop only as the whole message: "cancelar cita" is about a booking, not about the messages
_STOP_ALONE = frozenset((
    "cancelar", "cancelar por favor", "cancelar todo", "cancelar tudo",
    "cancelar suscripción", "cancelar suscripcion", "cancelar inscrição", "cancelar inscricao",
))
_STOP_MAX_WORDS = 3
# the way back: only the whole message, and only from the person
_START_WORDS = frozenset(("start", "subscribe", "старт", "подписаться"))
_WORD_EDGES = re.compile(r"^[\W_]+|[\W_]+$")
_LIVE_RUN_STATES = ("running", "waiting", "delayed", "paused")
# a failed run with one of these errors goes on when the person presses the button again
REPEATABLE_ERRORS = ("message_failed", "message_expired")
# new/greeted/greet_unconfirmed/refused/pressed/checking/not_subscribed/stale
# can still produce a send or accept a press/catch-up. failed, expired,
# delivered and unconfirmed are terminal history.
_NONTERMINAL_FLOW_STATES = (
    "new", "greeted", "greet_unconfirmed", "refused",
    "pressed", "checking", "not_subscribed", "stale",
)


class ContactError(ValueError):
    """Domain error with a stable API code."""

    def __init__(self, code: str, message: str | None = None):
        self.code = code
        super().__init__(message or code)


def _valid_id(igsid: object) -> bool:
    return isinstance(igsid, str) and _ID_RE.fullmatch(igsid) is not None


def _check_id(igsid: object) -> str:
    if not _valid_id(igsid):
        raise ContactError("invalid_contact", "invalid contact id")
    return igsid  # type: ignore[return-value]


def _check_text(value: object, *, cap: int) -> str:
    if not isinstance(value, str):
        raise ContactError("invalid_contact", "contact field must be a string or null")
    if len(value) > cap:
        raise ContactError("invalid_contact", "contact field is too long")
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp") for ch in value):
        raise ContactError("invalid_contact", "contact field contains control characters")
    return value


def _check_optin(value: object) -> str:
    if not isinstance(value, str) or value not in _OPTS:
        raise ContactError("invalid_contact", "optin must be 'in' or 'out'")
    return value


def _validate_profile(profile: object) -> dict[str, Any]:
    if not isinstance(profile, Mapping):
        raise ContactError("invalid_contact", "profile must be an object")
    if any(not isinstance(key, str) for key in profile):
        raise ContactError("invalid_contact", "unknown profile field")
    unknown = set(profile) - _PROFILE_KEYS
    if unknown:
        raise ContactError("invalid_contact", "unknown profile field")
    out: dict[str, Any] = {}
    for key in ("username", "first_name", "email"):
        if key in profile:
            value = profile[key]
            if value is not None:
                value = _check_text(value, cap=_FIELD_CAPS[key])
            out[key] = value
    if "optin" in profile:
        out["optin"] = _check_optin(profile["optin"])
    return out


def is_stop(text: str) -> bool:
    """A stop word alone or with up to two words after it ("STOP please"), whatever the case, punctuation and emoji.

    A longer sentence is not a command, and neither is a word that only resembles one.
    """
    if not isinstance(text, str):
        return False
    plain = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    words = [word for part in plain.split() if (word := _WORD_EDGES.sub("", part))]
    if not 0 < len(words) <= _STOP_MAX_WORDS:
        return False
    whole = " ".join(words)
    return words[0] in _STOP_WORDS or whole in _STOP_WORDS or whole in _STOP_ALONE


def is_start(text: str) -> bool:
    """Whether somebody who wrote STOP asks for messages again."""
    return isinstance(text, str) and _WORD_EDGES.sub("", text).casefold() in _START_WORDS


def contact_hash(igsid: str) -> str:
    """The only trace of an erased person: SHA-256 of the numeric id."""
    return hashlib.sha256(b"dmtrigger-erased:" + _check_id(igsid).encode("ascii")).hexdigest()


def derived_id(stable_id: str) -> str:
    """The contact id for an id of a channel: itself when it is numeric, otherwise 25 digits made from it."""
    if _valid_id(stable_id):
        return stable_id
    number = int.from_bytes(hashlib.sha256(b"dmtrigger-contact:" + stable_id.encode("utf-8")).digest(), "big")
    return f"9{number % 10**24:024d}"               # longer than any id a channel issues itself


def erased_since(c, igsid: str, at: float) -> bool:
    """Whether the person was erased at or after ``at``: a late or re-polled event must be ignored."""
    if not _valid_id(igsid):
        return False
    row = c.execute("SELECT erased_at FROM erased_contacts WHERE id_hash = ?",
                    (contact_hash(igsid),)).fetchone()
    return row is not None and at <= row[0]


def remember_stop(c, igsid: str) -> None:
    """Keep a STOP that was sent before the erasure but arrived after it."""
    c.execute("UPDATE erased_contacts SET opted_out = 1 WHERE id_hash = ?", (contact_hash(igsid),))


def _register_arrival(c, igsid: str, at: float) -> None:
    """Remember when a new contact appeared and restore the STOP of an erased person."""
    added = c.execute(
        "INSERT INTO contact_arrivals (contact_id, at) VALUES (?, ?) ON CONFLICT(contact_id) DO NOTHING",
        (igsid, at),
    )
    if added.rowcount != 1:
        return
    from . import analytics

    analytics.record(c, analytics.CONTACT_CREATED, at=at, contact_id=igsid)
    stopped = c.execute(
        "UPDATE erased_contacts SET opted_out = 0 WHERE id_hash = ? AND opted_out = 1",
        (contact_hash(igsid),),
    )
    if stopped.rowcount == 1:
        set_consent(c, igsid, "out", now=at)


def ensure_contact(c, igsid: str, *, username: str | None = None,
                   action_at: float | None = None, now: float | None = None) -> None:
    """Upsert a contact from a trusted runtime path; never resurrects tombstones."""
    _check_id(igsid)
    if username is not None:
        username = _check_text(username, cap=_FIELD_CAPS["username"])
    c.execute(
        "INSERT INTO contacts (igsid, username, last_user_action_at) VALUES (?, ?, ?) "
        "ON CONFLICT(igsid) DO UPDATE SET "
        " username = COALESCE(excluded.username, contacts.username), "
        " last_user_action_at = CASE "
        "  WHEN excluded.last_user_action_at IS NULL THEN contacts.last_user_action_at "
        "  WHEN contacts.last_user_action_at IS NULL THEN excluded.last_user_action_at "
        "  WHEN excluded.last_user_action_at > contacts.last_user_action_at "
        "   THEN excluded.last_user_action_at "
        "  ELSE contacts.last_user_action_at END "
        "WHERE contacts.deleted_at IS NULL",
        (igsid, username, action_at),
    )
    arrived_at = now if now is not None else action_at
    _register_arrival(c, igsid, time.time() if arrived_at is None else arrived_at)


def opted_out(c, igsid: str) -> bool:
    """Whether nothing may be sent: missing, tombstoned and explicit-out rows, and people who stopped the bot."""
    if not _valid_id(igsid):
        return True
    row = c.execute(
        "SELECT c.deleted_at, o.optin, c.bot_stopped_at FROM contacts c "
        "LEFT JOIN contact_optins o ON o.contact_id = c.igsid WHERE c.igsid = ?",
        (igsid,),
    ).fetchone()
    if row is None:
        return True
    if row[0] is not None:
        return True
    return row[1] == "out" or row[2] is not None


def has_stopped_bot(c, igsid: str) -> bool:
    return c.execute("SELECT 1 FROM contacts WHERE igsid = ? AND bot_stopped_at IS NOT NULL",
                     (igsid,)).fetchone() is not None


def stop_bot(c, igsid: str, *, at: float, now: float) -> None:
    """The person switched the bot off. Their consent stays as it is: only starting the bot again changes this.

    An event that was overtaken by a later action of the person changes nothing any more, nor does an older stop.
    """
    if c.execute("UPDATE contacts SET bot_stopped_at = ? WHERE igsid = ? AND deleted_at IS NULL "
                 "AND COALESCE(last_user_action_at, 0) <= ? AND COALESCE(bot_stopped_at, 0) <= ?",
                 (at, igsid, at, at)).rowcount:
        _cancel_contact_work(c, igsid, now)


def restart_bot(c, igsid: str, *, at: float) -> None:
    """The person started the bot or wrote to it. What was cancelled stays cancelled."""
    c.execute("UPDATE contacts SET bot_stopped_at = NULL WHERE igsid = ? AND bot_stopped_at <= ?", (igsid, at))


def _cancel_contact_work(c, igsid: str, now: float) -> None:
    """Permanently cancel this contact's pending jobs, live runs, sequences and nonterminal legacy flows.

    Uses only the caller's connection and transaction. Product jobs carry
    ``contact_id``; migrated legacy jobs have ``contact_id IS NULL`` and reach
    their contact through ``flow_id -> flows.igsid``. Account-wide jobs have
    neither and are never touched.
    """
    # Preserve in-flight send outcomes, but disallow a retry even after a later opt-in.
    c.execute(
        "UPDATE jobs SET result='contact opted out' WHERE flow_id IS NULL "
        "AND contact_id=? AND status='sending' AND kind IN ('send_dm','send_private','send_comment')",
        (igsid,),
    )
    job_rows = c.execute(
        "SELECT id FROM jobs WHERE status = 'pending' AND kind <> 'hide_comment' AND ("     # not a message to them
        " contact_id = ? OR (contact_id IS NULL AND flow_id IS NOT NULL"
        " AND flow_id IN (SELECT id FROM flows WHERE igsid = ?)))",
        (igsid, igsid),
    ).fetchall()
    job_ids = [row[0] for row in job_rows]
    for job_id in job_ids:
        cur = c.execute(
            "UPDATE jobs SET status = 'cancelled', updated_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (now, job_id),
        )
        if cur.rowcount == 1:
            c.execute(
                "UPDATE messages SET status = 'cancelled' WHERE job_id = ? AND status = 'queued'",
                (job_id,),
            )
    c.execute(
        f"UPDATE flow_runs SET state = 'cancelled', next_due_at = NULL, updated_at = ? "
        f"WHERE contact_id = ? AND (state IN ({','.join('?' * len(_LIVE_RUN_STATES))}) "
        f"OR state = 'failed' AND error IN ({','.join('?' * len(REPEATABLE_ERRORS))}))",
        (now, igsid, *_LIVE_RUN_STATES, *REPEATABLE_ERRORS),
    )
    c.execute(
        "UPDATE sequence_subscriptions SET state = 'cancelled', next_due_at = NULL "
        "WHERE contact_id = ? AND state = 'active'",
        (igsid,),
    )
    c.execute(
        f"UPDATE flows SET state = 'cancelled', updated_at = ? "
        f"WHERE igsid = ? AND state IN ({','.join('?' * len(_NONTERMINAL_FLOW_STATES))})",
        (now, igsid, *_NONTERMINAL_FLOW_STATES),
    )


def set_consent(c, igsid: str, optin: str, *, now: float) -> None:
    """Set explicit consent on an existing live contact; repeated same value keeps timestamp.

    Setting ``out`` also permanently cancels current work for the contact in the
    same transaction. An explicit ``in`` only updates consent and never revives
    cancelled rows.
    """
    _check_id(igsid)
    optin = _check_optin(optin)
    row = c.execute("SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)).fetchone()
    if row is None or row[0] is not None:
        raise ContactError("not_found", "contact not found")
    c.execute(
        "INSERT INTO contact_optins (contact_id, optin, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(contact_id) DO UPDATE SET "
        " optin = excluded.optin, updated_at = excluded.updated_at "
        "WHERE contact_optins.optin != excluded.optin",
        (igsid, optin, now),
    )
    if optin == "out":
        _cancel_contact_work(c, igsid, now)


def _decode_fields(rows: list[Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in rows:
        try:
            fields[key] = json.loads(value)
        except (TypeError, ValueError):
            fields[key] = value
    return fields


def _shape(row: Any, optin_row: Any, tag_rows: list[Any], field_rows: list[Any]) -> dict[str, Any]:
    return {
        "id": row[0],
        "username": row[1],
        "first_name": row[2],
        "email": row[3],
        "last_user_action_at": row[4],
        "optin": optin_row[0] if optin_row is not None else "unknown",
        "tags": sorted(r[0] for r in tag_rows),
        "fields": _decode_fields(field_rows),
    }


_CONTACT_SQL = (
    "SELECT igsid, username, first_name, email, last_user_action_at, deleted_at "
    "FROM contacts WHERE igsid = ?"
)


def _load_from_conn(c, igsid: str) -> dict[str, Any] | None:
    row = c.execute(_CONTACT_SQL, (igsid,)).fetchone()
    if row is None or row[5] is not None:
        return None
    optin_row = c.execute("SELECT optin FROM contact_optins WHERE contact_id = ?", (igsid,)).fetchone()
    tag_rows = c.execute("SELECT tag_key FROM contact_tags WHERE contact_id = ?", (igsid,)).fetchall()
    field_rows = c.execute(
        "SELECT field_key, value FROM contact_fields WHERE contact_id = ? ORDER BY field_key", (igsid,)
    ).fetchall()
    return _shape(row, optin_row, tag_rows, field_rows)


def _load_many(c, igsids: list[str]) -> list[dict[str, Any]]:
    """Live contacts in the given order, with a fixed number of statements."""
    marks = ",".join("?" * len(igsids))
    rows = {row[0]: row for row in c.execute(
        "SELECT igsid, username, first_name, email, last_user_action_at, deleted_at "
        f"FROM contacts WHERE deleted_at IS NULL AND igsid IN ({marks})", igsids)}
    optins = {row[0]: (row[1],) for row in c.execute(
        f"SELECT contact_id, optin FROM contact_optins WHERE contact_id IN ({marks})", igsids)}
    tags: dict[str, list[Any]] = {igsid: [] for igsid in igsids}
    fields: dict[str, list[Any]] = {igsid: [] for igsid in igsids}
    for contact_id, key in c.execute(
            f"SELECT contact_id, tag_key FROM contact_tags WHERE contact_id IN ({marks})", igsids):
        tags[contact_id].append((key,))
    for contact_id, key, value in c.execute(
            f"SELECT contact_id, field_key, value FROM contact_fields WHERE contact_id IN ({marks}) "
            "ORDER BY contact_id, field_key", igsids):
        fields[contact_id].append((key, value))
    return [_shape(rows[igsid], optins.get(igsid), tags[igsid], fields[igsid]) for igsid in igsids if igsid in rows]


def get_contact(db: Store, igsid: str) -> dict[str, Any] | None:
    _check_id(igsid)
    with db.tx() as c:
        return _load_from_conn(c, igsid)


def _said_stop(c, igsid: str) -> bool:
    """Whether the person is opted out, also when only the hash of an erased person remembers it."""
    return c.execute(
        "SELECT 1 FROM contact_optins WHERE contact_id = ? AND optin = 'out' "
        "UNION SELECT 1 FROM erased_contacts WHERE id_hash = ? AND opted_out = 1", (igsid, contact_hash(igsid)),
    ).fetchone() is not None


def _refuse_optin_after_stop(c, igsid: str, clean: dict[str, Any]) -> None:
    """An API key or the panel does not undo an opt-out. The flow action `set_optin` calls set_consent directly."""
    if clean.get("optin") == "in" and _said_stop(c, igsid):
        raise ContactError("conflict", "this person wrote STOP")


def _create_contact_conn(c, igsid: str, clean: dict[str, Any], *, now: float) -> dict[str, Any]:
    exists = c.execute("SELECT 1 FROM contacts WHERE igsid = ?", (igsid,)).fetchone()
    if exists is not None:
        raise ContactError("conflict", "contact already exists")
    _refuse_optin_after_stop(c, igsid, clean)
    c.execute(
        "INSERT INTO contacts (igsid, username, first_name, email) VALUES (?, ?, ?, ?)",
        (igsid, clean.get("username"), clean.get("first_name"), clean.get("email")),
    )
    _register_arrival(c, igsid, now)
    if "optin" in clean:
        set_consent(c, igsid, clean["optin"], now=now)
    result = _load_from_conn(c, igsid)
    assert result is not None
    return result


def create_contact(db: Store, igsid: str, profile: dict, *, now: float) -> dict[str, Any]:
    _check_id(igsid)
    clean = _validate_profile(profile)
    with db.tx() as c:
        return _create_contact_conn(c, igsid, clean, now=now)


def _update_contact_conn(c, igsid: str, clean: dict[str, Any], *, now: float) -> dict[str, Any]:
    row = c.execute("SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)).fetchone()
    if row is None or row[0] is not None:
        raise ContactError("not_found", "contact not found")
    _refuse_optin_after_stop(c, igsid, clean)
    sets: list[str] = []
    args: list[Any] = []
    for key in ("username", "first_name", "email"):
        if key in clean:
            sets.append(f"{key} = ?")
            args.append(clean[key])
    if sets:
        c.execute(f"UPDATE contacts SET {', '.join(sets)} WHERE igsid = ? AND deleted_at IS NULL",
                  (*args, igsid))
    if "optin" in clean:
        set_consent(c, igsid, clean["optin"], now=now)
    result = _load_from_conn(c, igsid)
    if result is None:
        raise ContactError("not_found", "contact not found")
    return result


def update_contact(db: Store, igsid: str, profile: dict, *, now: float) -> dict[str, Any]:
    _check_id(igsid)
    clean = _validate_profile(profile)
    with db.tx() as c:
        return _update_contact_conn(c, igsid, clean, now=now)


def delete_contact(db: Store, igsid: str, *, now: float) -> bool:
    _check_id(igsid)
    with db.tx() as c:
        row = c.execute("SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)).fetchone()
        if row is None or row[0] is not None:
            return False
        cur = c.execute(
            "UPDATE contacts SET username = NULL, first_name = NULL, email = NULL, deleted_at = ? "
            "WHERE igsid = ? AND deleted_at IS NULL",
            (now, igsid),
        )
        if cur.rowcount == 1:
            _cancel_contact_work(c, igsid, now)
            return True
        return False
