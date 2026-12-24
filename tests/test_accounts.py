"""Several accounts in one panel: the list in account.toml, the shared secret, tickets and the keys they become."""
import base64
import contextlib
import dataclasses
import http.client
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import Clock

from dmtrigger import admin, api_accounts, config, panel_tickets
from dmtrigger.api import NO_KEY, APIError, Route, json_ok, make_server
from dmtrigger.api_accounts import MAX_ENTERING, STAY_S, account_routes, closing, post_notice
from dmtrigger.api_connection import _token_id
from dmtrigger.api_token_routes import token_routes
from dmtrigger.api_tokens import (
    KEEP_EXPIRED_S,
    ROLES,
    SESSION_S,
    _token_hash,
    authenticate,
    create_session,
    create_token,
    list_tokens,
    revoke_token,
)
from dmtrigger.config import Account, PanelAccount, Secrets, load_account, load_secrets
from dmtrigger.store import Store

SECRET = "5b" * 32
SHOP, TG = "https://bot.example.com/shop", "https://bot.example.com/tg"
LIST = (PanelAccount("Shop", SHOP), PanelAccount("Shop in Telegram", TG))
REFUSED = (403, "ticket_refused")


class Panel:
    """One account: its own database, its own server, and in common with the others only the secret and the clock."""

    def __init__(self, folder, name, url, clock, street, *, secret=SECRET, accounts=LIST):
        self.street = street                                # address: the panel behind it
        self.clock, self.url, self.secret = clock, url, secret
        self.acc = Account(name=name, username=name + ".store", ig_user_id="1", app_id="1", panel_url=url,
                           panel_accounts=accounts)
        self.store = Store(folder / (name + ".db"), clock=clock)
        graph = SimpleNamespace(name="telegram", title="Telegram")
        self.tell = closing(lambda: self.acc, secret, post=self.post)
        self.server = make_server("127.0.0.1", 0, store=self.store, wake=lambda: None, clock=clock, routes=(
            *account_routes(lambda: self.acc, graph, secret), *token_routes(self.tell)))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def post(self, url, notice):
        """The real request, but to the local port that stands behind this address."""
        behind = self.street.get(url)
        return behind is not None and post_notice(f"http://127.0.0.1:{behind.server.server_address[1]}", notice)

    def key(self, scope="admin", shared=True):
        return create_token(self.store, "Ann", [scope], now=self.clock(), shared=shared)["token"]

    def ask(self, key, method, path, payload=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            body = payload if payload is None or isinstance(payload, bytes) else json.dumps(payload).encode()
            connection.request(method, "/api/v1" + path, body, {"Authorization": f"Bearer {key}"} if key else {})
            answer = connection.getresponse()
            data = json.loads(answer.read())
            return answer.status, data["data"] if data["ok"] else data["error"]["code"]
        finally:
            connection.close()

    def ticket(self, key, url=TG):
        status, data = self.ask(key, "POST", "/accounts/ticket", {"url": url})
        assert status == 200, data
        return data["ticket"]

    def enter(self, ticket, key=None):
        return self.ask(key, "POST", "/accounts/enter", {"ticket": ticket})

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.store.close()


@pytest.fixture
def panels(tmp_path):
    clock, made, street = Clock(), [], {}

    def panel(name, url, **how):
        made.append(Panel(tmp_path, name, url, clock, street, **how))
        return made[-1]

    shop, tg = panel("shop", SHOP), panel("tg", TG)
    street.update({SHOP: shop, TG: tg})
    yield SimpleNamespace(clock=clock, make=panel, street=street, shop=shop, tg=tg)
    for each in made:
        each.close()


def forge(secret=SECRET, version="v1", **said):
    """A ticket with other content, signed properly."""
    payload = base64.urlsafe_b64encode(json.dumps(said).encode()).decode().rstrip("=")
    signed = f"{version}.{payload}"
    return f"{signed}.{panel_tickets._signature(secret, signed)}"


@pytest.mark.parametrize("scope", ROLES)
def test_a_shared_key_opens_the_other_account_in_the_same_role(panels, scope):
    key = panels.shop.key(scope)
    status, session = panels.tg.enter(panels.shop.ticket(key))
    assert status == 200 and session["expires_at"] == panels.clock() + SESSION_S
    assert panels.tg.ask(session["token"], "GET", "/me") == (200, {"name": "Ann", "role": ROLES[scope]})
    # The key itself stays unknown there, and the new one is unknown here.
    assert panels.tg.ask(key, "GET", "/me")[0] == panels.shop.ask(session["token"], "GET", "/me")[0] == 401
    record = list_tokens(panels.tg.store, now=panels.clock())[0]
    assert (record["signed_in_from"], record["shared"], record["scopes"]) == ("Shop", False, [scope])


def test_the_list_names_this_account_and_the_others(panels):
    key = panels.shop.key("read")
    assert panels.shop.ask(key, "GET", "/accounts") == (200, {
        "current": {"name": "Shop", "url": SHOP, "channel": "telegram", "title": "Telegram"},
        "accounts": [{"name": "Shop in Telegram", "url": TG}],
        "can_share": True, "shared": True, "signed_in_from": None})
    assert panels.shop.ask(panels.shop.key(shared=False), "GET", "/accounts")[1]["shared"] is False
    assert panels.shop.ask(None, "GET", "/accounts")[0] == 401

    alone = panels.make("alone", "", accounts=())
    data = alone.ask(alone.key(), "GET", "/accounts")[1]
    assert data["accounts"] == [] and not data["can_share"]
    assert data["current"] == {"name": "@alone.store", "url": None, "channel": "telegram", "title": "Telegram"}


def test_only_a_shared_key_gets_a_ticket_and_only_for_the_list(panels):
    ask = panels.shop.ask
    assert ask(panels.shop.key(shared=False), "POST", "/accounts/ticket", {"url": TG}) == (403, "not_shared")
    key = panels.shop.key()
    for url in ("https://evil.example/", TG + "/", SHOP, ""):
        assert ask(key, "POST", "/accounts/ticket", {"url": url}) == (422, "unknown_account")
    for body in ({}, {"url": 1}, {"url": TG, "role": "owner"}, [TG]):
        assert ask(key, "POST", "/accounts/ticket", body) == (422, "invalid_request")
    assert ask(None, "POST", "/accounts/ticket", {"url": TG})[0] == 401

    poor = panels.make("poor", SHOP, secret="")
    assert poor.ask(poor.key(), "GET", "/accounts")[1]["shared"] is False
    assert poor.ask(poor.key(), "POST", "/accounts/ticket", {"url": TG}) == (409, "no_panel_secret")


def test_a_ticket_works_once_and_for_a_minute(panels):
    key = panels.shop.key()
    ticket = panels.shop.ticket(key)
    assert panels.tg.enter(ticket)[0] == 200
    assert panels.tg.enter(ticket) == REFUSED
    late = panels.shop.ticket(key)
    panels.clock.t += panel_tickets.TICKET_S
    assert panels.tg.enter(late) == REFUSED
    assert len(list_tokens(panels.tg.store, now=panels.clock())) == 1


def test_the_clock_of_the_other_computer_may_lead_a_little(panels, caplog):
    def ticket(lead):
        return panel_tickets.issue(SECRET, issuer=SHOP, key=1, audience=TG, name="Ann", role="viewer",
                                   now=panels.clock() + lead)

    ahead = ticket(20)
    assert panels.tg.enter(ahead)[0] == 200
    panels.clock.t += panel_tickets.TICKET_S + 19               # as long as it could be valid it stays used
    assert panels.tg.enter(ahead) == REFUSED and "used before" in caplog.text
    panels.tg.enter(ticket(0))                                  # cleans up
    assert panels.tg.enter(ahead) == REFUSED
    assert KEEP_EXPIRED_S >= panel_tickets.TICKET_S + panel_tickets.CLOCK_SKEW_S
    caplog.clear()
    assert panels.tg.enter(ticket(40)) == REFUSED and "the clocks of the two panels differ" in caplog.text
    caplog.clear()
    assert panels.tg.enter(ticket(-panel_tickets.TICKET_S)) == REFUSED and "expired" in caplog.text


def test_two_browsers_with_one_ticket(panels):
    ticket, answers = panels.shop.ticket(panels.shop.key()), []
    threads = [threading.Thread(target=lambda: answers.append(panels.tg.enter(ticket)[0])) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert answers.count(200) == 1 and len(list_tokens(panels.tg.store, now=panels.clock())) == 1


def test_a_ticket_opens_only_the_panel_it_was_made_for(panels):
    third = panels.make("third", "https://bot.example.com/third")
    ticket = panels.shop.ticket(panels.shop.key())
    assert third.enter(ticket) == panels.shop.enter(ticket) == REFUSED
    assert panels.tg.enter(ticket)[0] == 200


def test_every_bad_ticket_gets_the_same_answer(panels, caplog):
    caplog.set_level(logging.INFO)
    now = panels.clock()
    good = {"issuer": SHOP, "key": 1, "audience": TG, "name": "Ann", "role": "owner", "exp": now + 60, "nonce": "n" * 22}
    signed, _, signature = panels.shop.ticket(panels.shop.key("read")).rpartition(".")
    owner = base64.urlsafe_b64encode(json.dumps(good).encode()).decode().rstrip("=")
    bad = [
        forge(secret="6c" * 32, **good), forge(secret="", **good), forge(version="v2", **good),
        f"v1.{owner}.{signature}", f"{signed}A.{signature}", f"{signed}.{signature[:-2]}", f"{signed}.", signed,
        forge(**{**good, "exp": now}), forge(**{**good, "exp": now + 3600}), forge(**{**good, "exp": "soon"}),
        forge(**{**good, "audience": SHOP}), forge(**{**good, "role": "root"}), forge(**{**good, "name": "x\n"}),
        forge(**{key: value for key, value in good.items() if key != "nonce"}),
        forge(**{**good, "issuer": "https://evil.example"}), forge(**{**good, "issuer": TG}),
        forge(version="closed1", **good), panel_tickets.notice(SECRET, issuer=SHOP, key=1, audience=TG, now=now),
        *(forge(**{**good, "key": key}) for key in (None, "1", True, 0, -1, 1 << 63)),
        "", ".", "..", "v1..", "я" * 10, "a" * 5000, None, 7, {"a": 1},
    ]
    for ticket in bad:
        assert panels.tg.enter(ticket) == REFUSED, ticket
    for body in (None, b"{", b"[]", b"\xff", {"ticket": bad[0], "more": 1}, {}):
        assert panels.tg.ask(None, "POST", "/accounts/enter", body) == REFUSED
    assert list_tokens(panels.tg.store, now=now) == []
    assert panels.tg.enter(forge(**good))[0] == 200               # nothing but the changes above was wrong
    assert SECRET not in caplog.text and signature not in caplog.text and owner not in caplog.text


@pytest.mark.parametrize("how", [{"secret": ""}, {"secret": "6c" * 32}])
def test_without_the_same_secret_nobody_comes_in(panels, how):
    other = panels.make("other", TG, **how)
    assert other.enter(panels.shop.ticket(panels.shop.key())) == REFUSED
    assert other.enter(forge(secret=how["secret"], issuer=SHOP, key=1, audience=TG, name="Ann", role="owner",
                             exp=panels.clock() + 60, nonce="n"))[0] == (200 if how["secret"] else 403)


def test_nobody_comes_in_without_a_list_or_from_an_account_outside_it(panels, caplog):
    lonely = panels.make("lonely", TG, accounts=())
    assert lonely.enter(panels.shop.ticket(panels.shop.key())) == REFUSED
    third = panels.make("third", "https://bot.example.com/third")      # it lists this account, which does not list it
    assert panels.tg.enter(third.ticket(third.key())) == REFUSED
    assert caplog.text.count("not in the list of this one") == 2
    assert not list_tokens(lonely.store) and not list_tokens(panels.tg.store)


def walk(panels, key):
    return panels.tg.enter(panels.shop.ticket(key))[1]["token"]


def key_id(panel, key):
    return panel.store.q1("SELECT id FROM api_tokens WHERE token_hash=?", (_token_hash(key),))[0]


def test_closing_a_shared_key_ends_what_it_opened_elsewhere(panels):
    owner, lost, other = panels.shop.key(), panels.shop.key(), panels.shop.key("read")
    first, second, stays, own = walk(panels, lost), walk(panels, lost), walk(panels, other), panels.tg.key()
    on_its_way = panels.shop.ticket(lost)
    path = f"/tokens/{key_id(panels.shop, lost)}"
    assert panels.shop.ask(owner, "DELETE", path) == (200, {"deleted": True})
    assert [panels.tg.ask(k, "GET", "/me")[0] for k in (first, second, stays, own)] == [401, 401, 200, 200]
    assert panels.tg.enter(on_its_way) == REFUSED
    assert panels.tg.enter(panels.shop.ticket(other))[0] == 200
    # On the server the same happens.
    request = {"cmd": "token.revoke", "token_id": str(key_id(panels.shop, other))}
    assert admin.dispatch(panels.shop.store, request, panels.clock(), tell=panels.shop.tell) == {"deleted": True}
    assert panels.tg.ask(stays, "GET", "/me")[0] == 401


def test_an_account_that_does_not_answer_is_named_and_told_later(panels):
    owner, lost = panels.shop.key(), panels.shop.key()
    session, closed_at = walk(panels, lost), panels.clock()
    path = f"/tokens/{key_id(panels.shop, lost)}"
    panels.street.clear()
    missing = {"accounts": ["Shop in Telegram"], "until": closed_at + STAY_S}
    assert panels.shop.ask(owner, "DELETE", path) == (200, {"deleted": True, "open_elsewhere": missing})
    assert panels.shop.ask(lost, "GET", "/me")[0] == 401 and panels.tg.ask(session, "GET", "/me")[0] == 200
    panels.clock.t += 60
    assert panels.shop.ask(owner, "DELETE", path) == (200, {"deleted": False, "open_elsewhere": missing})
    panels.street[TG] = panels.tg
    assert panels.shop.ask(owner, "DELETE", path) == (200, {"deleted": False})
    assert panels.tg.ask(session, "GET", "/me")[0] == 401


def test_only_a_closed_shared_key_is_told_about_and_not_for_ever(panels):
    asked, owner = [], panels.shop.key()
    tell = closing(lambda: panels.shop.acc, SECRET, post=lambda url, notice: asked.append(url))
    plain, shared = (key_id(panels.shop, panels.shop.key(shared=mark)) for mark in (False, True))
    assert tell(panels.shop.store, shared, panels.clock()) is None              # still open
    for each in (plain, shared):
        revoke_token(panels.shop.store, each, now=panels.clock())
    assert tell(panels.shop.store, plain, panels.clock()) is None and asked == []
    assert tell(panels.shop.store, shared, panels.clock())["accounts"] == ["Shop in Telegram"] and asked == [TG]
    assert tell(panels.shop.store, shared, panels.clock() + STAY_S) is None and asked == [TG]
    assert panels.shop.ask(owner, "GET", "/me")[0] == 200


def test_nobody_waits_long_for_an_account_that_hangs(panels, monkeypatch):
    monkeypatch.setattr(api_accounts, "TELL_S", 0.2)
    go_on = threading.Event()
    tell = closing(lambda: panels.shop.acc, SECRET, post=lambda url, notice: go_on.wait(10))
    lost = key_id(panels.shop, panels.shop.key())
    revoke_token(panels.shop.store, lost, now=panels.clock())
    started = time.monotonic()
    assert tell(panels.shop.store, lost, panels.clock())["accounts"] and time.monotonic() - started < 3
    go_on.set()


def test_only_a_notice_of_an_account_in_the_list_closes_sessions(panels):
    key = panels.shop.key()
    session, now = walk(panels, key), panels.clock()
    good = {"issuer": SHOP, "key": 1, "audience": TG, "exp": now + 60}
    ticket = panels.shop.ticket(key)
    bad = [forge(**good), ticket, forge(version="closed1", secret="6c" * 32, **good), "", None, 7,
           *(forge(version="closed1", **{**good, **other}) for other in (
               {"issuer": TG}, {"issuer": "https://evil.example"}, {"audience": SHOP}, {"key": "1"}, {"exp": now}))]
    for notice in bad:
        assert panels.tg.ask(None, "POST", "/accounts/closed", {"notice": notice}) == (403, "notice_refused"), notice
    assert panels.tg.ask(None, "POST", "/accounts/closed", {"ticket": ticket}) == (403, "notice_refused")
    assert panels.tg.ask(session, "GET", "/me")[0] == 200
    # The same number from another account, or another key of this one, is somebody else.
    assert panels.tg.ask(None, "POST", "/accounts/closed", {"notice": forge(version="closed1", **{**good, "key": 2})})[0] == 200
    assert panels.tg.ask(session, "GET", "/me")[0] == 200
    assert panels.tg.ask(None, "POST", "/accounts/closed", {"notice": forge(version="closed1", **good)})[0] == 200
    assert panels.tg.ask(session, "GET", "/me")[0] == 401


@pytest.mark.parametrize("status, body, taken", [
    (200, b'{"ok":true,"data":{"closed":true}}', True), (200, b"<html>", False), (200, b"[]", False),
    (200, b'{"ok":true,"data":{}}', False), (403, b'{"data":{"closed":true}}', False), (302, b"", False)])
def test_only_a_clear_yes_counts_as_told(status, body, taken):
    seen = []

    class Answer(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(status)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Answer)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/shop"
    try:
        assert post_notice(url, "x") is taken
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert seen == [("/shop/api/v1/accounts/closed", {"notice": "x"})]
    assert post_notice(url, "x") is False                                      # nobody there any more


def test_a_session_cannot_create_keys_or_go_further(panels):
    session = panels.tg.enter(panels.shop.ticket(panels.shop.key()))[1]["token"]
    ask = panels.tg.ask
    for body in ({"name": "x", "scopes": ["read"]}, {"name": "x", "scopes": ["admin"], "shared": True}):
        assert ask(session, "POST", "/tokens", body) == (403, "session_key")
    assert ask(session, "POST", "/accounts/ticket", {"url": SHOP}) == (403, "not_shared")
    assert ask(session, "GET", "/accounts")[1]["signed_in_from"] == "Shop"
    # It is in the list of keys and closes like the others.
    record = ask(session, "GET", "/tokens")[1][0]
    assert ask(panels.tg.key(), "DELETE", f"/tokens/{record['id']}") == (200, {"deleted": True})
    assert ask(session, "GET", "/me")[0] == 401


def test_a_session_ends_after_twelve_hours_and_leaves_nothing(panels):
    key = panels.shop.key("read")
    session = panels.tg.enter(panels.shop.ticket(key))[1]["token"]
    panels.clock.t += SESSION_S - 1
    assert panels.tg.ask(session, "GET", "/me")[0] == 200
    assert panels.tg.ask(session, "GET", "/tokens") == (403, "forbidden")
    panels.clock.t += 1
    for path in ("/me", "/tokens"):
        assert panels.tg.ask(session, "GET", path) == (401, "unauthorized")
    assert not authenticate(panels.tg.store, "Bearer " + session, "read", now=panels.clock())
    assert panels.tg.ask(panels.tg.key(shared=False), "GET", "/tokens")[1][0]["name"] == "Ann"
    assert [record["signed_in_from"] for record in list_tokens(panels.tg.store, now=panels.clock())] == [None]
    panels.clock.t += KEEP_EXPIRED_S + 1
    panels.tg.enter(panels.shop.ticket(key))
    assert panels.tg.store.q1("SELECT COUNT(*) FROM api_tokens WHERE issuer IS NOT NULL")[0] == 1
    assert panels.tg.store.q1("SELECT COUNT(*) FROM used_tickets")[0] == 1


def test_coming_again_ends_the_earlier_session_of_the_same_tab(panels):
    key, own = panels.shop.key(), panels.tg.key()
    first = panels.tg.enter(panels.shop.ticket(key))[1]["token"]
    assert panels.tg.enter("bad", first) == REFUSED and panels.tg.ask(first, "GET", "/me")[0] == 200
    second = panels.tg.enter(panels.shop.ticket(key), first)[1]["token"]
    third = panels.tg.enter(panels.shop.ticket(key), own)[1]["token"]
    assert [panels.tg.ask(k, "GET", "/me")[0] for k in (first, second, third, own)] == [401, 200, 200, 200]
    assert len(list_tokens(panels.tg.store, now=panels.clock())) == 3


def test_a_session_that_ends_while_its_request_starts_is_refused(panels, monkeypatch):
    session = panels.tg.enter(panels.shop.ticket(panels.shop.key()))[1]["token"]
    store, bearer = panels.tg.store, "Bearer " + session
    read = store.q1

    def ended_after_the_read(sql, args=()):
        row = read(sql, args)
        with store.tx() as c:
            c.execute("UPDATE api_tokens SET expires_at=? WHERE issuer IS NOT NULL", (panels.clock(),))
        return row

    monkeypatch.setattr(store, "q1", ended_after_the_read)
    assert not authenticate(store, bearer, "read", now=panels.clock())
    monkeypatch.undo()
    assert store.q1("SELECT last_used_at FROM api_tokens")[0] is None
    with pytest.raises(APIError) as caught:         # and a sign-in with Meta cannot be bound to it any more
        _token_id(SimpleNamespace(store=store, headers={"Authorization": bearer}, now=panels.clock()))
    assert caught.value.status == 401


def test_a_session_closes_sessions_but_no_key_of_the_account(panels):
    owner, key = panels.tg.key(shared=False), panels.shop.key()
    first, second = (panels.tg.enter(panels.shop.ticket(key))[1]["token"] for _ in range(2))
    ask = panels.tg.ask
    ids = {record["signed_in_from"]: record["id"] for record in ask(first, "GET", "/tokens")[1]}
    assert ask(first, "DELETE", f"/tokens/{ids.pop(None)}") == (403, "session_key")
    assert ask(owner, "GET", "/me")[0] == 200
    assert ask(first, "DELETE", f"/tokens/{ids.popitem()[1]}") == (200, {"deleted": True})
    assert ask(second, "GET", "/me")[0] == 401


def test_a_session_closes_only_the_sessions_of_its_own_key(panels):
    def issued(url, key):
        return create_session(panels.tg.store, name="Ann", role="owner", issuer=url, issuer_url=url, issuer_key=key,
                              nonce=f"{url} {key} {panels.clock()}", ticket_expires_at=panels.clock() + 60, now=panels.clock())

    ask, other_url = panels.tg.ask, "https://bot.example.com/third"
    caller = issued(SHOP, 1)["token"]
    panels.clock.advance(1)
    own, other_key, other_account = issued(SHOP, 1), issued(SHOP, 2), issued(other_url, 1)
    for foreign in (other_key, other_account):
        assert ask(caller, "DELETE", f"/tokens/{foreign['record']['id']}") == (403, "foreign_session")
        assert ask(foreign["token"], "GET", "/me")[0] == 200
    assert ask(caller, "DELETE", f"/tokens/{own['record']['id']}") == (200, {"deleted": True})
    owner = panels.tg.key()
    for foreign in (other_key, other_account):
        assert ask(owner, "DELETE", f"/tokens/{foreign['record']['id']}")[1]["deleted"] is True
        assert ask(foreign["token"], "GET", "/me")[0] == 401


def test_the_last_owner_key_closes_only_on_the_server(panels):
    ask, first, second = panels.shop.ask, panels.shop.key(), panels.shop.key(shared=False)
    panels.shop.key("write")
    panels.shop.enter(panels.tg.ticket(panels.tg.key(), SHOP))          # an owner too, but only until tonight
    one, two = [record["id"] for record in ask(first, "GET", "/tokens")[1] if record["scopes"] == ["admin"]][:2]
    assert ask(second, "DELETE", f"/tokens/{one}")[1]["deleted"] is True
    assert ask(second, "DELETE", f"/tokens/{two}") == (409, "last_owner_key")
    assert ask(second, "GET", "/me")[0] == 200
    assert admin.dispatch(panels.shop.store, {"cmd": "token.revoke", "token_id": str(two)}, panels.clock())["deleted"]
    assert ask(second, "GET", "/me")[0] == 401


def test_two_owners_who_close_each_other_leave_one(panels):
    keys, answers = [panels.shop.key(shared=False) for _ in range(2)], []
    ids = [record["id"] for record in list_tokens(panels.shop.store, now=panels.clock())]
    threads = [threading.Thread(target=lambda k=k, i=i: answers.append(panels.shop.ask(k, "DELETE", f"/tokens/{i}")[0]))
               for k, i in zip(keys, reversed(ids))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert answers.count(200) == 1 and [r["revoked_at"] for r in list_tokens(panels.shop.store)].count(None) == 1


def test_only_a_shared_owner_key_creates_a_shared_key(panels):
    ask = panels.shop.ask
    body = {"name": "Phone", "scopes": ["operator"], "shared": True}
    assert ask(panels.shop.key("write"), "POST", "/tokens", body) == (403, "forbidden")
    owner = panels.shop.key(shared=False)
    assert ask(owner, "POST", "/tokens", body) == (403, "not_shared")
    assert ask(owner, "POST", "/tokens", {**body, "shared": False})[0] == 201
    # The first one is made on the server.
    request = {"cmd": "token.create", "name": "Me", "scopes": ["admin"]}
    made = admin.dispatch(panels.shop.store, {**request, "shared": True}, panels.clock())
    assert made["record"]["shared"] and not admin.dispatch(panels.shop.store, request, panels.clock())["record"]["shared"]
    with pytest.raises(admin.AdminError):
        admin.dispatch(panels.shop.store, {**request, "shared": "yes"}, panels.clock())
    owner = made["token"]
    assert ask(owner, "POST", "/tokens", body)[1]["record"]["shared"] is True
    assert ask(owner, "POST", "/tokens", {**body, "shared": 1}) == (422, "invalid_token")
    assert ask(owner, "POST", "/tokens", {"name": "x", "scopes": ["read"]})[1]["record"]["shared"] is False


def test_strangers_do_not_take_all_connections(panels, monkeypatch):
    started, go_on = threading.Semaphore(0), threading.Event()
    real = panel_tickets.check

    def slow(*args, **how):
        started.release()
        go_on.wait(10)
        return real(*args, **how)

    monkeypatch.setattr(panel_tickets, "check", slow)
    threads = [threading.Thread(target=panels.tg.enter, args=("x",)) for _ in range(MAX_ENTERING)]
    for thread in threads:
        thread.start()
    for _ in threads:
        assert started.acquire(timeout=5)
    assert panels.tg.enter("x") == (503, "service_unavailable")
    go_on.set()
    for thread in threads:
        thread.join(10)
    assert panels.tg.enter("x") == REFUSED


def test_no_other_route_can_do_without_a_key(panels):
    for method, path in (("GET", "/api/v1/accounts/enter"), ("POST", "/api/v1/tokens"), ("POST", "/api/v1/accounts")):
        with pytest.raises(ValueError):
            make_server("127.0.0.1", 0, store=panels.shop.store, wake=lambda: None,
                        routes=(Route(method, path, NO_KEY, lambda req: json_ok(1)),))


# ---- settings

BASE = 'name = "shop"\napp_id = "12345678901"\nlogin = "instagram"\npanel_url = "https://Bot.Example.com:443/shop/"\n'


def settings(tmp_path, text, base=BASE):
    path = tmp_path / "account.toml"
    path.write_text(base + text, encoding="utf-8")
    return load_account(path)


def test_the_list_in_account_toml(tmp_path):
    assert settings(tmp_path, "").panel_accounts == ()
    found = settings(tmp_path, '[panel]\naccounts = [{name = "Shop", url = "https://bot.example.com/shop"}, '
                               '{name = "TG", url = "https://BOT.example.com/tg/"}, '
                               '{name = "Here", url = "http://127.0.0.1:8712"}]')
    assert [account.url for account in found.panel_accounts] == [SHOP, TG, "http://127.0.0.1:8712"]


@pytest.mark.parametrize("text", [
    "panel = 1", "[panel]\nother = 1", "[panel]\naccounts = 1", '[panel]\naccounts = ["x"]',
    *(f"[panel]\naccounts = [{entry}]" for entry in (
        '{name = "x"}', '{name = "", url = "https://a.example"}', '{name = 1, url = "https://a.example"}',
        '{name = "x", url = "http://a.example"}', '{name = "x", url = "https://a.example/?q=1"}',
        '{name = "x", url = "https://u:p@a.example"}', '{name = "x", url = "javascript:alert(1)"}',
        '{name = "x", url = "http://127.0.0.1.evil.example"}', '{name = "x", url = "https://a.example", more = 1}',
        '{name = "x", url = "https://a.example"}, {name = "y", url = "https://a.example/"}')),
])
def test_a_bad_list_stops_the_start(tmp_path, text):
    with pytest.raises(ValueError):
        settings(tmp_path, text)


def test_the_list_needs_the_own_address(tmp_path):
    text = '[panel]\naccounts = [{name = "x", url = "https://a.example"}]'
    with pytest.raises(ValueError, match="needs panel_url"):
        settings(tmp_path, text, base='name = "shop"\napp_id = "12345678901"\nlogin = "instagram"\n')
    with pytest.raises(ValueError, match="https"):
        settings(tmp_path, text, base='name = "shop"\napp_id = "12345678901"\nlogin = "instagram"\n'
                                      'panel_url = "http://bot.example.com"\n')


def test_the_secret_is_optional_long_and_never_shown(tmp_path):
    for name in ("access_token", "app_secret", "verify_token"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert load_secrets(str(tmp_path)).panel_secret == ""
    (tmp_path / "panel_secret").touch(0o600)
    assert load_secrets(str(tmp_path)).panel_secret == ""                  # the placeholder of deploy/install.sh
    for good in ("ab" * 32, "x" * 32):
        (tmp_path / "panel_secret").write_text(good + "\n", encoding="utf-8")
        found = load_secrets(str(tmp_path))
        assert found.panel_secret == good and good not in repr(found) + str(dataclasses.replace(found))
    for bad in ("ab" * 16, "x" * 31):
        (tmp_path / "panel_secret").write_text(bad, encoding="utf-8")
        with pytest.raises(RuntimeError) as caught:
            load_secrets(str(tmp_path))
        assert bad not in str(caught.value)
    assert Secrets("a", "b", "c").panel_secret == ""


def test_a_secret_that_others_can_open_stops_the_start(tmp_path, monkeypatch):
    for name in ("access_token", "app_secret", "verify_token", "panel_secret"):
        (tmp_path / name).write_text("5b" * 32, encoding="utf-8")
    (tmp_path / "panel_secret").chmod(0o666)
    monkeypatch.setattr(config, "os", SimpleNamespace(name="posix", environ={"CREDENTIALS_DIRECTORY": str(tmp_path)}))
    assert load_secrets().panel_secret == SECRET                            # systemd sees to it there
    config.os.environ = {}
    with pytest.raises(RuntimeError, match="chmod 600"):
        load_secrets(str(tmp_path))
    config.os.name = "nt"                                                   # these bits mean nothing there
    assert load_secrets(str(tmp_path)).panel_secret == SECRET


@pytest.mark.parametrize("mode, refused", [(0o600, False), (0o400, False), (0o640, False), (0o644, True), (0o602, True),
                                           (0o660, True)])
def test_which_permissions_are_too_open(monkeypatch, mode, refused):
    monkeypatch.setattr(config, "os", SimpleNamespace(name="posix"))
    file = SimpleNamespace(name="panel_secret", stat=lambda: SimpleNamespace(st_mode=0o100000 | mode))
    with pytest.raises(RuntimeError) if refused else contextlib.nullcontext():
        config._check_private(file)


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a shell")
def test_install_gives_the_unit_a_file_for_every_credential(tmp_path):
    """LoadCredential stops a service without the file, also the services that this run does not install."""
    root = Path(__file__).parent.parent
    release, etc, tools = (tmp_path / name for name in ("release", "etc/dmtrigger", "tools"))
    for folder in ("src", "deploy", "accounts/new"):
        (release / folder).mkdir(parents=True)
    (release / "accounts/new/account.toml").write_text('channel = "web"\n', encoding="utf-8")
    for name in ("dmtrigger-run", "dmtrigger@.service", "install.sh"):
        shutil.copy(root / "deploy" / name, release / "deploy" / name)
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    (etc / "secrets/old").mkdir(parents=True)
    (etc / "secrets/kept").mkdir()
    (etc / "secrets/new").mkdir(mode=0o700)
    (etc / "secrets/kept/panel_secret").write_text(SECRET, encoding="utf-8")
    tools.mkdir()
    for name in ("systemctl", "sleep"):
        (tools / name).write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        (tools / name).chmod(0o755)
    if os.name == "nt":                                                       # no POSIX modes to look at
        (tools / "find").write_text('#!/bin/sh\ncase "$*" in *-perm*) ;; *) exec /usr/bin/find "$@";; esac\n',
                                    encoding="utf-8", newline="\n")
    done = subprocess.run(["sh", "-c", 'cd "$1" && PATH="$PWD:$PATH" sh "$2" new', "sh", tools.as_posix(),
                           (release / "deploy/install.sh").as_posix()], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "DESTDIR": tmp_path.as_posix()})
    assert done.returncode == 0, done.stderr
    unit = (root / "deploy/dmtrigger@.service").read_text(encoding="utf-8")
    wanted = {line.split("=")[1].split(":")[0] for line in unit.splitlines() if line.startswith("LoadCredential=")}
    assert "panel_secret" in wanted and wanted == {path.name for path in (etc / "secrets/new").iterdir()}
    assert (etc / "secrets/old/panel_secret").read_text(encoding="utf-8") == ""
    assert (etc / "secrets/kept/panel_secret").read_text(encoding="utf-8") == SECRET
