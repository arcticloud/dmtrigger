"""Selling inside a conversation: links to the owner's payment page and the signed notifications of the service.

The owner makes the page at the service. A flow sends every person their own link to it, with an order id inside. The
service posts to `<public_url>/pay/<provider>` when the order is paid, and the person gets the tag of the product.
We never create payments and never see a card. Facts about the services: docs/payments.md.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlsplit

from . import alerts, analytics
from .contact_attributes import _check_key, _validate_name, set_tag
from .contacts import ContactError
from .links import location
from .store import Store

log = logging.getLogger("dmtrigger.payments")

# where the link of each service carries our order id
ORDER_FIELDS = {"stripe": "client_reference_id", "prodamus": "order_id", "generic": "order"}
# The buyer or the script behind the address names the sum, so without a price any sum would do. Stripe sets its own.
PRICED = ("prodamus", "generic")
KEEP = 365 * 86400.0                # an unpaid order; later its notification counts as unknown
TOLERANCE_S = 300                   # between our clock and the time a service signed
WAIT_S = 5.0                        # for a busy database; the service repeats a notification that got a 503
RECENT = 20
REVIEWS = 100                       # payments the owner has to look at, listed before the others
_STATUSES = ("waiting", "paid", "review", "again", "sorted")
MAX_LINK = 1000
DRY_KEY = "payments_dry"            # account_state: dry_run of the account, written by the engine at start
SEEN_KEY = "payment_notifications"  # account_state: {"unknown": number, provider: time, "tests": {provider: time}}
_ORDER = re.compile(r"[A-Za-z0-9_-]{22}")                   # secrets.token_urlsafe(16), allowed by every service
_AMOUNT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,3})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
# https://docs.stripe.com/currencies: amounts of these are whole numbers. ISK and UGX are sent with two decimals.
_NO_DECIMALS = frozenset("BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF VND VUV XAF XOF XPF".split())
_THREE_DECIMALS = frozenset("BHD JOD KWD OMR TND".split())
_FORM_FIELDS, _FORM_DEPTH = 500, 6


class PaymentError(ValueError):
    def __init__(self, code: str, message: str, path: str = "", *, status: int = 422):
        super().__init__(message)
        self.status, self.code = status, code
        self.details = [{"path": path, "message": message}]


class Refused(Exception):
    """The signature is missing or wrong, or its time is too far away."""


@dataclass(frozen=True)
class Notice:
    """A genuine notification that an order was paid."""

    order: str
    payment_id: str
    amount: Decimal | None
    currency: str
    test: bool = False              # nobody was charged
    intent: str = ""                # what a refund at Stripe names


@dataclass(frozen=True)
class Refund:
    """A genuine notification that the money went back, or that the buyer asks their bank for it."""

    intent: str
    test: bool = False


def _decimals(currency: str) -> int:
    return 0 if currency in _NO_DECIMALS else 3 if currency in _THREE_DECIMALS else 2


# ------------------------------------------------------------------------------------------------ products
_PRODUCT = ("id", "title", "provider", "link", "tag", "amount", "currency")


def list_products(db: Store) -> list[dict[str, Any]]:
    return [dict(row) for row in db.q(f"SELECT {', '.join(_PRODUCT)} FROM payment_products ORDER BY title, id")]


def _price(payload: Mapping[str, Any]) -> tuple[str | None, str | None]:
    amount, currency = payload.get("amount"), payload.get("currency")
    if amount is None and currency is None:
        if payload["provider"] in PRICED:
            raise PaymentError("invalid_product", "a product of this service needs an amount and a currency", "amount")
        return None, None
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise PaymentError("invalid_product", "currency must be a code of three capital letters", "currency")
    if (not isinstance(amount, str) or not _AMOUNT.fullmatch(amount) or not Decimal(amount)
            or len(amount.partition(".")[2]) > _decimals(currency)):
        raise PaymentError("invalid_product", "amount must be a price like 1990 or 19.90", "amount")
    return amount, currency


def _check_link(link: object) -> str:
    if isinstance(link, str) and len(link) <= MAX_LINK and link.isprintable() and " " not in link:
        try:
            parts = urlsplit(link)
            if parts.scheme == "https" and "@" not in parts.netloc and location(link) is not None:
                return link
        except ValueError:
            pass
    raise PaymentError("invalid_product", "link must be an address that starts with https://", "link")


def save_product(db: Store, payload: object, *, create: bool, now: float) -> dict[str, Any]:
    if not isinstance(payload, dict) or not {"id", "title", "provider", "link", "tag"} <= payload.keys() <= {*_PRODUCT}:
        raise PaymentError("invalid_product", "expected id, title, provider, link, tag and optionally amount, currency")
    try:
        key, title, tag = _check_key(payload["id"]), _validate_name(payload["title"]), _check_key(payload["tag"])
    except ContactError as exc:
        raise PaymentError("invalid_product", str(exc)) from None
    if not isinstance(payload["provider"], str) or payload["provider"] not in ORDER_FIELDS:
        raise PaymentError("invalid_product", f"provider must be one of {', '.join(ORDER_FIELDS)}", "provider")
    amount, currency = _price(payload)
    row = (title, payload["provider"], _check_link(payload["link"]), tag, amount, currency, now, key)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM tags WHERE key=?", (tag,)).fetchone() is None:
            raise PaymentError("invalid_product", "this tag does not exist", "tag")
        known = c.execute("SELECT 1 FROM payment_products WHERE id=?", (key,)).fetchone() is not None
        if create and known:
            raise PaymentError("conflict", "a product with this id exists already", "id", status=409)
        if not create and not known:
            raise PaymentError("not_found", "product not found", status=404)
        if create:
            c.execute("INSERT INTO payment_products (title, provider, link, tag, amount, currency, updated_at, id) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
        else:
            c.execute("UPDATE payment_products SET title=?, provider=?, link=?, tag=?, amount=?, currency=?, "
                      "updated_at=? WHERE id=?", row)
    return dict(zip(_PRODUCT, (key, title, payload["provider"], payload["link"], tag, amount, currency)))


def delete_product(db: Store, key: str) -> bool:
    """The orders stay: somebody may still pay through a link that was sent before."""
    with db.tx() as c:
        return c.execute("DELETE FROM payment_products WHERE id=?", (key,)).rowcount == 1


# ------------------------------------------------------------------------------------------------ orders
def order_link(link: str, provider: str, order: str) -> str:
    """The payment page with our order id, everything else in the address stays as the owner wrote it."""
    field = ORDER_FIELDS[provider]
    parts = urlsplit(link)
    query = [item for item in parts.query.split("&") if item and unquote_plus(item.partition("=")[0]) != field]
    return parts._replace(query="&".join([*query, f"{field}={order}"])).geturl()


def open_order(c, product_id: str, *, contact_id: str, run_id: int, flow_id: str, node_id: str, button_id: str,
               now: float) -> str | None:
    """The person's own link behind one button.

    A step that is sent again gives the same order, until it is paid or the product has moved to another service.
    """
    product = c.execute("SELECT * FROM payment_products WHERE id=?", (product_id,)).fetchone()
    if product is None:
        return None
    found = c.execute("SELECT id FROM payments WHERE run_id=? AND node_id=? AND button_id=? AND product_id=? "
                      "AND provider=? AND status='waiting'",
                      (run_id, node_id, button_id, product_id, product["provider"])).fetchone()
    order = found[0] if found else secrets.token_urlsafe(16)
    if found is None:
        c.execute("INSERT INTO payments (id, product_id, provider, contact_id, run_id, flow_id, node_id, button_id, "
                  "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (order, product_id, product["provider"], contact_id, run_id, flow_id, node_id, button_id, now))
    return order_link(product["link"], product["provider"], order)


def button_url(c, product_id: str, *, now: float, **button: Any) -> str:
    """The address behind a button of a message that is about to be queued."""
    if c.execute("SELECT 1 FROM account_state WHERE key=? AND value='true'", (DRY_KEY,)).fetchone():
        row = c.execute("SELECT link FROM payment_products WHERE id=?", (product_id,)).fetchone()
        url = row[0] if row else None                       # nobody gets this message, so there is nothing to order
    else:
        url = open_order(c, product_id, now=now, **button)
    if url is None:
        raise ContactError("payment_product_missing")
    return url


def paid(c, contact_id: str, products: Collection[str]) -> dict[str, bool]:
    """Whether the person has ever paid for these products, for a condition."""
    found = {row[0] for row in c.execute("SELECT product_id FROM payments WHERE contact_id=? AND status='paid'",
                                         (contact_id,))}
    return {product: product in found for product in products}


def example_links(db: Store) -> dict[str, str]:
    """The links of all products for a simulation, as long as the ones people get."""
    return {row["id"]: order_link(row["link"], row["provider"], "0" * 22)
            for row in db.q("SELECT id, provider, link FROM payment_products")}


# ------------------------------------------------------------------------------------------------ what services send
def _hmac(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


def _same(expected: str, given: str) -> bool:
    return hmac.compare_digest(expected.encode(), given.encode("utf-8", "replace"))


def _check_time(stamp: str, now: float) -> None:
    if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(now - int(stamp)) > TOLERANCE_S:
        raise Refused


def _amount(value: object) -> Decimal | None:
    text = str(value) if type(value) in (str, int, Decimal) else ""
    return Decimal(text) if _AMOUNT.fullmatch(text) else None


def _currency(value: object) -> str:
    text = value.upper() if isinstance(value, str) else ""
    return text if _CURRENCY.fullmatch(text) else ""


def _notice(order: object, payment_id: object, amount: Decimal | None, currency: object) -> Notice:
    payment = str(payment_id) if type(payment_id) in (str, int) else ""
    if not payment or len(payment) > 255 or not payment.isprintable():
        raise ValueError("no payment id")
    return Notice(order if isinstance(order, str) and _ORDER.fullmatch(order) else "", payment, amount,
                  _currency(currency))


def _object(raw: bytes) -> dict:
    value = json.loads(raw.decode("utf-8"), parse_float=Decimal)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _live(event: dict, thing: dict) -> bool:
    """https://docs.stripe.com/api/events/object: false in the test mode, whose secret may be the one in the file."""
    return event.get("livemode") is True and thing.get("livemode") is True


def read_stripe(headers: Mapping[str, str], raw: bytes, secret: str, now: float) -> Notice | Refund | None:
    """https://docs.stripe.com/webhooks#verify-manually. While a secret is being replaced there are several v1."""
    stamp, given = "", []
    for item in headers.get("Stripe-Signature", "").split(","):
        name, _, value = item.strip().partition("=")
        if name == "t":
            stamp = value
        elif name == "v1":
            given.append(value)
    expected = _hmac(secret, stamp.encode("utf-8", "replace") + b"." + raw)
    if not any([_same(expected, value) for value in given]):
        raise Refused
    _check_time(stamp, now)
    event = _object(raw)
    if event.get("type") in ("charge.refunded", "charge.dispute.created"):
        money = event["data"]["object"]
        # `refunded` of a charge is false while only a part went back; a dispute does not have it
        if not isinstance(money.get("payment_intent"), str) or money.get("refunded") is False:
            return None
        return Refund(money["payment_intent"], test=not _live(event, money))
    if event.get("type") not in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        return None
    session = event["data"]["object"]
    if session.get("payment_status") != "paid":     # a bank transfer comes later as async_payment_succeeded
        return None
    currency, total = _currency(session.get("currency")), session.get("amount_total")
    amount = Decimal(total).scaleb(-_decimals(currency)) if type(total) is int and 0 <= total < 10 ** 12 else None
    notice = _notice(session.get("client_reference_id"), session.get("id"), amount, currency)
    intent = session.get("payment_intent")                  # a subscription has none
    return replace(notice, test=not _live(event, session), intent=intent if isinstance(intent, str) else "")


def read_generic(headers: Mapping[str, str], raw: bytes, secret: str, now: float) -> Notice | None:
    stamp = headers.get("X-Timestamp", "")
    expected = "sha256=" + _hmac(secret, stamp.encode("utf-8", "replace") + b"." + raw)
    if not _same(expected, headers.get("X-Signature", "")):
        raise Refused
    _check_time(stamp, now)
    body = _object(raw)
    if body.get("status") != "paid":
        return None
    return _notice(body.get("order"), body.get("id"), _amount(body.get("amount")), body.get("currency"))


def _form(content_type: str, raw: bytes) -> list[tuple[str, str]]:
    """The fields of a form, urlencoded or multipart. Not signed yet, so everything is bounded and nothing is kept."""
    kind, _, rest = content_type.partition(";")
    if kind.strip().lower() == "application/x-www-form-urlencoded":
        return parse_qsl(raw.decode("ascii"), keep_blank_values=True, max_num_fields=_FORM_FIELDS, errors="strict")
    boundary = re.search(r'boundary="?([^";,\s]{1,70})', rest, re.IGNORECASE)
    if kind.strip().lower() != "multipart/form-data" or boundary is None:
        raise ValueError("not a form")
    parts = (b"\r\n" + raw).split(b"\r\n--" + boundary[1].encode("ascii"), _FORM_FIELDS + 2)
    if len(parts) > _FORM_FIELDS + 2 or not parts[-1].startswith(b"--"):
        raise ValueError("a broken form")
    fields = []
    for part in parts[1:-1]:
        head, found, value = part.partition(b"\r\n\r\n")
        name = re.search(r'(?<!file)name="([^"\r\n]{1,300})"', head.decode("utf-8"), re.IGNORECASE)
        if not found or name is None:
            raise ValueError("a broken form")
        fields.append((name[1], value.decode("utf-8")))
    return fields


def _tree(fields: list[tuple[str, str]]) -> dict:
    """products[0][name]=x as PHP reads it: nested arrays, here dictionaries."""
    tree: dict = {}
    for name, value in fields:
        base, _, rest = name.partition("[")
        keys = [base, *re.findall(r"\[([^\[\]]*)\]", "[" + rest)] if rest else [base]
        if len(keys) > _FORM_DEPTH:
            raise ValueError("a form too deep")
        here = tree
        for key in keys[:-1]:
            here = here.setdefault(key or str(len(here)), {})
            if not isinstance(here, dict):
                raise ValueError("a broken form")
        here[keys[-1] or str(len(here))] = value
    return tree


def _php_sorted(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    if value and all(key.isascii() and key.isdigit() for key in value):
        ordered = sorted(value, key=int)
        if ordered == [str(number) for number in range(len(ordered))]:
            return [_php_sorted(value[key]) for key in ordered]
    else:
        ordered = sorted(value)
    return {key: _php_sorted(value[key]) for key in ordered}


def prodamus_signature(data: dict, secret: str) -> str:
    """The way of Prodamus' own library: the values as strings, the keys in order, JSON as PHP writes it, HMAC."""
    text = json.dumps(_php_sorted({key: value for key, value in data.items() if key != "signature"}),
                      ensure_ascii=False, separators=(",", ":"))
    for char, written in (("/", "\\/"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(char, written)
    return _hmac(secret, text.encode("utf-8"))


def read_prodamus(headers: Mapping[str, str], raw: bytes, secret: str, now: float) -> Notice | None:
    """They sign the fields and not the bytes, so the form has to be read first. There is no signed time."""
    given = headers.get("Sign", "").strip().lower()
    if not given:
        raise Refused
    try:
        data = _tree(_form(headers.get("Content-Type", ""), raw))
        expected = prodamus_signature(data, secret)
    except (ValueError, RecursionError):
        raise Refused from None
    if not _same(expected, given):
        raise Refused
    if data.get("payment_status") != "success":
        return None
    return _notice(data.get("order_num"), data.get("order_id"), _amount(data.get("sum")), data.get("currency"))


READERS: dict[str, Callable[[Mapping[str, str], bytes, str, float], Notice | Refund | None]] = {
    "stripe": read_stripe, "prodamus": read_prodamus, "generic": read_generic}


# ------------------------------------------------------------------------------------------------ a paid order
def payment_hash(provider: str, payment_id: str) -> str:
    return hashlib.sha256(f"dmtrigger-payment:{provider}:{payment_id}".encode("utf-8", "replace")).hexdigest()


def _intent_hash(intent: str) -> str:
    return payment_hash("stripe-intent", intent)            # only for comparing, so the number itself is not kept


def give_back(c, refund: Refund, *, now: float) -> str:
    """The payment no longer counts for a condition. The tag stays: whether to take it back is up to the owner."""
    row = c.execute("SELECT id, order_id, status FROM payments WHERE intent_hash=? AND status<>'refunded'",
                    (_intent_hash(refund.intent),)).fetchone()
    if row is None:
        return "ignored"
    c.execute("UPDATE payments SET status='refunded' WHERE id=?", (row["id"],))
    if row["status"] == "paid":                             # whoever paid twice and got one payment back has still paid
        order = row["order_id"] or row["id"]
        c.execute("UPDATE payments SET status='paid' WHERE id=(SELECT id FROM payments WHERE (id=? OR order_id=?) "
                  "AND status='again' ORDER BY rowid LIMIT 1)", (order, order))
    alerts.emit(c, "payment_review", now=now, cooldown=0)
    return "refunded"


def settle(c, provider: str, notice: Notice, *, now: float) -> str:
    """Write the payment down and give the tag; what became of it. Runs in the caller's transaction."""
    known_as = payment_hash(provider, notice.payment_id)
    if c.execute("SELECT 1 FROM payments WHERE payment_hash=?", (known_as,)).fetchone():
        return "repeated"                                   # first: an order nobody paid is removed before its receipts
    order = c.execute("SELECT * FROM payments WHERE id=? AND order_id IS NULL", (notice.order,)).fetchone()
    if order is None:
        return "unknown"
    expected = provider == order["provider"]                # the key of one service must not open what another sells
    again = c.execute("SELECT 1 FROM payments WHERE status='paid' AND (id=? OR order_id=?)",
                      (order["id"], order["id"])).fetchone() is not None
    if order["status"] != "waiting" or not expected:        # what is known about the order and its payment stays
        key = secrets.token_urlsafe(16)
        c.execute("INSERT INTO payments (id, order_id, product_id, provider, contact_id, flow_id, node_id, button_id, "
                  "created_at) SELECT ?, id, product_id, provider, contact_id, flow_id, node_id, button_id, created_at "
                  "FROM payments WHERE id=?", (key, order["id"]))
        order = {**dict(order), "id": key}
    product = c.execute("SELECT * FROM payment_products WHERE id=?", (order["product_id"],)).fetchone()
    contact_id = order["contact_id"]
    # the tag is what the person paid for: without it, or without the person, the owner has to help
    can_get = product is not None and c.execute(
        "SELECT 1 FROM contacts, tags WHERE igsid=? AND deleted_at IS NULL AND key=?",
        (contact_id, product["tag"])).fetchone() is not None
    counted = provider != "generic" or notice.amount is not None    # a product of an older version may have no price
    right = expected and can_get and counted and (product["amount"] is None or (
        notice.amount == Decimal(product["amount"]) and notice.currency == product["currency"]))
    amount = notice.amount
    if amount is not None:                                  # a JSON number loses its zeros: 19.9 is 19.90
        cents = _decimals(notice.currency) if notice.currency else 0
        amount = f"{amount:.{max(cents, -amount.as_tuple().exponent)}f}"
    status = "review" if not right else "again" if again else "paid"
    c.execute("UPDATE payments SET status=?, provider=?, amount=?, currency=?, payment_id=?, payment_hash=?, paid_at=?, "
              "intent_hash=? WHERE id=?",
              (status, provider, amount, notice.currency or None, notice.payment_id, known_as, now,
               _intent_hash(notice.intent) if notice.intent else None, order["id"]))
    if not right:
        alerts.emit(c, "payment_review", now=now, cooldown=0)
        return status
    if again:                                               # the tag and the flow have had their turn
        return status
    analytics.record(c, analytics.PAYMENT_PAID, at=now, contact_id=contact_id, flow_id=order["flow_id"],
                     node_id=order["node_id"], button_id=order["button_id"], event_key=f"payment:{order['id']}",
                     meta={"product": product["id"], "provider": provider, "amount": amount,
                           "currency": notice.currency or None})
    if set_tag(c, contact_id, product["tag"], present=True, now=now):
        from .flow_dispatch import attribute_changed

        attribute_changed(c, contact_id, "tag_added", product["tag"], now=now)
    return status


def sort_out(db: Store, key: str) -> dict[str, str]:
    """The owner has looked at a payment. It gives no tag, and it is not a paid one for a condition."""
    with db.tx() as c:
        if not c.execute("UPDATE payments SET status='sorted' WHERE payment_hash=? AND status IN ('review', 'sorted')",
                         (key,)).rowcount:
            raise PaymentError("not_found", "there is no such payment to look at", status=404)
    return {"id": key, "status": "sorted"}


class Payments:
    """The public side, POST <public_url>/pay/<provider>, and what the panel has to know about it."""

    def __init__(self, store: Store, provider_secrets: Mapping[str, str], public_url: str, wake: Callable[[], None]):
        self.store = store
        self._secrets = {name: provider_secrets[name] for name in ORDER_FIELDS if provider_secrets.get(name)}
        self._public_url = public_url
        self._prefix = urlsplit(public_url).path
        self._wake = wake
        self._lock = threading.Lock()
        self._refused: dict[str, float] = {}        # in memory: a stranger must not make us write to the database

    def __repr__(self) -> str:
        return "Payments(<redacted>)"

    def provider(self, path: str) -> str | None:
        """Whose address this is, whether or not the proxy strips the prefix of public_url.

        "" when nobody may post there, None for every other path. The prefix may itself begin with /pay: below it only
        <prefix>/pay/ is ours, the rest is the webhook and the login (the same as in Links.token).
        """
        inside = bool(self._prefix) and (path == self._prefix or path.startswith(self._prefix + "/"))
        rest = path[len(self._prefix):] if inside else path
        if rest.startswith("/pay/"):
            name = rest[5:]
        elif inside and self._prefix == "/pay" and rest[1:] in ORDER_FIELDS:
            name = rest[1:]                          # the prefix was stripped and this /pay is the one of the address
        else:
            return None
        return name if name in self._secrets else ""

    def receive(self, provider: str, headers: Mapping[str, str], raw: bytes) -> int:
        """The status of the answer. Services repeat everything that did not get a 200."""
        now = self.store.clock()
        try:
            notice = READERS[provider](headers, raw, self._secrets[provider], now)
        except Refused:
            with self._lock:
                self._refused[provider] = now
            log.warning("a payment notification of %s with a bad signature or time was rejected", provider)
            return 401
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            log.warning("a payment notification of %s could not be read: %s", provider, type(exc).__name__)
            return 400
        try:
            with self.store.tx(wait=WAIT_S) as c:
                outcome = ("ignored" if notice is None else "test" if notice.test
                           else give_back(c, notice, now=now) if isinstance(notice, Refund)
                           else settle(c, provider, notice, now=now))
                row = c.execute("SELECT value FROM account_state WHERE key=?", (SEEN_KEY,)).fetchone()
                seen = json.loads(row[0]) if row else {}
                seen[provider] = now
                if outcome == "unknown":
                    seen["unknown"] = seen.get("unknown", 0) + 1
                if outcome == "test":
                    seen["tests"] = {**seen.get("tests", {}), provider: now}
                Store.set_state(c, SEEN_KEY, seen)
        except sqlite3.OperationalError as exc:
            log.warning("a payment notification could not be stored: %s", type(exc).__name__)
            return 503
        except Exception as exc:
            log.error("a payment notification failed: %s", type(exc).__name__)
            return 503
        log.info("a payment notification of %s: %s", provider, outcome)
        if outcome in ("paid", "review", "refunded"):                   # there may be a flow or an alert to send
            self._wake()
        return 200

    def view(self) -> dict[str, Any]:
        seen = self.store.get_state(SEEN_KEY, {})
        changed = self.store.q1("SELECT MAX(at) FROM events WHERE type='account_changed'")[0] or 0
        with self._lock:                                    # what came before belongs to the previous account
            refused = {name: at for name, at in self._refused.items() if at > changed}
        counts = dict(map(tuple, self.store.q("SELECT status, COUNT(*) FROM payments GROUP BY status")))
        return {
            "providers": [{
                "id": name,
                "address": f"{self._public_url}/pay/{name}" if self._public_url else None,
                "has_secret": name in self._secrets,
                "secret_file": f"payment_{name}",
                "received_at": seen.get(name),
                "refused_at": refused.get(name),
                "tested_at": seen.get("tests", {}).get(name),
            } for name in ORDER_FIELDS],
            "unknown_orders": seen.get("unknown", 0),
            "counts": {status: counts.get(status, 0) for status in _STATUSES},
        }

    def recent(self) -> list[dict[str, Any]]:
        """The payments to look at and then the last others, with the people behind them: not for a key that only looks.

        The id is the hash of the payment number. Whoever knows the order number could pay less for it.
        """
        sql = ("SELECT p.payment_hash AS id, p.product_id, d.title, p.provider, p.status, p.amount, p.currency, "
               "p.payment_id, p.contact_id, c.username, c.first_name, p.created_at, p.paid_at FROM payments p "
               "LEFT JOIN payment_products d ON d.id=p.product_id LEFT JOIN contacts c ON c.igsid=p.contact_id "
               "WHERE p.status{} ORDER BY p.paid_at DESC, p.rowid DESC LIMIT ?")
        return [dict(row) for row in (*self.store.q(sql.format("='review'"), (REVIEWS,)),
                                      *self.store.q(sql.format(" NOT IN ('waiting', 'review')"), (RECENT,)))]
