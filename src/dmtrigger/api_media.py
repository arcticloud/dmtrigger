"""Recent posts of the connected account, for choosing which posts a comment trigger listens to.

The answer is built field by field. Meta's `paging.next` is a ready URL with the access token inside, so only its cursor
leaves this module, and Meta's error texts are never repeated: they can echo the request.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime

from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import _parse_page_param, _reject_unknown_query
from .contacts import ContactError
from .meta import Graph, Result
from .store import Store

log = logging.getLogger("dmtrigger.media")

MEDIA_PATH = "/api/v1/media"
DEFAULT_LIMIT, MAX_LIMIT = 30, 50
CACHE_S = 60
CACHE_PAGES = 64
KEPT_CURSORS = 64       # how many of the latest `next` values may come back as `after`

_CURSOR = re.compile(r"[A-Za-z0-9_=-]{1,512}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TYPES = {"IMAGE": "image", "VIDEO": "video", "CAROUSEL_ALBUM": "carousel"}


def _refusal(result: Result) -> APIError:
    if result.outcome == "token":
        return APIError(409, "token_rejected", "Meta rejected the access token. Connect the account again.")
    if result.outcome in ("rate_limit", "blocked"):
        return APIError(503, "meta_rate_limited", "Meta asks to wait before the next request. Try again later.")
    if result.outcome in ("retry", "unconfirmed") and result.code is None:
        return APIError(502, "meta_unavailable", "Meta could not be reached")
    return APIError(502, "meta_error", f"Meta refused the request (code {result.code or result.status})")


def _link(value: object) -> str | None:
    if isinstance(value, str) and "access_token" not in value and value.startswith(("https://", "data:image/svg+xml,")):
        return value
    return None


def _post(raw: object) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not _ID.fullmatch(raw["id"]):
        return None
    try:
        timestamp = datetime.fromisoformat(raw["timestamp"]).timestamp()
    except (KeyError, TypeError, ValueError):
        timestamp = None
    kind = "reel" if raw.get("media_product_type") == "REELS" else _TYPES.get(raw.get("media_type"), "image")
    # A video has a separate cover; its media_url is the file itself.
    cover = raw.get("thumbnail_url") or (None if raw.get("media_type") == "VIDEO" else raw.get("media_url"))
    return {"id": raw["id"], "type": kind, "caption": raw["caption"] if isinstance(raw.get("caption"), str) else "",
            "thumbnail_url": _link(cover), "permalink": _link(raw.get("permalink")), "timestamp": timestamp}


def bad_cursor() -> APIError:
    return APIError(422, "invalid_query", "after must be the value of next from the previous page")


class MediaFeed:
    """Pages of recent posts with a short memory, so that opening the picker again does not spend Meta's quota."""

    def __init__(self, graph: Graph, db: Store, *, clock: Callable[[], float] = time.time):
        self._graph, self._db, self._clock = graph, db, clock
        self._lock = threading.Lock()           # held during the call: two open pickers make one request
        self._pages: dict[tuple, tuple[float, dict]] = {}
        self._cursors: dict[tuple[str, str], None] = {}         # (account, cursor) handed out here, oldest first

    def _hand_out(self, page: dict) -> dict:
        if page["next"] is not None:
            key = (self._graph.ig, page["next"])
            self._cursors.pop(key, None)
            self._cursors[key] = None
            if len(self._cursors) > KEPT_CURSORS:
                del self._cursors[next(iter(self._cursors))]
        return page

    def page(self, *, limit: int, after: str | None) -> dict:
        graph = self._graph
        with self._lock:
            if not graph.ready:
                raise APIError(409, "not_connected", "No Instagram account is connected.")
            if self._db.get_state("token_blocked"):
                raise _refusal(Result("token"))
            if after is not None and (graph.ig, after) not in self._cursors:
                raise bad_cursor()              # an invented cursor would cost the account a request to Meta
            now, key = self._clock(), (graph.ig, graph.token_fp, limit, after)
            self._pages = {k: v for k, v in self._pages.items() if 0 <= now - v[0] < CACHE_S}
            if key in self._pages:
                return self._hand_out(self._pages[key][1])
            result = graph.media(limit, after)
            data = result.data.get("data") if result.ok and isinstance(result.data, dict) else None
            if not isinstance(data, list):
                log.warning("reading posts failed: %s, code %s", result.outcome, result.code)
                raise _refusal(result)
            paging = result.data.get("paging")
            paging = paging if isinstance(paging, dict) else {}
            cursors = paging.get("cursors") if isinstance(paging.get("cursors"), dict) else {}
            cursor = cursors.get("after")
            more = bool(paging.get("next")) and isinstance(cursor, str) and _CURSOR.fullmatch(cursor) and cursor != after
            page = {"items": [post for post in map(_post, data) if post], "next": cursor if more else None}
            if len(self._pages) >= CACHE_PAGES:
                del self._pages[min(self._pages, key=lambda k: self._pages[k][0])]
            self._pages[key] = (now, page)
            return self._hand_out(page)


def media_routes(feed: MediaFeed) -> tuple[Route, ...]:
    def handler(req: Request) -> Response:
        try:
            _reject_unknown_query(req.query, frozenset(("limit", "after")))
            limit = _parse_page_param(req.query.get("limit", str(DEFAULT_LIMIT)), name="limit", minimum=1, maximum=MAX_LIMIT)
        except ContactError as exc:
            raise APIError(422, "invalid_query", str(exc)) from None
        after = req.query.get("after")
        if after is not None and not _CURSOR.fullmatch(after):
            raise bad_cursor()
        return json_ok(feed.page(limit=limit, after=after))

    # only an editor chooses posts, and every page may cost the account one of its requests to Meta
    return (Route("GET", MEDIA_PATH, "write", handler),)
