"""Orders and the signed notifications of payment services: Stripe, Prodamus and the generic form."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import logging
import re
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

import pytest
from channel_env import channel_env
from conftest import USER, graph_spec, publish, run_row, say, sent
from test_connection import form, make, signed  # noqa: F401

from dmtrigger import alerts, payments
from dmtrigger.api import make_server as make_api
from dmtrigger.api_events import event_routes, events_stream_route
from dmtrigger.api_payments import payment_routes
from dmtrigger.api_tokens import SCOPES, create_token
from dmtrigger.config import load_secrets
from dmtrigger.contact_attributes import delete_tag, save_tag
from dmtrigger.contacts import delete_contact, set_consent
from dmtrigger.erasure import erase_account, erase_contact, forget_older
from dmtrigger.payments import PaymentError, Payments, order_link
from dmtrigger.webhook import MAX_PAYMENT, make_server

BASE = "https://bot.example.com/hooks/ig"
SECRETS = {"stripe": "whsec_top", "prodamus": "prodamus-key", "generic": "own-key"}
DAY = 86400


def product(**change):
    return {"id": "course", "title": "Course", "provider": "stripe", "link": "https://buy.stripe.com/test_1?locale=ru",
            "tag": "paid", "amount": "19.90", "currency": "USD", **change}


def text(words):
    return {"type": "message", "blocks": [{"type": "text", "text": words}], "next": "end"}


@pytest.fixture
def shop(env):
    """A person who wrote, a product and a flow that starts from its tag."""
    env.store.clock = env.clock
    save_tag(env.store, "paid", "Paid", create=True)
    payments.save_product(env.store, product(), create=True, now=env.clock())
    publish(env, graph_spec({"first": text("Hello")}))
    thanks = graph_spec({"first": text("Thank you")}, flow_id="thanks")
    publish(env, {**thanks, "triggers": [{"id": "t", "type": "tag_added", "match": {"tag": "paid"}}]})
    say(env, "go", "m1")
    env.pay = Payments(env.store, SECRETS, BASE, lambda: None)
    return env


def order(e, by="stripe", *, node="first", product_id="course", user=USER):
    with e.store.tx() as c:
        c.execute("UPDATE payment_products SET provider=? WHERE id=?", (by, product_id))
        return payments.open_order(c, product_id, contact_id=user, run_id=run_row(e)["id"], flow_id="flow",
                                   node_id=node, button_id="b1", now=e.clock())[-22:]


def row(e):
    return e.store.q1("SELECT * FROM payments ORDER BY rowid DESC LIMIT 1")


def tags(e, user=USER):
    return [r["tag_key"] for r in e.store.q("SELECT tag_key FROM contact_tags WHERE contact_id=?", (user,))]


def events(e, kind="payment_paid"):
    return e.store.q("SELECT * FROM events WHERE type=?", (kind,))


def alert_codes(e):
    return [json.loads(r["meta"])["code"] for r in events(e, "owner_alert")]


def hexmac(key, data):
    return hmac.new(key.encode(), data, hashlib.sha256).hexdigest()


# ---- what the services send, built from their documentation and not with the code under test
def stripe(e, order_id, *, at=None, key=SECRETS["stripe"], kind="checkout.session.completed", live=True, **session):
    raw = json.dumps({"id": "evt_1", "type": kind, "livemode": live, "data": {"object": {
        "id": "cs_test_1", "client_reference_id": order_id, "amount_total": 1990, "currency": "usd",
        "payment_status": "paid", "livemode": live, **session}}}, indent=2).encode()
    stamp = int(e.clock() if at is None else at)
    return {"Stripe-Signature": f"t={stamp},v1={hexmac(key, f'{stamp}.'.encode() + raw)},v0={'0' * 64}"}, raw


def generic(e, order_id, *, at=None, key=SECRETS["generic"], **body):
    raw = json.dumps({"order": order_id, "status": "paid", "amount": "19.90", "currency": "usd", "id": "p-1", **body}).encode()
    stamp = str(int(e.clock() if at is None else at))
    return {"X-Timestamp": stamp, "X-Signature": "sha256=" + hexmac(key, f"{stamp}.".encode() + raw)}, raw


SOLD = {"date": "2026-12-22T00:00:00+03:00", "order_id": "10774", "order_num": "", "domain": "shop.payform.ru",
        "sum": "19.90", "currency": "usd", "customer_phone": "+79999999999", "customer_extra": "Привет \"мир\"\n",
        "payment_status": "success", "payment_status_description": "Успешная оплата", "attempt": "1",
        "products": [{"name": "Доступ к/курсу", "price": "19.90", "quantity": "1", "sum": "19.90"},
                     {"name": "Second", "price": "0.00", "quantity": "1", "sum": "0.00"}]}


def flat(value, name=""):
    if isinstance(value, (dict, list)):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        return [pair for key, item in items for pair in flat(item, f"{name}[{key}]" if name else str(key))]
    return [(name, value)]


def prodamus(e, order_id, /, *, key=SECRETS["prodamus"], multipart=False, **fields):
    data = {**SOLD, "order_num": order_id, **fields}

    def ordered(value):
        if isinstance(value, dict):
            return {k: ordered(value[k]) for k in sorted(value)}
        return [ordered(item) for item in value] if isinstance(value, list) else value
    text = json.dumps(ordered(data), ensure_ascii=False, separators=(",", ":")).replace("/", "\\/")
    headers = {"Sign": hexmac(key, text.encode())}
    if not multipart:
        return {**headers, "Content-Type": "application/x-www-form-urlencoded"}, urlencode(flat(data)).encode()
    raw = "".join(f'--xYz\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n' for name, value in flat(data))
    return {**headers, "Content-Type": "multipart/form-data; boundary=xYz"}, (raw + "--xYz--\r\n").encode()


SERVICES = {"stripe": stripe, "prodamus": prodamus, "generic": generic}
every_service = pytest.mark.parametrize("name", SERVICES)


@contextmanager
def served(e, service=None, **kw):
    srv = make_server("127.0.0.1", 0, app_secret="s3cret", verify_token="vt", ingest=e.engine.ingest, wake=lambda: None,
                      payments=service or e.pay, **kw)
    srv.daemon_threads = False
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def post(path, headers, raw, method="POST"):
        con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
        try:
            con.request(method, path, raw, headers)
            return con.getresponse().status
        finally:
            con.close()
    post.port = srv.server_port
    try:
        yield post
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------------------------------------ the whole way
@pytest.mark.parametrize("prefix", ["", "/hooks/ig"])
@every_service
def test_a_paid_order_gives_the_tag_and_starts_the_flow(shop, name, prefix):
    paid = order(shop, name)
    with served(shop) as post:
        assert post(f"{prefix}/pay/{name}", *SERVICES[name](shop, paid)) == 200
    found = row(shop)
    assert (found["status"], found["amount"], found["currency"], found["provider"]) == ("paid", "19.90", "USD", name)
    assert found["payment_id"] == {"stripe": "cs_test_1", "prodamus": "10774", "generic": "p-1"}[name]
    assert tags(shop) == ["paid"] and not alert_codes(shop)
    (event,) = events(shop)
    assert (event["contact_id"], event["flow_id"], event["node_id"], event["button_id"]) == (USER, "flow", "first", "b1")
    assert json.loads(event["meta"]) == {"product": "course", "provider": name, "amount": "19.90", "currency": "USD"}
    shop.drain()
    assert [m["text"] for m in sent(shop)] == ["Hello", "Thank you"]


def test_prodamus_as_a_multipart_form(shop):
    assert shop.pay.receive("prodamus", *prodamus(shop, order(shop, "prodamus"), multipart=True)) == 200
    assert row(shop)["status"] == "paid"


def test_prodamus_with_more_than_ten_products_and_odd_characters(shop):
    goods = [{"name": f"n{number}\u2028/\t<>"} for number in range(12)]
    headers, raw = prodamus(shop, order(shop), products=goods)
    data = payments._tree(payments._form(headers["Content-Type"], raw))
    assert payments._php_sorted(data)["products"] == goods
    # PHP writes this line separator as an escape unless told otherwise
    signed = json.dumps({"a": [{"b": "\\u2028"}]}, separators=(",", ":")).replace("\\\\", "\\").encode()
    assert payments.prodamus_signature({"a": {"0": {"b": "\u2028"}}, "signature": "x"}, "k") == hexmac("k", signed)


def test_the_order_goes_into_the_link_the_way_the_service_wants_it():
    assert order_link("https://buy.stripe.com/a?locale=ru#x", "stripe", "N") == \
        "https://buy.stripe.com/a?locale=ru&client_reference_id=N#x"
    assert order_link("https://shop.payform.ru/?order_id=5&products[0][name]=%D0%90&do=pay", "prodamus", "N") == \
        "https://shop.payform.ru/?products[0][name]=%D0%90&do=pay&order_id=N"
    assert order_link("https://example.com/pay", "generic", "N") == "https://example.com/pay?order=N"


def test_the_same_button_keeps_its_order(shop):
    first = order(shop)
    assert order(shop) == first and len(first) == 22
    assert order(shop, node="other") != first
    with shop.store.tx() as c:
        assert payments.open_order(c, "gone", contact_id=USER, run_id=1, flow_id="flow", node_id="x", button_id="b",
                                   now=0) is None


# ------------------------------------------------------------------------------------------------ what is refused
@every_service
def test_a_wrong_signature_or_a_changed_body_is_refused(shop, name, caplog):
    paid = order(shop)
    headers, raw = SERVICES[name](shop, paid)
    other = b"29.90" if b"19.90" in raw else b"2990"
    wrong = [SERVICES[name](shop, paid, key="another"), SERVICES[name](shop, paid, key=SECRETS[name] + "demo"),
             (headers, raw.replace(b"19.90" if other == b"29.90" else b"1990", other)), (headers, raw + b" "),
             ({k: v for k, v in headers.items() if k == "Content-Type"}, raw), (headers, b""),
             ({k: "\xff,=" for k in headers}, raw)]
    with served(shop) as post:
        assert [post(f"/pay/{name}", *request) for request in wrong] == [401] * len(wrong)
    assert row(shop)["status"] == "waiting" and not tags(shop) and not events(shop)
    view = {p["id"]: p for p in shop.pay.view()["providers"]}
    assert view[name]["refused_at"] == shop.clock() and view[name]["received_at"] is None
    assert SECRETS[name] not in caplog.text and paid not in caplog.text and USER not in caplog.text


@pytest.mark.parametrize("name", ["stripe", "generic"])
def test_an_old_or_future_time_is_refused(shop, name):
    paid, send = order(shop, name), SERVICES[name]
    for shift in (-301, 301):
        assert shop.pay.receive(name, *send(shop, paid, at=shop.clock() + shift)) == 401
    headers, raw = send(shop, paid)
    fresh = {k: v.replace(str(int(shop.clock())), str(int(shop.clock()) + 1)) for k, v in headers.items()}
    assert shop.pay.receive(name, fresh, raw) == 401                # the time is part of what is signed
    assert row(shop)["status"] == "waiting"
    assert shop.pay.receive(name, *send(shop, paid, at=shop.clock() - 299)) == 200


def test_the_example_of_the_documentation():
    doc = (Path(__file__).parents[1] / "docs" / "payments.md").read_text(encoding="utf-8")
    headers = dict(re.findall(r"^(X-\w+): (.+)$", doc, re.MULTILINE))
    body = re.search(r'^\{"order".+$', doc, re.MULTILINE)[0].encode()
    notice = payments.read_generic(headers, body, "test-secret", 1_800_000_000)
    assert (notice.order, notice.payment_id, str(notice.amount)) == ("0123456789abcdefghijkl", "order-17", "19.90")


def test_stripe_signs_twice_while_its_secret_is_replaced(shop):
    headers, raw = stripe(shop, order(shop))
    stamp, new, _ = headers["Stripe-Signature"].split(",")
    assert shop.pay.receive("stripe", {"Stripe-Signature": f"{stamp},v1={'0' * 64}, {new}"}, raw) == 200
    assert row(shop)["status"] == "paid"


def test_only_v1_of_stripe_counts(shop):
    headers, raw = stripe(shop, order(shop))
    assert shop.pay.receive("stripe", {"Stripe-Signature": headers["Stripe-Signature"].replace("v1=", "v2=")}, raw) == 401


def test_without_a_secret_there_is_no_such_address(shop):
    service = Payments(shop.store, {"stripe": "", "generic": "k"}, BASE, lambda: None)
    with served(shop, service) as post:
        assert post("/pay/stripe", stripe(shop, order(shop), key="")[0], b"") == 404
        assert post("/pay/prodamus", {}, b"") == post("/pay/", {}, b"") == post("/pay/other", {}, b"") == 404
        assert post("/pay/generic", {}, b"x" * 10) == 401
        assert post("/pay/generic", {"Content-Length": str(MAX_PAYMENT + 1)}, b"") == 413
        assert post("/pay/generic", {}, None, "GET") == 403
        assert post("/webhook", {}, b"{}") == 401                   # the messenger's own address is as before
    assert row(shop)["status"] == "waiting"


@pytest.mark.parametrize("path", ["/pay/generic", "/webhook"])
@pytest.mark.parametrize("answer,headers", [
    (411, []), (400, [("Transfer-Encoding", "chunked")]), (400, [("Transfer-Encoding", "chunked"), ("Content-Length", "2")]),
    (400, [("Content-Length", "2"), ("Content-Length", "2")]), (400, [("Content-Length", "2"), ("Content-Length", "3")]),
    (400, [("Content-Length", "-2")]), (400, [("Content-Length", "+2")]), (400, [("Content-Length", "")]),
    (413, [("Content-Length", "9" * 30)]), (413, [("Content-Length", "9" * 5000)]), (401, [("Content-Length", "2")])])
def test_the_length_of_a_body_has_to_be_clear(shop, path, answer, headers):
    with served(shop) as post:
        def send():
            con = http.client.HTTPConnection("127.0.0.1", post.port, timeout=10)
            try:
                con.putrequest("POST", path)
                for name, value in headers:
                    con.putheader(name, value)
                con.endheaders(b"{}" if answer == 401 else None)
                return con.getresponse().status
            finally:
                con.close()
        assert send() == answer
    assert not shop.store.q("SELECT 1 FROM inbox WHERE processed_at IS NULL")


@pytest.mark.parametrize("body", [b"[]", b"{", b'{"status": "paid"}', b'{"status":"paid","id":true}', b"\xff",
                                  b"[" * 5000, b'{"status":"paid","id":' + b"1" * 5000 + b"}"])
def test_a_signed_body_that_makes_no_sense(shop, body):
    stamp = str(int(shop.clock()))
    headers = {"X-Timestamp": stamp, "X-Signature": "sha256=" + hexmac("own-key", stamp.encode() + b"." + body)}
    assert shop.pay.receive("generic", headers, body) == 400


@pytest.mark.parametrize("raw", [
    b"&".join(b"a%d=1" % n for n in range(501)), b"a=1&a[b]=2", b"a" + b"[x]" * 9 + b"=1", b"a=%ff", b"\xff=1"])
def test_a_form_that_is_no_notification(shop, raw):
    headers = {"Sign": "0" * 64, "Content-Type": "application/x-www-form-urlencoded"}
    assert shop.pay.receive("prodamus", headers, raw) == 401
    for kind in ("multipart/form-data", "multipart/form-data; boundary=x", "application/json", ""):
        assert shop.pay.receive("prodamus", {**headers, "Content-Type": kind}, raw) == 401


@pytest.mark.parametrize("prefix", ["/pay", "/pay/ig"])
@pytest.mark.parametrize("strips", [False, True])
def test_a_prefix_that_is_called_pay(make, tmp_path, prefix, strips):
    """The webhooks of the messengers live below the prefix too, whether or not the proxy strips it."""
    here, seen = f"https://x.example{prefix}", "" if strips else prefix
    env = make(public_url=here)
    service = Payments(env.store, {"stripe": SECRETS["stripe"], "generic": SECRETS["generic"]}, here, lambda: None)
    body = b'{"object": "instagram", "entry": []}'
    with served(env, service, connection=env.c) as post:
        assert post(seen + "/pay/stripe", *stripe(env, "A" * 22)) == 200
        assert post(seen + "/pay/generic", *generic(env, "A" * 22)) == 200
        assert post(seen + "/pay/stripe", *stripe(env, "A" * 22, key="wrong")) == 401
        assert post(seen + "/pay/prodamus", {}, b"") == 404
        for path in ("/webhook", "/", "") if seen else ("/webhook", "/"):
            assert post(seen + path, {"X-Hub-Signature-256": "sha256=" + hexmac("s3cret", body)}, body) == 200
            assert post(seen + path, {}, body) == 401
        for path in ("/meta/deauthorize", "/meta/data-deletion"):
            assert post(seen + path, {}, form(signed("777"))) == 200
    assert service.view()["unknown_orders"] == 2
    bot = channel_env(tmp_path, "telegram", account_id="123456", token="123456:AA", app_secret="", public_url=here)
    with served(bot, Payments(bot.store, SECRETS, here, lambda: None), channel=bot.channel) as post:
        assert post(seen + "/webhook", {"X-Telegram-Bot-Api-Secret-Token": bot.channel.verify_token}, b'{"update_id": 1}') == 200
        assert post(seen + "/webhook", {}, b'{"update_id": 1}') == 401
        assert post(seen + "/pay/prodamus", {}, b"") == 401
    bot.store.close()


# ------------------------------------------------------------------------------------------------ orders
@every_service
def test_a_repeated_notification_changes_nothing(shop, name):
    paid = order(shop, name)
    assert shop.pay.receive(name, *SERVICES[name](shop, paid)) == 200
    before = dict(row(shop))
    with shop.store.tx() as c:
        c.execute("DELETE FROM contact_tags")
    shop.clock.advance(60)
    assert shop.pay.receive(name, *SERVICES[name](shop, paid)) == 200
    assert dict(row(shop)) == before and not tags(shop) and len(events(shop)) == 1


def test_two_notifications_at_the_same_moment(shop):
    paid = order(shop)
    requests = [stripe(shop, paid), stripe(shop, paid, kind="checkout.session.async_payment_succeeded")] * 3
    start, answers = threading.Barrier(len(requests)), []
    with served(shop) as post:
        def send(request):
            start.wait()
            answers.append(post("/pay/stripe", *request))
        threads = [threading.Thread(target=send, args=(request,)) for request in requests]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert answers == [200] * len(requests)
    shop.drain()
    assert len(events(shop)) == 1 and [m["text"] for m in sent(shop)] == ["Hello", "Thank you"]


@every_service
def test_an_unknown_order_is_counted_without_personal_data(shop, name, caplog):
    caplog.set_level(logging.INFO)
    order(shop)
    for stranger in ("A" * 22, "someone@example.com", ""):
        assert shop.pay.receive(name, *SERVICES[name](shop, stranger)) == 200
    assert shop.pay.view()["unknown_orders"] == 3 and row(shop)["status"] == "waiting"
    assert "unknown" in caplog.text and "example.com" not in caplog.text and "9999" not in caplog.text


@pytest.mark.parametrize("name,change", [
    ("stripe", {"amount_total": 1989}), ("stripe", {"currency": "eur"}), ("stripe", {"amount_total": None}),
    ("prodamus", {"sum": "1.00"}), ("prodamus", {"currency": "rub"}),
    ("generic", {"amount": "19.9000"}), ("generic", {"amount": 199}), ("generic", {"currency": None})])
def test_a_wrong_amount_or_currency_goes_to_the_owner(shop, name, change):
    assert shop.pay.receive(name, *SERVICES[name](shop, order(shop, name), **change)) == 200
    assert row(shop)["status"] == "review" and not tags(shop) and not events(shop)
    assert alert_codes(shop) == ["payment_review"]
    assert shop.pay.receive(name, *SERVICES[name](shop, row(shop)["id"], **change)) == 200
    assert alert_codes(shop) == ["payment_review"]                  # the repetition is not another payment
    with shop.store.tx() as c:
        alerts.queue_notifications(c, now=shop.clock())
    (job,) = shop.store.q("SELECT params FROM jobs WHERE kind='owner_alert'")
    assert json.loads(job["params"])["code"] == "payment_review"


def test_the_right_payment_after_a_wrong_one(shop):
    paid = order(shop, "generic")
    shop.pay.receive("generic", *generic(shop, paid, amount=5))
    shop.pay.receive("generic", *generic(shop, paid, id="p-2", amount=19.9))
    assert (row(shop)["status"], row(shop)["payment_id"], tags(shop)) == ("paid", "p-2", ["paid"])
    assert row(shop)["amount"] == "19.90"
    assert [r["status"] for r in shop.store.q("SELECT status FROM payments ORDER BY rowid")] == ["review", "paid"]
    shop.pay.receive("generic", *generic(shop, paid, id="p-3"))
    assert row(shop)["status"] == "again" and len(events(shop)) == 1


@every_service
def test_one_more_payment_for_a_paid_order_is_written_down(shop, name):
    paid, number = order(shop, name), {"stripe": "id", "prodamus": "order_id", "generic": "id"}[name]
    shop.pay.receive(name, *SERVICES[name](shop, paid))
    shop.drain()
    first = dict(shop.store.q1("SELECT * FROM payments"))
    with shop.store.tx() as c:
        c.execute("DELETE FROM contact_tags")
    for _ in range(2):                                              # the same number twice is one payment
        shop.clock.advance(60)
        assert shop.pay.receive(name, *SERVICES[name](shop, paid, **{number: "second"})) == 200
    before, more = map(dict, shop.store.q("SELECT * FROM payments ORDER BY rowid"))
    assert before == first
    assert (more["status"], more["order_id"], more["payment_id"], more["amount"]) == ("again", paid, "second", "19.90")
    shop.drain()
    assert not tags(shop) and not alert_codes(shop) and len(events(shop)) == 1 and len(sent(shop)) == 2
    assert [p["status"] for p in shop.pay.recent()] == ["again", "paid"]
    assert shop.pay.view()["counts"] == {"waiting": 0, "paid": 1, "review": 0, "again": 1, "sorted": 0}
    erase_contact(shop.store, USER, now=shop.clock())
    assert row(shop) is None


@pytest.mark.parametrize("problem", ["amount", "price", "product", "tag", "contact"])
def test_one_more_payment_with_a_problem_reaches_the_owner(shop, problem):
    paid = order(shop)
    shop.pay.receive("stripe", *stripe(shop, paid))
    shop.drain()
    first, messages = dict(row(shop)), len(sent(shop))
    if problem == "price":
        payments.save_product(shop.store, product(amount="29.90"), create=False, now=1)
    elif problem == "product":
        payments.delete_product(shop.store, "course")
    elif problem == "tag":
        delete_tag(shop.store, "paid")
    elif problem == "contact":
        delete_contact(shop.store, USER, now=shop.clock())
    for _ in range(2):
        more = stripe(shop, paid, id="cs_2", amount_total=1 if problem == "amount" else 1990)
        assert shop.pay.receive("stripe", *more) == 200
    before, second = map(dict, shop.store.q("SELECT * FROM payments ORDER BY rowid"))
    assert before == first and first["status"] == "paid"
    assert (second["status"], second["payment_id"], second["order_id"]) == ("review", "cs_2", paid)
    assert alert_codes(shop) == ["payment_review"]
    shop.drain()
    assert len(events(shop)) == 1 and len(sent(shop)) == messages


def test_a_repetition_after_the_order_was_removed_is_no_unknown_order(shop):
    paid = order(shop)
    shop.pay.receive("generic", *generic(shop, paid))               # another service: the order itself goes on waiting
    shop.clock.advance(payments.KEEP + 1)
    shop.engine.housekeeping()
    (receipt,) = map(dict, shop.store.q("SELECT * FROM payments"))
    assert receipt["order_id"] == paid
    assert shop.pay.receive("generic", *generic(shop, paid)) == 200
    assert shop.pay.view()["unknown_orders"] == 0 and dict(row(shop)) == receipt and len(alert_codes(shop)) == 1
    assert shop.pay.receive("generic", *generic(shop, paid, id="p-2")) == 200
    assert shop.pay.view()["unknown_orders"] == 1


def test_two_payments_that_need_a_look_and_their_repetitions(shop):
    paid = order(shop, "generic")
    for _ in range(3):
        for number, amount in (("p-1", 5), ("p-2", 6)):
            assert shop.pay.receive("generic", *generic(shop, paid, id=number, amount=amount)) == 200
    assert [(r["status"], r["payment_id"], r["amount"]) for r in shop.store.q("SELECT * FROM payments ORDER BY rowid")] \
        == [("review", "p-1", "5.00"), ("review", "p-2", "6.00")]
    assert len(alert_codes(shop)) == 2 and not tags(shop) and not events(shop)


@pytest.mark.parametrize("change", [{}, {"amount": 5}])
def test_the_button_opens_a_fresh_order_after_a_payment(shop, change):
    first = order(shop, "generic")
    shop.pay.receive("generic", *generic(shop, first, **change))
    second = order(shop, "generic")
    assert second != first and order(shop, "generic") == second
    shop.pay.receive("generic", *generic(shop, second, id="p-2"))
    assert row(shop)["id"] == second and row(shop)["status"] == "paid" and tags(shop) == ["paid"]


def test_another_service_cannot_pay_for_the_order(shop):
    paid = order(shop)
    before = dict(row(shop))
    for _ in range(2):
        assert shop.pay.receive("generic", *generic(shop, paid)) == 200
    first, other = map(dict, shop.store.q("SELECT * FROM payments ORDER BY rowid"))
    assert first == before and first["provider"] == "stripe"
    assert (other["status"], other["provider"], other["order_id"], other["payment_id"]) == ("review", "generic", paid, "p-1")
    assert alert_codes(shop) == ["payment_review"] and not tags(shop) and not events(shop)
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200
    assert shop.store.q1("SELECT status FROM payments WHERE id=?", (paid,))["status"] == "paid" and tags(shop) == ["paid"]
    assert shop.pay.receive("generic", *generic(shop, paid, id="p-2")) == 200
    assert (row(shop)["status"], row(shop)["provider"], len(alert_codes(shop))) == ("review", "generic", 2)


def test_the_product_moved_to_another_service_after_the_link_was_sent(shop):
    paid = order(shop)
    moved = order(shop, "generic")
    assert moved != paid                                            # the link that was sent still works
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200
    assert shop.store.q1("SELECT status FROM payments WHERE id=?", (paid,))["status"] == "paid" and tags(shop) == ["paid"]


def test_payments_that_need_a_look_come_first_until_they_are_sorted_out(shop):
    shop.pay.receive("stripe", *stripe(shop, order(shop, node="wrong"), id="cs_wrong", amount_total=1))
    with shop.store.tx() as c:
        for n in range(payments.RECENT + 5):
            order_id = payments.open_order(c, "course", contact_id=USER, run_id=n, flow_id="flow", node_id="n",
                                           button_id="b", now=shop.clock())[-22:]
            shop.clock.advance(1)
            payments.settle(c, "stripe", payments.Notice(order_id, f"cs_{n}", Decimal("19.90"), "USD"), now=shop.clock())
    first, *others = shop.pay.recent()
    assert (first["status"], first["payment_id"], len(others)) == ("review", "cs_wrong", payments.RECENT)
    assert others[0]["payment_id"] == f"cs_{payments.RECENT + 4}" and {p["status"] for p in others} == {"paid"}
    assert shop.pay.view()["counts"]["review"] == 1
    for _ in range(2):                                              # two people may press at the same time
        assert payments.sort_out(shop.store, first["id"]) == {"id": first["id"], "status": "sorted"}
    for wrong in (others[0]["id"], "x", ""):
        with pytest.raises(PaymentError) as error:
            payments.sort_out(shop.store, wrong)
        assert error.value.status == 404
    assert "cs_wrong" not in [p["payment_id"] for p in shop.pay.recent()] and shop.pay.view()["counts"]["review"] == 0
    count = len(alert_codes(shop))
    paid = shop.store.q1("SELECT id FROM payments WHERE status='sorted'")["id"]
    shop.pay.receive("stripe", *stripe(shop, paid, id="cs_wrong", amount_total=1))      # a late repetition
    assert len(alert_codes(shop)) == count and shop.pay.view()["counts"]["review"] == 0
    shop.pay.receive("stripe", *stripe(shop, paid, id="cs_right"))
    assert row(shop)["status"] == "paid"


def test_the_price_is_optional_and_yen_have_no_cents(shop):
    payments.save_product(shop.store, product(amount=None, currency=None), create=False, now=1)
    shop.pay.receive("stripe", *stripe(shop, order(shop), amount_total=500, currency="jpy"))
    assert (row(shop)["status"], row(shop)["amount"], row(shop)["currency"]) == ("paid", "500", "JPY")
    payments.save_product(shop.store, product(amount="500", currency="JPY"), create=False, now=1)
    shop.pay.receive("stripe", *stripe(shop, order(shop, node="b"), id="cs_2", amount_total=500, currency="jpy"))
    assert row(shop)["status"] == "paid"


@pytest.mark.parametrize("name", ["prodamus", "generic"])
def test_a_price_is_needed_where_the_buyer_or_a_script_names_the_sum(shop, name):
    for create, key in ((True, "new"), (False, "course")):
        with pytest.raises(PaymentError) as error:
            payments.save_product(shop.store, product(id=key, provider=name, amount=None, currency=None),
                                  create=create, now=1)
        assert (error.value.code, error.value.details[0]["path"]) == ("invalid_product", "amount")
    assert payments.list_products(shop.store) == [product()]
    assert payments.save_product(shop.store, product(provider=name), create=False, now=1)["provider"] == name


def test_a_generic_notice_without_a_sum_needs_a_look(shop):
    with shop.store.tx() as c:                              # a product of an older version: it still loads
        c.execute("UPDATE payment_products SET amount=NULL, currency=NULL, provider='generic'")
    assert payments.list_products(shop.store) == [product(provider="generic", amount=None, currency=None)]
    assert shop.pay.receive("generic", *generic(shop, order(shop, "generic"), amount=None, currency=None)) == 200
    assert row(shop)["status"] == "review" and not tags(shop) and not events(shop)
    assert alert_codes(shop) == ["payment_review"]


@pytest.mark.parametrize("name,change", [
    ("stripe", {"payment_status": "unpaid"}), ("stripe", {"payment_status": "no_payment_required"}),
    ("stripe", {"kind": "checkout.session.async_payment_failed"}), ("stripe", {"kind": "charge.refunded"}),
    ("prodamus", {"payment_status": "order_denied"}), ("prodamus", {"payment_status": "order_canceled"}),
    ("generic", {"status": "pending"}), ("generic", {"status": None})])
def test_an_order_that_is_not_paid_waits(shop, name, change):
    assert shop.pay.receive(name, *SERVICES[name](shop, order(shop, name), **change)) == 200
    assert row(shop)["status"] == "waiting" and not tags(shop) and not alert_codes(shop)
    assert shop.pay.receive(name, *SERVICES[name](shop, row(shop)["id"])) == 200
    assert row(shop)["status"] == "paid"


@pytest.mark.parametrize("change", [{"live": False}, {"live": None}, {"live": "true"}, {"livemode": False}])
def test_a_test_payment_of_stripe_is_shown_and_not_counted(shop, change):
    paid = order(shop)
    assert shop.pay.receive("stripe", *stripe(shop, paid, **change)) == 200
    assert shop.pay.receive("stripe", *stripe(shop, "A" * 22, **change)) == 200
    view = shop.pay.view()
    assert (view["providers"][0]["tested_at"], view["providers"][0]["received_at"]) == (shop.clock(),) * 2
    assert view["providers"][1]["tested_at"] is None and view["unknown_orders"] == 0
    assert row(shop)["status"] == "waiting" and not tags(shop) and not events(shop) and not alert_codes(shop)
    shop.clock.advance(60)
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200 and row(shop)["status"] == "paid"
    assert shop.pay.view()["providers"][0]["tested_at"] == shop.clock() - 60


def refund(e, intent="pi_1", *, kind="charge.refunded", live=True, **thing):
    raw = json.dumps({"id": "evt_2", "type": kind, "livemode": live, "data": {"object": {
        "id": "ch_1", "payment_intent": intent, "livemode": live, **thing}}}).encode()
    stamp = int(e.clock())
    return {"Stripe-Signature": f"t={stamp},v1={hexmac(SECRETS['stripe'], f'{stamp}.'.encode() + raw)}"}, raw


def bought(e):
    with e.store.tx() as c:
        return payments.paid(c, USER, ["course"])["course"]


@pytest.mark.parametrize("kind", ["charge.refunded", "charge.dispute.created"])
def test_a_refund_ends_the_payment_and_the_owner_hears_about_it(shop, kind):
    assert shop.pay.receive("stripe", *stripe(shop, order(shop), payment_intent="pi_1")) == 200
    assert bought(shop) and not alert_codes(shop)
    before = list(map(dict, shop.store.q("SELECT * FROM payments")))
    for harmless in (refund(shop, "pi_unknown", kind=kind), refund(shop, None, kind=kind), refund(shop, 5, kind=kind),
                     refund(shop, live=False, kind=kind), refund(shop, kind="charge.succeeded")):
        assert shop.pay.receive("stripe", *harmless) == 200
    headers, raw = refund(shop, kind=kind)
    assert shop.pay.receive("stripe", headers, raw + b" ") == 401
    assert list(map(dict, shop.store.q("SELECT * FROM payments"))) == before and bought(shop) and not alert_codes(shop)
    assert shop.pay.view()["unknown_orders"] == 0
    for _ in range(2):
        assert shop.pay.receive("stripe", *refund(shop, kind=kind)) == 200
    assert row(shop)["status"] == "refunded" and not bought(shop) and alert_codes(shop) == ["payment_review"]
    assert tags(shop) == ["paid"]                                   # taking the tag back is up to the owner
    assert [p["status"] for p in shop.pay.recent()] == ["refunded"]
    assert shop.pay.receive("stripe", *stripe(shop, row(shop)["id"], payment_intent="pi_1")) == 200     # a repetition
    assert not bought(shop)
    assert shop.pay.receive("stripe", *stripe(shop, row(shop)["id"], id="cs_2", payment_intent="pi_2")) == 200
    assert bought(shop)


def test_a_part_of_the_money_back_leaves_the_payment(shop):
    shop.pay.receive("stripe", *stripe(shop, order(shop), payment_intent="pi_1"))
    assert shop.pay.receive("stripe", *refund(shop, refunded=False, amount_refunded=100)) == 200
    assert bought(shop) and not alert_codes(shop)
    assert shop.pay.receive("stripe", *refund(shop, refunded=True)) == 200 and not bought(shop)


@pytest.mark.parametrize("back", ["pi_1", "pi_2"])
def test_one_of_two_payments_given_back_leaves_the_other(shop, back):
    paid = order(shop)
    shop.pay.receive("stripe", *stripe(shop, paid, payment_intent="pi_1"))
    shop.pay.receive("stripe", *stripe(shop, paid, id="cs_2", payment_intent="pi_2"))
    shop.pay.receive("stripe", *refund(shop, back))
    assert bought(shop) and alert_codes(shop) == ["payment_review"]
    shop.pay.receive("stripe", *refund(shop, "pi_2" if back == "pi_1" else "pi_1"))
    assert not bought(shop) and {r["status"] for r in shop.store.q("SELECT status FROM payments")} == {"refunded"}


def test_the_number_of_a_payment_at_stripe_is_kept_only_as_a_hash(shop):
    shop.pay.receive("stripe", *stripe(shop, order(shop), payment_intent="pi_secret"))
    assert "pi_secret" not in "".join(map(str, shop.store._con.iterdump()))


def test_a_product_or_a_tag_that_was_deleted_goes_to_the_owner(shop):
    first, second = order(shop, "generic"), order(shop, "generic", node="b")
    delete_tag(shop.store, "paid")
    assert shop.pay.receive("generic", *generic(shop, first)) == 200
    assert row(shop)["id"] == second and alert_codes(shop) == ["payment_review"] and not events(shop)
    assert shop.store.q1("SELECT status FROM payments WHERE id=?", (first,))["status"] == "review"
    assert payments.delete_product(shop.store, "course") and not payments.delete_product(shop.store, "course")
    assert shop.pay.receive("generic", *generic(shop, second, id="p-2")) == 200
    assert row(shop)["status"] == "review" and len(alert_codes(shop)) == 2


def test_a_busy_database_asks_the_service_to_repeat(shop, monkeypatch):
    monkeypatch.setattr(payments, "WAIT_S", 0.05)
    paid, answers = order(shop), []
    with shop.store.tx():
        thread = threading.Thread(target=lambda: answers.append(shop.pay.receive("stripe", *stripe(shop, paid))))
        thread.start()
        thread.join()
    assert answers == [503] and row(shop)["status"] == "waiting"
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200 and row(shop)["status"] == "paid"


# ------------------------------------------------------------------------------------------------ people
def test_an_erased_person_leaves_nothing_and_the_notification_changes_nothing(shop):
    paid = order(shop)
    erase_contact(shop.store, USER, now=shop.clock())
    assert row(shop) is None
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200
    assert row(shop) is None and not events(shop) and not tags(shop)
    assert shop.store.q1("SELECT 1 FROM contacts WHERE igsid=?", (USER,)) is None


def test_erasing_a_person_who_paid(shop):
    shop.pay.receive("stripe", *stripe(shop, order(shop)))
    erase_contact(shop.store, USER, now=shop.clock())
    (event,) = events(shop)
    assert row(shop) is None and (event["contact_id"], event["event_key"], event["meta"]) == (None, None, "{}")


def test_another_account_starts_without_payments_and_keeps_the_products(shop):
    order(shop)
    erase_account(shop.store, now=shop.clock())
    assert row(shop) is None and len(payments.list_products(shop.store)) == 1


def test_retention_keeps_the_books_without_the_person(shop):
    paid, other = order(shop), order(shop, node="b")
    shop.pay.receive("stripe", *stripe(shop, paid))
    shop.clock.advance(DAY)
    fresh = order(shop, node="c")
    shop.pay.receive("stripe", *stripe(shop, fresh, id="cs_new"))
    forget_older(shop.store, shop.clock() - 60, igsid="20000000000000003")
    assert shop.store.q1("SELECT contact_id FROM payments WHERE id=?", (paid,))["contact_id"] == USER
    forget_older(shop.store, shop.clock() - 60)
    kept = {r["id"]: r for r in shop.store.q("SELECT * FROM payments")}
    old = kept[paid]
    assert (old["contact_id"], old["run_id"], old["payment_id"]) == (None,) * 3
    assert (old["status"], old["product_id"], old["amount"], old["currency"], old["paid_at"]) == \
        ("paid", "course", "19.90", "USD", shop.clock() - DAY)
    assert (kept[fresh]["contact_id"], kept[fresh]["payment_id"]) == (USER, "cs_new")
    assert "cs_test_1" not in "".join(map(str, map(tuple, kept.values())))
    before, count = dict(old), len(events(shop))
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200           # Stripe repeats what it has sent long ago
    assert dict(shop.store.q1("SELECT * FROM payments WHERE id=?", (paid,))) == before and len(events(shop)) == count
    assert len(shop.store.q("SELECT 1 FROM payments")) == 3 and [p["contact_id"] for p in shop.pay.recent()] == [USER, None]
    assert shop.pay.receive("stripe", *stripe(shop, other, id="cs_late")) == 200    # nobody knows any more who that was
    assert shop.store.q1("SELECT status FROM payments WHERE id=?", (other,))["status"] == "review"
    assert alert_codes(shop) == ["payment_review"]


def test_a_payment_that_came_after_the_retention_loses_its_number_too(shop):
    late, books = order(shop), order(shop, node="b")
    shop.pay.receive("stripe", *stripe(shop, books, id="cs_books"))
    shop.clock.advance(DAY)
    forget_older(shop.store, shop.clock() - 60)                     # nobody is behind these two any more
    shop.pay.receive("stripe", *stripe(shop, late, id="cs_late"))
    shop.pay.receive("stripe", *stripe(shop, books, id="cs_more"))
    count = len(alert_codes(shop))
    forget_older(shop.store, shop.clock() - 60)
    assert {r["payment_id"] for r in shop.store.q("SELECT payment_id FROM payments")} == {None, "cs_late", "cs_more"}
    for wait in (0, DAY):                                           # before and after the number is taken out
        shop.clock.advance(wait)
        forget_older(shop.store, shop.clock() - 60)
        for paid, number in ((late, "cs_late"), (books, "cs_more")):
            assert shop.pay.receive("stripe", *stripe(shop, paid, id=number)) == 200
        assert len(shop.store.q("SELECT 1 FROM payments")) == 3 and len(alert_codes(shop)) == count
    kept = shop.store.q("SELECT * FROM payments ORDER BY rowid")
    assert [(r["contact_id"], r["run_id"], r["payment_id"]) for r in kept] == [(None, None, None)] * 3
    assert [(r["status"], r["amount"], r["currency"]) for r in kept] == \
        [("review", "19.90", "USD"), ("paid", "19.90", "USD"), ("review", "19.90", "USD")]


def test_another_account_does_not_see_the_notifications_of_the_previous_one(shop):
    shop.pay.receive("stripe", *stripe(shop, "A" * 22))
    shop.pay.receive("stripe", *stripe(shop, "A" * 22, live=False))
    shop.pay.receive("stripe", *stripe(shop, "A" * 22, key="wrong"))
    erase_account(shop.store, now=shop.clock())
    view = shop.pay.view()
    assert view["unknown_orders"] == 0
    assert [view["providers"][0][name] for name in ("received_at", "refused_at", "tested_at")] == [None] * 3
    shop.clock.advance(1)
    shop.pay.receive("stripe", *stripe(shop, "A" * 22, key="wrong"))
    assert shop.pay.view()["providers"][0]["refused_at"] == shop.clock()


def test_a_deleted_contact_is_not_brought_back(shop):
    paid = order(shop)
    delete_contact(shop.store, USER, now=shop.clock())
    assert shop.pay.receive("stripe", *stripe(shop, paid)) == 200
    assert row(shop)["status"] == "review" and not events(shop) and not tags(shop)
    assert alert_codes(shop) == ["payment_review"]


def test_a_payment_does_not_write_to_somebody_who_said_stop(shop):
    paid = order(shop)
    with shop.store.tx() as c:
        set_consent(c, USER, "out", now=shop.clock())
    shop.pay.receive("stripe", *stripe(shop, paid))
    shop.drain()
    assert row(shop)["status"] == "paid" and tags(shop) == ["paid"] and len(sent(shop)) == 1


def test_a_payment_does_not_open_the_24_hours_again(shop):
    paid = order(shop)
    shop.clock.advance(2 * DAY)
    shop.pay.receive("stripe", *stripe(shop, paid))
    shop.drain()
    assert row(shop)["status"] == "paid" and tags(shop) == ["paid"] and len(sent(shop)) == 1


def test_an_old_unpaid_order_is_removed(shop):
    order(shop)
    shop.pay.receive("stripe", *stripe(shop, order(shop, node="b")))
    shop.clock.advance(payments.KEEP + 1)
    shop.engine.housekeeping()
    assert [r["status"] for r in shop.store.q("SELECT status FROM payments")] == ["paid"]


# ------------------------------------------------------------------------------------------------ settings
@pytest.mark.parametrize("change,path", [
    ({"link": "http://buy.stripe.com/a"}, "link"), ({"link": "https://user:pw@example.com/"}, "link"),
    ({"link": "https://"}, "link"), ({"link": "https://example.com/a b"}, "link"), ({"link": None}, "link"),
    ({"link": "https://example.com/" + "a" * 1000}, "link"), ({"provider": "yookassa"}, "provider"),
    ({"provider": []}, "provider"), ({"tag": "missing"}, "tag"), ({"amount": None}, "amount"),
    ({"currency": None}, "currency"), ({"currency": "usd"}, "currency"), ({"amount": "0"}, "amount"),
    ({"amount": "0.00"}, "amount"), ({"amount": 5}, "amount"), ({"amount": "1.999"}, "amount"),
    ({"amount": "5.5", "currency": "JPY"}, "amount"), ({"id": "a b"}, ""), ({"title": " "}, ""), ({"extra": 1}, "")])
def test_products_are_checked(shop, change, path):
    with pytest.raises(PaymentError) as error:
        payments.save_product(shop.store, product(**{"id": "new", **change}), create=True, now=1)
    assert error.value.status == 422 and error.value.details[0]["path"] == path
    assert len(payments.list_products(shop.store)) == 1


def test_the_api_shows_everything_but_the_secret(shop, caplog):
    caplog.set_level(logging.DEBUG)
    paid = order(shop)
    order(shop, node="b")
    shop.pay.receive("stripe", *stripe(shop, paid))
    srv = make_api("127.0.0.1", 0, store=shop.store, wake=lambda: None, origins=(), clock=shop.clock,
                   routes=(*payment_routes(Payments(shop.store, {"stripe": SECRETS["stripe"]}, BASE, lambda: None)),
                           *event_routes(), events_stream_route(max_lifetime=0.4)))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    tokens = {scope: create_token(shop.store, scope, [scope], now=1.0)["token"] for scope in SCOPES}
    seen = []

    def call(method, path, payload=None, scope="write"):
        con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            con.request(method, "/api/v1" + path, None if payload is None else json.dumps(payload),
                        {"Authorization": "Bearer " + tokens[scope], "Content-Type": "application/json"})
            answer = con.getresponse()
            seen.append(answer.read().decode())
            if path.startswith("/events/stream"):
                return seen[-1]
            return answer.status, json.loads(seen[-1])
        finally:
            con.close()
    try:
        status, body = call("GET", "/payments", scope="read")
        assert status == 200 and body["data"]["unknown_orders"] == 0
        assert body["data"]["counts"] == {"waiting": 1, "paid": 1, "review": 0, "again": 0, "sorted": 0}
        assert USER not in seen[-1] and "19.90" not in seen[-1] and call("GET", "/payments/recent", scope="read")[0] == 403
        for scope in SCOPES:                                        # who has paid, and how much, is in the events too
            listed = [event["type"] for event in call("GET", "/events", scope=scope)[1]["data"]]
            stream = call("GET", "/events/stream?after=0", scope=scope)
            assert ("payment_paid" in listed) == ("payment_paid" in stream) == (scope != "read") and "run_started" in stream
        first, second, _ = body["data"]["providers"]
        assert first == {"id": "stripe", "address": BASE + "/pay/stripe", "has_secret": True, "refused_at": None,
                         "secret_file": "payment_stripe", "received_at": shop.clock(), "tested_at": None}
        assert (second["id"], second["has_secret"]) == ("prodamus", False)
        status, body = call("GET", "/payments/recent", scope="operator")
        (entry,) = body["data"]
        assert (entry["title"], entry["status"], entry["amount"], entry["currency"], entry["contact_id"]) == \
            ("Course", "paid", "19.90", "USD", USER)
        assert call("POST", f"/payments/{entry['id']}/sorted", {})[0] == 404          # it is paid, nothing to sort out
        shop.pay.receive("stripe", *stripe(shop, order(shop, node="c"), id="cs_2", amount_total=1))
        entry, _ = call("GET", "/payments/recent", scope="operator")[1]["data"]
        address = f"/payments/{entry['id']}/sorted"
        assert call("POST", address, {}, scope="operator")[0] == 403 and call("POST", address, {"a": 1})[0] == 422
        assert call("POST", address, {})[1]["data"] == {"id": entry["id"], "status": "sorted"}
        assert paid not in "".join(seen)                            # who knows it could pay less for it
        assert call("GET", "/payment-products", scope="read")[1]["data"] == [product()]
        assert call("POST", "/payment-products", product(), scope="read")[0] == 403
        assert call("POST", "/payment-products", product())[0] == 409
        assert call("POST", "/payment-products", product(id="b", amount=None, currency=None))[0] == 201
        assert call("PUT", "/payment-products/b", product(id="b", title="B"))[1]["data"]["title"] == "B"
        assert call("PUT", "/payment-products/b", product())[0] == 422
        assert call("PUT", "/payment-products/c", product(id="c"))[0] == 404
        status, body = call("POST", "/payment-products", product(id="c", link="ftp://x"))
        assert status == 422 and body["error"]["details"][0]["path"] == "link"
        assert call("DELETE", "/payment-products/b")[0] == 200 and call("DELETE", "/payment-products/b")[0] == 404
        assert call("GET", "/payments?x=1")[0] == 422
    finally:
        srv.shutdown()
        srv.server_close()
    shown = "".join(seen) + caplog.text + repr(shop.pay) + "".join(map(str, shop.store._con.iterdump()))
    assert not [secret for secret in SECRETS.values() if secret in shown]


def test_the_secrets_are_files_that_nobody_needs(tmp_path):
    for name, value in (("access_token", "a"), ("app_secret", "b"), ("verify_token", "c")):
        (tmp_path / name).write_text(value)
    assert load_secrets(str(tmp_path)).payments == {}
    (tmp_path / "payment_stripe").write_text("whsec_top\n")
    (tmp_path / "payment_prodamus").write_text(" \n")
    found = load_secrets(str(tmp_path))
    assert found.payments == {"stripe": "whsec_top"} and "whsec_top" not in repr(found)
