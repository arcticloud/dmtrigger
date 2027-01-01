"""Graph API client: one function per call, token only in the Authorization header, error classification.

Meta error texts are never stored or logged: they can echo parts of the request. Only codes are kept.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
from dataclasses import replace
from email.utils import parsedate_to_datetime

from . import events
from .channels.base import (Channel, NotSent, Result, Transport, _NoRedirect, check_token, fingerprint,  # noqa: F401
                            urllib_transport)
from .config import Account, Secrets

RATE_CODES = {4, 17, 32, 613, 80001, 80002}
POLICY_BLOCK = 368                      # the account is blocked for a while for breaking Meta's rules
# About one person or one comment, also when they come with a permission code: the next message may well arrive.
PERMANENT_SUBCODES = {2534025, 2534029, 2018001, 2018028, 2534014,
                      2534022, 2018065, 2018278,        # the messaging window of this person is closed
                      2534037, 2018300,                 # another app has this conversation
                      1545041, 2018108}                 # this person is not available


def quota_pause_s(headers: dict) -> int:
    """Max estimated_time_to_regain_access (minutes) from X-Business-Use-Case-Usage, or 30 s at >= 90 %."""
    h = {k.lower(): v for k, v in headers.items()}
    pause = 0
    hot = False
    raw = h.get("x-business-use-case-usage")
    if raw:
        try:
            for entries in json.loads(raw).values():
                for e in entries:
                    pause = max(pause, int(e.get("estimated_time_to_regain_access") or 0) * 60)
                    hot |= max(int(e.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")) >= 90
        except (ValueError, AttributeError, TypeError):
            pass
    raw = h.get("x-app-usage")
    if raw:
        try:
            u = json.loads(raw)
            hot |= max(int(u.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")) >= 90
        except (ValueError, AttributeError, TypeError):
            pass
    return pause or (30 if hot else 0)


USAGE_KEY = "meta_usage"         # account_state: [time, percent] of the last answer of Meta, with messages_per_hour


def usage_text(headers: dict) -> str:
    """How much of Meta's quotas is used, as one line for the log. Numbers and product names only, no ids."""
    try:
        h = {k.lower(): v for k, v in headers.items()}
    except (AttributeError, TypeError):
        return ""
    found = []

    def add(name: str, usage: object, *extra: tuple[str, str]) -> None:
        if not isinstance(usage, dict):
            return
        fields = (("calls", "call_count"), ("cpu", "total_cputime"), ("time", "total_time"), *extra)
        numbers = [f"{short}={int(usage[key])}" for short, key in fields
                   if type(usage.get(key)) in (int, float) and 0 <= usage[key] <= 1e9]
        if numbers:
            found.append(f"{name} {' '.join(numbers)}")

    def read(name: str) -> object:
        try:
            return json.loads(h[name])
        except (KeyError, ValueError, TypeError, RecursionError):
            return None

    add("app", read("x-app-usage"))
    business = read("x-business-use-case-usage")
    for entries in business.values() if isinstance(business, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict):
                kind = entry.get("type")
                if not isinstance(kind, str) or not re.fullmatch(r"[a-z_]{1,32}", kind):
                    kind = "business"
                add(kind, entry, ("regain", "estimated_time_to_regain_access"))
    return "; ".join(found[:8])


def usage_percent(text: str) -> int | None:
    """The fullest quota in a usage_text() line. Meta counts the whole app, so other accounts of it are included."""
    return max((int(n) for n in re.findall(r"\b(?:calls|cpu|time)=(\d+)", text)), default=None)


def _date(headers: dict) -> float:
    value = next((v for k, v in headers.items() if k.lower() == "date"), "")
    try:
        return parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return 0


def classify(status: int, payload: dict, *, post: bool = False) -> Result:
    err = payload.get("error") if isinstance(payload, dict) else None
    if 200 <= status < 300 and not err:
        return Result("ok", status, data=payload)
    code = err.get("code") if isinstance(err, dict) else None
    sub = err.get("error_subcode") if isinstance(err, dict) else None
    code = code if isinstance(code, int) else None
    sub = sub if isinstance(sub, int) else None
    if post and (status >= 500 or code in (1, 2)):
        return Result("unconfirmed", status, code, sub)   # may have been delivered: checked before retryable codes
    if status == 429 or code in RATE_CODES or sub == 2534040:
        return Result("rate_limit", status, code, sub)
    if sub == 2534001:
        return Result("thread_refused", status, code, sub)
    if code == 190:
        return Result("token", status, code, sub)
    if code in (1, 2) or status >= 500 or code is None:
        return Result("unconfirmed", status, code, sub)   # may have been delivered: never resend
    if code == POLICY_BLOCK or (post and (code == 10 or 200 <= code <= 299) and sub not in PERMANENT_SUBCODES):
        return Result("blocked", status, code, sub)       # nothing was sent, and the next send would fail too
    return Result("permanent", status, code, sub)         # 3, 100, 551, reads without permission, known subcodes


class Graph(Channel):
    """Instagram."""

    name = "instagram"
    has_comments = True
    can_hide_comments = True
    meta_codes = True
    has_profile = True
    knows_followers = True
    title = "Instagram"
    entry_triggers = ("comment_keyword", "live_comment", "story_reply", "story_mention", "ref_link", "ad_click")
    has_photos = True
    profile_link = "https://www.instagram.com/"
    post_link = None

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        self.base = f"{account.graph_host}/{account.graph_version}"
        # the two hosts document a different key for a single image (docs/meta-protocol.md)
        self._image_key = "attachments" if "graph.instagram.com" in account.graph_host else "attachment"
        self.login = account.login
        self.usage = ""                         # usage_text() of the last answer
        super().__init__(account, secrets, transport or urllib_transport)

    def parse(self, envelope: object, account_id: str) -> list[events.Event]:
        return events.parse(envelope, account_id)

    def parse_product(self, envelope: object, account_id: str) -> list[dict]:
        return events.parse_product(envelope, account_id)

    def use(self, token: str, ig_user_id: str) -> None:
        """Switch to another token and account while running. An empty token stops every call."""
        check_token(token)
        self._auth: dict[str, str] | None = None        # never pair the new account with the old token
        self.ig = ig_user_id
        self.token_fp = fingerprint(token)
        if token:
            self._auth = {"Authorization": f"Bearer {token}"}

    @property
    def ready(self) -> bool:
        return bool(self._auth and self.ig)

    def __repr__(self) -> str:
        return f"Graph({self.base}, ig={self.ig})"

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Result:
        url = f"{self.base}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        token_fp, auth = self.token_fp, self._auth       # in this order: use() sets them the other way round
        if auth is None:
            return Result("retry")               # not connected: nothing was sent
        headers = dict(auth)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        self.called = True                       # see channels/base.py
        self.usage = ""
        try:
            status, rh, raw = self.transport(method, url, headers, data)
        except NotSent:
            return Result("retry")
        except (TimeoutError, socket.timeout, urllib.error.URLError, ConnectionError, ssl.SSLError, OSError,
                http.client.HTTPException):
            return Result("unconfirmed" if method == "POST" else "retry")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        res = classify(status, payload if isinstance(payload, dict) else {}, post=method == "POST")
        pause, date = quota_pause_s(rh), _date(rh)
        self.usage = usage_text(rh)
        return replace(res, pause_s=pause, date=date, token_fp=token_fp)

    # ---- sends ----
    def dm_text(self, igsid: str, text: str) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"id": igsid}, "message": {"text": text}})

    def private_reply_button(self, comment_id: str, text: str, title: str, payload: str) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"comment_id": comment_id},
            "message": _button_template(text, [{"type": "postback", "title": title, "payload": payload}])})

    def dm_buttons(self, igsid: str, text: str, buttons: list[dict]) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"id": igsid}, "message": _button_template(text, buttons)})

    def dm_image(self, igsid: str, url: str) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"id": igsid},
            "message": {self._image_key: {"type": "image", "payload": {"url": url}}}})

    def dm_quick_replies(self, igsid: str, text: str, replies: list[dict]) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"id": igsid}, "message": {"text": text, "quick_replies": replies}})

    def dm_cards(self, igsid: str, elements: list[dict]) -> Result:
        return self._call("POST", f"{self.ig}/messages", body={
            "recipient": {"id": igsid}, "message": {"attachment": {"type": "template", "payload": {
                "template_type": "generic", "elements": elements}}}})

    def comment_reply(self, comment_id: str, text: str) -> Result:
        return self._call("POST", f"{comment_id}/replies", body={"message": text})

    def hide_comment(self, comment_id: str, hidden: bool) -> Result:
        return self._call("POST", comment_id, params={"hide": "true" if hidden else "false"})

    # ---- starters and menu ----
    def set_messenger_profile(self, part: str, value: list[dict]) -> Result:
        return self._messenger_profile("POST", {"platform": "instagram", part: value})

    def delete_messenger_profile(self, part: str) -> Result:
        return self._messenger_profile("DELETE", {"fields": [part]})

    def _messenger_profile(self, method: str, body: dict) -> Result:
        # The Facebook host documents the platform as a query parameter (docs/meta-protocol.md, section 9).
        params = {"platform": "instagram"} if self.login != "instagram" else None
        return self._call(method, f"{self.ig}/messenger_profile", params=params, body=body)

    # ---- reads ----
    def get(self, path: str, params: dict) -> Result:
        return self._call("GET", path, params=params)

    def caption(self, media_id: str) -> Result:
        return self.get(media_id, {"fields": "caption"})

    def token_health(self) -> Result:
        """Check whether the configured token can read its Instagram account."""
        if self.login == "instagram":
            return self.get("me", {"fields": "user_id"})
        return self.get(self.ig, {"fields": "id"})

    def recent_media(self, limit: int, after: str | None = None) -> Result:
        params = {"fields": "id,timestamp", "limit": str(limit), **({"after": after} if after else {})}
        return self.get(f"{self.ig}/media", params)

    def post_time(self, media_id: str) -> Result:
        return self.get(media_id, {"fields": "timestamp"})

    def media(self, limit: int, after: str | None = None) -> Result:
        """Posts and reels for a person to choose from, newest first."""
        params = {"fields": "id,caption,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp",
                  "limit": str(limit)}
        if after:
            params["after"] = after
        return self.get(f"{self.ig}/media", params)

    def media_comments(self, media_id: str, after: str | None = None, *, limit: int = 50) -> Result:
        params = {"fields": "id,text,timestamp,from", "limit": str(limit)}
        if after:
            params["after"] = after
        return self.get(f"{media_id}/comments", params)

    def follows_us(self, igsid: str) -> tuple[bool | None, str | None, Result]:
        r = self._call("GET", igsid, params={"fields": "username,is_user_follow_business"})
        if not r.ok or not r.data:
            return None, None, r
        v = r.data.get("is_user_follow_business")
        name = r.data.get("username")
        return (v if isinstance(v, bool) else None), (name if isinstance(name, str) else None), r


def _button_template(text: str, buttons: list[dict]) -> dict:
    return {"attachment": {"type": "template", "payload": {
        "template_type": "button", "text": text, "buttons": buttons}}}
