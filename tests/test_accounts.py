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
from urllib.parse import quote

import pytest
from conftest import Clock

from dmtrigger import admin, api_accounts, config, panel_tickets
from dmtrigger.api import NO_KEY, APIError, Route, json_ok, make_server
from dmtrigger.api_accounts import MAX_ENTERING, STAY_S, account_routes, ask_photo, ask_ticket, closing, known_panels, post_notice
from dmtrigger.api_connection import _token_id
from dmtrigger.api_flows import flow_routes
from dmtrigger.api_token_routes import MAX_ACCOUNTS, token_routes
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
from dmtrigger.config import PANEL_ADDRESS_MAX, Account, PanelAccount, Secrets, load_account, load_secrets
from dmtrigger.store import Store

SECRET = "5b" * 32
SHOP, TG = "https://bot.example.com/shop", "https://bot.example.com/tg"
THIRD = "https://bot.example.com/third"
LIST = (PanelAccount("Shop", SHOP), PanelAccount("Shop in Telegram", TG))
THREE = (*LIST, PanelAccount("Third", THIRD))
REFUSED = (403, "ticket_refused")


class Panel:
    """One account: its own database, its own server, and in common with the others only the secret and the clock."""

    def __init__(self, folder, name, url, clock, street, *, secret=SECRET, accounts=LIST):
        self.street = street                                # address: the panel behind it
        self.clock, self.url, self.secret = clock, url, secret
        self.photo = f"data:image/jpeg;base64,{name}"
        self.acc = Account(name=name, username=name + ".store", ig_user_id="1", app_id="1", panel_url=url,
                           panel_accounts=accounts)
        self.store = Store(folder / (name + ".db"), clock=clock)
        graph = SimpleNamespace(name="telegram", title="Telegram")
        self.tell = closing(lambda: self.acc, secret, post=self.post)
        self.server = make_server("127.0.0.1", 0, store=self.store, wake=lambda: None, clock=clock, routes=(
            *account_routes(lambda: self.acc, graph, secret, lambda: {"photo": self.photo}, self.photo_of,
                            self.ticket_of), *token_routes(self.tell, known_panels(lambda: self.acc)),
            *flow_routes()))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def post(self, url, notice):
        """The real request, but to the local port that stands behind this address."""
        behind = self.street.get(url)
        return behind is not None and post_notice(f"http://127.0.0.1:{behind.server.server_address[1]}", notice)

    def photo_of(self, url, notice):
        behind = self.street.get(url)
        return behind and ask_photo(f"http://127.0.0.1:{behind.server.server_address[1]}", notice)

    def ticket_of(self, url, key, audience):
        behind = self.street.get(url)
        return ask_ticket(f"http://127.0.0.1:{behind.server.server_address[1]}", key, audience) if behind else (False, None)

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


def test_a_shared_agent_key_stays_an_agent_in_the_other_account(panels):
    status, session = panels.tg.enter(panels.shop.ticket(panels.shop.key("draft")))
    assert status == 200
    assert panels.tg.ask(session["token"], "GET", "/me") == (200, {"name": "Ann", "role": "agent"})
    assert panels.tg.ask(session["token"], "POST", "/flows/flow/publish") == (403, "forbidden")
    assert list_tokens(panels.tg.store, now=panels.clock())[0]["scopes"] == ["draft"]


def test_the_list_names_this_account_and_the_others(panels):
    key = panels.shop.key("read")
    assert panels.shop.ask(key, "GET", "/accounts") == (200, {
        "current": {"id": "bot.example.com/shop", "name": "Shop", "url": SHOP, "channel": "telegram", "title": "Telegram"},
        "accounts": [{"id": "bot.example.com/tg", "name": "Shop in Telegram", "url": TG}],
        "can_share": True, "shared": True, "limited": False, "signed_in_from": None,
        "can_add": False, "wanted": [], "profile": None})
    assert panels.shop.ask(panels.shop.key(shared=False), "GET", "/accounts")[1]["shared"] is False
    assert panels.shop.ask(None, "GET", "/accounts")[0] == 401

    alone = panels.make("alone", "", accounts=())
    data = alone.ask(alone.key(), "GET", "/accounts")[1]
    assert data["accounts"] == [] and not data["can_share"]
    assert data["current"] == {"id": "local", "name": "@alone.store", "url": None, "channel": "telegram",
                               "title": "Telegram"}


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
        *(forge(**{**good, "accounts": value}) for value in ("all", 1, True, {}, [1], [None], [TG, 5])),
        "", ".", "..", "v1..", "я" * 10, "a" * (panel_tickets.MAX_LEN + 1), None, 7, {"a": 1},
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


def test_the_photo_of_another_account_comes_from_its_own_panel(panels):
    where, key = "/accounts/photo?url=" + quote(TG, safe=""), panels.shop.key("read")
    assert panels.shop.ask(key, "GET", where) == (200, {"photo": "data:image/jpeg;base64,tg"})
    for answer in (None, "https://evil.example/x.jpg", 7):
        panels.tg.photo = answer
        assert panels.shop.ask(key, "GET", where) == (200, {"photo": None})
    for bad in ("", "?url=" + quote(THIRD, safe=""), "?url=" + quote(SHOP, safe=""), "?link=x"):
        assert panels.shop.ask(key, "GET", "/accounts/photo" + bad)[0] == 422, bad
    limited = create_token(panels.shop.store, "Bob", ["admin"], now=panels.clock(), shared=True, accounts=[SHOP])["token"]
    assert panels.shop.ask(limited, "GET", where) == (422, "unknown_account")      # it does not know of the other one
    panels.street.pop(TG)
    assert panels.shop.ask(key, "GET", where) == (503, "service_unavailable")


def test_only_a_signed_question_of_an_account_in_the_list_gets_the_photo(panels):
    good = {"issuer": SHOP, "key": 1, "audience": TG, "exp": panels.clock() + 60}
    assert panels.tg.ask(None, "POST", "/accounts/face", {"notice": forge(version="photo1", **good)})[0] == 200
    for notice in (forge(version="closed1", **good), forge(version="photo1", secret="6c" * 32, **good), None,
                   forge(version="photo1", **{**good, "issuer": "https://evil.example"}),
                   forge(version="photo1", **{**good, "audience": SHOP})):
        assert panels.tg.ask(None, "POST", "/accounts/face", {"notice": notice}) == (403, "notice_refused"), notice
    assert panels.tg.ask(None, "POST", "/accounts/closed", {"notice": forge(version="photo1", **good)})[0] == 403


def test_a_key_for_all_accounts_signs_in_at_any_of_them(panels):
    key = panels.shop.key("operator")
    status, found = panels.tg.ask(None, "POST", "/accounts/key", {"key": key})
    assert (status, found["from"]) == (200, SHOP)
    status, session = panels.tg.enter(found["ticket"])
    assert status == 200 and panels.tg.ask(session["token"], "GET", "/me") == (200, {"name": "Ann", "role": "operator"})


def test_a_key_of_one_account_or_a_closed_one_signs_in_nowhere_else(panels):
    unknown = (403, "unknown_key")
    limited = create_token(panels.shop.store, "Bob", ["admin"], now=panels.clock(), shared=True, accounts=[SHOP])["token"]
    closed = panels.shop.key()
    revoke_token(panels.shop.store, panels.shop.store.q1("SELECT max(id) AS id FROM api_tokens")["id"], now=panels.clock())
    for key in (panels.shop.key(shared=False), limited, closed, "x" * 43, "", "a b", "a\r\nX: y", "x" * 9000, None, 7, [1]):
        assert panels.tg.ask(None, "POST", "/accounts/key", {"key": key}) == unknown, key
    for body in (b"", b"{", b"[]", b'{"key":"x","url":"y"}'):
        assert panels.tg.ask(None, "POST", "/accounts/key", body) == unknown, body


def test_an_account_that_is_down_is_not_taken_for_a_wrong_key(panels):
    for each in (panels.shop, panels.tg):
        each.acc = dataclasses.replace(each.acc, panel_accounts=THREE)
    assert panels.tg.ask(None, "POST", "/accounts/key", {"key": panels.shop.key()})[0] == 200     # the other one is enough
    assert panels.tg.ask(None, "POST", "/accounts/key", {"key": "x" * 43}) == (503, "service_unavailable")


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


# ---- keys for chosen accounts

def three(panels):
    """Three accounts that list each other."""
    for panel in (panels.shop, panels.tg):
        panel.acc = dataclasses.replace(panel.acc, panel_accounts=THREE)
    panels.street[THIRD] = panels.make("third", THIRD, accounts=THREE)


def limited(panel, accounts, scope="admin"):
    return create_token(panel.store, "Ann", [scope], now=panel.clock(), shared=True, accounts=accounts)["token"]


def listed(panel, key):
    status, data = panel.ask(key, "GET", "/accounts")
    assert status == 200, data
    return [account["url"] for account in data["accounts"]]


def test_a_key_for_chosen_accounts_sees_and_opens_only_those(panels):
    three(panels)
    ask, owner = panels.shop.ask, panels.shop.key()
    body = {"name": "Wife", "scopes": ["admin"], "shared": True}
    status, made = ask(owner, "POST", "/tokens", {**body, "accounts": [TG + "/"]})
    assert status == 201 and made["record"]["accounts"] == [TG, SHOP]          # one spelling, and the own address added
    assert [record["accounts"] for record in ask(owner, "GET", "/tokens")[1]] == [None, [TG, SHOP]]
    key = made["token"]
    data = ask(key, "GET", "/accounts")[1]
    assert data["current"]["url"] == SHOP and listed(panels.shop, key) == [TG] and data["can_share"] and data["shared"]
    assert data["limited"] and ask(owner, "GET", "/accounts")[1]["limited"] is False
    assert panels.shop.ticket(key)
    for url in (THIRD, "https://evil.example"):                                # the same answer for both
        assert ask(key, "POST", "/accounts/ticket", {"url": url}) == (422, "unknown_account")
    assert listed(panels.shop, owner) == [TG, THIRD]


def test_only_listed_addresses_can_be_chosen(panels):
    ask, owner = panels.shop.ask, panels.shop.key()
    body = {"name": "x", "scopes": ["read"], "shared": True}
    for accounts in (None, [], TG, [1], [""], ["https://evil.example"], ["http://bot.example.com/tg"], [TG, TG + "/"],
                     [TG] * (MAX_ACCOUNTS + 1)):
        assert ask(owner, "POST", "/tokens", {**body, "accounts": accounts}) == (422, "invalid_token"), accounts
    for shared in ({}, {"shared": False}):
        assert ask(owner, "POST", "/tokens", {"name": "x", "scopes": ["read"], "accounts": [TG], **shared}) == \
            (422, "invalid_token")
    assert len(list_tokens(panels.shop.store, now=panels.clock())) == 1
    for url, accounts in ((SHOP, ()), ("", LIST)):
        alone = panels.make(f"alone{len(accounts)}", url, accounts=accounts)
        assert alone.ask(alone.key(), "POST", "/tokens", {**body, "accounts": [TG]}) == (422, "invalid_token")


def test_a_limited_owner_cannot_widen_itself(panels):
    three(panels)
    ask, key = panels.shop.ask, limited(panels.shop, [TG, SHOP])
    body = {"name": "x", "scopes": ["admin"], "shared": True}
    for refused in (body, {**body, "accounts": [THIRD]}, {**body, "accounts": [TG, THIRD]}):
        assert ask(key, "POST", "/tokens", refused) == (403, "not_shared"), refused
    assert ask(key, "POST", "/tokens", {**body, "accounts": [THIRD, "https://evil.example"]}) == (422, "invalid_token")
    own = list_tokens(panels.shop.store, now=panels.clock())[0]["id"]
    for method in ("PUT", "PATCH"):                                            # no route changes a key
        assert ask(key, method, f"/tokens/{own}", {"accounts": None})[0] != 200
    assert [r["accounts"] for r in list_tokens(panels.shop.store, now=panels.clock())] == [[TG, SHOP]]
    for chosen, kept in (([TG], [TG, SHOP]), ([SHOP], [SHOP])):
        assert ask(key, "POST", "/tokens", {**body, "accounts": chosen})[1]["record"]["accounts"] == kept
    plain = ask(key, "POST", "/tokens", {**body, "shared": False})[1]                # for this account only
    assert not plain["record"]["shared"] and ask(plain["token"], "POST", "/accounts/ticket", {"url": THIRD})[0] == 403
    assert ask(plain["token"], "POST", "/tokens", body) == (403, "not_shared")


def test_the_list_goes_along_to_the_other_account(panels):
    three(panels)
    key = limited(panels.shop, [TG, SHOP], "draft")
    session = panels.tg.enter(panels.shop.ticket(key))[1]["token"]
    assert panels.tg.ask(session, "GET", "/me") == (200, {"name": "Ann", "role": "agent"})
    record = list_tokens(panels.tg.store, now=panels.clock())[0]
    assert (record["accounts"], record["shared"]) == ([TG, SHOP], False)
    assert listed(panels.tg, session) == [SHOP]
    assert panels.tg.ask(session, "POST", "/accounts/ticket", {"url": SHOP}) == (403, "not_shared")
    # The panel the person came from stays reachable even when a list does not name it.
    other = panels.tg.enter(panels.shop.ticket(limited(panels.shop, [TG])))[1]["token"]
    assert listed(panels.tg, other) == [SHOP]


@pytest.mark.parametrize("stored", ["", "all", "null", '"x"', "{}", "[1]", '[""]', f'["{TG}", null]'])
def test_a_stored_list_that_cannot_be_read_means_no_other_account(panels, stored):
    three(panels)
    key = panels.shop.key()
    with panels.shop.store.tx() as c:
        c.execute("UPDATE api_tokens SET only_accounts=?", (stored,))
    assert listed(panels.shop, key) == []
    assert list_tokens(panels.shop.store, now=panels.clock())[0]["accounts"] == []
    assert panels.shop.ask(key, "POST", "/accounts/ticket", {"url": TG}) == (422, "unknown_account")
    body = {"name": "x", "scopes": ["read"], "shared": True}
    assert panels.shop.ask(key, "POST", "/tokens", {**body, "accounts": [TG]}) == (403, "not_shared")


def test_closing_a_limited_key_still_tells_every_account(panels):
    three(panels)
    asked, key = [], limited(panels.shop, [TG, SHOP])
    number = key_id(panels.shop, key)
    revoke_token(panels.shop.store, number, now=panels.clock())
    closing(lambda: panels.shop.acc, SECRET, post=lambda url, notice: asked.append(url))(
        panels.shop.store, number, panels.clock())
    assert sorted(asked) == sorted([TG, THIRD])


def test_the_longest_list_fits_into_a_ticket(panels, tmp_path):
    def longest(number):
        start = f"https://bot.example.com/{number}-"
        return start + "a" * (PANEL_ADDRESS_MAX - len(start))

    urls = [longest(number) for number in range(MAX_ACCOUNTS + 1)]
    accounts = tuple(PanelAccount("x", url) for url in urls)
    home, away = panels.make("home", urls[0], accounts=accounts), panels.make("away", urls[1], accounts=accounts)
    owner = create_token(home.store, "\U0001F600" * 100, ["operator"], now=panels.clock(), shared=True,
                         accounts=urls)["token"]
    ticket = home.ticket(owner, urls[1])
    assert len(ticket) > 18_000                                    # near the limit, or this proves nothing
    status, session = away.enter(ticket)
    assert status == 200
    assert list_tokens(away.store, now=panels.clock())[0]["accounts"] == urls
    assert PANEL_ADDRESS_MAX == 256 and settings(tmp_path, f'[panel]\naccounts = [{{name = "x", url = "{urls[0]}"}}]')
    with pytest.raises(ValueError, match="at most"):
        settings(tmp_path, f'[panel]\naccounts = [{{name = "x", url = "{urls[0]}a"}}]')
    # One more than the panel accepts in a new key, so MAX_LEN also covers the own address added to 50 others.
    admin_key = home.key()
    body = {"name": "x", "scopes": ["read"], "shared": True}
    assert home.ask(admin_key, "POST", "/tokens", {**body, "accounts": urls[1:]})[1]["record"]["accounts"] == \
        [*urls[1:], urls[0]]


def test_old_and_new_panels_read_each_others_tickets():
    said = {"issuer": SHOP, "key": 1, "audience": TG, "name": "Ann", "role": "owner", "exp": 60, "nonce": "n"}
    # An older panel writes no list: all accounts. It also reads past a field it does not know, so it takes a new one.
    for ticket in (forge(**said), forge(**said, tomorrow=["x"])):
        assert panel_tickets.check(SECRET, ticket, audience=TG, now=0)[0]["accounts"] is None
    for accounts in (None, [], [SHOP]):
        ticket = panel_tickets.issue(SECRET, issuer=SHOP, key=1, audience=TG, name="Ann", role="owner", now=0,
                                     accounts=accounts)
        assert panel_tickets.check(SECRET, ticket, audience=TG, now=0)[0]["accounts"] == accounts


# ---- settings

def test_one_address_with_http_and_https_is_refused(tmp_path):
    rows = '[panel]\naccounts = [{name = "a", url = "http://localhost/x"}, {name = "b", url = "https://localhost/x"}]'
    with pytest.raises(ValueError, match="with http and with https"):
        settings(tmp_path, rows)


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


# ---- asking for another account
def adding(panels):
    panels.shop.acc = dataclasses.replace(panels.shop.acc, panel_add=True)
    return panels.shop


def test_an_owner_asks_for_an_account_and_takes_it_back(panels):
    shop = adding(panels)
    key = shop.key()
    assert shop.ask(key, "GET", "/accounts")[1]["can_add"] is True
    for _ in range(2):                                      # twice is once
        status, answer = shop.ask(key, "POST", "/accounts/wanted", {"username": " @My.Shop "})
        assert status == 200 and [one["username"] for one in answer["wanted"]] == ["my.shop"]
    assert [one["username"] for one in shop.ask(key, "GET", "/accounts")[1]["wanted"]] == ["my.shop"]
    shop.acc = dataclasses.replace(shop.acc, panel_accounts=(*LIST, PanelAccount("@my.shop", THIRD)))
    assert shop.ask(key, "GET", "/accounts")[1]["wanted"] == []      # it is set up
    assert shop.ask(key, "POST", "/accounts/wanted", {"username": "my.shop"})[0] == 409
    assert shop.ask(key, "POST", "/accounts/wanted", {"username": "other"})[0] == 200
    assert shop.ask(key, "POST", "/accounts/wanted/cancel", {"username": "other"})[1]["wanted"] == []


@pytest.mark.parametrize("name", ["", "a b", "имя", "a..b", ".a", "a.", "a/b", "x" * 31, 5, None, "<b>"])
def test_only_a_username_can_be_asked_for(panels, name):
    shop = adding(panels)
    assert shop.ask(shop.key(), "POST", "/accounts/wanted", {"username": name})[0] == 422


def test_who_may_ask_for_an_account(panels):
    shop = adding(panels)
    for key in (shop.key(shared=False), shop.key("write"), shop.key("read")):
        assert shop.ask(key, "POST", "/accounts/wanted", {"username": "x"})[0] == 403
        data = shop.ask(key, "GET", "/accounts")[1]
        assert data["can_add"] is False and data["wanted"] == []
    shop.acc = dataclasses.replace(shop.acc, panel_add=False)
    assert shop.ask(shop.key(), "POST", "/accounts/wanted", {"username": "x"})[0] == 403


def test_the_list_of_wanted_accounts_has_an_end(panels):
    shop = adding(panels)
    key = shop.key()
    answers = [shop.ask(key, "POST", "/accounts/wanted", {"username": f"shop{n}"})[0] for n in range(21)]
    assert answers == [200] * 20 + [409]
