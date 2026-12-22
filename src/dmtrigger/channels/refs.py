"""Ids that do not fit the rest of the program.

The core knows a person by up to 25 digits and puts payloads of up to ~120 characters on buttons. A channel with other
ids or shorter payloads translates here. Must be called outside a store transaction.
"""
from __future__ import annotations

import hashlib

from ..contacts import derived_id, set_consent
from ..store import Store

PAYLOAD_KEEP = 365 * 86400.0


def contact_id(store: Store, stable_id: str, address: str | None = None) -> str:
    """The contact id for a person known to the channel as ``stable_id``.

    ``address`` is what a send needs when that differs from ``stable_id`` (a conversation id, a phone number); the
    newest one wins. A numeric id without a separate address is used as it is and leaves no row.
    """
    contact = derived_id(stable_id)
    if contact == stable_id and address in (None, stable_id):
        return contact
    with store.tx() as c:
        _remember(c, contact, stable_id, address or stable_id)
    return contact


def _remember(c, contact: str, stable_id: str, address: str) -> None:
    c.execute("INSERT INTO channel_contacts (contact_id, stable_id, address) VALUES (?, ?, ?) "
              "ON CONFLICT(contact_id) DO UPDATE SET stable_id=excluded.stable_id, address=excluded.address",
              (contact, stable_id, address))


def paired_contact_id(store: Store, stable_id: str | None, number: str | None) -> str:
    """The same for a channel that names a person by a stable id, by a phone number (digits) or by both.

    A webhook with both is the proof that they are one person: whoever wrote with the number alone keeps the contact.
    Two different stable ids stay two people, the number then belongs to the one who used it last.
    """
    def owner(c, name: str) -> str | None:
        row = c.execute("SELECT contact_id FROM channel_aliases WHERE alias=?", (name,)).fetchone()
        return row[0] if row else None

    with store.tx() as c:
        if stable_id is None:
            contact = owner(c, number)
            if contact is None:
                return number                       # known by the number alone: the contact id itself
            c.execute("UPDATE channel_contacts SET address=? WHERE contact_id=?", (number, contact))
            return contact
        contact = owner(c, stable_id)
        if number is not None and owner(c, number) is None and _is_contact(c, number):
            if contact is None:
                contact = number
            elif c.execute("SELECT 1 FROM contact_optins WHERE contact_id=? AND optin='out'", (number,)).fetchone():
                if _is_contact(c, contact):         # wrote as two people until now: a STOP is for both
                    set_consent(c, contact, "out", now=store.clock())
        contact = contact or derived_id(stable_id)
        _remember(c, contact, stable_id, number or stable_id)
        for alias in filter(None, (stable_id, number)):
            c.execute("INSERT INTO channel_aliases (alias, contact_id) VALUES (?, ?) "
                      "ON CONFLICT(alias) DO UPDATE SET contact_id=excluded.contact_id", (alias, contact))
    return contact


def _is_contact(c, contact: str) -> bool:
    return c.execute("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL", (contact,)).fetchone() is not None


def address(store: Store, contact: str) -> str:
    """Where to send; a contact without a row is its own address."""
    row = store.q1("SELECT address FROM channel_contacts WHERE contact_id=?", (contact,))
    return row["address"] if row else contact


def shorten(store: Store, payload: str) -> str:
    """A 32 character token for a button payload that is too long for the channel."""
    token = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    with store.tx() as c:
        c.execute("INSERT INTO channel_payloads (token, payload, at) VALUES (?, ?, ?) "
                  "ON CONFLICT(token) DO UPDATE SET at=excluded.at", (token, payload, store.clock()))
    return token


def mark(store: Store, key: str) -> None:
    """Remember something about an event for as long as repeated events are recognised."""
    with store.tx() as c:
        c.execute("INSERT INTO seen_events (key, at) VALUES (?, ?) ON CONFLICT(key) DO NOTHING", (key, store.clock()))


def marked(store: Store, key: str) -> bool:
    return store.q1("SELECT 1 FROM seen_events WHERE key=?", (key,)) is not None


def expand(store: Store, token: str) -> str | None:
    row = store.q1("SELECT payload FROM channel_payloads WHERE token=?", (token,))
    return row["payload"] if row else None
