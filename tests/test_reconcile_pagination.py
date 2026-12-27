"""Configurable reconcile pagination: Limits caps, Graph limit enrichment, cursor handling."""
import json
import random
import urllib.parse
from datetime import datetime, timezone

import pytest

from dmtrigger import admin
from dmtrigger.config import Account, Limits, Secrets, load_account
from dmtrigger.flow import Engine
from dmtrigger.meta import Graph
from dmtrigger.store import Store

from conftest import IG, Clock, make_spec

SECRETS = Secrets(access_token="EAAtoken", app_secret="s3cret", verify_token="vt")
_MISSING = object()


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


def _comment(cid: str, clock: Clock, *, text: str = "гайд", age: float = 600.0) -> dict:
    return {
        "id": cid,
        "text": text,
        "timestamp": _iso(clock.t - age),
        "from": {"id": f"user-{cid}", "username": f"u-{cid}"},
    }


def _paging(after: str) -> dict:
    return {
        "next": f"https://graph.facebook.com/v24.0/m1/comments?after={after}",
        "cursors": {"after": after},
    }


def _page(clock: Clock, cids: list[str], after: str | None = None) -> dict:
    payload = {"data": [_comment(cid, clock) for cid in cids]}
    if after is not None:
        payload["paging"] = _paging(after)
    return payload


def _build_route(clock: Clock, comments_by_media: dict[str, dict], post_age: float = 3600):
    calls = []

    def route(method, url, headers, body):
        assert method == "GET"
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
        if parts.path == f"/v24.0/{IG}/media":
            media = [{"id": mid, "timestamp": _iso(clock.t - post_age)} for mid in comments_by_media]
            return 200, {}, json.dumps({"data": media}).encode("utf-8")
        for mid, pages in comments_by_media.items():
            if parts.path == f"/v24.0/{mid}/comments":
                after = query.get("after", [None])[0]
                calls.append({
                    "media": mid,
                    "after": after,
                    "limit": query.get("limit", [None])[0],
                    "path": parts.path,
                    "url": url,
                })
                item = pages[after]
                if isinstance(item, tuple):
                    status, extra_headers, payload = item
                    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                    return status, extra_headers, raw
                return 200, {}, json.dumps(item).encode("utf-8")
        raise AssertionError(f"unexpected GET {url}")

    return route, calls


def _make_engine(tmp_path, route, clock, limits: Limits | None = None):
    acc = Account(
        name="test",
        username="studio.ai",
        ig_user_id=IG,
        app_id="4000000000000001",
        state_dir=tmp_path,
        runtime_dir=tmp_path,
        limits=limits or Limits(),
    )
    store = Store(tmp_path / "t.db")
    engine = Engine(acc, store, Graph(acc, SECRETS, transport=route), rng=random.Random(7), clock=clock)
    return engine, store


def _add_word(store: Store, clock: Clock) -> None:
    admin.word_add(store, make_spec(), now=clock())


# ------------------------------------------------------------------ Limits / TOML


def test_limits_reconcile_defaults_and_inclusive_bounds():
    lim = Limits()
    assert lim.reconcile_comment_pages == 4
    assert lim.reconcile_comment_page_size == 50
    assert Limits(reconcile_comment_pages=1, reconcile_comment_page_size=1)
    assert Limits(reconcile_comment_pages=20, reconcile_comment_page_size=50)

    invalid = [
        ("reconcile_comment_pages", 0),
        ("reconcile_comment_pages", 21),
        ("reconcile_comment_pages", True),
        ("reconcile_comment_pages", False),
        ("reconcile_comment_pages", 4.0),
        ("reconcile_comment_pages", "4"),
        ("reconcile_comment_page_size", 0),
        ("reconcile_comment_page_size", 51),
        ("reconcile_comment_page_size", True),
        ("reconcile_comment_page_size", False),
        ("reconcile_comment_page_size", 50.0),
        ("reconcile_comment_page_size", "50"),
        ("reconcile_post_days", 0),
        ("reconcile_post_days", 3651),
        ("reconcile_post_days", True),
        ("reconcile_post_days", 7.0),
    ]
    for field, value in invalid:
        with pytest.raises(ValueError) as err:
            Limits(**{field: value})
        assert field in str(err.value)


def _write_account_toml(path, extra: str = "") -> None:
    path.write_text(
        'name = "test"\n'
        'username = "studio.ai"\n'
        f'ig_user_id = "{IG}"\n'
        'app_id = "4000000000000001"\n'
        "[limits]\n"
        + extra,
        encoding="utf-8",
    )


def test_toml_reconcile_limits_and_invalid_values(tmp_path):
    path = tmp_path / "account.toml"
    _write_account_toml(
        path,
        "reconcile_comment_pages = 12\n"
        "reconcile_comment_page_size = 17\n",
    )
    acc = load_account(path, state_dir=str(tmp_path), runtime_dir=str(tmp_path))
    assert acc.limits.reconcile_comment_pages == 12
    assert acc.limits.reconcile_comment_page_size == 17
    assert acc.limits.reconcile_media == 10

    invalid = [
        ("reconcile_comment_pages", "true"),
        ("reconcile_comment_pages", "false"),
        ("reconcile_comment_pages", "0"),
        ("reconcile_comment_pages", "21"),
        ("reconcile_comment_pages", "4.0"),
        ("reconcile_comment_pages", '"4"'),
        ("reconcile_comment_page_size", "true"),
        ("reconcile_comment_page_size", "false"),
        ("reconcile_comment_page_size", "0"),
        ("reconcile_comment_page_size", "51"),
        ("reconcile_comment_page_size", "50.0"),
        ("reconcile_comment_page_size", '"50"'),
    ]
    for field, value in invalid:
        _write_account_toml(path, f"{field} = {value}\n")
        with pytest.raises(ValueError) as err:
            load_account(path, state_dir=str(tmp_path), runtime_dir=str(tmp_path))
        assert field in str(err.value)

    _write_account_toml(path, "reconcile_comment_pages = 20\nreconcile_comment_page_size = 1\n")
    acc = load_account(path, state_dir=str(tmp_path), runtime_dir=str(tmp_path))
    assert acc.limits.reconcile_comment_pages == 20
    assert acc.limits.reconcile_comment_page_size == 1


# ------------------------------------------------------------------ Graph compatibility


def test_graph_media_comments_default_and_keyword_limit(tmp_path):
    seen = []

    def transport(method, url, headers, body):
        seen.append((method, urllib.parse.urlsplit(url)))
        return 200, {}, b'{"data":[]}'

    acc = Account(
        name="test",
        username="studio.ai",
        ig_user_id=IG,
        app_id="4000000000000001",
        state_dir=tmp_path,
        runtime_dir=tmp_path,
    )
    graph = Graph(acc, SECRETS, transport=transport)
    assert graph.media_comments("m1").ok
    assert graph.media_comments("m1", "cur-1").ok
    assert graph.media_comments("m1", after="cur-2", limit=7).ok

    assert [method for method, _ in seen] == ["GET", "GET", "GET"]
    parsed = [(urllib.parse.parse_qs(parts.query), parts.path) for _, parts in seen]
    assert all(path == "/v24.0/m1/comments" for _, path in parsed)
    assert parsed[0][0]["fields"] == ["id,text,timestamp,from"]
    assert parsed[0][0]["limit"] == ["50"] and "after" not in parsed[0][0]
    assert parsed[1][0]["limit"] == ["50"] and parsed[1][0]["after"] == ["cur-1"]
    assert parsed[2][0]["limit"] == ["7"] and parsed[2][0]["after"] == ["cur-2"]


# ------------------------------------------------------------------ reconcile paging


def test_reconcile_defaults_use_four_pages_of_50(tmp_path):
    clock = Clock()
    pages = {
        None: _page(clock, ["c1"], after="cur1"),
        "cur1": _page(clock, ["c2"], after="cur2"),
        "cur2": _page(clock, ["c3"], after="cur3"),
        "cur3": _page(clock, ["c4"], after="cur4"),
        "cur4": _page(clock, ["c5"], after="cur5"),
    }
    route, calls = _build_route(clock, {"m1": pages})
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        assert engine.lim.reconcile_comment_pages == 4
        assert engine.lim.reconcile_comment_page_size == 50
        _add_word(store, clock)
        assert engine.reconcile() == 4
    finally:
        store.close()

    assert [(c["after"], c["limit"]) for c in calls] == [
        (None, "50"),
        ("cur1", "50"),
        ("cur2", "50"),
        ("cur3", "50"),
    ]
    assert all(c["path"] == "/v24.0/m1/comments" for c in calls)


def test_reconcile_uses_toml_limits_for_custom_multipage_pass(tmp_path):
    clock = Clock()
    path = tmp_path / "account.toml"
    _write_account_toml(
        path,
        "reconcile_comment_pages = 2\n"
        "reconcile_comment_page_size = 7\n",
    )
    acc = load_account(path, state_dir=str(tmp_path), runtime_dir=str(tmp_path))
    pages = {
        None: _page(clock, ["c1"], after="cur1"),
        "cur1": _page(clock, ["c2"], after="cur2"),
        "cur2": _page(clock, ["c3"], after="cur3"),
    }
    route, calls = _build_route(clock, {"m1": pages})
    store = Store(tmp_path / "t.db")
    engine = Engine(acc, store, Graph(acc, SECRETS, transport=route), rng=random.Random(7), clock=clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 2
    finally:
        store.close()

    assert [(c["after"], c["limit"]) for c in calls] == [(None, "7"), ("cur1", "7")]
    assert all(c["path"] == "/v24.0/m1/comments" for c in calls)


def test_reconcile_exact_max_pages_and_page_size_bound(tmp_path):
    clock = Clock()
    pages = {}
    for i in range(25):
        after = None if i == 0 else f"cur{i - 1}"
        pages[after] = _page(clock, [f"c{i}"], after=f"cur{i}")
    route, calls = _build_route(clock, {"m1": pages})
    limits = Limits(reconcile_comment_pages=20, reconcile_comment_page_size=50)
    engine, store = _make_engine(tmp_path, route, clock, limits)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 20
    finally:
        store.close()

    assert len(calls) == 20
    assert [c["after"] for c in calls] == [None, *[f"cur{i}" for i in range(19)]]
    assert all(c["limit"] == "50" for c in calls)
    assert all(c["path"] == "/v24.0/m1/comments" for c in calls)


def test_reconcile_exact_min_bounds_single_page_of_one(tmp_path):
    clock = Clock()
    pages = {
        None: _page(clock, ["c1"], after="cur1"),
        "cur1": _page(clock, ["c2"], after="cur2"),
    }
    route, calls = _build_route(clock, {"m1": pages})
    limits = Limits(reconcile_comment_pages=1, reconcile_comment_page_size=1)
    engine, store = _make_engine(tmp_path, route, clock, limits)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 1
    finally:
        store.close()

    assert [(c["after"], c["limit"]) for c in calls] == [(None, "1")]


def test_reconcile_stops_on_repeated_cursor_cycle(tmp_path):
    clock = Clock()
    pages = {
        None: _page(clock, ["c1"], after="cur1"),
        "cur1": _page(clock, ["c2"], after="cur2"),
        "cur2": _page(clock, ["c3"], after="cur1"),   # points back to an already requested cursor
    }
    route, calls = _build_route(clock, {"m1": pages})
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 3
    finally:
        store.close()

    assert [c["after"] for c in calls] == [None, "cur1", "cur2"]
    assert all(c["path"] == "/v24.0/m1/comments" for c in calls)


def test_reconcile_stops_on_immediate_self_loop_cursor(tmp_path):
    clock = Clock()
    pages = {
        None: _page(clock, ["c1"], after="same"),
        "same": _page(clock, ["c2"], after="same"),
    }
    route, calls = _build_route(clock, {"m1": pages})
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 2
    finally:
        store.close()

    assert [c["after"] for c in calls] == [None, "same"]


PAGING_CASES = [
    ("paging absent", _MISSING),
    ("paging null", None),
    ("paging string", "oops"),
    ("paging list", []),
    ("paging empty dict", {}),
    ("next absent even with cursor", {"cursors": {"after": "cur1"}}),
    ("next null", {"next": None, "cursors": {"after": "cur1"}}),
    ("next empty", {"next": "", "cursors": {"after": "cur1"}}),
    ("next whitespace", {"next": "   ", "cursors": {"after": "cur1"}}),
    ("next non-string", {"next": 123, "cursors": {"after": "cur1"}}),
    ("cursors missing", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1"}),
    ("cursors null", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": None}),
    ("cursors list", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": []}),
    ("after empty", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": {}}),
    ("after blank", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": {"after": ""}}),
    ("after whitespace", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": {"after": "   "}}),
    ("after non-string", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": {"after": 123}}),
    ("after has space", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1", "cursors": {"after": "bad cursor"}}),
    ("after looks like URL", {"next": "https://graph.facebook.com/v24.0/m1/comments?after=cur1",
                              "cursors": {"after": "https://graph.facebook.com/v24.0/m1/comments"}}),
]


@pytest.mark.parametrize("name, paging", PAGING_CASES, ids=[c[0] for c in PAGING_CASES])
def test_reconcile_stops_on_malformed_or_invalid_pagination(tmp_path, name, paging):
    clock = Clock()
    page = {"data": [_comment("c1", clock)]}
    if paging is not _MISSING:
        page["paging"] = paging
    route, calls = _build_route(clock, {"m1": {None: page}})
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 1
    finally:
        store.close()

    assert [(c["after"], c["limit"]) for c in calls] == [(None, "50")]
    assert all(c["path"] == "/v24.0/m1/comments" for c in calls)


def test_reconcile_comment_graph_failure_stops_whole_pass(tmp_path):
    clock = Clock()
    route, calls = _build_route(clock, {
        "m1": {None: (500, {}, {"error": {"code": 1}})},
        "m2": {None: _page(clock, ["c2"])},
    })
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 0
    finally:
        store.close()

    assert [c["media"] for c in calls] == ["m1"]


def test_reconcile_comment_quota_pauses_and_stops_whole_pass(tmp_path):
    clock = Clock()
    route, calls = _build_route(clock, {
        "m1": {None: (200, {"X-App-Usage": '{"call_count":95,"total_cputime":1,"total_time":1}'}, {"data": []})},
        "m2": {None: _page(clock, ["c2"])},
    })
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 0
        assert store.get_state("pause_all_until") > clock()
    finally:
        store.close()

    assert [c["media"] for c in calls] == ["m1"]


def test_reconcile_pagination_keeps_freshness_lookback_and_grace(tmp_path):
    clock = Clock()
    pages = {
        None: {
            "data": [
                _comment("grace", clock, age=10),
                _comment("old", clock, age=4 * 86400),
                _comment("good1", clock, age=600),
            ],
            "paging": _paging("cur1"),
        },
        "cur1": {
            "data": [
                _comment("good2", clock, age=900),
                {"id": "malformed", "text": "гайд", "timestamp": _iso(clock.t - 600)},
            ]
        },
    }
    route, calls = _build_route(clock, {"m1": pages})
    engine, store = _make_engine(tmp_path, route, clock)
    try:
        _add_word(store, clock)
        assert engine.reconcile() == 2
    finally:
        store.close()

    assert [c["after"] for c in calls] == [None, "cur1"]


# ------------------------------------------------------------------ age of the post


@pytest.mark.parametrize("days, read", [(7, False), (29, False), (3650, True)])
def test_a_fresh_comment_under_an_old_post_is_found_when_the_setting_allows(tmp_path, days, read):
    clock = Clock()
    route, calls = _build_route(clock, {"m1": {None: _page(clock, ["c1"])}}, post_age=30 * 86400)
    engine, store = _make_engine(tmp_path, route, clock, Limits(reconcile_post_days=days))
    _add_word(store, clock)
    assert engine.reconcile() == (1 if read else 0)
    assert bool(calls) is read
    assert bool(store.q1("SELECT 1 FROM flows WHERE comment_id='c1'")) is read
