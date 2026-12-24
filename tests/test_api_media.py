"""GET /media: posts for the picker through a fake Meta, the short memory, and nothing secret on the way."""
from __future__ import annotations

import http.client
import json
import logging
import threading
import urllib.parse
from types import SimpleNamespace

import pytest

from conftest import Clock
from dmtrigger import api, demo, demo_media
from dmtrigger.api_media import CACHE_S, KEPT_CURSORS, MediaFeed, media_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.config import Account, Secrets
from dmtrigger.meta import Graph
from dmtrigger.store import Store

IG, TOKEN = "17841411111111111", "EAAsecretToken123"
POSTS = [
    {"id": "1", "caption": "Гайд 🙏", "media_type": "VIDEO", "media_product_type": "REELS", "media_url": "https://cdn/v.mp4",
     "thumbnail_url": "https://scontent.cdninstagram.com/a.jpg", "permalink": "https://www.instagram.com/reel/a/",
     "timestamp": "2026-12-20T10:00:00+0000"},
    {"id": "2", "media_type": "IMAGE", "media_product_type": "FEED", "media_url": "https://scontent.cdninstagram.com/b.jpg",
     "permalink": "https://www.instagram.com/p/b/", "timestamp": "2026-12-19T10:00:00+0000"},
    {"id": "3", "caption": 5, "media_type": "VIDEO", "media_url": "https://cdn/c.mp4", "permalink": "javascript:alert(1)",
     "timestamp": "yesterday"},
    {"id": "4", "media_type": "CAROUSEL_ALBUM", "media_url": f"https://cdn/d.jpg?access_token={TOKEN}"},
    {"id": "../5"}, "nonsense",
]


@pytest.fixture
def panel(tmp_path):
    calls, clock = [], Clock()
    script = SimpleNamespace(answer=(200, {"data": POSTS, "paging": {
        "cursors": {"before": "B", "after": "QVFI_next-1="},
        "next": f"https://graph.instagram.com/v24.0/{IG}/media?access_token={TOKEN}&after=QVFI"}}))

    def transport(method, url, headers, body):
        calls.append((method, url, headers))
        if isinstance(script.answer, Exception):
            raise script.answer
        return script.answer[0], {}, json.dumps(script.answer[1]).encode()

    store = Store(tmp_path / "media.db")
    acc = Account(name="t", username="t", ig_user_id=IG, app_id="1", state_dir=tmp_path, runtime_dir=tmp_path)
    graph = Graph(acc, Secrets(TOKEN, "app", "verify"), transport)
    server = api.make_server("127.0.0.1", 0, store=store, wake=lambda: None, clock=clock,
                             routes=media_routes(MediaFeed(graph, store, clock=clock)))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    keys = {scope: create_token(store, scope, [scope], now=1.0)["token"] for scope in ("read", "operator", "write")}

    def get(query="", token=keys["write"]):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request("GET", "/api/v1/media" + query, headers={"Authorization": f"Bearer {token}"})
            reply = conn.getresponse()
            raw = reply.read()
            assert TOKEN.encode() not in raw and TOKEN not in str(reply.getheaders())
            payload = json.loads(raw)
            return reply.status, payload["data"] if payload["ok"] else payload["error"]
        finally:
            conn.close()

    try:
        yield SimpleNamespace(get=get, keys=keys, calls=calls, clock=clock, script=script, graph=graph, store=store)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        store.close()


def test_a_page_is_rebuilt_field_by_field(panel):
    status, page = panel.get()
    assert status == 200 and page["next"] == "QVFI_next-1="
    empty = {"caption": "", "permalink": None, "timestamp": None, "thumbnail_url": None}
    assert page["items"] == [
        {"id": "1", "type": "reel", "caption": "Гайд 🙏", "thumbnail_url": "https://scontent.cdninstagram.com/a.jpg",
         "permalink": "https://www.instagram.com/reel/a/", "timestamp": 1797760800.0},
        {"id": "2", "type": "image", "caption": "", "thumbnail_url": "https://scontent.cdninstagram.com/b.jpg",
         "permalink": "https://www.instagram.com/p/b/", "timestamp": 1797674400.0},
        {"id": "3", "type": "video", **empty},                  # a video file is not a picture
        {"id": "4", "type": "carousel", **empty},
    ]
    method, url, headers = panel.calls[0]
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert (method, urllib.parse.urlsplit(url).path, query["limit"]) == ("GET", f"/v24.0/{IG}/media", "30")
    assert TOKEN not in url and headers["Authorization"] == f"Bearer {TOKEN}"


def test_pages_are_remembered_for_a_minute_per_account(panel):
    first = panel.get()
    assert panel.get() == first and len(panel.calls) == 1
    panel.get("?after=QVFI_next-1=&limit=5")
    assert "after=QVFI_next-1%3D" in panel.calls[1][1] and "limit=5" in panel.calls[1][1]
    panel.clock.advance(CACHE_S)
    panel.get()
    assert len(panel.calls) == 3
    panel.graph.use("another-token", "17841400000000001")
    panel.get()
    assert len(panel.calls) == 4 and "17841400000000001" in panel.calls[3][1]


def test_only_a_cursor_from_an_earlier_page_reaches_meta(panel):
    for query in ("?after=x", "?after=QVFI_next-1="):           # the second one is real, but nobody got it here yet
        status, error = panel.get(query)
        assert (status, error["code"]) == (422, "invalid_query")
    assert panel.calls == []
    after = panel.get()[1]["next"]
    assert panel.get(f"?after={after}")[0] == 200 and len(panel.calls) == 2
    panel.graph.use("another-token", "17841400000000001")       # the cursor belongs to the other account
    assert panel.get(f"?after={after}")[0] == 422 and len(panel.calls) == 2


def test_the_newest_cursors_are_remembered(panel):
    feed = MediaFeed(panel.graph, panel.store, clock=panel.clock)

    def page(cursor, after=None):
        panel.script.answer = (200, {"data": [], "paging": {"cursors": {"after": cursor}, "next": "https://x"}})
        return feed.page(limit=5, after=after)["next"]

    first = after = page("c0")
    for n in range(1, KEPT_CURSORS + 1):
        after = page(f"c{n}", after)
        panel.clock.advance(1)
    calls = len(panel.calls)
    with pytest.raises(api.APIError) as caught:
        feed.page(limit=6, after=first)
    assert caught.value.status == 422 and len(panel.calls) == calls
    assert page("more", after) == "more"


@pytest.mark.parametrize("after", ["x", "-3", "1_0", "QVFI="])
def test_the_demo_refuses_a_cursor_that_is_not_a_number(after):
    with pytest.raises(api.APIError) as caught:
        demo_media.page({"limit": "6", "after": after}, lang="en", now=0)
    assert (caught.value.status, caught.value.code) == (422, "invalid_query")


def test_a_key_that_changes_no_flows_does_not_spend_the_requests_to_meta(panel):
    for scope in ("read", "operator"):
        assert panel.get("?limit=7", panel.keys[scope])[0] == 403
    assert panel.calls == []


def test_the_last_page_has_no_next(panel):
    panel.script.answer = (200, {"data": [], "paging": {"cursors": {"after": "END"}}})
    assert panel.get() == (200, {"items": [], "next": None})


@pytest.mark.parametrize("answer, status, code", [
    ((400, {"error": {"code": 190, "message": f"Bad token {TOKEN}"}}), 409, "token_rejected"),
    ((400, {"error": {"code": 4, "message": TOKEN}}), 503, "meta_rate_limited"),
    ((403, {"error": {"code": 10, "message": TOKEN}}), 502, "meta_error"),
    ((500, {}), 502, "meta_unavailable"),
    ((200, {"data": "?"}), 502, "meta_error"),
    (TimeoutError(TOKEN), 502, "meta_unavailable"),
])
def test_refusals_are_clear_and_never_remembered(panel, caplog, answer, status, code):
    working, panel.script.answer = panel.script.answer, answer
    with caplog.at_level(logging.DEBUG):
        got, error = panel.get()
    assert (got, error["code"], error["details"]) == (status, code, []) and error["message"]
    assert TOKEN not in caplog.text
    panel.script.answer = working
    assert panel.get()[0] == 200


def test_nothing_is_asked_without_a_working_connection(panel):
    with panel.store.tx() as c:
        Store.set_state(c, "token_blocked", True)
    assert panel.get()[1]["code"] == "token_rejected"
    panel.graph.use("", "")
    status, error = panel.get()
    assert (status, error["code"]) == (409, "not_connected")
    assert panel.calls == []


def test_bad_queries_and_keys(panel):
    for query in ("?limit=0", "?limit=51", "?limit=x", "?after=", "?after=a%26access_token%3Db", "?offset=1"):
        status, error = panel.get(query)
        assert (status, error["code"]) == (422, "invalid_query"), query
    assert panel.get(token="wrong")[0] == 401
    assert panel.calls == []


@pytest.mark.parametrize("lang, word", [("en", "guide"), ("ru", "гайд")])
def test_the_demo_has_posts_of_its_own(tmp_path, lang, word):
    acc = Account(name="demo", username="demo", ig_user_id=demo.IG_USER_ID, app_id="1", state_dir=tmp_path, runtime_dir=tmp_path)
    graph = demo.DemoGraph(acc, Secrets("demo", "demo", "demo"))
    graph.lang = lang
    store = Store(tmp_path / "demo.db")
    try:
        feed, seen, after = MediaFeed(graph, store), [], None
        while not seen or after:
            page = feed.page(limit=6, after=after)
            seen, after = seen + page["items"], page["next"]
    finally:
        store.close()
    assert len({post["id"] for post in seen}) == len(seen) == 14
    assert word in seen[0]["caption"] and all(post["thumbnail_url"].startswith("https://example.com/demo/") for post in seen)
    assert {post["type"] for post in seen} == {"reel", "image", "carousel"}


def test_every_demo_picture_lies_in_the_panel():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    used = {name for file in ("demo.py", "demo_media.py") for name in
            re.findall(r"(?:post-\w+|offer-\d|audit)(?=\"|\.webp)", (root / "src/dmtrigger" / file).read_text(encoding="utf-8"))}
    assert len(used) >= 11
    assert not [name for name in used if not (root / f"webui/public/demo/{name}.webp").is_file()]
