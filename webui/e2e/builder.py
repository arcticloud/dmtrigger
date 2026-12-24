"""Builds a flow the way a person does, with a mouse and a keyboard, and checks that nothing gets lost.

    pip install playwright && playwright install chromium
    npm --prefix webui run build
    python webui/e2e/builder.py                 starts its own demo panel and stops it afterwards
    python webui/e2e/builder.py --shots DIR     also saves a picture of every stage
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def start_demo() -> tuple[subprocess.Popen[str], str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([sys.executable, "-m", "dmtrigger.cli", "demo", "--port", str(port), "--lang", "en", "--static", str(ROOT / "webui" / "dist")],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    assert demo.stdout
    for line in demo.stdout:
        found = re.search(r"(http://\S+/#token=\S+)", line)
        if found:
            return demo, found.group(1)
    raise SystemExit("The demo panel did not start.")


class Person:
    """What a person does with the builder."""

    def __init__(self, page: Page, shots: Path | None) -> None:
        self.page, self.shots, self.count = page, shots, 0

    def shot(self, name: str) -> None:
        if self.shots:
            self.page.wait_for_timeout(450)
            self.page.screenshot(path=str(self.shots / f"{self.count:02}-{name}.png"))
            self.count += 1

    def cards(self, kind: str = "") -> int:
        return self.page.locator(f'.step[data-kind="{kind}"]' if kind else ".step").count()

    def drag(self, handle, dx: int, dy: int) -> None:
        # The canvas may still be gliding to the new card: a person waits until it stops.
        box = handle.bounding_box()
        for _ in range(40):
            self.page.wait_for_timeout(60)
            last, box = box, handle.bounding_box()
            if box == last:
                break
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + dx / 2, y + dy / 2, steps=8)
        self.page.mouse.move(x + dx, y + dy, steps=8)
        self.page.mouse.up()

    def pick(self, step: str) -> None:
        self.page.locator(f'.picker [data-step="{step}"]').click()
        expect(self.page.locator(".picker")).to_have_count(0)

    def write(self, text: str) -> None:
        """A new step takes the cursor by itself, so the person just types."""
        expect(self.page.locator(".sheet .rich").first).to_be_focused()
        self.page.keyboard.type(text)

    def free(self, kind: str):
        return self.page.locator(f'.step[data-kind="{kind}"] .port:not([data-linked])')


def choose_posts(person: Person) -> None:
    """Posts are chosen by picture, by words of the caption, by a link or by the number."""
    page = person.page
    page.get_by_role("button", name="The ones I choose").click()
    page.get_by_role("button", name="Choose posts").click()
    posts, search = page.locator("dialog[open] button.post"), page.locator("dialog[open] input[type=search]")
    expect(posts).to_have_count(12)
    posts.first.click()
    person.shot("posts")
    page.get_by_role("button", name="Show older posts").click()
    expect(posts).to_have_count(14)
    search.fill("BAG for a day")
    expect(posts).to_have_count(1)
    posts.click()
    search.fill("https://www.instagram.com/reel/demo4/?igsh=abc")
    expect(posts).to_have_count(1)
    expect(posts).to_contain_text("one lamp and a phone")
    page.get_by_text("Add a post by its number").click()
    page.get_by_label("Post number").fill("17900000000000001")
    page.keyboard.press("Enter")
    expect(page.locator("dialog[open] .posts__count")).to_have_text("3 posts are chosen")
    page.get_by_role("button", name="Done").click()
    chosen = page.locator(".posts-chosen li")
    expect(chosen).to_have_count(3)
    chosen.last.get_by_role("button").click()
    expect(chosen).to_have_count(2)


def build(person: Person) -> str:
    page = person.page
    page.get_by_role("button", name="New flow").click()
    person.shot("gallery")
    page.locator('[data-template="blank"]').click()
    page.wait_for_url(re.compile(r"#/flows/.+"))
    flow = page.url.rsplit("/", 1)[1]
    expect(page.locator(".step")).to_have_count(1)
    page.locator(".top__name input").fill("Guide for followers")

    # What starts it.
    page.locator(".cause--add").click()
    person.shot("triggers")
    page.locator('[data-trigger="comment_keyword"]').click()
    page.get_by_placeholder("guide").fill("guide")
    page.keyboard.press("Enter")
    expect(page.locator(".step .chip", has_text="guide")).to_be_visible()
    choose_posts(person)
    person.shot("trigger")

    # The first message, by a click on the plus of the start card.
    person.free("start").click()
    expect(page.locator(".picker")).to_be_visible()
    person.shot("picker")
    person.pick("message")
    person.write("Hi! The guide is ready.")
    expect(page.locator(".step .tap", has_text="Send it to me")).to_be_visible()
    person.shot("first-message")

    # A pause, by leading a line from the button to an empty place.
    person.drag(person.free("message").first, 150, 90)
    person.shot("dropped")
    person.pick("delay")
    expect(page.locator('.step[data-kind="delay"]')).to_contain_text("5 seconds")

    # The message with a link.
    page.keyboard.press("Escape")
    person.free("delay").click()
    person.pick("message")
    person.write("Here it is.")
    page.get_by_role("button", name="Add a button").click()
    page.get_by_text("Opens a link").click()
    page.get_by_label("Text on the button").fill("Open the guide")
    page.get_by_label("Link", exact=True).fill("https://example.com/guide")
    person.shot("link")

    # A tag that does not exist yet.
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    person.free("message").last.click()
    person.pick("tag")
    page.locator(".sheet .combo").first.click()
    page.keyboard.type("Has the guide")
    person.shot("new-tag")
    page.keyboard.press("Enter")
    expect(page.locator('.step[data-kind="action"]')).to_contain_text("Has the guide")
    page.keyboard.press("Escape")
    return flow


def rearrange(person: Person) -> None:
    """Undo, insert into a line, delete, copy, tidy: the flow must come out the same."""
    page = person.page
    page.locator(".react-flow__pane").click(position={"x": 30, "y": 30})
    expect(page.locator(".step")).to_have_count(5)
    page.locator('.step[data-kind="action"] .kind').click()
    page.keyboard.press("Delete")
    expect(page.locator(".step")).to_have_count(4)
    page.keyboard.press("Control+z")
    expect(page.locator(".step")).to_have_count(5)
    page.keyboard.press("Control+Shift+z")
    expect(page.locator(".step")).to_have_count(4)
    page.keyboard.press("Control+z")
    expect(page.locator(".step")).to_have_count(5)

    page.get_by_role("button", name="Show everything").click()
    page.wait_for_timeout(500)
    page.locator(".line__plus").nth(1).click()
    person.pick("condition")
    expect(page.locator(".step")).to_have_count(6)
    person.shot("inserted")
    page.keyboard.press("Escape")
    page.keyboard.press("Control+z")
    expect(page.locator(".step")).to_have_count(5)

    page.locator('.step[data-kind="delay"] .kind').click()
    page.keyboard.press("Control+c")
    page.keyboard.press("Control+v")
    expect(page.locator(".step")).to_have_count(6)
    page.keyboard.press("Delete")
    expect(page.locator(".step")).to_have_count(5)
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Tidy up").click()
    page.wait_for_timeout(600)
    person.shot("tidy")


def rehearse(person: Person) -> None:
    page = person.page
    page.get_by_role("button", name="Test", exact=True).click()
    tap = page.locator(".say__tap[data-live]", has_text="Send it to me")
    expect(tap).to_be_visible(timeout=10_000)
    person.shot("test-start")
    tap.click()
    expect(page.locator(".say")).to_contain_text("5 seconds later", timeout=10_000)
    expect(page.locator(".say")).to_contain_text("Here it is.", timeout=10_000)
    expect(page.locator(".say")).to_contain_text("The conversation ends here.", timeout=10_000)
    person.shot("test-end")
    page.locator(".tester").get_by_role("button", name="Close").click()


def open_new(page: Page, spec: dict) -> None:
    """A flow that came through the API, opened in the builder."""
    status = page.evaluate("""(spec) => fetch('/api/v1/flows', { method: 'POST', body: JSON.stringify(spec), headers: {
        'Content-Type': 'application/json', Authorization: `Bearer ${sessionStorage.getItem('dmtrigger-key:/')}` } }).then((reply) => reply.status)""",
        {"schema": 1, **spec})
    assert status == 201, status
    page.goto(page.url.split("#")[0] + f"#/flows/{spec['id']}")


def foreign_picture(page: Page) -> None:
    """A picture in somebody else's flow file is not asked for until the person clicks."""
    asked = []
    def answer(route) -> None:
        asked.append(route.request.url)
        route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg"/>')
    page.route("https://pictures.example.net/**", answer)
    open_new(page, {"id": "foreign", "name": "Foreign", "entry": "start", "variables": {}, "triggers": [], "nodes": {
        "start": {"type": "start", "next": "hello"}, "end": {"type": "end"},
        "hello": {"type": "message", "blocks": [{"type": "text", "text": "Hello"}, {"type": "image", "url": "https://pictures.example.net/a.svg"}], "next": "end"}}})
    ask = page.get_by_role("button", name="Show the picture from pictures.example.net")
    expect(ask).to_be_visible()
    assert page.locator(".shot img").count() == 0 and not asked
    ask.click()
    expect(page.locator(".shot img")).to_have_count(1)
    expect(ask).to_have_count(0)
    page.unroute("https://pictures.example.net/**")
    assert asked == ["https://pictures.example.net/a.svg"]


def rehearse_live(page: Page, shot) -> None:
    """The same flow answers a post and a live, but Instagram has no public replies under a live."""
    words = [{"id": "post", "type": "comment_keyword", "match": {"whole_word": ["guide"]}}, {"id": "live", "type": "live_comment", "match": {"whole_word": ["price"]}}]
    steps = {"start": {"type": "start", "next": "hi"},
             "hi": {"type": "message", "next": "public", "blocks": [{"type": "text", "text": "Hi! It is ready."}, {"type": "buttons", "buttons": [
                 {"id": "take", "type": "postback", "title": "Take it", "next": "here"}]}]},
             "public": {"type": "message", "delivery": "comment_reply", "blocks": [{"type": "text", "text": "Look in your messages"}], "next": "end"},
             "here": {"type": "message", "blocks": [{"type": "text", "text": "Here it is."}], "next": "end"}, "end": {"type": "end"}}
    open_new(page, {"id": "on_air", "name": "On air", "entry": "start", "variables": {}, "triggers": words, "nodes": steps})
    page.get_by_role("button", name="Test", exact=True).click()
    chat, tap = page.locator(".say"), page.locator(".say__tap[data-live]")
    expect(chat).to_contain_text("Look in your messages", timeout=10_000)
    page.locator(".tester__start select").select_option("live")
    expect(chat).to_contain_text("commented on your live", timeout=10_000)
    expect(tap).to_be_visible(timeout=10_000)
    expect(chat).to_contain_text("price")
    tap.click()
    expect(chat).to_contain_text("Here it is.", timeout=10_000)
    expect(chat).to_contain_text("The conversation ends here.", timeout=10_000)
    expect(chat).not_to_contain_text("Look in your messages")
    shot("live-test")


def come_from_outside(page: Page, shot) -> None:
    """A link with a label and an ad start the same flow; the panel gives the ready link."""
    open_new(page, {"id": "outside", "name": "From outside", "entry": "start", "variables": {}, "triggers": [], "nodes": {
        "start": {"type": "start", "next": "hi"}, "end": {"type": "end"},
        "hi": {"type": "message", "blocks": [{"type": "text", "text": "You came with {{trigger.ref}}."}], "next": "end"}}})
    page.locator(".cause--add").click()
    page.locator('[data-trigger="ref_link"]').click()
    label = page.get_by_label("Label of the link")
    label.press_sequentially("Sum мer 26")
    expect(label).to_have_value("Sum-er-26")
    label.fill("Summer_26")
    link = page.get_by_label("Ready link with the label Summer_26")
    expect(link).to_have_value(re.compile(r"^https://ig\.me/m/[\w.]+\?ref=Summer_26$"))
    shot("link")
    page.get_by_role("button", name="Another link").click()
    page.get_by_label("One more label").fill("summer_26")
    page.get_by_role("button", name="Add a trigger").last.click()
    page.locator('[data-trigger="ad_click"]').click()
    page.get_by_role("button", name="Only the ones I name").click()
    page.get_by_label("Numbers of the ads").fill("my ad")
    page.keyboard.press("Enter")
    expect(page.get_by_text("The number of an ad has only digits.")).to_be_visible()
    page.get_by_label("Numbers of the ads").fill("120210000000000001")
    page.keyboard.press("Enter")
    page.get_by_label("Labels from the ads").fill("Promo")
    page.keyboard.press("Enter")
    shot("ad")
    page.get_by_role("button", name="Test", exact=True).click()
    chat, start = page.locator(".say"), page.locator(".tester__start select")
    expect(chat).to_contain_text("Opened your link: Summer_26", timeout=10_000)
    expect(chat).to_contain_text("You came with Summer_26.", timeout=10_000)
    start.select_option(index=1)
    expect(chat).to_contain_text("Came from your ad", timeout=10_000)
    expect(chat).to_contain_text("You came with Promo.", timeout=10_000)
    shot("ad-test")
    page.locator(".tester").get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator(".top .badge", has_text="Live")).to_be_visible(timeout=10_000)
    matches = [trigger["match"] for trigger in draft_of(page, "outside")["draft"]["triggers"]]
    assert matches == [{"ref": ["Summer_26", "summer_26"], "cooldown_s": 600},
                       {"ad_ids": ["120210000000000001"], "ref": ["Promo"], "cooldown_s": 600}], matches


def meet_the_future(page: Page, shot) -> None:
    """A newer server knows more than this panel: unknown things are shown, nothing breaks and they are saved as they came."""
    open_new(page, {"id": "future", "name": "Future", "entry": "start", "variables": {}, "triggers": [], "nodes": {
        "start": {"type": "start", "next": "hi"}, "hi": {"type": "message", "blocks": [{"type": "text", "text": "Hi"}], "next": "end"},
        "end": {"type": "end"}}})
    expect(page.locator(".canvas[data-ready]")).to_be_visible()
    trigger = {"id": "wave", "type": "hologram", "match": {"whole_word": 7, "frequency": [1, 2.5]}}
    step = {"type": "teleport", "power": 9, "doors": [{"id": "a", "next": "deeds"}, {"id": "b", "next": "end"}], "ui": {"x": 700, "y": 0}}
    deeds = {"type": "action", "next": "end", "actions": [{"type": "sing", "song": {"title": "la"}}], "ui": {"x": 1100, "y": 0}}
    sent: list[dict] = []

    def newer(document: dict) -> dict:
        draft = document["draft"]
        draft["triggers"] = [trigger]
        draft["nodes"] |= {"gate": step, "deeds": deeds}
        draft["nodes"]["hi"]["next"] = "gate"
        return document

    def one(route) -> None:
        if route.request.method == "PUT":
            sent.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "data": {**latest, "draft": sent[-1], "revision": f"r{len(sent)}"}})
        else:
            route.fulfill(json={"ok": True, "data": latest})

    def every(route) -> None:
        reply = route.fetch()
        answer = reply.json()
        answer["data"] = [newer(flow) if flow["id"] == "future" else flow for flow in answer["data"]]
        route.fulfill(response=reply, json=answer)

    latest = newer(draft_of(page, "future"))
    page.route("**/api/v1/flows/future", one)
    page.route(re.compile(r"/api/v1/flows(\?.*)?$"), every)
    page.goto(page.url.split("#")[0] + "#/flows")
    page.reload()
    page.get_by_role("link", name="Future").click()
    expect(page.locator(".canvas[data-ready]")).to_be_visible()
    strange = page.locator('.step[data-kind="teleport"]')
    expect(strange).to_contain_text("This version of the panel does not know this step")
    expect(page.locator('.step[data-kind="action"]')).to_contain_text("Unknown action")
    shot("future")
    page.locator('.step[data-kind="action"] .kind').first.click()
    expect(page.locator(".sheet")).to_contain_text("does not know this step")
    page.wait_for_timeout(500)                      # the canvas glides to the chosen card first
    page.get_by_role("button", name="Show everything").click()
    page.wait_for_timeout(500)
    page.locator(".cause").first.click()
    expect(page.locator(".sheet")).to_contain_text("does not know this step")
    strange.locator(".kind").click()
    expect(page.locator(".sheet")).to_contain_text("does not know this step")
    page.locator(".top__name input").fill("Still here")
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.locator(".phone")).to_be_visible()
    page.wait_for_timeout(1500)

    def data(document: dict) -> dict:
        return {key: value for key, value in document.items() if key != "ui"}

    saved = sent[-1]
    assert saved["name"] == "Still here" and saved["triggers"] == [trigger]
    assert data(saved["nodes"]["gate"]) == data(step) and data(saved["nodes"]["deeds"]) == data(deeds), saved["nodes"]
    assert saved["nodes"]["end"]["type"] == "end" and set(saved["nodes"]) == {"start", "hi", "gate", "deeds", "end"}, saved["nodes"]
    page.unroute("**/api/v1/flows/future")
    page.unroute(re.compile(r"/api/v1/flows(\?.*)?$"))


def lose_a_sequence(page: Page, shot) -> None:
    """A step that adds people to a deleted sequence is marked and keeps the flow from going live."""
    steps = {"start": {"type": "start", "next": "add"}, "end": {"type": "end"},
             "add": {"type": "action", "actions": [{"type": "subscribe_sequence", "sequence": "long-gone"}], "next": "end"}}
    open_new(page, {"id": "lost", "name": "Lost", "entry": "start", "variables": {}, "nodes": steps,
                    "triggers": [{"id": "word", "type": "dm_keyword", "match": {"whole_word": ["news"]}}]})
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator(".sheet")).to_contain_text("This sequence no longer exists")
    shot("lost-sequence")
    page.locator(".sheet .combo").first.click()
    page.locator(".combo__list [role=option]").first.click()
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator(".top .badge", has_text="Live")).to_be_visible(timeout=10_000)


def draft_of(page: Page, flow: str) -> dict:
    """The draft as the server has it, asked with the token the panel itself uses."""
    with page.expect_response(lambda reply: reply.url.endswith(f"/flows/{flow}") and reply.request.method == "GET") as caught:
        page.reload()
    expect(page.locator(".canvas[data-ready]")).to_be_visible()
    return caught.value.json()["data"]


def stop_halfway(page: Page) -> None:
    """An unfinished flow is on the server, not in this browser, and cannot go live."""
    page.goto(page.url.split("#")[0] + "#/flows")
    page.get_by_role("button", name="New flow").click()
    page.locator('[data-template="blank"]').click()
    page.wait_for_url(re.compile(r"#/flows/flow_.+"))
    flow = page.url.rsplit("/", 1)[1]
    page.locator('.step[data-kind="start"] .port:not([data-linked])').click()
    page.locator('.picker [data-step="message"]').click()
    expect(page.locator(".step")).to_have_count(2)
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    assert page.evaluate("Object.keys(localStorage).filter((key) => key.startsWith('dmtrigger-draft:'))") == []
    saved = draft_of(page, flow)
    assert [issue["blocking"] for issue in saved["issues"]] == [True, False], saved["issues"]
    expect(page.locator(".step")).to_have_count(2)
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.get_by_text("Fix the marked steps first").first).to_be_visible()

    # Work an older panel kept only in the browser is sent to the server when the flow is opened.
    draft = saved["draft"]
    message = next(node for node in draft["nodes"].values() if node["type"] == "message")
    message["blocks"] = [{"type": "text", "text": "x" * 1200}]
    page.evaluate("([key, value]) => localStorage.setItem(key, value)", [f"dmtrigger-draft:{flow}", json.dumps({"base": saved["updated_at"], "spec": draft})])
    draft_of(page, flow)
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    assert "x" * 1200 in json.dumps(draft_of(page, flow)["draft"])


def stop_and_start(person: Person, flow: str) -> None:
    page = person.page
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("menuitem", name="Stop the flow").click()
    expect(page.locator("dialog[open]")).to_contain_text("already inside")
    person.shot("stop")
    page.locator("dialog[open]").get_by_role("button", name="Stop the flow").click()
    expect(page.locator(".top .badge", has_text="Stopped")).to_be_visible()
    assert draft_of(page, flow)["active_version"] is None
    expect(page.locator(".top .badge", has_text="Stopped")).to_be_visible()
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator(".top .badge", has_text="Live")).to_be_visible(timeout=10_000)


def meet_somebody_else(page: Page, link: str) -> None:
    """Two windows edit one flow: the second one is asked and nobody's work disappears silently."""
    flow = page.url.rsplit("/", 1)[1]
    other = page.context.new_page()
    other.goto(link)
    other.goto(link.split("#")[0] + f"#/flows/{flow}")
    expect(other.locator(".canvas[data-ready]")).to_be_visible()
    other.locator(".top__name input").fill("Theirs")
    expect(other.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    page.locator(".top__name input").fill("Mine")
    page.locator("button.top__save", has_text="Changed in another window").click(timeout=10_000)
    page.get_by_role("button", name="Keep mine").click()
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    assert draft_of(page, flow)["name"] == "Mine"

    other.locator(".top__name input").fill("Theirs again")
    other.locator("button.top__save", has_text="Changed in another window").click(timeout=10_000)
    other.get_by_role("button", name="Take the other one").click()
    expect(other.locator(".top__name input")).to_have_value("Mine")

    # The server saved the draft but its answer never arrived: that is not somebody else's change.
    lost = []
    def lose(route) -> None:
        if route.request.method == "PUT" and not lost:
            lost.append(route.fetch())
            route.abort()
        else:
            route.continue_()
    page.route(f"**/flows/{flow}", lose)
    page.locator(".top__name input").fill("Half sent")
    expect(page.locator(".top__save")).to_contain_text("No connection", timeout=10_000)
    page.locator(".top__name input").fill("Sent")
    expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
    page.unroute(f"**/flows/{flow}")
    assert lost and draft_of(page, flow)["name"] == "Sent"
    other.close()


def behind_another_server(page: Page, link: str, change) -> Page:
    """The panel in a new window, with a changed answer about the messenger."""
    other = page.context.new_page()

    def answer(route) -> None:
        reply = route.fetch()
        body = reply.json()
        change(body["data"])
        route.fulfill(response=reply, json=body)
    other.route("**/api/v1/channel", answer)
    other.goto(link)
    expect(other.locator(".rail__item").first).to_be_visible()
    return other


def actions_offered(page: Page, flow: str) -> list[str]:
    open_new(page, {"id": flow, "name": flow, "entry": "start", "variables": {}, "triggers": [], "nodes": {
        "start": {"type": "start", "next": "act"}, "act": {"type": "action", "actions": [], "next": "end"}, "end": {"type": "end"}}})
    page.locator('.step[data-kind="action"]').click()
    expect(page.locator('[data-action="add_tag"]')).to_be_visible()
    return page.locator("[data-action]").evaluate_all("(all) => all.map((one) => one.dataset.action)")


def without_mailings(page: Page, link: str) -> None:
    """Nobody can be added to a sequence there, but a flow may still take a person out of one."""
    other = behind_another_server(page, link, lambda channel: channel.update(allows_mailings=False))
    expect(other.get_by_role("link", name="Sequences")).to_have_count(0)
    offered = actions_offered(other, "no_mailings")
    assert "unsubscribe_sequence" in offered and "subscribe_sequence" not in offered, offered
    other.close()


def behind_an_older_server(page: Page, link: str) -> None:
    """A server that does not know the newer fields yet behaves like Instagram, and nothing disappears."""
    def forget(channel: dict) -> None:
        for field in ("allows_mailings", "link_label_max", "can_hide_comments", "site_chat"):
            channel.pop(field, None)
    other = behind_another_server(page, link, forget)
    for name in ("Broadcasts", "Sequences"):
        expect(other.get_by_role("link", name=name)).to_be_visible()
    assert "subscribe_sequence" in actions_offered(other, "older_server")
    other.close()


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--shots", type=Path)
    options.add_argument("--headed", action="store_true")
    wanted = options.parse_args()
    if wanted.shots:
        wanted.shots.mkdir(parents=True, exist_ok=True)
    demo, link = start_demo()
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=not wanted.headed)
            page = browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US").new_page()
            complaints: list[str] = []
            # Many reloads in a row use up the event streams of the key until the server notices the closed ones; the panel tries again by itself.
            busy = re.compile(r"(429|503) .*/events/stream$")
            page.on("console", lambda message: complaints.append(said) if message.type == "error"
                    and not busy.search(said := f"{message.text} {message.location.get('url', '')}") else None)
            page.on("pageerror", lambda error: complaints.append(str(error)))
            page.goto(link)
            page.get_by_role("link", name="Flows").click()
            person = Person(page, wanted.shots)

            flow = build(person)
            rearrange(person)
            rehearse(person)

            expect(page.locator(".top__save")).to_contain_text("Saved", timeout=10_000)
            page.get_by_role("button", name="Publish", exact=True).click()
            expect(page.locator(".top .badge", has_text="Live")).to_be_visible(timeout=10_000)
            person.shot("live")

            before = page.locator(".step").all_inner_texts()
            saved = draft_of(page, flow)
            page.wait_for_timeout(800)
            person.shot("reloaded")
            after = page.locator(".step").all_inner_texts()
            steps = sorted(step["type"] for step in saved["draft"]["nodes"].values())
            assert steps == ["action", "delay", "end", "message", "message", "start"], steps
            assert saved["active_version"] == 1, saved["active_version"]
            assert saved["draft"]["name"] == "Guide for followers"
            assert "https://example.com/guide" in json.dumps(saved["draft"])
            assert saved["draft"]["triggers"][0]["match"]["media_ids"] == ["demo-media-0", "demo-media-12"]
            assert len(before) == len(after) == 5
            stop_and_start(person, flow)
            foreign_picture(page)
            rehearse_live(page, person.shot)
            lose_a_sequence(page, person.shot)
            come_from_outside(page, person.shot)
            stop_halfway(page)
            without_mailings(page, link)
            behind_an_older_server(page, link)
            assert not complaints, complaints
            meet_somebody_else(page, link)
            meet_the_future(page, person.shot)
            # The browser itself reports the refused and the lost requests of the last scenes.
            complaints = [text for text in complaints if not any(known in text for known in ("409 (Conflict)", "ERR_FAILED", "422 (Unp"))]
            assert not complaints, complaints
            browser.close()
        print("ok: built, tested, published and reloaded without losses")
    finally:
        demo.terminate()
        demo.wait(timeout=10)


if __name__ == "__main__":
    started = time.monotonic()
    main()
    print(f"{time.monotonic() - started:.0f} s")
