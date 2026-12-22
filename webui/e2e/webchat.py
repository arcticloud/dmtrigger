"""The chat for a site when things go wrong: a sleeping laptop, a lost network, a deleted conversation, a full storage.

    pip install playwright && playwright install chromium
    python webui/e2e/webchat.py                 needs no server: the answers come from this script
    python webui/e2e/webchat.py --script FILE   the same for another version of src/dmtrigger/webchat.js
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import Browser, Error, Page, Route, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SITE = "http://shop.test"
STATE = f"site-chat:{SITE}/chat/"
LOOK = {"title": "Shop", "greeting": "Hello", "color": None, "privacy_url": None}
PAGE = '<!doctype html><html lang="en"><body><h1>Shop</h1><script src="/chat.js"></script></body></html>'
FULL = "Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError') }"


class Server:
    """Answers like webchat.py. ``silent`` requests are taken and never answered, ``held`` ones wait for release()."""

    def __init__(self, browser: Browser, script: str) -> None:
        self.context = browser.new_context()
        self.context.route(f"{SITE}/**", self.answer)
        self.script = script.replace("/* settings */ {}", json.dumps(LOOK), 1)
        self.talks: dict[str, list[dict]] = {}
        self.calls: list[tuple] = []            # (name, key, after or body)
        self.waiting: list[tuple[Route, str, int]] = []
        self.number, self.keys = 0, 0
        self.taken: list[Route] = []
        self.silent: set[str] = set()
        self.lost = self.held = self.busy = False
        self.polls = self.most = 0              # requests for messages that are open now, and the most there were

    def tab(self, *, before: str = "") -> Page:
        page = self.context.new_page()
        page.clock.install()
        if before:
            page.add_init_script(before)
        page.on("request", lambda r: self.count(r, 1))
        page.on("requestfailed", lambda r: self.count(r, -1))
        page.on("requestfinished", lambda r: self.count(r, -1))
        page.goto(SITE)
        page.wait_for_selector(".launcher")
        page.wait_for_timeout(100)
        return page

    def count(self, request, step: int) -> None:
        if "/chat/messages?" in request.url:
            self.polls += step
            self.most = max(self.most, self.polls)

    def talk(self, *texts: str) -> str:
        """A conversation that exists already."""
        self.keys += 1
        key = f"key-{self.keys}"
        self.talks[key] = []
        for text in texts:
            self.put(key, text)
        return key

    def put(self, key: str, text: str, who: str = "bot", **more) -> dict:
        self.number += 1
        row = {"id": self.number, "at": 0, "from": who, "text": text, **more}
        self.talks[key].append(row)
        return row

    def says(self, key: str, text: str, **more) -> None:
        self.put(key, text, **more)
        self.release()

    def release(self) -> None:
        self.held = False
        waiting, self.waiting = self.waiting, []
        for route, key, after in waiting:
            self.deliver(route, key, after)

    def deliver(self, route: Route, key: str, after: int) -> None:
        rows = [row for row in self.talks.get(key, ()) if row["id"] > after]
        if self.held or not rows and key in self.talks and "wait=0" not in route.request.url and not self.busy:
            self.waiting.append((route, key, after))
            return
        try:
            if key not in self.talks:
                route.fulfill(status=401, json={"error": "session"})
            else:
                route.fulfill(json={"messages": rows})
        except Error:
            pass                                # the page has already given up on it

    def answer(self, route: Route) -> None:
        request = route.request
        self.taken.append(route)
        path = request.url.removeprefix(SITE).partition("?")[0]
        if path == "/":
            return route.fulfill(content_type="text/html", body=PAGE)
        if path == "/chat.js":
            return route.fulfill(content_type="text/javascript; charset=utf-8", body=self.script)
        if not path.startswith("/chat/"):
            return route.fulfill(status=404)
        name = "poll" if request.method == "GET" else path.removeprefix("/chat/")
        key = (request.headers.get("authorization") or "").removeprefix("Bearer ")
        body = request.post_data_json if name == "messages" else int(request.url.partition("after=")[2].partition("&")[0] or 0)
        self.calls.append((name, key, body))
        if name == "session" and name not in self.silent:
            return route.fulfill(status=201, json={"key": self.talk()})
        if name == "poll" and name not in self.silent:
            return self.deliver(route, key, body)
        if name == "messages" and key in self.talks:
            known = [row for row in self.talks[key] if row.get("client_id") == body["id"]]
            if "button" in body and not any(row["id"] == body["message"] for row in self.talks[key]):
                return route.fulfill(status=422, json={"error": "button"})
            row = known[0] if known else self.put(key, body.get("text", "a press"), "visitor", client_id=body["id"])
            if self.lost:
                return route.abort()
            if name not in self.silent:
                route.fulfill(status=202, json={"id": row["id"]})
                self.release() if not self.held else None
        elif name not in self.silent:
            route.fulfill(status=401, json={"error": "session"})
        return None

    def close(self) -> None:
        for route in self.taken:                # nothing may stay open
            try:
                route.abort()
            except Error:
                pass
        self.context.close()

    def made(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]


def remember(key: str, seen: int = 0) -> str:
    """The browser has been here before."""
    return f"localStorage.getItem({STATE!r}) || localStorage.setItem({STATE!r}, {json.dumps(json.dumps({'key': key, 'seen': seen}))})"


def rows(page: Page) -> list[str]:
    return page.locator(".log .bubble").all_inner_texts()


def write(page: Page, text: str) -> None:
    page.fill("textarea", text)
    page.keyboard.press("Enter")


def soon(page: Page, check, what: str, timeout: int = 700) -> None:
    for _ in range(timeout // 50):
        if check():
            return
        page.wait_for_timeout(50)
    raise AssertionError(what)


def a_poll_that_hangs_ends(server: Server) -> None:
    page = server.tab(before=remember(server.talk("old"), 1))
    server.silent = {"poll"}
    page.click(".launcher")
    page.wait_for_timeout(200)
    server.silent.clear()
    server.put("key-1", "missed")
    page.clock.fast_forward(31_000)
    page.clock.fast_forward(2_000)
    expect(page.locator(".log")).to_contain_text("missed", timeout=2000)


def after_sleep_and_a_new_network_it_asks_at_once(server: Server) -> None:
    page = server.tab(before=remember(server.talk("old"), 1))
    page.click(".launcher")
    page.wait_for_timeout(300)
    for wake in (lambda: page.clock.fast_forward(600_000), lambda: page.evaluate("dispatchEvent(new Event('online'))")):
        before = len(server.made("poll"))
        server.silent = {"poll"}
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")      # this one hangs
        page.wait_for_timeout(200)
        server.silent.clear()
        hanging = len(server.made("poll"))
        assert hanging > before
        wake()
        soon(page, lambda: len(server.made("poll")) > hanging, "no request after the wake")
    page.wait_for_timeout(300)
    assert server.polls == 1, f"{server.polls} polls are open"


def a_post_that_hangs_is_repeated_with_the_same_id(server: Server) -> None:
    page = server.tab()
    page.click(".launcher")
    server.silent = {"messages"}
    write(page, "one")
    page.wait_for_timeout(300)
    server.silent.clear()
    page.clock.fast_forward(16_000)
    soon(page, lambda: len(server.made("messages")) == 2, "the message was not repeated", 1500)
    assert len({call[2]["id"] for call in server.made("messages")}) == 1
    page.wait_for_timeout(300)
    assert rows(page) == ["Hello", "one"] and page.locator(".problem, .sending").count() == 0
    server.silent = {"messages"}                        # and when it stays lost, the next one still goes
    write(page, "two")
    page.wait_for_timeout(200)
    for _ in range(2):
        page.clock.fast_forward(16_000)
        page.wait_for_timeout(200)
    server.silent.clear()
    write(page, "three")
    soon(page, lambda: "three" in [row["text"] for row in server.talks["key-1"]], "the queue is stuck", 1500)


def an_answer_comes_at_once_after_a_pause_of_the_polls(server: Server) -> None:
    page = server.tab(before=remember(server.talk("old"), 1))
    server.busy = True                                  # everybody's places are taken: empty answers, 4 s apart
    page.click(".launcher")
    page.wait_for_timeout(500)
    server.busy, before = False, len(server.made("poll"))
    write(page, "hi")
    soon(page, lambda: len(server.made("poll")) > before, "the chat sleeps on after a message")
    server.says("key-1", "answer")
    expect(page.locator(".log")).to_contain_text("answer", timeout=700)
    page.wait_for_timeout(300)
    assert server.polls == 1 and server.most == 1, (server.polls, server.most)


def a_text_goes_once_into_a_new_conversation(server: Server) -> None:
    page = server.tab(before=remember(server.talk("old 1", "old 2"), 2))
    page.click(".launcher")
    page.wait_for_timeout(300)
    server.talks.clear()                                # deleted on the server, nobody has told the open request
    server.number = 0
    write(page, "again")
    soon(page, lambda: server.talks.get("key-2"), "no new conversation")
    page.wait_for_timeout(300)
    assert rows(page) == ["Hello", "again"], rows(page)
    server.says("key-2", "welcome back")
    expect(page.locator(".log")).to_contain_text("welcome back", timeout=700)
    assert [call[1] for call in server.made("messages")] == ["key-1", "key-2"] and len(server.made("session")) == 1
    assert page.locator(".problem, .sending").count() == 0 and server.polls == 1


def an_old_button_opens_no_conversation(server: Server) -> None:
    server.talk("old")
    server.put("key-1", "Send it?", buttons=[{"title": "Yes", "press": 0}])
    page = server.tab(before=remember("key-1", 2))
    page.click(".launcher")
    page.wait_for_selector(".action")
    server.talks.clear()
    page.click(".action")
    expect(page.locator(".problem")).to_contain_text("does not work any more", timeout=1000)
    page.wait_for_timeout(300)
    assert rows(page) == ["Hello", "Yes"], rows(page)
    assert not server.made("session") and len(server.made("messages")) == 1
    write(page, "then a text")
    soon(page, lambda: server.talks.get("key-2"), "no new conversation")


def a_full_storage_does_not_stop_the_chat(server: Server) -> None:
    for before in (FULL, f"{remember('dead', 5)}; {FULL}"):         # nothing stored; a dead key that cannot be replaced
        sessions = len(server.made("session"))
        page = server.tab(before=before)
        page.click(".launcher")
        write(page, "hi")
        page.wait_for_timeout(400)
        write(page, "there")
        page.wait_for_timeout(400)
        assert page.locator(".problem, .sending").count() == 0, "not sent"
        assert len(server.made("session")) == sessions + 1 and [r["text"] for r in server.talks[f"key-{server.keys}"]] == ["hi", "there"]
        page.close()


def a_message_that_did_arrive_loses_its_complaint(server: Server) -> None:
    page = server.tab(before=remember(server.talk("old"), 1))
    page.click(".launcher")
    page.wait_for_timeout(300)
    server.lost = True
    write(page, "hi")
    expect(page.locator(".problem")).to_be_visible(timeout=1000)
    server.lost = False
    server.says("key-1", "answer")
    expect(page.locator(".log")).to_contain_text("answer", timeout=700)
    assert page.locator(".problem").count() == 0, "it still says that the message was not sent"


def what_was_read_stays_read(server: Server) -> None:
    server.talk("one", "two", "three")
    server.held = True
    page = server.tab(before=remember("key-1", 3))
    page.click(".launcher")                             # before the history has come
    page.wait_for_timeout(200)
    page.click(".launcher")
    seen = page.evaluate(f"JSON.parse(localStorage.getItem({STATE!r})).seen")
    assert seen == 3, f"seen went back to {seen}"
    server.release()
    page.wait_for_timeout(300)
    assert page.locator(".badge").is_hidden()


def another_tab_clears_the_badge(server: Server) -> None:
    server.talk("one")
    first = server.tab(before=remember("key-1", 1))
    server.put("key-1", "two")
    first.clock.fast_forward(29_000)                    # no gap that looks like sleep: the closed chat looks in by itself
    first.clock.fast_forward(2_000)
    expect(first.locator(".badge")).to_have_text("1", timeout=2000)
    second = server.tab()
    second.click(".launcher")
    second.wait_for_selector("text=two")
    expect(first.locator(".badge")).to_be_hidden(timeout=1000)


def messages_stand_in_the_order_of_the_server(server: Server) -> None:
    server.talk("one", "two", "three")
    server.held = True
    page = server.tab(before=remember("key-1", 3))
    page.click(".launcher")
    write(page, "mine")
    page.wait_for_timeout(200)
    server.release()
    page.wait_for_timeout(300)
    assert rows(page) == ["Hello", "one", "two", "three", "mine"], rows(page)
    server.lost = server.held = True                    # one that seems lost and one after it
    write(page, "four")
    expect(page.locator(".problem")).to_be_visible(timeout=1000)
    server.lost = False
    server.talks["key-1"].pop()                         # it really was: the repeat gets a later number
    write(page, "five")
    page.wait_for_timeout(200)
    page.click(".problem button")
    page.wait_for_timeout(200)
    server.release()
    page.wait_for_timeout(300)
    assert rows(page)[-3:] == ["mine", "five", "four"], rows(page)
    assert page.locator(".problem, .sending").count() == 0


CASES = [a_poll_that_hangs_ends, after_sleep_and_a_new_network_it_asks_at_once, a_post_that_hangs_is_repeated_with_the_same_id,
         an_answer_comes_at_once_after_a_pause_of_the_polls, a_text_goes_once_into_a_new_conversation,
         an_old_button_opens_no_conversation, a_full_storage_does_not_stop_the_chat, a_message_that_did_arrive_loses_its_complaint,
         what_was_read_stays_read, another_tab_clears_the_badge, messages_stand_in_the_order_of_the_server]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--script", type=Path, default=ROOT / "src" / "dmtrigger" / "webchat.js")
    script = parser.parse_args().script.read_text(encoding="utf-8")
    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for case in CASES:
            server = Server(browser, script)
            errors: list[str] = []
            server.context.on("weberror", lambda error, errors=errors: errors.append(str(error.error)))
            try:
                case(server)
                assert not errors, errors
                print("ok    ", case.__name__)
            except (AssertionError, Error) as reason:
                failed += 1
                print("FAILED", case.__name__, "|", str(reason).strip().splitlines()[0])
            server.close()
        browser.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
