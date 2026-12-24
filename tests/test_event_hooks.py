"""Outgoing events: what is sent, how it is signed and repeated, and whom a dead receiver may bother (nobody)."""
from __future__ import annotations

import contextlib
import http.client
import json
import logging
import re
import socket
import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import USER, Clock, dm_env, feed, graph_spec, publish, say, sent

from channel_env import channel_env
from dmtrigger import alerts, analytics, cli, contact_attributes, contacts, event_hooks, inbox, outbound_http, payments
from dmtrigger.api import make_server
from dmtrigger.api_event_hooks import event_hook_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import erase_account, erase_contact, forget_older
from dmtrigger.event_hooks import EventHookError, EventSender, create_hook, list_hooks, queue_test, update_hook
from dmtrigger.outbound_http import OutboundError

PATH = "/api/v1/event-hooks"
URL = "https://hooks.example.com/catch/SECRETKEY1234"
ALL = list(event_hooks.EVENTS)
DOCS = Path(__file__).parents[1] / "docs"


class Net:
    """Stands in for HTTPSClient: remembers requests; `answers[host]` is an error to raise.

    `connecting` runs before the body is asked for, `before` after it has left.
    """

    def __init__(self):
        self.requests, self.answers, self.before, self.connecting = [], {}, None, None

    def __call__(self, url):
        self.url = url
        return self

    def request(self, url, method, body, *, read_json):
        assert method == "POST" and not read_json
        if self.connecting:
            self.connecting()
        ready = body()
        if ready is None:
            raise OutboundError("https_cancelled")
        assert isinstance(ready[0], bytes)
        self.requests.append((url, *ready))
        if self.before:
            self.before()
        error = self.answers.get(url.split("/")[2])
        if error is not None:
            raise error

    def bodies(self, host=""):
        return [json.loads(body) for url, body, _ in self.requests if host in url]


@pytest.fixture
def out(env):
    env.net = Net()
    env.sender = EventSender(env.store, lambda: env.engine.acc, clock=env.clock, connect=env.net)

    def flush():
        while env.sender.step(env.clock()):
            pass
    env.flush = flush
    return env


def hook(e, url=URL, events=ALL, fields=(), **more):
    return create_hook(e.store, {"url": url, "events": list(events), "fields": list(fields), **more}, now=e.clock())


def row(e, hook_id=1):
    return e.store.q1("SELECT * FROM event_hooks WHERE id=?", (hook_id,))


def deliveries(e, status="pending"):
    return e.store.q("SELECT * FROM event_hook_deliveries WHERE status=? ORDER BY id", (status,))


def deliveries_in(c):
    return c.execute("SELECT id FROM event_hook_deliveries").fetchone()[0]


def person(e, contact_id=USER, **profile):
    return contacts.create_contact(e.store, contact_id, profile, now=e.clock())


def status_error(status, location=""):
    return OutboundError("https_status_error", status=status, location=location)


def question(save_to="contact.email", fmt="email", **more):
    return graph_spec({"first": {"type": "question", "text": "Tell me", "save_to": save_to, "format": fmt,
                                 "next": "thanks", **more},
                       "thanks": {"type": "message", "blocks": [{"type": "text", "text": "Thanks"}]}})


# ---------------------------------------------------------------- signature
FIXED = "t=1800000000,v1=e828d80505a6e6e34ebf7ecb5e7a8ce2f3baf54d45e88787bce9ebe5a06c6b2e"


def test_signature_vector_and_the_python_example_of_the_docs():
    secret, body = "test-secret", b'{"id":"evt_1","type":"test"}'
    signature = event_hooks.sign(secret, body, 1_800_000_000)
    assert signature == FIXED
    text = (DOCS / "event-hooks.md").read_text(encoding="utf-8")
    assert FIXED in text, "the vector is in the docs"
    scope: dict = {}
    exec(re.search(r"```python\n(.*?)```", text, re.S)[1], scope)
    assert scope["is_genuine"](secret, body, signature, now=1_800_000_100)
    assert not scope["is_genuine"](secret, body, signature, now=1_800_000_301)
    assert not scope["is_genuine"](secret, body + b" ", signature, now=1_800_000_100)
    assert not scope["is_genuine"]("other", body, signature, now=1_800_000_100)
    assert not scope["is_genuine"](secret, body, "", now=1_800_000_100)


def test_the_signature_covers_the_sent_bytes_and_no_header_names_the_program_inside(out):
    made = hook(out)
    person(out, username="анна")
    out.flush()
    url, body, headers = out.net.requests[0]
    assert url == URL and headers["X-DMTrigger-Event-Id"] == json.loads(body)["id"]
    assert headers["X-DMTrigger-Signature"] == event_hooks.sign(made["secret"], body, int(out.clock()))
    inside = "ig" "dm"                              # split, so that the public export does not rename it
    assert inside not in json.dumps(headers).lower() + body.decode().lower()


# ---------------------------------------------------------------- what is sent
def test_a_question_flow_sends_its_three_events_without_personal_data(out):
    hook(out)
    publish(out, question())
    say(out, "go", "m1")
    out.clock.advance(5)
    say(out, "anna@example.org", "m2")
    out.flush()
    created, answer, completed = out.net.bodies()
    assert [body["type"] for body in (created, answer, completed)] == ["contact.created", "answer.received", "flow.completed"]
    assert re.fullmatch(r"evt_[0-9a-f]{8}_[0-9]+", created["id"]) and len({created["id"], answer["id"], completed["id"]}) == 3
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created["created_at"])
    assert created["account"] == {"id": out.acc.ig_user_id, "username": "studio.ai", "channel": "instagram"}
    assert created["contact"] == {"id": USER, "username": None} and created["flow"] is None and created["data"] == {}
    assert answer["flow"] == {"id": "flow", "node_id": "first"}
    assert answer["data"] == {"run_id": 1, "format": "email", "saved_to": "contact.email"}
    assert completed["flow"] == {"id": "flow", "node_id": "thanks"} and completed["data"] == {"run_id": 1}
    assert "anna@example.org" not in repr(out.net.requests)
    assert "anna@example.org" not in repr([tuple(r) for r in out.store.q("SELECT * FROM events")])


@pytest.mark.parametrize("save_to,fmt,typed,fields,contact,text", [
    ("contact.email", "email", "a@b.example", ["email"], {"email": "a@b.example"}, None),
    ("contact.email", "email", "a@b.example", ["answer"], {}, None),          # the answer is an email address
    ("contact.email", "email", "a@b.example", ["email", "answer"], {"email": "a@b.example"}, "a@b.example"),
    ("contact.email", "text", "a@b.example", ["answer"], {}, None),
    ("field.tel", "phone", "+1 555 010 01 23", ["phone"], {"phone": "+15550100123"}, None),
    ("field.tel", "phone", "+1 555 010 01 23", ["answer"], {}, None),
    ("field.tel", "phone", "+1 555 010 01 23", ["phone", "answer"], {"phone": "+15550100123"}, "+1 555 010 01 23"),
    ("field.tel", "text", "Paris", ["answer"], {}, "Paris"),
])
def test_personal_data_only_when_ticked(out, save_to, fmt, typed, fields, contact, text):
    hook(out, events=["answer.received"], fields=fields)
    contact_attributes.save_field(out.store, "tel", "Tel", "text", [], create=True)
    publish(out, question(save_to, fmt))
    say(out, "go", "m1")
    out.clock.advance(5)
    say(out, typed, "m2")
    out.flush()
    [body] = out.net.bodies()
    assert body["contact"] == {"id": USER, "username": None, **contact}
    assert body["data"].get("text") == text and ("text" in body["data"]) == (text is not None)


@pytest.mark.parametrize("typed,needs", [
    ("write to a@b.example please", {"email"}), ("+1 (555) 010-01-23", {"phone"}), ("call 8 912 345-67-89, thanks", {"phone"}),
    ("a@b.example or 5550100123", {"email", "phone"}), ("\uff17\uff19\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18", {"phone"}),
    ("+7 912 10-12-1999", {"phone"}), ("22.12.1999", set()), ("2026-12-22 10:30", set()), ("10:30, 11:45", set()),
    ("Paris, 3 people", set()), ("ask @anna.b", set()),
])
def test_an_email_or_a_phone_anywhere_in_an_answer_needs_its_tick(out, typed, needs):
    hook(out, "https://bare.example.com/", events=["answer.received"], fields=["answer"])
    hook(out, "https://full.example.com/", events=["answer.received"], fields=["answer", *needs])
    contact_attributes.save_field(out.store, "tel", "Tel", "text", [], create=True)
    publish(out, question("field.tel", "text"))
    say(out, "go", "m1")
    out.clock.advance(5)
    say(out, typed, "m2")
    out.flush()
    assert ("text" in out.net.bodies("bare")[0]["data"]) == (not needs)
    assert out.net.bodies("full")[0]["data"]["text"] == typed


def test_a_value_is_judged_by_what_it_is_and_not_by_its_place(out):
    person(out)
    with out.store.tx() as c:
        c.execute("UPDATE contacts SET email='+1 555 010 01 23', username='call_5550100123'")
    contact_attributes.save_field(out.store, "phone", "Phone", "text", [], create=True)
    with out.store.tx() as c:
        contact_attributes.set_field(c, USER, "phone", "a@b.example", now=out.clock())
    bodies = {}
    for name, fields in (("none", []), ("email", ["email"]), ("phone", ["phone"]), ("both", ["email", "phone"])):
        hook(out, f"https://{name}.example.com/", events=["flow.completed"], fields=fields)
    with out.store.tx() as c:
        analytics.record(c, "flow_completed", at=out.clock(), contact_id=USER, meta={"run_id": 1})
    out.flush()
    for name in ("none", "email", "phone", "both"):
        [body] = out.net.bodies(name + ".")
        bodies[name] = {key: value for key, value in body["contact"].items() if key != "id"}
    assert bodies == {
        "none": {"username": None}, "email": {"username": None, "email": None},
        "phone": {"username": "call_5550100123", "phone": None},
        "both": {"username": "call_5550100123", "email": "+1 555 010 01 23", "phone": "a@b.example"}}


def test_whatsapp_hides_the_number_in_the_contact_id(tmp_path):
    e = channel_env(tmp_path, "whatsapp", account_id="106540352242922")
    try:
        net = Net()
        sender = EventSender(e.store, lambda: e.acc, clock=e.clock, connect=net)
        hook(e, "https://a.example.com/")
        hook(e, "https://b.example.com/", fields=["phone"])
        person(e, "15550100123")
        while sender.step(e.clock()):
            pass
        assert net.bodies("a.example")[0]["contact"] == {"id": None, "username": None}
        assert net.bodies("b.example")[0]["contact"] == {"id": "15550100123", "username": None, "phone": "+15550100123"}
    finally:
        e.store.close()


def test_link_click_is_mapped_by_name(out):
    hook(out, events=["link.clicked"])
    person(out)
    with out.store.tx() as c:
        analytics.record(c, "link_clicked", at=out.clock(), contact_id=USER, flow_id="f", node_id="n", button_id="b")
    out.flush()
    [body] = out.net.bodies()
    assert (body["type"], body["flow"], body["data"]) == ("link.clicked", {"id": "f", "node_id": "n"}, {"button_id": "b"})


def test_a_payment_names_the_product_and_the_sum(out):
    hook(out, events=["payment.paid"])
    person(out, email="ada@example.com")
    contact_attributes.save_tag(out.store, "paid", "Paid", create=True)
    payments.save_product(out.store, {"id": "course", "title": "Course", "provider": "stripe", "tag": "paid",
                                      "link": "https://buy.stripe.com/a"}, create=True, now=1)
    with out.store.tx() as c:
        payments.open_order(c, "course", contact_id=USER, run_id=1, flow_id="f", node_id="n", button_id="b", now=1)
        order = c.execute("SELECT id FROM payments").fetchone()[0]
        for number in ("cs_1", "cs_1", "cs_2"):
            payments.settle(c, "stripe", payments.Notice(order, number, Decimal("19.9"), "USD"), now=out.clock())
    out.flush()
    [body] = out.net.bodies()
    assert (body["type"], body["flow"]) == ("payment.paid", {"id": "f", "node_id": "n"})
    assert body["data"] == {"product": "course", "provider": "stripe", "amount": "19.90", "currency": "USD"}
    assert set(body["contact"]) == {"id", "username"} and order not in json.dumps(body) and "cs_1" not in json.dumps(body)


def test_no_history_and_only_chosen_events(out):
    person(out, "1")
    hook(out, events=["contact.created"])
    hook(out, "https://b.example.com/", events=["flow.completed"])
    person(out, "2")
    out.flush()
    assert [body["contact"]["id"] for body in out.net.bodies()] == ["2"]
    out.flush()
    assert len(out.net.requests) == 1


def test_a_question_that_times_out_completes_the_flow_once(out):
    hook(out, events=["flow.completed"])
    publish(out, question(timeout_s=60))
    say(out, "go", "m1")
    out.run_for(70, step=10)
    out.flush()
    assert [body["type"] for body in out.net.bodies()] == ["flow.completed"]


def test_a_failure_after_completion_takes_its_event_back(out, monkeypatch):
    publish(out, {**graph_spec({"first": {"type": "end"}})})
    from dmtrigger import flow_runs

    real = flow_runs.analytics.record

    def fail(c, kind, **more):
        real(c, kind, **more)
        if kind == analytics.FLOW_COMPLETED:
            raise RuntimeError("late failure")

    monkeypatch.setattr(flow_runs.analytics, "record", fail)
    say(out, "go", "m1")
    assert out.store.q("SELECT 1 FROM events WHERE type='flow_completed'") == []


# ---------------------------------------------------------------- repeats and failures
def test_retry_schedule_with_one_id(out):
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = status_error(500)
    person(out)
    start, seen = out.clock(), []
    while deliveries(out) or not seen:
        before = len(out.net.requests)
        out.flush()
        if len(out.net.requests) > before:
            seen.append(out.clock() - start)
        out.clock.advance(10)
    assert seen == [0, 30, 150, 750, 4350, 25950]
    assert len({body["id"] for body in out.net.bodies()}) == 1
    assert len({headers["X-DMTrigger-Signature"] for _, _, headers in out.net.requests}) == 6, "signed anew each time"
    [shown] = list_hooks(out.store)
    assert (shown["failed"], shown["waiting"], shown["active"]) == (1, 0, True)
    assert shown["last_error"] == {"code": "https_status_error", "status": 500, "at": start + 25950}


def test_a_crash_between_sending_and_marking_repeats_the_same_id(out, monkeypatch):
    hook(out, events=["contact.created"])
    person(out)

    def crash(*_):
        raise RuntimeError("power off")

    with monkeypatch.context() as patch:
        patch.setattr(out.sender, "_settle", crash)
        with pytest.raises(RuntimeError):
            out.sender.step(out.clock())
    again = EventSender(out.store, lambda: out.engine.acc, clock=out.clock, connect=out.net)
    while again.step(out.clock()):
        pass
    first, second = out.net.bodies()
    assert first == second and deliveries(out) == [] and len(deliveries(out, "delivered")) == 1


def test_twenty_failures_in_a_row_switch_it_off_and_success_starts_the_count_again(out):
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")
    for i in range(1, 25):
        person(out, str(i))
    with out.store.tx() as c:
        c.execute("UPDATE event_hooks SET failures=18")
    out.sender.step(out.clock())
    with out.store.tx() as c:
        c.execute("UPDATE event_hook_deliveries SET attempts=5, next_at=0")

    def one():
        out.clock.advance(31)
        out.sender.step(out.clock())
    one()
    assert row(out)["failures"] == 19 and row(out)["active"]
    out.net.answers.clear()
    one()
    assert row(out)["failures"] == 0 and row(out)["last_error"] is None
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")
    for _ in range(20):
        assert row(out)["active"]
        one()
    [shown] = list_hooks(out.store)
    assert (shown["active"], shown["off_reason"], shown["waiting"]) == (False, "failures", 0)
    assert shown["last_error"]["code"] == "https_timeout"
    person(out, "777")
    before = len(out.net.requests)
    out.flush()
    update_hook(out.store, 1, {"active": True})
    out.net.answers.clear()
    out.clock.advance(60)
    out.flush()
    assert len(out.net.requests) == before, "what happened while it was off is not sent"
    person(out, "778")
    out.flush()
    assert out.net.bodies()[-1]["contact"]["id"] == "778" and list_hooks(out.store)[0]["off_reason"] is None


def test_gone_switches_it_off_at_once(out):
    hook(out)
    out.net.answers["hooks.example.com"] = status_error(410)
    person(out, "1")
    person(out, "2")
    out.flush()
    [shown] = list_hooks(out.store)
    assert len(out.net.requests) == 1 and (shown["active"], shown["off_reason"], shown["waiting"]) == (False, "gone", 0)


def test_a_dead_receiver_does_not_hold_up_another_one(out):
    hook(out, "https://dead.example.com/", events=["contact.created"])
    hook(out, "https://good.example.com/", events=["contact.created"])
    out.net.answers["dead.example.com"] = OutboundError("https_timeout")
    for i in range(1, 11):
        person(out, str(i))
    out.flush()
    assert len(out.net.bodies("good")) == 10 and len(out.net.bodies("dead")) == 1, "a failing address rests"
    out.clock.advance(31)
    out.flush()
    assert len(out.net.bodies("dead")) == 2


def test_two_slow_receivers_take_turns(out):
    for host in "ab":
        hook(out, f"https://{host}.example.com/", events=["contact.created"])
    for i in range(1, 4):
        person(out, str(i))
    out.flush()
    hosts = [url.split("/")[2][0] for url, _, _ in out.net.requests]
    assert hosts in (list("ababab"), list("bababa"))


def test_people_are_answered_while_a_receiver_hangs(out):
    hook(out, events=["contact.created"])
    publish(out, graph_spec({"first": {"type": "message", "blocks": [{"type": "text", "text": "Hello"}]}}))
    person(out, "1")
    hanging, release = threading.Event(), threading.Event()

    def hang():
        hanging.set()
        assert release.wait(20)

    out.net.before = hang
    thread = threading.Thread(target=out.sender.step, args=(out.clock(),), daemon=True)
    thread.start()
    try:
        assert hanging.wait(10)
        say(out, "go", "m1")
        assert [message["text"] for message in sent(out)] == ["Hello"] and thread.is_alive()
    finally:
        release.set()
        thread.join(10)


def test_the_thread_sends_and_stops(out):
    hook(out)
    person(out)
    arrived = threading.Event()
    out.net.before = arrived.set
    thread = threading.Thread(target=out.sender.run, daemon=True)
    thread.start()
    assert arrived.wait(10)
    out.sender.stop.set()
    thread.join(10)
    assert not thread.is_alive()


def test_an_unreadable_event_does_not_block_the_next_ones(out):
    hook(out, events=["answer.received", "contact.created"])
    with out.store.tx() as c:
        analytics.record(c, "answer_received", at=out.clock(), contact_id="1", meta={})
    person(out, "1")
    out.flush()
    out.clock.advance(31)
    out.flush()
    assert [body["type"] for body in out.net.bodies()] == ["contact.created"]
    assert list_hooks(out.store)[0]["waiting"] == 1


def test_backlog_is_capped_and_counted(out, monkeypatch):
    monkeypatch.setattr(event_hooks, "MAX_WAITING", 5)
    monkeypatch.setattr(event_hooks, "SCAN_BATCH", 3)
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")
    for i in range(1, 13):
        person(out, str(i))
    for _ in range(6):
        out.sender.step(out.clock())
    assert [r["contact_id"] for r in deliveries(out)] == ["8", "9", "10", "11", "12"]
    [shown] = list_hooks(out.store)
    assert (shown["waiting"], shown["dropped"]) == (5, 7)


def test_finished_deliveries_are_cleaned_after_a_week(out):
    hook(out, events=["contact.created"])
    person(out)
    out.flush()
    out.engine.housekeeping()
    assert len(deliveries(out, "delivered")) == 1
    out.clock.advance(8 * 86400)
    out.engine.housekeeping()
    assert deliveries(out, "delivered") == []


def test_apps_script_redirect_counts_as_delivered_and_a_login_page_does_not(out):
    hook(out, "https://script.google.com/macros/s/KEY/exec", events=["contact.created"])
    person(out, "1")
    out.net.answers["script.google.com"] = status_error(302, "https://script.googleusercontent.com/macros/echo?x=1")
    out.flush()
    assert len(deliveries(out, "delivered")) == 1
    person(out, "2")
    out.net.answers["script.google.com"] = status_error(302, "https://accounts.google.com/ServiceLogin")
    out.flush()
    assert list_hooks(out.store)[0]["last_error"]["status"] == 302


# ---------------------------------------------------------------- load
def hosts(e):
    return [url.split("/")[2].split(".")[0] for url, _, _ in e.net.requests]


def taking(e, **seconds):
    def spend():
        e.clock.advance(seconds.get(hosts(e)[-1], 0))
    e.net.before = spend


def test_collecting_reads_a_range_of_the_primary_key_in_batches(out, monkeypatch):
    monkeypatch.setattr(event_hooks, "SCAN_BATCH", 10)
    hook(out, events=["flow.completed"])
    for number in range(1, 26):
        person(out, str(number))                            # not wanted by this hook
    plans, seen = [], []
    real = out.store._con

    class Watch:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *args):
            if "FROM events WHERE id>" in sql:
                plans.extend(row[3] for row in real.execute("EXPLAIN QUERY PLAN " + sql, *args))
            return real.execute(sql, *args)
    monkeypatch.setattr(out.store, "_con", Watch())
    while out.sender.step(out.clock()):
        seen.append(row(out)["cursor"])
    # the first row of the log is the alert about the new address
    assert seen == [11, 21] and row(out)["cursor"] == 26 == out.store.q1("SELECT MAX(id) FROM events")[0]
    assert plans == ["SEARCH events USING INTEGER PRIMARY KEY (rowid>? AND rowid<?)"] * 3


def test_a_slow_receiver_goes_behind_the_others_and_rests(out):
    hook(out, "https://slow.example.com/", events=["contact.created"])
    hook(out, "https://quick.example.com/", events=["contact.created"])
    taking(out, slow=5)
    for number in range(1, 6):
        person(out, str(number))
    out.flush()
    assert hosts(out) == ["slow"] + ["quick"] * 5
    assert (row(out)["trouble"], row(out)["rest_until"]) == (1, out.clock() + 5), "it rests as long as it took"
    out.clock.advance(5)
    out.flush()
    assert hosts(out)[6:] == ["slow"]
    taking(out)
    out.clock.advance(5)
    out.flush()
    assert hosts(out)[7:] == ["slow"] * 3 and row(out)["trouble"] == 0, "quick again, so there is no more rest"


def test_a_receiver_in_trouble_gets_a_turn_even_when_the_others_are_always_busy(out):
    hook(out, "https://dead.example.com/", events=["contact.created"])
    hook(out, "https://busy.example.com/", events=["contact.created"])
    out.net.answers["dead.example.com"] = OutboundError("https_timeout")
    taking(out, dead=8, busy=1)
    for number in range(1, 121):
        person(out, str(number))
    began = out.clock()
    while out.clock() < began + 120:
        out.sender.step(out.clock())
    assert 3 <= hosts(out).count("dead") <= 4 and hosts(out).count("busy") >= 85


def test_the_rest_outlives_a_restart_and_a_clock_that_was_set_back(out):
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = status_error(500)
    person(out, "1")
    person(out, "2")
    out.flush()
    out.sender = EventSender(out.store, lambda: out.engine.acc, clock=out.clock, connect=out.net)
    out.flush()
    assert len(out.net.requests) == 1
    out.clock.advance(-86400)
    with out.store.tx() as c:
        c.execute("UPDATE event_hook_deliveries SET next_at=0")
    out.flush()
    assert len(out.net.requests) == 2


def test_an_address_that_was_set_up_again_starts_without_a_rest(out):
    hook(out, events=["contact.created"])
    for change in ({"url": "https://new.example.com/"}, {"active": False}, {"active": True}):
        with out.store.tx() as c:
            c.execute("UPDATE event_hooks SET trouble=1, rest_until=?", (out.clock() + 30,))
        update_hook(out.store, 1, change)
        assert change == {"active": False} or (row(out)["trouble"], row(out)["rest_until"]) == (0, 0)


def test_delays_count_from_the_end_of_an_attempt(out):
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")
    taking(out, hooks=8)
    person(out)
    began = out.clock()
    out.flush()
    assert out.clock() == began + 8 and deliveries(out)[0]["next_at"] == began + 38 == row(out)["rest_until"]
    assert row(out)["last_error_at"] == began + 8


def test_a_dead_receiver_under_load_switches_itself_off(out, monkeypatch):
    monkeypatch.setattr(event_hooks, "MAX_WAITING", 5)
    hook(out, events=["contact.created"])
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")
    for number in range(1, 400):
        person(out, str(number))
        out.sender.step(out.clock())
        out.clock.advance(10)
        if not row(out)["active"]:
            break
    assert (row(out)["off_reason"], row(out)["failures"]) == ("failures", 20) and number < 100
    assert out.store.q("SELECT 1 FROM event_hook_deliveries WHERE status='failed'") == [], "nothing got to its last attempt"


def test_a_name_server_that_hangs_keeps_few_threads_and_costs_no_attempt(out, monkeypatch):
    release = threading.Event()

    def resolve(host, *_args, **_kwargs):
        assert release.wait(30)
        raise OSError("no such name")
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(outbound_http, "TOTAL_SECONDS", 0.05)
    monkeypatch.setattr(event_hooks, "_THREADS", threading.BoundedSemaphore(2))
    out.sender.connect = EventSender(out.store, lambda: out.engine.acc).connect
    before = threading.active_count()
    for name in "aabc":
        hook(out, f"https://{name}.example.com/", events=["contact.created"])
    person(out)
    try:
        out.flush()
        tried = [(r["attempts"], r["next_at"] - out.clock()) for r in deliveries(out)]
        assert tried == [(1, 30.0), (0, 5.0), (1, 30.0), (0, 5.0)], "one thread per host, two in all"
        assert threading.active_count() == before + 2
        assert [bool(r["last_error"]) for r in out.store.q("SELECT * FROM event_hooks")] == [True, False, True, False]
    finally:
        release.set()
    deadline = time.monotonic() + 10
    while threading.active_count() > before and time.monotonic() < deadline:
        time.sleep(0.01)
    out.clock.advance(6)
    out.flush()
    assert [r["attempts"] for r in deliveries(out)] == [1, 1, 1, 1]


def test_stopping_does_not_wait_and_leaves_the_event_for_the_next_start(out, caplog):
    hook(out, events=["contact.created"])
    person(out)
    hanging, release = threading.Event(), threading.Event()

    def hang():
        hanging.set()
        assert release.wait(20)
    out.net.connecting = hang
    thread = threading.Thread(target=out.sender.run, daemon=True)
    thread.start()
    assert hanging.wait(10)
    out.sender.stop.set()
    real, closed = out.store.tx, []

    def tx(**_):
        closed.append(1)
        raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
    out.store.tx = tx
    release.set()
    thread.join(10)
    out.store.tx = real
    assert not thread.is_alive() and closed and out.net.requests == [] and "failed" not in caplog.text
    assert [r["attempts"] for r in deliveries(out)] == [0]


# ---------------------------------------------------------------- people who are gone
def test_an_erased_person_is_not_sent(out):
    hook(out)
    person(out, "1", username="gone")
    person(out, "2")
    person(out, "3", username="hidden")
    out.sender._collect(out.clock())
    assert len(deliveries(out)) == 3
    erase_contact(out.store, "1", now=out.clock())
    assert [r["contact_id"] for r in deliveries(out)] == ["2", "3"]
    contacts.delete_contact(out.store, "3", now=out.clock())
    out.flush()
    assert [body["contact"]["id"] for body in out.net.bodies()] == ["2"]
    erase_contact(out.store, "2", now=out.clock())
    assert out.store.q("SELECT 1 FROM event_hook_deliveries") == []


def test_erased_before_collecting_and_during_a_request(out):
    hook(out)
    person(out, "1")
    erase_contact(out.store, "1", now=out.clock())
    out.flush()
    assert out.net.requests == []
    person(out, "2")
    out.net.answers["hooks.example.com"] = OutboundError("https_timeout")

    def erase_and_create():
        out.net.before = None
        erase_contact(out.store, "2", now=out.clock())
        person(out, "3")
        out.sender._collect(out.clock())

    out.net.before = erase_and_create
    out.sender.step(out.clock())
    [left] = deliveries(out)
    assert (left["contact_id"], left["attempts"]) == ("3", 0), "the row of another person is not touched"


def test_account_change_drops_deliveries_and_keeps_the_addresses(out):
    hook(out)
    person(out, "1")
    out.sender._collect(out.clock())
    person(out, "2")
    erase_account(out.store, now=out.clock())
    assert out.store.q("SELECT 1 FROM event_hook_deliveries") == []
    out.flush()
    assert out.net.requests == [] and len(list_hooks(out.store)) == 1
    person(out, "3")
    out.flush()
    assert [body["contact"]["id"] for body in out.net.bodies()] == ["3"]


def test_retention_removes_deliveries_too(out):
    hook(out)
    person(out)
    out.flush()
    forget_older(out.store, out.clock() + 1)
    assert out.store.q("SELECT 1 FROM event_hook_deliveries") == []


def test_an_answer_is_never_sent_with_the_text_of_somebody_else(out):
    """Retention deletes messages first, and SQLite gives the number of the last one to the next one."""
    hook(out, events=["answer.received"], fields=["answer"])
    contact_attributes.save_field(out.store, "tel", "Tel", "text", [], create=True)
    publish(out, question("field.tel", "text"))
    say(out, "go", "m1")
    out.clock.advance(5)
    say(out, "Paris", "m2")
    out.sender._collect(out.clock())
    number = json.loads(out.store.q1("SELECT meta FROM events WHERE type='answer_received'")[0])["message_id"]
    person(out, "777")
    for other in ("777", USER):                        # another person, then a later message of the same one
        with out.store.tx() as c:
            c.execute("DELETE FROM messages")
            inbox.record_inbound(c, other, external_id=f"later-{other}", text="My secret", now=out.clock())
            c.execute("UPDATE messages SET id=?", (number,))
            ready = out.sender._ready(c, 1, deliveries_in(c))
        assert json.loads(ready[2])["data"]["text"] is None, other
    out.flush()
    assert out.net.bodies()[0]["data"]["text"] is None and "My secret" not in repr(out.net.requests)


# ---------------------------------------------------------------- what changes while the connection is made
def test_erased_or_switched_off_while_connecting_is_not_sent(out):
    made = hook(out)
    for number, change in enumerate((
        lambda: erase_contact(out.store, "1", now=out.clock()),
        lambda: contacts.delete_contact(out.store, "2", now=out.clock()),
        lambda: update_hook(out.store, made["id"], {"active": False}),
        lambda: update_hook(out.store, made["id"], {"events": ["flow.completed"]}),
        lambda: erase_account(out.store, now=out.clock()),
        lambda: event_hooks.delete_hook(out.store, made["id"]),
    ), 1):
        with contextlib.suppress(EventHookError):
            update_hook(out.store, made["id"], {"active": True, "events": ALL})
        person(out, str(number))
        out.net.connecting = change
        assert out.sender.step(out.clock())
        out.net.connecting = None
        out.flush()
        assert out.net.requests == [] and deliveries(out) == [], number
        assert not out.store.q("SELECT 1 FROM event_hooks WHERE last_error IS NOT NULL"), "it was not a failure"


def test_ticks_secret_and_address_are_those_of_the_last_moment(out):
    made = hook(out, fields=["email"])
    person(out, email="a@b.example")
    new = {}

    def change():
        out.net.connecting = None
        update_hook(out.store, 1, {"fields": []})
        new.update(event_hooks.rotate_secret(out.store, 1))
        out.clock.advance(1)
    out.net.connecting = change
    out.flush()
    [(_, body, headers)] = out.net.requests
    assert "email" not in json.loads(body)["contact"] and new["secret"] != made["secret"]
    assert headers["X-DMTrigger-Signature"] == event_hooks.sign(new["secret"], body, int(out.clock()))
    person(out, "2")

    def move():
        out.net.connecting = None
        update_hook(out.store, 1, {"url": "https://new.example.com/"})
    out.net.connecting = move
    out.flush()
    assert [url for url, _, _ in out.net.requests] == [URL, "https://new.example.com/"], "nothing went to the old address"


@pytest.mark.parametrize("error", [None, status_error(410), OutboundError("https_timeout")])
def test_a_late_answer_does_not_touch_a_hook_that_was_set_up_again(out, error):
    hook(out, events=["contact.created"])
    person(out, "1")
    out.net.answers["hooks.example.com"] = error

    def again():
        out.net.before = None
        update_hook(out.store, 1, {"active": False})
        update_hook(out.store, 1, {"active": True})
        person(out, "2")
        out.sender._collect(out.clock())
    out.net.before = again
    out.sender.step(out.clock())
    now = row(out)
    assert (now["active"], now["failures"], now["last_error"], now["last_ok_at"]) == (1, 0, None, None)
    assert [(r["contact_id"], r["attempts"]) for r in deliveries(out)] == [("2", 0)]


def test_a_cursor_only_grows(out, monkeypatch):
    hook(out, events=["contact.created"])
    person(out, "1")
    real = out.store.q

    def slow(sql, *args):
        found = real(sql, *args)
        if "cursor<" in sql:                                # between the look at the log and the transaction
            monkeypatch.setattr(out.store, "q", real)
            update_hook(out.store, 1, {"active": False})
            person(out, "2")
            update_hook(out.store, 1, {"active": True})
        return found
    monkeypatch.setattr(out.store, "q", slow)
    out.flush()
    assert out.net.requests == [] and row(out)["cursor"] == out.store.q1("SELECT MAX(id) FROM events")[0]
    with out.store.tx() as c:
        c.execute("UPDATE event_hooks SET cursor=900, active=0")
    update_hook(out.store, 1, {"active": True})
    assert row(out)["cursor"] == 900


# ---------------------------------------------------------------- tests, rehearsal, changes
def test_a_restart_into_rehearsal_and_back_keeps_the_two_apart(out):
    def restart(dry_run):
        out.sender = EventSender(out.store, lambda: out.engine.acc, clock=out.clock, dry_run=dry_run, connect=out.net)
        out.sender.start()
    restart(False)
    hook(out, events=["contact.created"])
    person(out, "1")                                   # queued
    out.sender._collect(out.clock())
    person(out, "2")                                   # not collected yet
    restart(True)
    person(out, "3")
    out.flush()
    assert out.net.requests == []
    person(out, "4")                                   # nobody looked at the log after it
    restart(False)
    person(out, "5")
    out.flush()
    assert [body["contact"]["id"] for body in out.net.bodies()] == ["1", "2", "5"]
    person(out, "6")
    restart(False)
    out.flush()
    assert len(out.net.requests) == 4


def test_the_test_event_goes_once_also_while_off(out):
    made = hook(out, fields=["email", "phone", "answer"], active=False)
    first = queue_test(out.store, made["id"], now=out.clock())
    assert queue_test(out.store, made["id"], now=out.clock()) == first
    out.flush()
    [body] = out.net.bodies()
    assert (body["id"], body["type"]) == (first["id"], "test")
    assert set(body["contact"]) == {"id", "username", "email", "phone"} and body["data"]["text"]
    assert row(out)["last_ok_at"] == out.clock()
    out.net.answers["hooks.example.com"] = status_error(404)
    queue_test(out.store, made["id"], now=out.clock())
    out.flush()
    out.clock.advance(3600)
    out.flush()
    assert len(out.net.requests) == 2 and row(out)["failures"] == 0 and row(out)["last_status"] == 404


def test_the_answer_about_a_test_is_about_exactly_this_test(out):
    made = hook(out)
    person(out)
    test = queue_test(out.store, made["id"], now=out.clock())["id"]
    answer = event_hooks.get_test(out.store, 1, test)
    assert answer == {"id": test, "state": "waiting", "error": None}
    out.net.answers["hooks.example.com"] = status_error(500)
    out.sender.step(out.clock())
    assert out.net.bodies()[0]["type"] == "test", "the owner is waiting for it"
    out.net.answers.clear()
    out.flush()
    assert row(out)["last_ok_at"] and row(out)["last_error"] is None, "another event has arrived meanwhile"
    assert event_hooks.get_test(out.store, 1, test) == {
        "id": test, "state": "failed", "error": {"code": "https_status_error", "status": 500, "at": out.clock()}}
    second = queue_test(out.store, 1, now=out.clock())["id"]
    update_hook(out.store, 1, {"active": False})
    out.flush()
    assert event_hooks.get_test(out.store, 1, second)["state"] == "delivered"
    event = out.store.q1("SELECT public_id FROM event_hook_deliveries WHERE type<>'test'")[0]
    for hook_id, public_id in ((2, test), (1, "evt_x"), (1, event)):
        with pytest.raises(EventHookError, match="not found"):
            event_hooks.get_test(out.store, hook_id, public_id)


def test_rehearsal_sends_only_a_test(out):
    out.sender.dry_run = True
    hook(out)
    person(out, "1")
    out.flush()
    assert out.net.requests == []
    queue_test(out.store, 1, now=out.clock())
    out.flush()
    assert [body["type"] for body in out.net.bodies()] == ["test"]
    out.sender.dry_run = False
    out.flush()
    assert len(out.net.requests) == 1, "the rehearsal is not sent afterwards"


def test_a_new_address_gets_what_waits(out):
    hook(out)
    out.net.answers["hooks.example.com"] = status_error(500)
    person(out)
    out.net.before = lambda: update_hook(out.store, 1, {"url": "https://new.example.com/"})
    out.sender.step(out.clock())
    out.net.before = None
    assert row(out)["last_error"] is None
    out.flush()
    assert out.net.requests[-1][0] == "https://new.example.com/"
    assert out.net.requests[0][2]["X-DMTrigger-Event-Id"] == out.net.requests[-1][2]["X-DMTrigger-Event-Id"]


# ---------------------------------------------------------------- addresses
@pytest.mark.parametrize("url,code", [
    ("http://example.com/", "invalid_url"), ("https://example.com:8443/", "invalid_url"), ("", "invalid_url"),
    ("https://user:pw@example.com/", "invalid_url"), ("https://localhost/", "invalid_url"), (5, "invalid_url"),
    ("https://пример.рф/", "invalid_url"), ("https://[::1]/", "invalid_url"), ("https://example.com/#a", "invalid_url"),
    ("https://127.0.0.1/", "internal_url"), ("https://10.0.0.5/x", "internal_url"), ("https://192.168.1.1/", "internal_url"),
    ("https://169.254.169.254/latest", "internal_url"), ("https://127.1/", "internal_url"),
    ("https://n8n.local/hook", "internal_url"), ("https://db.internal/", "internal_url"),
])
def test_bad_and_internal_addresses_are_refused_at_once(out, monkeypatch, url, code):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("DNS was used"))
    with pytest.raises(EventHookError) as exc:
        hook(out, url)
    assert exc.value.code == code and exc.value.details[0]["path"] == "/url"


def test_a_name_that_leads_inside_is_refused_when_sending(out, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))])
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("connected"))
    out.sender.connect = EventSender(out.store, lambda: out.engine.acc).connect
    made = hook(out)
    person(out)
    out.flush()
    assert row(out)["last_error"] == "https_address_not_public" and len(deliveries(out)) == 1
    assert "SECRETKEY" not in caplog.text and made["secret"] not in caplog.text


# ---------------------------------------------------------------- the client
@pytest.fixture
def wire(monkeypatch):
    """The request as http.client would put it on the wire, and an answer to it."""
    seen = {}

    class Answer:
        status, location = 200, None

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def getheader(self, name):
            return self.location

    class Connection:
        watchdog = None

        def __init__(self, host, deadline):
            seen["host"], seen["steps"] = host, []

        def connect(self):
            seen["steps"].append("connected")

        def request(self, method, path, body, headers):
            seen.update(method=method, path=path, body=body, headers=headers)

        def getresponse(self):
            return Answer()

        def close(self):
            pass

    monkeypatch.setattr(outbound_http, "_PinnedConnection", Connection)
    seen["answer"] = Answer
    return seen


def test_client_sends_bytes_and_headers_as_they_are(wire):
    client = outbound_http.HTTPSClient.for_destination(URL)
    raw = b'{"b": 1,  "a": 2}'

    def ready():
        wire["steps"].append("asked")
        return raw, {"X-Sign": "t=1,v1=ab"}
    client.request(URL, "POST", ready, read_json=False)
    assert wire["steps"] == ["connected", "asked"], "the body is made when the connection stands"
    assert wire["body"] == raw and wire["path"] == "/catch/SECRETKEY1234"
    assert wire["headers"] == {"X-Sign": "t=1,v1=ab", "Accept": "application/json", "Connection": "close",
                               "Content-Type": "application/json"}


@pytest.mark.parametrize("headers", [{"X-A": "a\r\nHost: b"}, {"X-A": "a\n"}, {"X-A\r\n": "a"}, {"Host": "b"},
                                     {"X-A": "é"}, {"X-A": ""}])
def test_client_refuses_other_headers(wire, headers):
    with pytest.raises(OutboundError, match="invalid_https_header"):
        outbound_http.HTTPSClient.for_destination(URL).request(URL, "POST", lambda: (b"{}", headers))
    assert "method" not in wire


def test_client_sends_nothing_when_told_so_or_when_it_is_too_late(wire, monkeypatch):
    client = outbound_http.HTTPSClient.for_destination(URL)
    with pytest.raises(OutboundError, match="https_cancelled"):
        client.request(URL, "POST", lambda: None)
    monkeypatch.setattr(outbound_http, "TOTAL_SECONDS", 0.05)
    finished = threading.Event()

    def slow():
        time.sleep(0.2)
        finished.set()
        return b"{}", {}
    with pytest.raises(OutboundError, match="https_timeout"):
        outbound_http.HTTPSClient.for_destination(URL).request(URL, "POST", slow)
    assert finished.wait(5)
    time.sleep(0.1)
    assert "method" not in wire, "the attempt was already counted as failed"


def test_client_tells_the_status_and_follows_nothing(wire):
    wire["answer"].status, wire["answer"].location = 302, "https://elsewhere.example.com/"
    with pytest.raises(OutboundError) as exc:
        outbound_http.HTTPSClient.for_destination(URL).request(URL, "POST", b"{}", read_json=False)
    assert (str(exc.value), exc.value.status) == ("https_status_error", 302) and wire["host"] == "hooks.example.com"
    with pytest.raises(OutboundError, match="https_body_too_large"):
        outbound_http.HTTPSClient.for_destination(URL).request(URL, "POST", b"x" * 65537)


# ---------------------------------------------------------------- REST
@contextlib.contextmanager
def running(db, scopes=("admin",)):
    srv = make_server("127.0.0.1", 0, store=db, wake=lambda: None, origins=(), clock=Clock(1000.0),
                      routes=event_hook_routes())
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    token = create_token(db, "test-" + "-".join(scopes), list(scopes), now=10.0)["token"]

    def call(method, target=PATH, payload=None):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, target, body=None if payload is None else json.dumps(payload).encode(),
                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    try:
        yield call
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_rest_shows_the_secret_once_and_the_address_only_to_the_editor(env):
    payload = {"url": URL, "events": ["flow.completed", "contact.created"]}
    with running(env.store) as call:
        status, made = call("POST", payload=payload)
        made = made["data"]
        secret = made.pop("secret")
        assert status == 201 and len(secret) >= 43 and made.pop("url") == URL
        assert made == {"id": 1, "host": "hooks.example.com",
                        "events": ["contact.created", "flow.completed"], "fields": [], "active": True, "off_reason": None,
                        "created_at": 1000.0, "last_ok_at": None, "last_error": None, "waiting": 0, "failed": 0,
                        "dropped": 0}
        item = PATH + "/1"
        assert call("GET", item)[1]["data"] == {**made, "url": URL}
        assert call("GET") == (200, {"ok": True, "data": [made]})
        changed = call("PATCH", item, {"fields": ["email"], "active": False})[1]["data"]
        assert changed == {**made, "fields": ["email"], "active": False}
        rotated = call("POST", item + "/rotate-secret")[1]["data"]
        assert set(rotated) == {"id", "secret"} and rotated["secret"] != secret
        assert row(env)["secret"] == rotated["secret"]
        status, queued = call("POST", item + "/test")
        assert status == 202 and queued["data"]["id"].startswith("evt_")
        asked = item + "/test/" + queued["data"]["id"]
        assert call("GET", asked)[1]["data"] == {**queued["data"], "state": "waiting", "error": None}
        assert call("DELETE", item) == (200, {"ok": True, "data": {"deleted": True}})
        assert env.store.q("SELECT 1 FROM event_hook_deliveries") == []
        for method, target in (("GET", item), ("PATCH", item), ("DELETE", item), ("POST", item + "/test"),
                               ("POST", item + "/rotate-secret"), ("GET", PATH + "/abc"), ("GET", asked)):
            assert call(method, target, {"active": True} if method == "PATCH" else None)[0] == 404


def test_rest_refuses_bad_input_and_an_eleventh_address(env):
    good = {"url": URL, "events": ["contact.created"]}
    with running(env.store) as call:
        for change, path in (({"url": "https://10.0.0.1/"}, "/url"), ({"events": []}, "/events"),
                             ({"events": ["message.sent"]}, "/events"), ({"events": "contact.created"}, "/events"),
                             ({"fields": ["username"]}, "/fields"), ({"active": 1}, "/active"), ({"secret": "x"}, "/secret")):
            status, answer = call("POST", payload={**good, **change})
            assert (status, answer["error"]["details"][0]["path"]) == (422, path), change
        assert call("POST", payload={"url": URL})[0] == 422 and call("GET", PATH + "?limit=1")[0] == 422
        assert [call("POST", payload=good)[0] for _ in range(11)] == [201] * 10 + [409]
        assert call("PATCH", PATH + "/1", {})[0] == 422


def test_scopes(env):
    hook(env, "https://hooks.example.com/catch/SECRETKEY1234?pin=1234")
    with running(env.store, ("read",)) as call:
        status, answer = call("GET")
        assert status == 200 and (answer["data"][0]["id"], answer["data"][0]["host"]) == (1, "hooks.example.com")
        assert not any(part in json.dumps(answer) for part in ("SECRETKEY", "secret", "1234", "pin", "catch"))
        for method, target in (("GET", PATH + "/1"), ("POST", PATH), ("PATCH", PATH + "/1"), ("DELETE", PATH + "/1"),
                               ("POST", PATH + "/1/test"), ("POST", PATH + "/1/rotate-secret")):
            assert call(method, target, {} if method in ("POST", "PATCH") else None)[0] == 403


def test_only_the_owner_can_send_events_somewhere_else(env):
    good = {"url": URL, "events": ["contact.created"], "fields": ["email"]}
    with running(env.store, ("write",)) as call:
        assert call("POST", payload=good)[0] == 403 and list_hooks(env.store) == [] and not alerts_of(env)
        hook(env)
        before = dict(row(env))
        for method, target, body in (("PATCH", PATH + "/1", {"fields": ["phone"]}), ("DELETE", PATH + "/1", None),
                                     ("POST", PATH + "/1/rotate-secret", None)):
            assert call(method, target, body)[0] == 403
        assert dict(row(env)) == before and call("GET", PATH + "/1")[0] == 200
    env.store.q("DELETE FROM events")
    with running(env.store) as call:
        assert call("POST", payload=good)[0] == 201
    assert alerts_of(env) == ["event_hook_changed"]


def alerts_of(e):
    return [json.loads(r["meta"])["code"] for r in e.store.q("SELECT meta FROM events WHERE type='owner_alert'")]


def test_the_owner_hears_about_every_new_address_and_new_data(env):
    hook(env)
    for change, count in (({"fields": ["email"]}, 2), ({"fields": ["email"]}, 2), ({"url": URL}, 2),
                          ({"url": URL + "5"}, 3), ({"active": False}, 3), ({"events": ["contact.created"]}, 3)):
        update_hook(env.store, 1, change, now=env.clock())
        assert alerts_of(env) == ["event_hook_changed"] * count, change
    with env.store.tx() as c:
        alerts.queue_notifications(c, now=env.clock())
    assert {json.loads(job["params"])["code"] for job in env.store.q("SELECT params FROM jobs WHERE kind='owner_alert'")} \
        == {"event_hook_changed"}


def test_the_privacy_document_names_everything_that_is_sent():
    names = {"contact.created": "a new contact", "answer.received": "an answer to a question",
             "flow.completed": "a finished flow", "link.clicked": "an opened link", "payment.paid": "a payment"}
    assert set(names) == set(ALL)
    text = (DOCS.parent / "PRIVACY.md").read_text(encoding="utf-8")
    paragraph = " ".join(re.search(r"- \*\*Your own services\.\*\*.*?(?=\n- \*\*)", text, re.S)[0].split())
    for event, name in names.items():
        assert f"{name} (`{event}`" in paragraph
    for field in ("id and username of your account", "the channel", "id of the flow and of its step", "contact id",
                  "username", "id of the button", "the product", "the payment service", "the sum and the currency",
                  "email", "phone number", "text of answers"):
        assert field in paragraph, field


def test_mounted_and_described():
    routes = {(route.method, route.path) for route in event_hook_routes()}
    assert routes <= {(route.method, route.path) for route in cli._control_routes()}
    text = (DOCS / "openapi.yaml").read_text(encoding="utf-8")
    for path in {path for _, path in routes}:
        assert f"\n  {path}:\n" in text
    guide = (DOCS / "event-hooks.md").read_text(encoding="utf-8")
    assert all(f"`{name}`" in guide for name in ALL) and "dmtrigger" not in guide.replace("dmtrigger demo", "")
