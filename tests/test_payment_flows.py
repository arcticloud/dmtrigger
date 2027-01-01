"""Selling in a flow: the button with a product, the condition payment.<product>, and one answer live and simulated."""
from __future__ import annotations

import re
import threading
from dataclasses import replace

import pytest
from conftest import USER, dm_env, feed, graph_spec, postback_env, publish, run_row, say, sent
from test_links import BASE, restart
from test_press_again import REFUSED, buttons, press
from test_payments import SECRETS, generic, order, product, row, shop, stripe, tags, text  # noqa: F401

from dmtrigger import flow_defs, links, mcp, payments
from dmtrigger.api import make_server
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_payments import payment_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import erase_contact
from dmtrigger.flow_check import check
from dmtrigger.flow_spec import ValidationError, parse_draft, parse_spec
from dmtrigger.runtime import PAYMENT_EXAMPLE, simulate

HOUR = 3600
LINK = "https://buy.stripe.com/test_1?locale=ru&client_reference_id="


def pay_button(key="course", number=1):
    return {"id": f"b{number}", "type": "url", "title": f"Pay {number}", "product": key}


def sale(op="is_true", *, buttons=None, asks="course", flow_id="sale", word="buy", **nodes):
    """Sends the payment link, waits an hour and asks whether it was paid."""
    return graph_spec({
        "first": {"type": "message", "next": "wait", "blocks": [
            {"type": "text", "text": "Pay here"}, {"type": "buttons", "buttons": buttons or [pay_button()]}]},
        "wait": {"type": "delay", "seconds": HOUR, "next": "check"},
        "check": {"type": "condition", "else": "no", "branches": [
            {"when": {"field": f"payment.{asks}", "op": op}, "next": "yes"}]},
        "yes": text("yes"), "no": text("no"), **nodes}, flow_id=flow_id, word=word)


def card_sale(op="is_true"):
    cards = [{"title": "Course", "buttons": [pay_button()]}, {"title": "Book", "buttons": [pay_button("book", 2)]}]
    return sale(op, first={"type": "message", "next": "wait", "blocks": [{"type": "cards", "cards": cards}]})


def urls(message):
    payload = message["attachment"]["payload"]
    rows = [payload, *payload.get("elements", ())]
    return [button["url"] for item in rows for button in item.get("buttons", ()) if "url" in button]


def rows(e):
    return e.store.q("SELECT * FROM payments ORDER BY rowid")


def paid(e, name="stripe"):
    return e.pay.receive(name, *{"stripe": stripe, "generic": generic}[name](e, rows(e)[-1]["id"]))


def said(e):
    return [m["text"] for m in sent(e) if "text" in m]


# ------------------------------------------------------------------------------------------------ the button
def test_the_whole_way_from_the_button_to_the_thanks(shop):
    publish(shop, sale())
    say(shop, "buy", "m2")
    (found,) = rows(shop)
    assert urls(sent(shop)[-1]) == [LINK + found["id"]] and re.fullmatch(r"[\w-]{22}", found["id"])
    assert (found["contact_id"], found["product_id"], found["provider"], found["status"]) == \
        (USER, "course", "stripe", "waiting")
    assert (found["run_id"], found["flow_id"], found["node_id"], found["button_id"]) == \
        (run_row(shop, "sale")["id"], "sale", "first", "b1")
    assert paid(shop) == 200
    shop.run_for(HOUR + 60, step=60)
    assert said(shop) == ["Hello", "Thank you", "yes"]


def test_cards_and_two_products(shop):
    payments.save_product(shop.store, product(id="book", provider="generic", link="https://example.com/book"), create=True, now=1)
    publish(shop, card_sale())
    say(shop, "buy", "m2")
    first, second = rows(shop)
    assert urls(sent(shop)[-1]) == [LINK + first["id"], f"https://example.com/book?order={second['id']}"]


def test_the_same_step_again_keeps_the_order(shop):
    spec = sale(no={"type": "message", "blocks": [{"type": "text", "text": "no"}, {"type": "buttons", "buttons": [
        {"id": "again", "type": "postback", "title": "Again", "next": "first"}]}]})
    publish(shop, spec)
    say(shop, "buy", "m2")
    shop.run_for(HOUR + 60, step=60)
    payload = sent(shop)[-1]["attachment"]["payload"]["buttons"][0]["payload"]
    feed(shop, postback_env(payload, ts=int(shop.clock() * 1000)))
    shop.drain()
    links_sent = [url for m in sent(shop) if "attachment" in m for url in urls(m)]
    assert len(links_sent) == 2 and len(set(links_sent)) == 1 and len(rows(shop)) == 1
    say(shop, "buy", "m3")
    assert len({r["id"] for r in rows(shop)}) == 2                  # another run is another order


@pytest.mark.parametrize("image", [False, True])
def test_a_refused_message_comes_again_with_the_same_order(shop, image):
    """Meta refused the message with the link: the next press repeats the step (test_press_again.py)."""
    offer = sale()["nodes"]["first"]
    if image:
        offer["blocks"].append({"type": "image", "url": "https://cdn.example/a.png"})
    publish(shop, sale(first=buttons("menu", ("get", "offer")), offer=offer))
    say(shop, "buy", "m2")
    menu, before = sent(shop)[-1], len(sent(shop))
    shop.meta.next_send = [(200, {"message_id": "x"})] * image + [REFUSED, REFUSED]
    for n in range(3):
        press(shop, menu, mid=f"p{n}")
    said_now = [m for m in sent(shop)[before:] if m["attachment"]["type"] == "template"]
    (found,) = rows(shop)
    assert len(sent(shop)) - before == 3 + image and [urls(m) for m in said_now] == [[LINK + found["id"]]] * 3
    assert paid(shop) == 200 and rows(shop)[0]["status"] == "paid" and tags(shop) == ["paid"]


def test_a_restart_between_the_message_and_its_sending(shop):
    publish(shop, sale())
    feed(shop, dm_env("buy", mid="m2", ts=int(shop.clock() * 1000)))
    while not rows(shop):
        assert shop.worker.tick()
    before, order_id = len(sent(shop)), rows(shop)[0]["id"]
    restart(shop, track_links=False)
    shop.drain()
    assert len(sent(shop)) == before + 1 and urls(sent(shop)[-1]) == [LINK + order_id] and len(rows(shop)) == 1


def test_the_opened_link_is_counted_and_leads_to_the_order(shop):
    restart(shop)
    publish(shop, sale())
    say(shop, "buy", "m2")
    link = shop.store.q1("SELECT * FROM tracked_links")
    assert urls(sent(shop)[-1]) == [f"{BASE}/r/{link['token']}"] and link["url"] == LINK + rows(shop)[0]["id"]


def test_a_dry_run_orders_nothing(shop):
    shop.acc = replace(shop.acc, dry_run=True)
    restart(shop, track_links=False)
    publish(shop, sale())
    say(shop, "buy", "m2")
    assert urls(sent(shop)[-1]) == [product()["link"]] and rows(shop) == []
    restart(shop, track_links=False, dry_run=False)
    say(shop, "buy", "m3")
    assert len(rows(shop)) == 1


def test_a_product_deleted_after_publishing(shop):
    publish(shop, sale())
    payments.delete_product(shop.store, "course")
    say(shop, "buy", "m2")
    run = run_row(shop, "sale")
    assert (run["state"], run["error"]) == ("failed", "payment_product_missing")
    assert said(shop) == ["Hello"] and rows(shop) == []
    assert simulate(sale(), {}, products=payments.example_links(shop.store))["state"] == "failed"


def test_an_erased_person_takes_the_order_along(shop):
    publish(shop, sale())
    say(shop, "buy", "m2")
    erase_contact(shop.store, USER, now=shop.clock())
    assert rows(shop) == []


# ------------------------------------------------------------------------------------------------ the condition
@pytest.mark.parametrize("build", [sale, card_sale])
@pytest.mark.parametrize("op", ["is_true", "is_false"])
@pytest.mark.parametrize("bought", [True, False])
def test_the_live_run_and_the_simulator_agree(shop, build, op, bought):
    payments.save_product(shop.store, product(id="book"), create=True, now=1)
    publish(shop, build(op))
    say(shop, "buy", "m2")
    if bought:
        assert shop.pay.receive("stripe", *stripe(shop, rows(shop)[0]["id"])) == 200
    shop.run_for(HOUR + 60, step=60)
    expected = "yes" if bought is (op == "is_true") else "no"
    made = simulate(build(op), {"payments": {"course": bought}}, products=payments.example_links(shop.store))
    assert said(shop)[-1] == made["messages"][-1]["text"] == expected
    assert [len(url) for url in urls(next(m for m in sent(shop) if "attachment" in m))] == \
        [len(b["url"]) for b in (*made["messages"][0]["buttons"], *(
            b for card in made["messages"][0].get("cards", ()) for b in card["buttons"]))]


def test_a_payment_of_an_earlier_run_counts_and_one_that_needs_a_look_does_not(shop):
    publish(shop, sale(first=text("Hi") | {"next": "check"}))
    first = order(shop, "generic")
    assert shop.pay.receive("generic", *generic(shop, first, amount="1.00")) == 200
    say(shop, "buy", "m2")
    assert said(shop)[-1] == "no" and row(shop)["status"] == "review"
    assert shop.pay.receive("generic", *generic(shop, first, id="p-2")) == 200
    say(shop, "buy", "m3")
    assert said(shop)[-1] == "yes"
    say(shop, "buy", "m4", user="20000000000000003")
    assert said(shop)[-1] == "no"


def test_the_simulator_orders_nothing_and_checks_its_inputs(shop):
    made = simulate(sale(), {"now": 1.0}, products=payments.example_links(shop.store))
    assert made["messages"][0]["buttons"] == [{**pay_button(), "url": LINK + "0" * 22}] and rows(shop) == []
    assert simulate(sale(), {})["messages"][0]["buttons"][0]["url"] == PAYMENT_EXAMPLE
    for bad in (None, [], {"course": 1}, {"other": True}):
        with pytest.raises(ValidationError) as error:
            simulate(sale(), {"payments": bad})
        assert [item["path"] for item in error.value.errors] == ["/payments"]


# ------------------------------------------------------------------------------------------------ drafts and publishing
def test_an_unfinished_product_is_a_gap():
    draft, issues = parse_draft(sale(buttons=[pay_button("")], asks=""))
    assert {item["path"] for item in issues if item["blocking"]} == {
        "/nodes/first/blocks/1/buttons/0/product", "/nodes/check/branches/0/when/field"}
    with pytest.raises(ValidationError):
        parse_spec(draft)


@pytest.mark.parametrize("change", [{"url": "https://example.com"}, {"product": 5}, {"product": None}, {"product": "a b"}])
def test_a_broken_product_button_is_refused(change):
    with pytest.raises(ValidationError):
        parse_draft(sale(buttons=[{**pay_button(), **change}]))


def test_a_button_still_needs_an_address():
    broken = pay_button()
    del broken["product"]
    with pytest.raises(ValidationError, match="url"):
        parse_spec(sale(buttons=[broken]))


@pytest.mark.parametrize("when", [{"op": "exists"}, {"op": "eq", "value": True}])
def test_only_two_operators(when):
    spec = sale()
    spec["nodes"]["check"]["branches"][0]["when"] = {"field": "payment.course", **when}
    with pytest.raises(ValidationError, match="takes only"):
        parse_draft(spec)
    spec = sale(yes=text("{{payment.course}}"))
    with pytest.raises(ValidationError, match="unsupported template path"):
        parse_spec(spec)


def test_publishing_needs_the_products(shop):
    spec = card_sale()
    spec["nodes"]["check"]["branches"][0]["when"]["field"] = "payment.gone"
    flow_defs.save_flow(shop.store, spec, create=True, now=1)
    with pytest.raises(flow_defs.FlowError) as error:
        flow_defs.publish(shop.store, "sale", now=1)
    gone = {"/nodes/first/blocks/0/cards/1/buttons/0/product", "/nodes/check/branches/0/when/field"}
    assert {item["path"] for item in error.value.details} == gone
    assert {item["path"] for item in flow_defs.get_flow(shop.store, "sale")["issues"]} == gone
    payments.save_product(shop.store, product(id="book"), create=True, now=1)
    payments.save_product(shop.store, product(id="gone"), create=True, now=1)
    assert flow_defs.publish(shop.store, "sale", now=1)["version"] == 1


def test_no_link_in_the_first_answer_to_a_comment():
    spec = graph_spec({"first": sale()["nodes"]["first"] | {"next": "end"}}, trigger="comment_keyword")
    with pytest.raises(ValidationError, match="first_reply"):
        simulate(spec, {"event": {"type": "comment"}})


# ------------------------------------------------------------------------------------------------ the agent
def test_the_advice_and_the_agent(shop):
    assert "payments" in {item["rule"] for item in check(parse_spec(sale()), unpaid=["course", "other"])}
    assert "payments" not in {item["rule"] for item in check(parse_spec(sale()), unpaid=["other"])}
    payments.save_product(shop.store, product(id="book", provider="generic"), create=True, now=1)
    flow_defs.save_flow(shop.store, card_sale(), create=True, now=1)
    service = payments.Payments(shop.store, {"stripe": SECRETS["stripe"]}, BASE, lambda: None)
    srv = make_server("127.0.0.1", 0, store=shop.store, wake=lambda: None,
                      routes=(*flow_routes(service.view), *payment_routes(service)))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        token = create_token(shop.store, "agent", ["write"], now=1.0)["token"]
        agent = mcp.Tools(mcp.Api(f"http://127.0.0.1:{srv.server_port}", token))
        (found,) = [item for item in agent.check_flow("sale")["result"] if item["rule"] == "payments"]
        assert "book" in found["text"]
        assert agent.simulate_flow("sale", event="dm", paid=["course"])["result"]["conversation"][-1]["text"] == "yes"
        shown = agent.hub.api("POST", "/api/v1/flows/sale/simulate", {"payments": {"course": True}})
        assert shown["messages"][0]["cards"][0]["buttons"][0]["url"] == LINK + "0" * 22
        assert shown["messages"][-1]["text"] == "yes" and rows(shop) == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_product_in_a_channel_that_writes_links_into_the_text(shop):
    message = card_sale()["nodes"]["first"]
    assert not links.never_fit(message, {links.CARD_LINKS_KEY: [0, 9000]})      # its address is not known yet
