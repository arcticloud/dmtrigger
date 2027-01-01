"""The profile: one e-mail in front of several accounts. The accounts are the real panels of test_accounts.py."""
import contextlib
import dataclasses
import http.client
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest
from conftest import Clock
from test_accounts import SECRET, SHOP, TG, THIRD, Panel

from dmtrigger import cli, profile
from dmtrigger.api_accounts import ask_photo, closing, post_notice
from dmtrigger.api_tokens import SESSION_S as ACCOUNT_SESSION_S
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.config import PanelAccount, load_account
from dmtrigger.profile import ALL_LETTERS, CODE_S, DAY, DAY_LETTERS, HOUR, PERSON_LETTERS, SESSION_S, TRIES

HOME = "https://panel.example.com"
ANN, BOB, EVE = "ann@example.com", "bob@example.com", "eve@example.org"
NAMES = (PanelAccount("@shop", SHOP), PanelAccount("@tg", TG), PanelAccount("@third", THIRD))
NEEDS_A_SESSION = [route for route, how in profile._ROUTES.items() if how[0]]


def serving(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return thread


def request(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body, headers or {})
        answer = connection.getresponse()
        # Set-Cookie holds the last one, the one of the session when there is one
        return answer.status, dict(answer.getheaders()) | {"cookies": answer.headers.get_all("Set-Cookie", [])}, answer.read()
    finally:
        connection.close()


class Browser:
    """Keeps the cookie and sends what the page would send."""

    def __init__(self, world):
        self.world, self.cookie, self.known, self.headers = world, None, None, {}

    def twin(self):
        """The same browser, for a request at the same time."""
        twin = Browser(self.world)
        twin.cookie, twin.known = self.cookie, self.known
        return twin

    def ask(self, method, path, payload=None, *, origin=HOME, kind="application/json", raw=None):
        sent = [pair for pair in (self.known, self.cookie) if pair]
        headers = {"Cookie": "; ".join(sent)} if sent else {}
        if method != "GET":
            headers |= {key: value for key, value in (("Origin", origin), ("Content-Type", kind)) if value}
        body = raw if raw is not None else None if method == "GET" else json.dumps({} if payload is None else payload)
        status, self.headers, answer = request(self.world.port, method, "/api/profile" + path, body, headers)
        for pair in (one.split(";")[0] for one in self.headers["cookies"]):
            if pair.startswith("__Host-dmt-browser="):
                self.known = pair
            else:
                self.cookie = None if pair.endswith("=") else pair
        data = json.loads(answer)
        return status, data["data"] if data["ok"] else data["error"]["code"]

    def code(self, email, lang="en"):
        assert self.ask("POST", "/code", {"email": email, "lang": lang}) == (200, {"sent": True})
        self.world.profile.settle()

    def enter(self, email, code):
        return self.ask("POST", "/enter", {"email": email, "code": code})

    def sign_in(self, email):
        self.code(email)
        assert self.enter(email, self.world.letters[-1][1])[0] == 200
        return self

    def accounts(self):
        status, data = self.ask("GET", "/me")
        assert status == 200, data
        return {one["url"]: one["role"] for one in data["accounts"]}

    def walk(self, url):
        """Opens an account the way the page does and gives the key that the account made."""
        status, data = self.ask("POST", "/open", {"url": url})
        assert status == 200 and data["from"] == HOME, data
        status, session = self.world.panels[url].enter(data["ticket"])
        assert status == 200, session
        return session["token"]


class World:
    def __init__(self, tmp_path):
        self.clock, self.street, self.letters, self.asked, self.waits = Clock(), {}, [], [], []
        # shop and tg belong together and list each other, third is somebody else's
        self.panels = {url: Panel(tmp_path, name, url, self.clock, self.street, **how) for name, url, how in (
            ("shop", SHOP, {}), ("tg", TG, {}), ("third", THIRD, {"accounts": ()}))}
        self.street.update(self.panels)
        for panel in self.panels.values():
            panel.acc = dataclasses.replace(panel.acc, panel_profile=HOME)
        web = tmp_path / "webui"
        (web / "assets").mkdir(parents=True)
        for name, text in (("profile.html", "<p>profile</p>"), ("index.html", "<p>panel</p>"),
                           ("favicon.svg", "<svg/>"), ("assets/profile-AbCd1234.js", "1")):
            (web / name).write_text(text, encoding="utf-8")
        (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
        self.config = profile.ProfileConfig("profile", "127.0.0.1", 0, HOME, tmp_path / "profile.db", web.resolve(),
                                            "https://mail.example.com/code", NAMES)
        self.store = profile.ProfileStore(self.config.db)
        self.profile = profile.Profile(
            self.config, self.store, SECRET, clock=self.clock, sleep=self.waits.append,
            send_mail=lambda to, code, lang: self.letters.append((to, code, lang)), post_notice=self.post,
            ask_photo=self.photo, ask_account=self.account)
        self.server = profile.make_server(self.profile, "127.0.0.1", 0)
        self.thread = serving(self.server)
        self.port = self.server.server_address[1]

    def local(self, url):
        behind = self.street.get(url)
        return behind and f"http://127.0.0.1:{behind.server.server_address[1]}"

    def post(self, url, notice):
        return bool(self.local(url)) and post_notice(self.local(url), notice)

    def photo(self, url, notice):
        return ask_photo(self.local(url), notice) if self.local(url) else None

    def account(self, url, path, key):
        self.asked.append((url, path, key))
        return profile.ask_account(self.local(url), path, key) if self.local(url) else (0, None)

    def grant(self, email, url, role):
        self.profile.grant(email, url, role)
        self.profile.settle()

    def browser(self, email=None):
        browser = Browser(self)
        return browser.sign_in(email) if email else browser

    def rows(self, sql):
        with self.store.tx():
            return [tuple(row) for row in self.store._all(sql)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.profile.settle()
        self.profile.close()
        self.store.close()
        for panel in self.panels.values():
            panel.close()


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path)
    yield made
    made.close()


def me(world, url, key):
    return world.panels[url].ask(key, "GET", "/me")


def together(count, work):
    start = threading.Barrier(count)

    def one(number):
        start.wait(10)
        return work(number)

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(one, range(count)))


# ---- signing in

def test_a_code_arrives_and_signs_in(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(" Ann@Example.COM ", "ru")
    (to, code, lang), = world.letters
    assert (to, lang) == (ANN, "ru") and re.fullmatch(r"\d{6}", code)
    assert ann.enter("ANN@example.com", code) == (200, {"email": ANN})
    assert re.fullmatch(r"__Host-dmt=[A-Za-z0-9_-]{43}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=2592000",
                        ann.headers["Set-Cookie"])
    assert ann.headers["Cache-Control"] == "no-store" and ann.headers["X-Frame-Options"] == "DENY"
    assert ann.ask("GET", "/me") == (200, {"email": ANN, "wanted": [],
                                           "accounts": [{"name": "@shop", "url": SHOP, "role": "owner"}]})
    token = ann.cookie.split("=")[1]
    (stored,), = world.rows("SELECT hash FROM sessions")
    assert stored == profile._digest(token) and token not in stored
    assert world.rows("SELECT * FROM codes") == []


def test_a_known_and_an_unknown_address_get_the_same_answer_without_a_look_at_the_database(world):
    world.grant(ANN, SHOP, "owner")
    stranger = world.browser()
    held, go_on = threading.Event(), threading.Event()

    def hold():                                     # nobody can read or write while the requests are answered
        with world.store.tx():
            held.set()
            go_on.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        answers = []
        for email in (ANN, EVE, "not an address", "", "a@b\r\nBcc: x@y.z"):
            answers.append(stranger.ask("POST", "/code", {"email": email, "lang": "en"}))
    finally:
        go_on.set()
        holder.join(10)
    assert answers == [(200, {"sent": True})] * 5
    world.profile.settle()
    assert [letter[0] for letter in world.letters] == [ANN]
    assert world.rows("SELECT email FROM people") == [(ANN,)]


def test_a_slow_letter_keeps_nobody_waiting(world):
    world.grant(ANN, SHOP, "owner")
    go_on = threading.Event()
    world.profile._send_mail = lambda *letter: go_on.wait(10)
    started = time.monotonic()
    assert world.browser().ask("POST", "/code", {"email": ANN}) == (200, {"sent": True})
    assert time.monotonic() - started < 3
    go_on.set()


@pytest.mark.parametrize("value, email", [
    (" A.b+c@Example.com ", "a.b+c@example.com"), ("a@b", "a@b"), ("x" * 249 + "@b.co", "x" * 249 + "@b.co"),
    ("x" * 250 + "@b.co", ""), ("a@b@c", ""), ("@b.co", ""), ("a@", ""), ("ab.co", ""), ("a b@c.de", ""),
    ("a@b.co\r\nBcc: x@y.z", ""), ("a\x00@b.co", ""), ("a\t@b.co", ""), ("\u212a@b.co", ""), ("имя@b.co", ""),
    ("a@b.co\x7f", ""), (None, ""), (5, ""), (["a@b.co"], ""),
])
def test_one_spelling_of_an_address(value, email):
    assert profile.normal_email(value) == email


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_parallel_guesses_get_five_tries(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(ANN)
    code = world.letters[-1][1]
    answers = together(12, lambda _: ann.twin().enter(ANN, wrong(code)))
    assert answers == [(403, "wrong_code")] * 12
    assert world.rows("SELECT tries FROM codes") == [(TRIES,)]
    assert ann.enter(ANN, code) == (403, "wrong_code")


def test_the_fifth_try_may_still_be_right(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(ANN)
    code = world.letters[-1][1]
    for guess in (wrong(code), "", "12345", 123456)[:TRIES - 1]:
        assert ann.enter(ANN, guess) == (403, "wrong_code")
    assert ann.enter(ANN, code)[0] == 200


def test_a_code_works_once_also_for_two_requests_at_once(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(ANN)
    code = world.letters[-1][1]
    statuses = [status for status, _ in together(5, lambda _: ann.twin().enter(ANN, code))]
    assert sorted(statuses) == [200, 403, 403, 403, 403] and len(world.rows("SELECT * FROM sessions")) == 1


def test_a_code_ends_after_ten_minutes_and_a_new_one_replaces_it(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(ANN)
    first = world.letters[-1][1]
    world.clock.t += CODE_S
    assert ann.enter(ANN, first) == (403, "wrong_code")
    ann.code(ANN)
    second = world.letters[-1][1]
    ann.code(ANN)
    third = world.letters[-1][1]
    if second != third:
        assert ann.enter(ANN, second) == (403, "wrong_code")
    world.clock.t += CODE_S - 1
    assert ann.enter(ANN, third)[0] == 200


def test_how_many_letters_an_hour(world):
    people = [f"p{n}@example.com" for n in range(ALL_LETTERS + 1)]
    for email in people:
        world.grant(email, SHOP, "viewer")
    stranger = world.browser()
    for _ in range(PERSON_LETTERS + 2):
        stranger.code(people[0])
    assert len(world.letters) == PERSON_LETTERS
    assert stranger.enter(people[0], world.letters[-1][1])[0] == 200      # over the limit the last code stays
    for email in people[1:]:
        stranger.code(email)
    assert len(world.letters) == ALL_LETTERS
    world.clock.t += HOUR
    stranger.code(people[0])
    assert len(world.letters) == ALL_LETTERS + 1


def test_a_stranger_cannot_keep_a_person_out(world):
    world.grant(ANN, SHOP, "owner")
    ann, stranger = world.browser(ANN), world.browser()
    ann.ask("POST", "/leave")
    for _ in range(PERSON_LETTERS + 2):
        stranger.code(ANN)
    for _ in range(40):                                 # wrong codes of others close nothing
        assert stranger.enter(ANN, "x") == stranger.enter(EVE, "000000") == (403, "wrong_code")
    sent = len(world.letters)
    ann.code(ANN)                                       # Ann has signed in here before, so she has her own letters
    assert len(world.letters) == sent + 1
    code = world.letters[-1][1]
    stranger.code(ANN)
    for _ in range(TRIES + 1):                          # neither replaces the code of Ann nor uses up its tries
        assert stranger.enter(ANN, wrong(code)) == world.browser().enter(ANN, wrong(code)) == (403, "wrong_code")
    assert ann.enter(ANN, code)[0] == 200


def test_a_code_works_only_in_the_browser_that_asked_for_it(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(EVE, SHOP, "viewer")
    ann, eve = world.browser(), world.browser()
    ann.code(ANN)
    code = world.letters[-1][1]
    assert eve.enter(ANN, code) == (403, "wrong_code")  # also when somebody has read it out to her
    eve.code(EVE)
    assert eve.enter(ANN, world.letters[-1][1]) == (403, "wrong_code")
    assert ann.enter(ANN, code)[0] == 200


def test_how_many_letters_a_day(world):
    world.grant(ANN, SHOP, "owner")
    start, stranger = world.clock.t, world.browser()
    while world.clock.t < start + DAY:
        for _ in range(PERSON_LETTERS + 1):
            stranger.code(ANN)
        world.clock.t += HOUR
    assert len(world.letters) == DAY_LETTERS
    stranger.code(ANN)
    assert len(world.letters) == DAY_LETTERS + 1


def test_the_cookie_of_the_browser(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser()
    ann.code(ANN)
    cookie, = ann.headers["cookies"]
    assert re.fullmatch(r"__Host-dmt-browser=[A-Za-z0-9_-]{43}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=31536000", cookie)
    first = ann.known
    ann.code(ANN)
    assert ann.known == first and ann.ask("GET", "/me") == (401, "unauthorized")     # it signs nobody in
    ann.cookie = first.replace("-browser", "")
    assert ann.ask("GET", "/me") == (401, "unauthorized")
    assert first.split("=")[1] not in str(world.rows("SELECT * FROM codes") + world.rows("SELECT * FROM sent"))


def test_a_session_lives_thirty_days_from_its_last_use(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    cookie = ann.cookie
    world.clock.t += HOUR - 1
    assert ann.ask("GET", "/me")[0] == 200 and "Set-Cookie" not in ann.headers
    world.clock.t += SESSION_S - HOUR                       # the use before was not written down
    assert ann.ask("GET", "/me")[0] == 200
    assert ann.headers["Set-Cookie"].startswith(cookie + ";")      # the browser keeps it as long as the server
    world.clock.t += SESSION_S - 1
    assert ann.ask("GET", "/me")[0] == 200
    world.clock.t += SESSION_S
    for method, path in NEEDS_A_SESSION:
        assert ann.ask(method, path.removeprefix("/api/profile")) == (401, "unauthorized"), path


def test_without_the_cookie_nothing_is_told(world):
    assert {path for _, path in profile._ROUTES} - {path for _, path in NEEDS_A_SESSION} == {
        "/api/profile/code", "/api/profile/enter"}
    for cookie in (None, "__Host-dmt=" + "x" * 43, "__Host-dmt=short", "dmt=" + "x" * 43):
        stranger = world.browser()
        stranger.cookie = cookie
        for method, path in NEEDS_A_SESSION:
            assert stranger.ask(method, path.removeprefix("/api/profile")) == (401, "unauthorized"), path


def test_every_change_comes_from_the_page_itself(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    letters = len(world.letters)
    body = {"url": SHOP, "email": ANN, "role": "viewer", "key": "x" * 43, "username": "a", "code": "1", "lang": "en"}
    for method, path in (route for route in profile._ROUTES if route[0] != "GET"):
        short = path.removeprefix("/api/profile")
        for how in ({"origin": None}, {"origin": "https://evil.example"}, {"origin": HOME + ".evil.example"},
                    {"origin": "null"}, {"kind": None}, {"kind": "text/plain"},
                    {"kind": "application/x-www-form-urlencoded"}):
            assert ann.ask(method, short, body, **how) == (403, "wrong_origin"), (method, path, how)
    world.profile.settle()
    assert len(world.letters) == letters and ann.accounts() == {SHOP: "owner"} and world.asked == []
    assert ann.ask("POST", "/open", {"url": SHOP}, kind="application/json; charset=utf-8")[0] == 200


def test_what_else_is_refused(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    assert ann.ask("GET", "/nothing") == (404, "not_found")
    assert ann.ask("GET", "/code") == (405, "method_not_allowed")
    assert request(world.port, "PUT", "/api/profile/me")[0] == 404
    assert ann.ask("POST", "/open", raw=b" " * (profile.MAX_BODY + 1)) == (413, "payload_too_large")
    for raw in (b"", b"{", b"\xff", b'{"url":"a","url":"b"}', b"[" * 5000):
        assert ann.ask("POST", "/open", raw=raw) == (400, "invalid_json"), raw
    for body in ([], "x", {}, {"url": SHOP, "role": "owner"}):
        assert ann.ask("POST", "/open", body) == (422, "invalid_request"), body
    assert ann.ask("GET", "/photo") == (422, "invalid_query")
    assert ann.ask("GET", "/me?x=1") == (422, "invalid_query")
    for url in (None, 1, [SHOP], {"a": 1}, "\ud800", SHOP + "/"):
        assert ann.ask("POST", "/open", {"url": url}) == (422, "unknown_account"), url
    assert ann.ask("POST", "/wanted", {"username": "\ud800"}) == (422, "invalid_username")
    assert ann.ask("POST", "/people", {"url": SHOP, "email": "x", "role": "owner"}) == (422, "invalid_email")
    for role in ("agent", "admin", "", None, ["owner"]):
        assert ann.ask("POST", "/people", {"url": SHOP, "email": BOB, "role": role}) == (422, "invalid_role"), role


def test_the_page_and_what_it_loads(world):
    status, headers, body = request(world.port, "GET", "/")
    assert (status, body) == (200, b"<p>profile</p>") and "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-cache" and headers["Strict-Transport-Security"]
    status, headers, body = request(world.port, "GET", "/assets/profile-AbCd1234.js")
    assert (status, body) == (200, b"1") and "immutable" in headers["Cache-Control"]
    assert request(world.port, "HEAD", "/favicon.svg")[::2] == (200, b"")
    for path in ("/index.html", "/shop", "/assets/", "/assets/..", "/assets/../../secret.txt",
                 "/assets/%2e%2e/index.html", "/profile.db", "//etc/passwd"):
        assert request(world.port, "GET", path)[0] == 404, path


# ---- the accounts

def test_from_the_profile_into_the_account_and_out_again(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, SHOP, "editor")
    ann, bob = world.browser(ANN), world.browser(BOB)
    key = bob.walk(SHOP)
    assert me(world, SHOP, key) == (200, {"name": BOB, "role": "editor"})
    status, listed = world.panels[SHOP].ask(key, "GET", "/accounts")
    assert status == 200 and listed["signed_in_from"] == "profile" and listed["profile"] == HOME
    # the account lists tg, but tg is not in Bob's profile
    assert listed["accounts"] == [] and listed["limited"] and not listed["shared"]
    assert ann.ask("DELETE", "/people", {"url": SHOP, "email": BOB}) == (200, {"people": [
        {"email": ANN, "role": "owner", "you": True, "by_key": False}]})
    world.profile.settle()
    assert me(world, SHOP, key)[0] == 401
    assert bob.accounts() == {} and bob.ask("POST", "/open", {"url": SHOP}) == (422, "unknown_account")


def test_the_list_in_the_account_has_the_other_accounts_of_the_person(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(ANN, TG, "viewer")
    shop = world.panels[SHOP]
    shop.acc = dataclasses.replace(shop.acc, panel_add=True)
    key = world.browser(ANN).walk(SHOP)
    listed = shop.ask(key, "GET", "/accounts")[1]
    assert [one["url"] for one in listed["accounts"]] == [TG]
    # requests for new accounts are made in the profile
    assert listed["can_add"] is False and listed["wanted"] == []
    assert shop.ask(key, "POST", "/accounts/wanted", {"username": "x"}) == (403, "not_allowed")
    assert shop.ask(shop.key(), "GET", "/accounts")[1]["can_add"] is True
    assert shop.ask(key, "POST", "/accounts/ticket", {"url": TG}) == (403, "not_shared")


def test_the_profile_is_never_one_of_the_accounts(world):
    shop, told = world.panels[SHOP], []
    tell = closing(lambda: shop.acc, SECRET, post=lambda url, notice: told.append(url) or True)
    key = shop.key()
    number = shop.store.q1("SELECT max(id) FROM api_tokens")[0]
    assert [one["url"] for one in shop.ask(key, "GET", "/accounts")[1]["accounts"]] == [TG]
    revoke_token(shop.store, number, now=world.clock())
    assert tell(shop.store, number, world.clock()) is None and told == [TG]


def test_a_new_role_is_a_new_number_and_the_account_is_told(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, SHOP, "editor")
    ann, bob = world.browser(ANN), world.browser(BOB)
    key = bob.walk(SHOP)
    before = world.rows(f"SELECT id FROM members m WHERE url='{SHOP}' AND role='editor'")
    assert ann.ask("POST", "/people", {"url": SHOP, "email": BOB, "role": "editor"})[0] == 200
    world.profile.settle()
    assert me(world, SHOP, key)[0] == 200                               # nothing changed
    assert ann.ask("POST", "/people", {"url": SHOP, "email": " BOB@example.com", "role": "viewer"})[0] == 200
    world.profile.settle()
    assert me(world, SHOP, key)[0] == 401
    assert world.rows(f"SELECT id FROM members WHERE url='{SHOP}' AND role='viewer'") > before
    assert me(world, SHOP, bob.walk(SHOP)) == (200, {"name": BOB, "role": "viewer"})


def test_leaving_the_last_session_closes_the_accounts_and_one_comes_back(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(ANN, TG, "editor")
    laptop, phone = world.browser(ANN), world.browser(ANN)
    keys = {url: laptop.walk(url) for url in (SHOP, TG)}
    assert laptop.ask("POST", "/leave") == (200, {"left": True})
    assert laptop.cookie is None and "Max-Age=0" in laptop.headers["Set-Cookie"]
    world.profile.settle()
    assert [me(world, url, key)[0] for url, key in keys.items()] == [200, 200]      # the phone is still signed in
    numbers = world.rows("SELECT id FROM members ORDER BY id")
    old_cookie = phone.cookie
    assert phone.ask("POST", "/leave")[0] == 200
    world.profile.settle()
    assert [me(world, url, key)[0] for url, key in keys.items()] == [401, 401]
    assert min(world.rows("SELECT id FROM members")) > max(numbers)
    phone.cookie = old_cookie
    assert phone.ask("GET", "/me") == (401, "unauthorized")
    again = world.browser(ANN)
    assert again.accounts() == {SHOP: "owner", TG: "editor"}
    assert me(world, SHOP, again.walk(SHOP))[0] == 200


def test_a_ticket_that_is_on_its_way_when_access_ends_is_refused(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    ticket = ann.ask("POST", "/open", {"url": SHOP})[1]["ticket"]
    assert ann.ask("POST", "/leave")[0] == 200
    world.profile.settle()
    assert world.panels[SHOP].enter(ticket) == (403, "ticket_refused")


def test_an_account_is_told_three_times(world, caplog):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    tries = []
    world.profile._post = lambda url, notice: tries.append(url)
    assert ann.ask("DELETE", "/accounts", {"url": SHOP})[1]["accounts"] == []
    world.profile.settle()
    assert tries == [SHOP] * 3 and world.waits == list(profile.NOTICE_WAITS)
    assert "@shop did not take the notice" in caplog.text


def test_an_account_that_was_away_is_told_when_it_is_back_also_after_a_restart(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, SHOP, "owner")
    ann = world.browser(ANN)
    keys = [ann.walk(SHOP)]
    away = world.street.pop(SHOP)
    assert ann.ask("DELETE", "/accounts", {"url": SHOP})[1]["accounts"] == []
    world.profile.settle()
    world.profile.tell_again()
    assert away.ask(keys[0], "GET", "/me")[0] == 200 and len(world.rows("SELECT * FROM ended")) == 1
    world.profile.close()
    world.street[SHOP] = away
    world.profile = profile.Profile(world.config, world.store, SECRET, clock=world.clock, send_mail=lambda *_: None,
                                    post_notice=world.post)
    until = time.monotonic() + 10                       # the new one tells at once, nobody has to do anything
    while world.rows("SELECT * FROM ended") and time.monotonic() < until:
        time.sleep(0.02)
    assert away.ask(keys[0], "GET", "/me")[0] == 401 and world.rows("SELECT * FROM ended") == []


def test_a_notice_is_kept_as_long_as_a_sign_in_could_last(world):
    world.grant(ANN, SHOP, "viewer")
    world.grant(ANN, TG, "viewer")
    asked = []
    world.profile._post = lambda url, notice: asked.append(url) or url == TG
    world.grant(ANN, SHOP, "operator")
    world.grant(ANN, TG, "operator")
    assert [url for url, in world.rows("SELECT url FROM ended")] == [SHOP]       # a taken notice is not sent again
    asked.clear()
    world.profile.tell_again()
    assert asked == [SHOP]
    world.clock.t += ACCOUNT_SESSION_S + HOUR
    world.profile.tell_again()
    assert asked == [SHOP] and world.rows("SELECT * FROM ended") == []


def test_a_detached_account_opens_again_when_it_is_added_again(world):
    world.grant(ANN, SHOP, "owner")
    ann, key = world.browser(ANN), world.panels[SHOP].key(shared=False)
    first = ann.walk(SHOP)
    assert ann.ask("DELETE", "/accounts", {"url": SHOP})[1]["accounts"] == []       # the last owner may detach
    world.profile.settle()
    assert me(world, SHOP, first)[0] == 401
    status, data = ann.ask("POST", "/accounts", {"key": key})
    assert status == 200 and [one["url"] for one in data["accounts"]] == [SHOP]
    assert me(world, SHOP, ann.walk(SHOP)) == (200, {"name": ANN, "role": "owner"})
    assert key not in str(world.rows("SELECT * FROM members") + world.rows("SELECT * FROM sessions"))


def test_what_a_key_adds(world):
    world.grant(ANN, THIRD, "viewer")
    ann, shop = world.browser(ANN), world.panels[SHOP]
    assert ann.ask("POST", "/accounts", {"key": shop.key("read", shared=False)})[0] == 200
    assert ann.accounts() == {THIRD: "viewer", SHOP: "viewer"}
    # a shared key opens what its account lists, never the account of somebody else
    assert ann.ask("POST", "/accounts", {"key": shop.key("write")})[0] == 200
    assert ann.accounts() == {THIRD: "viewer", SHOP: "editor", TG: "editor"}
    assert ann.ask("POST", "/accounts", {"key": shop.key("operator")})[0] == 200          # the higher role stays
    assert ann.accounts()[SHOP] == "editor"
    held = ann.walk(SHOP)
    assert ann.ask("POST", "/accounts", {"key": shop.key("admin")})[0] == 200
    world.profile.settle()
    assert ann.accounts() == {THIRD: "viewer", SHOP: "owner", TG: "owner"}
    assert me(world, SHOP, held)[0] == 401                          # the new role has a new number


def test_a_key_for_chosen_accounts_adds_those(world):
    for panel in (world.panels[SHOP], world.panels[TG]):
        panel.acc = dataclasses.replace(panel.acc, panel_accounts=NAMES)
    world.grant(ANN, SHOP, "viewer")
    key = create_token(world.panels[TG].store, "k", ["admin"], now=world.clock(), shared=True,
                       accounts=[THIRD])["token"]
    ann = world.browser(ANN)
    assert ann.ask("POST", "/accounts", {"key": key})[0] == 200
    assert ann.accounts() == {SHOP: "viewer", TG: "owner", THIRD: "owner"}


def test_the_keys_that_add_nothing(world):
    world.grant(ANN, THIRD, "owner")
    ann, shop = world.browser(ANN), world.panels[SHOP]
    assert ann.ask("POST", "/accounts", {"key": shop.key("draft")}) == (403, "agent_key")
    closed = shop.key()
    revoke_token(shop.store, shop.store.q1("SELECT max(id) FROM api_tokens")[0], now=world.clock())
    for key in (closed, "x" * 43):
        assert ann.ask("POST", "/accounts", {"key": key}) == (403, "unknown_key")
    # a sign-in of a few hours does not become access for good, also not one that the profile made itself
    walked = shop.enter(world.panels[TG].ticket(world.panels[TG].key(), SHOP))[1]["token"]
    assert ann.ask("POST", "/accounts", {"key": walked}) == (403, "unknown_key")
    world.grant(BOB, SHOP, "owner")
    assert ann.ask("POST", "/accounts", {"key": world.browser(BOB).walk(SHOP)}) == (403, "unknown_key")
    assert ann.accounts() == {THIRD: "owner"}
    del world.asked[:]
    for key in ("", "a b", "x\r\nHost: evil", "x" * 257, "Bearer x", "ключ", None, 5, [1]):
        assert ann.ask("POST", "/accounts", {"key": key}) == (403, "unknown_key"), key
    assert world.asked == []                                    # nothing that is no key is sent anywhere
    assert ann.ask("POST", "/accounts", {"key": "y" * 43}) == (403, "unknown_key")
    assert {url for url, _, _ in world.asked} == {SHOP, TG, THIRD}


def test_a_silent_account_is_not_taken_for_a_wrong_key(world, monkeypatch):
    world.grant(ANN, THIRD, "owner")
    ann, key = world.browser(ANN), world.panels[SHOP].key(shared=False)
    del world.street[TG]
    assert ann.ask("POST", "/accounts", {"key": "x" * 43}) == (503, "service_unavailable")
    assert ann.ask("POST", "/accounts", {"key": key})[0] == 200                    # the one that knows it is enough
    monkeypatch.setattr(profile, "KEY_S", 0.2)
    go_on, real = threading.Event(), world.profile._ask_account
    world.profile._ask_account = lambda url, path, key: (go_on.wait(10), (0, None))[1] if url == TG else real(url, path, key)
    started = time.monotonic()
    assert ann.ask("POST", "/accounts", {"key": "x" * 43}) == (503, "service_unavailable")
    assert time.monotonic() - started < 5
    go_on.set()


def test_the_photo_and_the_open_are_only_for_own_accounts(world):
    world.grant(ANN, SHOP, "viewer")
    ann = world.browser(ANN)
    assert ann.ask("GET", "/photo?url=" + quote(SHOP, safe="")) == (200, {"photo": "data:image/jpeg;base64,shop"})
    for url in (TG, THIRD, HOME, "https://evil.example"):
        assert ann.ask("GET", "/photo?url=" + quote(url, safe="")) == (422, "unknown_account")
        assert ann.ask("POST", "/open", {"url": url}) == (422, "unknown_account")
    del world.street[SHOP]
    assert ann.ask("GET", "/photo?url=" + quote(SHOP, safe="")) == (503, "service_unavailable")


def test_a_person_never_reaches_the_accounts_or_people_of_another(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(EVE, THIRD, "owner")
    eve = world.browser(EVE)
    before = world.rows("SELECT * FROM members")
    for method, path, body in (("GET", "/people?url=" + quote(SHOP, safe=""), None),
                               ("POST", "/people", {"url": SHOP, "email": EVE, "role": "owner"}),
                               ("DELETE", "/people", {"url": SHOP, "email": ANN}),
                               ("DELETE", "/accounts", {"url": SHOP}), ("POST", "/open", {"url": SHOP})):
        assert eve.ask(method, path, body) == (422, "unknown_account"), path
    assert world.rows("SELECT * FROM members") == before
    assert eve.ask("GET", "/people?url=" + quote(THIRD, safe="")) == (200, {"people": [
        {"email": EVE, "role": "owner", "you": True, "by_key": False}]})


def test_only_an_owner_manages_the_people(world):
    world.grant(ANN, SHOP, "owner")
    for role in ("editor", "operator", "viewer"):
        email = role + "@example.com"
        world.grant(email, SHOP, role)
        who = world.browser(email)
        for method, path, body in (("GET", "/people?url=" + quote(SHOP, safe=""), None),
                                   ("POST", "/people", {"url": SHOP, "email": email, "role": "owner"}),
                                   ("DELETE", "/people", {"url": SHOP, "email": ANN})):
            assert who.ask(method, path, body) == (403, "not_owner"), (role, method)
    assert len(world.rows("SELECT * FROM members WHERE role='owner'")) == 1
    ann = world.browser(ANN)
    status, data = ann.ask("POST", "/people", {"url": SHOP, "email": "New@Example.com", "role": "operator"})
    assert status == 200 and {"email": "new@example.com", "role": "operator", "you": False, "by_key": False} in data["people"]
    assert world.browser("new@example.com").accounts() == {SHOP: "operator"}       # a person was made
    assert ann.ask("DELETE", "/people", {"url": SHOP, "email": EVE})[0] == 200


def owners(world):
    return world.rows(f"SELECT person_id FROM members WHERE url='{SHOP}' AND role='owner'")


def test_the_last_owner_stays(world):
    world.grant(ANN, SHOP, "owner")
    ann = world.browser(ANN)
    assert ann.ask("DELETE", "/people", {"url": SHOP, "email": ANN}) == (409, "last_owner")
    assert ann.ask("POST", "/people", {"url": SHOP, "email": ANN, "role": "editor"}) == (409, "last_owner")
    assert ann.ask("POST", "/people", {"url": SHOP, "email": ANN, "role": "owner"})[0] == 200
    assert ann.ask("POST", "/people", {"url": SHOP, "email": BOB, "role": "owner"})[0] == 200
    assert ann.ask("POST", "/people", {"url": SHOP, "email": ANN, "role": "viewer"}) == (200, {"people": []})
    assert ann.ask("GET", "/people?url=" + quote(SHOP, safe="")) == (403, "not_owner")
    assert len(owners(world)) == 1


@pytest.mark.parametrize("how", ["remove", "demote_self"])
def test_two_owners_at_once_leave_one(world, how):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, SHOP, "owner")
    pair = [(world.browser(ANN), ANN, BOB), (world.browser(BOB), BOB, ANN)]
    for _ in range(5):
        def act(number):
            who, mine, other = pair[number]
            if how == "remove":
                return who.ask("DELETE", "/people", {"url": SHOP, "email": other})[0]
            return who.ask("POST", "/people", {"url": SHOP, "email": mine, "role": "editor"})[0]

        statuses = together(2, act)
        assert statuses.count(200) == 1 and len(owners(world)) == 1, statuses
        world.grant(ANN, SHOP, "owner")
        world.grant(BOB, SHOP, "owner")


def test_asking_for_another_account(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, SHOP, "editor")
    ann, bob = world.browser(ANN), world.browser(BOB)
    for _ in range(2):
        status, data = ann.ask("POST", "/wanted", {"username": " @My.Shop "})
        assert status == 200 and [one["username"] for one in data["wanted"]] == ["my.shop"]
    assert bob.ask("GET", "/me")[1]["wanted"] == []
    assert bob.ask("POST", "/wanted", {"username": "x"}) == (403, "not_allowed")
    assert ann.ask("POST", "/wanted", {"username": "shop"}) == (409, "already_here")
    assert ann.ask("POST", "/wanted", {"username": "third"})[0] == 200      # nothing is told about accounts of others
    assert ann.ask("POST", "/wanted/cancel", {"username": "third"})[1]["wanted"][0]["username"] == "my.shop"
    for number in range(19):
        assert ann.ask("POST", "/wanted", {"username": f"n{number}"})[0] == 200
    assert ann.ask("POST", "/wanted", {"username": "one.more"}) == (409, "too_many")
    for name in ("", "a b", "a..b", "x" * 31, 5, None):
        assert ann.ask("POST", "/wanted", {"username": name}) == (422, "invalid_username"), name
    ann.ask("DELETE", "/accounts", {"url": SHOP})       # an owner of nothing can still take the own requests back
    status, data = ann.ask("POST", "/wanted/cancel", {"username": "my.shop"})
    assert status == 200 and "my.shop" not in [one["username"] for one in data["wanted"]]
    assert ann.ask("POST", "/wanted", {"username": "my.shop"}) == (403, "not_allowed")


# ---- what goes to the log and out of the computer

class Recorder(BaseHTTPRequestHandler):
    status, body = 200, b"{}"

    def do_GET(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.server.seen.append((self.path, dict(self.headers), self.rfile.read(length)))
        self.send_response(self.status)
        self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def recording(status=200, body=b"{}"):
    server = HTTPServer(("127.0.0.1", 0), type("Answer", (Recorder,), {"status": status, "body": body}))
    server.seen = []
    thread = serving(server)
    try:
        yield f"http://127.0.0.1:{server.server_port}", server.seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_the_letter_and_no_redirect_is_followed(caplog):
    with recording() as (url, seen):
        profile.mailer(url + "/api/code", "mail-key")(ANN, "123456", "ru")
    (path, headers, body), = seen
    assert path == "/api/code" and headers["Authorization"] == "Bearer mail-key"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"to": ANN, "code": "123456", "lang": "ru"}
    with recording(302) as (url, seen):
        profile.mailer(url + "/api/code", "mail-key")(ANN, "123456", "en")
        assert profile.ask_account(url + "/shop", "/me", "k" * 43) == (302, None)
    assert [one[0] for one in seen] == ["/api/code", "/shop/api/v1/me"]
    assert "status 302" in caplog.text and ANN not in caplog.text and "123456" not in caplog.text
    with recording(200, b"<html>") as (url, seen):
        assert profile.ask_account(url, "/me", "k" * 43) == (0, None)


def test_the_log_of_a_real_service_names_nobody(world, caplog):
    caplog.set_level(logging.DEBUG)
    world.grant(ANN, SHOP, "owner")
    key = world.panels[SHOP].key()
    ann = world.browser(ANN)
    code, cookie = world.letters[-1][1], ann.cookie.split("=")[1]
    ann.ask("POST", "/accounts", {"key": key})
    ann.ask("POST", "/people", {"url": SHOP, "email": BOB, "role": "viewer"})
    ann.walk(SHOP)
    ann.ask("POST", "/wanted", {"username": "x"})
    ann.enter(ANN, "000000")
    with recording(500) as (url, _):
        world.profile._send_mail = profile.mailer(url, "mail-key")
        world.browser().code(ANN)
    world.profile._send_mail = lambda to, code, lang: (_ for _ in ()).throw(ValueError(f"{to} {code}"))
    world.browser().code(BOB)
    world.profile._post = lambda url, notice: False
    ann.ask("POST", "/leave")
    world.profile.settle()
    assert "not accepted" in caplog.text and "not sent: ValueError" in caplog.text
    for secret in (ANN, BOB, code, cookie, key, "mail-key", SECRET):
        assert secret not in caplog.text


def test_without_mail_url_the_code_is_in_the_log(caplog):
    profile.log_code(ANN, "123456", "en")
    assert ANN in caplog.text and "123456" in caplog.text


# ---- settings, commands, the accounts' side

def toml(tmp_path, text):
    path = tmp_path / "profile.toml"
    path.write_text(text, encoding="utf-8")
    return path


GOOD = (f'url = "{HOME}"\nlisten = "127.0.0.1:8745"\nmail_url = "https://mail.example.com/api/code"\n'
        f'[[accounts]]\nname = "@shop"\nurl = "{HOME}/shop"\n')


def test_the_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    found = profile.load_config(toml(tmp_path, GOOD))
    assert (found.host, found.port, found.url, found.mail_url) == (
        "127.0.0.1", 8745, HOME, "https://mail.example.com/api/code")
    assert found.db == tmp_path / "profile.db" and found.static_dir is None
    exact = "https://mail.example.com/api/code/"            # the slash stays: the other path may be a redirect
    assert profile.load_config(toml(tmp_path, GOOD.replace("/api/code", "/api/code/"))).mail_url == exact
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    assert profile.load_config(toml(tmp_path, GOOD)).db == tmp_path / "state" / "profile.db"
    example = Path(__file__).parent.parent / "deploy" / "profile.toml"
    assert profile.load_config(example).accounts
    for bad in (GOOD.replace("https://mail", "http://mail"), GOOD.replace(f"{HOME}/shop", HOME),
                GOOD.replace(f"{HOME}/shop", "http://shop.example.com"), "other = 1\n" + GOOD,
                GOOD.replace("127.0.0.1:8745", "8745"), GOOD.replace(f'url = "{HOME}"\n', "", 1)):
        with pytest.raises(ValueError):
            profile.load_config(toml(tmp_path, bad))


ACCOUNT = 'name = "shop"\napp_id = "12345678901"\nlogin = "instagram"\npanel_url = "https://bot.example.com/shop"\n'


def test_the_profile_in_account_toml(tmp_path):
    path = tmp_path / "account.toml"

    def load(text, base=ACCOUNT):
        path.write_text(base + text, encoding="utf-8")
        return load_account(path)

    assert load("").panel_profile == ""
    assert load('[panel]\nprofile = "https://Panel.Example.com/"').panel_profile == HOME
    listed = f'[panel]\nprofile = "{HOME}"\naccounts = [{{name = "x", url = "{TG}"}}]'
    assert load(listed).panel_profile == HOME and load(listed).panel_accounts
    for bad in (f'[panel]\nprofile = "{SHOP}"', '[panel]\nprofile = "http://panel.example.com"',
                f'[panel]\nprofile = "{TG}"\naccounts = [{{name = "x", url = "{TG}"}}]', '[panel]\nprofile = ""',
                '[panel]\nprofile = 1'):
        with pytest.raises(ValueError):
            load(bad)
    with pytest.raises(ValueError, match="needs panel_url"):
        load(f'[panel]\nprofile = "{HOME}"', base=ACCOUNT.replace('panel_url = "https://bot.example.com/shop"\n', ""))


def test_the_sign_in_form_asks_where_the_profile_is(world):
    shop = world.panels[SHOP]
    assert shop.ask(None, "GET", "/accounts/door") == (200, {"profile": HOME})
    assert shop.ask(None, "GET", "/accounts/door?x=1") == (422, "invalid_query")
    shop.acc = dataclasses.replace(shop.acc, panel_profile="")
    assert shop.ask(None, "GET", "/accounts/door") == (200, {"profile": None})
    assert shop.ask(shop.key(), "GET", "/accounts")[1]["profile"] is None


def test_the_command_that_adds_the_first_owner(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    config = str(toml(tmp_path, GOOD))
    add = ["profile", "person", " Ann@Example.com", "--account", f"{HOME}/shop/", "--role", "owner", "--config", config]
    assert cli.main(add) == 0
    assert cli.main(["profile", "--config", config, *add[1:-2]]) == 0                  # twice is once
    store = profile.ProfileStore(tmp_path / "profile.db")
    with store.tx():
        assert [(row["email"], row["role"]) for row in store.people(f"{HOME}/shop")] == [(ANN, "owner")]
    store.close()
    for change in ((2, "nobody"), (4, f"{HOME}/other")):
        bad = list(add)
        bad[change[0]] = change[1]
        assert cli.main(bad) == 1
    assert "profile person:" in capsys.readouterr().out


def test_the_service_needs_its_secrets(tmp_path, monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    config = toml(tmp_path, GOOD)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name in ("panel_secret", "mail_key"):
        with pytest.raises((RuntimeError, OSError)):
            profile.serve(config, str(secrets))
        (secrets / name).touch(0o600)
        with pytest.raises(RuntimeError):
            profile.serve(config, str(secrets))
        (secrets / name).write_text(SECRET if name == "panel_secret" else "two words", encoding="utf-8")


def test_the_service_starts_from_the_command_line(tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "panel_secret").write_text(SECRET, encoding="utf-8")
    (secrets / "panel_secret").chmod(0o600)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = toml(tmp_path, GOOD.replace("8745", str(port)).replace("mail_url", "#"))
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent / "src")}
    env.pop("STATE_DIRECTORY", None)
    service = subprocess.Popen([sys.executable, "-m", "dmtrigger.cli", "profile", "--config", str(config), "--secrets",
                                str(secrets)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(200):
            try:
                assert request(port, "GET", "/api/profile/me")[0] == 401
                break
            except OSError:
                assert service.poll() is None
                time.sleep(0.05)
        else:
            pytest.fail("the service did not answer")
    finally:
        service.kill()
        service.wait(10)
    assert (tmp_path / "profile.db").is_file()


def test_the_unit():
    unit = (Path(__file__).parent.parent / "deploy" / "dmtrigger-profile.service").read_text(encoding="utf-8")
    assert "DynamicUser=yes" in unit and "StateDirectory=dmtrigger-profile\n" in unit
    assert re.findall(r"^LoadCredential=(\w+):/etc/dmtrigger-profile/secrets/\1$", unit, re.M) == ["panel_secret", "mail_key"]
    assert ("ExecStart=/usr/bin/python3 -I /opt/dmtrigger/bin/dmtrigger-run profile --config "
            "/etc/dmtrigger-profile/profile.toml\n") in unit


def test_an_account_session_ends_before_a_profile_session_can_expire():
    """Why an expired session needs no notice."""
    assert ACCOUNT_SESSION_S + HOUR < SESSION_S


def test_on_this_computer_the_cookie_goes_over_plain_http(world):
    world.grant(ANN, SHOP, "owner")
    world.profile.config = dataclasses.replace(world.config, url="http://127.0.0.1:8745")
    server = profile.make_server(world.profile, "127.0.0.1", 0)
    thread = serving(server)
    try:
        here = {"Origin": "http://127.0.0.1:8745", "Content-Type": "application/json"}
        _, headers, _ = request(server.server_address[1], "POST", "/api/profile/code", json.dumps({"email": ANN}), here)
        world.profile.settle()
        known = headers["Set-Cookie"].split(";")[0]
        assert re.fullmatch(r"dmt-browser=[A-Za-z0-9_-]{43}", known) and "Secure" not in headers["Set-Cookie"]
        body = json.dumps({"email": ANN, "code": world.letters[-1][1]})
        status, headers, _ = request(server.server_address[1], "POST", "/api/profile/enter", body, here | {"Cookie": known})
        assert status == 200 and "Strict-Transport-Security" not in headers
        assert re.fullmatch(r"dmt=[A-Za-z0-9_-]{43}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000",
                            headers["Set-Cookie"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_the_owner_sees_who_came_with_a_key(world):
    world.grant(ANN, SHOP, "owner")
    world.grant(BOB, TG, "viewer")
    world.grant(EVE, SHOP, "viewer")
    ann, bob, eve = world.browser(ANN), world.browser(BOB), world.browser(EVE)
    shop = world.panels[SHOP]
    for visitor in (bob, eve):
        assert visitor.ask("POST", "/accounts", {"key": shop.key("write")})[0] == 200

    def by_key():
        status, data = ann.ask("GET", "/people?url=" + quote(SHOP, safe=""))
        assert status == 200
        return {row["email"]: (row["role"], row["by_key"]) for row in data["people"]}

    assert by_key() == {ANN: ("owner", False), BOB: ("editor", True), EVE: ("editor", True)}
    bob.ask("POST", "/leave")
    assert by_key()[BOB] == ("editor", True)
    # a role that the owner gives is the owner's own decision
    assert ann.ask("POST", "/people", {"url": SHOP, "email": BOB, "role": "viewer"})[0] == 200
    assert by_key()[BOB] == ("viewer", False)
