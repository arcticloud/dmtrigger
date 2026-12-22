"""Graph API client: one function per call, token only in the Authorization header, error classification.

Meta error texts are never stored or logged: they can echo parts of the request. Only codes are kept.
"""
from __future__ import annotations

import hashlib
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .config import Account, Secrets

RATE_CODES = {4, 17, 32, 613, 80001, 80002}
PERMANENT_SUBCODES = {2534025, 2534029, 2018001, 2018028, 2534014}
TIMEOUT = 20

# transport(method, url, headers, body) -> (status, headers, body). Raises NotSent if the request surely never left.
Transport = Callable[[str, str, dict, bytes | None], tuple[int, dict, bytes]]


class NotSent(Exception):
    """Connection could not be opened: safe to retry, Meta never saw the request."""


@dataclass(frozen=True)
class Result:
    outcome: str            # ok | rate_limit | thread_refused | permanent | token | unconfirmed | retry
    status: int = 0
    code: int | None = None
    subcode: int | None = None
    data: dict | None = None
    pause_s: int = 0        # from quota headers

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would forward the Authorization header to the redirect target
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as r:
            return r.status, dict(r.headers), r.read(1 << 20)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(1 << 20)
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
            raise NotSent(type(reason).__name__) from None
        raise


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
    return Result("permanent", status, code, sub)         # 3, 10, 100, 200-299, 551, known subcodes


def check_token(token: str) -> str:
    if not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("access token has unexpected characters")
    return token


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


class Graph:
    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        self.base = f"{account.graph_host}/{account.graph_version}"
        # the two hosts document a different key for a single image (docs/meta-protocol.md)
        self._image_key = "attachments" if "graph.instagram.com" in account.graph_host else "attachment"
        self.login = account.login
        self.use(secrets.access_token, account.ig_user_id)
        self.transport = transport or urllib_transport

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
        auth = self._auth
        if auth is None:
            return Result("retry")               # not connected: nothing was sent
        headers = dict(auth)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, rh, raw = self.transport(method, url, headers, data)
        except NotSent:
            return Result("retry")
        except (TimeoutError, socket.timeout, urllib.error.URLError, ConnectionError, ssl.SSLError, OSError):
            return Result("unconfirmed" if method == "POST" else "retry")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        res = classify(status, payload if isinstance(payload, dict) else {}, post=method == "POST")
        pause = quota_pause_s(rh)
        return Result(res.outcome, res.status, res.code, res.subcode, res.data, pause) if pause else res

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

    # ---- starters and menu ----
    def set_messenger_profile(self, part: str, value: list[dict]) -> Result:
        return self._messenger_profile("POST", {"platform": "instagram", part: value})

    def delete_messenger_profile(self, part: str) -> Result:
        return self._messenger_profile("DELETE", {"fields": [part]})

    def _messenger_profile(self, method: str, body: dict) -> Result:
        # The Facebook host documents the platform as a query parameter (docs/meta-protocol.md, section 8).
        params = {"platform": "instagram"} if self.login == "facebook" else None
        return self._call(method, f"{self.ig}/messenger_profile", params=params, body=body)

    # ---- reads ----
    def get(self, path: str, params: dict) -> Result:
        return self._call("GET", path, params=params)

    def token_health(self) -> Result:
        """Check whether the configured token can read its Instagram account."""
        if self.login == "instagram":
            return self.get("me", {"fields": "user_id"})
        return self.get(self.ig, {"fields": "id"})

    def recent_media(self, limit: int) -> Result:
        return self.get(f"{self.ig}/media", {"fields": "id,timestamp", "limit": str(limit)})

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
