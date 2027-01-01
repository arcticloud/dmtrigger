"""MCP over HTTP (Streamable HTTP without a session): the tools of mcp.py for an agent that has nothing installed.

Every request stands alone. Its tools call the control port of this account over loopback with the caller's own key, so
the permission checks stay in the routes that have them. The key is neither stored nor logged; what stays in memory
between requests are the sign-ins it got in other accounts, so that one agent has one session there and not one a call.
"""
from __future__ import annotations

import http.client
import logging
import socket
import threading
import time
import urllib.request
from collections import OrderedDict
from functools import partial
from typing import Any, Callable
from urllib.parse import urlsplit

from . import mcp
from .api import READ_TIMEOUT, APIError, Request, Response, Route, json_response
from .api_tokens import _parse_bearer, _token_hash

log = logging.getLogger("dmtrigger.mcp")
MCP_PATH = "/api/v1/mcp"
# One call holds its own connection and, while a tool runs, one more to this server: its requests go one after another.
# So 8 calls take at most 16 of api.MAX_CONNECTIONS = 64 and 48 stay for the panel, its event streams and other
# accounts, and the 8 inner ones are under api.MAX_WAITING = 16. A request inside a call never waits for a call to end.
AT_ONCE = 8
CALL_S = READ_TIMEOUT - 2       # for a whole call with all its requests, so it ends before the server's own 10 s
KEYS = 64                       # whose sign-ins are remembered; the longest unused one is forgotten first
_LATE = ("The call took too long and was stopped. What it saved before that stays: look with get_flow or get_word "
         "before you try again")


class _Watched:
    """A connection that shows its socket to the call, so that the timer can cut it."""

    def __init__(self, *args: Any, api: _Api, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.api = api

    def connect(self) -> None:
        super().connect()
        self.api.sock = self.sock
        if self.api.late:               # the timer found no socket to cut
            raise TimeoutError


class _Connection(_Watched, http.client.HTTPConnection):
    pass


class _SecureConnection(_Watched, http.client.HTTPSConnection):
    pass


class _HTTP(urllib.request.HTTPHandler):
    def __init__(self, api: _Api):
        super().__init__()
        self.api = api

    def http_open(self, req):
        return self.do_open(partial(_Connection, api=self.api), req)


class _HTTPS(urllib.request.HTTPSHandler):
    def __init__(self, api: _Api):
        super().__init__()
        self.api = api

    def https_open(self, req):
        return self.do_open(partial(_SecureConnection, api=self.api), req, context=self._context)


class _Api(mcp.Api):
    """One deadline for all requests of a call: a tool sends several one after another."""

    def __init__(self, url: str, token: str | None, *, deadline: float):
        super().__init__(url, token)
        self.deadline, self.sock, self.late = deadline, None, False

    def _handlers(self) -> tuple[urllib.request.BaseHandler, ...]:
        return _HTTP(self), _HTTPS(self)

    def _send(self, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
        self.timeout = self.deadline - time.monotonic()
        if self.timeout <= 0:
            raise mcp.Unreachable(_LATE)
        # a socket timeout starts again with every read, so an answer that trickles in needs a clock of its own
        self.sock, self.late = None, False
        timer = threading.Timer(self.timeout, self._cut)
        timer.daemon = True
        timer.start()
        try:
            answer = super()._send(method, path, body, headers)
        except Exception:
            if self.late or time.monotonic() >= self.deadline:
                raise mcp.Unreachable(_LATE) from None
            raise
        finally:
            timer.cancel()
        if self.late:                   # a body that was cut can still read as a whole answer
            raise mcp.Unreachable(_LATE)
        return answer

    def _cut(self) -> None:
        self.late = True
        if self.sock is not None:
            try:                        # under TLS too the plain socket: SSLSocket.shutdown would drop the TLS state
                socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
            except OSError:
                pass


class _Shared:
    """What the calls of one key share: its sessions in other accounts, and a lock for each while it signs in."""

    def __init__(self) -> None:
        self.tokens: dict[str, str] = {}
        self.locks: dict[str, threading.Lock] = {}


class _SignIns:
    """The sessions of a key, by its hash. They open nothing by themselves: the transport has checked the key, and the
    hub asks the home panel which accounts are open to it before it uses one."""

    def __init__(self) -> None:
        self.lock, self.known = threading.Lock(), OrderedDict()

    def of(self, key: str) -> _Shared:
        with self.lock:
            shared = self.known.setdefault(key, _Shared())
            self.known.move_to_end(key)
            if len(self.known) > KEYS:
                self.known.popitem(last=False)
            return shared


class _Hub(mcp.Hub):
    """Calls that need the same account at once sign in there once: the others wait and take the same session."""

    def __init__(self, api: _Api, make: Callable[..., _Api], shared: _Shared):
        super().__init__(api, make)
        self.shared = shared

    def _enter(self, url: str) -> Any:
        lock = self.shared.locks.setdefault(url, threading.Lock())
        if not lock.acquire(timeout=max(0, self.api.deadline - time.monotonic())):
            raise mcp.Unreachable(_LATE)
        try:
            if token := self.shared.tokens.get(url):
                self._others[url] = self.make(url, token)
            else:
                self.shared.tokens[url] = super()._enter(url).token
            return self._others[url]
        finally:
            lock.release()

    def _refused(self, url: str) -> None:
        token = self._others[url].token
        super()._refused(url)
        lock = self.shared.locks.setdefault(url, threading.Lock())
        if not lock.acquire(timeout=max(0, self.api.deadline - time.monotonic())):
            raise mcp.Unreachable(_LATE)
        try:
            if self.shared.tokens.get(url) == token:    # else another call has renewed it already
                self.shared.tokens.pop(url, None)
        finally:
            lock.release()


def _own_url(host: str, port: int) -> str:
    """Where this server reaches itself: the address it listens on, for a wildcard the loopback one."""
    host = {"0.0.0.0": "127.0.0.1", "::": "[::1]", "": "127.0.0.1"}.get(host, f"[{host}]" if ":" in host else host)
    return f"http://{host}:{port}"


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url)
        port = parts.port or {"http": 80, "https": 443}[parts.scheme]
    except (ValueError, KeyError):
        return None
    return (parts.scheme, parts.hostname, port) if parts.hostname else None


def _own_origin(origin: str, panel_url: str) -> bool:
    """The panel's own page, or without panel_url a page of this computer. A foreign page must not reach the tools."""
    found = _origin(origin)
    if found is None:
        return False
    return found == _origin(panel_url) if panel_url else mcp._loopback(found[1])


def mcp_routes(address: Callable[[], tuple], panel_url: str) -> tuple[Route, ...]:
    """``address`` tells where the control listener is, once it is bound: a port 0 is a real one only then. GET needs no
    route: the transport answers it with 405."""
    slots, sign_ins = threading.BoundedSemaphore(AT_ONCE), _SignIns()

    def handler(req: Request) -> Response:
        if not all(_own_origin(origin, panel_url) for origin in req.headers.get_all("origin")):
            raise APIError(403, "forbidden", "Origin not allowed")
        if any(version not in mcp.PROTOCOLS for version in req.headers.get_all("mcp-protocol-version")):
            raise APIError(400, "invalid_request", "Unsupported MCP-Protocol-Version")
        accept = req.headers.get_all("accept")
        types = {part.split(";")[0].strip().lower() for part in ",".join(accept).split(",")}
        if accept and not types & {"application/json", "application/*", "*/*"}:
            raise APIError(406, "not_acceptable", "The answer is application/json")
        try:
            message = req.json()
        except APIError:
            return json_response(mcp._error(None, -32700, "Parse error"), 400)
        if isinstance(message, list):
            raise APIError(400, "invalid_request", "Send one message per request, batches are not supported")
        if not slots.acquire(blocking=False):
            raise APIError(503, "service_unavailable", "Try again in a moment.", headers={"Retry-After": "1"})
        try:
            make = partial(_Api, deadline=time.monotonic() + CALL_S)
            token = _parse_bearer(req.headers.get_all("authorization")[0])      # the one the transport checked
            api = make("http://127.0.0.1", token)
            api.base = _own_url(*address()[:2])         # its own address, so http is right on any interface
            tools = mcp.Tools(api, make=make)
            tools.hub = _Hub(api, make, sign_ins.of(_token_hash(token)))
            answer = mcp.handle(tools, message)
        except Exception as exc:        # the type only: a message may repeat what was sent
            log.warning("an MCP call failed: %s", type(exc).__name__)
            answer = mcp._error(message.get("id") if isinstance(message, dict) else None, -32603, "Internal error")
        finally:
            slots.release()
        if answer is None:              # a notification, or an answer to a request this server never sends
            return Response(202, b"", "")
        return json_response(answer, 400 if answer.get("error", {}).get("code") == -32600 else 200)

    return (Route("POST", MCP_PATH, "read", handler, agent=True),)
