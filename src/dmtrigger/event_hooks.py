"""Events for the owner's own services: signed POST requests to addresses the owner adds (docs/event-hooks.md).

The source is the product log, table ``events``. Every address keeps a cursor over ``events.id``, so nothing is added
to the path that answers people. ``EventSender`` runs in its own thread: it turns new rows into deliveries and sends
them one at a time, outside of any transaction. In rehearsal (``dry_run``) nothing becomes a delivery, so every delivery
except a test comes from a live event; `EventSender.start` draws the line in the log when the mode changes.

Unlike messages to people a delivery is at least once: it is marked after the answer, so a crash in between sends it
again with the same id. A delivery stores no data about the person except the contact id; everything else is read when
it is sent, and somebody erased in the meantime is not sent at all. The last look is taken when the connection to the
receiver already stands (`EventSender._post`). Never log an address: it may contain a key.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit

from . import alerts, analytics
from .config import Account
from .inbox import message_mark
from .outbound_http import HTTPSClient, OutboundError
from .store import Store

log = logging.getLogger("dmtrigger.event_hooks")

# public name -> type in the log
EVENTS = {
    "contact.created": analytics.CONTACT_CREATED,
    "answer.received": analytics.ANSWER_RECEIVED,
    "flow.completed": analytics.FLOW_COMPLETED,
    "link.clicked": analytics.LINK_CLICKED,
    "payment.paid": analytics.PAYMENT_PAID,
}
PUBLIC = {stored: public for public, stored in EVENTS.items()}
TEST = "test"
FIELDS = ("email", "phone", "answer")       # personal data, each only when the owner asked for it
SIGNATURE_HEADER = "X-DMTrigger-Signature"
ID_HEADER = "X-DMTrigger-Event-Id"

MAX_HOOKS = 10
RETRY_AFTER = (30.0, 120.0, 600.0, 3600.0, 21600.0)
MAX_FAILURES = 20                           # failed deliveries in a row, each after all its attempts
MAX_WAITING = 5000                          # per address; the oldest go first
SCAN_BATCH = 1000                           # rows of the log in one transaction
SLOW_S = 2.0                                # a receiver that needs longer goes behind the others, like a failing one
REST_S = 30.0                               # after a failed attempt the other deliveries of the address wait too
BUSY_S = 5.0                                # all threads for requests are taken
KEEP_S = 7 * 86400.0                        # finished deliveries, for the numbers in the panel
SALT_KEY = "event_hooks_salt"
MODE_KEY = "event_hooks_rehearsal"
# For the whole process: a name server that hangs keeps a thread longer than an attempt lasts.
_THREADS = threading.BoundedSemaphore(4)
_LOCAL_NAMES = ("localhost", "local", "internal", "intranet", "lan", "home", "corp", "arpa", "test", "invalid")
_KEYS = ("url", "events", "fields", "active")


class EventHookError(ValueError):
    def __init__(self, message: str, *, status: int = 422, code: str = "invalid_event_hook", path: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = [] if path is None else [{"path": path, "message": message}]


# ---------------------------------------------------------------- the owner's side
def _check_url(value: object) -> str:
    """Refuse what can be told without a DNS request; the client checks the resolved address before every request."""
    url = value.strip() if isinstance(value, str) else ""
    try:
        HTTPSClient.for_destination(url)
    except OutboundError:
        raise EventHookError("url must be a public https:// address on port 443, without a user name or #",
                             code="invalid_url", path="/url") from None
    host = (urlsplit(url).hostname or "").lower()
    try:
        internal = not ipaddress.ip_address(host).is_global
    except ValueError:
        last = host.rpartition(".")[2]
        internal = last in _LOCAL_NAMES or last.isdigit()       # 127.1 is an address too
    if internal:
        raise EventHookError("url points into an internal network", code="internal_url", path="/url")
    return url


def _check_choice(value: object, name: str, allowed: tuple[str, ...], *, required: bool) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in allowed for item in value):
        raise EventHookError(f"{name} must be a list of: {', '.join(allowed)}", path="/" + name)
    if required and not value:
        raise EventHookError(f"{name} must name at least one", path="/" + name)
    return [item for item in allowed if item in value]


def _check_payload(payload: object, *, partial: bool) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise EventHookError("request body must be an object", path="")
    for key in payload:
        if key not in _KEYS:
            raise EventHookError("unknown field", path="/" + str(key).replace("~", "~0").replace("/", "~1"))
    if partial and not payload:
        raise EventHookError("nothing to change", path="")
    values: dict[str, Any] = {}
    if "url" in payload or not partial:
        values["url"] = _check_url(payload.get("url"))
    if "events" in payload or not partial:
        values["events"] = _check_choice(payload.get("events"), "events", tuple(EVENTS), required=True)
    if "fields" in payload or not partial:
        values["fields"] = _check_choice(payload.get("fields", []), "fields", FIELDS, required=False)
    if "active" in payload:
        if not isinstance(payload["active"], bool):
            raise EventHookError("active must be true or false", path="/active")
        values["active"] = payload["active"]
    return values


def _shape(c: Any, row: Any) -> dict[str, Any]:
    """Of the address only the host: any part of the rest may be a key."""
    counts = dict(map(tuple, c.execute(
        "SELECT status, COUNT(*) FROM event_hook_deliveries WHERE hook_id=? AND status<>'delivered' AND type<>'test' "
        "GROUP BY status", (row["id"],))))
    return {
        "id": row["id"], "host": urlsplit(row["url"]).hostname, "events": json.loads(row["events"]),
        "fields": json.loads(row["fields"]), "active": bool(row["active"]), "off_reason": row["off_reason"],
        "created_at": row["created_at"], "last_ok_at": row["last_ok_at"],
        "last_error": None if row["last_error"] is None else {
            "code": row["last_error"], "status": row["last_status"], "at": row["last_error_at"]},
        "waiting": counts.get("pending", 0), "failed": counts.get("failed", 0), "dropped": row["dropped"],
    }


def _load(c: Any, hook_id: int) -> Any:
    row = c.execute("SELECT * FROM event_hooks WHERE id=?", (hook_id,)).fetchone()
    if row is None:
        raise EventHookError("event hook not found", status=404, code="not_found")
    return row


def list_hooks(db: Store) -> list[dict[str, Any]]:
    with db.tx() as c:
        return [_shape(c, row) for row in c.execute("SELECT * FROM event_hooks ORDER BY id").fetchall()]


def get_hook(db: Store, hook_id: int) -> dict[str, Any]:
    """For the edit form: with the whole address."""
    with db.tx() as c:
        row = _load(c, hook_id)
        return {**_shape(c, row), "url": row["url"]}


def _log_end(c: Any) -> int:
    return c.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def create_hook(db: Store, payload: object, *, now: float) -> dict[str, Any]:
    """The only answer with the secret, next to `rotate_secret`."""
    values = _check_payload(payload, partial=False)
    secret = _new_secret()
    with db.tx() as c:
        if c.execute("SELECT COUNT(*) FROM event_hooks").fetchone()[0] >= MAX_HOOKS:
            raise EventHookError(f"at most {MAX_HOOKS} event hooks are allowed", status=409, code="too_many", path="")
        # tells the ids of two installations apart that send to one service
        if not c.execute("SELECT 1 FROM account_state WHERE key=?", (SALT_KEY,)).fetchone():
            db.set_state(c, SALT_KEY, secrets.token_hex(4))
        alerts.emit(c, "event_hook_changed", now=now, cooldown=0)
        hook_id = c.execute(
            "INSERT INTO event_hooks (url, events, fields, secret, active, cursor, created_at) VALUES (?,?,?,?,?,?,?)",
            (values["url"], json.dumps(values["events"]), json.dumps(values["fields"]), secret,
             int(values.get("active", True)), _log_end(c), now)).lastrowid
        return {**_shape(c, _load(c, hook_id)), "url": values["url"], "secret": secret}


def update_hook(db: Store, hook_id: int, payload: object, *, now: float | None = None) -> dict[str, Any]:
    values = _check_payload(payload, partial=True)
    with db.tx() as c:
        row = _load(c, hook_id)
        if (values.get("url", row["url"]) != row["url"]
                or values.get("fields", json.loads(row["fields"])) != json.loads(row["fields"])):
            alerts.emit(c, "event_hook_changed", now=db.clock() if now is None else now, cooldown=0)
        for key in ("events", "fields"):
            if key in values:
                c.execute(f"UPDATE event_hooks SET {key}=? WHERE id=?", (json.dumps(values[key]), hook_id))
        if values.get("url", row["url"]) != row["url"]:
            c.execute("UPDATE event_hooks SET url=?, generation=generation+1, failures=0, trouble=0, "
                      "rest_until=0, last_ok_at=NULL, last_error=NULL, last_status=NULL, last_error_at=NULL "
                      "WHERE id=?", (values["url"], hook_id))
        if values.get("active", bool(row["active"])) != bool(row["active"]):
            if values["active"]:                    # what happened while it was off is not sent later
                c.execute("UPDATE event_hooks SET active=1, off_reason=NULL, generation=generation+1, failures=0, "
                          "trouble=0, rest_until=0, cursor=MAX(cursor, ?) WHERE id=?", (_log_end(c), hook_id))
            else:
                _switch_off(c, hook_id, None)
        return _shape(c, _load(c, hook_id))


def _switch_off(c: Any, hook_id: int, reason: str | None) -> None:
    c.execute("UPDATE event_hooks SET active=0, off_reason=?, generation=generation+1 WHERE id=?", (reason, hook_id))
    c.execute("DELETE FROM event_hook_deliveries WHERE hook_id=? AND status='pending' AND type<>'test'", (hook_id,))


def _add_failures(c: Any, hook_id: int, count: int, *, gone: bool = False) -> None:
    """Count events that will not be tried again; a receiver that takes nothing switches itself off."""
    c.execute("UPDATE event_hooks SET failures=failures+? WHERE id=?", (count, hook_id))
    row = c.execute("SELECT active, failures FROM event_hooks WHERE id=?", (hook_id,)).fetchone()
    if row["active"] and (gone or row["failures"] >= MAX_FAILURES):
        _switch_off(c, hook_id, "gone" if gone else "failures")
        log.warning("event hook %d switched itself off", hook_id)


def delete_hook(db: Store, hook_id: int) -> None:
    with db.tx() as c:
        _load(c, hook_id)
        c.execute("DELETE FROM event_hook_deliveries WHERE hook_id=?", (hook_id,))
        c.execute("DELETE FROM event_hooks WHERE id=?", (hook_id,))


def rotate_secret(db: Store, hook_id: int) -> dict[str, Any]:
    secret = _new_secret()
    with db.tx() as c:
        _load(c, hook_id)
        c.execute("UPDATE event_hooks SET secret=? WHERE id=?", (secret, hook_id))
    return {"id": hook_id, "secret": secret}


def queue_test(db: Store, hook_id: int, *, now: float) -> dict[str, Any]:
    """One attempt, also while the address is off. A second click before it left changes nothing."""
    with db.tx() as c:
        _load(c, hook_id)
        waiting = c.execute("SELECT public_id FROM event_hook_deliveries WHERE hook_id=? AND type=? "
                            "AND status='pending'", (hook_id, TEST)).fetchone()
        public_id = waiting[0] if waiting else f"evt_{_salt(c)}_test_{secrets.token_hex(8)}"
        if not waiting:
            _queue(c, hook_id, None, public_id, TEST, None, now)
    return {"id": public_id}


def get_test(db: Store, hook_id: int, public_id: str) -> dict[str, Any]:
    """What became of exactly this test."""
    row = db.q1("SELECT * FROM event_hook_deliveries WHERE hook_id=? AND public_id=? AND type='test'",
                (hook_id, public_id))
    if row is None:
        raise EventHookError("test not found", status=404, code="not_found")
    return {"id": public_id, "state": "waiting" if row["status"] == "pending" else row["status"],
            "error": None if row["error"] is None else {
                "code": row["error"], "status": row["error_status"], "at": row["updated_at"]}}


def _salt(c: Any) -> str:
    return json.loads(c.execute("SELECT value FROM account_state WHERE key=?", (SALT_KEY,)).fetchone()[0])


def _queue(c: Any, hook_id: int, event_id: int | None, public_id: str, kind: str, contact_id: str | None,
           now: float) -> None:
    c.execute("INSERT INTO event_hook_deliveries (hook_id, event_id, public_id, type, contact_id, next_at, created_at, "
              "updated_at) VALUES (?,?,?,?,?,?,?,?)", (hook_id, event_id, public_id, kind, contact_id, now, now, now))


def clean(c: Any, *, now: float) -> None:
    c.execute("DELETE FROM event_hook_deliveries WHERE status<>'pending' AND updated_at<?", (now - KEEP_S,))


# ---------------------------------------------------------------- the request
def sign(secret: str, body: bytes, at: int) -> str:
    digest = hmac.new(secret.encode("utf-8"), f"{at}.".encode("ascii") + body, hashlib.sha256).hexdigest()
    return f"t={at},v1={digest}"


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _account(acc: Account) -> dict[str, Any]:
    return {"id": acc.ig_user_id, "username": acc.username or None, "channel": acc.channel}


_EMAIL = re.compile(r"[^\s@]@[^\s@]+\.[^\s@]")
# seven or more digits with at most three other signs in between; a colon, a comma or a new line ends a number
_NUMBER = re.compile(r"\d(?:(?:[^\w,:;\n]|_){0,3}\d){6,}")
# a date, with the hour of the time that may follow
_DATE = re.compile(r"(?:(?:0?[1-9]|[12]\d|3[01])([./-])(?:0?[1-9]|1[0-2])\1(?:19|20)\d\d"
                   r"|(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:[0-2]\d|3[01]))(?: [0-2]?\d)?")


def _personal(value: str) -> set[str]:
    """What a text really contains, whatever it was asked for. In doubt a number is a phone number."""
    text = unicodedata.normalize("NFKC", value)
    kinds = {"email"} if _EMAIL.search(text) else set()
    if any(not _DATE.fullmatch(match[0]) for match in _NUMBER.finditer(text)):
        kinds.add("phone")
    return kinds


def _allowed(value: str | None, fields: list[str]) -> str | None:
    return value if value is not None and _personal(value) <= set(fields) else None


# Properties that hold a phone number: the key `phone` and whatever a running flow fills from a question about it.
_PHONE_KEYS = (
    "SELECT 'phone' UNION SELECT substr(json_extract(n.value, '$.save_to'), 7) FROM flow_defs d "
    "JOIN flow_versions v ON v.flow_id=d.id AND v.version=d.active_version, json_each(v.spec, '$.nodes') n "
    "WHERE d.deleted_at IS NULL AND json_extract(n.value, '$.type')='question' "
    "AND json_extract(n.value, '$.format')='phone' AND json_extract(n.value, '$.save_to') LIKE 'field.%'"
)


def _phone(c: Any, contact_id: str, channel: str) -> str | None:
    row = c.execute(f"SELECT value FROM contact_fields WHERE contact_id=? AND field_key IN ({_PHONE_KEYS}) "
                    "ORDER BY updated_at DESC LIMIT 1", (contact_id,)).fetchone()
    if row is not None:
        return str(json.loads(row[0]))
    if channel != "whatsapp":
        return None
    row = c.execute("SELECT address FROM channel_contacts WHERE contact_id=?", (contact_id,)).fetchone()
    number = row[0] if row else contact_id
    return "+" + number if _is_number(number) else None


def _is_number(value: str) -> bool:
    return value.isdigit() and len(value) <= 20             # a longer contact id is made up by the program


def _answer(c: Any, contact_id: str, meta: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    data = {"run_id": meta["run_id"], "format": meta["format"], "saved_to": meta["save_to"]}
    kinds = {"answer"}
    if meta["format"] == "email" or meta["save_to"] == "contact.email":
        kinds.add("email")
    if meta["format"] == "phone" or c.execute(f"SELECT 1 WHERE ? IN ({_PHONE_KEYS})",
                                               (meta["save_to"].removeprefix("field."),)).fetchone():
        kinds.add("phone")
    row = c.execute("SELECT m.text, m.external_id FROM messages m JOIN threads t ON t.id=m.thread_id "
                    "WHERE m.id=? AND t.contact_id=?", (meta["message_id"], contact_id)).fetchone()
    # the number alone is not enough: after a deletion a later message can get it
    same = row is not None and message_mark(row["external_id"] or "") == meta["message_mark"]
    text = row["text"] if same else None
    if kinds | _personal(text or "") <= set(fields):
        data["text"] = text
    return data


def _body(c: Any, hook: Any, delivery: Any, acc: Account) -> dict[str, Any] | None:
    """What to send now; None when the person is gone or the owner no longer wants this event."""
    fields = json.loads(hook["fields"])
    if delivery["type"] == TEST:
        return _sample(delivery, fields, acc)
    event = c.execute("SELECT * FROM events WHERE id=?", (delivery["event_id"],)).fetchone()
    if event is None or event["contact_id"] is None or delivery["type"] not in json.loads(hook["events"]):
        return None
    person = c.execute("SELECT username, email FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                       (event["contact_id"],)).fetchone()
    if person is None:
        return None
    contact_id = event["contact_id"]
    # on WhatsApp the id of a contact may be the phone number itself
    hidden = acc.channel == "whatsapp" and _is_number(contact_id) and "phone" not in fields
    contact = {"id": None if hidden else contact_id, "username": _allowed(person["username"], fields)}
    if "email" in fields:
        contact["email"] = _allowed(person["email"], fields)
    if "phone" in fields:
        contact["phone"] = _allowed(_phone(c, contact_id, acc.channel), fields)
    meta = json.loads(event["meta"])
    if delivery["type"] == "answer.received":
        data = _answer(c, contact_id, meta, fields)
    elif delivery["type"] == "link.clicked":
        data = {"button_id": event["button_id"]}
    elif delivery["type"] == "payment.paid":
        data = {key: meta[key] for key in ("product", "provider", "amount", "currency")}
    else:
        data = {"run_id": meta["run_id"]} if "run_id" in meta else {}
    return {"id": delivery["public_id"], "type": delivery["type"], "created_at": _iso(event["at"]),
            "account": _account(acc), "contact": contact,
            "flow": {"id": event["flow_id"], "node_id": event["node_id"]} if event["flow_id"] else None, "data": data}


def _sample(delivery: Any, fields: list[str], acc: Account) -> dict[str, Any]:
    """An invented answer with every key the owner has chosen, so that a service can learn the shape from it."""
    contact = {"id": "1000000000000001", "username": "sample.person"}
    data = {"run_id": 1, "format": "text", "saved_to": "field.city"}
    if "email" in fields:
        contact["email"] = "sample@example.com"
    if "phone" in fields:
        contact["phone"] = "+15550100123"
    if "answer" in fields:
        data["text"] = "Sample answer"
    return {"id": delivery["public_id"], "type": TEST, "created_at": _iso(delivery["created_at"]),
            "account": _account(acc), "contact": contact, "flow": {"id": "sample-flow", "node_id": "question"},
            "data": data}


def _accepted(url: str, exc: OutboundError) -> bool:
    """A Google Apps Script has already run when it answers a POST with a redirect to the page with its output."""
    return (exc.status == 302 and urlsplit(url).hostname == "script.google.com"
            and exc.location.startswith("https://script.googleusercontent.com/"))


# ---------------------------------------------------------------- the sender
class EventSender:
    """``step`` does one piece of work; ``run`` is the thread around it."""

    def __init__(self, db: Store, account: Callable[[], Account], *, clock=time.time, dry_run: bool = False,
                 connect: Callable[[str], Any] | None = None):
        self.db = db
        self.account = account
        self.clock = clock
        self.dry_run = dry_run              # rehearsal: events are passed over, only a test the owner asked for leaves
        self.connect = connect or (lambda url: HTTPSClient.for_destination(url, _THREADS))
        self.stop = threading.Event()
        self._clients: dict[str, Any] = {}          # one per host: a host that hangs keeps one thread, not all
        self._turn = 0
        self._served: dict[int, int] = {}
        self._troubled_turn = clock() + REST_S      # until then a slow or failing receiver goes behind the others

    def start(self) -> None:
        """Call before anything can add events: the log itself does not tell a rehearsal from real life."""
        before = self.db.get_state(MODE_KEY, self.dry_run)
        if self.dry_run and not before:             # real events that nobody has collected yet
            while self._collect(self.clock(), live=True):
                pass
        with self.db.tx() as c:
            if before and not self.dry_run:         # the rehearsal is not sent afterwards
                c.execute("UPDATE event_hooks SET cursor=MAX(cursor, ?)", (_log_end(c),))
            self.db.set_state(c, MODE_KEY, self.dry_run)

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                busy = self.step(self.clock())
            except Exception as exc:                # type only: a text could contain the address
                if self.stop.is_set():              # the database is closed without waiting for a request
                    return
                log.error("sending events failed: %s", type(exc).__name__)
                busy = False
            if not busy:
                self.stop.wait(1.0)

    def step(self, now: float) -> bool:
        """Collect new events, then make at most one request. True if it did something."""
        collected = self._collect(now)
        return self._send_one(now) or collected

    def _collect(self, now: float, *, live: bool | None = None) -> bool:
        """One batch of the log for every hook. True if something was queued or there is more to read."""
        live = not self.dry_run if live is None else live
        more = False
        for (hook_id,) in self.db.q("SELECT id FROM event_hooks WHERE active=1 "
                                    "AND cursor<(SELECT MAX(id) FROM events)"):
            with self.db.tx() as c:
                hook = c.execute("SELECT * FROM event_hooks WHERE id=? AND active=1", (hook_id,)).fetchone()
                log_end = _log_end(c)
                if hook is None or hook["cursor"] >= log_end:
                    continue
                rows, end = [], log_end
                if live:
                    # a range of the primary key: with a condition on the type SQLite would walk through the whole
                    # history of that type
                    end = min(log_end, hook["cursor"] + SCAN_BATCH)
                    kinds = {EVENTS[name] for name in json.loads(hook["events"])}
                    rows = [row for row in c.execute("SELECT id, type, contact_id FROM events WHERE id>? AND id<=? "
                                                     "ORDER BY id", (hook["cursor"], end))
                            if row["type"] in kinds and row["contact_id"] is not None]
                salt = _salt(c)
                for row in rows:
                    _queue(c, hook_id, row["id"], f"evt_{salt}_{row['id']}", PUBLIC[row["type"]],
                           row["contact_id"], now)
                c.execute("UPDATE event_hooks SET cursor=? WHERE id=?", (end, hook_id))
                if rows:
                    self._trim(c, hook_id)
                more = more or bool(rows) or end < log_end
        return more

    @staticmethod
    def _trim(c: Any, hook_id: int) -> None:
        queued = "FROM event_hook_deliveries WHERE hook_id=? AND status='pending' AND type<>'test'"
        extra = c.execute(f"SELECT COUNT(*) {queued}", (hook_id,)).fetchone()[0] - MAX_WAITING
        if extra <= 0:
            return
        old = c.execute(f"SELECT id, attempts {queued} ORDER BY id LIMIT ?", (hook_id, extra)).fetchall()
        c.executemany("DELETE FROM event_hook_deliveries WHERE id=?", [(row["id"],) for row in old])
        c.execute("UPDATE event_hooks SET dropped=dropped+? WHERE id=?", (extra, hook_id))
        # under load a dead receiver never gets to the last attempt of anything
        _add_failures(c, hook_id, sum(row["attempts"] > 0 for row in old))

    def _next(self, now: float) -> tuple[int, int] | None:
        """Hook and delivery: a test first, then the oldest one of the address that was served longest ago.

        An address in trouble comes after the others, but gets one turn in ``REST_S`` even when they are always busy.
        """
        test = self.db.q1("SELECT hook_id, id FROM event_hook_deliveries WHERE type='test' AND status='pending' "
                          "AND next_at<=? ORDER BY next_at LIMIT 1", (now,))
        if test is not None or self.dry_run:
            return test and tuple(test)
        troubled_first = now >= self._troubled_turn
        hooks = self.db.q("SELECT id, trouble FROM event_hooks WHERE active=1 AND NOT (rest_until>? AND rest_until<=?)",
                          (now, now + REST_S))          # a rest further away comes from a clock that was set back
        for hook in sorted(hooks, key=lambda row: (bool(row["trouble"]) != troubled_first,
                                                   self._served.get(row["id"], 0))):
            row = self.db.q1("SELECT id FROM event_hook_deliveries WHERE hook_id=? AND status='pending' AND next_at<=? "
                             "AND type<>'test' ORDER BY next_at, id LIMIT 1", (hook["id"], now))
            if row is not None:
                return hook["id"], row["id"]
        return None

    def _send_one(self, now: float) -> bool:
        found = self._next(now)
        if found is None:
            return False
        hook_id, delivery_id = found
        self._turn += 1
        self._served[hook_id] = self._turn
        with self.db.tx() as c:
            ready = self._ready(c, hook_id, delivery_id)
        if ready is None:
            return True                             # it changed since `_next` looked
        hook, delivery, raw = ready
        began = self.clock()
        error = OutboundError("internal_error") if raw is None else self._post(hook, delivery_id)
        if str(error) == "https_cancelled":
            return True
        now = self.clock()                          # every delay counts from the end of the attempt
        with self.db.tx() as c:
            if str(error) == "https_busy":          # nothing was tried: neither an attempt nor a failure
                c.execute("UPDATE event_hook_deliveries SET next_at=? WHERE id=?", (now + BUSY_S, delivery_id))
                c.execute("UPDATE event_hooks SET rest_until=MAX(rest_until, ?) WHERE id=?", (now + BUSY_S, hook_id))
            else:
                self._settle(c, hook, delivery, error, now, now - began)
        return True

    def _ready(self, c: Any, hook_id: int, delivery_id: int) -> tuple[Any, Any, bytes | None] | None:
        """The hook, the delivery and the body as of now; None when there is nothing to send any more."""
        hook = c.execute("SELECT * FROM event_hooks WHERE id=?", (hook_id,)).fetchone()
        delivery = c.execute("SELECT * FROM event_hook_deliveries WHERE id=? AND status='pending'",
                             (delivery_id,)).fetchone()
        if hook is None or delivery is None or (
                delivery["type"] != TEST and (self.dry_run or not hook["active"])):
            return None
        try:
            body = _body(c, hook, delivery, self.account())
        except (KeyError, TypeError, ValueError):   # an event we cannot read must not hold up the ones behind it
            return hook, delivery, None
        if body is None:
            c.execute("DELETE FROM event_hook_deliveries WHERE id=?", (delivery_id,))
            return None
        return hook, delivery, json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")

    def _post(self, hook: Any, delivery_id: int) -> OutboundError | None:
        def last_look() -> tuple[bytes, dict[str, str]] | None:
            """Finding and reaching the receiver takes seconds: meanwhile the person may be erased, the address
            switched off, a field unticked or the secret replaced."""
            try:
                with self.db.tx() as c:
                    ready = None if self.stop.is_set() else self._ready(c, hook["id"], delivery_id)
            except sqlite3.Error:                   # closed: the program is stopping
                return None
            if ready is None or ready[2] is None or ready[0]["generation"] != hook["generation"]:
                return None
            fresh, delivery, raw = ready
            return raw, {ID_HEADER: delivery["public_id"],
                         SIGNATURE_HEADER: sign(fresh["secret"], raw, int(self.clock()))}

        host = urlsplit(hook["url"]).hostname
        if host not in self._clients:
            self._clients[host] = self.connect(hook["url"])
        try:
            self._clients[host].request(hook["url"], "POST", last_look, read_json=False)
        except OutboundError as exc:
            return None if _accepted(hook["url"], exc) else exc
        return None

    def _settle(self, c: Any, hook: Any, delivery: Any, error: OutboundError | None, now: float, took: float) -> None:
        hook_id, test = hook["id"], delivery["type"] == TEST
        trouble = error is not None or took > SLOW_S
        if trouble or hook["trouble"]:
            self._troubled_turn = now + REST_S
        same = c.execute("SELECT 1 FROM event_hooks WHERE id=? AND generation=?",
                         (hook_id, hook["generation"])).fetchone()
        waits = c.execute("SELECT 1 FROM event_hook_deliveries WHERE id=? AND status='pending'",
                          (delivery["id"],)).fetchone()
        if same is None or waits is None:
            return                                  # set up again or erased meanwhile: this answer is about the past
        attempts = delivery["attempts"] + 1
        if error is None:
            c.execute("UPDATE event_hook_deliveries SET status='delivered', attempts=?, error=NULL, error_status=NULL, "
                      "updated_at=? WHERE id=?", (attempts, now, delivery["id"]))
            # a slow receiver rests as long as it took: it never gets more than half of the time
            c.execute("UPDATE event_hooks SET last_ok_at=?, failures=0, last_error=NULL, last_status=NULL, "
                      "last_error_at=NULL, trouble=?, rest_until=? WHERE id=?",
                      (now, int(trouble), now + took if trouble else 0, hook_id))
            return
        final = test or attempts > len(RETRY_AFTER)
        c.execute("UPDATE event_hook_deliveries SET status=?, attempts=?, next_at=?, error=?, error_status=?, "
                  "updated_at=? WHERE id=?", ("failed" if final else "pending", attempts,
                                 now if final else now + RETRY_AFTER[attempts - 1], str(error), error.status, now,
                                 delivery["id"]))
        c.execute("UPDATE event_hooks SET last_error=?, last_status=?, last_error_at=? WHERE id=?",
                  (str(error), error.status, now, hook_id))
        if not test:
            c.execute("UPDATE event_hooks SET trouble=1, rest_until=? WHERE id=?", (now + REST_S, hook_id))
        _add_failures(c, hook_id, int(final and not test), gone=error.status == 410)
